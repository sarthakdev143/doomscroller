"""A job the AI cannot serve (every model at its rate limit) waits in the queue instead of failing as "no moments":
it keeps its credit hold, says when it resumes, runs again, and is charged once. Past the wait limit it fails with its
own code and is refunded; a runner reporting the same is deferred the same way."""
from __future__ import annotations

from datetime import timedelta

import pytest

from core_fixtures import core, login, make_user  # noqa: F401
from render_fixtures import bearer_for, create_job, dispatch_of, gha, sources, worker  # noqa: F401

URL = "https://www.youtube.com/watch?v=abc123"


def _create(client, h, **opts):
    r = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 3, **opts}}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def _busy(retry_after=600.0):
    from saas.jobs.engine import EngineError

    return EngineError("ai_busy", "the AI is at capacity", retry_after=retry_after,
                       meter={"llm": {"openai_compatible:openai/gpt-oss-120b": {"rate_limited": 3.0}},
                              "stt_seconds": {"deepgram:nova-3": 300.0}})


def _due(saas_db, job_id):
    """The wait is over: move the job's not-before into the past."""
    from saas.common import utcnow
    from saas.models.jobs import Job

    saas_db.expire_all()
    row = saas_db.get(Job, job_id)
    row.not_before = utcnow() - timedelta(seconds=1)
    saas_db.commit()


def test_a_busy_ai_puts_the_job_back_in_the_queue_and_it_resumes_with_one_charge(client, core, saas_db, sources):
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker

    u = make_user(saas_db, "wait@example.com", plan="pro", credits=20)
    h = login(client, "wait@example.com")
    job = _create(client, h)
    assert ledger.balance(saas_db, u.id) == 15
    eng = MockEngine(fail_with=_busy())
    assert Worker(engine=eng).run_one() == job["id"]
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "queued" and body["stage"] == "waiting_ai" and body["error"] is None
    assert body["resumes_at"] and body["credits_reserved"] == 5
    saas_db.expire_all()
    # The hold stays (no release, no settlement): the customer's minutes are set aside, not spent twice.
    assert ledger.balance(saas_db, u.id) == 15 and not ledger.is_finalised(saas_db, job["id"])
    # Not claimed before its time, so other jobs are not blocked behind it either.
    assert Worker(engine=eng).run_one() is None
    _due(saas_db, job["id"])
    eng.fail_with = None
    assert Worker(engine=eng).run_one() == job["id"]
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "done" and body["credits_charged"] == 5 and len(body["clips"]) == 3
    assert body["resumes_at"] is None
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 15
    entries = [e for e in ledger.entries(saas_db, u.id) if e.job_id == job["id"]]
    assert [e.kind for e in entries if e.kind in ("settle", "release")] == ["settle"]  # settled once, never released
    assert sum(1 for e in entries if e.kind == "reserve" and not (e.meta or {}).get("top_up")) == 1  # reserved once
    audit = ledger.audit(saas_db, u.id)
    assert audit["ledger_sum"] == audit["balance"]
    from saas.models.jobs import Job
    row = saas_db.get(Job, job["id"])
    assert row.attempts == 1 and row.ai_waits == 1  # a wait is not an attempt
    assert row.meter["llm"]["openai_compatible:openai/gpt-oss-120b"]["rate_limited"] == 3.0  # the first try's spend
    assert row.meter["stt_seconds"]["deepgram:nova-3"] == 300.0


def test_the_job_page_and_api_say_when_it_resumes(client, core, saas_db, sources):
    from saas.common import utcnow
    from saas.jobs.engine import MockEngine

    make_user(saas_db, "page@example.com", plan="pro", credits=20)
    h = login(client, "page@example.com")
    job = _create(client, h)
    worker(MockEngine(fail_with=_busy(retry_after=900.0))).run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    from datetime import datetime
    resumes = datetime.fromisoformat(body["resumes_at"])
    assert 890 <= (resumes - utcnow()).total_seconds() <= 900
    js = (__import__("pathlib").Path(__file__).resolve().parents[2] / "saas/web/static/js/api.js").read_text("utf-8")
    assert 'job.stage !== "waiting_ai"' in js and "Waiting for AI capacity — resumes about" in js


def test_known_busy_capacity_defers_before_anything_is_fetched(client, core, saas_db, sources):
    from saas.jobs.engine import MockEngine

    make_user(saas_db, "pre@example.com", plan="pro", credits=20)
    h = login(client, "pre@example.com")
    job = _create(client, h)
    eng = MockEngine()
    eng.ai_wait_s = 300.0
    worker(eng).run_one()
    assert eng.calls == [] and eng.prepares == []  # no download, no transcription paid for a job that must wait
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "queued" and body["stage"] == "waiting_ai"


def test_waits_back_off_and_end_as_their_own_failure_with_a_refund(client, core, saas_db, sources):
    from saas.billing import ledger
    from saas.common import utcnow
    from saas.jobs.engine import MockEngine
    from saas.models.jobs import Job

    u = make_user(saas_db, "cap@example.com", plan="pro", credits=20)
    h = login(client, "cap@example.com")
    job = _create(client, h)
    eng = MockEngine(fail_with=_busy(retry_after=30.0))
    worker(eng).run_one()
    saas_db.expire_all()
    first = saas_db.get(Job, job["id"])
    assert 115 <= (first.not_before - utcnow()).total_seconds() <= 120  # a short retry-after still waits 2 minutes
    _due(saas_db, job["id"])
    worker(eng).run_one()
    saas_db.expire_all()
    second = saas_db.get(Job, job["id"])
    assert second.ai_waits == 2 and 235 <= (second.not_before - utcnow()).total_seconds() <= 240  # doubled
    # Waiting since 7 hours ago: past the limit, the job fails with its own code and every credit comes back.
    second.ai_wait_since = utcnow() - timedelta(hours=7)
    second.not_before = utcnow() - timedelta(seconds=1)
    saas_db.commit()
    worker(eng).run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "failed" and body["error"]["code"] == "ai_busy_timeout"
    assert body["error"]["message"].endswith("Your credits were returned.") and "capacity" in body["error"]["message"]
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 20


def test_a_waiting_job_can_be_canceled_and_is_refunded(client, core, saas_db, sources):
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine

    u = make_user(saas_db, "cancel@example.com", plan="pro", credits=20)
    h = login(client, "cancel@example.com")
    job = _create(client, h)
    worker(MockEngine(fail_with=_busy())).run_one()
    r = client.post(f"/api/jobs/{job['id']}/cancel", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "canceled"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 20


def test_a_cancel_that_arrives_while_the_job_is_put_back_ends_it(client, core, saas_db, sources):
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine
    from saas.models.jobs import Job

    u = make_user(saas_db, "race@example.com", plan="pro", credits=20)
    h = login(client, "race@example.com")
    job = _create(client, h)

    class CanceledThenBusy(MockEngine):
        def run(self, **kw):
            saas_db.query(Job).filter(Job.id == job["id"]).update({"cancel_requested": True})
            saas_db.commit()
            raise _busy()

    worker(CanceledThenBusy()).run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "canceled"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 20


def test_ai_capacity_running_out_after_some_shorts_keeps_them_and_says_so(client, core, saas_db, sources):
    from saas.jobs.engine import MockEngine

    class TwoThenBusy(MockEngine):
        def run(self, **kw):
            out = super().run(**kw)
            out["clips"], out["stopped_by"], out["stopped_early"] = out["clips"][:2], "ai_busy", True
            return out

    make_user(saas_db, "two@example.com", plan="pro", credits=20)
    h = login(client, "two@example.com")
    job = _create(client, h)
    worker(TwoThenBusy()).run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "done" and len(body["clips"]) == 2
    assert body["notes"][0] == "Our AI ran out of capacity after 2 Shorts, so the job stopped there."


def test_an_unusable_ai_answer_fails_with_its_own_code_not_no_moments(client, core, saas_db, sources):
    from saas.jobs.engine import EngineError, MockEngine

    make_user(saas_db, "unusable@example.com", plan="pro", credits=20)
    h = login(client, "unusable@example.com")
    job = _create(client, h)
    worker(MockEngine(fail_with=EngineError("ai_unavailable", "the AI gave no ranking"))).run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "failed" and body["error"]["code"] == "ai_unavailable"
    assert body["error"]["message"] == "Our AI couldn't judge this video. Your credits were returned."


def test_a_runner_reporting_a_busy_ai_defers_the_job_without_blaming_the_target(client, core, saas_db, sources, gha):
    from saas.billing import ledger
    from saas.common import utcnow
    from saas.models.core import User
    from saas.models.jobs import Job

    make_user(saas_db, "runner@example.com", plan="studio", credits=50)
    h = login(client, "runner@example.com")
    job = create_job(client, h)
    worker().run_one()
    auth, base = bearer_for(saas_db, job["id"]), f"/_render/v1/jobs/{job['id']}"
    client.get(f"{base}/spec", headers=auth)
    r = client.post(f"{base}/failure", json={"kind": "job", "code": "ai_busy", "message": "at capacity",
                                             "retry_after_s": 1500}, headers=auth)
    assert r.json()["action"] == "deferred"
    assert dispatch_of(saas_db, job["id"]).state == "closed"
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    assert row.status == "queued" and row.stage == "waiting_ai"
    assert 1490 <= (row.not_before - utcnow()).total_seconds() <= 1500
    u = saas_db.query(User).filter(User.email == "runner@example.com").one()
    assert not ledger.is_finalised(saas_db, job["id"]) and ledger.balance(saas_db, u.id) < 50  # still held


def test_the_clipper_engine_carries_the_wait_through(core, monkeypatch, tmp_path):
    import sys
    import types

    from saas.jobs.engine import ClipperEngine, EngineError

    class ClipError(Exception):
        def __init__(self, code, message, *, retry_after_s=None):
            super().__init__(message)
            self.code, self.message, self.retry_after_s = code, message, retry_after_s

    def clip_to_directory(*a, **k):
        raise ClipError("ai_busy", "the AI is at capacity", retry_after_s=420.0)

    fake = types.SimpleNamespace(ClipError=ClipError, clip_to_directory=clip_to_directory)
    monkeypatch.setitem(sys.modules, "app.clipper.standalone", fake)
    import app.clipper as clipper_pkg
    monkeypatch.setattr(clipper_pkg, "standalone", fake, raising=False)
    with pytest.raises(EngineError) as err:
        ClipperEngine().run(source="x", out_dir=tmp_path / "out", options={}, brand_name=None, watermark_text=None,
                            recent_memes=(), on_stage=lambda s, p: None)
    assert err.value.code == "ai_busy" and err.value.retry_after == 420.0
