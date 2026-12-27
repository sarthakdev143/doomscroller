"""Python admin panel (parked after the edge launch pivot): access control, CSV safety, pages render."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

ADMIN = SimpleNamespace(id="usr_admin", email="owner@example.com", role="admin", status="active")
PAGES = ["/admin", "/admin/live", "/admin/api/live", "/admin/visitors", "/admin/pages", "/admin/funnel",
         "/admin/sources", "/admin/users", "/admin/security", "/admin/audit"]


@pytest.mark.parametrize("url", PAGES)
def test_denied_without_admin(client, url):
    r = client.get(url, headers={"Accept": "application/json"}, follow_redirects=False)
    assert r.status_code in (401, 403, 303)
    assert "owner@example.com" not in r.text


def test_denied_when_core_says_no_totp(client):
    from fastapi import HTTPException

    from saas.admin import guard

    def no_mfa():
        raise HTTPException(403, {"error": "mfa_required", "message": "needs 2FA"})

    client.app.dependency_overrides[guard.require_admin] = no_mfa
    assert client.get("/admin/api/live").status_code == 403
    client.app.dependency_overrides[guard.require_admin] = lambda: SimpleNamespace(id="u", role="user", status="active")
    assert client.get("/admin/api/live").status_code == 403


def test_ip_allowlist_hides_panel(client, monkeypatch):
    from saas.admin import guard
    from saas.config import settings

    client.app.dependency_overrides[guard.require_admin] = lambda: ADMIN
    monkeypatch.setattr(settings, "admin_ip_allowlist", "10.0.0.0/8")
    assert client.get("/admin/api/live").status_code == 404
    monkeypatch.setattr(settings, "admin_ip_allowlist", "203.0.113.5/33")  # a typo must not open the panel to all
    assert client.get("/admin/api/live").status_code == 404


def test_admin_mutation_needs_csrf_and_is_audited(client, saas_db):
    from sqlalchemy import select

    from saas.admin import guard
    from saas.models.security import AuditLog

    client.app.dependency_overrides[guard.require_admin] = lambda: ADMIN
    client.cookies.set("sid", "s")
    client.cookies.set("csrf", "c" * 32)
    body = {"kind": "ip", "value": "198.51.100.200", "reason": "t"}
    assert client.post("/admin/api/bans", json=body, headers={"Origin": "http://testserver"}).status_code == 403
    r = client.post("/admin/api/bans", json=body, headers={"Origin": "http://testserver", "X-CSRF-Token": "c" * 32})
    assert r.status_code == 200, r.text
    row = saas_db.execute(select(AuditLog).where(AuditLog.action == "ban_add")).scalar_one()
    assert row.actor_email == "owner@example.com" and row.target_id == "198.51.100.200"


def test_admin_forget_erases_behavioural_profile(client, monkeypatch, saas_db):
    """#79: admin forget uses the same wipe as consent withdrawal (profile, links, seen signals)."""
    from sqlalchemy import func, select

    from saas.admin import guard
    from saas.config import settings
    from saas.models.security import SeenSignal
    from saas.models.tracking import Visitor, VisitorLink
    from saas.tracking import identity

    monkeypatch.setattr(settings, "consent_mode", "notice_only")
    monkeypatch.setattr(settings, "first_party_analytics", True)
    client.app.dependency_overrides[guard.require_admin] = lambda: ADMIN
    client.cookies.set("sid", "s")
    client.cookies.set("csrf", "c" * 32)
    h = {"Origin": "http://testserver", "X-CSRF-Token": "c" * 32,
         "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"}
    now = time.time() * 1000
    r = client.post("/api/t", headers=h, json={
        "v": 1, "pv": "p_" + "a" * 24, "now": now, "url": "/pricing", "fp": "ef" * 16, "sig": {"sw": 1440},
        "e": [{"t": "pageview"}, {"t": "dwell", "n": "pricing", "v": 70000},
              {"t": "click", "n": "cta-join", "x": 0.4, "y": 0.2}, {"t": "scroll", "v": 90}]})
    assert r.status_code == 202 and r.json()["stored"] == 3
    v = saas_db.execute(select(Visitor)).scalar_one()
    assert identity.link(saas_db, v.id, user_id="usr_1") is True
    saas_db.commit()
    vid = v.id
    assert saas_db.execute(select(func.count()).select_from(SeenSignal)).scalar_one() >= 2

    r = client.post(f"/admin/api/visitors/{vid}/forget", headers=h)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] is True and out["links"] == 1 and out["seen_signals"] >= 2
    saas_db.expire_all()
    v = saas_db.get(Visitor, vid)
    assert v.fingerprint is None and v.client is None and v.stats == {}
    assert v.lead_score == 0 and v.lead_label is None and v.lead_reasons is None
    assert v.interests is None and v.risk_flags is None and v.user_id is None
    for model in (VisitorLink, SeenSignal):
        assert saas_db.execute(select(func.count()).select_from(model)).scalar_one() == 0


def test_credit_adjustment_surfaces_the_clamped_shortfall(client, saas_db):
    from saas.admin import guard
    from saas.admin import core_adapter
    from core_fixtures import make_user

    u = make_user(saas_db, "clamp@example.com", credits=10)
    client.app.dependency_overrides[guard.require_admin] = lambda: ADMIN
    client.cookies.set("sid", "s")
    client.cookies.set("csrf", "c" * 32)
    h = {"Origin": "http://testserver", "X-CSRF-Token": "c" * 32}
    r = client.post(f"/admin/api/users/{u.id}/credits", json={"amount": -9999, "note": "fix"}, headers=h)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] is True and out["balance"] == 0
    assert out["requested"] == -9999 and out["applied"] == -10 and out["shortfall"] == 9989
    assert out["clamped"] is True and "message" in out and "9989" in out["message"]
    saas_db.expire_all()
    assert (core_adapter.balance(saas_db, u.id)) == 0
    r2 = client.post(f"/admin/api/users/{u.id}/credits", json={"amount": 25, "note": "top up"}, headers=h)
    out2 = r2.json()
    assert out2["clamped"] is False and out2["shortfall"] == 0 and out2["applied"] == 25
    assert "message" not in out2


def test_admin_user_page_marks_a_mismatched_payment(client, saas_db):
    from saas.admin import guard
    from core_fixtures import make_user
    from saas.models.billing import Payment

    u = make_user(saas_db, "mm@example.com")
    saas_db.add(Payment(user_id=u.id, provider="razorpay", kind="pack", item_slug="pack-60", currency="USD",
                        amount_minor=900, credits=60, status="pending", provider_order_id="plink_mm",
                        meta={"mismatch": {"expected": [900, "USD"], "got": [9000, "USD"], "ref": "pay_mm"}}))
    saas_db.commit()
    client.app.dependency_overrides[guard.require_admin] = lambda: ADMIN
    r = client.get(f"/admin/users/{u.id}")
    assert r.status_code == 200
    assert "amount mismatch" in r.text
    assert "9000" in r.text and "pay_mm" in r.text


@pytest.mark.parametrize("raw,expected", [("=HYPERLINK(\"x\")", "'=HYPERLINK(\"x\")"), ("+1", "'+1"), ("-2+3", "'-2+3"),
                                          ("@SUM(A1)", "'@SUM(A1)"), ("\t=1", "'\t=1"), ("ok@x.com", "ok@x.com"),
                                          (-5, "-5"), ("a\x00b", "ab")])
def test_csv_cells_are_formula_safe(raw, expected):
    from saas.admin.csvutil import safe_cell

    assert safe_cell(raw) == expected


def test_all_pages_render_with_data(client, monkeypatch, saas_db):
    from saas.admin import guard
    from saas.config import settings
    from saas.models.tracking import Visitor

    monkeypatch.setattr(settings, "consent_mode", "notice_only")
    monkeypatch.setattr(settings, "first_party_analytics", True)  # the visitor screens exist only with it on
    client.app.dependency_overrides[guard.require_admin] = lambda: ADMIN
    h = {"Origin": "http://testserver", "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"}
    now = time.time() * 1000
    client.get("/api/t/config")
    client.post("/api/t", headers=h, json={
        "v": 1, "pv": "p_" + "a" * 24, "now": now, "url": "/pricing?utm_source=hn",
        "layout": [{"n": "hero", "t": 0, "h": 0.3}],
        "e": [{"t": "pageview"}, {"t": "dwell", "n": "pricing", "v": 40000},
              {"t": "click", "n": "cta-join", "x": 0.4, "y": 0.2}, {"t": "imp", "n": "cta-join"}]})
    vid = saas_db.query(Visitor).first().id
    for url in PAGES + [f"/admin/visitors/{vid}", "/admin/pages/view?path=/pricing"]:
        r = client.get(url)
        assert r.status_code == 200, (url, r.text[:500])


ANALYTICS_PAGES = ["/admin/live", "/admin/api/live", "/admin/visitors", "/admin/visitors/v_x", "/admin/pages",
                   "/admin/pages/view?path=/", "/admin/funnel", "/admin/sources", "/admin/replay/p_x",
                   "/admin/api/replay/p_x"]


def test_analytics_screens_are_gone_while_first_party_analytics_are_off(client):
    """The owner's default: no tracker, so its screens leave the nav and answer 404; the rest still works."""
    from saas.admin import guard

    client.app.dependency_overrides[guard.require_admin] = lambda: ADMIN
    for url in ANALYTICS_PAGES:
        assert client.get(url).status_code == 404, url
    html = client.get("/admin").text
    for gone in ('href="/admin/live"', 'href="/admin/visitors"', 'href="/admin/pages"', 'href="/admin/funnel"',
                 'href="/admin/sources"', "On the site now"):
        assert gone not in html, gone
    for kept in ('href="/admin/users"', 'href="/admin/security"', 'href="/admin/audit"'):
        assert kept in html, kept
    for url in ("/admin/users", "/admin/security", "/admin/audit"):
        assert client.get(url).status_code == 200, url


def _as_admin(client):
    from saas.admin import guard

    client.app.dependency_overrides[guard.require_admin] = lambda: ADMIN
    client.cookies.set("sid", "s")
    client.cookies.set("csrf", "c" * 32)
    return {"Origin": "http://testserver", "X-CSRF-Token": "c" * 32}


# ---- cycle 3 lows (#67-#72) -------------------------------------------------------------------------------------
@pytest.mark.parametrize("hours", ["inf", "1e20", "-5", "0", "nan"])
def test_ban_hours_must_be_a_sane_positive_number(client, saas_db, hours):
    """#67: bad hours answer 400, never 500 or a ban with a past expiry."""
    from saas.models.security import Ban

    h = _as_admin(client)
    r = client.post("/admin/api/bans", data={"kind": "ip", "value": "203.0.113.10", "reason": "t", "hours": hours},
                    headers=h)
    assert r.status_code == 400 and r.json()["error"] == "invalid_ban", (hours, r.text)
    assert saas_db.query(Ban).count() == 0
    r = client.post("/admin/api/bans", data={"kind": "ip", "value": "203.0.113.10", "reason": "t", "hours": "24"},
                    headers=h)
    assert r.status_code == 200 and r.json()["kind"] == "ip"


def test_expired_bans_are_not_listed_as_active(client, saas_db):
    """#67: an expired ban is enforcement-dead and must not be shown as active in the API or security page."""
    from datetime import timedelta

    from saas.common import utcnow
    from saas.models.security import Ban

    _as_admin(client)
    saas_db.add(Ban(kind="ip", value="203.0.113.77", reason="old", active=True,
                    expires_at=utcnow() - timedelta(hours=1)))
    saas_db.add(Ban(kind="ip", value="203.0.113.78", reason="live", active=True,
                    expires_at=utcnow() + timedelta(hours=1)))
    saas_db.add(Ban(kind="ip", value="203.0.113.79", reason="forever", active=True))
    saas_db.commit()
    got = [b["value"] for b in client.get("/admin/api/bans").json()["bans"]]
    assert "203.0.113.77" not in got and {"203.0.113.78", "203.0.113.79"} <= set(got)
    page = client.get("/admin/security").text
    assert "203.0.113.77" not in page and "203.0.113.78" in page


def test_replay_events_api_is_audited_and_checks_the_recording(client, monkeypatch, saas_db):
    """#68: fetching the recording data is audited like the replay page and checks the PageView first."""
    import gzip
    import json

    from saas.config import settings
    from saas.models.security import AuditLog
    from saas.models.tracking import PageView, ReplayChunk

    monkeypatch.setattr(settings, "consent_mode", "notice_only")
    monkeypatch.setattr(settings, "first_party_analytics", True)
    _as_admin(client)
    chunk = gzip.compress(json.dumps([{"type": 3, "timestamp": 1000, "data": {}}]).encode())
    for pid, has in (("pv_ok", True), ("pv_noreplay", False)):
        saas_db.add(PageView(id=pid, visitor_id="v_test", session_id="ts_test", path="/pricing", has_replay=has))
        saas_db.add(ReplayChunk(visitor_id="v_test", session_id="ts_test", page_id=pid, seq=0, data=chunk))
    saas_db.commit()
    r = client.get("/admin/api/replay/pv_ok")
    assert r.status_code == 200 and r.json()[0]["timestamp"] == 1000
    row = saas_db.query(AuditLog).filter_by(action="replay_view").one()
    assert row.target_id == "pv_ok" and row.target_kind == "pageview" and row.detail["path"] == "/pricing"
    assert client.get("/admin/api/replay/pv_noreplay").status_code == 404
    assert client.get("/admin/api/replay/pv_missing").status_code == 404
    assert saas_db.query(AuditLog).filter_by(action="replay_view").count() == 1


def test_billing_hold_needs_an_explicit_boolean(client, saas_db):
    """#69: a missing or garbage hold value is refused instead of silently clearing the hold."""
    from core_fixtures import make_user
    from saas.models.core import User

    u = make_user(saas_db, "held@example.com", credits=5)
    u.billing_hold = True
    saas_db.commit()
    h = _as_admin(client)
    for body in ({}, {"hold": "banana"}, {"hold": ""}, {"hold": None}):
        r = client.post(f"/admin/api/users/{u.id}/billing-hold", json=body, headers=h)
        assert r.status_code == 400 and r.json()["error"] == "invalid_hold", body
        saas_db.expire_all()
        assert saas_db.get(User, u.id).billing_hold is True
    for raw, held in ((False, False), (True, True), ("false", False), ("yes", True), (0, False), ("ON", True)):
        r = client.post(f"/admin/api/users/{u.id}/billing-hold", json={"hold": raw}, headers=h)
        assert r.status_code == 200 and r.json()["billing_hold"] is held, raw
        saas_db.expire_all()
        assert saas_db.get(User, u.id).billing_hold is held


def test_credit_amount_is_not_coerced_and_replays_are_not_audited(client, saas_db):
    """#70: only whole-number amounts are accepted, and an idempotent replay writes no second audit row."""
    from core_fixtures import make_user
    from saas.admin import core_adapter
    from saas.models.security import AuditLog

    u = make_user(saas_db, "credits@example.com", credits=10)
    h = _as_admin(client)
    for bad in (10.9, True, False, "10.5", "abc", None):
        r = client.post(f"/admin/api/users/{u.id}/credits", json={"amount": bad, "note": "x"}, headers=h)
        assert r.status_code == 400 and r.json()["error"] == "invalid_amount", bad
    saas_db.expire_all()
    assert core_adapter.balance(saas_db, u.id) == 10
    r = client.post(f"/admin/api/users/{u.id}/credits", json={"amount": "10", "note": "form"}, headers=h)
    assert r.status_code == 200 and r.json()["applied"] == 10
    r = client.post(f"/admin/api/users/{u.id}/credits", json={"amount": 5.0, "note": "float"}, headers=h)
    assert r.status_code == 200 and r.json()["applied"] == 5
    key = "fixed-key-1"
    r = client.post(f"/admin/api/users/{u.id}/credits",
                    json={"amount": 25, "note": "top", "idempotency_key": key}, headers=h)
    assert r.status_code == 200 and r.json()["applied"] == 25
    audits = lambda: saas_db.query(AuditLog).filter_by(action="user_credits", target_id=u.id).count()  # noqa: E731
    assert audits() == 3
    r2 = client.post(f"/admin/api/users/{u.id}/credits",
                     json={"amount": 25, "note": "top", "idempotency_key": key}, headers=h)
    assert r2.status_code == 200 and r2.json()["applied"] == 25 and r2.json()["requested"] == 25
    r3 = client.post(f"/admin/api/users/{u.id}/credits",
                     json={"amount": 50, "note": "top", "idempotency_key": key}, headers=h)
    assert r3.status_code == 200 and r3.json()["requested"] == 50 and r3.json()["applied"] == 25
    saas_db.expire_all()
    assert core_adapter.balance(saas_db, u.id) == 50
    assert audits() == 3


def test_admin_notes_require_an_existing_visible_subject(client, saas_db):
    """#71: notes on nonexistent users/visitors 404; ip/fingerprint notes have no page so they 400."""
    from core_fixtures import make_user
    from saas.models.security import AdminNote, AuditLog
    from saas.models.tracking import Visitor

    u = make_user(saas_db, "noted@example.com")
    v = Visitor(id="v_noted")
    saas_db.add(v)
    saas_db.commit()
    h = _as_admin(client)
    for kind, sid, status in (("user", "usr_nope", 404), ("visitor", "v_nope", 404),
                              ("ip", "1.2.3.4", 400), ("fingerprint", "abc", 400)):
        r = client.post("/admin/api/notes", json={"subject_kind": kind, "subject_id": sid, "body": "hello"},
                        headers=h)
        assert r.status_code == status, (kind, r.text)
    assert saas_db.query(AdminNote).count() == 0 and saas_db.query(AuditLog).count() == 0
    r = client.post("/admin/api/notes", json={"subject_kind": "user", "subject_id": u.id, "body": "real"},
                    headers=h)
    assert r.status_code == 200 and "real" in client.get(f"/admin/users/{u.id}").text
    r = client.post("/admin/api/notes", json={"subject_kind": "visitor", "subject_id": v.id, "body": "seen"},
                    headers=h)
    assert r.status_code == 200 and saas_db.query(AdminNote).count() == 2


def test_user_search_treats_like_wildcards_literally(client, saas_db):
    """#72: % and _ in q are literal characters, not SQL LIKE wildcards."""
    from core_fixtures import make_user
    from saas.admin import core_adapter

    for email in ("alice@example.com", "bob@example.com", "a_b@example.com", "axb@example.com"):
        make_user(saas_db, email)
    assert core_adapter.list_users(saas_db, q="%") == []
    assert [u.email for u in core_adapter.list_users(saas_db, q="_")] == ["a_b@example.com"]
    assert [u.email for u in core_adapter.list_users(saas_db, q="a_b")] == ["a_b@example.com"]
    _as_admin(client)
    assert "bob@example.com" not in client.get("/admin/users?q=%25").text
