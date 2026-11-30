"""A job that ends without Shorts (canceled, failed) leaves nothing on disk.

The engine writes each Short into the job's out/ folder as it renders. A customer who cancels mid-render, or a run
that fails after some files were written, ends with no clip rows, and retention only deletes files a row names: those
files would stay on the server for good (found by the release acceptance run's cancel scenario).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from core_fixtures import core, login, make_user  # noqa: F401

URL = "https://www.youtube.com/watch?v=abc123"


@pytest.fixture()
def sources(monkeypatch, core):
    from saas.jobs import probe, ssrf

    monkeypatch.setattr(ssrf, "resolve_host", lambda host, port: ["142.250.190.78"])
    meta = {"title": "Talk", "duration_s": 300.0, "thumbnail": None, "webpage_url": URL, "extractor": "Youtube",
            "uploader": "x"}
    monkeypatch.setattr(probe, "ytdlp_metadata", lambda url: (ssrf.validate_url(url), dict(meta))[1])
    monkeypatch.setattr(core, "job_heartbeat_s", 3600)
    return meta


def _files(user_id: str, job_id: str) -> list[str]:
    from saas.jobs import storage

    jdir = storage.job_dir(user_id, job_id)
    return sorted(p.relative_to(jdir).as_posix() for p in jdir.rglob("*") if p.is_file()) if jdir.exists() else []


def _job(client, h, **opts) -> dict:
    r = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 3, "aspect": ["9:16", "1:1"], **opts}},
                    headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def test_cancel_after_a_short_was_written_leaves_no_files(client, core, saas_db, sources):
    from saas.billing import ledger
    from saas.db import SessionLocal
    from saas.jobs import service
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker

    u = make_user(saas_db, "cancel-files@example.com", plan="pro", credits=20)
    h = login(client, "cancel-files@example.com")
    job = _job(client, h)

    class CancelAfterFirst(MockEngine):
        """The customer presses Cancel while the second Short renders: the engine hears it at its next report."""

        def run(self, *, on_stage, **kw):
            def staged(stage, progress):
                if stage == "rendering" and progress > 0.7:  # a Short (and its other frame) is on disk by now
                    db = SessionLocal()
                    try:
                        service.cancel_job(db, u.id, job["id"])
                    finally:
                        db.close()
                on_stage(stage, progress)
            return super().run(on_stage=staged, **kw)

    Worker(engine=CancelAfterFirst()).run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "canceled" and body["credits_charged"] == 0 and body["clips"] == []
    assert _files(u.id, job["id"]) == []
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 20


def test_a_failure_after_files_were_written_leaves_no_files(client, core, saas_db, sources):
    from saas.jobs.engine import EngineError, MockEngine
    from saas.jobs.worker import Worker

    u = make_user(saas_db, "fail-files@example.com", plan="pro", credits=20)
    h = login(client, "fail-files@example.com")
    job = _job(client, h)

    class FailLate(MockEngine):
        def run(self, **kw):
            super().run(**kw)  # every Short written ...
            raise EngineError("render_failed", "ffmpeg exited 1 while muxing")  # ... and then the run fails

    Worker(engine=FailLate()).run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "failed" and body["clips"] == []
    assert _files(u.id, job["id"]) == []


def test_a_finished_job_keeps_its_shorts(client, core, saas_db, sources):
    from saas.jobs.worker import Worker

    u = make_user(saas_db, "keep-files@example.com", plan="pro", credits=20)
    h = login(client, "keep-files@example.com")
    job = _job(client, h)
    Worker().run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "done" and len(body["clips"]) == 3
    left = _files(u.id, job["id"])
    assert left and all(p.startswith("out/") for p in left)  # the Shorts stay; only work/ went
    for clip in body["clips"]:
        for f in clip["formats"]:
            assert client.get(f["download_url"]).status_code == 200
    assert Path  # noqa: B018 - keep the import used on every platform
