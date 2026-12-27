"""Cycle-5 jobs lane fixes: live-session guard in the hot-path orphan sweep (#196), create-session reuse
must not drop an in-flight `placing` part (#197), and the rerender watermark write stays with the owning
worker (#198)."""
from __future__ import annotations

import hashlib
import os
import random
import time

import pytest

from core_fixtures import core, csrf, login, make_user  # noqa: F401
from render_fixtures import create_job, sources, worker  # noqa: F401

HEAD = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"


def _video(n=120_000, seed=7):
    return HEAD + random.Random(seed).randbytes(n - len(HEAD))


def _sha(b):
    return hashlib.sha256(b).hexdigest()


@pytest.fixture()
def probe_ok(monkeypatch):
    from saas.jobs import probe

    info = {"duration_s": 90.0, "format_name": "mov,mp4,m4a,3gp,3g2,mj2", "width": 1920, "height": 1080,
            "has_video": True, "has_audio": True}
    monkeypatch.setattr(probe, "ffprobe", lambda path: dict(info))
    return info


@pytest.fixture()
def small_parts(monkeypatch):
    from saas.jobs import chunked

    monkeypatch.setattr(chunked, "MIN_PART", 1024)


def _uploaded_session(client, h, data, part=25_000):
    r = client.post("/api/uploads/sessions", json={"name": "talk.mp4", "size": len(data), "part_size": part},
                    headers=h)
    assert r.status_code == 201, r.text
    sid = r.json()["upload_session_id"]
    for n, i in enumerate(range(0, len(data), part)):
        p = data[i:i + part]
        assert client.put(f"/api/uploads/sessions/{sid}/parts/{n}", content=p,
                          headers={**h, "X-Part-SHA256": _sha(p), "Content-Type": "application/octet-stream"}
                          ).status_code == 200
    return sid


# ---- #196: sweep_orphan_parts must never delete a live session's completion temp --------------------

def test_sweep_orphan_parts_keeps_live_completion_tmp(client, core, saas_db, probe_ok, small_parts, monkeypatch):
    """A resumed chunked upload >6h old moves data.bin (old mtime) to .{sid}.part for ffprobe; a concurrent
    single-file receive() sweeping the folder must leave that temp alone and the completion must succeed."""
    from saas.jobs import chunked, uploads
    from saas.models.uploads import UploadSession

    u = make_user(saas_db, "c5sweep@example.com", plan="pro")
    h = login(client, "c5sweep@example.com")
    s = _uploaded_session(client, h, _video())
    row = saas_db.get(UploadSession, s)
    tmp = chunked._completion_tmp(row)
    old = time.time() - 7 * 3600
    os.utime(chunked.data_path(row), (old, old))  # os.replace keeps this mtime

    real_inspect = uploads.inspect
    seen = {}

    async def inspect_with_concurrent_upload(path, original):
        seen["swept"] = uploads.sweep_orphan_parts(saas_db, u.id)  # exactly what uploads.receive() calls first
        seen["tmp_alive"] = path.is_file()
        return await real_inspect(path, original)

    monkeypatch.setattr(uploads, "inspect", inspect_with_concurrent_upload)
    r = client.post(f"/api/uploads/sessions/{s}/complete", json={}, headers=h)
    assert r.status_code == 201, r.text
    assert seen == {"swept": 0, "tmp_alive": True}
    assert not tmp.exists()


def test_sweep_orphan_parts_sweeps_dead_session_and_random_temps(client, core, saas_db, monkeypatch):
    from saas.common import utcnow
    from saas.jobs import storage, uploads
    from saas.models.uploads import UploadSession

    monkeypatch.setattr(core, "max_upload_mb", 95)  # documented prod cap: part_sweep_age_s() is the 6h floor
    u = make_user(saas_db, "c5sweepdead@example.com", plan="pro")
    folder = storage.uploads_dir(u.id)
    folder.mkdir(parents=True, exist_ok=True)
    live = "ups_" + "a" * 32
    dead = "ups_" + "b" * 32
    for sid, state in ((live, "completing"), (dead, "failed")):
        saas_db.add(UploadSession(id=sid, user_id=u.id, original_name="f.mp4", ext="mp4", size_bytes=1000,
                                  part_size=1000, parts=1, state=state, expires_at=utcnow()))
    saas_db.commit()
    old = time.time() - 7 * 3600
    live_tmp, dead_tmp, rand_tmp, fresh_tmp = (folder / f".{live}.part", folder / f".{dead}.part",
                                               folder / ".0123456789abcdef0123456789abcdef.part",
                                               folder / ".fedcba9876543210fedcba9876543210.part")
    for p in (live_tmp, dead_tmp, rand_tmp, fresh_tmp):
        p.write_bytes(b"x")
    for p in (live_tmp, dead_tmp, rand_tmp):
        os.utime(p, (old, old))
    saas_db.expire_all()
    assert uploads.sweep_orphan_parts(saas_db, u.id) == 2
    assert live_tmp.is_file(), "a live session's completion temp is never swept on age"
    assert fresh_tmp.is_file(), "a young single-upload temp keeps its 6h window"
    assert not dead_tmp.exists() and not rand_tmp.exists()


# ---- #197: create_session reuse never resets a session with a part in flight (or any part row) -------

def test_create_does_not_reuse_session_with_placing_part(client, core, saas_db, probe_ok, small_parts):
    from saas.common import utcnow
    from saas.models.uploads import UploadPart, UploadSession

    make_user(saas_db, "c5placing@example.com", plan="pro")
    h = login(client, "c5placing@example.com")
    data = _video(5000)
    first = client.post("/api/uploads/sessions", json={"name": "same.mp4", "size": len(data), "part_size": 2500},
                        headers=h).json()
    old = first["upload_session_id"]
    saas_db.add(UploadPart(session_id=old, n=0, size_bytes=2500, sha256="0" * 64, state="placing",
                           created_at=utcnow()))
    saas_db.commit()

    r = client.post("/api/uploads/sessions", json={"name": "same.mp4", "size": len(data), "part_size": 2500},
                    headers=h)
    assert r.status_code == 201, r.text
    new = r.json()["upload_session_id"]
    assert new != old, "a session with a part in flight is never reset underneath it"
    saas_db.expire_all()
    kept = saas_db.get(UploadSession, old)
    assert kept.part_size == 2500 and kept.parts == 2, "the old session keeps its layout"
    row = saas_db.query(UploadPart).filter_by(session_id=old, n=0).one_or_none()
    assert row is not None and row.state == "placing", "the in-flight part row was not deleted"
    assert saas_db.get(UploadSession, new).state == "open" and saas_db.get(UploadSession, new).part_size == 2500

    # A lost create answer before any part still reuses the empty session.
    empty = client.post("/api/uploads/sessions", json={"name": "empty.mp4", "size": len(data), "part_size": 2500},
                        headers=h).json()["upload_session_id"]
    again = client.post("/api/uploads/sessions", json={"name": "empty.mp4", "size": len(data), "part_size": 2500},
                        headers=h).json()
    assert again["upload_session_id"] == empty


# ---- #198: a stale rerender worker cannot overwrite the owning worker's Job.watermark -----------------

def test_stale_rerender_worker_cannot_overwrite_job_watermark(client, core, saas_db, sources):
    from saas.jobs import storage
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker
    from saas.models.jobs import Clip, Job

    make_user(saas_db, "c5watermark@example.com", plan="studio", credits=50)
    h = login(client, "c5watermark@example.com")
    job = create_job(client, h)
    Worker(engine=MockEngine()).run_one()
    saas_db.expire_all()
    clip = saas_db.query(Clip).filter_by(job_id=job["id"]).first()
    assert storage.resolve(clip.manifest_path).is_file()
    r = client.post(f"/api/clips/{clip.id}/render", json={"spec": {}}, headers=h)
    assert r.status_code == 202, r.text
    rid = r.json()["id"]
    a = Worker(engine=MockEngine(), worker_id="workerA")
    assert a.claim(("rerender",)) == rid
    row = saas_db.get(Job, rid)
    row.status, row.stage = "queued", "queued"
    saas_db.commit()
    b = Worker(engine=MockEngine(), worker_id="workerB")
    assert b.claim(("rerender",)) == rid
    row = saas_db.get(Job, rid)
    row.watermark = True  # B owns the job; stale A (studio plan, no watermark) would write False
    saas_db.commit()

    a._process_rerender(rid)
    saas_db.expire_all()
    row = saas_db.get(Job, rid)
    assert row.worker_id == "workerB" and row.watermark is True, "a stale worker cannot overwrite the owner's watermark"
