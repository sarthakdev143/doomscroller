"""Small helpers every saas module shares. Integrator-owned; keep it dependency-free."""
from __future__ import annotations

import ipaddress
import logging
import secrets
import uuid
from datetime import datetime, timezone

from fastapi import Request

from .config import settings

_log = logging.getLogger("saas.common")
_warned_trust: set[str] = set()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str = "") -> str:
    """Opaque, unguessable, URL-safe id. Never expose autoincrement ids (enumeration)."""
    return f"{prefix}{uuid.uuid4().hex}"


def token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def _valid_ip(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        return str(ipaddress.ip_address(raw.strip()))
    except ValueError:
        return None


def client_ip(request: Request) -> str:
    """The caller's IP, trusting proxy headers only when SAAS_TRUST_PROXY says the proxy exists.

    Trusting X-Forwarded-For from the open internet lets any client pick its own IP and walk
    past every per-IP limit, ban and fingerprint cluster, so the default trusts nothing.
    """
    mode = settings.trust_proxy.lower()
    if mode == "cloudflare" and settings.is_prod and "cloudflare" not in _warned_trust:
        # A-S8: forgeable if the origin bypasses Cloudflare; edge mode is the prod answer.
        _warned_trust.add("cloudflare")
        _log.warning("SAAS_TRUST_PROXY=cloudflare in prod: CF headers are forgeable if the origin "
                     "is reachable directly. Prefer SAAS_TRUST_PROXY=edge (signed) in production.")
    if mode == "cloudflare":
        ip = _valid_ip(request.headers.get("cf-connecting-ip"))
        if ip:
            return ip
    elif mode == "forwarded":
        xff = request.headers.get("x-forwarded-for", "")
        # The right-most entry was appended by our own proxy; earlier ones are client-supplied. Walk right-to-left
        # past junk (e.g. "unknown") to the first valid address; the edge mode never trusts this header (#187).
        for part in reversed(xff.split(",")):
            ip = _valid_ip(part.strip())
            if ip:
                return ip
    return (request.client.host if request.client else None) or "0.0.0.0"


def client_country(request: Request) -> str | None:
    """Cloudflare's country header, when behind Cloudflare (or the edge proxy, whose gate sets it from its signed
    request: saas/auth/edge.py). GeoIP enrichment lives in saas.tracking.

    A-S8 (2026-12-25 audit): in `cloudflare` mode the header is only as honest as the network
    path — if the origin is reachable without Cloudflare in front, anyone can forge their
    country (and hence their price tier). Prod must use `edge` mode (signed headers) or a
    firewall that only admits Cloudflare; `cloudflare` mode in prod logs a loud warning.
    """
    if settings.trust_proxy.lower() in ("cloudflare", "edge"):
        cc = (request.headers.get("cf-ipcountry") or "").strip().upper()
        if len(cc) == 2 and cc not in ("XX", "T1"):
            return cc
    return None
