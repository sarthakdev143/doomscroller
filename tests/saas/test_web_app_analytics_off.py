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
    assert feats["max_clips"] == 5 and feats["watermark"] is True
    signed_in.user.first_paid_at = utcnow()  # bought a pack: still the free plan, no longer the free tier
    saas_db.commit()
    feats = signed_in.get("/api/me").json()["plan"]["features"]
    assert feats["max_clips"] == 10 and feats["watermark"] is False and feats["max_upload_mb"] == 2048


def test_free_funding_needs_a_free_short_for_every_clip(saas_db, monkeypatch):
    """estimate's `funding` uses ledger.reserve's rule, so the API and MCP never promise a free job it won't fund."""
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
    assert service.estimate_url(saas_db, u, "https://x.example/v", clips=2, max_clip_seconds=30)["funding"] == "free"
    assert service.estimate_url(saas_db, u, "https://x.example/v", clips=3, max_clip_seconds=30)["funding"] == "credits"


def test_new_job_defaults_fit_the_free_grant(signed_in):
    """3 clips of up to 60 s cost max(source, 3 x 3) = 9 minutes: inside the free tier's 10."""
    html = signed_in.get("/app/new").text
    assert re.search(r'name="clips"[^>]*value="3"', html)
    assert re.search(r'name="max_clip_seconds"[^>]*value="60"', html)
