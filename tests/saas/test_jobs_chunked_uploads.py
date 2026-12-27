"""Chunked uploads (saas/jobs/chunked.py): parts in any order, checksums, exact sizes, duplicates, completion through
the same checks as a single upload, limits (plan cap, quota, disk floor, pending, parallel parts), cleanup of
abandoned uploads, ownership, the /api/v1 mirror and the middleware's body caps."""
from __future__ import annotations

import hashlib
import os
import random
import time
from datetime import timedelta

import pytest

from core_fixtures import core, csrf, login, make_key, make_user  # noqa: F401

HEAD = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
PART = 25_000


def video(n: int = 700_000, seed: int = 7) -> bytes:
    """An MP4 header and then bytes that differ part to part, so a misplaced part changes the file."""
    return HEAD + random.Random(seed).randbytes(n - len(HEAD))


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def chunks(data: bytes, size: int = PART) -> list[bytes]:
    return [data[i:i + size] for i in range(0, len(data), size)]


@pytest.fixture()
def probe_ok(monkeypatch):
    from saas.jobs import probe

    # 90 s: under the 120 s where a small test file would read as an implausible bitrate.
    info = {"duration_s": 90.0, "format_name": "mov,mp4,m4a,3gp,3g2,mj2", "width": 1920, "height": 1080,
            "has_video": True, "has_audio": True}
    monkeypatch.setattr(probe, "ffprobe", lambda path: dict(info))
    return info


@pytest.fixture()
def small_parts(monkeypatch):
    """Parts of a few KB, so a test file needs no megabytes."""
    from saas.jobs import chunked

    monkeypatch.setattr(chunked, "MIN_PART", 1024)


def start(client, h, data: bytes, name: str = "talk.mp4", part: int = PART, prefix: str = "/api", **extra):
    return client.post(f"{prefix}/uploads/sessions", json={"name": name, "size": len(data), "part_size": part, **extra},
                       headers=h)


def put(client, h, sid: str, n: int, body: bytes, digest: str | None = None, prefix: str = "/api"):
    return client.put(f"{prefix}/uploads/sessions/{sid}/parts/{n}", content=body,
                      headers={**h, "X-Part-SHA256": digest or sha(body), "Content-Type": "application/octet-stream"})


def session_dir(saas_db, sid):
    from saas.jobs import chunked
    from saas.models.uploads import UploadSession

    return chunked.session_dir(saas_db.get(UploadSession, sid))


def test_parts_in_any_order_assemble_into_the_exact_file_and_a_job_takes_it(client, core, saas_db, probe_ok,
                                                                            small_parts):
    from saas.billing import ledger
    from saas.jobs import storage
    from saas.models.jobs import Upload

    u = make_user(saas_db, "chunk@example.com", credits=20, plan="pro")
    h = login(client, "chunk@example.com")
    probe_ok["duration_s"] = 300.0  # 700 KB for 5 minutes: a plausible bitrate
    data = video()
    r = start(client, h, data, duration_s=300)
    assert r.status_code == 201, r.text
    s = r.json()
    sid, parts = s["upload_session_id"], chunks(data)
    assert s["part_size"] == PART and s["part_count"] == len(parts) == 28 and s["received"] == []
    assert s["state"] == "open" and s["max_parallel"] == 3
    order = list(range(len(parts)))
    random.Random(3).shuffle(order)  # 28 parts: more than the 20 an hour session starts allow, so parts have their own
    for n in order:
        r = put(client, h, sid, n, parts[n])
        assert r.status_code == 200, (n, r.text)
        assert r.json()["n"] == n and r.json()["duplicate"] is False
    got = client.get(f"/api/uploads/sessions/{sid}", headers=h).json()
    assert [p["n"] for p in got["received"]] == list(range(len(parts)))
    assert [p["sha256"] for p in got["received"]] == [sha(p) for p in parts] and got["received_bytes"] == len(data)
    folder = session_dir(saas_db, sid)
    r = client.post(f"/api/uploads/sessions/{sid}/complete", json={"parts_sha256": [sha(p) for p in parts]}, headers=h)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["upload_session_id"] == sid and body["duration_s"] == 300.0 and body["credits"] == 5
    assert body["size_bytes"] == len(data)
    up = saas_db.get(Upload, body["upload_id"])
    assert storage.resolve(up.path).read_bytes() == data, "every part at its own offset"
    assert up.path.startswith(f"{u.id}/uploads/") and "talk" not in up.path
    assert not folder.exists(), "the session's folder goes once the file is an upload"
    assert client.get(f"/api/uploads/sessions/{sid}", headers=h).json()["upload"]["upload_id"] == up.id
    # A repeated complete (the first answer was lost) is the same upload, never a second one.
    again = client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h)
    assert again.status_code == 201 and again.json()["upload_id"] == up.id
    r = client.post("/api/jobs", json={"upload_id": up.id, "options": {"clips": 2}}, headers=h)
    assert r.status_code == 201, r.text
    assert r.json()["credits_reserved"] == 5 and ledger.balance(saas_db, u.id) == 15


def test_a_repeated_part_is_a_no_op_and_different_bytes_are_refused(client, core, saas_db, probe_ok, small_parts):
    from saas.jobs import storage
    from saas.models.jobs import Upload

    make_user(saas_db, "dupe@example.com", plan="pro")
    h = login(client, "dupe@example.com")
    data = video(100_000)
    sid = start(client, h, data).json()["upload_session_id"]
    parts = chunks(data)
    assert put(client, h, sid, 1, parts[1]).status_code == 200
    again = put(client, h, sid, 1, parts[1])
    assert again.status_code == 200 and again.json()["duplicate"] is True
    other = bytes(len(parts[1]))
    r = put(client, h, sid, 1, other)
    assert r.status_code == 409 and r.json()["error"] == "part_conflict"
    for n in (0, 2, 3):
        assert put(client, h, sid, n, parts[n]).status_code == 200
    r = client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h)
    assert r.status_code == 201, r.text
    assert storage.resolve(saas_db.get(Upload, r.json()["upload_id"]).path).read_bytes() == data, "nothing overwritten"


def test_a_wrong_or_missing_checksum_keeps_nothing(client, core, saas_db, probe_ok, small_parts):
    make_user(saas_db, "sum@example.com", plan="pro")
    h = login(client, "sum@example.com")
    data = video(60_000)
    sid = start(client, h, data).json()["upload_session_id"]
    parts = chunks(data)
    r = put(client, h, sid, 0, parts[0], digest=sha(b"something else"))
    assert r.status_code == 400 and r.json()["error"] == "checksum_mismatch"
    r = client.put(f"/api/uploads/sessions/{sid}/parts/0", content=parts[0], headers=h)
    assert r.status_code == 400 and r.json()["error"] == "checksum_required"
    r = put(client, h, sid, 0, parts[0], digest="XYZ")
    assert r.status_code == 400 and r.json()["error"] == "checksum_required"
    assert client.get(f"/api/uploads/sessions/{sid}", headers=h).json()["received"] == []
    assert [p.name for p in session_dir(saas_db, sid).iterdir()] == ["data.bin"], "no temp file left behind"
    assert put(client, h, sid, 0, parts[0]).status_code == 200, "the same part, sent right, is taken"


def test_each_part_must_be_its_exact_size_and_number(client, core, saas_db, probe_ok, small_parts):
    make_user(saas_db, "size@example.com", plan="pro")
    h = login(client, "size@example.com")
    data = video(60_000)  # parts of 25,000, 25,000 and 10,000
    sid = start(client, h, data).json()["upload_session_id"]
    parts = chunks(data)
    r = put(client, h, sid, 0, parts[0] + b"x")
    assert r.status_code == 400 and r.json()["error"] == "part_size_mismatch", "a declared length is checked first"
    r = client.put(f"/api/uploads/sessions/{sid}/parts/0", content=iter([parts[0], b"x"]),
                   headers={**h, "X-Part-SHA256": sha(parts[0] + b"x")})  # chunked: no length to check up front
    assert r.status_code == 413 and r.json()["error"] == "part_too_large"
    r = put(client, h, sid, 1, parts[1][:-1])
    assert r.status_code == 400 and r.json()["error"] == "part_size_mismatch"
    r = put(client, h, sid, 2, parts[1][:10_001])  # the last part is shorter, and exactly that long
    assert r.status_code == 400
    for n in (3, -1):
        r = put(client, h, sid, n, parts[0])
        assert r.status_code == 400 and r.json()["error"] == "invalid_part"
    assert put(client, h, sid, 2, parts[2]).status_code == 200


def test_a_file_whose_first_part_is_not_its_format_fails_at_once(client, core, saas_db, probe_ok, small_parts):
    make_user(saas_db, "magic-c@example.com", plan="pro")
    h = login(client, "magic-c@example.com")
    data = b"#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\nhttp://169.254.169.254/x\n" + bytes(60_000)
    sid = start(client, h, data).json()["upload_session_id"]
    parts = chunks(data)
    assert put(client, h, sid, 2, parts[2]).status_code == 200  # later parts can't be judged alone
    r = put(client, h, sid, 0, parts[0])
    assert r.status_code == 415 and r.json()["error"] == "unsupported_type"
    s = client.get(f"/api/uploads/sessions/{sid}", headers=h).json()
    assert s["state"] == "failed" and s["error"]["code"] == "unsupported_type"
    assert not session_dir(saas_db, sid).exists()
    r = put(client, h, sid, 1, parts[1])
    assert r.status_code == 409 and r.json()["error"] == "upload_failed"
    r = start(client, h, data, name="talk.exe")
    assert r.status_code == 415 and r.json()["error"] == "unsupported_type", "the extension is checked before any byte"


def test_complete_needs_every_part_and_the_same_hashes(client, core, saas_db, probe_ok, small_parts):
    make_user(saas_db, "gaps@example.com", plan="pro")
    h = login(client, "gaps@example.com")
    data = video(100_000)
    sid = start(client, h, data).json()["upload_session_id"]
    parts = chunks(data)
    for n in (0, 3):
        put(client, h, sid, n, parts[n])
    r = client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h)
    assert r.status_code == 409 and r.json()["error"] == "parts_missing" and r.json()["missing"] == [1, 2]
    for n in (1, 2):
        put(client, h, sid, n, parts[n])
    wrong = [sha(p) for p in parts]
    wrong[2] = sha(b"other")
    r = client.post(f"/api/uploads/sessions/{sid}/complete", json={"parts_sha256": wrong}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "checksum_mismatch" and r.json()["mismatched"] == [2]
    r = client.post(f"/api/uploads/sessions/{sid}/complete", json={"parts_sha256": [sha(p) for p in parts]}, headers=h)
    assert r.status_code == 201, r.text


def test_a_refused_file_fails_but_a_server_error_keeps_it_to_complete_again(client, core, saas_db, probe_ok,
                                                                           small_parts, monkeypatch):
    from saas.jobs import probe

    make_user(saas_db, "probe@example.com", plan="pro")
    h = login(client, "probe@example.com")
    data = video(60_000)
    real = probe.ffprobe

    def down(path):
        raise probe.ProbeError(503, "media_tools_unavailable", "Uploads are temporarily unavailable.")

    sid = start(client, h, data).json()["upload_session_id"]
    for n, p in enumerate(chunks(data)):
        put(client, h, sid, n, p)
    monkeypatch.setattr(probe, "ffprobe", down)
    r = client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h)
    assert r.status_code == 503
    s = client.get(f"/api/uploads/sessions/{sid}", headers=h).json()
    assert s["state"] == "open" and s["received_bytes"] == len(data)
    assert (session_dir(saas_db, sid) / "data.bin").read_bytes() == data, "the file is put back, whole"
    monkeypatch.setattr(probe, "ffprobe", real)
    assert client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h).status_code == 201

    # ffprobe running out of time is the machine's problem until it happens MAX_PROBE_TIMEOUTS times.
    from saas.jobs import chunked

    def slow(path):
        raise probe.ProbeError(503, "probe_timeout", "That file took too long to inspect. Try again in a minute.")

    sid = start(client, h, data, name="slow.mp4").json()["upload_session_id"]
    for n, p in enumerate(chunks(data)):
        put(client, h, sid, n, p)
    monkeypatch.setattr(probe, "ffprobe", slow)
    for attempt in range(1, chunked.MAX_PROBE_TIMEOUTS + 1):
        r = client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h)
        assert r.status_code == 503 and r.json()["error"] == "probe_timeout"
        state = client.get(f"/api/uploads/sessions/{sid}", headers=h).json()["state"]
        assert state == ("open" if attempt < chunked.MAX_PROBE_TIMEOUTS else "failed"), attempt
    monkeypatch.setattr(probe, "ffprobe", real)

    # A failure between the claim and the probe (a file the OS won't move) reopens it too, never leaves it completing.
    sid = start(client, h, data, name="locked.mp4").json()["upload_session_id"]
    for n, p in enumerate(chunks(data)):
        put(client, h, sid, n, p)
    moves = []

    def stuck(src, dst):
        moves.append(dst)
        if len(moves) == 1:
            raise PermissionError("in use")
        os.replace(src, dst)

    monkeypatch.setattr(chunked, "_move", stuck)
    with pytest.raises(PermissionError):
        client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h)
    assert client.get(f"/api/uploads/sessions/{sid}", headers=h).json()["state"] == "open"
    monkeypatch.setattr(chunked, "_move", lambda src, dst: os.replace(src, dst))
    assert client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h).status_code == 201

    probe_ok["duration_s"] = 11 * 60.0  # the free plan allows 10 minutes
    make_user(saas_db, "probe2@example.com")
    h = login(client, "probe2@example.com")
    sid = start(client, h, data).json()["upload_session_id"]
    for n, p in enumerate(chunks(data)):
        put(client, h, sid, n, p)
    r = client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "source_too_long"
    s = client.get(f"/api/uploads/sessions/{sid}", headers=h).json()
    assert s["state"] == "failed" and s["error"]["code"] == "source_too_long"
    assert not session_dir(saas_db, sid).exists()
    from saas.jobs import storage

    assert list(storage.root().rglob("*.part")) == [], "no temp file left in the uploads folder"
    r = start(client, h, data, duration_s=11 * 60)
    assert r.status_code == 400 and r.json()["error"] == "source_too_long", "the browser's reading refuses it early"


def test_limits_plan_cap_quota_disk_and_pending(client, core, saas_db, probe_ok, small_parts, monkeypatch):
    from saas.billing import catalog
    from saas.jobs import chunked

    u = make_user(saas_db, "limits@example.com", plan="pro")
    h = login(client, "limits@example.com")
    r = client.post("/api/uploads/sessions", json={"name": "big.mp4", "size": 2048 * 1024 * 1024 + 1}, headers=h)
    assert r.status_code == 413 and r.json()["error"] == "upload_too_large" and "2 GB" in r.json()["message"]
    monkeypatch.setattr(core, "max_upload_gb", 1.0)
    r = client.post("/api/uploads/sessions", json={"name": "big.mp4", "size": 1024 * 1024 * 1024 + 1}, headers=h)
    assert r.status_code == 413 and "1 GB" in r.json()["message"], "SAAS_MAX_UPLOAD_GB caps every plan"
    feats = catalog.features_for
    monkeypatch.setattr(catalog, "features_for", lambda db, user: {**feats(db, user), "max_upload_mb": 1})
    r = start(client, h, bytes(1024 * 1024 + 1))
    assert r.status_code == 413 and "1 MB" in r.json()["message"]
    monkeypatch.setattr(catalog, "features_for", feats)

    r = start(client, h, video(), part=1000)
    assert r.status_code == 400 and r.json()["error"] == "invalid_part_size"
    r = start(client, h, video(), part=200 * 1024 * 1024)
    assert r.status_code == 400 and r.json()["error"] == "invalid_part_size"

    monkeypatch.setattr(core, "upload_quota_gb", 1.0 / 1024)  # 1 MB
    assert start(client, h, video(600_000)).status_code == 201
    r = start(client, h, video(600_000), name="other.mp4")
    assert r.status_code == 413 and r.json()["error"] == "upload_quota", "an unfinished upload counts at its full size"
    monkeypatch.setattr(core, "upload_quota_gb", 10.0)

    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: 6 * chunked.GiB)
    r = start(client, h, bytes(2 * chunked.MiB))
    assert r.status_code == 201, "6 GB free, 600 KB owed, 2 MB asked: above the 5 GB floor"
    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: 5 * chunked.GiB)
    r = start(client, h, video())
    assert r.status_code == 507 and r.json()["error"] == "storage_full"
    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: None)

    from saas.jobs import uploads

    open_now = uploads.pending_uploads(saas_db, u.id)
    assert open_now == 2
    for i in range(uploads.MAX_PENDING_UPLOADS - open_now):
        assert start(client, h, video(10_000), name=f"clip{i}.mp4", part=5_000).status_code == 201
    r = start(client, h, video(10_000), name="one-more.mp4", part=5_000)
    assert r.status_code == 429 and r.json()["error"] == "too_many_uploads"
    files = {"file": ("talk.mp4", video(), "video/mp4")}
    r = client.post("/api/uploads", files=files, headers=h)
    assert r.status_code == 429, "unfinished chunked uploads count against single uploads too"


def test_parts_streaming_at_once_are_capped(client, core, saas_db, probe_ok, small_parts):
    from saas.jobs import chunked

    u = make_user(saas_db, "par@example.com", plan="pro")
    h = login(client, "par@example.com")
    data = video(60_000)
    sid = start(client, h, data).json()["upload_session_id"]
    part = chunks(data)[0]
    chunked._streaming[u.id] = chunked.MAX_PARALLEL_PARTS
    try:
        r = put(client, h, sid, 0, part)
        assert r.status_code == 429 and r.json()["error"] == "too_many_parts" and r.headers["retry-after"]
        chunked._streaming[u.id] = 0
        chunked._streaming["someone-else"] = chunked.MAX_PARTS_STREAMING
        r = put(client, h, sid, 0, part)
        assert r.status_code == 503 and r.json()["error"] == "busy"
    finally:
        chunked._streaming.clear()
    assert put(client, h, sid, 0, part).status_code == 200
    assert chunked._streaming == {}, "every slot is given back"


def test_abandoned_uploads_and_leftovers_are_cleaned_up(client, core, saas_db, probe_ok, small_parts):
    from saas.common import utcnow
    from saas.jobs import service, storage
    from saas.models.uploads import UploadPart, UploadSession

    u = make_user(saas_db, "gone@example.com", plan="pro")
    h = login(client, "gone@example.com")
    data = video(60_000)
    stale = start(client, h, data).json()["upload_session_id"]
    put(client, h, stale, 0, chunks(data)[0])
    fresh = start(client, h, data).json()["upload_session_id"]
    put(client, h, fresh, 0, chunks(data)[0])
    stale_dir, fresh_dir = session_dir(saas_db, stale), session_dir(saas_db, fresh)
    saas_db.get(UploadSession, stale).expires_at = utcnow() - timedelta(minutes=1)
    saas_db.commit()
    orphan = storage.uploads_dir(u.id) / ".sessions" / ("ups_" + "0" * 32)
    orphan.mkdir(parents=True)
    old = time.time() - 2 * 3600
    os.utime(orphan, (old, old))
    from saas.jobs import uploads

    leftover = storage.uploads_dir(u.id) / ".deadbeef.part"
    leftover.write_bytes(b"x")
    # #230: at the default 2048 MB single-upload cap a live stream may legally run ~58h, so the sweep
    # threshold is that deadline + margin; age the leftover past it.
    aged = time.time() - uploads.part_sweep_age_s() - 60
    os.utime(leftover, (aged, aged))

    out = service.cleanup_retention(saas_db)["upload_sessions"]
    assert out["expired"] == 1 and out["orphans"] == 2
    saas_db.expire_all()
    assert saas_db.get(UploadSession, stale).state == "expired" and not stale_dir.exists()
    assert saas_db.query(UploadPart).filter_by(session_id=stale).count() == 0
    assert saas_db.get(UploadSession, fresh).state == "open" and fresh_dir.exists(), "a live upload is never touched"
    assert not orphan.exists() and not leftover.exists()
    r = put(client, h, stale, 1, chunks(data)[1])
    assert r.status_code == 410 and r.json()["error"] == "upload_expired"
    assert client.post(f"/api/uploads/sessions/{stale}/complete", json={}, headers=h).status_code == 410

    saas_db.get(UploadSession, stale).updated_at = utcnow() - timedelta(days=8)
    saas_db.commit()
    assert service.cleanup_retention(saas_db)["upload_sessions"]["rows"] == 1
    saas_db.expire_all()
    assert saas_db.get(UploadSession, stale) is None


def test_an_expired_unswept_session_rejects_parts_without_extending(client, core, saas_db, probe_ok, small_parts):
    """Regression (universe-02 F5): an expired-but-unswept open session accepted parts and moved
    its own expiry into the future — resurrecting itself until the hourly sweep."""
    from saas.common import utcnow
    from saas.models.uploads import UploadSession

    make_user(saas_db, "late-part@example.com", plan="pro")
    h = login(client, "late-part@example.com")
    data = video(5000)
    sid = start(client, h, data, part=2500).json()["upload_session_id"]
    assert put(client, h, sid, 0, chunks(data, 2500)[0]).status_code == 200
    s = saas_db.get(UploadSession, sid)
    s.expires_at = utcnow() - timedelta(hours=1)
    saas_db.commit()
    r = put(client, h, sid, 1, chunks(data, 2500)[1])
    assert r.status_code == 410 and r.json()["error"] == "upload_expired"
    saas_db.expire_all()
    assert saas_db.get(UploadSession, sid).state == "expired"


def test_complete_on_an_expired_unswept_session_is_410(client, core, saas_db, probe_ok, small_parts):
    """Regression (universe-05 F7): expiry was checked in receive_part but not in complete, so a
    fully-uploaded expired session still completed with 201."""
    from saas.common import utcnow
    from saas.models.uploads import UploadSession

    make_user(saas_db, "late-complete@example.com", plan="pro")
    h = login(client, "late-complete@example.com")
    data = video(5000)
    sid = start(client, h, data, part=2500).json()["upload_session_id"]
    for n, part in enumerate(chunks(data, 2500)):
        assert put(client, h, sid, n, part).status_code == 200
    s = saas_db.get(UploadSession, sid)
    s.expires_at = utcnow() - timedelta(hours=1)
    saas_db.commit()
    r = client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h)
    assert r.status_code == 410 and r.json()["error"] == "upload_expired", r.text
    saas_db.expire_all()
    assert saas_db.get(UploadSession, sid).state == "expired"


def test_a_completion_that_died_is_released(client, core, saas_db, probe_ok, small_parts):
    from saas.common import utcnow
    from saas.jobs import service
    from saas.models.uploads import UploadSession

    make_user(saas_db, "died@example.com", plan="pro")
    h = login(client, "died@example.com")
    data = video(60_000)
    sid = start(client, h, data).json()["upload_session_id"]
    for n, p in enumerate(chunks(data)):
        put(client, h, sid, n, p)
    s = saas_db.get(UploadSession, sid)
    s.state = "completing"
    saas_db.commit()
    r = client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h)
    assert r.status_code == 409 and r.json()["error"] == "upload_completing"
    s.updated_at = utcnow() - timedelta(hours=1)
    saas_db.commit()
    assert service.cleanup_retention(saas_db)["upload_sessions"]["released"] == 1
    assert client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h).status_code == 201


def test_a_completion_that_died_after_moving_data_restores_the_file(client, core, saas_db, probe_ok, small_parts):
    """#109: death after moving data.bin to the completion temp lost the upload (500 upload_corrupt)."""
    from saas.common import utcnow
    from saas.jobs import chunked, service, storage
    from saas.models.uploads import UploadSession

    make_user(saas_db, "diedmove@example.com", plan="pro")
    h = login(client, "diedmove@example.com")
    data = video(60_000)
    sid = start(client, h, data).json()["upload_session_id"]
    for n, p in enumerate(chunks(data)):
        assert put(client, h, sid, n, p).status_code == 200
    s = saas_db.get(UploadSession, sid)
    tmp = storage.uploads_dir(s.user_id) / f".{sid}.part"
    os.replace(chunked.data_path(s), tmp)
    s.state, s.updated_at = "completing", utcnow() - timedelta(minutes=31)
    saas_db.commit()
    r = client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h)
    assert r.status_code == 201, r.text
    saas_db.expire_all()
    assert saas_db.get(UploadSession, sid).state == "complete"
    assert not tmp.exists()


def test_cleanup_restores_a_stale_completion_before_releasing_or_expiring(client, core, saas_db, probe_ok,
                                                                          small_parts):
    """#109: cleanup_abandoned also releases stale completions; the moved data must come back (and expire cleanly)."""
    from saas.common import utcnow
    from saas.jobs import chunked, service, storage
    from saas.models.uploads import UploadSession

    u = make_user(saas_db, "diedclean@example.com", plan="pro")
    h = login(client, "diedclean@example.com")
    data = video(60_000)
    sid = start(client, h, data).json()["upload_session_id"]
    for n, p in enumerate(chunks(data)):
        assert put(client, h, sid, n, p).status_code == 200
    s = saas_db.get(UploadSession, sid)
    tmp = storage.uploads_dir(u.id) / f".{sid}.part"
    os.replace(chunked.data_path(s), tmp)
    s.state, s.updated_at = "completing", utcnow() - timedelta(hours=1)
    saas_db.commit()
    assert service.cleanup_retention(saas_db)["upload_sessions"]["released"] == 1
    assert saas_db.get(UploadSession, sid).state == "open" and chunked.data_path(s).is_file() and not tmp.exists()
    assert client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h).status_code == 201

    sid2 = start(client, h, data).json()["upload_session_id"]
    for n, p in enumerate(chunks(data)):
        assert put(client, h, sid2, n, p).status_code == 200
    s2 = saas_db.get(UploadSession, sid2)
    t2 = storage.uploads_dir(u.id) / f".{sid2}.part"
    os.replace(chunked.data_path(s2), t2)
    s2.state, s2.updated_at, s2.expires_at = "completing", utcnow() - timedelta(hours=1), utcnow() - timedelta(minutes=1)
    saas_db.commit()
    assert service.cleanup_retention(saas_db)["upload_sessions"]["expired"] >= 1
    saas_db.expire_all()
    assert saas_db.get(UploadSession, sid2).state == "expired"
    assert not t2.exists() and not chunked.session_dir(saas_db.get(UploadSession, sid2)).exists()


def test_completion_with_genuinely_missing_data_still_fails_and_leaves_no_temp(client, core, saas_db, probe_ok,
                                                                               small_parts):
    """#109: no temp to restore is still corruption, not a silent pass."""
    from saas.common import utcnow
    from saas.jobs import chunked
    from saas.models.uploads import UploadSession

    make_user(saas_db, "diedgone@example.com", plan="pro")
    h = login(client, "diedgone@example.com")
    data = video(60_000)
    sid = start(client, h, data).json()["upload_session_id"]
    for n, p in enumerate(chunks(data)):
        assert put(client, h, sid, n, p).status_code == 200
    s = saas_db.get(UploadSession, sid)
    chunked.data_path(s).unlink()
    s.state, s.updated_at = "completing", utcnow() - timedelta(minutes=31)
    saas_db.commit()
    r = client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h)
    assert r.status_code == 500 and r.json()["error"] == "upload_corrupt"
    saas_db.expire_all()
    s = saas_db.get(UploadSession, sid)
    assert s.state == "failed" and s.error_code == "upload_corrupt"


def test_uploads_are_private_resumable_and_discardable(client, core, saas_db, probe_ok, small_parts):
    make_user(saas_db, "mine@example.com", plan="pro")
    h = login(client, "mine@example.com")
    data = video(60_000)
    sid = start(client, h, data).json()["upload_session_id"]
    parts = chunks(data)
    put(client, h, sid, 1, parts[1])
    listed = client.get("/api/uploads/sessions", headers=h).json()["sessions"]
    assert [s["upload_session_id"] for s in listed] == [sid] and listed[0]["received"][0]["sha256"] == sha(parts[1])

    make_user(saas_db, "nosy@example.com", plan="pro")
    h2 = login(client, "nosy@example.com")
    assert client.get(f"/api/uploads/sessions/{sid}", headers=h2).status_code == 404
    assert put(client, h2, sid, 0, parts[0]).status_code == 404
    assert client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h2).status_code == 404
    assert client.delete(f"/api/uploads/sessions/{sid}", headers=h2).status_code == 404
    assert client.get("/api/uploads/sessions", headers=h2).json()["sessions"] == []
    assert client.get("/api/uploads/sessions/not-an-id", headers=h2).status_code == 404

    h = login(client, "mine@example.com")
    folder = session_dir(saas_db, sid)
    assert client.delete(f"/api/uploads/sessions/{sid}", headers=h).json() == {"ok": True}
    assert not folder.exists()
    assert client.get(f"/api/uploads/sessions/{sid}", headers=h).json()["state"] == "aborted"
    r = put(client, h, sid, 0, parts[0])
    assert r.status_code == 410 and r.json()["error"] == "upload_expired"
    assert client.get("/api/uploads/sessions", headers=h).json()["sessions"] == []


def test_starting_the_same_file_again_reuses_its_empty_session(client, core, saas_db, probe_ok, small_parts):
    from saas.jobs import chunked
    from saas.models.uploads import UploadSession

    make_user(saas_db, "again@example.com", plan="pro")
    h = login(client, "again@example.com")
    data = video(60_000)
    name = "वीडियो कट.mp4"  # the browser can't reproduce the server's Unicode-aware clean_name, so the server matches
    first = start(client, h, data, name=name).json()
    again = start(client, h, data, name=name, part=20_000).json()
    from saas.jobs import uploads

    assert again["upload_session_id"] == first["upload_session_id"] and again["name"] == uploads.clean_name(name)
    assert again["part_size"] == 20_000 and again["part_count"] == 3, "nothing was sent: it takes the new part size"
    s = saas_db.get(UploadSession, first["upload_session_id"])
    assert s.expires_at - s.created_at <= chunked.EMPTY_TTL + timedelta(seconds=5), "an empty start lives briefly"
    assert start(client, h, data, name="another.mp4", part=20_000).json()["upload_session_id"] != first["upload_session_id"]
    sid = first["upload_session_id"]
    put(client, h, sid, 0, data[:20_000])
    saas_db.expire_all()
    s = saas_db.get(UploadSession, sid)
    assert s.expires_at - utcnow_() > timedelta(hours=core.upload_session_ttl_hours - 1), "the first part gives it a day"
    third = start(client, h, data, name=name, part=20_000).json()
    assert third["upload_session_id"] != sid, "one with parts in is never reset; the page resumes it instead"


def utcnow_():
    from saas.common import utcnow

    return utcnow()


def test_unverified_users_cannot_start_one(client, core, saas_db):
    make_user(saas_db, "unv-c@example.com", verified=False)
    h = login(client, "unv-c@example.com")
    r = client.post("/api/uploads/sessions", json={"name": "a.mp4", "size": 10}, headers=h)
    assert r.json()["error"] == "email_unverified"


def test_api_v1_uploads_in_parts_and_in_one_request(client, core, saas_db, probe_ok, small_parts):
    user = make_user(saas_db, "api-up@example.com", credits=50, plan="studio")
    raw = make_key(saas_db, user)
    auth = {"Authorization": f"Bearer {raw}"}
    client.cookies.clear()
    data = video()
    r = start(client, auth, data, prefix="/api/v1")
    assert r.status_code == 201, r.text
    sid = r.json()["upload_session_id"]
    parts = chunks(data)
    for n in reversed(range(len(parts))):
        assert put(client, auth, sid, n, parts[n], prefix="/api/v1").status_code == 200
    assert client.get(f"/api/v1/uploads/sessions/{sid}", headers=auth).json()["received_bytes"] == len(data)
    r = client.post(f"/api/v1/uploads/sessions/{sid}/complete", json={"parts_sha256": [sha(p) for p in parts]},
                    headers=auth)
    assert r.status_code == 201, r.text
    r = client.post("/api/v1/jobs", json={"upload_id": r.json()["upload_id"]}, headers=auth)
    assert r.status_code == 201, r.text
    assert r.json()["source"]["kind"] == "upload"

    r = client.post("/api/v1/uploads", files={"file": ("small.mp4", video(), "video/mp4")}, headers=auth)
    assert r.status_code == 201, r.text
    assert client.delete(f"/api/v1/uploads/{r.json()['upload_id']}", headers=auth).json() == {"ok": True}
    r = client.post("/api/v1/jobs", json={"source_url": "https://www.youtube.com/watch?v=x", "upload_id": "upl_x"},
                    headers=auth)
    assert r.status_code == 400 and r.json()["error"] == "invalid_source"

    reader = make_key(saas_db, user, ["jobs:read"])
    r = client.post("/api/v1/uploads/sessions", json={"name": "a.mp4", "size": 10},
                    headers={"Authorization": f"Bearer {reader}"})
    assert r.status_code == 403 and r.json()["error"] == "insufficient_scope"


def test_middleware_body_caps_fit_each_upload_route(core):
    from saas.security import middleware

    MiB = 1024 * 1024
    single = (core.max_upload_mb + 64) * MiB
    assert middleware.body_cap("/api/uploads") == single and middleware.body_cap("/api/v1/uploads") == single
    part = (core.upload_part_mb + 1) * MiB
    for prefix in ("/api", "/api/v1"):
        assert middleware.body_cap(f"{prefix}/uploads/sessions/ups_{'a' * 32}/parts/7") == part
        assert middleware.body_cap(f"{prefix}/uploads/sessions/ups_{'a' * 32}/complete") == MiB
        assert middleware.body_cap(f"{prefix}/uploads/sessions") == core.max_body_kb * 1024, "JSON, the default cap"
    assert middleware.body_cap("/api/uploads/upl_x") == core.max_body_kb * 1024
    assert part < 100 * 1000 * 1000, "a part stays under Cloudflare's 100 MB request-body limit"


def test_a_part_over_the_body_cap_is_cut_off_by_the_middleware(client, core, saas_db, monkeypatch):
    make_user(saas_db, "cap@example.com", plan="pro")
    h = login(client, "cap@example.com")
    monkeypatch.setattr(core, "upload_part_mb", 5)
    big = bytes(7 * 1024 * 1024)
    r = client.put(f"/api/uploads/sessions/ups_{'a' * 32}/parts/0", content=big,
                   headers={**h, "X-Part-SHA256": sha(big)})
    assert r.status_code == 413 and r.json()["error"] == "payload_too_large"


def test_an_expired_empty_session_is_not_revived_by_a_fresh_create(client, core, saas_db, probe_ok, small_parts):
    """Regression (#25): the empty-session reuse loop ignored expires_at, so a fresh create revived an
    expired-but-unswept row with a new 2h TTL. It must close that row as expired and start a new session."""
    from saas.common import utcnow
    from saas.jobs import chunked
    from saas.models.uploads import UploadSession

    u = make_user(saas_db, "stale-reuse@example.com", plan="pro")
    h = login(client, "stale-reuse@example.com")
    data = video(5000)
    old = start(client, h, data, name="same.mp4", part=2500).json()["upload_session_id"]
    saas_db.get(UploadSession, old).expires_at = utcnow() - timedelta(hours=1)
    saas_db.commit()
    old_dir = session_dir(saas_db, old)

    r = start(client, h, data, name="same.mp4", part=2500)
    assert r.status_code == 201, r.text
    new = r.json()["upload_session_id"]
    assert new != old, "an expired session is never revived"
    saas_db.expire_all()
    old_row, new_row = saas_db.get(UploadSession, old), saas_db.get(UploadSession, new)
    assert old_row.state == "expired" and not old_dir.exists()
    assert new_row.state == "open" and new_row.size_bytes == len(data)
    assert new_row.expires_at - utcnow() > chunked.EMPTY_TTL - timedelta(minutes=1), "the new session gets its full TTL"
    assert chunked.quota_used(saas_db, u.id) == len(data), "only the new live session counts against quota"
    assert [s["upload_session_id"] for s in client.get("/api/uploads/sessions", headers=h).json()["sessions"]] == [new]
    assert put(client, h, old, 0, chunks(data, 2500)[0]).status_code == 410, "the closed row stays unusable"


def test_complete_replay_after_upload_delete_names_the_finished_upload(client, core, saas_db, probe_ok, small_parts):
    """#26: replaying complete after the upload was deleted must answer 409 upload_complete, not 404."""
    make_user(saas_db, "replay-del@example.com", plan="pro")
    h = login(client, "replay-del@example.com")
    data = video(60_000)
    sid = start(client, h, data).json()["upload_session_id"]
    for n, part in enumerate(chunks(data)):
        assert put(client, h, sid, n, part).status_code == 200
    r = client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h)
    assert r.status_code == 201, r.text
    up_id = r.json()["upload_id"]
    assert client.delete(f"/api/uploads/{up_id}", headers=h).json() == {"ok": True}
    again = client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h)
    assert again.status_code == 409 and again.json()["error"] == "upload_complete", again.text
    assert again.json()["upload_id"] == up_id
