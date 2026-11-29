"""HTTP plumbing the real providers share: one httpx client per call, streamed file bodies, host pinning.

* httpx logs every request URL at INFO, and Instagram's token endpoints take the token in the query string, so
  the httpx logger is held at WARNING here (the same rule as the clipper's B-roll code).
* Upload URLs come back from the platform (YouTube's resumable session, TikTok's upload_url). They are only
  followed when they are https and on the platform's own domain, so a tampered response cannot make the server
  send a customer's video, or its bearer token, anywhere else.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterator, Optional
from urllib.parse import urlsplit

import httpx

from ..config import publish_settings
from .base import PublishError

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class Http:
    """Holds an optional transport so tests drive the real code paths with httpx.MockTransport."""

    def __init__(self, transport: Optional[httpx.BaseTransport] = None):
        self.transport = transport

    def client(self, timeout: Optional[float] = None) -> httpx.Client:
        t = publish_settings.http_timeout_s if timeout is None else timeout
        return httpx.Client(timeout=httpx.Timeout(t, connect=min(15.0, t)), transport=self.transport,
                            follow_redirects=False)


def body(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def pinned(url: str, suffixes: tuple[str, ...], what: str) -> str:
    parts = urlsplit(url or "")
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or not any(host == s or host.endswith("." + s) for s in suffixes):
        raise PublishError("unexpected_upload_url", f"The platform answered with an unexpected {what}.",
                           kind="transient", detail=f"host={host!r}")
    return url


def file_slice(path: Path, start: int, length: int, block: int = 1024 * 1024) -> Iterator[bytes]:
    """Stream `length` bytes from `start` without reading the whole clip into memory."""
    with open(path, "rb") as fh:
        fh.seek(start)
        left = length
        while left > 0:
            data = fh.read(min(block, left))
            if not data:
                break
            left -= len(data)
            yield data


def network_error(exc: Exception, *, sent: bool, platform: str) -> PublishError:
    """A transport failure: before any bytes went it is a plain retry; after, nobody knows if it landed."""
    name = type(exc).__name__
    if sent:
        return PublishError("outcome_unknown", f"The connection to {platform} dropped while the video was going up.",
                            kind="unknown", detail=name)
    return PublishError("network", f"Couldn't reach {platform}. We'll try again shortly.", kind="transient",
                        detail=name)
