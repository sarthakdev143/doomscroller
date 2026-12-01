"""Capacity-paced auto-invites (saas/waitlist/auto_invite.py): the gates, the caps, never twice, the three modes, and
the admin card. Nothing reaches the network."""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

ADMIN = SimpleNamespace(id="usr_admin", email="owner@example.com", role="admin", status="active")
CSRF = "c" * 32


@pytest.fixture()
def ai(monkeypatch, saas_db):
    """Default settings for every test: off, caps 20/5, hold at 3 jobs and 3 AI failures."""
    from saas.auth import mailer
    from saas.waitlist import auto_invite

    for k, v in {"mode": "off", "daily_cap": 20, "per_run": 5, "max_queue": 3, "max_ai_failures": 3}.items():
        monkeypatch.setattr(auto_invite.auto_settings, k, v)
    monkeypatch.setattr(mailer, "_SYNC_FOR_TESTS", True)
    mailer.outbox.clear()
    return auto_invite


def add_people(db, n, start=1):
    from saas.common import utcnow
    from saas.models.waitlist import WaitlistEntry

    out = []
    for seq in range(start, start + n):
        e = WaitlistEntry(email=f"person{seq}@example.com", email_canonical=f"person{seq}@example.com",
                          status="confirmed", seq=seq, rank_key=seq, referral_code=f"CODE{seq:04d}",
                          confirmed_at=utcnow())
        db.add(e)
        out.append(e)
    db.commit()
    return out


def add_jobs(db, n, status="queued", **kw):
    from saas.models.core import User
    from saas.models.jobs import Job

    user = db.query(User).filter_by(email="jobs@example.com").one_or_none()
    if user is None:
        user = User(email="jobs@example.com", email_canonical="jobs@example.com", referral_code="JOBSREF1")
        db.add(user)
        db.flush()
    for _ in range(n):
        db.add(Job(user_id=user.id, status=status, stage=status, source_kind="url", source_url="https://x.test/v", **kw))
    db.commit()


def statuses(db):
    from saas.models.waitlist import WaitlistEntry

    db.expire_all()
    return {e.email: e.status for e in db.query(WaitlistEntry).order_by(WaitlistEntry.seq)}


def invited(db):
    return [e for e, s in statuses(db).items() if s == "invited"]


# ---- modes --------------------------------------------------------------------------------------------------------
def test_off_by_default_does_nothing(ai, saas_db):
    add_people(saas_db, 3)
    out = ai.run_once()
    assert out == {"mode": "off", "skipped": "off"}
    assert invited(saas_db) == []
    from saas.models.waitlist import AutoInviteRun

    assert saas_db.query(AutoInviteRun).count() == 0


def test_dry_run_records_who_it_would_invite_and_invites_nobody(ai, saas_db):
    from saas.models.waitlist import AutoInviteRun, InviteBatch

    add_people(saas_db, 7)
    out = ai.run_once(mode="dry_run")
    assert out["decision"] == "would_invite" and out["count"] == 5
    assert out["picked"] == [f"person{i}@example.com" for i in range(1, 6)]
    assert invited(saas_db) == [] and saas_db.query(InviteBatch).count() == 0
    run = saas_db.query(AutoInviteRun).one()
    assert run.mode == "dry_run" and [p["email"] for p in run.picked] == out["picked"]


def test_on_invites_the_next_in_line_through_the_normal_invite(ai, saas_db):
    from saas.models.waitlist import InviteBatch, WaitlistEntry

    add_people(saas_db, 7)
    out = ai.run_once(mode="on")
    assert out["decision"] == "invited" and out["count"] == 5
    assert invited(saas_db) == [f"person{i}@example.com" for i in range(1, 6)]
    e = saas_db.query(WaitlistEntry).filter_by(email="person1@example.com").one()
    assert e.invite_code and e.invite_expires_at and e.invited_at
    batch = saas_db.get(InviteBatch, out["batch"])
    assert batch.created_by == ai.ACTOR and batch.invited == 5


def test_line_order_is_place_in_line_and_flagged_or_invalid_are_skipped(ai, saas_db):
    from saas.models.waitlist import WaitlistEntry

    people = add_people(saas_db, 6)
    people[3].rank_key = -10  # moved up by referrals
    people[0].flagged = True
    people[1].email = "not-an-email"
    people[2].email = "x@mailinator.com"
    saas_db.commit()
    out = ai.run_once(mode="on")
    assert out["picked"] == ["person4@example.com", "person5@example.com", "person6@example.com"]
    assert out["signals"]["skipped_invalid"] == 2
    db_flagged = saas_db.query(WaitlistEntry).filter_by(seq=1).one()
    assert db_flagged.status == "confirmed" and db_flagged.invite_code is None


# ---- gates --------------------------------------------------------------------------------------------------------
def test_render_queue_at_the_limit_holds(ai, saas_db):
    add_people(saas_db, 3)
    add_jobs(saas_db, 2, "queued")
    add_jobs(saas_db, 1, "rendering")
    add_jobs(saas_db, 5, "done")  # finished jobs do not count
    out = ai.run_once(mode="on")
    assert out["decision"] == "held" and "render queue 3 (limit 3)" in out["reason"]
    assert invited(saas_db) == []
    from saas.models.jobs import Job

    saas_db.query(Job).filter(Job.status == "rendering").update({"status": "done"})
    saas_db.commit()
    assert ai.run_once(mode="on")["decision"] == "invited"


def test_failed_ai_calls_in_the_last_hour_hold(ai, saas_db):
    from saas.common import utcnow

    add_people(saas_db, 3)
    meter = {"llm": {"anthropic:haiku": {"calls": 4, "failed": 2}, "openai:x": {"calls": 1, "failed": 1}}}
    add_jobs(saas_db, 1, "done", meter=meter, finished_at=utcnow() - timedelta(minutes=20))
    out = ai.run_once(mode="dry_run")
    assert out["decision"] == "held" and "3 failed AI calls" in out["reason"]
    assert out["signals"]["ai_failures"] == 3


def test_old_ai_failures_do_not_hold(ai, saas_db):
    from saas.common import utcnow

    add_people(saas_db, 1)
    add_jobs(saas_db, 1, "failed", meter={"llm": {"a:b": {"failed": 9}}}, finished_at=utcnow() - timedelta(hours=2))
    assert ai.run_once(mode="dry_run")["decision"] == "would_invite"


def test_an_unreadable_ai_signal_holds(ai, saas_db, monkeypatch):
    add_people(saas_db, 1)

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(ai, "recent_ai_failures", boom)
    out = ai.run_once(mode="on")
    assert out["decision"] == "held" and "AI signal unreadable" in out["reason"]
    assert invited(saas_db) == []


def test_every_ai_model_at_its_limit_holds(ai, saas_db, monkeypatch):
    from saas.jobs import engine

    add_people(saas_db, 2)
    busy = engine.MockEngine()
    busy.ai_wait_s = 578.0
    monkeypatch.setattr(engine, "get_engine", lambda: busy)
    out = ai.run_once(mode="on")
    assert out["decision"] == "held" and out["reason"] == "AI at capacity for about 10 min"
    assert invited(saas_db) == []
    busy.ai_wait_s = 0.0
    assert ai.run_once(mode="on")["decision"] == "invited"


def test_the_capacity_hook_can_be_replaced(ai, saas_db, monkeypatch):
    add_people(saas_db, 2)
    monkeypatch.setattr(ai, "ai_capacity_ok", lambda db, cfg, now=None: (False, "haiku exhausted", {"tracker": 1}))
    out = ai.run_once(mode="on")
    assert out["decision"] == "held" and out["reason"] == "haiku exhausted"


# ---- caps ---------------------------------------------------------------------------------------------------------
def test_per_run_and_daily_caps(ai, saas_db, monkeypatch):
    monkeypatch.setattr(ai.auto_settings, "daily_cap", 7)
    add_people(saas_db, 20)
    assert ai.run_once(mode="on")["count"] == 5
    assert ai.run_once(mode="on")["count"] == 2  # 7 in 24 h
    third = ai.run_once(mode="on")
    assert third["decision"] == "held" and "daily cap reached (7 of 7 in 24 h)" in third["reason"]
    assert len(invited(saas_db)) == 7


def test_daily_cap_is_a_rolling_24_hours(ai, saas_db, monkeypatch):
    from saas.models.waitlist import InviteBatch

    monkeypatch.setattr(ai.auto_settings, "daily_cap", 5)
    add_people(saas_db, 12)
    ai.run_once(mode="on")
    assert ai.run_once(mode="on")["decision"] == "held"
    for b in saas_db.query(InviteBatch):
        b.created_at = b.created_at - timedelta(hours=25)
    saas_db.commit()
    assert ai.run_once(mode="on")["count"] == 5


def test_manual_batches_do_not_use_up_the_auto_cap(ai, saas_db, monkeypatch):
    from saas.waitlist import service as wl

    monkeypatch.setattr(ai.auto_settings, "daily_cap", 5)
    add_people(saas_db, 12)
    wl.invite_batch(saas_db, 4, actor_id="usr_admin")
    assert ai.run_once(mode="on")["count"] == 5


def test_dry_run_counts_against_its_own_cap(ai, saas_db, monkeypatch):
    monkeypatch.setattr(ai.auto_settings, "daily_cap", 8)
    add_people(saas_db, 20)
    assert ai.run_once(mode="dry_run")["count"] == 5
    assert ai.run_once(mode="dry_run")["count"] == 3
    assert ai.run_once(mode="dry_run")["decision"] == "held"
    assert ai.run_once(mode="on")["count"] == 5, "real invites have their own count"


# ---- never twice --------------------------------------------------------------------------------------------------
def test_never_invites_anyone_twice(ai, saas_db, monkeypatch):
    from saas.models.waitlist import WaitlistEntry

    monkeypatch.setattr(ai.auto_settings, "daily_cap", 100)
    add_people(saas_db, 8)
    seen = []
    for _ in range(5):
        seen += ai.run_once(mode="on").get("picked") or []
    assert sorted(seen) == sorted(f"person{i}@example.com" for i in range(1, 9))
    assert len(seen) == len(set(seen))
    # Someone invited before and put back in line keeps their old code and is not picked again.
    e = saas_db.query(WaitlistEntry).filter_by(seq=1).one()
    e.status = "confirmed"
    saas_db.commit()
    assert ai.run_once(mode="on")["decision"] == "idle"


def test_a_claim_lost_to_another_inviter_is_skipped(ai, saas_db, monkeypatch):
    """Between picking and claiming, a manual invite takes person 2: the run invites the rest, never person 2 again."""
    from saas.waitlist import service as wl

    add_people(saas_db, 3)
    real = ai.next_in_line

    def racing(db, n):
        picks, skipped = real(db, n)
        from saas.db import SessionLocal
        from saas.models.waitlist import WaitlistEntry

        other = SessionLocal()
        try:
            wl.invite(other, other.query(WaitlistEntry).filter_by(seq=2).one(), send=False)
            other.commit()
        finally:
            other.close()
        return picks, skipped

    monkeypatch.setattr(ai, "next_in_line", racing)
    out = ai.run_once(mode="on")
    assert out["picked"] == ["person1@example.com", "person3@example.com"]
    from saas.models.waitlist import WaitlistEntry

    saas_db.expire_all()
    assert saas_db.query(WaitlistEntry).filter_by(seq=2).one().invite_sends == 0  # invited once, by the other


def test_one_run_at_a_time(ai, saas_db):
    assert ai._run_lock.acquire(blocking=False)
    try:
        assert ai.run_once(mode="on") == {"skipped": "already running"}
    finally:
        ai._run_lock.release()


# ---- settings and the admin card ------------------------------------------------------------------------------------
def test_env_mode_and_admin_override(ai, saas_db, monkeypatch):
    monkeypatch.setattr(ai.auto_settings, "mode", "dry_run")
    assert ai.config(saas_db).mode == "dry_run"
    ai.save_config(saas_db, {"mode": "on", "daily_cap": "12", "per_run": "3"}, "usr_admin")
    cfg = ai.config(saas_db)
    assert (cfg.mode, cfg.daily_cap, cfg.per_run, cfg.max_queue) == ("on", 12, 3, 3)
    for bad in ({"mode": "always"}, {"daily_cap": "-1"}, {"per_run": "0"}, {"max_queue": "x"}):
        with pytest.raises(ValueError):
            ai.save_config(saas_db, bad, "usr_admin")


def test_env_setting_names(monkeypatch):
    from saas.waitlist.auto_invite import AutoInviteSettings

    monkeypatch.setenv("SAAS_AUTO_INVITE", "dry_run")
    monkeypatch.setenv("SAAS_AUTO_INVITE_DAILY_CAP", "9")
    s = AutoInviteSettings(_env_file=None)
    assert s.mode == "dry_run" and s.daily_cap == 9


def _admin(client):
    from saas.admin import guard

    client.app.dependency_overrides[guard.require_admin] = lambda: ADMIN
    client.cookies.set("sid", "s")
    client.cookies.set("csrf", CSRF)
    return {"Origin": "http://testserver", "X-CSRF-Token": CSRF}


def test_admin_card_toggle_and_run_are_audited(ai, client, saas_db):
    from saas.models.security import AuditLog

    add_people(saas_db, 4)
    h = _admin(client)
    page = client.get("/admin/waitlist")
    assert page.status_code == 200
    assert "Auto-invite" in page.text and "person1@example.com" in page.text and 'value="20"' in page.text
    r = client.post("/admin/api/waitlist/auto-invite", json={"mode": "dry_run", "daily_cap": "6"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["config"]["mode"] == "dry_run"
    bad = client.post("/admin/api/waitlist/auto-invite", json={"mode": "maybe"}, headers=h)
    assert bad.status_code == 400
    run = client.post("/admin/api/waitlist/auto-invite/run", headers=h)
    assert run.status_code == 200 and run.json()["decision"] == "would_invite"
    assert "Dry run: would invite 4" in run.json()["message"]
    assert invited(saas_db) == []
    actions = {a for (a,) in saas_db.query(AuditLog.action)}
    assert {"waitlist_auto_invite_settings", "waitlist_auto_invite_run"} <= actions
    assert "would invite" in client.get("/admin/waitlist").text
    no_csrf = client.post("/admin/api/waitlist/auto-invite", json={"mode": "on"}, headers={"Origin": "http://testserver"})
    assert no_csrf.status_code == 403
    assert ai.config(saas_db).mode == "dry_run"


def test_admin_routes_need_the_admin(ai, client, saas_db):
    for path, body in (("/admin/api/waitlist/auto-invite", {"mode": "on"}), ("/admin/api/waitlist/auto-invite/run", {})):
        r = client.post(path, json=body, follow_redirects=False)
        assert r.status_code in (401, 403, 303), path
    assert ai.config(saas_db).mode == "off"
