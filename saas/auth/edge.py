"""SAAS_TRUST_PROXY=edge: the origin only answers requests relayed by our Cloudflare Pages Function proxy.

The proxy adds three headers (and must strip any client-sent X-DS-* first):
    X-DS-Edge-Auth:  SAAS_EDGE_SECRET
    X-DS-Client-IP:  the visitor's IP (from Cloudflare's CF-Connecting-IP)
    X-DS-Client-Sig: hex(HMAC-SHA256(key=SAAS_EDGE_SECRET, msg=f"{ip}|{floor(unix_seconds / 60)}"))
    X-DS-Client-Country: optional, the visitor's country (becomes CF-IPCountry: what billing prices in)

`EdgeGate` (pure ASGI, installed outermost so bans, rate limits and logs all see the real client) refuses
with 403 anything without the right secret (so the raw origin URL is useless), anything whose IP signature
is not valid for the current minute +-2, and duplicated X-DS-* headers. It then sets the ASGI client
address to the signed IP and removes the X-DS-* headers, so `saas.common.client_ip()` (which, in this mode,
reads the connection address) returns the real visitor everywhere. With the secret empty it refuses
everything: a misconfigured edge mode fails closed. Webhooks must be routed through the proxy too.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import time
from typing import Optional

from fastapi import FastAPI
from starlette.types import ASGIApp, Receive, Scope, Send

from ..config import settings

H_AUTH, H_IP, H_SIG = b"x-ds-edge-auth", b"x-ds-client-ip", b"x-ds-client-sig"
H_COUNTRY = b"x-ds-client-country"  # Cloudflare's country for the visitor; trusted only with the secret above
OURS = (H_AUTH, H_IP, H_SIG, H_COUNTRY)
WINDOW_MINUTES = 2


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


def verify_client_ip(secret: str, ip: str, sig: str, *, now: Optional[float] = None) -> bool:
    if not secret or not ip or not sig or len(sig) != 64:
        return False
    forms = _sig_text_forms(ip)
    minute = int((time.time() if now is None else now) // 60)
    ok = False
    given = sig.lower().encode("utf-8")
    for m in range(minute - WINDOW_MINUTES, minute + WINDOW_MINUTES + 1):
        for form in forms:
            ok |= hmac.compare_digest(client_sig(secret, form, m).encode("utf-8"), given)  # check all: no early exit
    return ok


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
        if not ip or not verify_client_ip(secret, raw_ip, sig):
            await _deny(scope, send, "bad_client_ip", "Request refused.")
            return
        country = (found.get(H_COUNTRY) or [b""])[0].decode("latin-1").strip().upper()
        scope = dict(scope)
        scope["client"] = (ip, 0)
        # The proxy's country replaces any CF-IPCountry: saas.common.client_country reads it in this mode.
        scope["headers"] = [(k, v) for k, v in scope.get("headers") or []
                            if k.lower() not in OURS and k.lower() != b"cf-ipcountry"]
        if len(country) == 2 and country.isalpha():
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
    app.add_middleware(EdgeGate)
