"""A YouTube channel's public RSS feed: no API key, no quota. The only network this package makes, all of it to
www.youtube.com at fixed paths (never a customer-typed host), so there is nothing to steer elsewhere.

The feed lists the channel's 15 newest uploads with their view counts, which is all Autopilot needs: what is new,
and how the Shorts it posted are doing (the brain's input).
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit

import httpx

from ..auth.errors import ApiError

FEED_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
CHANNEL_ID = re.compile(r"^UC[\w-]{22}$")
VIDEO_ID = re.compile(r"^[\w-]{11}$")
_HANDLE = re.compile(r"^@?([\w.-]{3,30})$")
_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com"}
_CANONICAL = re.compile(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"')
_EXTERNAL = re.compile(r'"externalId":"(UC[\w-]{22})"')
_NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
       "media": "http://search.yahoo.com/mrss/"}
MAX_BYTES = 2 * 1024 * 1024
TIMEOUT_S = 15.0
_UA = {"User-Agent": "Mozilla/5.0 (compatible; autopilot-feed/1)", "Accept-Language": "en"}


class FeedError(Exception):
    """The feed could not be read this time (network, YouTube, a removed channel). Retried on the next round."""


def get(url: str, *, method: str = "GET") -> tuple[int, str]:
    """(status, body) of one request to youtube.com. Tests replace this; nothing else here touches the network."""
    with httpx.Client(timeout=TIMEOUT_S, headers=_UA, follow_redirects=False, trust_env=False) as client:  # B-S8
        with client.stream(method, url) as res:
            body = b""
            for chunk in res.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise FeedError("too large")
            return res.status_code, body.decode("utf-8", "replace")


def _invalid() -> ApiError:
    return ApiError(400, "invalid_channel", "Paste your YouTube channel's link (youtube.com/@yourname) or its "
                                            "channel id (UC...).")


def resolve(text: str) -> str:
    """A channel link, @handle or UC id -> the channel id. A handle is looked up on its YouTube page."""
    raw = (text or "").strip()
    if CHANNEL_ID.match(raw):
        return raw
    handle = None
    if raw.startswith("@"):
        handle = raw
    else:
        parts = urlsplit(raw if "//" in raw else f"https://{raw}")
        if (parts.hostname or "").lower() not in _HOSTS:
            raise _invalid()
        path = [p for p in parts.path.split("/") if p]
        if len(path) >= 2 and path[0] == "channel" and CHANNEL_ID.match(path[1]):
            return path[1]
        if path and path[0].startswith("@"):
            handle = path[0]
        elif len(path) >= 2 and path[0] in ("c", "user"):
            return _id_from_page(f"https://www.youtube.com/{path[0]}/{path[1]}")
    m = _HANDLE.match(handle or "")
    if not m:
        raise _invalid()
    return _id_from_page(f"https://www.youtube.com/@{m.group(1)}")


def _id_from_page(url: str) -> str:
    if not re.match(r"^https://www\.youtube\.com/(@|c/|user/)[\w.-]{1,100}$", url):
        raise _invalid()
    try:
        status, body = get(url)
    except (httpx.HTTPError, FeedError):
        raise ApiError(503, "youtube_unreachable", "We couldn't reach YouTube to look that channel up. Try again.")
    found = (_CANONICAL.search(body) or _EXTERNAL.search(body)) if status == 200 else None
    if not found:
        raise ApiError(400, "channel_not_found", "We couldn't find that YouTube channel. Check the link.")
    return found.group(1)


def _when(text: Optional[str]) -> Optional[datetime]:
    try:
        return datetime.fromisoformat((text or "").replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def parse(xml: str) -> dict:
    """{"title", "entries": [{"video_id", "title", "published_at", "views"}]} from the feed's Atom, newest first."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        raise FeedError("not a feed")
    entries = []
    for e in root.findall("a:entry", _NS):
        vid = (e.findtext("yt:videoId", default="", namespaces=_NS) or "").strip()
        if not VIDEO_ID.match(vid):
            continue
        stats = e.find("media:group/media:community/media:statistics", _NS)
        views = stats.get("views") if stats is not None else None
        entries.append({"video_id": vid, "title": (e.findtext("a:title", default="", namespaces=_NS) or "")[:300],
                        "published_at": _when(e.findtext("a:published", namespaces=_NS)),
                        "views": int(views) if views and views.isdigit() else None})
    return {"title": (root.findtext("a:title", default="", namespaces=_NS) or "")[:200], "entries": entries}


def read(channel_id: str) -> dict:
    if not CHANNEL_ID.match(channel_id or ""):
        raise FeedError("bad channel id")
    try:
        status, body = get(FEED_URL.format(channel_id))
    except httpx.HTTPError as exc:
        raise FeedError(type(exc).__name__)
    if status != 200:
        raise FeedError(f"HTTP {status}")
    return parse(body)


def is_short(video_id: str) -> bool:
    """YouTube serves /shorts/<id> only for a Short (a normal video redirects to /watch). A failed check is not a
    Short: create_job's own probe still refuses what it can't clip."""
    if not VIDEO_ID.match(video_id or ""):
        return False
    try:
        status, _ = get(f"https://www.youtube.com/shorts/{video_id}", method="HEAD")
    except (httpx.HTTPError, FeedError):
        return False
    return status == 200
