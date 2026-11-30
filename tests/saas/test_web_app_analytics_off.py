"""First-party analytics switched off (the owner's default), what still runs without them, and the review's fixes
to what the app tells a customer about cost, limits and the free tier."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TS = ROOT / "saas" / "tracking" / "static"
THIRD_PARTY = ("googletagmanager", "google-analytics", "clarity.ms", "challenges.cloudflare.com", "cdn.", "unpkg",
               "jsdelivr")


@pytest.fixture()
def signed_in(saas_db):
    from fastapi.testclient import TestClient

    from saas.auth.deps import optional_user, require_user
    from saas.common import utcnow
    from saas.main import create_app
    from saas.models.core import User

    user = User(email="mira@example.com", email_canonical="mira@example.com", name="Mira",
                referral_code="refmira01", email_verified_at=utcnow())
    saas_db.add(user)
    saas_db.commit()
    app = create_app()
    app.dependency_overrides[require_user] = lambda: user
    app.dependency_overrides[optional_user] = lambda: user
    with TestClient(app) as c:
        c.user = user
        yield c


def _scripts(html: str) -> list[str]:
    return re.findall(r'<script[^>]*\ssrc="([^"]+)"', html)


def test_off_by_default():
    from saas.config import SaasSettings

    assert SaasSettings(_env_file=None).first_party_analytics is False


def test_app_auth_and_admin_pages_load_no_tracker_and_no_third_party_script(signed_in, client):
    from types import SimpleNamespace

    from saas.admin import guard

    pages = [(signed_in, p) for p in ("/app", "/app/new", "/app/clips", "/app/billing", "/app/settings")]
    pages += [(client, p) for p in ("/login", "/signup", "/login?error=google_failed", "/no-such-page")]
    for c, path in pages:
        html = c.get(path, headers={"Accept": "text/html"}).text
        scripts = _scripts(html)
        assert any(s.startswith("/ts/fp.js") for s in scripts), (path, scripts)
        assert not any("/ts/t.js" in s for s in scripts), (path, scripts)
        assert not any(s.startswith("http") for s in scripts), (path, scripts)
        lower = html.lower()
        assert not any(h in lower for h in THIRD_PARTY), path
    client.app.dependency_overrides[guard.require_admin] = lambda: SimpleNamespace(
        id="usr_admin", email="owner@example.com", role="admin", status="active")
    for path in ("/admin", "/admin/users", "/admin/waitlist", "/admin/security"):
        html = client.get(path).text
        assert "/ts/t.js" not in html and not any(s.startswith("http") for s in _scripts(html)), path


def test_the_tracker_comes_back_when_switched_on(client, monkeypatch):
    from saas.config import settings

    monkeypatch.setattr(settings, "first_party_analytics", True)
    scripts = _scripts(client.get("/login").text)
    assert any(s.startswith("/ts/t.js") for s in scripts) and not any(s.startswith("/ts/fp.js") for s in scripts)


def test_collection_endpoints_take_nothing_while_off(client, saas_db):
    from saas.models.tracking import Visitor

    origin = {"Origin": "http://testserver"}
    assert client.get("/api/t/config").json()["tracking"] is False
    r = client.post("/api/t", headers=origin, json={"v": 1, "pv": "p_" + "a" * 24, "now": 1, "url": "/",
                                                    "e": [{"t": "pageview"}]})
    assert r.status_code == 202 and r.json()["stored"] == 0
    r = client.post("/api/t/replay?pv=p_x&seq=0", headers=origin, content=b"{}")
    assert r.json()["stored"] is False
    r = client.post("/api/consent", headers=origin, json={"choice": "granted"})
    assert r.status_code == 200 and "vid" not in r.json()
    assert "vid=" not in r.headers.get("set-cookie", "")
    assert saas_db.query(Visitor).count() == 0


def test_csp_never_allows_analytics_hosts_on_the_app(client, monkeypatch):
    from saas.config import settings

    monkeypatch.setattr(settings, "csp_extra_script_src",
                        "https://www.googletagmanager.com, https://www.clarity.ms, https://cdn.example.org")
    monkeypatch.setattr(settings, "csp_extra_connect_src", "https://www.google-analytics.com")
    csp = client.get("/login").headers["content-security-policy"]
    for host in ("googletagmanager", "clarity.ms", "google-analytics"):
        assert host not in csp, host
    assert "https://cdn.example.org" in csp  # other operator-listed hosts still pass


def test_fp_js_is_t_js_fingerprint_byte_for_byte():
    """One device, one fingerprint, whichever script ran: fp.js carries t.js's fingerprint code unchanged."""
    fp = (TS / "fp.js").read_text(encoding="utf-8")
    t = (TS / "t.js").read_text(encoding="utf-8")
    shared = fp[fp.index("// >>> shared with t.js") + len("// >>> shared with t.js"):fp.index("  // <<< shared with t.js")]
    assert shared.strip() and shared.strip() in t
    assert "fetch(" not in fp and "sendBeacon" not in fp and "document.cookie" not in fp.replace("D.cookie", "")
    assert "dsFingerprint" in fp and "input[name=fp]" in fp


def test_public_waitlist_confirm_loads_only_the_fingerprint():
    html = (ROOT / "saas" / "admin" / "templates" / "public" / "waitlist_confirm.html").read_text(encoding="utf-8")
    assert "/ts/fp.js" in html and "/ts/t.js" not in html


# ---- what the app says about limits and the free tier -------------------------------------------------------

def test_landing_states_the_upload_cap_per_plan(client):
    html = client.get("/").text
    assert "up to 500 MB on the free plan" in html and "2 GB once you buy minutes or a plan" in html
    assert "paste its link" in html


def test_me_reports_the_features_jobs_enforce(signed_in, saas_db):
    from saas.common import utcnow

    feats = signed_in.get("/api/me").json()["plan"]["features"]
    assert "max_clips" not in feats and feats["watermark"] is True  # no cap on Shorts per job (2026-11-30)
    signed_in.user.first_paid_at = utcnow()  # bought a pack: still the free plan, no longer the free tier
    saas_db.commit()
    feats = signed_in.get("/api/me").json()["plan"]["features"]
    assert "max_clips" not in feats and feats["watermark"] is False and feats["max_upload_mb"] == 2048


def test_free_funding_follows_the_ledgers_order(saas_db, monkeypatch):
    """estimate's `funding` uses ledger.reserve's order, so the API and MCP never promise a free job it won't fund:
    the free tier funds a job it covers whole, or one nothing else can (then `covers` says how many Shorts it pays)."""
    from saas.billing import catalog, ledger
    from saas.jobs import probe, service
    from saas.models.core import User

    catalog.seed_catalog(saas_db)
    u = User(email="f@example.com", email_canonical="f@example.com", referral_code="reff0001", flags={},
             signup_risk={})
    saas_db.add(u)
    saas_db.flush()
    ledger.ensure_account(saas_db, u.id)
    ledger.grant_free(saas_db, u.id, 10, 2, idempotency_key="t:free")
    saas_db.commit()
    monkeypatch.setattr(probe, "ytdlp_metadata", lambda url: {"title": "T", "duration_s": 120.0, "thumbnail": None})
    two = service.estimate_url(saas_db, u, "https://x.example/v", clips=2, max_clip_seconds=30)
    assert (two["funding"], two["covers"]) == ("free", 2)
    three = service.estimate_url(saas_db, u, "https://x.example/v", clips=3, max_clip_seconds=30)
    assert three["ok"] and (three["funding"], three["covers"]) == ("free", 2)  # two free Shorts left: it stops there
    ledger.grant(saas_db, u.id, 50, kind="admin_adjust", idempotency_key="t:paid")
    saas_db.commit()
    three = service.estimate_url(saas_db, u, "https://x.example/v", clips=3, max_clip_seconds=30)
    assert (three["funding"], three["covers"]) == ("credits", 3)  # paid credits make all of it


def test_new_job_defaults_fit_the_free_grant(signed_in):
    """3 clips of up to 60 s cost max(source, 3 x 3) = 9 minutes: inside the free tier's 10."""
    html = signed_in.get("/app/new").text
    assert re.search(r'name="clips"[^>]*value="3"', html)
    assert re.search(r'name="max_clip_seconds"[^>]*value="60"', html)


# ---- the reviewer's follow-ups ------------------------------------------------------------------------------

def test_a_leftover_visitor_cookie_links_nothing_while_off(client, saas_db):
    """A vid cookie from before the switch-off is not an identity: no visitor link, no visitor stats."""
    from saas.models.tracking import Visitor, VisitorLink
    from saas.tracking import identity

    vid = "v_" + "a" * 32
    saas_db.add(Visitor(id=vid))
    saas_db.commit()
    client.cookies.set("vid", vid)
    assert identity.link(saas_db, vid, user_id="usr_x") is False
    r = client.post("/api/waitlist", headers={"Origin": "http://testserver"},
                    json={"email": "left@example.com", "fp": "ab" * 16, "ts": 1, "website": ""})
    assert r.status_code in (200, 201, 202), r.text
    assert saas_db.query(VisitorLink).count() == 0
    saas_db.expire_all()
    assert "waitlist" not in (saas_db.get(Visitor, vid).stats or {})


def test_the_estimate_shortfall_names_the_free_tier(saas_db, monkeypatch):
    """Free minutes don't cover what the job needs to start: API and MCP callers get create_job's hint up front."""
    from saas.billing import catalog, ledger
    from saas.jobs import probe, service
    from saas.models.core import User

    catalog.seed_catalog(saas_db)
    u = User(email="s@example.com", email_canonical="s@example.com", referral_code="refs0001", flags={},
             signup_risk={})
    saas_db.add(u)
    saas_db.flush()
    ledger.ensure_account(saas_db, u.id)
    ledger.grant_free(saas_db, u.id, 4, 2, idempotency_key="t:free2")
    saas_db.commit()
    monkeypatch.setattr(probe, "ytdlp_metadata", lambda url: {"title": "T", "duration_s": 300.0, "thumbnail": None})
    out = service.estimate_url(saas_db, u, "https://x.example/v", clips=3, max_clip_seconds=30)
    assert out["ok"] is False and out["reason"] == "insufficient_credits"
    assert "needs 5 credits to start" in out["message"] and "free tier has 4 minutes and 2 Shorts left" in out["message"]


def test_the_charge_rule_multiplier_comes_from_settings(signed_in, monkeypatch):
    from saas.config import settings
    from saas.mcp import server

    assert f"{settings.finished_minute_multiplier} x finished minutes" in server.INSTRUCTIONS
    html = signed_in.get("/app/billing").text
    assert f"or {settings.finished_minute_multiplier} times what it cuts" in html
    monkeypatch.setattr(settings, "finished_minute_multiplier", 0)
    html = signed_in.get("/app/billing").text
    assert "times what it cuts" not in html and "A job costs its length in minutes." in html
