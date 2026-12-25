"""Sending one webhook to a customer's URL without letting that URL reach this machine or its network.

The studio runs on the owner's laptop, so a webhook URL is an SSRF vector: a customer could point it at the router,
a printer, a dev server on 127.0.0.1 or a cloud metadata address. Every send therefore:

* **validates the URL** (`validate_url`, at create time and again before each send): https only, a host name (no IP
  literal, no `localhost` / `.local` / `.internal`), no credentials, port 443 or 1024-65535, ASCII path, no fragment,
  and every address the name resolves to must be public;
* **checks the address it connects to**: the name is resolved here with a time limit, non-public answers are dropped,
  and the connect itself runs inside `app.clipper.netguard.public_only()`, which refuses any non-public address at
  the socket (a DNS answer that changes between the check and the connect still cannot reach the LAN);
* **never follows a redirect**: a 3xx answer is a failed attempt, so a public URL cannot bounce the request to a
  private one, and `file:` or any other scheme is impossible because only https is ever spoken;
* **ignores proxies** (`HTTPS_PROXY` and friends): the request is written on a raw socket, so no environment
  setting can route it around the guard;
* **is bounded**: one wall-clock deadline covers DNS, connect, TLS, the request and the answer (every socket wait is
  set to the time left, so an endpoint that trickles a byte at a time still ends on time), and at most
  `max_response_bytes` of the answer are read.

`allow_insecure_localhost` (tests and local development, never in prod) lets http:// reach 127.0.0.1 / localhost /
::1 and nothing else, without the socket guard.
"""
from __future__ import annotations

import concurrent.futures
import ipaddress
import socket
import ssl
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

from ..auth.errors import ApiError
from ..config import settings
from ..jobs import ssrf
from .config import webhook_settings

MAX_URL_LENGTH = 2000
_MAX_HEADER_BYTES = 32_768
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".intranet", ".lan", ".home", ".home.arpa", ".corp",
                     ".private", ".test", ".invalid", ".example")
_LOOPBACK_NAMES = ("localhost", "127.0.0.1", "::1")
_resolver = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="saas-webhook-dns")


def _refuse(message: str) -> ApiError:
    return ApiError(400, "invalid_url", message)


def insecure_localhost_allowed() -> bool:
    return bool(webhook_settings.allow_insecure_localhost) and not settings.is_prod


def _own_hosts() -> set[str]:
    """This service's own public host names: an endpoint there would only call us back."""
    hosts = set()
    for raw in (settings.public_url, getattr(settings, "site_url", "")):
        try:
            host = (urlsplit(str(raw or "")).hostname or "").lower().rstrip(".")
        except ValueError:
            host = ""
        if host:
            hosts.add(host)
    return hosts


def _resolve(host: str, port: int, timeout: float) -> list[str]:
    """Every address the name resolves to, within `timeout`. Raises OSError (incl. TimeoutError) on failure."""
    fut = _resolver.submit(ssrf.resolve_host, host, port)
    try:
        return list(dict.fromkeys(fut.result(timeout=max(0.05, timeout))))
    except concurrent.futures.TimeoutError:
        raise TimeoutError("dns") from None


def _is_loopback_literal(raw: str) -> bool:
    try:
        return ipaddress.ip_address(raw.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def validate_url(raw: object, *, resolve: bool = True) -> str:
    """The endpoint URL, rebuilt from its parts, or ApiError(400, "invalid_url")."""
    if not isinstance(raw, str):
        raise _refuse("Enter the endpoint's full https:// URL.")
    raw = raw.strip()
    if not raw or len(raw) > MAX_URL_LENGTH or any(ord(c) < 33 or ord(c) == 127 for c in raw) or "\\" in raw:
        raise _refuse("Enter the endpoint's full https:// URL, without spaces.")
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        raise _refuse("That URL can't be read. Check the host and port.")
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").rstrip(".").lower()
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise _refuse("Leave user names and passwords out of the URL. Verify the signature instead.")
    if not host:
        raise _refuse("Enter the endpoint's full https:// URL.")
    local = insecure_localhost_allowed() and host in _LOOPBACK_NAMES
    if scheme != "https" and not (local and scheme == "http"):
        raise _refuse("Webhook URLs must start with https://.")
    path, query = parts.path or "/", parts.query
    if not all(32 < ord(c) < 127 for c in path + query):
        raise _refuse("Percent-encode anything outside plain ASCII in the URL's path.")
    if local:
        return urlunsplit((scheme, parts.netloc.lower(), path, query, ""))
    # A-S7: port policy first — before DNS — so a refused port never even probes the host.
    if port is not None and port != 443:
        raise _refuse("Webhook URLs must use port 443.")
    try:
        ipaddress.ip_address(host.strip("[]"))
        raise _refuse("Use a host name, not an IP address.")
    except ValueError:
        pass
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise _refuse("That host name can't be used.")
    if host in _LOOPBACK_NAMES or "." not in host or host.endswith(_BLOCKED_SUFFIXES):
        raise _refuse("The endpoint must be on the public internet.")
    if host in _own_hosts():
        raise _refuse("The endpoint can't be this service's own address.")
    if resolve:
        try:
            addrs = _resolve(host, port or 443, webhook_settings.connect_timeout_s)
        except OSError:
            raise _refuse("That host name could not be found.")
        if not addrs or not all(ssrf.is_public_address(a) for a in addrs):
            raise _refuse("That host points at a private address. Webhooks only go to the public internet.")
    netloc = host if port in (None, 443) else f"{host}:{port}"
    return urlunsplit(("https", netloc, path, query, ""))


# ---- one attempt ------------------------------------------------------------------------------------------------

@dataclass
class Result:
    ok: bool
    status: Optional[int] = None
    error: Optional[str] = None  # machine code, stored on the delivery
    message: str = ""  # what the delivery log shows the customer (never an address or a stack trace)
    body: bytes = b""
    duration_ms: int = 0


class _Deadline:
    def __init__(self, seconds: float):
        self.end = time.monotonic() + max(0.1, float(seconds))

    def left(self) -> float:
        return self.end - time.monotonic()

    def wait(self, cap: Optional[float] = None) -> float:
        left = self.left()
        if left <= 0:
            raise TimeoutError("deadline")
        return min(left, cap) if cap is not None else left


def _request_bytes(host_header: str, target: str, body: bytes, headers: dict[str, str]) -> bytes:
    lines = [f"POST {target} HTTP/1.1", f"Host: {host_header}", "Accept: */*", "Connection: close",
             f"Content-Length: {len(body)}"]
    for name, value in headers.items():
        clean = str(value).replace("\r", " ").replace("\n", " ")
        lines.append(f"{name}: {clean}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace") + body


def _parse_head(head: bytes) -> tuple[int, dict[str, str]]:
    text = head.decode("latin-1", "replace")
    first, _, rest = text.partition("\r\n")
    pieces = first.split(" ", 2)
    if len(pieces) < 2 or not pieces[0].startswith("HTTP/") or not pieces[1].isdigit():
        raise ValueError("status line")
    fields = {}
    for line in rest.split("\r\n"):
        name, sep, value = line.partition(":")
        if sep:
            fields[name.strip().lower()] = value.strip()
    return int(pieces[1]), fields


def _dechunk(raw: bytes) -> bytes:
    """Best effort, for the log only: the body of a chunked answer without its size lines."""
    out, rest = bytearray(), raw
    while rest:
        size_line, sep, rest = rest.partition(b"\r\n")
        if not sep:
            break
        try:
            size = int(size_line.split(b";", 1)[0].strip() or b"0", 16)
        except ValueError:
            return bytes(raw)
        if size == 0:
            break
        out += rest[:size]
        rest = rest[size + 2:]
    return bytes(out)


def _close(sock: Optional[socket.socket]) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


def _body_complete(body: bytes, fields: dict[str, str]) -> bool:
    if len(body) >= webhook_settings.max_response_bytes:
        return True
    length = fields.get("content-length", "")
    if length.isdigit() and len(body) >= int(length):
        return True
    return "chunked" in fields.get("transfer-encoding", "").lower() and body.endswith(b"0\r\n\r\n")


def _exchange(sock: socket.socket, request: bytes, deadline: _Deadline) -> tuple[int, bytes]:
    """Send the request and read the answer: the status line and headers within the deadline (else TimeoutError),
    then as much of the body as arrives before it is complete, capped, closed or out of time."""
    sock.settimeout(deadline.wait())
    sock.sendall(request)
    buf = bytearray()
    status, fields, body_at = None, {}, -1
    while True:
        if status is None:
            end = buf.find(b"\r\n\r\n")
            if end >= 0:
                code, head = _parse_head(bytes(buf[:end]))
                if 100 <= code < 200:  # an interim answer (100 Continue): the real one follows
                    del buf[:end + 4]
                    continue
                status, fields, body_at = code, head, end + 4
            elif len(buf) > _MAX_HEADER_BYTES:
                raise ValueError("headers too large")
        if status is not None and _body_complete(bytes(buf[body_at:]), fields):
            break
        try:
            sock.settimeout(deadline.wait())
            chunk = sock.recv(16_384)
        except (socket.timeout, TimeoutError):
            if status is None:
                raise
            break  # the answer's status is in: the rest of the body is only for the log
        if not chunk:
            break
        buf += chunk
    if status is None:
        raise ValueError("no answer")
    body = bytes(buf[body_at:body_at + webhook_settings.max_response_bytes])
    if "chunked" in fields.get("transfer-encoding", "").lower():
        body = _dechunk(body)
    return status, body


def post(url: str, body: bytes, headers: dict[str, str]) -> Result:
    """POST `body` to `url` once. Never raises: every failure is a Result with an error code and a plain message."""
    started = time.monotonic()

    def done(result: Result) -> Result:
        result.duration_ms = int((time.monotonic() - started) * 1000)
        return result

    try:
        url = validate_url(url, resolve=False)
    except ApiError as exc:
        return done(Result(False, error="invalid_url", message=exc.message))
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    https = parts.scheme == "https"
    port = parts.port or (443 if https else 80)
    local = insecure_localhost_allowed() and host in _LOOPBACK_NAMES
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    host_header = parts.netloc
    deadline = _Deadline(webhook_settings.timeout_s)
    from app.clipper import netguard  # stdlib only; refuses non-public addresses at connect time

    sock: Optional[socket.socket] = None
    try:
        try:
            addrs = [host] if _is_loopback_literal(host) else _resolve(host, port, deadline.wait(
                webhook_settings.connect_timeout_s))
        except OSError:
            return done(Result(False, error="dns_failed", message="The endpoint's host name could not be found."))
        if local:
            addrs = [a for a in addrs if _is_loopback_literal(a)]
        else:
            addrs = [a for a in addrs if ssrf.is_public_address(a)]
        if not addrs:
            return done(Result(False, error="blocked_address",
                               message="The endpoint's host points at a private address, so nothing was sent."))
        guard = netguard.public_only() if not local else _no_guard()
        with guard:
            last: Optional[Exception] = None
            for addr in addrs[:2]:
                try:
                    sock = socket.create_connection((addr, port), timeout=deadline.wait(
                        webhook_settings.connect_timeout_s))
                    break
                except netguard.BlockedConnection:
                    return done(Result(False, error="blocked_address",
                                       message="The endpoint's host points at a private address, so nothing was sent."))
                except OSError as exc:
                    last = exc
            if sock is None:
                if isinstance(last, (socket.timeout, TimeoutError)):
                    return done(Result(False, error="timeout", message="The endpoint didn't accept a connection in time."))
                return done(Result(False, error="connect_failed", message="The endpoint refused the connection."))
            if https:
                ctx = _tls_context()
                sock.settimeout(deadline.wait(webhook_settings.connect_timeout_s))
                try:
                    sock = ctx.wrap_socket(sock, server_hostname=host)
                except ssl.SSLCertVerificationError:
                    return done(Result(False, error="tls_failed",
                                       message="The endpoint's TLS certificate isn't valid for its host name."))
                except ssl.SSLError:
                    return done(Result(False, error="tls_failed", message="The TLS handshake with the endpoint failed."))
            status, answer = _exchange(sock, _request_bytes(host_header, target, body, headers), deadline)
    except (socket.timeout, TimeoutError):
        return done(Result(False, error="timeout",
                           message=f"The endpoint didn't answer within {webhook_settings.timeout_s:g} seconds."))
    except ValueError:
        return done(Result(False, error="invalid_response", message="The endpoint's answer wasn't valid HTTP."))
    except ssl.SSLError:
        return done(Result(False, error="tls_failed", message="The TLS connection to the endpoint failed."))
    except OSError:
        return done(Result(False, error="connection_lost", message="The connection to the endpoint was lost."))
    finally:
        _close(sock)
    if 200 <= status < 300:
        return done(Result(True, status=status, body=answer))
    if 300 <= status < 400:
        return done(Result(False, status=status, body=answer, error="redirect",
                           message=f"The endpoint answered {status}. Webhooks never follow redirects: register the "
                                   f"final URL."))
    return done(Result(False, status=status, body=answer, error="http_error",
                       message=f"The endpoint answered {status}."))


class _no_guard:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


_TLS: Optional[ssl.SSLContext] = None


def _tls_context() -> ssl.SSLContext:
    global _TLS
    if _TLS is None:
        try:
            import certifi

            ctx = ssl.create_default_context(cafile=certifi.where())
        except ImportError:  # pragma: no cover - certifi ships with httpx
            ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        _TLS = ctx
    return _TLS
