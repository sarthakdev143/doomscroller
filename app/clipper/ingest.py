"""Turn a link or a local path into a video file on disk."""
from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from app.config import settings
from app.scrapers.yt_dlp_scraper import YtDlpScraper

from .transcribe import _fingerprint

log = logging.getLogger(__name__)

_MIN_SDR_HEIGHT = 720

# yt-dlp's wording when a site wants an account before it hands over a video.
_SIGN_IN_WALL = ("confirm you", "--cookies")
_YOUTUBE_REFUSALS = ("http error 403", "http error 429", "too many requests")
_USE_THE_FILE = ("Upload the video file instead, or paste its path on this machine. A file has no link to "
                 "credit, so its clips carry no credit and wait for review.")
# "Copy as path" and chat apps wrap what they copy in these.
_QUOTE_PAIRS = {('"', '"'), ("'", "'"), ("\u201c", "\u201d"), ("\u2018", "\u2019")}
_BARE_LINK = re.compile(r"^[\w-]+(\.[\w-]+)*\.[A-Za-z]{2,}/")


class IngestError(RuntimeError):
    """The source could not be turned into a local file."""


@dataclass
class SourceVideo:
    path: str
    title: str = ""
    description: str = ""
    author: str = ""
    author_name: str = ""
    url: str = ""
    source: str = "local"
    source_id: str = ""
    keywords: list = field(default_factory=list)
    mock: bool = False  # Fake data from mock mode, and so is anything cut from it.


def too_short(seconds: float) -> str:
    return (f"this video is only {seconds:.0f}s, and the clipper cuts long videos of "
            f"{settings.clip_source_min_sec}s or more. Paste a long video you have the rights to.")


def is_url(source: str) -> bool:
    return source.strip().lower().startswith(("http://", "https://"))


def _from_file(raw: str) -> SourceVideo:
    path = Path(raw).expanduser().resolve()
    if not path.is_file():
        raise IngestError(f"file not found: {path}")
    # Its contents rather than where it is: a moved or copied file is the same video, with the same earlier clips.
    try:
        fingerprint = _fingerprint(str(path))
    except OSError as exc:
        raise IngestError(f"could not read {path}: {exc}") from exc
    return SourceVideo(
        path=str(path),
        title=path.stem.replace("_", " ").replace("-", " ").strip(),
        source="local",
        source_id=hashlib.sha1(f"{fingerprint['size']}|{fingerprint['sha1']}".encode()).hexdigest()[:16],
    )


def _ydl_options(out_dir: Path) -> dict:
    height = settings.clip_source_max_height
    options: dict = {
        "quiet": True,
        # Otherwise warnings like "no JavaScript runtime found" only reach a terminal nobody reads.
        "logger": log,
        "noprogress": True,
        "noplaylist": True,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 30,
        # Left alone, yt-dlp ranks HDR first, and a platform's own SDR grade beats mapping one here,
        # but not when it is much softer: the render can map HDR and cannot add detail.
        "format": (f"bv*[height<={height}][height>={min(height, _MIN_SDR_HEIGHT)}][dynamic_range=SDR]+ba"
                   f"/bv*[height<={height}]+ba/b[height<={height}]/b"),
        "merge_output_format": "mp4",
        "outtmpl": str(out_dir / "%(extractor_key)s_%(id)s.%(ext)s"),
    }
    # yt-dlp only tries deno unless told otherwise, and misses formats without a runtime.
    runtimes = {name: {} for name in ("deno", "node", "bun") if shutil.which(name)}
    if runtimes:
        options["js_runtimes"] = runtimes
    if settings.proxy_url:
        options["proxy"] = settings.proxy_url
    cookies = YtDlpScraper._parse_browser_cookies(settings.cookies_from_browser or "")
    if cookies:
        options["cookiesfrombrowser"] = cookies[0] if isinstance(cookies[0], tuple) else (cookies[0],)
    return options


def _is_youtube(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")


def _download_failure(url: str, exc: Exception) -> str:
    """The real reason in plain words. YouTube may keep refusing this machine, so the file is the way round it."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(exc)).strip().removeprefix("ERROR: ")
    lowered = text.lower()
    log.warning("ingest: could not download %s: %s", url, text)
    if "no space left" in lowered:
        return "the disk filled up during the download. Free some space and try again."
    youtube = _is_youtube(url)
    if any(mark in lowered for mark in _SIGN_IN_WALL) or (youtube and any(mark in lowered for mark in _YOUTUBE_REFUSALS)):
        site = "YouTube" if youtube else "This site"
        return f"{site} refused this link: it wants a signed-in session or thinks this machine is a bot. {_USE_THE_FILE}"
    return f"download failed: {text[:400].rstrip('.')}. {_USE_THE_FILE}"


def _downloaded_path(info: dict) -> Optional[str]:
    for item in info.get("requested_downloads") or []:
        path = item.get("filepath")
        if path and os.path.exists(path):
            return path
    path = info.get("filepath") or info.get("_filename")
    return path if path and os.path.exists(path) else None


def _from_url(url: str) -> SourceVideo:
    import yt_dlp

    out_dir = settings.content_path / "long"
    out_dir.mkdir(parents=True, exist_ok=True)
    # Look before downloading: noplaylist only covers watch?v=...&list= links, so a
    # channel link would otherwise download every video before being refused.
    options = {**_ydl_options(out_dir), "extract_flat": "in_playlist", "playlist_items": "1"}
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                raise IngestError("download returned nothing")
            if info.get("entries") is not None:
                raise IngestError("that link is a playlist or channel; paste one video")
            if info.get("is_live"):
                raise IngestError("live streams are not supported")
            if info.get("duration") and info["duration"] < settings.clip_source_min_sec:
                raise IngestError(too_short(info["duration"]))
            info = ydl.process_ie_result(info, download=True)
    except IngestError:
        raise
    except Exception as exc:
        raise IngestError(_download_failure(url, exc)) from exc
    path = _downloaded_path(info)
    if path is None:
        raise IngestError("download finished but the file is missing")
    # Cleanup ages downloads by mtime, and a reused file keeps its old one.
    os.utime(path, None)
    return SourceVideo(
        path=path,
        title=info.get("title") or "",
        description=(info.get("description") or "")[:4000],
        author=info.get("uploader_id") or info.get("channel_id") or "",
        author_name=info.get("uploader") or info.get("channel") or "",
        url=info.get("webpage_url") or url,
        source=(info.get("extractor_key") or "web").lower(),
        source_id=str(info.get("id") or hashlib.sha1(url.encode()).hexdigest()[:16]),
        keywords=list(info.get("tags") or [])[:20],
    )


def _is_on_disk(text: str) -> bool:
    try:
        return Path(text).exists()
    except OSError:  # a long link is too long to be a file name
        return False


def _as_pasted(source: str) -> str:
    """Tidy what a person pasted: stray quotes, and a link copied without its https://."""
    text = source.strip()
    if len(text) >= 2 and (text[0], text[-1]) in _QUOTE_PAIRS:
        text = text[1:-1].strip()
    if not is_url(text) and _BARE_LINK.match(text) and not _is_on_disk(text):
        return f"https://{text}"
    return text


def will_download(source: str) -> bool:
    """Whether fetching this is the slow kind, rather than reading a file already here."""
    return is_url(_as_pasted(source))


def fetch(source: str) -> SourceVideo:
    source = _as_pasted(source)
    if not source:
        raise IngestError("no link or file given")
    return _from_url(source) if is_url(source) else _from_file(source)
