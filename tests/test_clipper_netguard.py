"""app.clipper.netguard: a customer's link can never make this machine connect to its own services or its LAN.

The attack it closes: ssrf.validate_url checks only the pasted URL, then yt-dlp goes wherever its extractors send
it. https://www.facebook.com/flx/warn/?u=<url> passes the allowlist (facebook.com, public DNS), and yt-dlp's
FacebookRedirectURL extractor turns it into a fetch of <url>, which an any-host extractor (Mediasite) then fetches
from 127.0.0.1 or the LAN. These tests use a listener on 127.0.0.1 and never touch the network.
"""
from __future__ import annotations

import socket
import threading
import time
from urllib.parse import quote

import pytest

from app.clipper import ingest, netguard

MEDIASITE_ID = "0123456789abcdef0123456789abcdef1d"


def _wait_for(hits: list, n: int, timeout: float = 5.0) -> int:
    """The listener records a connection on its own thread, a moment after connect() returns."""
    end = time.monotonic() + timeout
    while len(hits) < n and time.monotonic() < end:
        time.sleep(0.02)
    return len(hits)


@pytest.fixture()
def listener():
    """A TCP listener on 127.0.0.1 that records every connection it accepts."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    srv.settimeout(0.2)
    hits: list = []
    stop = threading.Event()

    def accept():
        while not stop.is_set():
            try:
                conn, addr = srv.accept()
            except OSError:
                continue
            hits.append(addr)
            conn.close()

    t = threading.Thread(target=accept, daemon=True)
    t.start()
    yield srv.getsockname()[1], hits
    stop.set()
    t.join(timeout=2)
    srv.close()


@pytest.mark.parametrize("addr,public", [
    ("127.0.0.1", False), ("10.0.0.5", False), ("192.168.1.1", False), ("172.16.0.1", False),
    ("169.254.169.254", False), ("100.64.0.10", False), ("0.0.0.0", False), ("::1", False), ("fe80::1", False),
    ("fd00::1", False), ("::ffff:127.0.0.1", False), ("2002:7f00:0001::1", False), ("224.0.0.1", False),
    ("2001:0000:4136:e378:8000:63bf:3fff:fdd2", False), ("not-an-ip", False),
    ("142.250.190.78", True), ("157.240.1.35", True), ("2a03:2880:f12f:83:face:b00c::25de", True),
])
def test_public_address_rule(addr, public):
    assert netguard.is_public_address(addr) is public


def test_guard_refuses_loopback_by_address_and_by_name(listener):
    port, hits = listener
    with netguard.public_only():
        for host in ("127.0.0.1", "localhost"):
            with pytest.raises(netguard.BlockedConnection):
                socket.create_connection((host, port), timeout=2)
    assert hits == []


def test_guard_is_per_thread_and_off_outside_the_block(listener):
    port, hits = listener
    socket.create_connection(("127.0.0.1", port), timeout=2).close()  # the owner's own code is untouched
    blocked = []

    def other_thread():
        try:
            socket.create_connection(("127.0.0.1", port), timeout=2).close()
        except OSError as exc:
            blocked.append(exc)

    with netguard.public_only():
        t = threading.Thread(target=other_thread)
        t.start()
        t.join()
    assert not blocked  # another thread (the web server, the heartbeat) is not affected


def test_public_addresses_and_a_configured_proxy_pass(listener, monkeypatch):
    port, hits = listener

    class Sock:
        family = socket.AF_INET

    assert netguard._checked(Sock(), ("142.250.190.78", 443)) == ("142.250.190.78", 443)
    with pytest.raises(netguard.BlockedConnection):
        netguard._checked(Sock(), ("127.0.0.1", port))
    monkeypatch.setattr(netguard, "_allowed", set())
    with netguard.public_only(allow=[f"http://127.0.0.1:{port}"]):
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
    assert _wait_for(hits, 1) == 1


def test_a_name_is_connected_to_the_address_that_was_checked(monkeypatch):
    class Sock:
        family = socket.AF_INET

    answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", 80))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: answers)
    with pytest.raises(netguard.BlockedConnection):
        netguard._checked(Sock(), ("cdn.example", 80))
    answers[:] = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.190.78", 80))]
    assert netguard._checked(Sock(), ("cdn.example", 80)) == ("142.250.190.78", 80)


def test_extractors_are_the_supported_platforms_only():
    names = netguard.extractors_for("https://www.youtube.com/watch?v=abc")
    assert "youtube" in names and "generic" not in names
    assert "mediasite" not in names  # an any-host extractor
    assert names == netguard.extractors_for("https://www.facebook.com/flx/warn/?u=x")
    assert netguard.extractors_for("https://videos.example.org/x") == ["default", "-generic"]


def test_every_default_saas_domain_has_platform_extractors():
    from saas.config import SaasSettings

    default = SaasSettings.model_fields["allowed_source_domains"].default
    for domain in (d.strip() for d in default.split(",") if d.strip()):
        assert netguard.platform_modules(f"https://{domain}/x"), domain
    assert all(netguard.extractor_names(mods) for mods in netguard.PLATFORM_MODULES.values())


def test_cli_args_put_the_allowlist_before_the_url():
    args = netguard._cli_args(["--ignore-config", "--use-extractors", "all", "--ies=all", "--", "https://youtu.be/x"])
    assert "all" not in args and "--ies=all" not in args
    assert args[-2:] == ["--", "https://youtu.be/x"]
    assert "generic" not in args[args.index("--use-extractors") + 1].split(",")
    with pytest.raises(SystemExit):
        netguard._cli_args(["--ignore-config"])


def test_customer_download_is_guarded_and_limited(listener, monkeypatch, tmp_path):
    """The job's download (yt-dlp in-process) runs only platform extractors and cannot reach 127.0.0.1."""
    import yt_dlp

    port, hits = listener
    seen: dict = {}

    class FakeYDL:
        def __init__(self, options):
            seen["options"] = options

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=False):
            socket.create_connection(("127.0.0.1", port), timeout=2)  # an extractor hopping to a private host
            return {"title": "x"}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    monkeypatch.setattr(ingest.settings, "content_dir", str(tmp_path))
    with ingest.customer_source(), pytest.raises(ingest.IngestError):
        ingest._from_url("https://www.youtube.com/watch?v=abc")
    assert hits == []
    assert "generic" not in seen["options"]["allowed_extractors"]

    # The owner's own clipper (not through standalone) is unchanged: every extractor, no guard.
    with pytest.raises(ingest.IngestError):  # the fake returns no file
        ingest._from_url("https://www.youtube.com/watch?v=abc")
    assert "allowed_extractors" not in seen["options"] and _wait_for(hits, 1) == 1


def test_real_ytdlp_cannot_reach_a_private_host_from_a_customer_link(listener, monkeypatch, tmp_path):
    """yt-dlp itself, in-process: the facebook redirect is refused (Mediasite is not a platform extractor), and an
    any-host extractor on a host outside the table is stopped at the socket."""
    port, hits = listener
    monkeypatch.setattr(ingest.settings, "content_dir", str(tmp_path))
    hop = f"http://127.0.0.1:{port}/Mediasite/Play/{MEDIASITE_ID}"
    with ingest.customer_source():
        with pytest.raises(ingest.IngestError):
            ingest._from_url("https://www.facebook.com/flx/warn/?u=" + quote(hop, safe=""))
        with pytest.raises(ingest.IngestError):
            ingest._from_url(hop)
    assert hits == []
