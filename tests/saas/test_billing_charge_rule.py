"""The charge rule: a job costs max(ceil(source minutes), 3 x ceil(finished minutes)), and no plan caps its Shorts.

A job reserves what it needs to start (its first Short at its longest: for a video of three minutes or more, its
length). Before each further Short the worker tops the hold up to cover it (saas.jobs.budget); when the balance can't,
the job stops there and keeps the Shorts made. It settles on the real finished length, never above what it held, and
a failed or canceled job returns every hold. The estimate shows the range: `credits` to `credits_max`."""
from __future__ import annotations

import pytest

from core_fixtures import core, login, make_user  # noqa: F401
from test_jobs_lifecycle import URL, sources, worker  # noqa: F401


@pytest.fixture()
def rule(core, monkeypatch):
    monkeypatch.setattr(core, "finished_minute_multiplier", 3)
    return core


def _audit_ok(db, user_id):
    from saas.billing import ledger

    db.expire_all()
    audit = ledger.audit(db, user_id)
    assert audit["ledger_sum"] == audit["balance"], audit
    assert audit["free_minutes_sum"] == audit["free_minutes"] and audit["free_shorts_sum"] == audit["free_shorts"]
    return audit


def _holds(db, job_id):
    from saas.models.billing import CreditEntry

    db.expire_all()
    return [e for e in db.query(CreditEntry).filter(CreditEntry.job_id == job_id).order_by(CreditEntry.created_at)]


def test_charge_arithmetic(rule):
    from saas.jobs import service

    assert service.charge_for(23 * 60, 3 * 25) == (23, "source")  # the owner's 3-clip shape: source wins
    assert service.charge_for(30 * 60, 8 * 30) == (30, "source")  # 8 x 30 s from 30 min: max(30, 12)
    assert service.charge_for(5 * 60, 10 * 60) == (30, "finished")  # 10 minutes of clips from a 5-minute source
    assert service.charge_for(61, 61) == (6, "finished")  # ceil(61 s) = 2 source; 3 x ceil(61 s) = 6
    q = service.job_quote(300, clips=3, max_clip_seconds=60)
    assert (q["credits"], q["basis"], q["credits_source"]) == (5, "source", 5)  # starts at the video's length
    assert (q["credits_max"], q["basis_max"], q["clips_max"]) == (9, "finished", 3)  # 3 x 60 s at most
    auto = service.job_quote(300, clips="auto", max_clip_seconds=60)
    assert (auto["credits"], auto["clips_max"], auto["credits_max"]) == (5, 10, 30)  # one Short per 30 s at most
    assert service.job_quote(45, clips=3, max_clip_seconds=60)["credits"] == 3  # one Short of a short video: 3 x 1
    assert service.job_quote(1800, clips=3, max_clip_seconds=60)["basis_max"] == "source"


def test_no_cap_only_the_length_guard(rule):
    from saas.jobs import service

    assert service.clip_ceiling(600) == 20 and service.clip_ceiling(10) == 1 and service.clip_ceiling(240 * 60) == 480
    assert service.wanted_clips(500, 600) == 20 and service.wanted_clips(7, 600) == 7
    assert service.wanted_clips("auto", 600) == 20
    assert service.parse_options({"clips": 400}).clips == 400  # any number: the guard applies per video
    assert service.parse_options({"clips": "auto"}).clips == "auto"


def test_rule_off_is_source_minutes(core):
    from saas.jobs import service

    assert service.charge_for(300, 600) == (5, "source")


def test_estimate_shows_the_price_range(client, rule, saas_db, sources):
    make_user(saas_db, "est-rule@example.com", plan="pro", credits=100)
    h = login(client, "est-rule@example.com")
    sources["meta"]["duration_s"] = 300.0
    r = client.post("/api/jobs/estimate", json={"url": URL, "clips": 10, "max_clip_seconds": 60}, headers=h).json()
    assert (r["credits"], r["basis"], r["credits_source"]) == (5, "source", 5)
    assert (r["credits_max"], r["basis_max"], r["clips_max"], r["covers"]) == (30, "finished", 10, 10)
    r = client.post("/api/jobs/estimate", json={"url": URL, "clips": "auto", "max_clip_seconds": 60}, headers=h).json()
    assert r["ok"] and r["clips"] == "auto" and (r["credits"], r["clips_max"], r["credits_max"]) == (5, 10, 30)
    r = client.post("/api/jobs/estimate", json={"url": URL, "clips": 2, "max_clip_seconds": 30}, headers=h).json()
    assert (r["credits"], r["credits_max"], r["basis"]) == (5, 5, "source")
    sources["meta"]["duration_s"] = 1800.0
    r = client.post("/api/jobs/estimate", json={"url": URL}, headers=h).json()
    assert (r["credits"], r["basis"]) == (30, "source")
    bad = client.post("/api/jobs/estimate", json={"url": URL, "clips": 0}, headers=h)
    assert bad.status_code in (400, 422)


def test_reserve_the_first_short_then_hold_each_further_one(client, rule, saas_db, sources):
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine

    u = make_user(saas_db, "settle-rule@example.com", plan="pro", credits=100)
    h = login(client, "settle-rule@example.com")
    sources["meta"]["duration_s"] = 300.0  # 5 source minutes
    r = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 4, "max_clip_seconds": 60}}, headers=h)
    job = r.json()
    assert job["credits_reserved"] == 5 and job["charge_basis"] == "source"  # what it needs to start
    assert ledger.balance(saas_db, u.id) == 95
    # MockEngine renders clips of 30, 31, 32, 33 s. Before each, the hold covers it at its longest (60 s):
    # clip 2: 3 x ceil(90 s) = 6; clip 3: 3 x ceil(121 s) = 9; clip 4: 3 x ceil(153 s) = 9.
    worker(MockEngine()).run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert len(body["clips"]) == 4 and body["notes"] == []
    assert body["credits_charged"] == 9 and body["charge_basis"] == "finished"  # 126 s finished: 3 x 3
    holds = [-e.amount for e in _holds(saas_db, job["id"]) if e.kind == "reserve"]
    assert holds == [5, 1, 3]
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 91
    _audit_ok(saas_db, u.id)


def test_long_source_settles_on_source_minutes(client, rule, saas_db, sources):
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine

    u = make_user(saas_db, "long-rule@example.com", plan="pro", credits=100)
    h = login(client, "long-rule@example.com")
    sources["meta"]["duration_s"] = 23 * 60.0
    job = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 3}}, headers=h).json()
    assert job["credits_reserved"] == 23 and job["charge_basis"] == "source"
    worker(MockEngine()).run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["credits_charged"] == 23 and body["charge_basis"] == "source"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 77
    assert len(_holds(saas_db, job["id"])) == 2  # the reserve and the settlement: no top-up was needed


def test_as_many_as_possible_takes_every_strong_moment(client, rule, saas_db, sources):
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine

    u = make_user(saas_db, "auto-rule@example.com", plan="pro", credits=100)
    h = login(client, "auto-rule@example.com")
    sources["meta"]["duration_s"] = 600.0
    job = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": "auto"}}, headers=h).json()
    assert job["options"]["clips"] == "auto" and job["credits_reserved"] == 10
    eng = MockEngine(moments=7)
    worker(eng).run_one()
    assert eng.calls[0]["options"]["clips"] == "auto"
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "done" and len(body["clips"]) == 7
    assert body["notes"][0] == "This video had 7 strong moments."
    # 30 + 31 + ... + 36 = 231 s finished: 3 x ceil(3.85) = 12 > 10 source minutes
    assert body["credits_charged"] == 12 and body["charge_basis"] == "finished"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 88
    _audit_ok(saas_db, u.id)


def test_a_number_above_what_the_video_holds_gets_what_it_holds(client, rule, saas_db, sources):
    from saas.jobs.engine import MockEngine

    make_user(saas_db, "many-rule@example.com", plan="pro", credits=100)
    h = login(client, "many-rule@example.com")
    sources["meta"]["duration_s"] = 150.0  # the guard: at most 5 Shorts from 2.5 minutes
    job = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 50}}, headers=h).json()
    assert job["options"]["clips"] == 50  # what was asked is kept on the job
    eng = MockEngine()
    worker(eng).run_one()
    assert eng.calls[0]["options"]["clips"] == 5
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert len(body["clips"]) == 5 and body["notes"][0] == "This video had 5 strong moments."


def test_balance_running_out_mid_job_keeps_the_paid_shorts(client, rule, saas_db, sources):
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine

    u = make_user(saas_db, "short-rule@example.com", plan="pro", credits=6)
    h = login(client, "short-rule@example.com")
    sources["meta"]["duration_s"] = 300.0
    est = client.post("/api/jobs/estimate", json={"url": URL, "clips": 4}, headers=h).json()
    assert est["ok"] and est["covers"] == 2  # 6 credits pay for two Shorts of up to 60 s from 5 minutes
    job = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 4}}, headers=h).json()
    assert job["credits_reserved"] == 5
    eng = MockEngine()
    worker(eng).run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "done" and len(body["clips"]) == 2  # clip 3 would need 9 held; 6 is all there is
    assert body["notes"][0] == "Your balance covered 2 Shorts, so the job stopped there."
    assert body["credits_charged"] == 6  # 30 + 31 s: 3 x ceil(61 s) = 6
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    _audit_ok(saas_db, u.id)


def test_an_engine_that_cannot_ask_keeps_only_what_the_balance_pays_for(client, rule, saas_db, sources):
    """A render elsewhere (or any engine ignoring allow_clip) can return more than the hold covers: the job tops the
    hold up as far as the balance goes, keeps those Shorts in order, and deletes the rest."""
    from saas.billing import ledger
    from saas.jobs import storage
    from saas.jobs.engine import MockEngine

    class Deaf(MockEngine):
        def run(self, **kw):
            kw["allow_clip"] = None
            return super().run(**kw)

    u = make_user(saas_db, "deaf-rule@example.com", plan="pro", credits=6)
    h = login(client, "deaf-rule@example.com")
    sources["meta"]["duration_s"] = 300.0
    job = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 4}}, headers=h).json()
    worker(Deaf()).run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    # 4 clips (126 s) would cost 9; 3 clips (93 s) cost 6, which the 1 credit left tops up to.
    assert body["status"] == "done" and len(body["clips"]) == 3 and body["credits_charged"] == 6
    assert body["notes"][0] == "Your balance covered 3 Shorts, so the job stopped there."
    out = storage.job_dir(u.id, job["id"]) / "out"
    assert not (out / "clip_04.mp4").exists() and (out / "clip_03.mp4").exists()
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    _audit_ok(saas_db, u.id)


def test_an_ending_a_moment_past_the_limit_is_on_us(rule, saas_db, core):
    """fit keeps a Short whose sting ran a second past the hold instead of dropping it."""
    from saas.billing import ledger
    from saas.jobs import budget

    u = make_user(saas_db, "sting-rule@example.com", credits=6)
    ledger.reserve(saas_db, u.id, "job_sting", 6)
    saas_db.commit()
    kept, charge, _ = budget.fit(saas_db, "job_sting", [60.0, 61.0], 300.0, free=False)  # 121 s: 9 > 6 held
    assert (kept, charge) == (2, 6)


def test_free_tier_uses_the_same_rule(client, rule, saas_db, sources):
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine

    u = make_user(saas_db, "free-rule@example.com")
    ledger.grant_free(saas_db, u.id, 10, 10, idempotency_key="free-rule")
    saas_db.commit()
    h = login(client, "free-rule@example.com")
    sources["meta"]["duration_s"] = 120.0
    # 5 asked, 4 at most from 2 minutes; at their longest they would need 12 free minutes, there are 10. The free tier
    # still funds it (nothing else could) and the job makes what the minutes cover.
    job = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 5, "max_clip_seconds": 60}},
                      headers=h).json()
    assert job["funding"] == "free" and job["credits_reserved"] == 3 and job["shorts_reserved"] == 1
    worker(MockEngine()).run_one()  # 30 + 31 + 32 + 33 = 126 s finished: 3 x ceil(2.1) = 9
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert len(body["clips"]) == 4 and body["credits_charged"] == 9 and body["shorts_charged"] == 4
    assert body["notes"][0] == "This video had 4 strong moments."
    saas_db.expire_all()
    assert ledger.free_balance(saas_db, u.id) == (1, 6)
    _audit_ok(saas_db, u.id)
    r = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 1}}, headers=h)
    assert r.status_code == 402  # one Short from 2 minutes needs 3; 1 free minute is left


def test_the_free_tier_stops_at_its_last_short(client, rule, saas_db, sources):
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine

    u = make_user(saas_db, "free-stop@example.com")
    ledger.grant_free(saas_db, u.id, 10, 2, idempotency_key="free-stop")
    saas_db.commit()
    h = login(client, "free-stop@example.com")
    sources["meta"]["duration_s"] = 300.0
    est = client.post("/api/jobs/estimate", json={"url": URL, "clips": "auto"}, headers=h).json()
    assert est["ok"] and est["funding"] == "free" and est["covers"] == 2
    job = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": "auto"}}, headers=h).json()
    assert job["funding"] == "free"
    worker(MockEngine(moments=5)).run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert len(body["clips"]) == 2 and body["shorts_charged"] == 2 and body["credits_charged"] == 6
    assert body["notes"][0] == "Your free tier covered 2 Shorts, so the job stopped there."
    saas_db.expire_all()
    assert ledger.free_balance(saas_db, u.id) == (4, 0) and ledger.balance(saas_db, u.id) == 0
    _audit_ok(saas_db, u.id)


def test_a_paying_customer_with_free_shorts_left_is_never_held_back_by_them(client, rule, saas_db, sources):
    """Free meters fund a job only when they cover all of it; otherwise paid credits do, so the job is not cut short."""
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine

    u = make_user(saas_db, "mixed-rule@example.com", plan="pro", credits=100)
    ledger.grant_free(saas_db, u.id, 10, 2, idempotency_key="mixed-rule")
    saas_db.commit()
    h = login(client, "mixed-rule@example.com")
    sources["meta"]["duration_s"] = 300.0
    job = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 4}}, headers=h).json()
    assert job["funding"] == "credits"
    worker(MockEngine()).run_one()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert len(body["clips"]) == 4 and body["credits_charged"] == 9
    saas_db.expire_all()
    assert ledger.free_balance(saas_db, u.id) == (10, 2) and ledger.balance(saas_db, u.id) == 91


@pytest.mark.parametrize("ending", ["fail", "cancel"])
def test_a_job_that_does_not_finish_returns_every_hold(client, rule, saas_db, sources, ending):
    from saas.billing import ledger
    from saas.jobs.engine import EngineError, JobCanceled, MockEngine

    class Midway(MockEngine):
        """Asks for three Shorts (so the hold grows), then fails or is canceled before saving any."""

        def run(self, *, allow_clip=None, on_stage=None, **kw):
            for index, finished in ((1, 0.0), (2, 60.0), (3, 120.0)):
                assert allow_clip(index, finished)
            if ending == "cancel":
                raise JobCanceled()
            raise EngineError("render_failed", "Rendering failed on our side.")

    u = make_user(saas_db, f"{ending}-rule@example.com", plan="pro", credits=100)
    h = login(client, f"{ending}-rule@example.com")
    sources["meta"]["duration_s"] = 300.0
    job = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": "auto"}}, headers=h).json()
    worker(Midway()).run_one()
    saas_db.expire_all()
    assert [-e.amount for e in _holds(saas_db, job["id"]) if e.kind == "reserve"] == [5, 1, 3]  # 5, then 6, then 9
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == ("canceled" if ending == "cancel" else "failed") and body["credits_charged"] == 0
    assert ledger.balance(saas_db, u.id) == 100
    _audit_ok(saas_db, u.id)


def test_a_requeued_job_never_holds_twice(rule, saas_db, core):
    """A second attempt after a lost worker asks for the same Shorts again: the hold only ever grows to cover them."""
    from saas.billing import ledger
    from saas.db import SessionLocal
    from saas.jobs import budget

    u = make_user(saas_db, "again-rule@example.com", credits=50)
    ledger.reserve(saas_db, u.id, "job_again", 5)
    saas_db.commit()
    for _attempt in (1, 2):
        gate = budget.ClipGate(SessionLocal, "job_again", source_s=300, max_clip_seconds=60, free=False)
        assert gate(1, 0.0) and gate(2, 30.0) and gate(3, 61.0)
    saas_db.expire_all()
    assert ledger.held(saas_db, "job_again")["minutes"] == 9 and ledger.balance(saas_db, u.id) == 41
    ledger.settle(saas_db, "job_again", 9)
    saas_db.commit()
    gate = budget.ClipGate(SessionLocal, "job_again", source_s=300, max_clip_seconds=60, free=False)
    assert gate(4, 93.0) is False  # finalised: a late worker's top-up is refused, nothing is left held
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 41
    _audit_ok(saas_db, u.id)


def test_the_gate_stops_new_shorts_near_the_time_limit(rule, saas_db, core):
    from saas.billing import ledger
    from saas.db import SessionLocal
    from saas.jobs import budget

    u = make_user(saas_db, "time-rule@example.com", credits=50)
    ledger.reserve(saas_db, u.id, "job_time", 5)
    saas_db.commit()
    gate = budget.ClipGate(SessionLocal, "job_time", source_s=300, max_clip_seconds=60, free=False,
                           started=0.0, limit_s=1.0, margin_s=0.5)  # long past the limit already
    assert gate(1, 0.0) is True  # the first Short always gets its chance
    assert gate(2, 30.0) is False and gate.stopped == "time"
    assert budget.shortfall_note(asked="auto", found=4, made=1, stopped="time") == (
        "The job stopped at 1 Short to finish inside its time limit.")


def test_the_shortfall_notes_are_plain():
    from saas.jobs import budget

    assert budget.shortfall_note(asked=3, found=1, made=1, stopped=None) == "This video had 1 strong moment."
    assert budget.shortfall_note(asked=3, found=3, made=3, stopped=None) is None
    assert budget.shortfall_note(asked="auto", found=9, made=9, stopped=None) == "This video had 9 strong moments."
    assert budget.shortfall_note(asked=5, found=5, made=1, stopped="balance") == (
        "Your balance covered 1 Short, so the job stopped there.")
