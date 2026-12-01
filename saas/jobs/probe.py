"""Metadata without downloading: yt-dlp for links, ffprobe for uploads. Both run as subprocesses.

yt-dlp runs out of process so a hung extractor can be killed at the timeout and never holds the web
server. It runs with `--ignore-config` (no user config can add options), no playlists, no download, and
the URL after `--` so it can never be read as an option. yt-dlp refuses file:// unless told otherwise,
and the URL was already validated by ssrf.validate_url.

Validating the pasted URL is not enough: yt-dlp's extractors hop to other URLs (facebook.com/flx/warn/?u=
<anything> becomes a fetch of <anything>), follow redirects and resolve names again. So yt-dlp is started
through `python -m app.clipper.netguard`, which refuses every connection to a non-public address (this
runs on the owner's machine: its loopback services and LAN must stay out of reach) and limits the
extractors to the supported platforms' own (generic and any-host extractors off).

A Vimeo page link is probed as its player URL (netguard.fetchable_url; the page needs a signed-in client), with
--check-formats, because Vimeo's DRM only shows once a format is fetched: a video with nothing else is refused here
(source_protected) rather than after the job has started.

ffprobe runs with `-protocol_whitelist file` and a demuxer whitelist, so an uploaded HLS/concat
playlist cannot make it open network URLs or other local files.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from app.clipper import netguard  # stdlib only at import time; never app.config (the owner's settings)

from ..auth.errors import ApiError
from ..config import settings
from . import ssrf

log = logging.getLogger("saas.jobs.probe")

# Shown as they are: fixed text, never yt-dlp's output or the link (an unlisted Vimeo link carries its private hash).
VIMEO_LOCKED = ("This Vimeo video can't be fetched: its owner only lets it play on Vimeo or on sites they approve. "
                "Download it and upload the file instead.")
DRM_PROTECTED = "This video is copy-protected (DRM), so it can't be fetched. Upload the original file instead."
# See app.clipper.ingest: the same marks, for the same yt-dlp messages.
_VIMEO_LOCKED_MARKS = ("http error 401", "embed-only", "privacy settings", "only works when logged-in")
_VIMEO_NOT_LOCKED_MARKS = ("tls fingerprint", "data center ip", "http error 429")

FFPROBE_FORMATS = "mov,mp4,matroska,webm,avi"
# The repo root: subprocesses run from here so `-m app.clipper.netguard` resolves to this checkout.
ROOT = Path(__file__).resolve().parents[2]
_cache: dict[str, tuple[float, dict]] = {}
_cache_lock = threading.Lock()
# At most this many yt-dlp probes run at once in this process. Each is a Python process on the owner's laptop and
# holds a server thread for up to SAAS_YTDLP_TIMEOUT_S, so a burst of estimates (one user, or many keys) must not
# take every worker thread and the CPU; past the short wait the caller gets a 503 to retry.
MAX_CONCURRENT_PROBES = 4
SLOT_WAIT_S = 5.0
_probe_slots = threading.BoundedSemaphore(MAX_CONCURRENT_PROBES)


def background_kwargs() -> dict:
    """No console window and low priority on Windows; stdin always closed."""
    kw: dict[str, Any] = {"stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    return kw


def _run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, timeout=timeout, check=False, cwd=str(ROOT),
                          **background_kwargs())


class ProbeError(ApiError):
    pass


def ytdlp_metadata(url: str) -> dict:
    """{title, duration_s, thumbnail, webpage_url, extractor, uploader} for one video, or ProbeError."""
    safe = ssrf.validate_url(url)
    # A Vimeo page link is fetched as its player URL (the job's download does the same: app.clipper.ingest). The
    # rewrite is built from the parsed id and hash only, and goes through the same check again.
    fetched = netguard.fetchable_url(safe)
    if fetched != safe:
        safe = ssrf.validate_url(fetched)
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(safe)
        if hit and hit[0] > now:
            return dict(hit[1])
    # netguard adds --use-extractors for this URL and refuses non-public connections (module docstring).
    cmd = [sys.executable, "-m", "app.clipper.netguard", "--ignore-config", "--no-cache-dir", "--dump-single-json",
           "--skip-download", "--no-playlist", "--flat-playlist", "--playlist-items", "1", "--no-warnings",
           "--socket-timeout", "10", "--retries", "1", "--ignore-no-formats-error", "--no-progress"]
    if netguard.needs_format_check(safe):
        cmd += ["--check-formats"]  # Vimeo hides DRM until a format is fetched (netguard.needs_format_check)
    if settings.ytdlp_proxy:
        cmd += ["--proxy", settings.ytdlp_proxy]
    cmd += ["--", safe]
    if not _probe_slots.acquire(timeout=SLOT_WAIT_S):
        raise ProbeError(503, "busy", "We're checking a lot of links right now. Try again in a minute.")
    try:
        proc = _run(cmd, settings.ytdlp_timeout_s)
    except subprocess.TimeoutExpired:
        raise ProbeError(504, "source_timeout", "That site took too long to answer. Try again in a minute.")
    finally:
        _probe_slots.release()
    err = proc.stderr.decode("utf-8", "replace").lower()
    if proc.returncode != 0 or not proc.stdout.strip():
        if "unsupported url" in err or "no suitable" in err:
            raise ProbeError(400, "source_not_allowed", "That link isn't a video page we can read.")
        if (netguard.is_vimeo(safe) and any(m in err for m in _VIMEO_LOCKED_MARKS)
                and not any(m in err for m in _VIMEO_NOT_LOCKED_MARKS)):
            raise ProbeError(400, "source_private", VIMEO_LOCKED)
        if "private" in err or "sign in" in err or "login" in err or "members" in err:
            raise ProbeError(400, "source_private", "That video is private or needs a login. Use a public link or upload the file.")
        if "not available" in err or "removed" in err or "404" in err:
            raise ProbeError(400, "source_unavailable", "That video isn't available.")
        log.info("yt-dlp metadata failed (%s): %s", proc.returncode, err[-300:])
        raise ProbeError(400, "source_unreadable", "We couldn't read that video. Check the link, or upload the file.")
    try:
        info = json.loads(proc.stdout.decode("utf-8", "replace"))
    except ValueError:
        raise ProbeError(400, "source_unreadable", "We couldn't read that video.")
    if drm_only(info, err):
        raise ProbeError(400, "source_protected", DRM_PROTECTED)
    meta = parse_info(info)
    with _cache_lock:
        if len(_cache) > 2000:
            _cache.clear()
        _cache[safe] = (now + settings.estimate_cache_s, meta)
    return dict(meta)


def drm_only(info: Any, stderr: str = "") -> bool:
    """True when yt-dlp picked no format and DRM is why: `_has_drm` (it dropped DRM formats) or a format test that
    ended on "This format is DRM protected" (--check-formats). The run itself succeeds: --ignore-no-formats-error.
    A video with DRM formats and a clean one it picked (some Vimeo videos) is fine."""
    if not isinstance(info, dict) or info.get("entries") is not None or info.get("_type") in ("playlist", "multi_video"):
        return False
    if info.get("format_id") or info.get("requested_formats") or info.get("url"):
        return False
    return bool(info.get("_has_drm")) or "drm protected" in str(stderr or "").lower()


def parse_info(info: Any) -> dict:
    if not isinstance(info, dict):
        raise ProbeError(400, "source_unreadable", "We couldn't read that video.")
    if info.get("_type") in ("playlist", "multi_video") or info.get("entries") is not None:
        raise ProbeError(400, "source_playlist", "That's a playlist or channel. Paste a link to one video.")
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
        raise ProbeError(400, "source_live", "Live streams aren't supported. Try again once the recording is published.")
    page = info.get("webpage_url") or info.get("original_url")
    if isinstance(page, str) and page.startswith(("http://", "https://")):
        try:
            ssrf.validate_url(page, resolve=False)
        except ApiError:
            raise ProbeError(400, "source_not_allowed", "That link redirects somewhere we don't support.")
    try:
        duration = float(info.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        raise ProbeError(400, "duration_unknown", "We couldn't tell how long that video is.")
    thumb = info.get("thumbnail")
    return {"title": str(info.get("title") or "")[:300], "duration_s": round(duration, 2),
            "thumbnail": thumb if isinstance(thumb, str) and thumb.startswith("https://") else None,
            "webpage_url": page if isinstance(page, str) else None,
            "extractor": str(info.get("extractor_key") or "")[:40],
            "uploader": str(info.get("uploader") or info.get("channel") or "")[:120]}


def ffprobe(path: Path) -> dict:
    """{duration_s, format_name, width, height, has_video, has_audio} or ProbeError."""
    cmd = [settings.ffprobe_bin, "-hide_banner", "-v", "error", "-protocol_whitelist", "file",
           "-format_whitelist", FFPROBE_FORMATS,
           "-show_entries", "format=duration,format_name:stream=codec_type,codec_name,width,height",
           "-of", "json", str(path)]
    try:
        proc = _run(cmd, 60)
    except subprocess.TimeoutExpired:
        # Not proof the file is bad (a loaded machine is slow too): 503, so a chunked upload keeps its file to retry.
        raise ProbeError(503, "probe_timeout", "That file took too long to inspect. Try again in a minute.")
    except FileNotFoundError:
        log.error("ffprobe not found (%s)", settings.ffprobe_bin)
        raise ProbeError(503, "media_tools_unavailable", "Uploads are temporarily unavailable.")
    if proc.returncode != 0:
        raise ProbeError(415, "invalid_media", "That file isn't a video we can read.")
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
    except ValueError:
        raise ProbeError(415, "invalid_media", "That file isn't a video we can read.")
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    video = [s for s in streams if s.get("codec_type") == "video" and s.get("codec_name") not in ("mjpeg", "png")]
    try:
        duration = float(fmt.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    width = int((video[0].get("width") if video else 0) or 0)
    height = int((video[0].get("height") if video else 0) or 0)
    return {"duration_s": round(duration, 2), "format_name": str(fmt.get("format_name") or ""),
            "width": width, "height": height, "has_video": bool(video),
            "has_audio": any(s.get("codec_type") == "audio" for s in streams)}


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()
