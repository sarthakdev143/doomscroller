"""Cycle-4 jobs lane fixes (#135-#145): stale worker guards, charge basis, cancel TOCTOU, dead HELD dispatch,
live completion temps, sweep drain, retention vs in-flight rerender, leftover bypass/partials, package
integrity, and job-list kind filter."""
from __future__ import annotations

import hashlib
import random
import zipfile
from datetime import timedelta

import pytest

from core_fixtures import core, csrf, login, make_key, make_user  # noqa: F401
from render_fixtures import bearer_for, create_job, dispatch_of, gha, sources, worker  # noqa: F401

OPTS = {"output": "motion", "prompt": "What would happen if the Moon disappeared", "template": "facts",
        "language": "en", "tone": "curious", "seconds": 45}
HEAD = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"


@pytest.fixture(autouse=True)
def motion_on(monkeypatch):
    from saas.config import settings

    monkeypatch.setattr(settings, "motion_enabled", True)


def _motion_review(client, saas_db, email, engine=None):
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker

    u = make_user(saas_db, email, plan="studio", credits=50)
    h = login(client, email)
    r = client.post("/api/jobs", json={"options": dict(OPTS)}, headers=h)
    assert r.status_code == 201, r.text
    Worker(engine=engine or MockEngine()).run_one()
    job = client.get(f"/api/jobs/{r.json()['id']}", headers=h).json()
    assert job["status"] == "review", job
    return u, h, job


def _handed(client, saas_db, email):
    make_user(saas_db, email, plan="studio", credits=50)
    h = login(client, email)
    job = create_job(client, h)
    worker().run_one()
    return job, h


def _spec_running(client, saas_db, job_id):
    auth = bearer_for(saas_db, job_id)
    r = client.get(f"/_render/v1/jobs/{job_id}/spec", headers=auth)
    assert r.status_code == 200, r.text
    return auth


def _put_file(client, auth, job_id, name, data):
    sha = hashlib.sha256(data).hexdigest()
    r = client.put(f"/_render/v1/jobs/{job_id}/files?path={name}&offset=0&total={len(data)}&sha256={sha}",
                   content=data, headers=auth)
    assert r.status_code == 200, r.text
    return sha


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _video(n=120_000, seed=7):
    return HEAD + random.Random(seed).randbytes(n - len(HEAD))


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


# ---- #135: stale (replaced) worker cannot write, release or fail the job its replacement owns ---------

def test_stale_worker_cannot_touch_reclaimed_job(client, core, saas_db, sources):
    from saas.billing import ledger
    from saas.jobs import storage
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker
    from saas.models.jobs import Job

    u = make_user(saas_db, "c4stale@example.com", plan="studio", credits=50)
    h = login(client, "c4stale@example.com")
    job = create_job(client, h)
    db = saas_db
    a = Worker(engine=MockEngine(), worker_id="workerA")
    assert a.claim() == job["id"]
    # A's heartbeat stalls; recovery requeues; B claims it.
    row = db.get(Job, job["id"])
    row.status, row.stage = "queued", "queued"
    db.commit()
    b = Worker(engine=MockEngine(), worker_id="workerB")
    assert b.claim() == job["id"]
    db.expire_all()
    row = db.get(Job, job["id"])
    assert row.worker_id == "workerB"
    # B is mid-render with a fetched source in work/.
    work = storage.job_dir(u.id, job["id"]) / "work"
    work.mkdir(parents=True, exist_ok=True)
    sentinel = work / "source.mp4"
    sentinel.write_bytes(b"x" * 1024)
    # Stale A wakes up: stage/progress writes must not land on B's job.
    assert a._update(job["id"], stage="writing", progress=0.9) == 0
    db.expire_all()
    row = db.get(Job, job["id"])
    assert row.stage == "fetching" and row.progress == 0.0 and row.worker_id == "workerB"
    # A's timeout/failure path must not release B's inputs or fail B's live job.
    a._release_inputs(job["id"])
    assert sentinel.exists()
    a._fail(job["id"], "timeout", "Your job took too long")
    a._finish_without_clips(job["id"], "failed", "timeout", "x")
    db.expire_all()
    row = db.get(Job, job["id"])
    assert row.status == "fetching" and row.error_code is None and row.worker_id == "workerB"
    assert ledger.balance(db, u.id) == 45  # 50 - the job's 5-credit hold, still intact
    assert ledger.held(db, job["id"])["minutes"] == 5
    # A late engine result from stale A must not settle B's live job either.
    out_dir = storage.job_dir(u.id, job["id"]) / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    vid = out_dir / "clip_01.mp4"
    vid.write_bytes(b"x" * 1024)
    a._succeed(job["id"], {"clips": [{"path": str(vid), "duration_s": 10.0}], "source": {}}, out_dir)
    db.expire_all()
    row = db.get(Job, job["id"])
    assert row.status == "fetching" and row.worker_id == "workerB" and (row.credits_charged or 0) == 0
    assert vid.is_file() and ledger.balance(db, u.id) == 45


def test_stale_rerender_worker_cannot_settle_or_delete_reclaimed_job(client, core, saas_db, sources):
    from saas.jobs import storage
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker
    from saas.models.jobs import Clip, Job

    make_user(saas_db, "c4stalerr@example.com", plan="studio", credits=50)
    h = login(client, "c4stalerr@example.com")
    job = create_job(client, h)
    Worker(engine=MockEngine()).run_one()
    saas_db.expire_all()
    clip = saas_db.query(Clip).filter_by(job_id=job["id"]).first()
    manifest = storage.resolve(clip.manifest_path)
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
    vid = manifest.parent / "clip_01_v2.mp4"
    thumb = manifest.parent / "clip_01_v2.jpg"
    vid.write_bytes(b"B" * 1024)
    thumb.write_bytes(b"B")
    a._succeed_rerender(rid, {"path": str(vid), "thumbnail_path": str(thumb), "duration_s": 30.0},
                        manifest.parent, 2, {})
    saas_db.expire_all()
    row = saas_db.get(Job, rid)
    assert row.status == "fetching" and row.worker_id == "workerB"
    assert vid.is_file() and thumb.is_file()


def test_rerender_late_result_cleans_up_files_when_job_ended(client, core, saas_db, sources):
    from saas.jobs import storage
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker
    from saas.models.jobs import Clip, Job

    make_user(saas_db, "c4latelate@example.com", plan="studio", credits=50)
    h = login(client, "c4latelate@example.com")
    job = create_job(client, h)
    Worker(engine=MockEngine()).run_one()
    saas_db.expire_all()
    clip = saas_db.query(Clip).filter_by(job_id=job["id"]).first()
    manifest = storage.resolve(clip.manifest_path)
    r = client.post(f"/api/clips/{clip.id}/render", json={"spec": {}}, headers=h)
    assert r.status_code == 202, r.text
    rid = r.json()["id"]
    row = saas_db.get(Job, rid)
    row.status, row.stage = "canceled", "canceled"
    saas_db.commit()
    vid = manifest.parent / "clip_01_v2.mp4"
    thumb = manifest.parent / "clip_01_v2.jpg"
    vid.write_bytes(b"late" * 100)
    thumb.write_bytes(b"late")
    Worker(engine=MockEngine(), worker_id="lateWorker")._succeed_rerender(
        rid, {"path": str(vid), "thumbnail_path": str(thumb), "duration_s": 30.0}, manifest.parent, 2, {})
    assert not vid.exists() and not thumb.exists()


def _rerender_claimed(client, saas_db, sources, email):
    from saas.jobs import storage
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker
    from saas.models.jobs import Clip

    make_user(saas_db, email, plan="studio", credits=50)
    h = login(client, email)
    job = create_job(client, h)
    Worker(engine=MockEngine()).run_one()
    saas_db.expire_all()
    clip = saas_db.query(Clip).filter_by(job_id=job["id"]).first()
    manifest = storage.resolve(clip.manifest_path)
    r = client.post(f"/api/clips/{clip.id}/render", json={"spec": {}}, headers=h)
    assert r.status_code == 202, r.text
    rid = r.json()["id"]
    w = Worker(engine=MockEngine(), worker_id="workerA")
    assert w.claim(("rerender",)) == rid
    vid = manifest.parent / "clip_01_v2.mp4"
    thumb = manifest.parent / "clip_01_v2.jpg"
    vid.write_bytes(b"new" * 512)
    thumb.write_bytes(b"new")
    return w, rid, clip, manifest.parent, vid, thumb


def test_rerender_save_failure_removes_the_new_files(client, core, saas_db, sources, monkeypatch):
    """#279: _succeed_rerender's save exception orphaned the new video/thumbnail (no row ever named them)."""
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine
    from saas.models.jobs import Job

    w, rid, clip, clip_dir, vid, thumb = _rerender_claimed(client, saas_db, sources, "c11orphan@example.com")

    def boom(db, job_id, amount, **kw):
        raise RuntimeError("settle boom")

    monkeypatch.setattr(ledger, "settle", boom)
    w._succeed_rerender(rid, {"path": str(vid), "thumbnail_path": str(thumb), "duration_s": 30.0}, clip_dir, 2, {})
    saas_db.expire_all()
    row = saas_db.get(Job, rid)
    assert row.status == "failed" and (row.credits_charged or 0) == 0
    assert saas_db.get(type(clip), clip.id).version == 1
    assert not vid.exists() and not thumb.exists()


def test_rerender_save_failure_keeps_a_replacement_workers_files(client, core, saas_db, sources, monkeypatch):
    """#279 guard: when the job was re-claimed by another worker, the save exception must not delete
    the files at the shared deterministic path — they are the replacement's to settle or overwrite."""
    from sqlalchemy import update

    from saas.billing import ledger
    from saas.jobs.engine import MockEngine
    from saas.models.jobs import Job

    w, rid, _clip, clip_dir, vid, thumb = _rerender_claimed(client, saas_db, sources, "c11reclaim@example.com")

    def reclaim_then_boom(db, job_id, amount, **kw):
        db.rollback()  # drop workerA's uncommitted settle, as its rollback would
        db.execute(update(Job).where(Job.id == job_id).values(worker_id="workerB", status="fetching"))
        db.commit()
        raise RuntimeError("settle boom")

    monkeypatch.setattr(ledger, "settle", reclaim_then_boom)
    w._succeed_rerender(rid, {"path": str(vid), "thumbnail_path": str(thumb), "duration_s": 30.0}, clip_dir, 2, {})
    saas_db.expire_all()
    row = saas_db.get(Job, rid)
    assert row.status == "fetching" and row.worker_id == "workerB" and (row.credits_charged or 0) == 0
    assert vid.is_file() and thumb.is_file()


# ---- #299: the other rerender cleanup branches must not delete a replacement worker's files ------------

def test_rerender_late_result_keeps_files_a_replacement_settled_done(client, core, saas_db, sources):
    """#299 final branch: B reclaimed and settled done (its ClipVersion/clip.path naming the deterministic
    v2 path); stale A's late result must not delete the files those rows point at."""
    from saas.jobs import storage
    from saas.models.jobs import ClipVersion, Job

    w, rid, clip, clip_dir, vid, thumb = _rerender_claimed(client, saas_db, sources, "c14done@example.com")
    row = saas_db.get(Job, rid)
    row.status, row.stage, row.worker_id = "done", "done", "workerB"
    clip_row = saas_db.get(type(clip), clip.id)
    clip_row.path, clip_row.thumbnail_path, clip_row.version = \
        storage.relative(vid), storage.relative(thumb), 2
    saas_db.add(ClipVersion(clip_id=clip.id, user_id=clip.user_id, version=2, path=storage.relative(vid),
                            thumbnail_path=storage.relative(thumb), job_id=rid))
    saas_db.commit()
    w._succeed_rerender(rid, {"path": str(vid), "thumbnail_path": str(thumb), "duration_s": 30.0}, clip_dir, 2, {})
    saas_db.expire_all()
    assert saas_db.get(Job, rid).status == "done"
    assert vid.is_file() and thumb.is_file()


def test_rerender_clip_gone_keeps_a_replacement_workers_files(client, core, saas_db, sources):
    """#299 clip-gone branch: the clip is deleted mid-render but B now owns the running job; stale A must
    keep B's in-flight output at the shared deterministic path (its _fail stays owner-guarded)."""
    from saas.billing import ledger
    from saas.common import utcnow
    from saas.models.jobs import Job

    w, rid, clip, clip_dir, vid, thumb = _rerender_claimed(client, saas_db, sources, "c14clipgone@example.com")
    row = saas_db.get(Job, rid)
    row.worker_id = "workerB"
    saas_db.commit()
    saas_db.get(type(clip), clip.id).deleted_at = utcnow()
    saas_db.commit()
    start = ledger.balance(saas_db, clip.user_id)
    w._succeed_rerender(rid, {"path": str(vid), "thumbnail_path": str(thumb), "duration_s": 30.0}, clip_dir, 2, {})
    saas_db.expire_all()
    row = saas_db.get(Job, rid)
    assert row.status == "fetching" and row.worker_id == "workerB"
    assert ledger.balance(saas_db, clip.user_id) == start  # B's hold untouched: nothing settled or released
    assert vid.is_file() and thumb.is_file()


def test_rerender_clip_gone_while_owner_still_removes_the_new_files(client, core, saas_db, sources):
    """#299 preserve: clip deleted by the user while this worker still owns the running job — the new
    files are ours alone, so they still go and the job fails clip_gone."""
    from saas.common import utcnow
    from saas.models.jobs import Job

    w, rid, clip, clip_dir, vid, thumb = _rerender_claimed(client, saas_db, sources, "c14ownclip@example.com")
    saas_db.get(type(clip), clip.id).deleted_at = utcnow()
    saas_db.commit()
    w._succeed_rerender(rid, {"path": str(vid), "thumbnail_path": str(thumb), "duration_s": 30.0}, clip_dir, 2, {})
    saas_db.expire_all()
    row = saas_db.get(Job, rid)
    assert row.status == "failed" and row.error_code == "clip_gone"
    assert not vid.exists() and not thumb.exists()


def test_rerender_canceled_stale_worker_keeps_a_replacement_workers_files(client, core, saas_db, sources):
    """#299 JobCanceled handler: B reclaimed the job while A's engine ran; when A's engine then raises
    JobCanceled, the handler must not remove the v2 files B may still settle."""
    from saas.billing import ledger
    from saas.db import SessionLocal
    from saas.jobs.engine import JobCanceled, MockEngine
    from saas.models.jobs import Job

    w, rid, clip, _clip_dir, vid, thumb = _rerender_claimed(client, saas_db, sources, "c14cancel@example.com")
    start = ledger.balance(saas_db, clip.user_id)

    class ReclaimThenCancel(MockEngine):
        def rerender(self, **kw):
            super().rerender(**kw)
            db = SessionLocal()
            try:
                row = db.get(Job, rid)
                row.worker_id, row.status = "workerB", "fetching"  # B has just claimed it
                db.commit()
            finally:
                db.close()
            raise JobCanceled()

    w.engine = ReclaimThenCancel()
    w._process_rerender(rid)
    saas_db.expire_all()
    row = saas_db.get(Job, rid)
    assert row.status == "fetching" and row.worker_id == "workerB"
    assert ledger.balance(saas_db, clip.user_id) == start  # B's hold untouched: nothing settled or released
    assert vid.is_file() and thumb.is_file()


def test_rerender_settle_race_keeps_files_a_replacement_settled_done(client, core, saas_db, sources, monkeypatch):
    """#299 rowcount branch: B settles done (rows naming v2) between A's checks and A's settle UPDATE.
    A's rowcount is 0 with state done/B, so the queued-retry guard cannot fire — only the named-file
    return stops A deleting B's settled files."""
    import inspect

    import saas.jobs.worker as worker_mod
    from saas.db import SessionLocal
    from saas.jobs import storage
    from saas.models.jobs import Clip, ClipVersion, Job

    w, rid, clip, clip_dir, vid, thumb = _rerender_claimed(client, saas_db, sources, "c14rowcount@example.com")
    real_utcnow = worker_mod.utcnow
    calls = {"n": 0}

    def utcnow_settle_by_b(*a, **kw):
        if not calls["n"] and any(f.function == "_succeed_rerender" for f in inspect.stack()):
            calls["n"] += 1
            db = SessionLocal()
            try:
                row = db.get(Job, rid)
                row.status, row.stage, row.worker_id = "done", "done", "workerB"
                clip_row = db.get(Clip, clip.id)
                clip_row.path, clip_row.thumbnail_path, clip_row.version = \
                    storage.relative(vid), storage.relative(thumb), 2
                db.add(ClipVersion(clip_id=clip.id, user_id=clip.user_id, version=2,
                                   path=storage.relative(vid), thumbnail_path=storage.relative(thumb),
                                   job_id=rid))
                db.commit()
            finally:
                db.close()
        return real_utcnow(*a, **kw)

    monkeypatch.setattr(worker_mod, "utcnow", utcnow_settle_by_b)
    w._succeed_rerender(rid, {"path": str(vid), "thumbnail_path": str(thumb), "duration_s": 30.0}, clip_dir, 2, {})
    assert calls["n"] == 1  # the interposition really fired (else A would simply settle it itself)
    saas_db.expire_all()
    assert saas_db.get(Job, rid).status == "done"
    assert vid.is_file() and thumb.is_file()


# ---- #136: charge follows the probed source duration, not the runner's self-report -------------------

def test_remote_result_cannot_undercharge_source_duration(client, core, saas_db, sources, gha):
    from saas.billing import ledger
    from saas.models.jobs import Job

    job, _h = _handed(client, saas_db, "c4under@example.com")
    auth = _spec_running(client, saas_db, job["id"])
    data = b"\x05" * 4096
    sha = _put_file(client, auth, job["id"], "clip_01.mp4", data)
    r = client.post(f"/_render/v1/jobs/{job['id']}/result", headers=auth,
                    json={"result": {"source": {"duration_s": 1}, "warnings": [],
                                     "clips": [{"path": "clip_01.mp4", "duration_s": 30.0}]},
                          "files": [{"path": "clip_01.mp4", "size": len(data), "sha256": sha}]})
    assert r.status_code == 200, r.text
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    assert row.status == "done" and row.credits_charged == 5 and row.charge_basis == "source"
    assert ledger.balance(saas_db, row.user_id) == 45  # 50 - 5 source credits


def test_remote_result_cannot_overcharge_source_duration(client, core, saas_db, sources, gha):
    from saas.billing import ledger
    from saas.models.jobs import Job

    make_user(saas_db, "c4over@example.com", plan="studio", credits=500)
    h = login(client, "c4over@example.com")
    job = create_job(client, h)
    worker().run_one()
    auth = _spec_running(client, saas_db, job["id"])
    data = b"\x06" * 4096
    sha = _put_file(client, auth, job["id"], "clip_01.mp4", data)
    r = client.post(f"/_render/v1/jobs/{job['id']}/result", headers=auth,
                    json={"result": {"source": {"duration_s": 3600}, "warnings": [],
                                     "clips": [{"path": "clip_01.mp4", "duration_s": 30.0}]},
                          "files": [{"path": "clip_01.mp4", "size": len(data), "sha256": sha}]})
    assert r.status_code == 200, r.text
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    assert row.status == "done" and row.credits_charged == 5 and row.charge_basis == "source"
    assert ledger.balance(saas_db, row.user_id) == 495  # 500 - 5, not 500 - 60


# ---- #138: cancel landing after the refresh/check still wins ----------------------------------------

def test_succeed_cancel_between_refresh_and_done_update_settles_canceled(client, core, saas_db, sources, gha,
                                                                         monkeypatch):
    from saas.billing import ledger as ledger_mod
    from saas.db import SessionLocal
    from saas.jobs import engine as eng_mod
    from saas.jobs import service, storage
    from saas.models.jobs import Job
    from saas.render.monitor import finalizer

    u, _h, job = _motion_review(client, saas_db, "c4toctou@example.com")
    service.confirm_script(saas_db, u.id, job["id"], accept_flags=True)
    saas_db.commit()
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    row.status, row.stage, row.attempts = "rendering", "rendering", 1
    saas_db.commit()
    out_dir = storage.job_dir(u.id, job["id"]) / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    vid = out_dir / "motion.mp4"
    vid.write_bytes(eng_mod._MOCK_MP4)

    real_held = ledger_mod.held
    calls = {"n": 0}

    def held_cancel_late(db, job_id, **kw):
        calls["n"] += 1
        if calls["n"] == 2:  # 1 = motion charge cap (679); 2 = credits_reserved in the done UPDATE (730), after refresh
            db2 = SessionLocal()
            try:
                service.cancel_job(db2, u.id, job_id)
            finally:
                db2.close()
        return real_held(db, job_id, **kw)

    monkeypatch.setattr(ledger_mod, "held", held_cancel_late)
    fin = finalizer(SessionLocal)
    fin._succeed(job["id"], {"source": {}, "clips": [{"path": str(vid), "duration_s": 40.0}]}, out_dir)
    assert calls["n"] == 2
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    assert row.status == "canceled" and row.cancel_requested
    assert (row.credits_charged or 0) == 0
    assert ledger_mod.is_finalised(saas_db, job["id"])
    assert ledger_mod.balance(saas_db, u.id) == 50  # the hold was returned


def test_rerender_cancel_between_check_and_settle_removes_output(client, core, saas_db, sources, monkeypatch):
    from saas.billing import ledger as ledger_mod
    from saas.config import settings
    from saas.db import SessionLocal
    from saas.jobs import service, storage
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker
    from saas.models.jobs import Clip, Job

    make_user(saas_db, "c4rrtoctou@example.com", plan="studio", credits=50)
    h = login(client, "c4rrtoctou@example.com")
    job = create_job(client, h)
    Worker(engine=MockEngine()).run_one()
    saas_db.expire_all()
    clip = saas_db.query(Clip).filter_by(job_id=job["id"]).first()
    manifest = storage.resolve(clip.manifest_path)
    assert manifest is not None and manifest.is_file()
    monkeypatch.setattr(settings, "rerender_free_per_clip", 0)
    monkeypatch.setattr(settings, "rerender_credit_cost", 2)
    r = client.post(f"/api/clips/{clip.id}/render", json={"spec": {}}, headers=h)
    assert r.status_code == 202, r.text
    rid = r.json()["id"]

    # Interpose at worker.utcnow() (line 515): the first call after the _cancel_requested check (504),
    # before the guarded done UPDATE (516).
    import inspect

    import saas.jobs.worker as worker_mod

    real_utcnow = worker_mod.utcnow
    calls = {"n": 0}

    def utcnow_cancel(*a, **kw):
        if not calls["n"] and any(f.function == "_succeed_rerender" for f in inspect.stack()):
            calls["n"] += 1
            db2 = SessionLocal()
            try:
                service.cancel_job(db2, clip.user_id, rid)
            finally:
                db2.close()
        return real_utcnow(*a, **kw)

    monkeypatch.setattr(worker_mod, "utcnow", utcnow_cancel)
    Worker(engine=MockEngine()).run_one()
    assert calls["n"] == 1
    saas_db.expire_all()
    row = saas_db.get(Job, rid)
    assert row.status == "canceled" and row.cancel_requested
    assert (row.credits_charged or 0) == 0
    assert ledger_mod.is_finalised(saas_db, rid)
    assert ledger_mod.balance(saas_db, clip.user_id) == 45  # the clip job's 5 charged; the 2-credit hold came back
    assert list(manifest.parent.glob("*_v2.mp4")) == []
    assert list(manifest.parent.glob("*_v2.jpg")) == []


# ---- #139: recover_stuck skips HELD dispatches only while they show liveness ------------------------

def test_stale_held_dispatch_is_requeued(client, core, saas_db, sources, gha):
    from saas.common import utcnow
    from saas.jobs.worker import Worker
    from saas.models.jobs import Job

    job, _h = _handed(client, saas_db, "c4held@example.com")
    d = dispatch_of(saas_db, job["id"])
    assert d.state in ("dispatching", "dispatched"), d.state
    db = saas_db
    row = db.get(Job, job["id"])
    row.heartbeat_at = utcnow() - timedelta(days=2)
    d.created_at = utcnow() - timedelta(days=2)
    d.token_exp = int((utcnow() - timedelta(days=1)).timestamp())
    db.commit()
    assert Worker().recover_stuck() == {"requeued": 1, "failed": 0}
    db.expire_all()
    assert db.get(Job, job["id"]).status == "queued"
    assert Worker().recover_stuck() == {"requeued": 0, "failed": 0}


def test_live_held_dispatch_is_still_skipped(client, core, saas_db, sources, gha):
    from saas.common import utcnow
    from saas.jobs.worker import Worker
    from saas.models.jobs import Job

    job, _h = _handed(client, saas_db, "c4heldlive@example.com")
    d = dispatch_of(saas_db, job["id"])
    assert d.state == "dispatched"
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    was = row.status
    row.heartbeat_at = utcnow() - timedelta(minutes=core.job_stuck_minutes + 1)
    saas_db.commit()
    assert Worker().recover_stuck() == {"requeued": 0, "failed": 0}
    saas_db.expire_all()
    assert saas_db.get(Job, job["id"]).status == was
    assert dispatch_of(saas_db, job["id"]).state == "dispatched"


# ---- #137 / #140: chunked cleanup keeps live completion temps and drains all expired sessions ------

def test_cleanup_abandoned_keeps_live_completing_temp(client, core, saas_db, probe_ok, small_parts):
    import os
    import time

    from saas.common import utcnow
    from saas.jobs import chunked
    from saas.models.uploads import UploadSession

    make_user(saas_db, "c4part@example.com", plan="pro")
    h = login(client, "c4part@example.com")
    data = _video()
    r = client.post("/api/uploads/sessions", json={"name": "talk.mp4", "size": len(data), "part_size": 25_000},
                    headers=h)
    assert r.status_code == 201, r.text
    sid = r.json()["upload_session_id"]
    parts = [data[i:i + 25_000] for i in range(0, len(data), 25_000)]
    for n, p in enumerate(parts):
        assert client.put(f"/api/uploads/sessions/{sid}/parts/{n}", content=p,
                          headers={**h, "X-Part-SHA256": _sha(p), "Content-Type": "application/octet-stream"}
                          ).status_code == 200
    s = saas_db.get(UploadSession, sid)
    tmp = chunked._completion_tmp(s)
    os.replace(chunked.data_path(s), tmp)
    old = time.time() - 7 * 3600
    os.utime(tmp, (old, old))
    s.state, s.updated_at = "completing", utcnow()
    saas_db.commit()
    out = chunked.cleanup_abandoned(saas_db)
    saas_db.expire_all()
    s = saas_db.get(UploadSession, sid)
    assert out["orphans"] == 0 and s.state == "completing" and tmp.is_file()
    # The slow completion retry still succeeds once the session is stale enough to be reopened.
    s.updated_at = utcnow() - timedelta(minutes=31)
    saas_db.commit()
    r = client.post(f"/api/uploads/sessions/{sid}/complete", json={}, headers=h)
    assert r.status_code == 201, r.text
    saas_db.expire_all()
    assert saas_db.get(UploadSession, sid).state == "complete"


def test_cleanup_abandoned_drains_all_expired_sessions(client, core, saas_db, probe_ok, small_parts):
    from saas.common import utcnow
    from saas.jobs import chunked
    from saas.models.uploads import UploadSession

    u = make_user(saas_db, "c4limit@example.com", plan="pro")
    for i in range(501):
        saas_db.add(UploadSession(user_id=u.id, original_name=f"f{i}.mp4", ext="mp4", size_bytes=1000,
                                  part_size=1000, parts=1, state="open",
                                  expires_at=utcnow() - timedelta(hours=1)))
    saas_db.commit()
    out = chunked.cleanup_abandoned(saas_db)
    remaining = saas_db.query(UploadSession).filter(UploadSession.state == "open").count()
    assert out["expired"] == 501 and remaining == 0


# ---- #141: retention keeps a clip with an active re-render ------------------------------------------

def test_retention_keeps_clip_with_active_rerender(client, core, saas_db, sources):
    from saas.common import utcnow
    from saas.jobs import service
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker
    from saas.models.jobs import Clip, Job

    make_user(saas_db, "c4ret@example.com", plan="studio", credits=50)
    h = login(client, "c4ret@example.com")
    job = create_job(client, h)
    Worker(engine=MockEngine()).run_one()
    saas_db.expire_all()
    clip = saas_db.query(Clip).filter_by(job_id=job["id"]).first()
    clip.created_at = utcnow() - timedelta(days=4000)
    saas_db.commit()
    r = client.post(f"/api/clips/{clip.id}/render", json={"spec": {}}, headers=h)
    assert r.status_code == 202, r.text
    rid = r.json()["id"]
    out = service.cleanup_retention(saas_db)
    saas_db.expire_all()
    assert out["clips"] == 0
    assert saas_db.get(Clip, clip.id).deleted_at is None
    Worker(engine=MockEngine()).run_one()
    saas_db.expire_all()
    assert saas_db.get(Job, rid).status == "done"


# ---- #142 / #143: leftover check ignores .part partials and never trusts clip strings ----------------

def test_leftover_orphan_referenced_by_clip_title_is_still_refused(client, core, saas_db, sources, gha):
    from saas.jobs import storage
    from saas.models.jobs import Job

    job, _h = _handed(client, saas_db, "c4bypass@example.com")
    auth = _spec_running(client, saas_db, job["id"])
    data = b"\x02" * 4096
    files = {}
    for name in ("clip_01.mp4", "extra.mp4"):
        files[name] = (len(data), _sha(data))
        _put_file(client, auth, job["id"], name, data)
    r = client.post(f"/_render/v1/jobs/{job['id']}/result", headers=auth,
                    json={"result": {"source": {"duration_s": 300}, "warnings": [],
                                     "clips": [{"path": "clip_01.mp4", "duration_s": 30.0, "title": "extra.mp4"}]},
                          "files": [{"path": n, "size": s, "sha256": hh} for n, (s, hh) in files.items()]})
    assert r.status_code == 400 and r.json()["error"] == "bad_result", r.text
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    orphan = storage.job_dir(row.user_id, row.id) / "out" / "extra.mp4"
    assert row.status != "done" and not orphan.is_file()


def test_partial_part_file_does_not_block_result(client, core, saas_db, sources, gha):
    from saas.models.jobs import Job

    job, _h = _handed(client, saas_db, "c4partblock@example.com")
    auth = _spec_running(client, saas_db, job["id"])
    data = b"\x03" * 4096
    sha = _put_file(client, auth, job["id"], "clip_01.mp4", data)
    # Partial upload of another file: 2048 of 8192 bytes -> clip_02.mp4.part on disk, never finished.
    psha = hashlib.sha256(b"\x04" * 8192).hexdigest()
    pr = client.put(f"/_render/v1/jobs/{job['id']}/files?path=clip_02.mp4&offset=0&total=8192&sha256={psha}",
                    content=b"\x04" * 2048, headers=auth)
    assert pr.status_code == 200, pr.text
    r = client.post(f"/_render/v1/jobs/{job['id']}/result", headers=auth,
                    json={"result": {"source": {"duration_s": 300}, "warnings": [],
                                     "clips": [{"path": "clip_01.mp4", "duration_s": 30.0}]},
                          "files": [{"path": "clip_01.mp4", "size": len(data), "sha256": sha}]})
    assert r.status_code == 200, r.text
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    assert row.status == "done"
    from saas.jobs import storage

    out_dir = storage.job_dir(row.user_id, row.id) / "out"
    assert not list(out_dir.rglob("*.part"))  # the abandoned partial is not moved into the job's out folder


# ---- #144: package refuses empty video, omits a thumbnail link that has no file ---------------------

def test_package_refuses_empty_video_and_omits_missing_thumbnail(client, core, saas_db, sources):
    from saas.jobs import package as pkg_mod
    from saas.jobs import storage
    from saas.models.jobs import Clip

    make_user(saas_db, "c4pkg@example.com", plan="studio", credits=50)
    h = login(client, "c4pkg@example.com")
    job = create_job(client, h)
    worker().run_one()
    saas_db.expire_all()
    clip = saas_db.query(Clip).filter_by(job_id=job["id"]).first()
    assert clip.thumbnail_path  # the mock engine writes one; the test removes it
    vid = storage.resolve(clip.path)
    vid.write_bytes(b"")
    storage.remove_file(clip.thumbnail_path)
    media = pkg_mod.build(clip, None)
    assert "thumbnail_url" not in media["files"]
    assert "video_url" in media["files"]
    with pytest.raises(FileNotFoundError):
        pkg_mod.build_zip(clip, None)
    r = client.get(f"/api/clips/{clip.id}/package.zip", headers=h)
    assert r.status_code == 404 and r.json()["error"] == "not_found"
    # A real video again, but still no thumbnail file: the zip's package.json has no thumbnail_url either.
    vid.write_bytes(b"\x02" * 4096)
    zpath = pkg_mod.build_zip(clip, None)
    try:
        with zipfile.ZipFile(zpath) as z:
            import json

            files = json.loads(z.read("package.json"))["files"]
            assert "thumbnail_url" not in files
            assert "video_url" in files
            assert any(n.endswith(".mp4") for n in z.namelist())
    finally:
        zpath.unlink(missing_ok=True)


# ---- #145: job list exposes the kind filter (web + API v1) ------------------------------------------

def test_job_list_kind_filter_web_and_api(client, core, saas_db, sources):
    from saas.models.jobs import Clip

    u = make_user(saas_db, "c4list@example.com", plan="studio", credits=50)
    h = login(client, "c4list@example.com")
    job = create_job(client, h)
    worker().run_one()
    saas_db.expire_all()
    clip = saas_db.query(Clip).filter_by(job_id=job["id"]).first()
    r = client.post(f"/api/clips/{clip.id}/render", json={"spec": {}}, headers=h)
    assert r.status_code == 202, r.text
    rid = r.json()["id"]

    def ids(path, headers):
        resp = client.get(path, headers=headers)
        assert resp.status_code == 200, resp.text
        return [j["id"] for j in resp.json()["jobs"]]

    # Web (cookie): default stays clip-only; kind=rerender / all are opt-in.
    assert rid not in ids("/api/jobs?limit=100", h) and job["id"] in ids("/api/jobs?limit=100", h)
    assert rid not in ids("/api/jobs?status=queued&limit=100", h)
    assert ids("/api/jobs?kind=rerender&limit=100", h) == [rid]
    all_web = ids("/api/jobs?kind=all&limit=100", h)
    assert rid in all_web and job["id"] in all_web
    detail = client.get(f"/api/jobs/{rid}", headers=h)
    assert detail.status_code == 200 and detail.json()["kind"] == "rerender"

    # API v1: same filter, and an unknown kind is a 422 invalid_request.
    key = {"Authorization": f"Bearer {make_key(saas_db, u)}"}
    assert rid not in ids("/api/v1/jobs?limit=100", key)
    assert ids("/api/v1/jobs?kind=rerender&limit=100", key) == [rid]
    assert rid in ids("/api/v1/jobs?kind=all&limit=100", key)
    bad = client.get("/api/v1/jobs?kind=bogus", headers=key)
    assert bad.status_code == 422 and bad.json()["error"] == "invalid_request"


# ---- review follow-ups: fallback cannot steal a re-claimed job, partials removed, stale/late rerender files

def test_fallback_does_not_steal_reclaimed_job(client, core, saas_db, sources, gha):
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker
    from saas.models.jobs import Job
    from saas.render import dispatcher

    make_user(saas_db, "c4fallback@example.com", plan="studio", credits=50)
    h = login(client, "c4fallback@example.com")
    job = create_job(client, h)
    assert worker().run_one() == job["id"]  # handed off: dispatch row exists, job running
    d = dispatch_of(saas_db, job["id"])
    assert dispatcher.to_fallback(saas_db, d, "not_picked_up", infra=False)
    row = saas_db.get(Job, job["id"])
    row.status, row.stage, row.worker_id = "queued", "queued", None
    saas_db.commit()
    c = Worker(engine=MockEngine(), worker_id="workerC")
    assert c.claim() == job["id"]
    b = Worker(engine=MockEngine(), worker_id="workerB")
    assert dispatcher.run_fallback(b) is True
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    assert row.status == "fetching" and row.worker_id == "workerC"
    assert dispatch_of(saas_db, job["id"]).state == "closed"
