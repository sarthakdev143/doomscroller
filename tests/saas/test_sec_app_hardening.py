"""Security audit 2026-11-30: fixes outside the yt-dlp network guard (that one is test_sec_probe_guard.py and
tests/test_clipper_netguard.py).

* MCP's estimate_video / create_clips skipped the per-user hourly limits the web API and /api/v1 apply, so ten keys
  at 60 requests a minute each could spawn 600 yt-dlp processes a minute on the owner's laptop.
* Any number of estimates could run yt-dlp at once, each holding a server thread.
* A failed job showed the engine's own text: absolute paths (the owner's user name), ffmpeg stderr, operator
  instructions. Notes carried the same.
* A key with jobs:read alone got clips' signed download links through /api/v1/jobs/{id} and MCP get_job.
"""
from __future__ import annotations

import pytest

from core_fixtures import core, login, make_key, make_user  # noqa: F401
from test_jobs_lifecycle import URL, _create, sources, worker  # noqa: F401
from test_mcp_server import tool


@pytest.fixture()
def studio(core, saas_db):
    u = make_user(saas_db, "sec-mcp@example.com", plan="studio", credits=300)
    return u, make_key(saas_db, u)


def test_mcp_estimates_share_the_per_user_hourly_limit(client, core, saas_db, studio, sources, monkeypatch):
    _u, key = studio
    monkeypatch.setattr(core, "api_estimate_per_hour", 3)
    for _ in range(3):
        assert tool(client, key, "estimate_video", url=URL)["ok"] is True
    refused = tool(client, key, "estimate_video", url=URL)
    assert refused["_error"]["error"] == "rate_limited"


def test_mcp_and_web_estimates_count_against_one_budget(client, core, saas_db, studio, sources, monkeypatch):
    u, key = studio
    monkeypatch.setattr(core, "api_estimate_per_hour", 2)
    h = login(client, u.email)
    assert client.post("/api/jobs/estimate", json={"url": URL}, headers=h).json()["ok"] is True
    assert tool(client, key, "estimate_video", url=URL)["ok"] is True
    assert tool(client, key, "estimate_video", url=URL)["_error"]["error"] == "rate_limited"


def test_mcp_job_starts_have_the_hourly_limit(client, core, saas_db, studio, sources, monkeypatch):
    from saas.security import limits

    _u, key = studio
    calls = []
    real = limits.enforce

    def spy(request, bucket, limit, window_s, key=None):
        calls.append((bucket, limit, window_s, key))
        return real(request, bucket, limit, window_s, key)

    monkeypatch.setattr(limits, "enforce", spy)
    job = tool(client, key, "create_clips", url=URL, clips=1)
    assert job["status"] == "queued"
    assert any(b == "job_create" and lim == 30 and w == 3600 and k == f"user:{_u.id}" for b, lim, w, k in calls)


def test_probe_runs_at_most_a_few_yt_dlp_processes_at_once(core, monkeypatch):
    from saas.auth.errors import ApiError
    from saas.jobs import probe, ssrf

    probe.clear_cache()
    monkeypatch.setattr(ssrf, "resolve_host", lambda host, port: ["142.250.190.78"])
    monkeypatch.setattr(probe, "SLOT_WAIT_S", 0.05)
    held = 0
    try:
        while probe._probe_slots.acquire(blocking=False):
            held += 1
        assert held == probe.MAX_CONCURRENT_PROBES
        monkeypatch.setattr(probe, "_run", lambda cmd, timeout: pytest.fail("yt-dlp must not start"))
        with pytest.raises(ApiError) as exc:
            probe.ytdlp_metadata("https://www.youtube.com/watch?v=busy")
        assert exc.value.status == 503 and exc.value.code == "busy"
    finally:
        for _ in range(held):
            probe._probe_slots.release()


@pytest.mark.parametrize("code,raw", [
    ("media_error", r"no video stream in C:\Users\owner\saas_data\u_1\jobs\j\work\long\Youtube_x.mp4"),
    ("fetch_failed", "download failed: ERROR: unable to open /home/owner/saas_data/u_1/x.part"),
    ("fetch_failed", "YouTube wants a signed-in session for this download. Set COOKIES_FROM_BROWSER=chrome in .env"),
    ("render_failed", "clip 1 failed: ffmpeg failed with exit code 1: [Parsed_ass_3] /srv/app/tmp/x.ass"),
    ("unreadable_source", "the video has no playable length"),
])
def test_failed_jobs_never_show_engine_internals(client, core, saas_db, sources, code, raw):
    from saas.jobs.engine import EngineError, MockEngine

    make_user(saas_db, "fail-leak@example.com", plan="pro", credits=20)
    h = login(client, "fail-leak@example.com")
    job = _create(client, h, clips=1)
    worker(MockEngine(fail_with=EngineError(code, raw))).run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "failed" and body["error"]["code"] == code
    message = body["error"]["message"]
    for leak in ("Users", "owner", "saas_data", ".env", "COOKIES", "ffmpeg", "/home", "/srv", "C:\\"):
        assert leak not in message, message
    assert message.endswith("Your credits were returned.")


def test_an_unavailable_source_still_says_so():
    from saas.jobs.worker import customer_failure

    said = customer_failure("fetch_failed", "source is not available: ERROR: [youtube] x: Private video")
    assert "isn't available" in said and "youtube" not in said


def test_notes_keep_the_gist_without_internals(client, core, saas_db, sources):
    from saas.jobs.engine import MockEngine

    class Noisy(MockEngine):
        def run(self, **kw):
            out = super().run(**kw)
            out["warnings"] = [
                "transcription failed, so no captions: 401 from https://api.groq.com for org_8123 key gsk_...",
                r"clip 2 failed: ffmpeg failed with exit code 1: Error opening C:\Users\owner\saas_data\x\clip_02.ass",
                "clip 3 failed: no strong moment",
                "clip 1 cannot be edited later: could not write /home/owner/saas_data/u/j/out/clip_01_manifest.json",
            ]
            return out

    make_user(saas_db, "notes-leak@example.com", plan="pro", credits=20)
    h = login(client, "notes-leak@example.com")
    job = _create(client, h, clips=3)
    worker(Noisy()).run_one()
    notes = client.get(f"/api/jobs/{job['id']}").json()["notes"]
    joined = " ".join(notes)
    for leak in ("groq", "org_8123", "gsk_", "Users", "saas_data", "/home", "ffmpeg"):
        assert leak not in joined, notes
    assert "Transcription failed, so these clips have no captions." in notes
    assert "Clip 2 couldn't be rendered." in notes and "clip 3 failed: no strong moment" in notes
    assert "Clip 1 can't be edited later." in notes


def test_paths_are_scrubbed_but_links_survive():
    from saas.jobs.worker import scrub_internal

    out = scrub_internal(r"see https://youtu.be/abc and C:\Users\x\a.mp4 and /var/lib/x/y.json, 1/2 done")
    assert "https://youtu.be/abc" in out and "1/2 done" in out
    assert "Users" not in out and "/var/lib" not in out


def test_job_reads_need_clips_read_for_clip_links(client, core, saas_db, sources):
    from test_mcp_server import tool as mcp_tool

    u = make_user(saas_db, "scope@example.com", plan="studio", credits=50)
    h = login(client, "scope@example.com")
    job = _create(client, h, clips=1)
    worker().run_one()
    jobs_only = make_key(saas_db, u, ["jobs:read"])
    both = make_key(saas_db, u, ["jobs:read", "clips:read"])
    auth = lambda k: {"Authorization": f"Bearer {k}"}  # noqa: E731
    client.cookies.clear()
    narrow = client.get(f"/api/v1/jobs/{job['id']}", headers=auth(jobs_only)).json()
    assert narrow["status"] == "done" and "clips" not in narrow
    wide = client.get(f"/api/v1/jobs/{job['id']}", headers=auth(both)).json()
    assert len(wide["clips"]) == 1 and "sig=" in wide["clips"][0]["download_url"]
    assert "clips" not in mcp_tool(client, jobs_only, "get_job", job_id=job["id"])
    assert len(mcp_tool(client, both, "get_job", job_id=job["id"])["clips"]) == 1


def test_uploads_still_streaming_count_towards_the_pending_cap(client, core, saas_db, monkeypatch):
    """Parallel uploads used to all pass the 'too many unused uploads' check, which only saw accepted files."""
    from saas.jobs import probe, uploads
    from test_jobs_uploads import MP4, _upload

    monkeypatch.setattr(probe, "ffprobe", lambda path: {"duration_s": 300.0, "format_name": "mov,mp4", "width": 1920,
                                                       "height": 1080, "has_video": True, "has_audio": True})
    u = make_user(saas_db, "inflight@example.com", plan="pro")
    h = login(client, "inflight@example.com")
    monkeypatch.setitem(uploads._inflight, u.id, uploads.MAX_PENDING_UPLOADS)  # ten others mid-stream
    r = _upload(client, h)
    assert r.status_code == 429 and r.json()["error"] == "too_many_uploads"
    assert uploads._inflight[u.id] == uploads.MAX_PENDING_UPLOADS  # a refused request takes no slot
    uploads._inflight.pop(u.id)
    assert _upload(client, h, data=MP4).status_code == 201
    assert u.id not in uploads._inflight  # released once the upload finished


def test_animated_meme_decode_is_bounded(core, monkeypatch):
    from saas.auth.errors import ApiError
    from saas.jobs import brand
    from test_jobs_brand import gif_bytes

    data = gif_bytes(frames=4, size=(40, 40))
    assert brand.process_image_meme(data, "gif")[1] == "image/gif"  # a normal meme is fine
    monkeypatch.setattr(brand, "MEME_GIF_PIXEL_BUDGET", 40 * 40 * 3)  # four 40x40 frames go over
    with pytest.raises(ApiError) as exc:
        brand.process_image_meme(data, "gif")
    assert exc.value.code == "image_too_large"


def test_admin_pages_may_not_load_outside_images(client):
    from saas.security.middleware import content_security_policy

    admin = content_security_policy("n", "/admin/replay/p_1")
    assert "img-src 'self' data: blob:;" in admin and "https:" not in admin.split("img-src", 1)[1].split(";")[0]
    assert "img-src 'self' data: blob: https:" in content_security_policy("n", "/app")


# ---- dependency advisories reachable here, bounded in our own code ----------------------------------------------

def test_backslash_paths_never_reach_static_files(client):
    """Starlette 0.50's StaticFiles on Windows resolves a UNC path (two backslashes, host, share) before checking
    containment, so /static/%5C%5Chost%5Cshare would open SMB to that host with the owner's NTLM credentials."""
    for path in ("/static/%5C%5Cexample.invalid%5Cshare%5Cx.css", "/static/css%5C..%5C..%5Capp.css",
                 "/admin-static/%5C%5C10.0.0.1%5Cc$%5Cx", "/api/me%00"):
        r = client.get(path)
        assert r.status_code == 400 and "Invalid path" in r.text, path
    assert client.get("/static/css/tokens.css").status_code == 200


class _FakeUpload:
    def __init__(self, body: bytes, boundary: str = "XyZ"):
        self.headers = {"content-type": f"multipart/form-data; boundary={boundary}"}
        self._body = body

    async def stream(self):
        for i in range(0, len(self._body), 65536):
            yield self._body[i:i + 65536]


def _run_stream(body: bytes, tmp_path, cap: int = 10_000):
    import anyio

    from saas.jobs import uploads

    return anyio.run(uploads.stream_file, _FakeUpload(body), tmp_path, cap, "too large")


def test_multipart_headers_parts_and_preamble_are_bounded(core, tmp_path):
    from saas.auth.errors import ApiError

    def part(headers: str, data: bytes = b"x") -> bytes:
        return b"--XyZ\r\n" + headers.encode() + b"\r\n\r\n" + data + b"\r\n"

    file_part = part('Content-Disposition: form-data; name="file"; filename="a.mp4"', b"abc")
    end = b"--XyZ--\r\n"
    tmp, name, size = _run_stream(file_part + end, tmp_path)  # a normal body still works
    assert name == "a.mp4" and size == 3 and tmp.read_bytes() == b"abc"

    huge_header = part('Content-Disposition: form-data; name="file"; filename="a.mp4"\r\nX-Pad: ' + "a" * 40_000)
    many_parts = b"".join(part(f'Content-Disposition: form-data; name="f{i}"') for i in range(40)) + file_part
    epilogue = file_part + end + b"e" * 600_000  # after the closing boundary the parser reads and drops it
    for body, code in ((huge_header + end, "invalid_multipart"), (many_parts + end, "invalid_multipart"),
                       (epilogue, "upload_too_large")):
        with pytest.raises(ApiError) as exc:
            _run_stream(body, tmp_path)
        assert exc.value.code == code
    assert not list(tmp_path.glob(".*.part"))[1:]  # only the first (accepted) temp file is left
