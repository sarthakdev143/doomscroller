"""SAAS_TRUST_PROXY=edge: the origin only answers requests relayed by our Cloudflare Pages Function proxy.

The proxy adds three headers (and must strip any client-sent X-DS-* first):
    X-DS-Edge-Auth:  SAAS_EDGE_SECRET
    X-DS-Client-IP:  the visitor's IP (from Cloudflare's CF-Connecting-IP)
    X-DS-Client-Sig: hex(HMAC-SHA256(key=SAAS_EDGE_SECRET, msg=f"{ip}|{floor(unix_seconds / 60)}"))
    X-DS-Client-Country: optional, the visitor's country (becomes CF-IPCountry: what billing prices in)

`EdgeGate` (pure ASGI, installed outermost so bans, rate limits and logs all see the real client) refuses
with 403 anything without the right secret (so the raw origin URL is useless), anything whose IP signature
is not valid for the current minute +-10, and duplicated X-DS-* headers. It then sets the ASGI client
address to the signed IP and removes the X-DS-* headers, so `saas.common.client_ip()` (which, in this mode,
reads the connection address) returns the real visitor everywhere. With the secret empty it refuses
everything: a misconfigured edge mode fails closed. Webhooks must be routed through the proxy too.

The +-10 minute window absorbs origin clock drift (#258): a matched signed minute more than 2 minutes from
the origin clock logs a clock-skew warning, and `bad_client_ip` denials log redacted diagnostics (IP form
class, signature length/8-char prefix, and any match found by a wider probe, i.e. a skewed but genuine
signature) without the IP or the signature.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import time
from typing import Optional

from fastapi import FastAPI
from starlette.types import ASGIApp, Receive, Scope, Send

from ..config import settings

log = logging.getLogger("saas.auth.edge")

H_AUTH, H_IP, H_SIG = b"x-ds-edge-auth", b"x-ds-client-ip", b"x-ds-client-sig"
H_COUNTRY = b"x-ds-client-country"  # Cloudflare's country for the visitor; trusted only with the secret above
OURS = (H_AUTH, H_IP, H_SIG, H_COUNTRY)
WINDOW_MINUTES = 10  # accepted signed-minute range: replay life grows to 21 min; still needs secret + exact IP
SKEW_WARN_MINUTES = 2  # matched offset beyond this logs a clock-skew warning
PROBE_MINUTES = 120  # denial diagnostics: probe this far for a genuine but skewed signature (never accepted)
_HEX = frozenset("0123456789abcdef")


def client_sig(secret: str, ip: str, minute: int) -> str:
    return hmac.new(secret.encode("utf-8"), f"{ip}|{minute}".encode("utf-8"), hashlib.sha256).hexdigest()


def _sig_text_forms(ip: str) -> list[str]:
    """Every text form of the same address a proxy may have signed (#258): the received text as-is, Python's
    canonical `str(ipaddress)` form, and the dotted quad for an IPv4-mapped IPv6 address (the Worker folds
    ::ffff:a.b.c.d to a.b.c.d before signing). All forms parse to the same address, so accepting any of them
    only forgives spelling, never a different client."""
    forms = [ip]
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return forms
    candidates = [str(addr)]
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        candidates.append(str(mapped))
    for form in candidates:
        if form not in forms:
            forms.append(form)
    return forms


def verify_client_ip_offset(secret: str, ip: str, sig: str, *, now: Optional[float] = None,
                            span: int = WINDOW_MINUTES) -> Optional[int]:
    """The signed minute's offset in minutes from the gate's clock when `sig` matches, else None.
    Checks every minute and every accepted text form (no early exit) so the compare stays constant-time."""
    if not secret or not ip or not sig or len(sig) != 64:
        return None
    forms = _sig_text_forms(ip)
    minute = int((time.time() if now is None else now) // 60)
    ok = False
    offset: Optional[int] = None
    given = sig.lower().encode("utf-8")
    for m in range(minute - span, minute + span + 1):
        for form in forms:
            hit = hmac.compare_digest(client_sig(secret, form, m).encode("utf-8"), given)
            ok |= hit  # check all: no early exit
            if hit and offset is None:  # only the attacker's own known signature is attributed; no secret leaks
                offset = m - minute
    return offset if ok else None


def verify_client_ip(secret: str, ip: str, sig: str, *, now: Optional[float] = None) -> bool:
    return verify_client_ip_offset(secret, ip, sig, now=now) is not None


def _ip_form(raw_ip: str) -> str:
    """The received IP header's shape class for diagnostics; the address itself is never logged."""
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return "invalid"
    if getattr(addr, "ipv4_mapped", None) is not None:
        return "mapped"
    return "ipv4" if addr.version == 4 else "ipv6"


def _sig_prefix(sig: str) -> str:
    s = sig.lower()
    return s[:8] if len(s) >= 8 and set(s) <= _HEX else "nonhex"


def enabled() -> bool:
    return settings.trust_proxy.lower() == "edge"


class EdgeGate:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not enabled():
            await self.app(scope, receive, send)
            return
        found: dict[bytes, list[bytes]] = {}
        for k, v in scope.get("headers") or []:
            if k.lower() in OURS:
                found.setdefault(k.lower(), []).append(v)
        if any(len(v) > 1 for v in found.values()):
            await _deny(scope, send, "edge_headers", "Request refused.")
            return
        secret = settings.edge_secret or ""
        auth = (found.get(H_AUTH) or [b""])[0]
        if not secret or not hmac.compare_digest(auth, secret.encode("utf-8")):
            await _deny(scope, send, "edge_only", "Use the public site address.")
            return
        raw_ip = (found.get(H_IP) or [b""])[0].decode("latin-1").strip()
        sig = (found.get(H_SIG) or [b""])[0].decode("latin-1").strip()
        try:
            # One downstream identity per received header (Python's form), whichever signature form verified.
            ip = str(ipaddress.ip_address(raw_ip))
        except ValueError:
            ip = ""
        offset = verify_client_ip_offset(secret, raw_ip, sig) if ip else None
        if offset is None:
            skew = verify_client_ip_offset(secret, raw_ip, sig, span=PROBE_MINUTES) if ip else None
            log.warning("edge bad_client_ip ip_form=%s sig_len=%d sig_prefix=%s skew_minutes=%s",
                        _ip_form(raw_ip), len(sig), _sig_prefix(sig), f"{skew:+d}" if skew is not None else None)
            await _deny(scope, send, "bad_client_ip", "Request refused.")
            return
        if abs(offset) > SKEW_WARN_MINUTES:
            log.warning("edge clock skew: signed minute is %+d min from origin clock (window ±%d); "
                        "origin clock needs syncing (w32time)", offset, WINDOW_MINUTES)
        country = (found.get(H_COUNTRY) or [b""])[0].decode("latin-1").strip().upper()
        scope = dict(scope)
        scope["client"] = (ip, 0)
        # The proxy's country replaces any CF-IPCountry: saas.common.client_country reads it in this mode.
        scope["headers"] = [(k, v) for k, v in scope.get("headers") or []
                            if k.lower() not in OURS and k.lower() != b"cf-ipcountry"]
        if len(country) == 2 and country.isalpha() and country.isascii():  # #290: éé must omit, not crash
            scope["headers"].append((b"cf-ipcountry", country.encode("ascii")))
        await self.app(scope, receive, send)


async def _deny(scope: Scope, send: Send, code: str, message: str) -> None:
    body = json.dumps({"error": code, "message": message}).encode("utf-8")
    # #182: the gate is outermost, so a denial bypasses send_wrapper; stamp the same security headers here.
    from ..security.middleware import _security_headers  # late import: avoids an auth <-> security cycle

    nonce = secrets.token_urlsafe(16)
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
               (b"cache-control", b"no-store")]
    have = {"content-type", "content-length", "cache-control"}
    for name, value in _security_headers(scope.get("path") or "/", nonce):
        if name.lower() not in have:
            headers.append((name.lower().encode("latin-1"), value.encode("latin-1")))
    await send({"type": "http.response.start", "status": 403, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def install(app: FastAPI) -> None:
    """Add the gate as the outermost middleware (call after every other middleware is installed).

    Install-order trap: add_middleware wraps the app, so installing EdgeGate before another middleware would put
    that middleware outside the gate and hide the signed client IP from it. Keep this the last install in create_app.
    """
    if enabled():
        log.warning("SAAS_TRUST_PROXY=edge: edge gate accepts signed client IPs within ±%d minutes of the origin "
                    "clock; keep Windows time sync running (w32time) so the clock does not drift", WINDOW_MINUTES)
    app.add_middleware(EdgeGate)
