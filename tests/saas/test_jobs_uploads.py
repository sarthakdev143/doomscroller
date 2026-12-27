"""Uploads: streamed size cap, extension + magic bytes, ffprobe validation, duration caps, ownership."""
from __future__ import annotations

import shutil
import subprocess

import pytest

from core_fixtures import core, csrf, login, make_user  # noqa: F401

MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 700_000  # plausible for 300 s
MKV = b"\x1a\x45\xdf\xa3" + b"\x00" * 700_000
TINY_MP4 = MP4[:8192]


@pytest.fixture()
def probe_ok(monkeypatch):
    """ffprobe stub; tests change `info` to simulate what the file 'contains'."""
    from saas.jobs import probe

    info = {"duration_s": 300.0, "format_name": "mov,mp4,m4a,3gp,3g2,mj2", "width": 1920, "height": 1080,
            "has_video": True, "has_audio": True}
    monkeypatch.setattr(probe, "ffprobe", lambda path: dict(info))
    return info


def _upload(client, h, name="talk.mp4", data=MP4, ctype="video/mp4"):
    return client.post("/api/uploads", files={"file": (name, data, ctype)}, headers=h)


def _mp_body(data: bytes, name: str = "talk.mp4", boundary: str = "XyZ") -> bytes:
    b = boundary.encode()
    return (b"--" + b + b"\r\n"
            b'Content-Disposition: form-data; name="file"; filename="' + name.encode() + b'"\r\n'
            b"Content-Type: video/mp4\r\n\r\n" + data + b"\r\n--" + b + b"--\r\n")


class _StreamRequest:
    """Minimal Request for calling uploads.receive directly; records whether its body was read."""

    def __init__(self, body: bytes, content_length=None, *, ctype: str = "multipart/form-data; boundary=XyZ"):
        self.headers = {"content-type": ctype}
        if content_length is not None:
            self.headers["content-length"] = str(content_length)
        self._body = body
        self.opened = False
        self.consumed = 0

    async def stream(self):
        self.opened = True
        for i in range(0, len(self._body), 64 * 1024):
            chunk = self._body[i:i + 64 * 1024]
            self.consumed += len(chunk)
            yield chunk


def test_good_upload_and_job_uses_stored_duration(client, core, saas_db, probe_ok):
    from saas.billing import ledger
    from saas.models.jobs import Upload

    u = make_user(saas_db, "up@example.com", credits=20, plan="pro")
    h = login(client, "up@example.com")
    r = _upload(client, h)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["duration_s"] == 300.0 and body["credits"] == 5
    up = saas_db.get(Upload, body["upload_id"])
    assert up.path.startswith(f"{u.id}/uploads/") and "talk" not in up.path  # random on-disk name
    r = client.post("/api/jobs", json={"upload_id": body["upload_id"], "options": {"clips": 2}}, headers=h)
    assert r.status_code == 201, r.text
    assert r.json()["credits_reserved"] == 5
    assert ledger.balance(saas_db, u.id) == 15
    again = client.post("/api/jobs", json={"upload_id": body["upload_id"]}, headers=h)
    assert again.status_code == 409 and again.json()["error"] == "upload_used"


def test_wrong_magic_bytes_or_extension_refused(client, core, saas_db, probe_ok):
    make_user(saas_db, "magic@example.com")
    h = login(client, "magic@example.com")
    r = _upload(client, h, data=b"#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\nhttp://169.254.169.254/x\n" + b"\x00" * 100)
    assert r.status_code == 415 and r.json()["error"] == "unsupported_type"
    r = _upload(client, h, name="talk.mkv", data=MP4)  # MP4 bytes with an MKV name
    assert r.status_code == 415
    r = _upload(client, h, name="talk.exe", data=MP4)
    assert r.status_code == 415
    r = _upload(client, h, name="talk.webm", data=MKV)
    assert r.status_code == 201


def test_oversize_upload_is_cut_off(client, core, saas_db, probe_ok, monkeypatch):
    from saas.billing import catalog

    make_user(saas_db, "big@example.com")
    h = login(client, "big@example.com")
    feats = catalog.features_for
    monkeypatch.setattr(catalog, "features_for", lambda db, user: {**feats(db, user), "max_upload_mb": 1})
    r = _upload(client, h, data=MP4 + b"\x00" * (2 * 1024 * 1024))
    assert r.status_code == 413 and r.json()["error"] == "upload_too_large"
    from saas.jobs import storage

    leftovers = list((storage.root()).rglob("*.part"))
    assert leftovers == []


def test_duration_caps_and_implausible_media(client, core, saas_db, probe_ok):
    make_user(saas_db, "dur@example.com")
    h = login(client, "dur@example.com")
    probe_ok["duration_s"] = 11 * 60.0  # the free plan allows 10 minutes
    r = _upload(client, h)
    assert r.status_code == 400 and r.json()["error"] == "source_too_long"
    probe_ok["duration_s"] = 9 * 60.0  # an 8 KB file "lasting" 9 minutes: a crafted header
    r = _upload(client, h, data=TINY_MP4)
    assert r.status_code == 415 and r.json()["error"] == "implausible_media"
    probe_ok.update(duration_s=100.0, has_video=False)
    assert _upload(client, h).status_code == 415
    probe_ok.update(has_video=True, width=100000)
    assert _upload(client, h).status_code == 415


def test_upload_needs_multipart_and_file_field(client, core, saas_db, probe_ok):
    make_user(saas_db, "mp@example.com")
    h = login(client, "mp@example.com")
    r = client.post("/api/uploads", content=MP4, headers={**h, "Content-Type": "video/mp4"})
    assert r.status_code == 415 and r.json()["error"] == "multipart_required"
    r = client.post("/api/uploads", files={"other": ("a.mp4", TINY_MP4, "video/mp4")}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "file_required"


def test_uploads_are_private_to_their_owner(client, core, saas_db, probe_ok):
    make_user(saas_db, "owner@example.com", credits=50)
    h = login(client, "owner@example.com")
    upload_id = _upload(client, h).json()["upload_id"]
    make_user(saas_db, "thief@example.com", credits=50)
    h2 = login(client, "thief@example.com")
    r = client.post("/api/jobs", json={"upload_id": upload_id}, headers=h2)
    assert r.status_code == 404
    assert client.delete(f"/api/uploads/{upload_id}", headers=h2).status_code == 404


def test_deleting_an_attached_upload_removes_bytes_and_the_job_fails_refunded(
        client, core, saas_db, probe_ok, monkeypatch):
    """Regression (universe-02 F3): DELETE on a job-attached upload used to leave the file on
    disk forever and let the job render from the 'deleted' source."""
    from saas.billing import ledger
    from saas.jobs import storage
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker
    from saas.models.jobs import Upload

    monkeypatch.setattr(core, "job_heartbeat_s", 3600)
    u = make_user(saas_db, "del-attached@example.com", credits=20, plan="pro")
    h = login(client, "del-attached@example.com")
    upload_id = _upload(client, h).json()["upload_id"]
    job_id = client.post("/api/jobs", json={"upload_id": upload_id}, headers=h).json()["id"]
    src = storage.resolve(saas_db.get(Upload, upload_id).path)
    assert src.is_file()
    assert client.delete(f"/api/uploads/{upload_id}", headers=h).json() == {"ok": True}
    assert not src.exists(), "deletion removes the bytes even when a job references them"
    Worker(engine=MockEngine()).run_one()
    body = client.get(f"/api/jobs/{job_id}", headers=h).json()
    assert body["status"] == "failed" and body["error"]["code"] == "source_unavailable"
    assert "credits were returned" in body["error"]["message"]
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 20 and not src.exists()


def test_v1_delete_attached_upload_removes_bytes_too(client, core, saas_db, probe_ok, monkeypatch):
    """Regression (universe-05 F4): the API-v1 delete skipped remove_file for job-attached
    uploads, orphaning bytes the soft-deleted row could never sweep again."""
    from saas.jobs import storage
    from saas.models.jobs import Upload

    u = make_user(saas_db, "v1del@example.com", credits=50, plan="studio")
    h = login(client, "v1del@example.com")
    from core_fixtures import make_key

    key = make_key(saas_db, u)
    vh = {"Authorization": f"Bearer {key}"}
    upload_id = _upload(client, h).json()["upload_id"]
    job_id = client.post("/api/jobs", json={"upload_id": upload_id}, headers=h).json()["id"]
    src = storage.resolve(saas_db.get(Upload, upload_id).path)
    assert src.is_file()
    client.cookies.clear()  # the session cookie would outrank the API key (test_api_v1_uploads pattern)
    r = client.delete(f"/api/v1/uploads/{upload_id}", headers=vh)
    assert r.status_code == 200, r.text
    assert not src.exists(), "v1 deletion must remove the bytes even when job-attached"


def test_consumed_upload_and_scratch_are_deleted_when_the_job_ends(client, core, saas_db, probe_ok, monkeypatch):
    from saas.jobs import service, storage
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker
    from saas.models.jobs import Job, Upload

    monkeypatch.setattr(core, "job_heartbeat_s", 3600)
    make_user(saas_db, "consume@example.com", credits=20, plan="pro")
    h = login(client, "consume@example.com")
    upload_id = _upload(client, h).json()["upload_id"]
    job_id = client.post("/api/jobs", json={"upload_id": upload_id}, headers=h).json()["id"]
    up = saas_db.get(Upload, upload_id)
    src = storage.resolve(up.path)
    assert src.is_file()
    Worker(engine=MockEngine()).run_one()
    saas_db.expire_all()
    assert saas_db.get(Upload, upload_id).deleted_at is not None and not src.exists()
    job = saas_db.get(Job, job_id)
    assert job.status == "done" and not (storage.job_dir(job.user_id, job.id) / "work").exists()

    # Backstop: a worker that died mid-job leaves a consumed upload and scratch dir behind.
    upload2 = _upload(client, h).json()["upload_id"]
    job2 = client.post("/api/jobs", json={"upload_id": upload2}, headers=h).json()["id"]
    j2 = saas_db.get(Job, job2)
    work = storage.job_dir(j2.user_id, j2.id) / "work"
    work.mkdir(parents=True)
    (work / "source.mp4").write_bytes(b"x")  # a job waiting for AI capacity keeps its fetched source
    client.post(f"/api/jobs/{job2}/cancel", headers=h)  # queued -> canceled releases the upload and the scratch itself
    assert not work.exists()
    work.mkdir(parents=True)  # what a worker that died mid-job leaves behind
    (work / "source.mp4").write_bytes(b"x")
    saas_db.expire_all()
    out = service.cleanup_retention(saas_db)
    assert not work.exists() and out["work_dirs"] >= 1
    assert saas_db.get(Upload, upload2).deleted_at is not None


def test_unverified_users_cannot_upload(client, core, saas_db, probe_ok):
    make_user(saas_db, "unv-up@example.com", verified=False)
    h = login(client, "unv-up@example.com")
    assert _upload(client, h).json()["error"] == "email_unverified"


def test_declared_upload_over_quota_is_refused_before_streaming(client, core, saas_db, probe_ok, monkeypatch):
    """#47: a single upload whose declared size breaches quota is refused before its body is read."""
    import anyio

    from saas.auth.errors import ApiError
    from saas.jobs import storage, uploads

    u = make_user(saas_db, "preq@example.com", plan="pro")
    monkeypatch.setattr(core, "upload_quota_gb", 500_000 / 1024 ** 3)
    req = _StreamRequest(_mp_body(MP4[:600_000]), content_length=600_000)
    with pytest.raises(ApiError) as exc:
        anyio.run(uploads.receive, req, saas_db, u)
    err = exc.value
    assert (err.status, err.code) == (413, "upload_quota")
    assert err.extra["quota_bytes"] == 500_000 and "already hold" in err.message
    assert not req.opened and req.consumed == 0, "the body must not be read"
    assert list(storage.uploads_dir(u.id).glob("*.part")) == []
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes


def test_declared_upload_over_disk_reserve_is_refused_before_streaming(client, core, saas_db, probe_ok, monkeypatch):
    """#47: the disk floor is checked against declared bytes before the temp file is written."""
    import anyio

    from saas.auth.errors import ApiError
    from saas.jobs import chunked, uploads

    u = make_user(saas_db, "predisk@example.com", plan="pro")
    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: 5 * chunked.GiB)  # exactly the reserve
    req = _StreamRequest(_mp_body(MP4[:600_000]), content_length=600_000)
    with pytest.raises(ApiError) as exc:
        anyio.run(uploads.receive, req, saas_db, u)
    err = exc.value
    assert (err.status, err.code) == (507, "storage_full")
    assert not req.opened and req.consumed == 0, "the body must not be read"
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes


def test_parallel_upload_reserves_declared_bytes_against_disk_reserve(client, core, saas_db, probe_ok, monkeypatch):
    """#47: another request's in-flight bytes also tighten the shared disk floor."""
    import anyio

    from saas.auth.errors import ApiError
    from saas.jobs import chunked, uploads

    u = make_user(saas_db, "pardisk@example.com", plan="pro")
    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: 5 * chunked.GiB + 500_000)
    body = _mp_body(MP4[:300_000])
    monkeypatch.setitem(uploads._inflight_bytes, "someone-else", 300_000)
    req = _StreamRequest(body, content_length=len(body))
    with pytest.raises(ApiError) as exc:
        anyio.run(uploads.receive, req, saas_db, u)
    assert (exc.value.status, exc.value.code) == (507, "storage_full")
    assert not req.opened and req.consumed == 0
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes


def test_parallel_upload_reserves_declared_bytes_against_quota(client, core, saas_db, probe_ok, monkeypatch):
    """#47: a second parallel upload sees the first's in-flight bytes even though no DB row exists yet."""
    import anyio

    from saas.auth.errors import ApiError
    from saas.jobs import chunked, uploads

    u = make_user(saas_db, "parq@example.com", plan="pro")
    monkeypatch.setattr(core, "upload_quota_gb", 1.0 / 1024)  # 1 MiB
    data = MP4[:600_000]
    body = _mp_body(data)
    assert len(body) < 1024 * 1024, "one upload alone fits under the 1 MiB quota"
    seen = {}

    async def scenario():
        started = anyio.Event()
        release = anyio.Event()

        class First(_StreamRequest):
            async def stream(self):
                self.opened = True
                self.consumed += len(self._body)
                yield self._body
                started.set()
                await release.wait()

        first = First(body, content_length=len(body))

        async def run_first():
            seen["upload"] = await uploads.receive(first, saas_db, u)

        async with anyio.create_task_group() as tg:
            tg.start_soon(run_first)
            await started.wait()
            seen["reserved"] = uploads._inflight_bytes.get(u.id)
            seen["used_db"] = chunked.quota_used(saas_db, u.id)
            second = _StreamRequest(body, content_length=len(body))
            try:
                await uploads.receive(second, saas_db, u)
                seen["error"] = None
            except ApiError as exc:
                seen["error"] = exc
            seen["second_opened"] = second.opened
            seen["second_consumed"] = second.consumed
            release.set()

    anyio.run(scenario)
    err = seen["error"]
    assert err is not None and (err.status, err.code) == (413, "upload_quota")
    assert seen["used_db"] == 0, "no DB row yet: quota_used alone would have admitted the second upload"
    assert seen["reserved"] == len(body)
    assert not seen["second_opened"] and seen["second_consumed"] == 0, "the second body must not be read"
    assert seen["upload"].size_bytes == len(data), "the first upload still completes normally"
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes


def test_upload_byte_reservations_are_released_after_refusal_and_success(client, core, saas_db, probe_ok, monkeypatch):
    """#47 reservations never leak: a refusal or mid-stream failure releases them, and quota is reusable."""
    import anyio

    from saas.auth.errors import ApiError
    from saas.jobs import uploads

    u = make_user(saas_db, "relq@example.com", plan="pro")
    monkeypatch.setattr(core, "upload_quota_gb", 1.0 / 1024)  # 1 MiB
    probe_ok["duration_s"] = 100.0  # no bitrate floor on these small test files

    # Pre-stream refusal leaves no reservation behind.
    over = _StreamRequest(_mp_body(MP4 + b"\x00" * 600_000), content_length=len(MP4) + 600_000)
    with pytest.raises(ApiError) as exc:
        anyio.run(uploads.receive, over, saas_db, u)
    assert (exc.value.status, exc.value.code) == (413, "upload_quota")
    assert over.consumed == 0
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes

    # A failure inside _receive after admission still releases the slot and bytes.
    bad = _StreamRequest(b"not multipart", content_length=100, ctype="video/mp4")
    with pytest.raises(ApiError) as exc:
        anyio.run(uploads.receive, bad, saas_db, u)
    assert (exc.value.status, exc.value.code) == (415, "multipart_required")
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes

    # Two sequential uploads fit: nothing leaked from the failed attempts.
    for i in range(2):
        ok = _StreamRequest(_mp_body(MP4[:300_000]), content_length=len(_mp_body(MP4[:300_000])))
        up = anyio.run(uploads.receive, ok, saas_db, u)
        assert up.size_bytes == 300_000
        assert ok.consumed == len(ok._body)
        assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes


def test_single_upload_quota_sequential_and_happy_path(client, core, saas_db, probe_ok, monkeypatch):
    """#47 over HTTP: the normal upload works and a later over-quota one is still 413 upload_quota."""
    from saas.jobs import uploads

    u = make_user(saas_db, "seq@example.com", credits=20, plan="pro")
    h = login(client, "seq@example.com")
    monkeypatch.setattr(core, "upload_quota_gb", 1.0 / 1024)  # 1 MiB
    probe_ok["duration_s"] = 100.0
    r = _upload(client, h, data=MP4[:300_000])
    assert r.status_code == 201, r.text
    assert r.json()["duration_s"] == 100.0
    r = _upload(client, h, name="second.mp4", data=MP4 + b"\x00" * 200_000)
    assert r.status_code == 413 and r.json()["error"] == "upload_quota"
    r = _upload(client, h, name="third.mp4", data=MP4[:300_000])
    assert r.status_code == 201, r.text
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes


def test_absent_content_length_over_quota_is_refused_after_streaming(client, core, saas_db, probe_ok, monkeypatch):
    """#180/#189/#229: with no Content-Length and quota < cap the stream is cut at the clamped headroom
    (held==0 included) and translated to upload_quota; the cap is not charged to quota."""
    import anyio

    from saas.auth.errors import ApiError
    from saas.jobs import chunked, uploads

    u = make_user(saas_db, "nolen@example.com", plan="pro")
    monkeypatch.setattr(core, "upload_quota_gb", 500_000 / 1024 ** 3)
    monkeypatch.setattr(core, "max_upload_mb", 1)
    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: 100 * chunked.GiB)
    body = _mp_body(MP4[:600_000])
    req = _StreamRequest(body, content_length=None)
    with pytest.raises(ApiError) as exc:
        anyio.run(uploads.receive, req, saas_db, u)
    assert (exc.value.status, exc.value.code) == (413, "upload_quota")
    # #229: the read aborts within one 64 KiB body chunk of the 500,000 B headroom instead of reading it all.
    assert req.opened and req.consumed < len(body)
    assert req.consumed <= 500_000 + 64 * 1024 + 1024
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes


def test_absent_content_length_tiny_upload_near_quota_is_accepted(client, core, saas_db, probe_ok, monkeypatch):
    """#189: a small streamed upload with less than cap of quota left still uploads (true size is checked post-stream)."""
    import anyio

    from saas.jobs import chunked, uploads

    u = make_user(saas_db, "nolenquota@example.com", plan="pro")
    monkeypatch.setattr(core, "max_upload_mb", 1)  # cap 1 MiB
    monkeypatch.setattr(core, "upload_quota_gb", 2 / 1024)  # 2 MiB quota, 1.5 MiB already held -> 0.5 MiB left
    monkeypatch.setattr(chunked, "quota_used", lambda db, uid: 1_500_000)  # held before and after (fits 300 KB)
    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: 100 * chunked.GiB)
    probe_ok["duration_s"] = 100.0
    cap = 1024 * 1024
    body = _mp_body(MP4[:300_000])
    seen = {}

    class First(_StreamRequest):
        async def stream(self):
            self.opened = True
            for i in range(0, len(self._body), 64 * 1024):
                chunk = self._body[i:i + 64 * 1024]
                self.consumed += len(chunk)
                if "held" not in seen:
                    seen["held"] = uploads._inflight_bytes.get(u.id)
                yield chunk

    req = First(body, content_length=None)
    up = anyio.run(uploads.receive, req, saas_db, u)
    assert up.size_bytes == 300_000
    assert seen["held"] == cap, "the full cap is still reserved while streaming"
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes


def test_no_length_upload_reserves_full_cap_against_disk_floor(client, core, saas_db, probe_ok, monkeypatch):
    """#180/#189: near the quota the quota-side reserve clamps, but the disk floor still sees the full request cap."""
    import anyio

    from saas.auth.errors import ApiError
    from saas.jobs import chunked, uploads

    u = make_user(saas_db, "nolendisk@example.com", plan="pro")
    cap = 1024 * 1024
    monkeypatch.setattr(core, "max_upload_mb", 1)
    monkeypatch.setattr(core, "upload_quota_gb", 2 / 1024)  # 2 MiB quota, 1.5 MiB held -> quota clamp would be 0.5 MiB
    monkeypatch.setattr(chunked, "quota_used", lambda db, uid: 1_500_000)
    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: 5 * chunked.GiB + cap - 1)  # fits 0.5 MiB, not the full cap
    req = _StreamRequest(_mp_body(MP4[:300_000]), content_length=None)
    with pytest.raises(ApiError) as exc:
        anyio.run(uploads.receive, req, saas_db, u)
    assert (exc.value.status, exc.value.code) == (507, "storage_full")
    assert not req.opened and req.consumed == 0, "refused before the body is read"
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes


def test_absent_content_length_holds_the_request_cap_while_streaming(client, core, saas_db, probe_ok, monkeypatch):
    """#180: a no-length upload reserves the request cap (not the plan's larger file cap) and fits a tight quota."""
    import anyio

    from saas.jobs import uploads

    u = make_user(saas_db, "nolenok@example.com", plan="pro")
    monkeypatch.setattr(core, "max_upload_mb", 1)  # prod sets 95: request cap is lower than pro plan's 2048 MB cap
    monkeypatch.setattr(core, "upload_quota_gb", 2 / 1024)  # 2 MiB fits a 1 MiB reserve, not the 2 GiB plan cap
    probe_ok["duration_s"] = 100.0
    cap = 1024 * 1024
    body = _mp_body(MP4[:300_000])
    seen = {}

    class First(_StreamRequest):
        async def stream(self):
            self.opened = True
            for i in range(0, len(self._body), 64 * 1024):
                chunk = self._body[i:i + 64 * 1024]
                self.consumed += len(chunk)
                if "held" not in seen:
                    seen["held"] = uploads._inflight_bytes.get(u.id)
                yield chunk

    req = First(body, content_length=None)
    up = anyio.run(uploads.receive, req, saas_db, u)
    assert up.size_bytes == 300_000
    assert seen["held"] == cap, "reserved the request cap before the bytes were read"
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes


def test_lying_content_length_is_still_refused_after_streaming(client, core, saas_db, probe_ok, monkeypatch):
    """#47/#180 backstop: a lying Content-Length is still caught by the post-stream quota check."""
    import anyio

    from saas.auth.errors import ApiError
    from saas.jobs import uploads

    u = make_user(saas_db, "lie100@example.com", plan="pro")
    monkeypatch.setattr(core, "upload_quota_gb", 500_000 / 1024 ** 3)
    body = _mp_body(MP4[:600_000])
    req = _StreamRequest(body, content_length=100)
    with pytest.raises(ApiError) as exc:
        anyio.run(uploads.receive, req, saas_db, u)
    assert (exc.value.status, exc.value.code) == (413, "upload_quota")
    assert req.consumed == len(body), "the post-stream check sees the real bytes"
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes


@pytest.mark.slow
@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed")
def test_real_ffprobe_accepts_video_and_refuses_playlists(tmp_path, core):
    from saas.auth.errors import ApiError
    from saas.jobs import probe

    out = tmp_path / "tiny.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=160x120:d=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)], check=True, stdin=subprocess.DEVNULL,
                   timeout=60)
    info = probe.ffprobe(out)
    assert info["has_video"] and 0.9 <= info["duration_s"] <= 1.2 and info["width"] == 160
    playlist = tmp_path / "evil.mp4"
    playlist.write_text("#EXTM3U\n#EXTINF:10,\nhttp://169.254.169.254/latest/meta-data\n")
    with pytest.raises(ApiError):
        probe.ffprobe(playlist)
    concat = tmp_path / "concat.mp4"
    concat.write_text("ffconcat version 1.0\nfile '/etc/passwd'\n")
    with pytest.raises(ApiError):
        probe.ffprobe(concat)
    csrf  # noqa: B018
