"""Customer links must never reach this machine's own services or its LAN (the SaaS runs on the owner's laptop).

Validating the link a customer pastes is not enough on its own. yt-dlp follows that link wherever its extractors
and the web send it: ``facebook.com/flx/warn/?u=<anything>`` is turned by yt-dlp's FacebookRedirectURL extractor
into a fetch of ``<anything>``, a few hundred extractors accept any host (Mediasite, for one), HTTP redirects are
followed, and DNS can answer differently by the time the fetch happens. So two locks sit on every customer fetch:

* **A socket guard.** Each TCP connect is checked against the address actually being connected to, and refused
  (:class:`BlockedConnection`) unless it is a public address: no loopback, private, link-local (cloud metadata),
  CGNAT, multicast, reserved or unspecified ones, and no IPv4-mapped / 6to4 / Teredo wrapping of them. A hostname
  passed to ``connect`` is resolved here and the checked address is the one connected to.
* **An extractor allowlist.** A link on a supported platform runs only that set of platforms' extractors
  (:data:`PLATFORM_MODULES`), so a redirect extractor can hand off to another supported platform but not to an
  any-host extractor. A link on a host outside that table (the operator widened ``SAAS_ALLOWED_SOURCE_DOMAINS``)
  gets yt-dlp's defaults minus the generic extractor; the socket guard still holds.

Two ways in:

* ``python -m app.clipper.netguard <yt-dlp arguments> -- <url>`` runs the yt-dlp CLI with the guard on for the
  whole process and the allowlist for that URL (saas/jobs/probe.py, the estimate).
* :func:`public_only` turns the guard on for the calling thread only (app.clipper.ingest, the job's download).

A configured proxy (``--proxy``, or the ``allow`` argument) is let through, and then the proxy decides where the
request goes: the guard can only see the connection to the proxy. Do not point a customer fetch at a proxy that
can reach the LAN.

Residual surface (B-N5, 2026-12-25 audit): the guard patches ``socket.socket.connect/connect_ex`` in-process.
Paths that bypass it: raw UDP/sendmsg, TLS stacks with a custom BIO, and subprocesses that spawn their own
network stack (ffmpeg's HLS/DASH demuxer inside the engine). Mitigations in place: ffprobe is whitelisted to
the ``file`` protocol for uploads (saas/jobs/probe.py), the yt-dlp entry points run under ``python -m
app.clipper.netguard`` (whole-process guard), and customer downloads go through the extractor allowlist above.
A future hardening step is an egress firewall rule on the host; until then this is a documented residual,
not a silent one.

It also holds the one rewrite of a link into the form yt-dlp can fetch (:func:`fetchable_url`: a Vimeo page link
becomes its player URL), so the estimate and the download fetch the same thing.

Stdlib only at import time and nothing from app.config, so the SaaS web process can run it as a subprocess, and
import it (saas/jobs/probe.py uses :func:`fetchable_url`), without loading the owner's settings. yt_dlp is imported
lazily.
"""
from __future__ import annotations

import ipaddress
import re
import socket
import sys
import threading
from contextlib import contextmanager
from typing import Iterable, Iterator, Optional, Sequence
from urllib.parse import parse_qsl, urlsplit

_CGNAT = ipaddress.ip_network("100.64.0.0/10")

# Supported platform -> the yt-dlp extractor modules that serve it. Keep in step with the SaaS's default
# SAAS_ALLOWED_SOURCE_DOMAINS (saas/config.py); a test checks every default domain has an entry.
PLATFORM_MODULES: dict[str, tuple[str, ...]] = {
    "youtube.com": ("youtube",), "youtu.be": ("youtube",),
    "vimeo.com": ("vimeo",),
    "twitch.tv": ("twitch",),
    "loom.com": ("loom",),
    "x.com": ("twitter",), "twitter.com": ("twitter",),
    "tiktok.com": ("tiktok",),
    "instagram.com": ("instagram",),
    "facebook.com": ("facebook",), "fb.watch": ("facebook",),
    "drive.google.com": ("googledrive",),
    "dropbox.com": ("dropbox",),
    "rumble.com": ("rumble",),
    "kick.com": ("kick",),
}
FALLBACK_EXTRACTORS = ("default", "-generic")


class BlockedConnection(ConnectionRefusedError):
    """A customer fetch tried to connect to a non-public address."""


def is_public_address(raw: str) -> bool:
    """Same rule as saas.jobs.ssrf.is_public_address (a test keeps them in step)."""
    try:
        addr = ipaddress.ip_address(str(raw).split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        elif addr.sixtofour is not None:
            addr = addr.sixtofour
        elif addr.teredo is not None:
            return False
    if (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_reserved
            or addr.is_unspecified or not addr.is_global):
        return False
    if isinstance(addr, ipaddress.IPv4Address) and addr in _CGNAT:
        return False
    return True


# ---- the socket guard -----------------------------------------------------------------------------

_state = threading.local()
_everywhere = False
_allowed: set[tuple[str, int]] = set()  # (ip, port) endpoints let through: a configured proxy
_allowed_lock = threading.Lock()
_install_lock = threading.Lock()
_original_connect = socket.socket.connect
_original_connect_ex = socket.socket.connect_ex
_installed = False


def _active() -> bool:
    return _everywhere or getattr(_state, "depth", 0) > 0


def _endpoints(host: str, port: int) -> list[str]:
    try:
        return list(dict.fromkeys(info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
    except (OSError, UnicodeError):
        return []


def _checked(sock: socket.socket, address):
    """The address to connect to, after refusing anything that is not public (or explicitly allowed)."""
    if sock.family not in (socket.AF_INET, socket.AF_INET6) or not isinstance(address, tuple) or len(address) < 2:
        return address
    host, port = str(address[0]), int(address[1])
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        literal, candidates = True, [host]
    except ValueError:  # a name: resolve it here, so the address checked is the address used
        literal, candidates = False, _endpoints(host, port)
        if not candidates:
            raise BlockedConnection(f"could not resolve {host!r}")
    with _allowed_lock:
        allowed = set(_allowed)
    for ip in candidates:
        if not literal and (":" in ip) != (sock.family == socket.AF_INET6):
            continue  # an answer for the other address family than this socket's
        if (_normal(ip), port) in allowed or is_public_address(ip):
            return (ip, port, *address[2:]) if len(address) > 2 else (ip, port)
    raise BlockedConnection(f"refused a connection to a non-public address ({candidates[0]}:{port})")


def _normal(ip: str) -> str:
    try:
        return str(ipaddress.ip_address(ip.split("%", 1)[0]))
    except ValueError:
        return ip


def _guarded_connect(self, address):
    if _active():
        address = _checked(self, address)
    return _original_connect(self, address)


def _guarded_connect_ex(self, address):
    if _active():
        address = _checked(self, address)
    return _original_connect_ex(self, address)


def install() -> None:
    """Patch socket.socket once; the check only runs while a guard is active (see public_only / enforce)."""
    global _installed
    with _install_lock:
        if _installed:
            return
        socket.socket.connect = _guarded_connect
        socket.socket.connect_ex = _guarded_connect_ex
        _installed = True


def allow_endpoint(url_or_hostport: Optional[str]) -> None:
    """Let one endpoint through the guard (a configured proxy). Accepts a URL or host:port; empty is a no-op."""
    raw = (url_or_hostport or "").strip()
    if not raw:
        return
    parts = urlsplit(raw if "://" in raw else f"//{raw}")
    host = parts.hostname
    try:
        port = parts.port or {"https": 443, "http": 80, "socks5": 1080, "socks5h": 1080, "socks4": 1080,
                              "socks4a": 1080}.get(parts.scheme.lower(), 80)
    except ValueError:
        return
    if not host:
        return
    try:
        ipaddress.ip_address(host)
        ips = [host]
    except ValueError:
        ips = _endpoints(host, port)
    with _allowed_lock:
        for ip in ips:
            _allowed.add((_normal(ip), port))


def enforce() -> None:
    """Guard every connection this process makes from now on (the yt-dlp CLI process)."""
    global _everywhere
    install()
    _everywhere = True


@contextmanager
def public_only(allow: Iterable[Optional[str]] = ()) -> Iterator[None]:
    """Guard every connection made by the calling thread inside the block."""
    install()
    for endpoint in allow:
        allow_endpoint(endpoint)
    _state.depth = getattr(_state, "depth", 0) + 1
    try:
        yield
    finally:
        _state.depth -= 1


# ---- the extractor allowlist ----------------------------------------------------------------------

def platform_modules(url: str) -> Optional[tuple[str, ...]]:
    """Every supported platform's modules when the URL is on one of them, else None."""
    try:
        host = (urlsplit(str(url)).hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    for domain in PLATFORM_MODULES:
        if host == domain or host.endswith("." + domain):
            return tuple(sorted({m for mods in PLATFORM_MODULES.values() for m in mods}))
    return None


def extractor_names(modules: Sequence[str]) -> list[str]:
    """Exact-match patterns (yt-dlp's allowed_extractors are regexes) for every extractor in these modules."""
    from yt_dlp.extractor import gen_extractor_classes

    wanted = {f"yt_dlp.extractor.{m}" for m in modules}
    names = []
    for ie in gen_extractor_classes():
        module = getattr(ie, "_module", None) or ie.__module__
        if module in wanted:
            names.append(re.escape(ie.IE_NAME.lower()))
    return list(dict.fromkeys(names))


def extractors_for(url: str) -> list[str]:
    """yt-dlp's `allowed_extractors` for a customer link."""
    modules = platform_modules(url)
    names = extractor_names(modules) if modules else []
    return names or list(FALLBACK_EXTRACTORS)


# ---- the form of a link that yt-dlp can fetch -----------------------------------------------------

# Since 2026 yt-dlp reads a vimeo.com/<id> page through Vimeo's web API, which refuses anyone not signed in ("the
# web client only works when logged-in"). The player page, player.vimeo.com/video/<id>, still plays an embeddable
# public video to anyone. Its unlisted hash has to travel as ?h=: yt-dlp sends a /<id>/<hash> path to the same
# signed-in API.
_VIMEO_PAGE_HOSTS = ("vimeo.com", "www.vimeo.com")
_VIMEO_ID = r"(?P<id>[0-9]{1,15})"
_VIMEO_PATH_HASH = r"(?:/(?P<hash>[0-9a-fA-F]{10}))?/?"
_VIMEO_VIDEO_PAGES = tuple(re.compile(form + _VIMEO_PATH_HASH) for form in (
    rf"/{_VIMEO_ID}",
    rf"/channels/[^/]+/{_VIMEO_ID}",
    rf"/groups/[^/]+/videos/{_VIMEO_ID}",
    rf"/(?:album|showcase)/[^/]+/video/{_VIMEO_ID}",
))
_VIMEO_PLAYER = re.compile(rf"/video/{_VIMEO_ID}{_VIMEO_PATH_HASH}")
_VIMEO_HASH = re.compile(r"[0-9a-fA-F]{10}")


def fetchable_url(url: str) -> str:
    """The link yt-dlp should fetch for ``url``: a Vimeo video page becomes its player URL, anything else is as given.

    The result is rebuilt from fixed text plus the parsed digits and hex hash, never from the input's own text, so
    it is a ``https://player.vimeo.com/video/<digits>[?h=<hex>]`` or the untouched input. A link with credentials, a
    port or any other host is left alone (and refused as before by whatever validates it); so is a Vimeo page that
    is not one video (a user, a bare channel or showcase), which then fails as it did.
    """
    try:
        parts = urlsplit(url)
    except (TypeError, ValueError):
        return url
    if parts.scheme.lower() not in ("http", "https"):
        return url
    host = parts.netloc.lower().rstrip(".")  # the whole netloc: userinfo or a port means no match
    if host in _VIMEO_PAGE_HOSTS:
        match = next((m for m in (form.fullmatch(parts.path) for form in _VIMEO_VIDEO_PAGES) if m), None)
    elif host == "player.vimeo.com":
        match = _VIMEO_PLAYER.fullmatch(parts.path)
        if match and not match.group("hash"):
            return url  # already the form that works
    else:
        return url
    if match is None:
        return url
    unlisted = match.group("hash") or next(
        (v for k, v in parse_qsl(parts.query, keep_blank_values=True) if k == "h" and _VIMEO_HASH.fullmatch(v)), "")
    player = f"https://player.vimeo.com/video/{int(match.group('id'))}"
    return f"{player}?h={unlisted.lower()}" if unlisted else player


def is_vimeo(url: str) -> bool:
    """True for a link on vimeo.com or one of its subdomains."""
    try:
        host = (urlsplit(str(url)).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    return host == "vimeo.com" or host.endswith(".vimeo.com")


def needs_format_check(url: str) -> bool:
    """True when yt-dlp must test the format it picks before trusting it (yt-dlp's ``check_formats="selected"``).

    Vimeo: its HLS master playlist does not declare the FairPlay DRM that each variant's own playlist carries, so
    yt-dlp marks those formats playable, picks one, and only finds the DRM when the download starts ("This format
    is DRM protected"). A test of the picked format fails on that playlist and yt-dlp falls back to the next one;
    when none is left, the result has no format and ``_has_drm`` set."""
    return is_vimeo(url)


# ---- the guarded yt-dlp CLI -----------------------------------------------------------------------

def _cli_args(argv: list[str]) -> list[str]:
    """yt-dlp's argv with the URL's extractor allowlist put in front of the trailing `-- <url>`, replacing any."""
    if "--" not in argv or argv.index("--") == len(argv) - 1:
        raise SystemExit("usage: python -m app.clipper.netguard <yt-dlp options> -- <url>")
    cut = len(argv) - 1 - argv[::-1].index("--")
    options, urls = argv[:cut], argv[cut + 1:]
    cleaned: list[str] = []
    skip = False
    for arg in options:
        if skip:
            skip = False
            continue
        if arg in ("--use-extractors", "--ies"):
            skip = True
            continue
        if arg.startswith(("--use-extractors=", "--ies=")):
            continue
        cleaned.append(arg)
    allowed = extractors_for(urls[0])
    return [*cleaned, "--use-extractors", ",".join(allowed), "--", *urls]


def _proxy_arg(argv: Sequence[str]) -> Optional[str]:
    for i, arg in enumerate(argv):
        if arg == "--proxy" and i + 1 < len(argv):
            return argv[i + 1]
        if arg.startswith("--proxy="):
            return arg.split("=", 1)[1]
    return None


def main(argv: Optional[list[str]] = None) -> int:
    args = _cli_args(list(sys.argv[1:] if argv is None else argv))
    enforce()
    allow_endpoint(_proxy_arg(args))
    import yt_dlp

    try:
        yt_dlp.main(args)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else (0 if code is None else 1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
