"""The estimate's yt-dlp run can't be turned against this machine (end to end, real yt-dlp, no network).

Before the fix, POST /api/jobs/estimate {"url": "https://www.facebook.com/flx/warn/?u=http://127.0.0.1:<port>/
Mediasite/Play/<id>"} passed ssrf.validate_url (facebook.com, public DNS), and yt-dlp's FacebookRedirectURL
extractor handed the inner URL to Mediasite, which fetched it from 127.0.0.1: the listener below saw a GET.
"""
from __future__ import annotations

import http.server
import subprocess
import sys
import threading
from urllib.parse import quote

import pytest

from core_fixtures import core  # noqa: F401

MEDIASITE_ID = "0123456789abcdef0123456789abcdef1d"


@pytest.fixture()
def http_listener():
    hits: list = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def _any(self):
            hits.append((self.command, self.path))
            self.send_response(404)
            self.end_headers()

        do_GET = do_POST = do_HEAD = _any

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1], hits
    srv.shutdown()
    srv.server_close()


@pytest.mark.slow
def test_estimate_cannot_reach_loopback_through_a_redirect_extractor(core, monkeypatch, http_listener):
    from saas.auth.errors import ApiError
    from saas.config import settings
    from saas.jobs import probe, ssrf

    port, hits = http_listener
    probe.clear_cache()
    monkeypatch.setattr(ssrf, "resolve_host", lambda host, p: ["157.240.1.35"])  # facebook.com, no real DNS
    monkeypatch.setattr(settings, "ytdlp_timeout_s", 120)
    inner = f"http://127.0.0.1:{port}/Mediasite/Play/{MEDIASITE_ID}"
    with pytest.raises(ApiError):
        probe.ytdlp_metadata("https://www.facebook.com/flx/warn/?u=" + quote(inner, safe=""))
    assert hits == []


@pytest.mark.slow
def test_guarded_ytdlp_cli_stops_an_any_host_extractor_at_the_socket(http_listener):
    """A host outside the platform table gets yt-dlp's defaults (Mediasite included): the socket guard holds."""
    from saas.jobs import probe

    port, hits = http_listener
    url = f"http://127.0.0.1:{port}/Mediasite/Play/{MEDIASITE_ID}"
    proc = subprocess.run([sys.executable, "-m", "app.clipper.netguard", "--ignore-config", "--no-cache-dir",
                           "--dump-single-json", "--skip-download", "--retries", "0", "--", url],
                          capture_output=True, timeout=180, cwd=str(probe.ROOT), stdin=subprocess.DEVNULL)
    assert proc.returncode != 0
    assert b"non-public address" in proc.stderr
    assert hits == []
