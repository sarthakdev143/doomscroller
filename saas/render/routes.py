"""Endpoints a render runner calls, under /_render/v1. Every one but /ping needs the job's token
(`Authorization: Bearer rt1....`, saas.render.tokens) and acts only on that job, only while its hand-off is live.

| Method & path | Body | Response |
|---|---|---|
| `GET /_render/v1/jobs/{id}/spec` | - | what to render: options, watermark, recent memes, the source's description, brand-kit assets, the capabilities this machine has, upload limits. The first call marks the hand-off `running`. |
| `GET /_render/v1/jobs/{id}/source` | - | the fetched source (streamed, `Range` supported, so a dropped download resumes) |
| `GET /_render/v1/jobs/{id}/assets/{asset_id}` | - | a brand-kit logo or meme the spec lists |
| `POST /_render/v1/jobs/{id}/progress` | `{stage, progress}` | `{ok, cancel}`; `cancel` is true once the customer cancelled |
| `PUT /_render/v1/jobs/{id}/files?path=&offset=&total=&sha256=` | raw bytes, < 95 MB per request | `{have, complete}`; 409 `offset_mismatch` with `have` to resume |
| `POST /_render/v1/jobs/{id}/result` | `{result, files: [{path, size, sha256}]}` | `{ok, status}` |
| `POST /_render/v1/jobs/{id}/failure` | `{kind: job|infra, code, message}` | `{ok, action: failed|fallback}` |
| `GET /_render/v1/ping` | - | `{ok, protocol}` with a selftest or job token |

Uploads are staged per hand-off (`<job>/work/gha/<dispatch>/out/`) and moved into `<job>/out/` only when the
result is accepted, so a stale runner can never write into a render that this machine took back. Results are then
saved by the worker's own `_succeed`, exactly as a local render's are.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import threading
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path, PurePosixPath
from typing import Optional

import anyio
from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import update
from sqlalchemy.orm import Session

from ..common import utcnow
from ..db import SessionLocal, get_db
from ..jobs import storage
from ..jobs.engine import AI_BUSY
from ..jobs.service import clip_ceiling
from ..models.jobs import RUNNING_STATUSES, Job
from ..models.render import REMOTE_ACTIVE, RenderDispatch, RenderRequest
from ..security import limits
from . import dispatcher, tokens
from .config import render_settings
from .monitor import finalizer

log = logging.getLogger("saas.render.routes")

router = APIRouter(prefix="/_render/v1")

PROTOCOL = dispatcher.PROTOCOL
# A customer job's spec. 3: `options.clips` may be "auto" (no cap on Shorts per job, 2026-11-30), so a runner from
# before it refuses the spec (an infrastructure failure: the job renders here) instead of failing on int("auto").
SPEC_PROTOCOL = 3
OWNER_PROTOCOL = 1  # the owner-session format (app/clipper/remote.py <-> render/gha/run_job.py)
OWNER_SPEC_PROTOCOL = 2
OWNER = "_owner"  # the owner sessions' folder under SAAS_DATA_DIR (it is never a customer id)
# Failures that a second render would only repeat: the job fails. Anything else renders here instead.
DEFINITIVE = frozenset({"no_moments", "unreadable_source", "no_highlights", "motion_failed"})
_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$")
_SUFFIXES = frozenset({".mp4", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".webm", ".mov", ".json", ".wav", ".mp3",
                       ".ogg", ".m4a", ".aac", ".flac", ".opus", ""})
_RESERVED = frozenset({"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                       *(f"LPT{i}" for i in range(1, 10))})
_CODE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_SOURCE_SUFFIX = re.compile(r"^\.[a-z0-9]{1,5}$")
_FLUSH = 1024 * 1024
_CLIP_FILE_KEYS = ("path", "thumbnail_path", "manifest_path", "source_excerpt_path")


class Denied(Exception):
    def __init__(self, status: int, code: str, message: str, **extra):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


def _err(status: int, code: str, message: str, **extra) -> JSONResponse:
    return JSONResponse({"error": code, "message": message, **extra}, status_code=status,
                        headers={"Cache-Control": "no-store"})


def _denied(request: Request, exc: Denied) -> JSONResponse:
    if exc.status in (401, 403):
        # Failed credentials count per address; a flood of them is refused before any lookup.
        if not limits.hit(request, "render_auth_fail", 30, 60):
            return _err(429, "rate_limited", "Too many failed requests.")
    return _err(exc.status, exc.code, exc.message, **exc.extra)


@dataclass
class Ctx:
    dispatch_id: str
    job_id: str
    user_id: str
    target: str
    state: str
    bytes_received: int
    origin: str = "saas"


def _bearer(request: Request) -> Optional[str]:
    raw = request.headers.get("authorization") or ""
    if not raw.lower().startswith("bearer "):
        return None
    return raw[7:].strip() or None


def authorize(db: Session, request: Request, job_id: str, states: tuple[str, ...], *,
              owner: Optional[bool] = None) -> RenderDispatch:
    """The live dispatch this token belongs to, or Denied. The signature is checked before anything about the
    job is revealed, so the answers cannot be used to probe ids."""
    raw = _bearer(request)
    tok = tokens.parse_job_token(raw)
    if tok is None:
        raise Denied(401, "invalid_token", "A valid render token is required.")
    d = db.get(RenderDispatch, tok.dispatch_id)
    if d is None or d.token_exp != tok.exp or not tokens.job_token_valid(tok, d.job_id):
        raise Denied(401, "invalid_token", "A valid render token is required.")
    if tok.exp < utcnow().timestamp():
        raise Denied(401, "token_expired", "This render token has expired.")
    if d.job_id != job_id:
        raise Denied(403, "wrong_job", "This token belongs to another job.")
    if (d.origin == "owner") != (owner is True) and owner is not None:
        raise Denied(404, "not_found", "No such endpoint for this hand-off.")
    if d.origin != "owner":  # an owner session has no customer job: its app ends it by ending the hand-off
        job = db.get(Job, job_id)
        if job is None or job.status not in RUNNING_STATUSES:
            raise Denied(410, "job_finished", "This job has finished; stop working on it.")
        if job.cancel_requested:  # the monitor finishes it as canceled and returns the credits
            raise Denied(410, "job_canceled", "The customer canceled this job; stop working on it.")
    if d.state not in states:
        raise Denied(409, "dispatch_inactive", "This hand-off is no longer live; stop working on it.",
                     state=d.state)
    limits.enforce(request, "render_job", 2400, 600, key=d.id)
    now = utcnow()
    if d.last_contact_at is None or now - d.last_contact_at > timedelta(seconds=15):
        db.execute(update(RenderDispatch).where(RenderDispatch.id == d.id).values(last_contact_at=now))
        db.commit()
    return d


def _ctx(d: RenderDispatch) -> Ctx:
    return Ctx(d.id, d.job_id, d.user_id, d.target, d.state, int(d.bytes_received or 0), d.origin or "saas")


def clean_rel(raw: object) -> Optional[str]:
    """A file name the runner may upload: up to three plain segments, an allowed suffix, nothing Windows
    would read as a device or silently rename."""
    s = str(raw or "")
    if not s or len(s) > 300 or "\\" in s or s.startswith("/") or ":" in s:
        return None
    parts = s.split("/")
    if len(parts) > 3:
        return None
    for p in parts:
        if not _SEGMENT.match(p) or p.endswith(".") or p.split(".")[0].upper() in _RESERVED:
            return None
    if PurePosixPath(parts[-1]).suffix.lower() not in _SUFFIXES:
        return None
    return s


def staging(ctx: Ctx) -> Path:
    return storage.job_dir(ctx.user_id, ctx.job_id) / "work" / "gha" / ctx.dispatch_id


def _read_index(stage: Path) -> dict:
    try:
        data = json.loads((stage / "index.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_index(stage: Path, index: dict) -> None:
    stage.mkdir(parents=True, exist_ok=True)
    tmp = stage / "index.json.tmp"
    tmp.write_text(json.dumps(index), encoding="utf-8")
    os.replace(tmp, stage / "index.json")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


_locks: dict[str, asyncio.Lock] = {}
_locks_guard = threading.Lock()


def _lock(key: str) -> asyncio.Lock:
    with _locks_guard:
        if len(_locks) > 5000:
            for k in [k for k, v in _locks.items() if not v.locked()]:
                _locks.pop(k, None)
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = asyncio.Lock()
        return lock


def _auth_ctx(request: Request, job_id: str, states: tuple[str, ...], owner: Optional[bool] = None) -> Ctx:
    db = SessionLocal()
    try:
        return _ctx(authorize(db, request, job_id, states, owner=owner))
    finally:
        db.close()


def owner_spool(job_id: str) -> Path:
    """An owner session's files: the source, session assets, each request's assets and the runner's uploads."""
    return storage.user_dir(OWNER) / job_id


def request_staging(ctx: Ctx, request_id: str) -> Path:
    return owner_spool(ctx.job_id) / f"out_{request_id}"


def _add_bytes(dispatch_id: str, n: int) -> None:
    if n == 0:
        return
    db = SessionLocal()
    try:
        db.execute(update(RenderDispatch).where(RenderDispatch.id == dispatch_id)
                   .values(bytes_received=RenderDispatch.bytes_received + n))
        db.commit()
    finally:
        db.close()


def _bytes_received_now(dispatch_id: str) -> int:
    """B-N3: fresh counter read for the in-lock budget check (ctx's is an auth-time snapshot)."""
    db = SessionLocal()
    try:
        row = db.get(RenderDispatch, dispatch_id)
        return int(row.bytes_received or 0) if row is not None else 0
    finally:
        db.close()


def _is_number(value: object) -> bool:
    return value is None or (isinstance(value, (int, float)) and not isinstance(value, bool))


def _strings_in(doc: object, known: dict) -> set:
    """The staged paths a manifest names anywhere in its JSON (its sidecar assets)."""
    found: set = set()
    stack = [doc]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
        elif isinstance(value, str) and value in known:
            found.add(value)
    return found


# ---- routes -------------------------------------------------------------------------------------

@router.get("/ping")
def ping(request: Request, db: Session = Depends(get_db)):
    raw = _bearer(request)
    ok = tokens.selftest_token_valid(raw)
    if not ok:
        tok = tokens.parse_job_token(raw)
        d = db.get(RenderDispatch, tok.dispatch_id) if tok else None
        ok = bool(d and d.token_exp == tok.exp and tok.exp >= utcnow().timestamp()
                  and tokens.job_token_valid(tok, d.job_id))
    if not ok:
        return _denied(request, Denied(401, "invalid_token", "A valid render token is required."))
    return {"ok": True, "protocol": PROTOCOL}


@router.get("/jobs/{job_id}/spec")
def get_spec(request: Request, job_id: str, db: Session = Depends(get_db)):
    try:
        d = authorize(db, request, job_id, REMOTE_ACTIVE)
    except Denied as exc:
        return _denied(request, exc)
    if d.state != "running":
        dispatcher._guarded(db, d.id, ("dispatching", "dispatched"), state="running", started_at=utcnow())
        db.refresh(d)
        if d.state != "running":
            return _err(409, "dispatch_inactive", "This hand-off is no longer live.", state=d.state)
    base = f"/_render/v1/jobs/{job_id}"
    suffix = PurePosixPath(d.source_path or "").suffix.lower()
    suffix = suffix if _SOURCE_SUFFIX.match(suffix) else ".mp4"
    spec = dict(d.spec or {})
    part = max(1, render_settings.render_part_mb) * 1024 * 1024
    if d.origin == "owner":
        return {
            # protocol 2: a runner older than owner sessions refuses it (infra failure, so it renders here) instead
            # of reading it as a customer job.
            "protocol": OWNER_SPEC_PROTOCOL, "kind": "owner", "owner_protocol": OWNER_PROTOCOL, "job_id": job_id,
            "dispatch_id": d.id, "source": {"url": f"{base}/source", "size": int(d.source_size or 0),
                                            "name": f"source{suffix}"},
            "session": dict(spec.get("session") or {}),
            "assets": [{"id": a["id"], "kind": a["kind"], "name": a["name"], "size": a.get("size", 0),
                        "url": f"{base}/assets/{a['id']}"} for a in (d.assets or [])],
            "limits": {"part_bytes": part, "max_file_bytes": render_settings.render_max_file_mb * 1024 * 1024,
                       "max_job_bytes": render_settings.render_max_job_mb * 1024 * 1024,
                       "max_files": render_settings.render_max_files},
            "poll_s": 20, "expires_at": int(d.token_exp),
        }
    return {
        "protocol": SPEC_PROTOCOL,
        "job_id": job_id,
        "dispatch_id": d.id,
        "options": dict(spec.get("options") or {}),
        "watermark_text": spec.get("watermark_text"),
        "recent_memes": list(spec.get("recent_memes") or []),
        "brand_name": None,
        "source": {"url": f"{base}/source", "size": int(d.source_size or 0),
                   "name": f"source{suffix}",
                   "meta": dict(d.source_meta or {})},
        "assets": [{"id": a["id"], "kind": a["kind"], "name": a["name"], "size": a.get("size", 0),
                    "url": f"{base}/assets/{a['id']}"} for a in (d.assets or [])],
        "capabilities": dict(d.capabilities or {}),
        "limits": {"part_bytes": part, "max_file_bytes": render_settings.render_max_file_mb * 1024 * 1024,
                   "max_job_bytes": render_settings.render_max_job_mb * 1024 * 1024,
                   "max_files": render_settings.render_max_files},
        "heartbeat_s": 60,
        "expires_at": int(d.token_exp),
        # "Prompt to video" (options.output "motion"): the confirmed script is the whole input; there is no source.
        **({"script": spec["script"]} if spec.get("script") else {}),
    }


@router.get("/jobs/{job_id}/source")
def get_source(request: Request, job_id: str, db: Session = Depends(get_db)):
    try:
        d = authorize(db, request, job_id, ("running",))
    except Denied as exc:
        return _denied(request, exc)
    path = storage.resolve(d.source_path)
    if path is None or not path.is_file() or not storage.within(path, storage.user_dir(d.user_id)):
        return _err(404, "source_gone", "The fetched source is no longer here.")
    return FileResponse(path, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


@router.get("/jobs/{job_id}/assets/{asset_id}")
def get_asset(request: Request, job_id: str, asset_id: str, db: Session = Depends(get_db)):
    try:
        d = authorize(db, request, job_id, ("running",))
    except Denied as exc:
        return _denied(request, exc)
    asset = next((a for a in (d.assets or []) if a.get("id") == asset_id), None)
    path = storage.resolve(asset.get("path")) if asset else None
    if path is None or not path.is_file() or not storage.within(path, storage.user_dir(d.user_id)):
        return _err(404, "not_found", "No such asset.")
    return FileResponse(path, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


@router.post("/jobs/{job_id}/progress")
def post_progress(request: Request, job_id: str, body: dict = Body(default_factory=dict), db: Session = Depends(get_db)):
    try:
        d = authorize(db, request, job_id, ("running",), owner=False)
    except Denied as exc:
        return _denied(request, exc)
    stage = str(body.get("stage") or "rendering")
    if stage not in RUNNING_STATUSES:
        stage = "rendering"
    try:
        progress = max(0.0, min(1.0, float(body.get("progress") or 0.0)))
    except (TypeError, ValueError):
        progress = 0.0
    db.execute(update(Job).where(Job.id == job_id, Job.status.in_(RUNNING_STATUSES))
               .values(stage=stage, status=stage, progress=progress, heartbeat_at=utcnow()))
    db.commit()
    job = db.get(Job, job_id)
    db.refresh(job)
    return {"ok": True, "cancel": bool(job.cancel_requested or job.status not in RUNNING_STATUSES), "dispatch": d.id}


@router.put("/jobs/{job_id}/files")
async def put_file(request: Request, job_id: str, path: str = "", offset: int = 0, total: int = -1, sha256: str = ""):
    try:
        ctx = await anyio.to_thread.run_sync(_auth_ctx, request, job_id, ("running",), False)
    except Denied as exc:
        return await anyio.to_thread.run_sync(_denied, request, exc)
    return await _receive(request, ctx, staging(ctx), path, offset, total, sha256)


async def _receive(request: Request, ctx: Ctx, stage: Path, path: str, offset: int, total: int, sha256: str):
    rel = clean_rel(path)
    if rel is None:
        return _err(400, "bad_path", "That file name is not accepted.")
    max_file = render_settings.render_max_file_mb * 1024 * 1024
    part_cap = max(1, render_settings.render_part_mb) * 1024 * 1024
    if total < 0 or offset < 0:
        return _err(400, "bad_request", "offset and total are required.")
    if total > max_file:
        return _err(413, "file_too_large", "That file is larger than a render may upload.")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
        return _err(400, "bad_request", "sha256 (hex, of the whole file) is required.")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > part_cap:
        return _err(413, "payload_too_large", f"Send at most {part_cap} bytes per request.")
    final = stage / "out" / rel
    part = final.with_name(final.name + ".part")
    # B-N3 (2026-12-25 audit): budget is checked against ctx.bytes_received snapshotted at auth
    # time; lock per DISPATCH for the check+write so parallel files cannot each spend the same room.
    async with _lock(f"{ctx.dispatch_id}"):
        index = _read_index(stage)
        done = index.get(rel)
        if done is not None:
            if done.get("size") == total and done.get("sha256") == sha256:
                return {"have": total, "complete": True}
            return _err(409, "file_exists", "That file was already uploaded with other contents.")
        have = part.stat().st_size if part.is_file() else 0
        if not part.exists():
            started = len(index) + sum(1 for _ in (stage / "out").rglob("*.part")) if (stage / "out").exists() else 0
            if started >= render_settings.render_max_files:
                return _err(413, "too_many_files", "This render has uploaded too many files.")
        if offset != have:
            return _err(409, "offset_mismatch", "Resume from the byte this server has.", have=have)
        budget = min(total - have, part_cap)
        # B-N3: re-read inside the per-dispatch lock (the auth snapshot goes stale under parallel files).
        # Partial files use disk without being charged yet, so count them too or the job cap can be bypassed.
        out_dir = stage / "out"
        parts = sum(p.stat().st_size for p in out_dir.rglob("*.part") if p.is_file()) if out_dir.is_dir() else 0
        room = render_settings.render_max_job_mb * 1024 * 1024 - _bytes_received_now(ctx.dispatch_id) - parts
        if budget > room:
            return _err(413, "job_too_large", "This render has uploaded more than a job may.")
        part.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        too_big = False
        f = await anyio.to_thread.run_sync(lambda: part.open("ab"))
        try:
            buf = bytearray()
            async for chunk in request.stream():
                if not chunk:
                    continue
                if written + len(buf) + len(chunk) > budget:
                    too_big = True
                    break
                buf += chunk
                if len(buf) >= _FLUSH:
                    data, buf = bytes(buf), bytearray()
                    await anyio.to_thread.run_sync(f.write, data)
                    written += len(data)
            if buf and not too_big:
                data = bytes(buf)
                await anyio.to_thread.run_sync(f.write, data)
                written += len(data)
        finally:
            await anyio.to_thread.run_sync(f.close)
            if too_big:
                await anyio.to_thread.run_sync(lambda: os.truncate(part, have))
        if too_big:
            return _err(413, "payload_too_large", "More bytes than offset/total allow.")
        size = have + written
        if size < total:
            return {"have": size, "complete": False}
        digest = await anyio.to_thread.run_sync(_sha256, part)
        if digest != sha256:
            await anyio.to_thread.run_sync(part.unlink)
            return _err(422, "sha_mismatch", "The file's contents do not match its sha256; send it again.", have=0)
        await anyio.to_thread.run_sync(os.replace, part, final)
        index[rel] = {"size": size, "sha256": digest}
        await anyio.to_thread.run_sync(_write_index, stage, index)
        await anyio.to_thread.run_sync(_add_bytes, ctx.dispatch_id, size)  # only accepted bytes use the budget
        return {"have": size, "complete": True}


def _merge_meter(a: object, b: object) -> dict:
    """Sum two app.clipper.metering summaries (the fetch here plus the render there)."""
    out = dict(b) if isinstance(b, dict) else {}
    for k, v in (a.items() if isinstance(a, dict) else []):
        mine = out.get(k)
        if isinstance(v, bool) or isinstance(mine, bool):
            out.setdefault(k, v)
        elif isinstance(v, (int, float)) and isinstance(mine, (int, float)):
            out[k] = round(mine + v, 2)
        elif isinstance(v, dict):
            out[k] = _merge_meter(v, mine if isinstance(mine, dict) else {})
        elif k not in out:
            out[k] = v
    return out


@router.post("/jobs/{job_id}/result")
def post_result(request: Request, job_id: str, body: dict = Body(...), db: Session = Depends(get_db)):
    try:
        d = authorize(db, request, job_id, ("running",), owner=False)
    except Denied as exc:
        return _denied(request, exc)
    ctx = _ctx(d)
    result = body.get("result") if isinstance(body.get("result"), dict) else None
    job_row = db.get(Job, job_id)
    most = clip_ceiling(job_row.source_duration_s if job_row is not None else 0)  # the length guard, no plan cap
    if result is None or not isinstance(result.get("clips"), list) or not 1 <= len(result["clips"]) <= most:
        return _err(400, "bad_result", f"result.clips must be a list of 1 to {most} clips (one per 30 s of source).")
    if not isinstance(result.get("warnings"), (list, type(None))):
        return _err(400, "bad_result", "warnings must be a list.")
    src_in = result.get("source")
    if src_in is not None and (not isinstance(src_in, dict) or not _is_number(src_in.get("duration_s"))):
        return _err(400, "bad_result", "result.source must be an object with a numeric duration_s.")
    found = result.get("moments_found")
    if found is not None and (isinstance(found, bool) or not isinstance(found, int)):
        return _err(400, "bad_result", "moments_found must be a whole number.")
    for c in result["clips"]:
        if not isinstance(c, dict):
            return _err(400, "bad_result", "Each clip must be an object.")
        for key in ("duration_s", "start_s", "end_s", "score", "source_start_s", "source_end_s"):
            if key in c and not _is_number(c.get(key)):
                return _err(400, "bad_result", f"clip {key} must be a number.")
        if not isinstance(c.get("renditions"), (list, type(None))):
            return _err(400, "bad_result", "Each clip's renditions must be a list.")
        for r in c.get("renditions") or []:
            if not isinstance(r, dict):
                return _err(400, "bad_result", "Each rendition must be an object.")
            for key in ("duration_s", "start_s", "end_s"):
                if key in r and not _is_number(r.get(key)):
                    return _err(400, "bad_result", f"rendition {key} must be a number.")
        for key in _CLIP_FILE_KEYS:
            if c.get(key) is not None and not isinstance(c.get(key), str):
                return _err(400, "bad_result", f"clip {key} must be a file path.")
    stage = staging(ctx)
    index = _read_index(stage)
    files_in = body.get("files") or []
    if not isinstance(files_in, list):
        return _err(400, "bad_result", "result files must be a list.")
    for f in files_in:
        if not isinstance(f, dict):
            return _err(400, "bad_result", "Each uploaded file must be an object.")
        rel = clean_rel(f.get("path"))
        entry = index.get(rel) if rel is not None else None
        if rel is None or entry is None or entry.get("sha256") != f.get("sha256") or entry.get("size") != f.get("size"):
            return _err(400, "missing_file", "A listed file was not uploaded completely.", path=str(f.get("path"))[:300])
    clips = []
    for c in result["clips"]:
        c = dict(c)
        for key in _CLIP_FILE_KEYS:
            value = c.get(key)
            if not value:
                c[key] = None
                continue
            rel = clean_rel(value)
            if rel is None or rel not in index:
                return _err(400, "missing_file", f"clip {key} was not uploaded.", path=str(value)[:300])
            c[key] = rel
        if not c.get("path"):
            return _err(400, "bad_result", "Each clip needs its video.")
        frames = []
        for r in c.get("renditions") or []:
            if not isinstance(r, dict):
                continue
            r = dict(r)
            for key in ("path", "thumbnail_path"):
                rel = clean_rel(r.get(key)) if r.get(key) else None
                if r.get(key) and (rel is None or rel not in index):
                    return _err(400, "missing_file", f"a format's {key} was not uploaded.", path=str(r.get(key))[:300])
                r[key] = rel
            if r.get("path"):
                frames.append(r)
        c["renditions"] = frames
        clips.append(c)

    # Every staged file must be accounted for by the result or a clip's manifest, or it would be moved into the
    # job's out folder with no row naming it (and never cleaned up).
    referenced = {c[key] for c in clips for key in _CLIP_FILE_KEYS if c.get(key)}
    for c in clips:
        for r in c.get("renditions") or []:
            referenced.update(r[key] for key in ("path", "thumbnail_path") if r.get(key))
    for rel in list(referenced):
        if (stage / "out" / rel).suffix.lower() == ".json":
            try:
                doc = json.loads((stage / "out" / rel).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            referenced |= _strings_in(doc, index)
    staged = stage / "out"
    # A .part is a partial upload the runner never finished (and the result doesn't list); not a leftover file.
    staged_files = {p.relative_to(staged).as_posix() for p in staged.rglob("*")
                    if p.is_file() and not p.name.endswith(".part")} if staged.is_dir() else set()
    leftover = sorted((staged_files | set(index)) - referenced)
    if leftover:
        return _err(400, "bad_result", "Every uploaded file must belong to the result.", path=leftover[0][:300])

    if not dispatcher._guarded(db, d.id, ("running",), state="finishing"):
        return _err(409, "dispatch_inactive", "This hand-off is no longer live.")
    fin = finalizer(SessionLocal)
    out_dir = storage.job_dir(ctx.user_id, job_id) / "out"
    try:
        storage.remove_tree(out_dir)
        out_dir.parent.mkdir(parents=True, exist_ok=True)
        staged = stage / "out"
        if staged.is_dir():
            # Unfinished uploads are exempt from the leftover check but must not land in the job's out folder.
            for part in staged.rglob("*.part"):
                if part.is_file():
                    part.unlink(missing_ok=True)
            shutil.move(str(staged), str(out_dir))
        else:
            out_dir.mkdir(parents=True, exist_ok=True)
        for c in clips:
            for key in _CLIP_FILE_KEYS:
                if c.get(key):
                    c[key] = str(out_dir / c[key])
            for r in c.get("renditions") or []:
                for key in ("path", "thumbnail_path"):
                    if r.get(key):
                        r[key] = str(out_dir / r[key])
        saved = {"source": result.get("source") if isinstance(result.get("source"), dict) else {},
                 "clips": clips,
                 "warnings": [str(w)[:300] for w in (result.get("warnings") or []) if w][:20],
                 "meter": _merge_meter(d.prepare_meter, result.get("meter"))}
        if isinstance(result.get("moments_found"), int) and not isinstance(result.get("moments_found"), bool):
            saved["moments_found"] = result["moments_found"]
        fin._succeed(job_id, saved, out_dir, remote=True)
    except Exception:
        log.exception("render %s: saving the runner's result failed; rendering here instead", job_id)
        if dispatcher._guarded(db, d.id, ("finishing",), state="fallback", reason="saving the result failed"):
            dispatcher.event(db, "fallback", target=ctx.target, job_id=job_id, dispatch_id=d.id,
                             detail="saving the result failed")
            db.commit()
        return _err(500, "save_failed", "The result could not be saved; this job will be rendered elsewhere.")
    db.expire_all()
    job = db.get(Job, job_id)
    status = job.status if job else "gone"
    dispatcher._guarded(db, d.id, ("finishing",), state="done" if status == "done" else "failed",
                        finished_at=utcnow(), reason=None if status == "done" else f"saved as {status}")
    fin._release_inputs(job_id)
    dispatcher.record_success(db, ctx.target)
    dispatcher.event(db, "completed" if status == "done" else "result_rejected", target=ctx.target, job_id=job_id,
                     dispatch_id=d.id, detail=f"{len(clips)} clips" if status == "done" else status)
    db.commit()
    return {"ok": True, "status": status}


@router.post("/jobs/{job_id}/failure")
def post_failure(request: Request, job_id: str, body: dict = Body(default_factory=dict), db: Session = Depends(get_db)):
    try:
        d = authorize(db, request, job_id, REMOTE_ACTIVE)
    except Denied as exc:
        return _denied(request, exc)
    kind = str(body.get("kind") or "infra")
    code = str(body.get("code") or "runner_failed")
    if not _CODE.match(code):
        code = "runner_failed"
    message = str(body.get("message") or "")[:300]
    if kind == "job" and code == AI_BUSY and d.origin != "owner":
        # The runner shares the AI's key, so a render here would meet the same limit: the job waits in the queue for
        # the retry-after instead, holding its credits, and the target is not blamed (the runner did its part).
        try:
            wait = float(body.get("retry_after_s"))
        except (TypeError, ValueError):
            wait = 0.0
        if dispatcher._guarded(db, d.id, REMOTE_ACTIVE, state="closed", finished_at=utcnow(), reason=code):
            dispatcher.record_success(db, d.target)
            dispatcher.event(db, "deferred", target=d.target, job_id=job_id, dispatch_id=d.id, detail=code)
            db.commit()
            finalizer(SessionLocal)._defer(job_id, wait if wait > 0 else None)
        return {"ok": True, "action": "deferred"}
    if kind == "job" and code in DEFINITIVE and d.origin != "owner":
        if dispatcher._guarded(db, d.id, REMOTE_ACTIVE, state="failed", finished_at=utcnow(), reason=code):
            fin = finalizer(SessionLocal)
            fin._fail(job_id, code, message or "No clips could be made from this video. Your credits were returned.")
            fin._release_inputs(job_id)
            dispatcher.record_success(db, d.target)  # the runner worked; the video did not
            dispatcher.event(db, "failed", target=d.target, job_id=job_id, dispatch_id=d.id, detail=code)
            db.commit()
        return {"ok": True, "action": "failed"}
    dispatcher.to_fallback(db, d, f"runner: {code}"[:300])
    return {"ok": True, "action": "fallback"}


# ---- owner sessions (app/clipper/remote.py) --------------------------------------------------------------
# One runner renders many clips of one source for the owner's own channel pipeline: it waits on /next, takes a
# request (guarded), fetches that request's files, renders, uploads under out_<request>/ and reports. The owner's app,
# on this machine, adds the requests, collects the results and ends the session.

def _take_next(dispatch_id: str, job_id: str) -> Optional[dict]:
    db = SessionLocal()
    try:
        d = db.get(RenderDispatch, dispatch_id)
        if d is None or d.state != "running":
            return {"request": None, "done": True}
        row = (db.query(RenderRequest).filter(RenderRequest.dispatch_id == dispatch_id, RenderRequest.state == "pending")
               .order_by(RenderRequest.seq.asc()).first())
        if row is None:
            return None
        res = db.execute(update(RenderRequest).where(RenderRequest.id == row.id, RenderRequest.state == "pending")
                         .values(state="taken", taken_at=utcnow()))
        db.commit()
        if res.rowcount != 1:
            return None
        base = f"/_render/v1/jobs/{job_id}/requests/{row.id}"
        return {"request": {"id": row.id, "seq": row.seq, "payload": row.payload,
                            "assets": [{"id": a["id"], "name": a["name"], "size": a.get("size", 0),
                                        "url": f"{base}/assets/{a['id']}"} for a in (row.assets or [])]}}
    finally:
        db.close()


@router.get("/jobs/{job_id}/next")
async def next_request(request: Request, job_id: str, wait: int = 20):
    try:
        ctx = await anyio.to_thread.run_sync(_auth_ctx, request, job_id, ("running",), True)
    except Denied as exc:
        return await anyio.to_thread.run_sync(_denied, request, exc)
    deadline = anyio.current_time() + max(0, min(25, int(wait)))
    while True:
        found = await anyio.to_thread.run_sync(_take_next, ctx.dispatch_id, job_id)
        if found is not None:
            return found
        if anyio.current_time() >= deadline:
            return {"request": None, "done": False}
        await anyio.sleep(1.0)


def _owner_request(db: Session, request: Request, job_id: str, request_id: str) -> tuple[RenderDispatch, RenderRequest]:
    d = authorize(db, request, job_id, ("running",), owner=True)
    row = db.get(RenderRequest, request_id)
    if row is None or row.dispatch_id != d.id:
        raise Denied(404, "not_found", "No such request in this session.")
    if row.state != "taken":
        raise Denied(409, "request_inactive", "This request is no longer being rendered.", state=row.state)
    return d, row


@router.get("/jobs/{job_id}/requests/{request_id}/assets/{asset_id}")
def get_request_asset(request: Request, job_id: str, request_id: str, asset_id: str, db: Session = Depends(get_db)):
    try:
        d, row = _owner_request(db, request, job_id, request_id)
    except Denied as exc:
        return _denied(request, exc)
    asset = next((a for a in (row.assets or []) if a.get("id") == asset_id), None)
    path = storage.resolve(asset.get("path")) if asset else None
    if path is None or not path.is_file() or not storage.within(path, owner_spool(job_id)):
        return _err(404, "not_found", "No such asset.")
    return FileResponse(path, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


def _request_ctx(request: Request, job_id: str, request_id: str) -> Ctx:
    db = SessionLocal()
    try:
        d, _row = _owner_request(db, request, job_id, request_id)
        return _ctx(d)
    finally:
        db.close()


@router.put("/jobs/{job_id}/requests/{request_id}/files")
async def put_request_file(request: Request, job_id: str, request_id: str, path: str = "", offset: int = 0,
                           total: int = -1, sha256: str = ""):
    try:
        ctx = await anyio.to_thread.run_sync(_request_ctx, request, job_id, request_id)
    except Denied as exc:
        return await anyio.to_thread.run_sync(_denied, request, exc)
    return await _receive(request, ctx, request_staging(ctx, request_id), path, offset, total, sha256)


@router.post("/jobs/{job_id}/requests/{request_id}/result")
def post_request_result(request: Request, job_id: str, request_id: str, body: dict = Body(...),
                        db: Session = Depends(get_db)):
    try:
        d, row = _owner_request(db, request, job_id, request_id)
    except Denied as exc:
        return _denied(request, exc)
    ctx = _ctx(d)
    index = _read_index(request_staging(ctx, request_id))
    files = []
    for f in body.get("files") or []:
        rel = clean_rel((f or {}).get("path")) if isinstance(f, dict) else None
        if rel is None or index.get(rel, {}).get("sha256") != f.get("sha256") or index[rel].get("size") != f.get("size"):
            return _err(400, "missing_file", "A listed file was not uploaded completely.")
        files.append({"path": rel, "size": f["size"], "sha256": f["sha256"]})
    if not files or not isinstance(body.get("plan"), dict):
        return _err(400, "bad_result", "A result needs the rendered file and its plan.")
    res = db.execute(update(RenderRequest).where(RenderRequest.id == request_id, RenderRequest.state == "taken")
                     .values(state="done", finished_at=utcnow(), result={"plan": body["plan"], "files": files}))
    db.commit()
    if res.rowcount != 1:
        return _err(409, "request_inactive", "This request is no longer being rendered.")
    return {"ok": True}


@router.post("/jobs/{job_id}/requests/{request_id}/failure")
def post_request_failure(request: Request, job_id: str, request_id: str, body: dict = Body(default_factory=dict),
                         db: Session = Depends(get_db)):
    try:
        _d, _row = _owner_request(db, request, job_id, request_id)
    except Denied as exc:
        return _denied(request, exc)
    kind = "media" if body.get("kind") == "media" else "infra"
    db.execute(update(RenderRequest).where(RenderRequest.id == request_id, RenderRequest.state == "taken")
               .values(state="failed", finished_at=utcnow(), error_kind=kind,
                       error=str(body.get("message") or "")[:500]))
    db.commit()
    return {"ok": True, "kind": kind}
