"""Render one doomscroller job on a GitHub Actions runner (or any machine with this repo: docs/saas/gha-render.md).

    python render/gha/run_job.py                 # inside the workflow: reads the dispatch inputs from $GITHUB_EVENT_PATH
    python render/gha/run_job.py --ticket t1.... --repo owner/render-1   # elsewhere (a VPS), same ticket and key

1. Opens the sealed ticket with RENDER_TICKET_KEY (a repo secret). The ticket holds the job's token and the app's
   address; under GitHub Actions both are masked (`::add-mask::`) before anything else is printed.
2. Fetches the spec, the source the app already downloaded (runners' addresses are blocked by YouTube, so the
   laptop fetches links) and the customer's brand-kit files.
3. Refuses to render with less than the app has: when the app has a transcription or AI key this runner lacks, it
   reports an infrastructure failure, so the job is rendered on the app's machine instead of worse here.
4. Renders with app.clipper.standalone.clip_to_directory, reporting each stage, and stops when the customer cancels.
5. Uploads every file of the output folder in parts under 95 MB (resumable, sha256-checked) and posts the result.

Log hygiene: this script prints stage names, percentages, sizes and error codes, never a title, transcript, file
name or address, and under Actions everything the clipper itself writes goes to a private file deleted at the end.
No artifacts are uploaded. The workspace is removed whatever happens.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Optional

PROTOCOL = 1
OWNER_PROTOCOL = 1  # owner sessions: app/clipper/remote.py on the owner's machine, render_owner() here
OWNER_SPEC_PROTOCOL = 2  # an owner session's spec; runners from before owner sessions refuse it
SPEC_PROTOCOL = 3  # a customer job's spec; 3: options.clips may be "auto", so runners from before refuse it
DEFINITIVE = frozenset({"no_moments", "unreadable_source", "no_highlights", "motion_failed"})
# Every AI model at its limit: not the video's fault and not this machine's. The app puts the job back in its queue
# until the retry-after this runner reports (a render on the app's machine would meet the same limit).
AI_BUSY = "ai_busy"
ROOT = Path(__file__).resolve().parents[2]

# RENDER_ENV (a repo variable, dotenv lines) may set the clipper's options, never these.
_DENY = frozenset({"DOOMSCROLLER_ENV_FILE", "USE_MOCK", "ENABLE_PUBLISH", "AUTO_PUBLISH", "AUTO_APPROVE", "CONTENT_DIR",
                   "COOKIES_FILE", "COOKIES_FROM_BROWSER", "PATH", "HOME", "PYTHONPATH", "PYTHONHOME", "LD_PRELOAD",
                   "LD_LIBRARY_PATH", "RENDER_TICKET_KEY", "CHANNELS_FILE"})
_DENY_PREFIX = ("SAAS_", "GROWTH_", "YOUTUBE_", "TELEGRAM_", "NTFY_", "REVIEW_", "GITHUB_", "RUNNER_", "ACTIONS_",
                "CLOUDFLARE_", "DOOMSCROLLER_")
_DENY_SUFFIX = ("_DIR", "_PATH", "_FILE", "_BIN")
_KEY = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


class Stop(Exception):
    """The app says this hand-off is over (job finished, canceled or taken back): stop quietly."""


class Canceled(Exception):
    pass


class JobFailed(Exception):
    """The job itself can't be made (a second runner would fail the same way): reported as a job failure."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code
        self.message = message


class Infra(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code
        self.message = message


# ---- inputs, ticket, environment ----------------------------------------------------------------

def read_inputs(environ) -> dict:
    path = environ.get("GITHUB_EVENT_PATH")
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    inputs = data.get("inputs") if isinstance(data, dict) else None
    return {str(k): str(v) for k, v in (inputs or {}).items()}


def open_ticket(ticket: str, key_b64: str, repo: str) -> dict:
    """The inverse of saas.render.tokens.seal_ticket (AES-256-GCM, bound to the repo by associated data)."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not ticket.startswith("t1."):
        raise ValueError("not a ticket")
    key = base64.urlsafe_b64decode(key_b64 + "=" * (-len(key_b64) % 4))
    raw = ticket[3:]
    blob = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    body = AESGCM(key).decrypt(blob[:12], blob[12:], f"rt1:{repo.strip().lower()}".encode("utf-8"))
    out = json.loads(body)
    if not isinstance(out, dict):
        raise ValueError("bad ticket")
    return out


def apply_env(text: str, environ) -> list[str]:
    """Export RENDER_ENV's lines (the clipper's non-secret settings) without overriding a value already set."""
    applied = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not _KEY.match(key) or key in _DENY or key.startswith(_DENY_PREFIX) or key.endswith(_DENY_SUFFIX):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if not environ.get(key):
            environ[key] = value
            applied.append(key)
    return applied


def drop_empty(environ) -> None:
    """Secrets the repo does not have arrive as empty strings; unset them so typed settings keep their defaults."""
    keep = {"DOOMSCROLLER_ENV_FILE", "SAAS_ENV_FILE"}  # empty on purpose: no env file is read at all
    for key in [k for k, v in environ.items() if v == "" and _KEY.match(k) and k not in keep
                and not k.startswith(("GITHUB_", "RUNNER_"))]:
        environ.pop(key, None)


# ---- output -------------------------------------------------------------------------------------

class Say:
    def __init__(self, stream=None):
        self.stream = stream or sys.stdout
        self.lock = threading.Lock()

    def __call__(self, text: str) -> None:
        with self.lock:
            try:
                self.stream.write(text + "\n")
                self.stream.flush()
            except (OSError, ValueError):
                pass


@contextmanager
def quiet(log_path: Path):
    """Point file descriptors 1 and 2 (this process's and ffmpeg's) at a private file; yield a stream to the real
    stdout for our own status lines."""
    sys.stdout.flush()
    sys.stderr.flush()
    saved_out, saved_err = os.dup(1), os.dup(2)
    fd = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.dup2(fd, 1)
    os.dup2(fd, 2)
    os.close(fd)
    real = os.fdopen(os.dup(saved_out), "w", buffering=1, encoding="utf-8", errors="replace")
    try:
        yield real
    finally:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except (OSError, ValueError):
            pass
        os.dup2(saved_out, 1)
        os.dup2(saved_err, 2)
        os.close(saved_out)
        os.close(saved_err)
        real.close()


# ---- the app's API ------------------------------------------------------------------------------

class Api:
    def __init__(self, http, token: str, job_id: str, say: Say, *, sleep: Callable[[float], None] = time.sleep):
        self.http = http
        self.headers = {"Authorization": f"Bearer {token}"}
        self.base = f"/_render/v1/jobs/{job_id}"
        self.say = say
        self.sleep = sleep

    def _check(self, r):
        if r.status_code in (409, 410):
            try:
                code = r.json().get("error")
            except ValueError:
                code = ""
            if code in ("dispatch_inactive", "job_finished") or r.status_code == 410:
                raise Stop(code or "stop")
        return r

    def call(self, method: str, path: str, *, tries: int = 6, **kw):
        import httpx

        delay = 2.0
        headers = {**self.headers, **(kw.pop("headers", None) or {})}
        for n in range(tries):
            try:
                r = self.http.request(method, self.base + path, headers=headers, **kw)
            except httpx.TransportError as exc:
                if n == tries - 1:
                    raise Infra("app_unreachable", type(exc).__name__)
                self.sleep(delay)
                delay = min(60.0, delay * 2)
                continue
            if r.status_code in (429, 502, 503, 504) or r.status_code >= 520:
                if n == tries - 1:
                    raise Infra("app_unavailable", f"HTTP {r.status_code}")
                self.sleep(float(r.headers.get("retry-after") or delay))
                delay = min(60.0, delay * 2)
                continue
            return self._check(r)
        raise Infra("app_unavailable")

    def json(self, method: str, path: str, **kw) -> dict:
        r = self.call(method, path, **kw)
        if r.status_code >= 400:
            raise Infra("app_refused", f"{path.split('?')[0]} HTTP {r.status_code}")
        return r.json()

    def download(self, url: str, dest: Path, size: int) -> None:
        import httpx
        from urllib.parse import urlsplit

        here, there = urlsplit(str(self.http.base_url)), urlsplit(str(url))
        if (there.scheme or there.netloc) and (there.scheme, there.netloc) != (here.scheme, here.netloc):
            raise Infra("bad_source_url", "the file is not on the app's origin")  # never the job token elsewhere
        have = dest.stat().st_size if dest.exists() else 0
        delay = 2.0
        for n in range(8):
            headers = dict(self.headers)
            if have:
                headers["Range"] = f"bytes={have}-"
            try:
                with self.http.stream("GET", url, headers=headers) as r:
                    if r.status_code == 416 and size and have >= size:
                        return
                    if r.status_code in (409, 410):
                        r.read()
                        self._check(r)
                    if r.status_code not in (200, 206):
                        raise Infra("download_failed", f"HTTP {r.status_code}")
                    if r.status_code == 200:
                        have = 0
                    with dest.open("ab" if have else "wb") as f:
                        for chunk in r.iter_bytes(1024 * 1024):
                            f.write(chunk)
                            have += len(chunk)
            except httpx.TransportError:
                self.sleep(delay)
                delay = min(60.0, delay * 2)
                continue
            if not size or have == size:
                return
            if have > size:
                dest.unlink()
                have = 0
        raise Infra("download_failed", "the source never arrived whole")

    def upload(self, path: Path, rel: str, part_bytes: int, endpoint: str = "/files") -> dict:
        total = path.stat().st_size
        sha = sha256_of(path)
        offset, mismatches = 0, 0
        while True:
            n = min(part_bytes, total - offset)
            with path.open("rb") as f:
                f.seek(offset)
                data = f.read(n)
            r = self.call("PUT", endpoint, params={"path": rel, "offset": offset, "total": total, "sha256": sha},
                          content=data, headers={"Content-Type": "application/octet-stream"}, tries=12)
            body = {}
            try:
                body = r.json()
            except ValueError:
                pass
            if r.status_code == 200:
                offset = int(body.get("have", offset + n))
                if body.get("complete"):
                    return {"path": rel, "size": total, "sha256": sha}
                continue
            if r.status_code == 409 and body.get("error") == "offset_mismatch":
                offset = int(body.get("have") or 0)
                continue
            if r.status_code == 422 and body.get("error") == "sha_mismatch" and mismatches < 2:
                mismatches += 1
                offset = 0
                continue
            raise Infra("upload_refused", f"{body.get('error') or 'HTTP'} {r.status_code}")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


class Progress:
    """Reports stages to the app: at once on a new stage, at most every 5 s otherwise, and a heartbeat every 60 s
    (which is also when a cancel is noticed during a long clip). Few requests, because each one crosses the
    Cloudflare edge and counts against its daily request quota."""

    def __init__(self, api: Api, say: Say, heartbeat_s: float = 60.0):
        self.api, self.say, self.heartbeat_s = api, say, heartbeat_s
        self.stage, self.progress = "transcribing", 0.15
        self.sent_at, self.sent_stage = 0.0, ""
        self.cancel = False
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._beat, daemon=True, name="render-heartbeat")

    def start(self) -> None:
        self.thread.start()

    def close(self) -> None:
        self.stop_event.set()
        self.thread.join(timeout=5)

    def _send(self) -> None:
        with self.lock:
            stage, progress = self.stage, self.progress
            self.sent_at, self.sent_stage = time.monotonic(), stage
        try:
            body = self.api.json("POST", "/progress", json={"stage": stage, "progress": progress}, tries=3)
            if body.get("cancel"):
                self.cancel = True
        except Stop:
            self.cancel = True
        except Infra:
            pass  # a missed beat is harmless; the monitor also watches the run

    def _beat(self) -> None:
        while not self.stop_event.wait(self.heartbeat_s):
            self._send()

    def on_stage(self, stage: str, progress: float) -> None:
        if self.cancel:
            raise Canceled()
        if stage == "done":
            return
        with self.lock:
            changed = stage != self.sent_stage
            self.stage, self.progress = stage, float(progress)
            due = changed or time.monotonic() - self.sent_at >= 5
        if due:
            self.say(f"stage {stage} {int(round(float(progress) * 100))}%")
            self._send()
        if self.cancel:
            raise Canceled()


# ---- the render ---------------------------------------------------------------------------------

def _default_clipper():
    from app.clipper import metering, standalone

    def clip(source, out_dir, **kw):
        with metering.metered() as meter:
            result = standalone.clip_to_directory(source, out_dir, **kw)
            result = dict(result)
            result["meter"] = result.get("meter") or meter.summary()
            return result

    return clip


def _default_highlighter():
    from app.clipper import metering
    from app.longform import highlights

    def make(sources, out_dir, **kw):
        with metering.metered() as meter:
            result = dict(highlights.highlights_to_directory(sources, out_dir, **kw))
            result["meter"] = result.get("meter") or meter.summary()
            return result

    return make


def _local_capabilities() -> dict:
    from app.clipper import standalone

    caps = standalone.capabilities()
    try:  # the motion engine's stack, installed by render.yml only for a motion job (app/motion/runner_setup.sh)
        from app.motion import pipeline

        caps["motion"] = pipeline.ready()
    except ImportError:  # code from before the motion engine
        caps["motion"] = False
    return caps


def _clip_error(exc: BaseException) -> Optional[tuple[str, str]]:
    code = getattr(exc, "code", None)
    if code and type(exc).__name__ == "ClipError":
        return str(code), str(getattr(exc, "message", "") or "")[:300]
    return None


def render_motion(api: Api, say: Say, workspace: Path, spec: dict, *, renderer=None, quiet_logs: bool = False) -> int:
    """A "Prompt to video" job: the confirmed script in, one 1080x1920 MP4 out, through the motion engine's single
    entry point (app.motion.pipeline.render_script, whatever draws the frames). No source and no brand assets: the
    script came in the spec. A render that fails is the job's failure (a second runner would draw the same script)."""
    options = spec.get("options") or {}
    out_dir = workspace / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    progress = Progress(api, say, float(spec.get("heartbeat_s") or 60))
    progress.stage, progress.progress = "rendering", 0.05
    progress.start()
    if renderer is None:
        from app.motion.pipeline import render_script as renderer
    args = (spec.get("script") or {}, str(options.get("language") or "en"), str(options.get("tone") or "curious"),
            workspace / "motion")
    kwargs = dict(voice=str(options.get("voice") or ""), watermark_text=str(spec.get("watermark_text") or ""),
                  on_stage=progress.on_stage)
    say("rendering motion")
    try:
        try:
            if quiet_logs:
                with quiet(workspace / "motion.log") as real:
                    say.stream = real
                    try:
                        report = renderer(*args, **kwargs)
                    finally:
                        say.stream = sys.stdout
            else:
                report = renderer(*args, **kwargs)
        except (Canceled, Stop):
            raise
        except Exception as exc:
            say(f"motion render failed: {type(exc).__name__}: {exc}")
            raise JobFailed("motion_failed", f"{type(exc).__name__}: {exc}"[:300])
        if progress.cancel:
            raise Canceled()
        names = {"video": "motion.mp4", "thumbnail": "motion.jpg"}
        for key, name in names.items():
            if report.get(key) and Path(report[key]).is_file():
                shutil.move(str(report[key]), str(out_dir / name))
        if not (out_dir / "motion.mp4").is_file():
            raise JobFailed("motion_failed", "no video")
        part = max(1024 * 1024, int((spec.get("limits") or {}).get("part_bytes") or 90 * 1024 * 1024))
        with progress.lock:
            progress.stage, progress.progress = "rendering", 0.97
        files = [api.upload(out_dir / n, n, part) for n in names.values() if (out_dir / n).is_file()]
    finally:
        progress.close()
    duration = float(report.get("duration") or 0)
    clip = {"path": "motion.mp4", "thumbnail_path": "motion.jpg" if (out_dir / "motion.jpg").is_file() else None,
            "duration_s": duration, "start_s": 0.0, "end_s": duration, "aspect": "9:16", "renditions": []}
    body = {"result": {"source": {}, "clips": [clip], "warnings": [], "moments_found": 1,
                       "meter": {"wall_seconds": float(report.get("total_seconds") or 0), "render": {"calls": 1}}},
            "files": files}
    out = api.json("POST", "/result", json=body, tries=15)
    say(f"result accepted: {out.get('status')}")
    return 0


def render(api: Api, say: Say, workspace: Path, *, clipper=None, capabilities=None, quiet_logs: bool = False,
           owner_renderer=None, owner_poll: Optional[int] = None, owner_max_requests: Optional[int] = None,
           highlighter=None, motion_renderer=None) -> int:
    spec = api.json("GET", "/spec")
    expected = OWNER_SPEC_PROTOCOL if spec.get("kind") == "owner" else SPEC_PROTOCOL
    if int(spec.get("protocol") or 0) != expected:
        raise Infra("protocol_mismatch", f"app speaks {spec.get('protocol')}, runner {expected}")
    if spec.get("kind") == "owner":
        return render_owner(api, say, workspace, spec, renderer=owner_renderer, quiet_logs=quiet_logs,
                            poll=owner_poll, max_requests=owner_max_requests)
    have = (capabilities or _local_capabilities)()
    missing = sorted(k for k, v in (spec.get("capabilities") or {}).items() if v and not have.get(k))
    if missing:
        raise Infra("missing_capability", "runner lacks: " + ", ".join(missing))
    if (spec.get("options") or {}).get("output") == "motion":
        return render_motion(api, say, workspace, spec, renderer=motion_renderer, quiet_logs=quiet_logs)
    src_dir, assets_dir = workspace / "source", workspace / "assets"
    out_dir, cache_dir = workspace / "out", workspace / "cache"
    shared = Path(os.environ.get("RENDER_SHARED_CACHE") or workspace / "shared")
    for d in (src_dir, assets_dir, out_dir, cache_dir, shared):
        d.mkdir(parents=True, exist_ok=True)
    source = spec["source"]
    src_path = src_dir / re.sub(r"[^A-Za-z0-9._-]", "_", str(source.get("name") or "source.mp4"))[:40]
    say(f"downloading source ({int(source.get('size') or 0) / 1e6:.1f} MB)")
    api.download(source["url"], src_path, int(source.get("size") or 0))
    logo_path, memes = None, []
    for a in spec.get("assets") or []:
        name = re.sub(r"[^A-Za-z0-9._-]", "_", str(a.get("name") or a["id"]))[-120:]
        dest = assets_dir / re.sub(r"[^A-Za-z0-9._-]", "_", str(a["id"]))[:60] / name  # never a path from the spec
        dest.parent.mkdir(parents=True, exist_ok=True)
        api.download(a["url"], dest, int(a.get("size") or 0))
        if a.get("kind") == "logo":
            logo_path = str(dest)
        else:
            memes.append(str(dest))
    say(f"brand assets: {len(spec.get('assets') or [])}")

    options = spec.get("options") or {}
    progress = Progress(api, say, float(spec.get("heartbeat_s") or 60))
    progress.start()
    clip = clipper or _default_clipper()
    wanted = options.get("clips", 3)  # a number of Shorts, or "auto": as many as the video holds
    kwargs = dict(count="auto" if wanted == "auto" else int(wanted), language=options.get("language", "auto"),
                  layout=options.get("layout", "framed"), captions=bool(options.get("captions", True)),
                  caption_style=str(options.get("caption_style") or "bold"),
                  broll=bool(options.get("broll", True)), memes=bool(options.get("memes", True)),
                  sfx=bool(options.get("sfx", True)), music=bool(options.get("music", False)),
                  max_clip_seconds=int(options.get("max_clip_seconds", 60)), brand_name=None,
                  watermark_text=spec.get("watermark_text"), recent_memes=tuple(spec.get("recent_memes") or ()),
                  on_stage=progress.on_stage, logo_path=logo_path, custom_memes=tuple(memes),
                  cache_dir=cache_dir, shared_cache_dir=shared, prepared=source.get("meta") or {})
    kwargs.update(search_and_format_kwargs(options))
    if options.get("output") == "highlights":  # one long video with chapters (app.longform.highlights)
        clip = highlighter or _default_highlighter()
        kwargs = dict(minutes=int(options.get("minutes") or 5), language=options.get("language", "auto"),
                      sfx=bool(options.get("sfx", True)), watermark_text=spec.get("watermark_text"),
                      on_stage=progress.on_stage, cache_dir=cache_dir, prepared=source.get("meta") or {})
    source_arg = [str(src_path)] if options.get("output") == "highlights" else str(src_path)
    say("rendering")
    try:
        if quiet_logs:
            with quiet(workspace / "clipper.log") as real:
                say.stream = real
                try:
                    result = clip(source_arg, out_dir, **kwargs)
                finally:
                    say.stream = sys.stdout
        else:
            result = clip(source_arg, out_dir, **kwargs)
        if progress.cancel:
            raise Canceled()
        files = []
        limits = spec.get("limits") or {}
        part = max(1024 * 1024, int(limits.get("part_bytes") or 90 * 1024 * 1024))
        everything = sorted(p for p in out_dir.rglob("*") if p.is_file())
        total_bytes = sum(p.stat().st_size for p in everything)
        say(f"uploading {len(everything)} files ({total_bytes / 1e6:.1f} MB)")
        with progress.lock:
            progress.stage, progress.progress = "rendering", 0.97  # the heartbeat keeps going while uploading
        for p in everything:
            files.append(api.upload(p, p.relative_to(out_dir).as_posix(), part))
    finally:
        progress.close()

    def rel(value):
        if not value:
            return None
        return Path(str(value)).resolve().relative_to(out_dir.resolve()).as_posix()

    clips = []
    for c in result.get("clips") or []:
        c = dict(c)
        for key in ("path", "thumbnail_path", "manifest_path", "source_excerpt_path"):
            c[key] = rel(c.get(key))
        c["renditions"] = [{**r, "path": rel(r.get("path")), "thumbnail_path": rel(r.get("thumbnail_path"))}
                           for r in (c.get("renditions") or []) if isinstance(r, dict)]
        clips.append(c)
    body = {"result": {"source": result.get("source") or {}, "clips": clips, "warnings": result.get("warnings") or [],
                       "moments_found": result.get("moments_found"), "meter": result.get("meter") or {}},
            "files": files}
    # The finished work is worth waiting for: ~13 minutes of retries ride out a laptop restart or a dropped tunnel.
    out = api.json("POST", "/result", json=body, tries=15)
    say(f"result accepted: {out.get('status')}")
    return 0


def search_and_format_kwargs(options: dict) -> dict:
    """The clipper keywords for a job's prompt, frames and caption languages, only when the job sets them (the same
    rule as saas.jobs.engine.search_and_format_kwargs; this runner does not import the app). The spec's capabilities
    name prompt_search / formats / translated_captions whenever a job needs them, so a runner from before them refuses
    such a job."""
    out: dict = {}
    prompt = str(options.get("prompt") or "").strip()
    if prompt:
        out["prompt"] = prompt
    aspects = options.get("aspect")
    aspects = [aspects] if isinstance(aspects, str) else list(aspects or [])
    if aspects and aspects != ["9:16"]:
        out["aspects"] = tuple(str(a) for a in aspects)
    caption_languages = [str(c) for c in options.get("caption_languages") or []]
    if caption_languages:
        out["caption_languages"] = tuple(caption_languages)
    return out


def _safe_rel(name: str) -> Optional[str]:
    """A sound pack file's place: one or two exact names (the render picks sounds by name, so none is changed),
    nothing that climbs out of the pack folder."""
    parts = str(name or "").split("/")
    if not 1 <= len(parts) <= 2:
        return None
    for p in parts:
        if not p or len(p) > 200 or p in (".", "..") or "\\" in p or "\x00" in p:
            return None
    return "/".join(parts)


def render_owner(api: Api, say: Say, workspace: Path, spec: dict, *, renderer=None, quiet_logs: bool = False,
                 poll: Optional[int] = None, max_requests: Optional[int] = None) -> int:
    """An owner session: download the source and the session's fonts and sound pack once, then render each clip the
    owner's app hands over (render.render_moment with its own settings), until the app ends the session."""
    if int(spec.get("owner_protocol") or 0) != OWNER_PROTOCOL:
        raise Infra("protocol_mismatch", f"owner session {spec.get('owner_protocol')}, runner {OWNER_PROTOCOL}")
    source = spec["source"]
    src_path = workspace / "source" / re.sub(r"[^A-Za-z0-9._-]", "_", str(source.get("name") or "source.mp4"))[:40]
    src_path.parent.mkdir(parents=True, exist_ok=True)
    say(f"downloading source ({int(source.get('size') or 0) / 1e6:.1f} MB)")
    api.download(source["url"], src_path, int(source.get("size") or 0))
    session = spec.get("session") or {}
    by_id = {a["id"]: a for a in spec.get("assets") or []}
    got: dict[str, Path] = {}
    for a in by_id.values():
        dest = workspace / "session" / re.sub(r"[^A-Za-z0-9._-]", "_", str(a.get("name") or a["id"]))[-80:]
        dest.parent.mkdir(parents=True, exist_ok=True)
        api.download(a["url"], dest, int(a.get("size") or 0))
        got[a["id"]] = dest
    pack = workspace / "content" / "sfx_pack"
    pack.mkdir(parents=True, exist_ok=True)
    for item in session.get("sfx_pack") or []:
        rel = _safe_rel(item.get("name"))
        if not rel or item.get("id") not in got:
            raise Infra("sound_pack", "a sound pack file could not be placed")  # a partial pack changes the sounds
        (pack / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(got[item["id"]], pack / rel)
    say(f"session: {len(got)} files")

    from app.clipper import remote_codec
    from app.clipper.media import MediaError
    from app.config import settings
    from app.transformers import fonts

    latin = str(got[session["latin_font"]]) if session.get("latin_font") in got else ""
    deva = str(got[session["devanagari_font"]]) if session.get("devanagari_font") in got else ""
    if deva:
        fonts.devanagari_font = lambda: deva  # the owner's own Devanagari font, so Hindi text looks the same
    fixed = {"content_dir": str(workspace / "content"), "clip_shared_cache_dir": "", "clip_sfx_pack_dir": str(pack),
             "clip_font": latin, "transform_caption_font": latin}
    if renderer is None:
        from app.clipper.render import render_moment as renderer
    wait = int(spec.get("poll_s") or 20) if poll is None else int(poll)
    done_clips = handled = 0
    while max_requests is None or handled < max_requests:
        found = api.json("GET", "/next", params={"wait": wait}, tries=8)
        if found.get("done"):
            break
        req = found.get("request")
        if not req:
            if wait == 0:
                api.sleep(0.05)
            continue
        rid, seq = str(req["id"]), int(req.get("seq") or 0)
        handled += 1
        base = f"/requests/{rid}"
        rdir = workspace / f"req_{seq}"
        try:
            assets = {}
            for a in req.get("assets") or []:
                dest = rdir / "assets" / re.sub(r"[^A-Za-z0-9._-]", "_", str(a.get("name") or a["id"]))[-80:]
                dest.parent.mkdir(parents=True, exist_ok=True)
                api.download(a["url"], dest, int(a.get("size") or 0))
                assets[a["id"]] = str(dest)
            payload = req.get("payload") or {}
            if int(payload.get("format") or 0) != remote_codec.FORMAT:
                raise Infra("protocol_mismatch", "unknown request format")
            args = remote_codec.decode(payload.get("args") or {}, assets)
            for name, value in (payload.get("settings") or {}).items():
                if name in type(settings).model_fields:
                    setattr(settings, name, value)
            for name, value in fixed.items():
                setattr(settings, name, value)
            out = rdir / "clip.mp4"
            say(f"clip {seq}: rendering")
            if quiet_logs:
                with quiet(workspace / "clipper.log") as real:
                    say.stream = real
                    try:
                        plan = renderer(str(src_path), args["info"], args["signals"], args["moment"], args["words"],
                                        str(out), **args["kwargs"])
                    finally:
                        say.stream = sys.stdout
            else:
                plan = renderer(str(src_path), args["info"], args["signals"], args["moment"], args["words"], str(out),
                                **args["kwargs"])
        except Stop:
            raise
        except MediaError as exc:
            say(f"clip {seq}: render failed")
            api.json("POST", f"{base}/failure", json={"kind": "media", "message": str(exc)[:400]}, tries=4)
            continue
        except Exception as exc:
            say(f"clip {seq}: runner error {type(exc).__name__}")
            api.json("POST", f"{base}/failure", json={"kind": "infra", "message": type(exc).__name__}, tries=4)
            continue
        part = max(1024 * 1024, int((spec.get("limits") or {}).get("part_bytes") or 90 * 1024 * 1024))
        sent = api.upload(out, "clip.mp4", part, endpoint=f"{base}/files")
        api.json("POST", f"{base}/result", json={"plan": remote_codec.encode(plan), "files": [sent]}, tries=15)
        shutil.rmtree(rdir, ignore_errors=True)
        done_clips += 1
        say(f"clip {seq}: delivered")
    say(f"session over: {done_clips} clips")
    return 0


def selftest(say: Say, ticket: dict, http_factory, *, capabilities=None) -> int:
    ok = True
    for tool in ("ffmpeg", "ffprobe"):
        found = shutil.which(tool)
        say(f"{tool}: {'ok' if found else 'MISSING'}")
        ok &= bool(found)
    fonts = [p for p in ("/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
                         "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf") if Path(p).is_file()]
    say(f"Devanagari font: {'ok' if fonts else 'missing (Hindi titles would be dropped)'}")
    try:
        caps = (capabilities or _local_capabilities)()
        say("capabilities: " + ", ".join(f"{k}={'yes' if v else 'no'}" for k, v in sorted(caps.items())))
    except Exception as exc:  # the clipper did not import
        say(f"clipper import FAILED: {type(exc).__name__}")
        ok = False
    if ticket.get("u") and ticket.get("t"):
        try:
            with http_factory(ticket["u"]) as http:
                r = http.get("/_render/v1/ping", headers={"Authorization": f"Bearer {ticket['t']}"})
            say(f"app ping: {'ok' if r.status_code == 200 else f'HTTP {r.status_code}'}")
            ok &= r.status_code == 200
        except Exception as exc:
            say(f"app ping FAILED: {type(exc).__name__}")
            ok = False
    say("selftest " + ("passed" if ok else "FAILED"))
    return 0 if ok else 1


def _http_factory(base_url: str):
    import httpx

    return httpx.Client(base_url=base_url, follow_redirects=False,
                        timeout=httpx.Timeout(60.0, read=600.0, write=600.0),
                        headers={"User-Agent": "doomscroller-render/1"})


def run(*, ticket: str, key: str, repo: str, environ=None, http_factory=None, clipper=None, capabilities=None,
        workspace_root: Optional[Path] = None, say: Optional[Say] = None, sleep=time.sleep, owner_renderer=None,
        owner_poll: Optional[int] = None, owner_max_requests: Optional[int] = None, highlighter=None,
        motion_renderer=None) -> int:
    environ = os.environ if environ is None else environ
    say = say or Say()
    actions = environ.get("GITHUB_ACTIONS") == "true"
    try:
        opened = open_ticket(ticket, key, repo)
    except Exception:
        say("::error::the ticket does not open with this repo's RENDER_TICKET_KEY (run scripts/gha_render_setup.py)"
            if actions else "the ticket does not open with this key")
        return 2
    if actions:
        for value in (opened.get("t"), opened.get("u"), re.sub(r"^https?://", "", str(opened.get("u") or ""))):
            if value:
                say(f"::add-mask::{value}")
    http_factory = http_factory or _http_factory
    if opened.get("m") == "selftest":
        return selftest(say, opened, http_factory, capabilities=capabilities)
    if int(opened.get("v") or 0) != PROTOCOL or not opened.get("t") or not opened.get("j") or not opened.get("u"):
        say("ticket is not a render ticket this runner understands")
        return 2
    root = workspace_root or Path(environ.get("RUNNER_TEMP") or tempfile.gettempdir())
    workspace = Path(tempfile.mkdtemp(prefix="render-", dir=str(root)))
    api = None
    try:
        with http_factory(opened["u"]) as http:
            api = Api(http, opened["t"], opened["j"], say, sleep=sleep)
            try:
                return render(api, say, workspace, clipper=clipper, capabilities=capabilities, quiet_logs=actions,
                              owner_renderer=owner_renderer, owner_poll=owner_poll,
                              owner_max_requests=owner_max_requests, highlighter=highlighter,
                              motion_renderer=motion_renderer)
            except Stop as exc:
                say(f"stopped: {exc}")
                return 0
            except Canceled:
                say("canceled by the customer")
                return 0
            except JobFailed as exc:
                return _report(api, say, "job", exc.code, exc.message)
            except Infra as exc:
                say(f"infrastructure failure: {exc.code}")
                return _report(api, say, "infra", exc.code, exc.message)
            except Exception as exc:
                found = _clip_error(exc)
                if found:
                    code, message = found
                    kind = "job" if code in DEFINITIVE or code == AI_BUSY else "infra"
                    say(f"render failed: {code}")
                    wait = getattr(exc, "retry_after_s", None)
                    return _report(api, say, kind, code, message,
                                   retry_after_s=wait if code == AI_BUSY and isinstance(wait, (int, float)) else None)
                say(f"runner crashed: {type(exc).__name__}")
                _report(api, say, "infra", "runner_crashed", type(exc).__name__)
                return 1
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def _report(api: Api, say: Say, kind: str, code: str, message: str, *, retry_after_s: Optional[float] = None) -> int:
    body = {"kind": kind, "code": code, "message": message[:300]}
    if retry_after_s is not None:
        body["retry_after_s"] = round(float(retry_after_s), 1)
    try:
        out = api.json("POST", "/failure", json=body, tries=4)
        say(f"reported ({out.get('action')})")
        return 0
    except Stop:
        return 0
    except Exception as exc:
        say(f"could not report the failure: {type(exc).__name__}")
        return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Render one doomscroller job")
    ap.add_argument("--ticket", help="the sealed ticket (default: the workflow_dispatch input)")
    ap.add_argument("--repo", help="the repo the ticket was sealed for (default: $GITHUB_REPOSITORY)")
    args = ap.parse_args(argv)
    environ = os.environ
    environ["DOOMSCROLLER_ENV_FILE"] = ""  # before anything imports app.config: no owner's .env, ever
    inputs = read_inputs(environ)
    ticket = args.ticket or inputs.get("ticket") or environ.get("RENDER_TICKET", "")
    repo = args.repo or environ.get("GITHUB_REPOSITORY", "")
    key = environ.pop("RENDER_TICKET_KEY", "")
    if not ticket or not repo or not key:
        print("missing ticket, repo or RENDER_TICKET_KEY")
        return 2
    apply_env(environ.get("RENDER_ENV", ""), environ)
    environ.pop("RENDER_ENV", None)
    drop_empty(environ)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import logging

    logging.basicConfig(level=logging.WARNING, handlers=[logging.NullHandler()], force=True)
    return run(ticket=ticket, key=key, repo=repo, environ=environ)


if __name__ == "__main__":
    raise SystemExit(main())
