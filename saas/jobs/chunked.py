"""Chunked, resumable uploads: files up to SAAS_MAX_UPLOAD_GB, sent as numbered parts that each fit in one request.

Cloudflare's free plan refuses request bodies over 100 MB, so `POST /api/uploads` stops at SAAS_MAX_UPLOAD_MB (95).
Here a file goes up in parts of at most SAAS_UPLOAD_PART_MB (50), any order, a few at once, each with its SHA-256:

    POST   /api/uploads/sessions                 {name, size, part_size?, duration_s?}  -> 201 session
    GET    /api/uploads/sessions                 -> {sessions: [...]}  unfinished uploads, newest first
    GET    /api/uploads/sessions/{id}            -> session: state, part_size, part_count, received [{n, size_bytes, sha256}]
    PUT    /api/uploads/sessions/{id}/parts/{n}  raw bytes + X-Part-SHA256: <hex>  -> {n, size_bytes, sha256, duplicate}
    POST   /api/uploads/sessions/{id}/complete   {parts_sha256?: [hex, ...]}  -> 201 the upload, as POST /api/uploads
    DELETE /api/uploads/sessions/{id}            -> {ok}

The same routes sit under /api/v1 for API keys (scope jobs:write), with `POST /api/v1/uploads` for one-request files.

A part is streamed to its own temp file while it is hashed, refused the moment it passes its exact size, and checked
against the SHA-256 the client declared. Only then does it claim its slot: the (session, n) primary key of
upload_parts, so of two requests racing for one part exactly one writes it. The winner copies its bytes to their
offset (n x part_size) in the session's data file and fsyncs; the row turns `done`. A repeat of a part already held
is answered at once (same hash: 200, a different one: 409, nothing overwritten). Part 0 must start with the magic
bytes its extension promises, so a renamed file fails after one part, not after five gigabytes.

`complete` needs every part `done` (and, if sent, the client's list of part hashes to match), then runs the checks a
single upload gets (saas/jobs/uploads.py: magic bytes, ffprobe, duration, dimensions, bitrate) and turns the data file
into an ordinary Upload, so a job takes it by `upload_id` exactly as before. The parts were placed as they arrived, so
nothing is concatenated at the end: completion is a rename and an ffprobe. A refused file fails the session; a server
error (ffprobe missing, or slow: a probe timeout, at most MAX_PROBE_TIMEOUTS times) leaves it open, file and all, to
complete again. A session no part has reached yet lives EMPTY_TTL, and starting the same file again reuses it.

Limits: the plan's max_upload_mb under SAAS_MAX_UPLOAD_GB; SAAS_UPLOAD_QUOTA_GB per user (unfinished uploads count
at their full size, plus uploaded files not yet used up); a free-disk floor (SAAS_UPLOAD_DISK_RESERVE_GB) that counts
what unfinished uploads still owe; uploads.MAX_PENDING_UPLOADS shared with single uploads; a few parts streaming per
user and a ceiling for the whole server; per-user hourly rates. An upload with no new part for
SAAS_UPLOAD_SESSION_TTL_HOURS is deleted by the hourly retention sweep (`cleanup_abandoned`).
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import secrets
import shutil
import threading
from datetime import timedelta
from pathlib import Path
from typing import Optional

import anyio
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, insert, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.requests import ClientDisconnect

from ..auth import compat
from ..auth.deps import ApiPrincipal, require_api_key, require_user, require_verified_user
from ..auth.errors import ApiError, ApiRoute
from ..billing import catalog
from ..common import utcnow
from ..config import settings
from ..db import get_db
from ..models.core import User
from ..models.jobs import Upload
from ..models.uploads import LIVE_STATES, UploadPart, UploadSession
from . import storage, uploads

log = logging.getLogger("saas.jobs.chunked")

MiB = 1024 * 1024
GiB = 1024 * MiB
MIN_PART = 5 * MiB  # S3's floor too: smaller parts only multiply requests
MAX_PART_MB = 95  # one part is one request, and the edge refuses bodies over 100 MB
MAX_PARTS = 10_000
SHA_HEADER = "x-part-sha256"
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^ups_[0-9a-f]{32}$")
CLIENT_PARALLEL = 3  # what the browser runs, and what a session tells API clients to run
MAX_PARALLEL_PARTS = 4  # parts one user may stream at once in this process (a retry may overlap a dying request)
MAX_PARTS_STREAMING = 24  # parts streaming at once in this process, all users together
# B-S17 (2026-12-25 audit): these counters are PER-PROCESS. The caps above are therefore
# soft under N web workers (effective cap = value × workers). Production runs ONE web
# process (saas_serve) plus separate job workers that never stream uploads, so the caps
# hold as configured; if the web tier is ever scaled out, move _streaming/_inflight to
# the DB (a `receiving` session state) — see CRITIQUE.md B-S17.
SESSIONS_PER_HOUR = 20  # the "upload" bucket single uploads use too
PARTS_PER_HOUR = 3000  # 150 GB an hour at 50 MB parts
PART_IDLE_S = 120.0  # a part that stops sending this long is dropped, freeing its slot for the retry
_FLUSH_AT = MiB
PLACING_STALE = timedelta(minutes=10)  # a claim older than this died mid-copy (copies take seconds)
COMPLETING_STALE = timedelta(minutes=30)  # likewise a completion (a rename and one ffprobe)
KEEP_CLOSED = timedelta(days=7)  # finished, failed or abandoned session rows are kept this long, then deleted
EMPTY_TTL = timedelta(hours=2)  # a session no part has reached yet; the first part extends it to the full TTL
MAX_PROBE_TIMEOUTS = 3  # a file ffprobe can't read in time on this many completions is refused, not retried forever
ORPHAN_DIR_AGE_S = 3600

_streaming: dict[str, int] = {}  # user id -> parts streaming in this process
_streaming_lock = threading.Lock()
_create_lock = threading.Lock()


# ---- helpers --------------------------------------------------------------------------------------

def size_text(n_bytes: int) -> str:
    gb = n_bytes / GiB
    if gb >= 1:
        return f"{math.floor(gb * 10) / 10:g} GB"
    return f"{max(1, round(n_bytes / MiB))} MB"


def max_part_size() -> int:
    """SAAS_UPLOAD_PART_MB, kept under Cloudflare's 100 MB request-body limit whatever it is set to."""
    return max(MIN_PART, min(MAX_PART_MB, int(settings.upload_part_mb)) * MiB)


def session_dir(s: UploadSession) -> Path:
    if not _ID_RE.match(s.id or ""):
        raise ValueError("bad upload session id")
    return storage.uploads_dir(s.user_id) / ".sessions" / s.id


def data_path(s: UploadSession) -> Path:
    return session_dir(s) / "data.bin"


def _completion_tmp(s: UploadSession) -> Path:
    """The one temp a completion moves data.bin into, named by session so a stale completion can put it back."""
    return storage.uploads_dir(s.user_id) / f".{s.id}.part"


def _restore_data(s: UploadSession) -> None:
    """Put the data file back if a completion died after moving it to the temp (before ffprobe finished)."""
    tmp, data = _completion_tmp(s), data_path(s)
    try:
        if not tmp.is_file():
            return
        if not data.exists():
            data.parent.mkdir(parents=True, exist_ok=True)
            _move(tmp, data)
        else:
            tmp.unlink(missing_ok=True)
    except OSError:
        log.exception("upload session %s: could not restore the data file", s.id)


def part_length(s: UploadSession, n: int) -> int:
    if n < s.parts - 1:
        return int(s.part_size)
    return int(s.size_bytes - s.part_size * (s.parts - 1))


def _done_parts(db: Session, session_id: str) -> list[tuple[int, int, str]]:
    rows = (db.query(UploadPart.n, UploadPart.size_bytes, UploadPart.sha256)
            .filter(UploadPart.session_id == session_id, UploadPart.state == "done").order_by(UploadPart.n).all())
    return [(int(n), int(size), sha) for n, size, sha in rows]


def view(db: Session, s: UploadSession) -> dict:
    done = _done_parts(db, s.id)
    out = {"upload_session_id": s.id, "name": s.original_name, "size_bytes": int(s.size_bytes),
           "part_size": int(s.part_size), "part_count": int(s.parts), "state": s.state,
           "received": [{"n": n, "size_bytes": size, "sha256": sha} for n, size, sha in done],
           "received_bytes": sum(size for _, size, _ in done), "max_parallel": CLIENT_PARALLEL,
           "created_at": s.created_at.isoformat() if s.created_at else None,
           "expires_at": s.expires_at.isoformat() if s.expires_at else None,
           "upload_id": s.upload_id, "error": None}
    if s.state == "failed":
        out["error"] = {"code": s.error_code, "message": s.error_message}
    return out


def _get(db: Session, user_id: str, session_id: str) -> UploadSession:
    s = None
    if _ID_RE.match(session_id or ""):
        s = db.query(UploadSession).filter(UploadSession.id == session_id, UploadSession.user_id == user_id).one_or_none()
    if s is None:
        raise ApiError(404, "not_found", "Upload not found.")
    return s


def _closed_error(s: UploadSession) -> ApiError:
    if s.state == "complete":
        return ApiError(409, "upload_complete", "That upload is already finished.", upload_id=s.upload_id)
    if s.state == "failed":
        return ApiError(409, "upload_failed", s.error_message or "That upload was refused.", reason=s.error_code)
    if s.state == "completing":
        return ApiError(409, "upload_completing", "That upload is being checked.", headers={"Retry-After": "3"})
    return ApiError(410, "upload_expired", "That upload has expired. Start it again.")


def _remove_dir(s: UploadSession) -> None:
    try:
        storage.remove_tree(session_dir(s))
    except ValueError:
        pass


def _close(db: Session, s: UploadSession, state: str, code: Optional[str] = None, message: Optional[str] = None) -> None:
    """End a session: its files and part rows go, the row stays (KEEP_CLOSED) to answer late requests."""
    now = utcnow()
    s.state = state
    s.updated_at = now
    if code:
        s.error_code = code[:40]
        s.error_message = (message or "")[:300]
    db.execute(delete(UploadPart).where(UploadPart.session_id == s.id))
    db.commit()
    try:
        _completion_tmp(s).unlink(missing_ok=True)
    except (OSError, ValueError):
        pass
    _remove_dir(s)


def quota_used(db: Session, user_id: str) -> int:
    """Bytes this user holds or has asked for: unfinished uploads at their full size, plus uploaded files on disk."""
    live = (db.query(func.coalesce(func.sum(UploadSession.size_bytes), 0))
            .filter(UploadSession.user_id == user_id, UploadSession.state.in_(LIVE_STATES)).scalar())
    files = (db.query(func.coalesce(func.sum(Upload.size_bytes), 0))
             .filter(Upload.user_id == user_id, Upload.deleted_at.is_(None)).scalar())
    return int(live or 0) + int(files or 0)


def _owed_bytes(db: Session) -> int:
    """What every unfinished upload, all users, has yet to write to disk."""
    total = (db.query(func.coalesce(func.sum(UploadSession.size_bytes), 0))
             .filter(UploadSession.state == "open").scalar())
    have = (db.query(func.coalesce(func.sum(UploadPart.size_bytes), 0))
            .join(UploadSession, UploadSession.id == UploadPart.session_id)
            .filter(UploadSession.state == "open").scalar())
    return max(0, int(total or 0) - int(have or 0))


def free_disk_bytes() -> Optional[int]:
    try:
        return shutil.disk_usage(storage.root()).free
    except OSError:
        return None


# ---- create -----------------------------------------------------------------------------------------

class SessionIn(BaseModel):
    model_config = {"extra": "forbid"}

    name: str = Field(min_length=1, max_length=400)
    size: int = Field(ge=1)
    part_size: Optional[int] = Field(default=None, ge=1)
    duration_s: Optional[float] = Field(default=None, ge=0)  # the browser's reading; ffprobe decides at the end


def create_session(db: Session, user: User, body: SessionIn, via: str = "web") -> UploadSession:
    feats = catalog.features_for(db, user)
    original = uploads.clean_name(body.name)
    ext = uploads.check_extension(original)
    cap = uploads.plan_cap_mb(feats) * MiB
    if body.size > cap:
        raise ApiError(413, "upload_too_large", f"Files can be up to {size_text(cap)} on your plan.", max_bytes=cap)
    max_s = int(feats.get("max_source_minutes", 30)) * 60
    if body.duration_s and body.duration_s > max_s:
        raise ApiError(400, "source_too_long", f"Videos can be up to {max_s // 60} minutes on your plan.",
                       duration_s=body.duration_s)
    part_size = max_part_size() if body.part_size is None else int(body.part_size)
    if not MIN_PART <= part_size <= max_part_size():
        raise ApiError(400, "invalid_part_size",
                       f"Parts must be {MIN_PART // MiB} to {max_part_size() // MiB} MB.",
                       min_part_size=MIN_PART, max_part_size=max_part_size())
    parts = math.ceil(body.size / part_size)
    if parts > MAX_PARTS:
        raise ApiError(400, "invalid_part_size", f"Use bigger parts: at most {MAX_PARTS} per file.",
                       max_parts=MAX_PARTS)
    with _create_lock:  # count-then-insert, so two quick requests can't both take the last slot
        # The same file started again (a create whose answer was lost, a second try, a reload before any part):
        # its empty session is reused, so starts that never sent a byte can't pile up against the quota.
        for old in (db.query(UploadSession).filter(UploadSession.user_id == user.id, UploadSession.state == "open",
                                                   UploadSession.size_bytes == int(body.size),
                                                   UploadSession.original_name == original)
                    .order_by(UploadSession.created_at.desc()).limit(5).all()):
            # Reuse only a truly empty session: any part row (a `placing` one included) means a client is
            # already writing into it, and resetting the layout would drop that part (#197).
            if (data_path(old).is_file()
                    and db.query(UploadPart.session_id).filter(UploadPart.session_id == old.id).first() is None):
                now = utcnow()
                if old.expires_at is not None and old.expires_at < now:
                    # #25: an expired session is never revived: end it (frees quota, late parts get 410), start fresh.
                    _close(db, old, "expired", "upload_expired", "That upload has expired. Start it again.")
                    continue
                old.part_size, old.parts, old.updated_at, old.expires_at = part_size, parts, now, now + EMPTY_TTL
                db.commit()
                return old
        if uploads.pending_uploads(db, user.id) >= uploads.MAX_PENDING_UPLOADS:
            raise ApiError(429, "too_many_uploads", "You have too many unused uploads. Start a job or delete some first.")
        quota = int(settings.upload_quota_gb * GiB)
        size = int(body.size)
        with uploads._inflight_lock:
            # #214/#228: in-flight single-request uploads and same-size creates hold quota/disk headroom not
            # yet visible in DB rows. Check and reserve atomically so a concurrent receive() sees this
            # session's full declared size until it commits (released in the finally below); DB rows are
            # read in the same critical section so a receive() commit+release can't slip between the reads.
            used = quota_used(db, user.id)
            free = free_disk_bytes()
            owed = _owed_bytes(db) if free is not None else 0
            inflight_quota = uploads._quota_reserved(user.id)
            inflight_bytes = sum(uploads._inflight_bytes.values())
            held = used + inflight_quota
            if held + size > quota:
                raise ApiError(413, "upload_quota",
                               f"Your uploads already hold {size_text(held)} of your {size_text(quota)}. "
                               "Start a job with one or delete one first.", used_bytes=held, quota_bytes=quota)
            if free is not None and free - owed - inflight_bytes - size < settings.upload_disk_reserve_gb * GiB:
                log.warning("upload refused: %s free, %s asked; SAAS_UPLOAD_DISK_RESERVE_GB=%s", free, size,
                            settings.upload_disk_reserve_gb)
                raise ApiError(507, "storage_full", "Uploads are full right now. Try again later, or paste a link.")
            uploads._inflight_bytes[user.id] = uploads._inflight_bytes.get(user.id, 0) + size
            uploads._inflight_quota[user.id] = uploads._inflight_quota.get(user.id, 0) + size
        try:
            now = utcnow()
            s = UploadSession(user_id=user.id, original_name=original, ext=ext, size_bytes=size,
                              part_size=part_size, parts=parts, state="open", via=via, created_at=now, updated_at=now,
                              expires_at=now + EMPTY_TTL)
            db.add(s)
            db.flush()
            folder = session_dir(s)
            folder.mkdir(parents=True, exist_ok=True)
            # Parts are written into this file at their offsets, so it exists before the first one: two parts creating it
            # at once would truncate each other.
            data_path(s).open("wb").close()
            db.commit()
        finally:
            with uploads._inflight_lock:
                for counter in (uploads._inflight_bytes, uploads._inflight_quota):
                    left = counter.get(user.id, 0) - size
                    if left > 0:
                        counter[user.id] = left
                    else:
                        counter.pop(user.id, None)
    return s


# ---- parts ------------------------------------------------------------------------------------------

def _part_answer(db: Session, s: UploadSession, n: int, size: int, sha: str, duplicate: bool) -> dict:
    received = (db.query(func.count()).select_from(UploadPart)
                .filter(UploadPart.session_id == s.id, UploadPart.state == "done").scalar())
    return {"upload_session_id": s.id, "n": n, "size_bytes": size, "sha256": sha, "duplicate": duplicate,
            "received_count": int(received or 0), "part_count": int(s.parts)}


def _claimed(db: Session, s: UploadSession, n: int, digest: str, size: int) -> Optional[dict]:
    """None when part n is free to take; else the answer for a request repeating it (or an ApiError)."""
    row = (db.query(UploadPart.state, UploadPart.sha256, UploadPart.created_at)
           .filter(UploadPart.session_id == s.id, UploadPart.n == n).one_or_none())
    if row is None:
        return None
    state, sha, created = row
    if state == "done":
        if sha == digest:
            return _part_answer(db, s, n, size, sha, duplicate=True)
        raise ApiError(409, "part_conflict", f"Part {n} was already received with different contents.", n=n)
    if created is not None and utcnow() - created < PLACING_STALE:
        raise ApiError(409, "part_in_progress", f"Part {n} is being saved. Check again in a moment.", n=n,
                       headers={"Retry-After": "2"})
    db.execute(delete(UploadPart).where(UploadPart.session_id == s.id, UploadPart.n == n, UploadPart.state == "placing"))
    db.commit()
    return None


async def _stream_part(request: Request, folder: Path, n: int, expected: int, digest: str) -> Path:
    """The request body into a temp file, hashed on the way; the exact size and the declared SHA-256 or an ApiError."""
    tmp = folder / f"{n}.{secrets.token_hex(8)}.tmp"
    hasher = hashlib.sha256()
    ok = False
    fh = open(tmp, "wb")

    def _write(data: bytes) -> None:
        hasher.update(data)
        fh.write(data)

    try:
        written = 0
        buf = bytearray()
        stream = request.stream().__aiter__()
        # B-M2 (2026-12-25 audit): a TOTAL deadline around the whole part. The per-chunk idle
        # timeout alone lets a client drip 1 byte/119s forever, holding a streaming slot.
        # Floor 10 min; scales with expected size at a gentle 10 KiB/s so slow links still finish.
        total_deadline_s = max(600.0, expected / 10240.0)
        try:
          with anyio.fail_after(total_deadline_s):
            while True:
                try:
                    with anyio.fail_after(PART_IDLE_S):
                        chunk = await stream.__anext__()
                except StopAsyncIteration:
                    break
                if not chunk:
                    continue
                written += len(chunk)
                if written > expected:
                    raise ApiError(413, "part_too_large", f"Part {n} is {expected} bytes; more arrived.",
                                   n=n, expected_bytes=expected)
                buf += chunk
                if len(buf) >= _FLUSH_AT:
                    data = bytes(buf)
                    buf.clear()
                    await anyio.to_thread.run_sync(_write, data)
            if buf:
                await anyio.to_thread.run_sync(_write, bytes(buf))
        except TimeoutError:
            raise ApiError(408, "upload_interrupted", "That part stalled. Send it again.", n=n)
        except ClientDisconnect:
            raise ApiError(400, "upload_interrupted", "That part was interrupted. Send it again.", n=n)
        finally:
            fh.close()
        if written != expected:
            raise ApiError(400, "part_size_mismatch", f"Part {n} is {expected} bytes; {written} arrived.",
                           n=n, expected_bytes=expected, received_bytes=written)
        if hasher.hexdigest() != digest:
            raise ApiError(400, "checksum_mismatch", f"Part {n} arrived damaged. Send it again.", n=n)
        ok = True
        return tmp
    finally:
        if not fh.closed:
            fh.close()
        if not ok:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def _place(tmp: Path, data: Path, offset: int, length: int) -> None:
    """Copy a verified part to its offset in the data file and make it durable before the row says `done`."""
    with open(tmp, "rb") as src, open(data, "r+b") as dst:
        dst.seek(offset)
        left = length
        while left:
            chunk = src.read(min(_FLUSH_AT, left))
            if not chunk:
                raise OSError("part shorter than its verified length")
            dst.write(chunk)
            left -= len(chunk)
        dst.flush()
        os.fsync(dst.fileno())


async def receive_part(request: Request, db: Session, user: User, session_id: str, n: int) -> dict:
    s = _get(db, user.id, session_id)
    if s.state == "open" and s.expires_at is not None and s.expires_at < utcnow():
        _close(db, s, "expired", "upload_expired", "That upload has expired. Start it again.")
        raise _closed_error(s)
    if s.state != "open":
        raise _closed_error(s)
    if not 0 <= n < s.parts:
        raise ApiError(400, "invalid_part", f"Part numbers run from 0 to {s.parts - 1}.", part_count=s.parts)
    expected = part_length(s, n)
    digest = (request.headers.get(SHA_HEADER) or "").strip().lower()
    if not _SHA_RE.match(digest):
        raise ApiError(400, "checksum_required", "Send the part's SHA-256, in hex, as the X-Part-SHA256 header.")
    repeat = _claimed(db, s, n, digest, expected)
    if repeat is not None:
        return repeat
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) != expected:
        raise ApiError(400, "part_size_mismatch", f"Part {n} is {expected} bytes.", n=n, expected_bytes=expected)
    db.commit()  # hold no transaction open while the body streams (minutes on a slow connection)
    with _streaming_lock:
        if sum(_streaming.values()) >= MAX_PARTS_STREAMING:
            raise ApiError(503, "busy", "Lots of uploads right now. Trying again shortly.", headers={"Retry-After": "10"})
        if _streaming.get(user.id, 0) >= MAX_PARALLEL_PARTS:
            raise ApiError(429, "too_many_parts", f"Send at most {MAX_PARALLEL_PARTS} parts at once.",
                           headers={"Retry-After": "5"})
        _streaming[user.id] = _streaming.get(user.id, 0) + 1
    try:
        folder = session_dir(s)
        if not data_path(s).is_file():
            raise ApiError(410, "upload_expired", "That upload has expired. Start it again.")
        tmp = await _stream_part(request, folder, n, expected, digest)
        try:
            return await _keep_part(db, s, n, expected, digest, tmp)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
    finally:
        with _streaming_lock:
            left = _streaming.get(user.id, 1) - 1
            if left > 0:
                _streaming[user.id] = left
            else:
                _streaming.pop(user.id, None)


async def _keep_part(db: Session, s: UploadSession, n: int, size: int, digest: str, tmp: Path) -> dict:
    if n == 0:
        with open(tmp, "rb") as f:
            head = f.read(16)
        try:
            uploads.check_magic(head, s.ext)
        except ApiError as exc:
            db.refresh(s)
            if s.state == "open":
                _close(db, s, "failed", exc.code, exc.message)
            raise
    try:
        db.execute(insert(UploadPart).values(session_id=s.id, n=n, size_bytes=size, sha256=digest, state="placing",
                                             created_at=utcnow()))
        db.commit()
    except IntegrityError:
        db.rollback()  # another request took part n while this one streamed
        repeat = _claimed(db, s, n, digest, size)
        if repeat is not None:
            return repeat
        raise ApiError(409, "part_in_progress", f"Part {n} is being saved. Check again in a moment.", n=n,
                       headers={"Retry-After": "2"})
    kept = False
    try:
        try:
            await anyio.to_thread.run_sync(_place, tmp, data_path(s), n * int(s.part_size), size)
        except FileNotFoundError:
            raise ApiError(410, "upload_expired", "That upload has expired. Start it again.")
        now = utcnow()
        # The session must still be open: a DELETE or the sweep may have ended it while this part streamed.
        alive = db.execute(update(UploadSession).where(UploadSession.id == s.id, UploadSession.state == "open")
                           .values(updated_at=now, expires_at=now + timedelta(hours=settings.upload_session_ttl_hours)))
        if alive.rowcount != 1:
            db.rollback()
            db.refresh(s)
            raise _closed_error(s)
        db.execute(update(UploadPart).where(UploadPart.session_id == s.id, UploadPart.n == n).values(state="done"))
        db.commit()
        kept = True
    finally:
        if not kept:
            db.rollback()
            db.execute(delete(UploadPart).where(UploadPart.session_id == s.id, UploadPart.n == n,
                                                UploadPart.state == "placing"))
            db.commit()
    return _part_answer(db, s, n, size, digest, duplicate=False)


# ---- complete / abort ---------------------------------------------------------------------------------

class CompleteIn(BaseModel):
    model_config = {"extra": "forbid"}

    parts_sha256: Optional[list[str]] = Field(default=None, max_length=MAX_PARTS)


async def complete(db: Session, user: User, session_id: str, body: Optional[CompleteIn]) -> Upload:
    s = _get(db, user.id, session_id)
    if s.state == "complete":
        up = db.get(Upload, s.upload_id) if s.upload_id else None
        if up is None or up.deleted_at is not None:
            raise _closed_error(s)  # already finished: name the upload instead of 404
        return up  # a repeat (the first answer was lost): the same upload, never a second one
    if s.state == "completing" and s.updated_at is not None and utcnow() - s.updated_at >= COMPLETING_STALE:
        _restore_data(s)  # the request that started it died: put its moved data back first
        s.state = "open"
        db.commit()
    if s.state == "open" and s.expires_at is not None and s.expires_at < utcnow():
        _close(db, s, "expired", "upload_expired", "That upload has expired. Start it again.")
        raise _closed_error(s)
    if s.state != "open":
        raise _closed_error(s)
    done = _done_parts(db, s.id)
    if len(done) != s.parts:
        have = {n for n, _, _ in done}
        missing = [n for n in range(s.parts) if n not in have]
        raise ApiError(409, "parts_missing", f"{len(missing)} of {s.parts} parts haven't arrived yet.",
                       missing=missing[:100], missing_count=len(missing))
    if body is not None and body.parts_sha256 is not None:
        theirs = [str(x).strip().lower() for x in body.parts_sha256]
        ours = [sha for _, _, sha in done]
        if theirs != ours:
            bad = [i for i in range(max(len(theirs), len(ours)))
                   if i >= len(theirs) or i >= len(ours) or theirs[i] != ours[i]]
            raise ApiError(400, "checksum_mismatch", "Those part hashes don't match the parts received.",
                           mismatched=bad[:100])
    claim = db.execute(update(UploadSession).where(UploadSession.id == s.id, UploadSession.state == "open")
                       .values(state="completing", updated_at=utcnow()))
    db.commit()
    if claim.rowcount != 1:
        db.refresh(s)
        raise _closed_error(s)
    # From the claim on, every way out finishes, fails the session for good or reopens it: nothing may leave it
    # `completing`, the state the browser waits on.
    data = data_path(s)
    # Into the uploads folder under a deterministic temp name, so a stale completion can restore it.
    tmp = _completion_tmp(s)
    try:
        db.refresh(s)
        try:
            size = data.stat().st_size
        except OSError:
            size = -1
        if size != s.size_bytes:
            log.error("upload session %s: data file is %s bytes, expected %s", s.id, size, s.size_bytes)
            raise ApiError(500, "upload_corrupt", "Part of that file went missing. Upload it again.")
        feats = catalog.features_for(db, user)
        _move(data, tmp)
        ext, info = await uploads.inspect(tmp, s.original_name)
        up = uploads.accept(db, user, tmp, s.original_name, ext, int(s.size_bytes), info, feats, commit=False)
    except ApiError as exc:
        db.rollback()
        db.refresh(s)
        timeouts = int(s.probe_timeouts or 0) + (exc.code == "probe_timeout")
        if exc.status < 500 or exc.code == "upload_corrupt" or timeouts >= MAX_PROBE_TIMEOUTS:
            tmp.unlink(missing_ok=True)
            _close(db, s, "failed", exc.code, exc.message)
        else:
            s.probe_timeouts = timeouts
            _reopen(db, s, tmp, data)
        raise
    except BaseException:
        db.rollback()
        _reopen(db, s, tmp, data)
        raise
    now = utcnow()
    s.state = "complete"
    s.upload_id = up.id
    s.completed_at = now
    s.updated_at = now
    db.execute(delete(UploadPart).where(UploadPart.session_id == s.id))
    db.commit()
    _remove_dir(s)
    return up


def _move(src: Path, dst: Path) -> None:
    os.replace(src, dst)


def _reopen(db: Session, s: UploadSession, tmp: Path, data: Path) -> None:
    """A server-side failure while checking the file: put it back and let the client complete again."""
    try:
        if tmp.exists():
            _move(tmp, data)
    except OSError:
        log.exception("upload session %s: could not put the data file back", s.id)
    db.execute(update(UploadSession).where(UploadSession.id == s.id, UploadSession.state == "completing")
               .values(state="open", updated_at=utcnow(), probe_timeouts=int(s.probe_timeouts or 0)))
    db.commit()


def abort(db: Session, user_id: str, session_id: str) -> None:
    s = _get(db, user_id, session_id)
    if s.state == "completing" and s.updated_at is not None and utcnow() - s.updated_at < COMPLETING_STALE:
        raise _closed_error(s)
    if s.state in LIVE_STATES:
        _close(db, s, "aborted")


def list_open(db: Session, user_id: str) -> list[UploadSession]:
    return (db.query(UploadSession).filter(UploadSession.user_id == user_id, UploadSession.state.in_(LIVE_STATES))
            .order_by(UploadSession.updated_at.desc()).limit(10).all())


# ---- cleanup (hourly, from service.cleanup_retention; runs in a render worker process) ---------------

def cleanup_abandoned(db: Session) -> dict:
    """Delete unfinished uploads nobody has added to for SAAS_UPLOAD_SESSION_TTL_HOURS, release completions that
    died, drop old session rows, and remove leftover folders and temp files. Live sessions are never touched."""
    import time as _time

    now = utcnow()
    out = {"expired": 0, "released": 0, "rows": 0, "orphans": 0}
    # Drain every expired/stale session, oldest first, in bounded batches (#140): one batch of 500 per sweep
    # left the rest waiting for the next hour (or starving behind the same unordered rows).
    while True:
        batch = (db.query(UploadSession).filter(UploadSession.state == "open", UploadSession.expires_at < now)
                 .order_by(UploadSession.expires_at).limit(500).all())
        if not batch:
            break
        for s in batch:
            _close(db, s, "expired")
            out["expired"] += 1
    while True:
        batch = (db.query(UploadSession).filter(UploadSession.state == "completing",
                                                UploadSession.updated_at < now - COMPLETING_STALE)
                 .order_by(UploadSession.updated_at).limit(500).all())
        if not batch:
            break
        for s in batch:
            _restore_data(s)
            if s.expires_at < now:
                _close(db, s, "expired")
                out["expired"] += 1
            else:
                s.state = "open"
                s.updated_at = now
                db.commit()
                out["released"] += 1
    old = [sid for (sid,) in db.query(UploadSession.id).filter(UploadSession.state.notin_(LIVE_STATES),
                                                                 UploadSession.updated_at < now - KEEP_CLOSED)
           .limit(1000).all()]
    if old:
        db.execute(delete(UploadPart).where(UploadPart.session_id.in_(old)))
        db.execute(delete(UploadSession).where(UploadSession.id.in_(old)))
        db.commit()
        out["rows"] = len(old)
    live = {sid for (sid,) in db.query(UploadSession.id).filter(UploadSession.state.in_(LIVE_STATES)).all()}
    root = storage.root()
    for folder in root.glob("*/uploads/.sessions/*"):
        try:
            if folder.name not in live and _time.time() - folder.stat().st_mtime > ORPHAN_DIR_AGE_S:
                storage.remove_tree(folder)
                out["orphans"] += 1
        except OSError:
            pass
    part_age_s = uploads.part_sweep_age_s()  # #230: never sweep a temp a live stream could still own
    for stale in root.glob("*/uploads/.*.part"):  # a single upload or a completion that died mid-way
        try:
            # A live session's completion temp is named by its session id: an old upload's data may predate
            # the sweep, but the completion is using it right now (#137). An active single-request stream temp
            # in this process is skipped too (#216); one in another process can't be seen here, so a temp must
            # also be older than the longest legal single-upload stream deadline (#230).
            if stale.is_file() and stale.stem.lstrip(".") not in live and stale not in uploads._active_temps and \
                    _time.time() - stale.stat().st_mtime > part_age_s:
                stale.unlink()
                out["orphans"] += 1
        except OSError:
            pass
    return out


# ---- routes -------------------------------------------------------------------------------------------

router = APIRouter(route_class=ApiRoute)


@router.post("/api/uploads/sessions", status_code=201)
def create_route(body: SessionIn, request: Request, user: User = Depends(require_verified_user),
                 db: Session = Depends(get_db)):
    compat.rate_limit(request, "upload", SESSIONS_PER_HOUR, 3600, key=f"user:{user.id}")
    return view(db, create_session(db, user, body, via="web"))


@router.get("/api/uploads/sessions")
def list_route(user: User = Depends(require_user), db: Session = Depends(get_db)):
    return {"sessions": [view(db, s) for s in list_open(db, user.id)]}


@router.get("/api/uploads/sessions/{session_id}")
def get_route(session_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    s = _get(db, user.id, session_id)
    out = view(db, s)
    if s.state == "complete" and s.upload_id:
        up = db.get(Upload, s.upload_id)
        out["upload"] = uploads.public(up) if up is not None and up.deleted_at is None else None
    return out


@router.put("/api/uploads/sessions/{session_id}/parts/{n}")
async def part_route(session_id: str, n: int, request: Request, user: User = Depends(require_verified_user),
                     db: Session = Depends(get_db)):
    compat.rate_limit(request, "upload_part", PARTS_PER_HOUR, 3600, key=f"user:{user.id}")
    return await receive_part(request, db, user, session_id, n)


@router.post("/api/uploads/sessions/{session_id}/complete", status_code=201)
async def complete_route(session_id: str, body: Optional[CompleteIn] = None,
                         user: User = Depends(require_verified_user), db: Session = Depends(get_db)):
    up = await complete(db, user, session_id, body)
    return {**uploads.public(up), "upload_session_id": session_id}


@router.delete("/api/uploads/sessions/{session_id}")
def delete_route(session_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    abort(db, user.id, session_id)
    return {"ok": True}


# ---- the same, for API keys ----------------------------------------------------------------------------

v1_router = APIRouter(prefix="/api/v1", route_class=ApiRoute)
_write = require_api_key("jobs:write")
_read = require_api_key("jobs:read")


@v1_router.post("/uploads", status_code=201)
async def v1_upload(request: Request, p: ApiPrincipal = Depends(_write), db: Session = Depends(get_db)):
    compat.rate_limit(request, "upload", SESSIONS_PER_HOUR, 3600, key=f"user:{p.user_id}")
    return uploads.public(await uploads.receive(request, db, p.user))


@v1_router.delete("/uploads/{upload_id}")
def v1_delete_upload(upload_id: str, p: ApiPrincipal = Depends(_write), db: Session = Depends(get_db)):
    up = (db.query(Upload).filter(Upload.id == upload_id, Upload.user_id == p.user_id, Upload.deleted_at.is_(None))
          .one_or_none())
    if up is None:
        raise ApiError(404, "not_found", "Upload not found.")
    # Deletion means deletion, job-attached or not (universe-05 F4): the bytes go now; a job that
    # later reads them fails source_unavailable refunded instead of orphaning the file forever.
    storage.remove_file(up.path)
    up.deleted_at = utcnow()
    db.commit()
    return {"ok": True}


@v1_router.post("/uploads/sessions", status_code=201)
def v1_create(body: SessionIn, request: Request, p: ApiPrincipal = Depends(_write), db: Session = Depends(get_db)):
    compat.rate_limit(request, "upload", SESSIONS_PER_HOUR, 3600, key=f"user:{p.user_id}")
    return view(db, create_session(db, p.user, body, via="api"))


@v1_router.get("/uploads/sessions")
def v1_list(p: ApiPrincipal = Depends(_read), db: Session = Depends(get_db)):
    return {"sessions": [view(db, s) for s in list_open(db, p.user_id)]}


@v1_router.get("/uploads/sessions/{session_id}")
def v1_get(session_id: str, p: ApiPrincipal = Depends(_read), db: Session = Depends(get_db)):
    s = _get(db, p.user_id, session_id)
    out = view(db, s)
    if s.state == "complete" and s.upload_id:
        up = db.get(Upload, s.upload_id)
        out["upload"] = uploads.public(up) if up is not None and up.deleted_at is None else None
    return out


@v1_router.put("/uploads/sessions/{session_id}/parts/{n}")
async def v1_part(session_id: str, n: int, request: Request, p: ApiPrincipal = Depends(_write),
                  db: Session = Depends(get_db)):
    compat.rate_limit(request, "upload_part", PARTS_PER_HOUR, 3600, key=f"user:{p.user_id}")
    return await receive_part(request, db, p.user, session_id, n)


@v1_router.post("/uploads/sessions/{session_id}/complete", status_code=201)
async def v1_complete(session_id: str, body: Optional[CompleteIn] = None, p: ApiPrincipal = Depends(_write),
                      db: Session = Depends(get_db)):
    up = await complete(db, p.user, session_id, body)
    return {**uploads.public(up), "upload_session_id": session_id}


@v1_router.delete("/uploads/sessions/{session_id}")
def v1_abort(session_id: str, p: ApiPrincipal = Depends(_write), db: Session = Depends(get_db)):
    abort(db, p.user_id, session_id)
    return {"ok": True}
