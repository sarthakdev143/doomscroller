"""Streamed video uploads: `POST /api/uploads`, multipart with one file field named `file`.

FastAPI's UploadFile would spool the whole body before our code ran, so the body is parsed here,
chunk by chunk, with python-multipart's streaming parser, written straight to a temp file and
aborted the moment it passes the plan's cap (`stream_file`, shared with the brand-kit uploads). Then,
before anything else sees the file: extension allowlist -> magic bytes -> ffprobe (file protocol and
container whitelist only) -> a video stream, a duration within the plan's limit, sane dimensions, and
a plausible bitrate (a 1 MB file that claims ten hours is refused). Accepted files get a random name
under SAAS_DATA_DIR/<user_id>/uploads/.

One request carries at most SAAS_MAX_UPLOAD_MB (95 behind Cloudflare's free plan, which refuses bodies over 100 MB).
Bigger files go up in parts through saas/jobs/chunked.py, which ends in the same `inspect` and `_accept` as here.
"""
from __future__ import annotations

import logging
import math
import os
import re
import unicodedata
import secrets
import threading
from datetime import timedelta
from pathlib import Path
from typing import Optional

import anyio
from fastapi import Request
from python_multipart.multipart import MultipartParser, parse_options_header
from sqlalchemy.orm import Session
from starlette.requests import ClientDisconnect

from ..auth.errors import ApiError
from ..billing import catalog
from ..common import utcnow
from ..config import settings
from ..models.core import User
from ..models.jobs import Upload
from . import probe, storage

log = logging.getLogger("saas.jobs.uploads")

ALLOWED_EXTENSIONS = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi"}
MAX_DIMENSION = 8192
MIN_BYTES_PER_SECOND = 2_000  # ~16 kbit/s: below this a long "video" is a crafted header, not footage
MAX_PENDING_UPLOADS = 10
_FLUSH_AT = 1024 * 1024
_OTHER_PARTS_CAP = 64 * 1024
# The multipart parser (python-multipart <0.0.27) puts no bound on part headers, preamble or epilogue
# (CVE-2026-42561, CVE-2026-40347), so this module bounds them itself: header bytes, parts, and every byte read.
_HEADER_CAP = 16 * 1024
_MAX_PARTS = 16
_SLACK = 256 * 1024  # boundaries, a preamble, an epilogue
_inflight: dict[str, int] = {}  # user id -> uploads still streaming in this process
_inflight_bytes: dict[str, int] = {}  # user id -> full disk reserve by those uploads (#47)
_inflight_quota: dict[str, int] = {}  # user id -> quota reserve: declared bytes, or streamed clamped headroom (#213)
_active_temps: set[Path] = set()  # single-request .part temps currently streaming, never swept (#216)
# B-S17 (2026-12-25 audit): per-process counter — the pending cap is exact only for the
# single web process production runs; see saas/jobs/chunked.py note and CRITIQUE.md B-S17.
_inflight_lock = threading.Lock()


class _TooLarge(Exception):
    pass


class _BadMultipart(Exception):
    pass


def sniff_container(head: bytes) -> Optional[str]:
    """'mp4' | 'matroska' | 'avi' from the first bytes, else None."""
    if len(head) >= 12 and head[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"):
        return "mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    return None


_EXT_FAMILY = {".mp4": "mp4", ".m4v": "mp4", ".mov": "mp4", ".mkv": "matroska", ".webm": "matroska", ".avi": "avi"}

PART_SWEEP_MARGIN_S = 300.0  # clock/scheduling slack over the longest legal stream (#230)


def stream_deadline_s(cap: int) -> float:
    """Total deadline for one streamed body capped at `cap` bytes (B-M2): 10 min floor, ~10 KiB/s above."""
    return max(600.0, (max(1, int(cap)) + _OTHER_PARTS_CAP) / 10240.0)


def part_sweep_age_s(cap_bytes: Optional[int] = None) -> float:
    """#230: minimum age before an unowned `.part` temp may be swept by another process. A single upload
    (cap <= settings.max_upload_mb) may legally stream for stream_deadline_s(cap), and its temp's mtime is
    never older than that while the request is alive, so the sweep waits out the deadline for the largest
    configured cap plus margin; 6h floor as before. At the documented 95 MB prod cap, ~2.7h < 6h."""
    cap = max(1, int(settings.max_upload_mb)) * 1024 * 1024 if cap_bytes is None else int(cap_bytes)
    return max(6 * 3600.0, stream_deadline_s(cap) + PART_SWEEP_MARGIN_S)


def clean_name(raw: str, default: str = "video") -> str:
    """A safe display/file name. Keeps letters and digits of every script together with their combining marks
    (Devanagari vowel signs and viramas are marks, not letters: replacing them turned "वीडियो" into "व_ड_य_"),
    plus . - space ( ) _; anything else (separators, control characters) becomes "_"."""
    base = os.path.basename(unicodedata.normalize("NFC", raw).replace("\\", "/"))
    base = "".join(c if (c.isalnum() or c in "._- ()" or unicodedata.category(c) in ("Mn", "Mc", "Me")) else "_"
                   for c in base)
    base = re.sub(r"_{2,}", "_", base).strip(" .")
    return base[:200] or default


async def stream_file(request: Request, folder: Path, cap: int, too_large_message: str) -> tuple[Path, str, int]:
    """Stream the multipart field `file` to a temp file in `folder`, aborting past `cap` bytes.

    Returns (temp path, client filename, size). The temp file is deleted on any failure; on success
    the caller owns it (and must move or delete it).
    """
    ctype, params = parse_options_header(request.headers.get("content-type", ""))
    boundary = params.get(b"boundary")
    if ctype != b"multipart/form-data" or not boundary or len(boundary) > 200:
        raise ApiError(415, "multipart_required", "Upload as multipart/form-data with a 'file' field.")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > cap + _OTHER_PARTS_CAP:
        raise ApiError(413, "upload_too_large", too_large_message)

    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".{secrets.token_hex(16)}.part"
    state: dict = {"headers": {}, "field": b"", "value": b"", "is_file": False, "written": 0, "filename": None,
                   "seen_file": False, "buf": bytearray(), "other_bytes": 0, "header_bytes": 0, "parts": 0}

    def _header_bytes(n: int) -> None:
        state["header_bytes"] += n
        if state["header_bytes"] > _HEADER_CAP:
            raise _BadMultipart()

    def on_part_begin() -> None:
        state["headers"] = {}
        state["is_file"] = False
        state["parts"] += 1
        if state["parts"] > _MAX_PARTS:
            raise _BadMultipart()

    def on_header_field(data: bytes, start: int, end: int) -> None:
        _header_bytes(end - start)
        state["field"] += data[start:end]

    def on_header_value(data: bytes, start: int, end: int) -> None:
        _header_bytes(end - start)
        state["value"] += data[start:end]

    def on_header_end() -> None:
        state["headers"][state["field"].decode("latin-1").lower()] = state["value"]
        state["field"], state["value"] = b"", b""

    def on_headers_finished() -> None:
        disp, opts = parse_options_header(state["headers"].get("content-disposition", b""))
        if disp == b"form-data" and opts.get(b"name") == b"file" and b"filename" in opts and not state["seen_file"]:
            state["is_file"] = True
            state["seen_file"] = True
            state["filename"] = opts[b"filename"].decode("utf-8", "replace")

    def on_part_data(data: bytes, start: int, end: int) -> None:
        n = end - start
        if state["is_file"]:
            state["written"] += n
            if state["written"] > cap:
                raise _TooLarge()
            state["buf"] += data[start:end]
        else:
            state["other_bytes"] += n
            if state["other_bytes"] > _OTHER_PARTS_CAP:
                raise _TooLarge()

    ok = False
    fh = open(tmp, "wb")
    _active_temps.add(tmp)
    try:
        parser = MultipartParser(boundary, callbacks={
            "on_part_begin": on_part_begin, "on_header_field": on_header_field, "on_header_value": on_header_value,
            "on_header_end": on_header_end, "on_headers_finished": on_headers_finished,
            "on_part_data": on_part_data,
        })

        async def flush() -> None:
            if state["buf"]:
                chunk = bytes(state["buf"])
                state["buf"].clear()
                await anyio.to_thread.run_sync(fh.write, chunk)

        try:
            total = 0
            # B-M2 (2026-12-25 audit): total deadline for the whole upload (same shape as chunked
            # parts): a drip-feed must not hold this request — and its temp file — forever.
            # Floor 10 min; ~10 KiB/s above that so slow links still finish.
            deadline_s = stream_deadline_s(cap)
            with anyio.fail_after(deadline_s):
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > cap + _OTHER_PARTS_CAP + _HEADER_CAP + _SLACK:
                        raise _TooLarge()  # bytes the parser never reports (preamble, epilogue) count too
                    parser.write(chunk)
                    if len(state["buf"]) >= _FLUSH_AT:
                        await flush()
                parser.finalize()
                await flush()
        except _TooLarge:
            raise ApiError(413, "upload_too_large", too_large_message)
        except TimeoutError:
            raise ApiError(408, "upload_interrupted", "The upload took too long. Send it again.")
        except _BadMultipart:
            raise ApiError(400, "invalid_multipart", "The upload was malformed. Try again.")
        except ClientDisconnect:
            raise ApiError(400, "upload_interrupted", "The upload was interrupted. Try again.")
        except ApiError:
            raise
        except Exception:
            raise ApiError(400, "invalid_multipart", "The upload was malformed. Try again.")
        finally:
            fh.close()
        if not state["seen_file"] or state["written"] == 0:
            raise ApiError(400, "file_required", "Attach the file in a field named 'file'.")
        ok = True
        return tmp, state["filename"] or "", state["written"]
    finally:
        _active_temps.discard(tmp)
        if not fh.closed:
            fh.close()
        if not ok:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def plan_cap_mb(feats: dict) -> int:
    """The largest file this plan may upload, by any route: the plan's own cap under SAAS_MAX_UPLOAD_GB."""
    return max(1, min(int(feats.get("max_upload_mb", 500)), settings.max_file_mb))


def _quota_reserved(user_id: str) -> int:
    """Quota-side in-flight reserve for one user (clamped for streamed uploads); full reserve if only that was set."""
    return _inflight_quota.get(user_id, 0) or _inflight_bytes.get(user_id, 0)


def pending_uploads(db: Session, user_id: str) -> int:
    """Uploaded files no job has used yet, plus chunked uploads still arriving: both hold disk until they are used."""
    from ..models.uploads import LIVE_STATES, UploadSession

    unused = db.query(Upload).filter(Upload.user_id == user_id, Upload.job_id.is_(None),
                                     Upload.deleted_at.is_(None)).count()
    return unused + db.query(UploadSession).filter(UploadSession.user_id == user_id,
                                                   UploadSession.state.in_(LIVE_STATES)).count()


def sweep_orphan_parts(db: Session, user_id: str, *, older_than_s: Optional[float] = None) -> int:
    """B-S16 (2026-12-25 audit): opportunistically delete this user's stale `.part` temps.

    The hourly worker sweep (chunked.cleanup_abandoned) is the backstop, but if workers are
    saturated it may not run for long stretches while disk fills. Called from receive(), so
    any upload activity also reaps — bounded to the caller's own folder, files aged out only
    (older than older_than_s when given, else the same derived part_sweep_age_s() as the worker).
    A live session's completion temp (`.{session_id}.part`) is never swept on age (#196/#137).
    """
    import time as _time

    from ..models.uploads import LIVE_STATES, UploadSession

    if older_than_s is None:
        older_than_s = part_sweep_age_s()

    folder = storage.uploads_dir(user_id)
    if not folder.is_dir():
        return 0
    live = {sid for (sid,) in db.query(UploadSession.id).filter(
        UploadSession.user_id == user_id, UploadSession.state.in_(LIVE_STATES)).all()}
    removed = 0
    for stale in folder.glob(".*.part"):
        try:
            if stale.is_file() and stale.stem.lstrip(".") not in live and stale not in _active_temps and \
                    _time.time() - stale.stat().st_mtime > older_than_s:
                stale.unlink()
                removed += 1
        except OSError:
            pass
    return removed


async def receive(request: Request, db: Session, user: User) -> Upload:
    sweep_orphan_parts(db, user.id)  # B-S16: cheap, self-healing disk hygiene on the hot path
    feats = catalog.features_for(db, user)
    cap_mb = min(int(feats.get("max_upload_mb", 500)), settings.max_upload_mb)
    cap_mb = min(cap_mb, plan_cap_mb(feats))  # one request never takes more than a whole file may be
    pending = pending_uploads(db, user.id)
    cap = cap_mb * 1024 * 1024
    # #47: reserve declared bytes before streaming, so parallel single-request uploads can't all pass
    # while their temp files are still invisible to quota_used()/_owed_bytes(). Content-Length covers the
    # whole multipart body (framing included), an upper bound on the file: reserving it over-counts by a
    # few hundred bytes, never under-counts. Lying length still hits the post-stream checks.
    declared = request.headers.get("content-length")
    streamed = not (declared is not None and declared.isdigit() and int(declared) > 0)
    if not streamed:
        reserve = int(declared)
        if reserve > cap + _OTHER_PARTS_CAP:  # stream_file refuses this as upload_too_large before reading
            reserve = 0
    else:
        # #180: the edge proxy streams bodies without Content-Length; reserve the most this request can stream
        # (cap, not the plan's larger whole-file cap) before reading, so parallel no-length uploads cannot all pass.
        reserve = cap
    quota_reserve = reserve
    stream_cap = cap
    if reserve:
        from .chunked import GiB, _owed_bytes, free_disk_bytes, quota_used, size_text

        quota = int(settings.upload_quota_gb * GiB)
    # Uploads still streaming count too: the rows above only exist once a file is accepted, so parallel requests
    # would otherwise all pass this check and fill the owner's disk with MAX_PENDING_UPLOADS x N files.
    with _inflight_lock:
        if pending + _inflight.get(user.id, 0) >= MAX_PENDING_UPLOADS:
            raise ApiError(429, "too_many_uploads", "You have too many unused uploads. Start a job or delete some first.")
        if reserve:
            # #228: read DB rows in the same critical section as the in-flight registries, so a concurrent
            # create_session commit+release can't slip between the reads and let both pass.
            used = quota_used(db, user.id)
            free = free_disk_bytes()
            owed = _owed_bytes(db) if free is not None else 0
            held = used + _quota_reserved(user.id)
            if streamed:
                # #189/#213/#215: a no-length upload's real size is unknown until streamed, so charge quota only
                # the remaining headroom and cap the stream at it; with zero headroom refuse before reading.
                if held >= quota:
                    raise ApiError(413, "upload_quota",
                                   f"Your uploads already hold {size_text(held)} of your {size_text(quota)}. "
                                   "Start a job with one or delete one first.", used_bytes=held, quota_bytes=quota)
                quota_reserve = min(cap, quota - held)
                # #213/#229: cap every streamed read at the clamped headroom (held==0 included), so a file
                # over quota aborts mid-stream (translated to upload_quota by _receive) instead of reading
                # the whole cap first.
                stream_cap = quota_reserve
            elif held + quota_reserve > quota:
                raise ApiError(413, "upload_quota",
                               f"Your uploads already hold {size_text(held)} of your {size_text(quota)}. "
                               "Start a job with one or delete one first.", used_bytes=held, quota_bytes=quota)
            # Disk floor keeps the full cap-scale reserve against parallel uploads (#180).
            if (free is not None
                    and free - owed - sum(_inflight_bytes.values()) - reserve < settings.upload_disk_reserve_gb * GiB):
                log.warning("upload refused: %s free, %s asked; SAAS_UPLOAD_DISK_RESERVE_GB=%s", free, reserve,
                            settings.upload_disk_reserve_gb)
                raise ApiError(507, "storage_full", "Uploads are full right now. Try again later, or paste a link.")
        _inflight[user.id] = _inflight.get(user.id, 0) + 1
        if reserve:
            _inflight_bytes[user.id] = _inflight_bytes.get(user.id, 0) + reserve
            _inflight_quota[user.id] = _inflight_quota.get(user.id, 0) + quota_reserve
    try:
        return await _receive(request, db, user, feats, cap_mb, stream_cap=stream_cap,
                              quota_reserve=quota_reserve, full_reserve=reserve)
    finally:
        with _inflight_lock:
            left = _inflight.get(user.id, 1) - 1
            if left > 0:
                _inflight[user.id] = left
            else:
                _inflight.pop(user.id, None)
            if reserve:
                for counter, amount in ((_inflight_bytes, reserve), (_inflight_quota, quota_reserve)):
                    left_bytes = counter.get(user.id, 0) - amount
                    if left_bytes > 0:
                        counter[user.id] = left_bytes
                    else:
                        counter.pop(user.id, None)


async def _receive(request: Request, db: Session, user: User, feats: dict, cap_mb: int, *,
                   stream_cap: int, quota_reserve: int, full_reserve: int) -> Upload:
    if plan_cap_mb(feats) > cap_mb:
        too_large = f"One request takes up to {cap_mb} MB. Send bigger files in parts (POST /api/uploads/sessions)."
    else:
        too_large = f"Files can be up to {cap_mb} MB on your plan."
    if stream_cap < cap_mb * 1024 * 1024:
        too_large = "That file does not fit in the storage left on your plan."
    try:
        tmp, filename, size = await stream_file(request, storage.uploads_dir(user.id), stream_cap, too_large)
    except ApiError as exc:
        if stream_cap < cap_mb * 1024 * 1024 and exc.code == "upload_too_large":
            raise ApiError(413, "upload_quota", too_large) from None
        raise
    ok = False
    try:
        # Same quota + disk-reserve gates as chunked sessions (universe-05 F-1): a single request
        # must not skip SAAS_UPLOAD_QUOTA_GB just because it arrives in one piece.
        from .chunked import GiB, _owed_bytes, free_disk_bytes, quota_used, size_text

        quota = int(settings.upload_quota_gb * GiB)
        with _inflight_lock:
            # #213/#228: DB rows and the in-flight registries are read in one critical section, so a
            # concurrent create_session/receive cannot commit and release between the two reads.
            used = quota_used(db, user.id)
            others = max(0, _quota_reserved(user.id) - quota_reserve)
            others_reserve = max(0, sum(_inflight_bytes.values()) - full_reserve)
            held = used + others
            if held + size > quota:
                raise ApiError(413, "upload_quota",
                               f"Your uploads already hold {size_text(held)} of your {size_text(quota)}. "
                               "Start a job with one or delete one first.", used_bytes=held, quota_bytes=quota)
            free = free_disk_bytes()
            if (free is not None
                    and free - _owed_bytes(db) - others_reserve - size < settings.upload_disk_reserve_gb * GiB):
                log.warning("upload refused: %s free, %s asked; SAAS_UPLOAD_DISK_RESERVE_GB=%s", free, size,
                            settings.upload_disk_reserve_gb)
                raise ApiError(507, "storage_full", "Uploads are full right now. Try again later, or paste a link.")
        original = clean_name(filename or "video")
        ext, info = await inspect(tmp, original)
        upload = _accept(db, user, tmp, original, ext, size, info, feats)
        ok = True
        return upload
    finally:
        if not ok:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def check_extension(original: str) -> str:
    ext = Path(original).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ApiError(415, "unsupported_type", "Upload an MP4, MOV, MKV, WebM or AVI video.")
    return ext


def check_magic(head: bytes, ext: str) -> None:
    family = sniff_container(head)
    if family is None or family != _EXT_FAMILY[ext]:
        raise ApiError(415, "unsupported_type", "That file's contents don't match a supported video format.")


async def inspect(path: Path, original: str) -> tuple[str, dict]:
    """Extension allowlist -> magic bytes -> ffprobe, for a file on disk. Returns (ext, ffprobe info); raises ApiError
    and never deletes (the caller owns the file)."""
    ext = check_extension(original)
    with open(path, "rb") as f:
        head = f.read(16)
    check_magic(head, ext)
    info = await anyio.to_thread.run_sync(probe.ffprobe, path)
    return ext, info


def _accept(db: Session, user: User, tmp: Path, original: str, ext: str, size: int, info: dict, feats: dict,
            commit: bool = True) -> Upload:
    """The checks on what ffprobe measured, then the file under its random name and the Upload row. With
    commit=False the row is only flushed (it has its id), so a caller can commit it with its own changes."""
    duration = float(info.get("duration_s") or 0)
    if not info.get("has_video") or duration <= 0:
        raise ApiError(415, "invalid_media", "That file has no playable video.")
    if not (0 < info.get("width", 0) <= MAX_DIMENSION and 0 < info.get("height", 0) <= MAX_DIMENSION):
        raise ApiError(415, "invalid_media", "That video's dimensions aren't supported.")
    max_s = int(feats.get("max_source_minutes", 30)) * 60
    if duration > max_s:
        raise ApiError(400, "source_too_long", f"Videos can be up to {max_s // 60} minutes on your plan.",
                       duration_s=duration)
    if duration > 120 and size / duration < MIN_BYTES_PER_SECOND:
        raise ApiError(415, "implausible_media", "That file's length doesn't match its size. Re-export it and try again.")
    final = tmp.with_name(f"{secrets.token_hex(16)}{ext}")
    tmp.replace(final)
    now = utcnow()
    upload = Upload(user_id=user.id, original_name=original, path=storage.relative(final), size_bytes=size,
                    duration_s=round(duration, 2), width=int(info["width"]), height=int(info["height"]),
                    container=str(info.get("format_name", ""))[:40], credits=max(1, math.ceil(duration / 60)),
                    created_at=now, expires_at=now + timedelta(hours=settings.upload_ttl_hours))
    db.add(upload)
    if commit:
        db.commit()
    else:
        db.flush()
    return upload


accept = _accept


def public(u: Upload) -> dict:
    """`credits` is the source term alone; `quote` is the price range under the charge rule at the default options
    (3 clips of up to 60 s; service.job_quote), with the terms a client needs to re-price other options itself."""
    from .service import job_quote  # late: service imports this module's neighbours

    quote = {**job_quote(u.duration_s, 3, 60), "clips": 3, "max_clip_seconds": 60}
    return {"upload_id": u.id, "name": u.original_name, "size_bytes": u.size_bytes, "duration_s": u.duration_s,
            "credits": u.credits, "quote": quote, "width": u.width, "height": u.height,
            "expires_at": u.expires_at.isoformat() if u.expires_at else None}
