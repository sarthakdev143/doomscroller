"""Render the owner's clips on the SaaS app's GitHub Actions runners (CLIP_RENDER_BACKEND=gha).

What moves and what stays (docs/saas/gha-render.md):
* Only ``render.render_moment`` moves: the ffmpeg encode that dominates a clip's CPU. Fetching (YouTube blocks
  runner addresses), transcription, moment picking, the growth recipe, the AI edit pass, stock footage and memes,
  titles, metadata, audio QA and the ``Video`` row all stay in ``job.clip_source`` exactly as before. So
  ``meta.clip_rendered``, recipes and captions are what a local render records, because the same code records
  them from the same plan.
* One session per source. Its first clip dispatches one run through the SaaS app's dispatcher
  (``saas.render.dispatcher.start_run``, ``origin="owner"``): the same targets, per-account caps, token failover and
  monitor as customer jobs. The run downloads the source once, then renders each clip this module hands it.
* The runner never reaches this app (127.0.0.1:8000 has no login and is never exposed). It talks only to the SaaS
  app's authenticated ``/_render/v1`` API on its public origin, with the same per-hand-off signed token and sealed
  ticket as a customer job. The two apps meet in the SaaS app's own render tables and data folder on this machine:
  this module adds ``render_requests`` rows and stages files under ``SAAS_DATA_DIR/_owner/<session>/``, the SaaS app
  serves them to the runner and stages what it uploads, and this module collects the clip. The SaaS app never
  reads or writes this app's database or settings.
* Every failure renders here: no runner, a refused dispatch, a run nobody started, a dead run, a timeout, a file
  that may not leave the shared folders. A ``MediaError`` from the runner is raised here as one, so
  ``produce_clip`` drops B-roll and memes and retries exactly as it does for a local render.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

from app.config import settings

from . import remote_codec

log = logging.getLogger(__name__)

OWNER_PROTOCOL = 1
OWNER = "_owner"
POLL_S = 2.0
BEAT_S = 30.0
_ROOT = Path(__file__).resolve().parents[2]
_SKIP_SETTING = re.compile(r"(key|token|secret|password|cookie|credential)", re.I)


class Unavailable(Exception):
    """The remote render cannot happen; render here."""


class RemoteMediaError(Exception):
    """The runner's render failed the way a local one would (ffmpeg refused the graph)."""


def enabled() -> bool:
    return str(getattr(settings, "clip_render_backend", "") or "").strip().lower() == "gha"


# ---- reaching the SaaS app's render tables ---------------------------------------------------------------

def saas_env_file() -> Path:
    configured = str(getattr(settings, "clip_render_saas_env_file", "") or "").strip()
    return Path(configured).expanduser() if configured else _ROOT / ".env.saas"


def saas_environment(env_file: Path) -> dict:
    """The three variables this process exports so its ``saas.*`` imports find the SaaS app: the env file itself, and
    its database and data folder with a relative path resolved against the env file's folder (where the SaaS app
    runs). Nothing else is exported: the SaaS settings read their secrets from the file, so no child process here
    (ffmpeg, yt-dlp, the AI CLIs) ever inherits SAAS_SECRET_KEY or a GitHub token."""
    from dotenv import dotenv_values

    env_file = Path(env_file).expanduser().resolve()
    values = {k: v for k, v in dotenv_values(env_file).items() if v is not None}
    base = env_file.parent
    url = values.get("SAAS_DATABASE_URL") or "sqlite:///saas.db"
    if url.startswith("sqlite:///") and ":memory:" not in url:
        rel = url[len("sqlite:///"):]
        if not (rel.startswith("/") or os.path.isabs(rel)):
            url = "sqlite:///" + (base / rel).as_posix()
    data = values.get("SAAS_DATA_DIR") or "saas_data"
    return {"SAAS_ENV_FILE": str(env_file), "SAAS_DATABASE_URL": url,
            "SAAS_DATA_DIR": data if os.path.isabs(data) else str(base / data)}


_boot_lock = threading.Lock()
_booted = False


def _boot() -> None:
    """Point this process's ``saas.*`` imports at the SaaS app's env file, database and data folder, once, before the
    first import. A process that already configured ``saas`` (the test suite) is left as it is."""
    global _booted
    with _boot_lock:
        if _booted:
            return
        if "saas.config" not in sys.modules:
            env_file = saas_env_file()
            if not env_file.is_file():
                raise Unavailable(f"the SaaS app's env file is missing ({env_file})")
            for key, value in saas_environment(env_file).items():
                os.environ.setdefault(key, value)
        _booted = True


# ---- what a render may take along -----------------------------------------------------------------------

def allowed_roots() -> list[Path]:
    """Folders whose files may be sent to a runner: the clipper's content, caches, sound pack and music."""
    roots = [settings.content_path]
    for name in ("clip_shared_cache_dir", "clip_sfx_pack_dir", "clip_music_dir", "clip_cc0_sfx_dir"):
        value = str(getattr(settings, name, "") or "").strip()
        if value:
            roots.append(Path(value).expanduser())
    out = []
    for r in roots:
        try:
            out.append(r.resolve())
        except OSError:
            continue
    return out


def settings_snapshot() -> dict:
    """The clipper's render settings as they are right now (a growth recipe is applied around the call), without
    secrets, local paths or anything that is not a plain value."""
    out = {}
    for name in type(settings).model_fields:
        if not (name.startswith(("clip_", "transform_", "caption_")) or name == "brand_name"):
            continue
        if name.startswith(("clip_render_", "clip_ai_", "clip_stt_")) or _SKIP_SETTING.search(name):
            continue
        if name.endswith(("_dir", "_path", "_file", "_bin")) or name in ("clip_font", "transform_caption_font"):
            continue
        value = getattr(settings, name, None)
        if value is None or isinstance(value, (str, int, float, bool)):
            out[name] = value
    return out


def _link(src: Path, dest: Path) -> None:
    """A hard link where the filesystem allows one (instant, no space), else a copy."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    try:
        os.link(src, dest)
    except OSError:
        shutil.copy2(src, dest)


def _fonts() -> tuple[Optional[str], Optional[str]]:
    from app.transformers import fonts

    latin = fonts.resolve_font(settings.clip_font, "")
    try:
        deva = fonts.devanagari_font()
    except Exception:
        deva = None
    return latin, (str(deva) if deva else None)


_PACK_MAX_FILES = 2000


def _pack_name_ok(name: str) -> bool:
    return bool(name) and len(name) <= 200 and name not in (".", "..") and not any(c in name for c in "/\\\x00")


def _sfx_pack() -> list[tuple[str, Path]]:
    """The owner's sound pack (its top folder and the en/ hi/ trending/ folders under it) as (relative name, file),
    every file the render could pick, under its exact name: ``sfx.pack_pick`` indexes into the sorted files, so one
    missing or renamed file would change which sound a cue gets. A pack that cannot be sent whole raises."""
    from . import sfx

    root = Path(sfx.pack_dir())
    if not root.is_dir():
        return []
    usable = getattr(sfx, "_usable_pack_file", lambda p: p.is_file() and not p.name.startswith("."))
    out: list[tuple[str, Path]] = []
    for folder in [root] + sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        for f in sorted(folder.iterdir()):
            if not f.is_file() or not usable(f):
                continue
            if not (_pack_name_ok(f.name) and _pack_name_ok(folder.name)):
                raise Unavailable("a sound pack file name cannot be sent as it is")
            out.append((f.name if folder == root else f"{folder.name}/{f.name}", f))
    if len(out) > _PACK_MAX_FILES:
        raise Unavailable(f"the sound pack has more than {_PACK_MAX_FILES} files")
    return out


# ---- one source's session -------------------------------------------------------------------------------

class Session:
    """Renders the clips of one source on one runner; any problem sends that clip and the rest to ``local``."""

    def __init__(self, local: Callable, *, poll_s: Optional[float] = None, beat_s: Optional[float] = None):
        self.local = local
        self.job_id = "job_" + uuid.uuid4().hex
        self.dispatch_id: Optional[str] = None
        self.dead = False
        self.reason = ""
        self.seq = 0
        self.poll_s = POLL_S if poll_s is None else poll_s
        self.beat_s = BEAT_S if beat_s is None else beat_s
        self._beat_stop = threading.Event()
        self._beat: Optional[threading.Thread] = None
        self._spool: Optional[Path] = None
        self.on_wait: Optional[Callable[[], None]] = None  # called on every poll while a clip is out (tests drive a runner)

    # the same signature as render.render_moment, so it is a drop-in Steps.render_moment
    def render_moment(self, source, info, signals, moment, words, out_path, **kw):
        from .media import Interrupted, MediaError

        if self.dead:
            return self.local(source, info, signals, moment, words, out_path, **kw)
        try:
            if self.dispatch_id is None:
                self._start(str(source))
            return self._render(info, signals, moment, words, str(out_path), kw)
        except RemoteMediaError as exc:
            raise MediaError(str(exc)) from None
        except Interrupted:
            raise
        except Exception as exc:
            why = str(exc) if isinstance(exc, (Unavailable, remote_codec.CodecError)) else type(exc).__name__
            log.warning("clipper: remote render unavailable (%s); rendering here", why[:300])
            self._give_up(why)
            return self.local(source, info, signals, moment, words, out_path, **kw)

    def _start(self, source: str) -> None:
        _boot()
        from saas.db import SessionLocal
        from saas.jobs import storage
        from saas.render import dispatcher

        if not dispatcher.enabled():
            raise Unavailable("the SaaS app's SAAS_RENDER_BACKEND is not gha")
        path = Path(source)
        if not path.is_file():
            raise Unavailable("the source file is gone")
        spool = storage.user_dir(OWNER) / self.job_id
        spool.mkdir(parents=True, exist_ok=True)
        self._spool = spool
        copy = spool / f"source{path.suffix.lower()[:6] or '.mp4'}"
        _link(path, copy)
        assets, session = [], {"owner_protocol": OWNER_PROTOCOL, "sfx_pack": []}
        latin, deva = _fonts()
        for kind, font in (("latin_font", latin), ("devanagari_font", deva)):
            if font and Path(font).is_file():
                dest = spool / "session" / f"{kind}{Path(font).suffix.lower()}"
                _link(Path(font), dest)
                aid = f"s{len(assets)}"
                assets.append({"id": aid, "kind": kind, "path": storage.relative(dest), "name": dest.name,
                               "size": dest.stat().st_size})
                session[kind] = aid
        for rel, f in _sfx_pack():
            aid = f"s{len(assets)}"
            dest = spool / "session" / "sfx" / f"{aid}{f.suffix.lower()}"
            _link(f, dest)
            assets.append({"id": aid, "kind": "sfx", "path": storage.relative(dest), "name": dest.name,
                           "size": dest.stat().st_size})
            session["sfx_pack"].append({"id": aid, "name": rel})
        db = SessionLocal()
        try:
            row, reason = dispatcher.start_run(
                db, origin="owner", job_id=self.job_id, user_id=OWNER, source_rel=storage.relative(copy),
                source_size=copy.stat().st_size, meta={}, spec={"session": session}, assets=assets, capabilities={},
                code_ref=str(getattr(settings, "clip_render_code_ref", "") or "").strip() or None)
        finally:
            db.close()
        if row is None:
            raise Unavailable(f"no runner: {reason}")
        self.dispatch_id = row.id
        self._beat = threading.Thread(target=self._beating, daemon=True, name=f"render-beat-{self.job_id[-6:]}")
        self._beat.start()
        log.info("clipper: clips of this source render on %s", row.target)

    def _beating(self) -> None:
        from saas.db import SessionLocal
        from saas.models.render import RenderDispatch
        from sqlalchemy import update

        from saas.common import utcnow

        while not self._beat_stop.wait(self.beat_s):
            db = SessionLocal()
            try:
                db.execute(update(RenderDispatch).where(RenderDispatch.id == self.dispatch_id)
                           .values(owner_seen_at=utcnow()))
                db.commit()
            except Exception as exc:
                log.debug("render beat failed: %s", exc)
            finally:
                db.close()

    def _render(self, info, signals, moment, words, out_path: str, kw: dict):
        from saas.common import utcnow
        from saas.db import SessionLocal
        from saas.jobs import storage
        from saas.models.render import REMOTE_ACTIVE, RenderDispatch, RenderRequest
        from sqlalchemy import update

        self.seq += 1
        req_dir = self._spool / f"req_{self.seq}"
        roots = allowed_roots()
        sent: dict[str, dict] = {}

        def file_ref(path: str) -> Optional[str]:
            real = Path(path).resolve()
            if not any(real.is_relative_to(r) for r in roots):
                raise Unavailable("a file the render needs is outside the clipper's shared folders")
            key = str(real)
            if key not in sent:
                aid = f"f{len(sent)}"
                dest = req_dir / "assets" / f"{aid}{real.suffix.lower()[:8]}"
                _link(real, dest)
                sent[key] = {"id": aid, "path": storage.relative(dest), "name": dest.name, "size": dest.stat().st_size}
            return sent[key]["id"]

        args = remote_codec.encode({"info": info, "signals": signals, "moment": moment, "words": list(words),
                                    "kwargs": dict(kw)}, file_ref)
        payload = {"format": remote_codec.FORMAT, "settings": settings_snapshot(), "args": args}
        db = SessionLocal()
        try:
            row = RenderRequest(dispatch_id=self.dispatch_id, seq=self.seq, state="pending", payload=payload,
                                assets=list(sent.values()))
            db.add(row)
            db.commit()
            request_id = row.id
        finally:
            db.close()
        deadline = time.monotonic() + max(1, int(getattr(settings, "clip_render_wait_minutes", 45) or 45)) * 60
        while True:
            db = SessionLocal()
            try:
                d = db.get(RenderDispatch, self.dispatch_id)
                req = db.get(RenderRequest, request_id)
                if d is None or d.state not in REMOTE_ACTIVE:
                    raise Unavailable(f"the runner hand-off is {getattr(d, 'state', 'gone')}"
                                      + (f" ({d.reason})" if d is not None and d.reason else ""))
                if req.state == "done":
                    result = dict(req.result or {})
                    break
                if req.state == "failed":
                    if req.error_kind == "media":
                        raise RemoteMediaError(req.error or "the render failed")
                    raise Unavailable(f"the runner failed this clip: {req.error or 'unknown'}")
                if time.monotonic() > deadline:
                    db.execute(update(RenderRequest).where(RenderRequest.id == request_id,
                                                           RenderRequest.state.in_(("pending", "taken")))
                               .values(state="canceled", finished_at=utcnow()))
                    db.commit()
                    raise Unavailable("the runner took too long")
            finally:
                db.close()
            if self.on_wait is not None:
                self.on_wait()
            time.sleep(self.poll_s)
        files = result.get("files") or []
        if not files:
            raise Unavailable("the runner returned no file")
        staged = self._spool / f"out_{request_id}" / "out" / str(files[0]["path"])
        if not staged.is_file() or staged.stat().st_size != int(files[0]["size"]):
            raise Unavailable("the rendered file did not arrive whole")
        if _sha256(staged) != files[0]["sha256"]:
            raise Unavailable("the rendered file is not what the runner sent")
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        partial = f"{out_path}.tmp.mp4"  # a row may already point at out_path: never a half-written file there
        shutil.move(str(staged), partial)
        os.replace(partial, out_path)
        plan = remote_codec.decode(result.get("plan") or {})
        shutil.rmtree(req_dir, ignore_errors=True)
        shutil.rmtree(self._spool / f"out_{request_id}", ignore_errors=True)
        return plan

    def _end(self, state: str, reason: str = "") -> None:
        if self.dispatch_id is None:
            return
        try:
            from saas.common import utcnow
            from saas.db import SessionLocal
            from saas.models.render import HELD, RenderRequest
            from saas.render import dispatcher
            from sqlalchemy import update

            db = SessionLocal()
            try:
                dispatcher._guarded(db, self.dispatch_id, HELD, state=state, finished_at=utcnow(),
                                    reason=reason[:300] or None)
                db.execute(update(RenderRequest).where(RenderRequest.dispatch_id == self.dispatch_id,
                                                       RenderRequest.state.in_(("pending", "taken")))
                           .values(state="canceled", finished_at=utcnow()))
                if reason:
                    dispatcher.event(db, "fallback", job_id=self.job_id, dispatch_id=self.dispatch_id,
                                     detail=f"owner clips render here: {reason}"[:500])
                db.commit()
            finally:
                db.close()
        except Exception as exc:  # the monitor gives the session up when the beat stops
            log.warning("clipper: could not end the render session: %s", exc)

    def _give_up(self, reason: str) -> None:
        self.dead = True
        self.reason = reason
        self._end("closed", reason)

    def close(self) -> None:
        """End the session: its runner stops at its next poll, and its files here are removed."""
        self._beat_stop.set()
        if not self.dead:
            self._end("closed")
        if self._spool is not None:
            shutil.rmtree(self._spool, ignore_errors=True)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def session_for(local: Callable) -> Optional[Session]:
    """A session when CLIP_RENDER_BACKEND=gha, else None (``job.clip_source`` then renders as it always has). It
    dispatches nothing until its first clip."""
    return Session(local) if enabled() else None
