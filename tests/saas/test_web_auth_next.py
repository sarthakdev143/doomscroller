"""#265: password-mode auth links keep next and ref across sign-in, signup, forgot and reset hops.

The Google branch already carries the attempt's next (and auth.js adds fp/ref on click); the email/password
links and the forgot -> reset -> login hops must do the same, and Google-only mode is untouched.
"""
from __future__ import annotations

import html as htmllib
import re
from pathlib import Path

from core_fixtures import core, csrf, form_fields, login, make_user, outbox_link  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
AUTH_JS = ROOT / "saas" / "web" / "static" / "js" / "auth.js"


def _href(page: str, track: str) -> str:
    m = re.search(rf'<a[^>]*data-track="{track}"[^>]*>', page)
    assert m, f"missing link {track}"
    href = re.search(r'href="([^"]*)"', m.group(0))
    assert href, m.group(0)
    return htmllib.unescape(href.group(1))


def test_signup_links_keep_next_and_ref(client, core):
    page = client.get("/signup?next=/app/jobs/abc&ref=friend42").text
    assert _href(page, "signup-to-login") == "/login?next=/app/jobs/abc&ref=friend42"
    assert _href(page, "signup-again") == "/signup?next=/app/jobs/abc&ref=friend42"
    assert '<input type="hidden" name="next" value="/app/jobs/abc">' in page
    # off-site next is replaced by the dashboard everywhere, never echoed
    hostile = client.get("/signup?next=//evil.example/steal").text
    assert "evil.example" not in hostile
    assert _href(hostile, "signup-to-login") == "/login?next=/app"
    assert _href(hostile, "signup-again") == "/signup?next=/app"


def test_login_links_keep_next_and_ref(client, core):
    page = client.get("/login?next=/app/jobs/abc&ref=friend42").text
    assert _href(page, "login-forgot") == "/forgot?next=/app/jobs/abc"
    assert _href(page, "login-to-signup") == "/signup?next=/app/jobs/abc&ref=friend42"
    hostile = client.get("/login?next=//evil.example/steal").text
    assert "evil.example" not in hostile
    assert _href(hostile, "login-forgot") == "/forgot"
    assert _href(hostile, "login-to-signup") == "/signup"


def test_forgot_keeps_next_in_its_form_and_links(client, core):
    page = client.get("/forgot?next=/app/jobs/abc").text
    assert 'data-next="/app/jobs/abc"' in page
    assert _href(page, "forgot-to-login") == "/login?next=/app/jobs/abc"
    assert _href(client.get("/forgot").text, "forgot-to-login") == "/login"
    hostile = client.get("/forgot?next=//evil.example/steal").text
    assert "evil.example" not in hostile and 'data-next="/app"' in hostile


def test_forgot_and_reset_keep_next(client, core, saas_db):
    make_user(saas_db, "reset@example.com")
    r = client.post("/auth/forgot", json={"email": "reset@example.com", "next": "/app/billing", **form_fields()},
                    headers=csrf(client))
    assert r.status_code == 200 and r.json()["ok"] is True
    token = outbox_link("/reset/")
    page = client.get(f"/reset/{token}").text
    assert 'data-next="/app/billing"' in page
    r = client.post("/auth/reset", json={"token": token, "password": "Brand-New-Passphrase-77"}, headers=csrf(client))
    assert r.status_code == 200, r.text
    assert r.json()["next"] == "/app/billing"


def test_signup_verify_keeps_next(client, core, saas_db):
    r = client.post("/auth/signup", json={"email": "new.person@example.com", "password": "Correct-Horse-Battery-42",
                                          "name": "Test", "next": "/app/jobs/abc", **form_fields()})
    assert r.status_code == 201, r.text
    token = outbox_link("/auth/verify/")
    r = client.post(f"/auth/verify/{token}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app/jobs/abc?verified=1"
    # reopening the used link still points at the destination the signup was heading for
    again = client.get(f"/auth/verify/{token}", follow_redirects=False)
    assert again.status_code == 303 and again.headers["location"] == "/login?verified=1&next=%2Fapp%2Fjobs%2Fabc"


def test_resend_verification_keeps_next(client, core, saas_db):
    make_user(saas_db, "unverified@example.com", verified=False)
    h = login(client, "unverified@example.com")
    page = client.get("/verify-email?status=invalid&next=/app/jobs/abc").text
    assert 'data-next="/app/jobs/abc"' in page
    r = client.post("/auth/verify/resend", json={"next": "/app/jobs/abc"}, headers=h)
    assert r.status_code == 200 and r.json()["ok"] is True
    first = outbox_link("/auth/verify/")
    r = client.post("/auth/verify/resend", json={"next": "/app/jobs/abc"}, headers=h)
    assert r.status_code == 200
    second = outbox_link("/auth/verify/")
    stale = client.get(f"/auth/verify/{first}", follow_redirects=False)
    assert stale.status_code == 303
    assert stale.headers["location"] == "/verify-email?status=invalid&next=%2Fapp%2Fjobs%2Fabc"
    r = client.post(f"/auth/verify/{second}", headers=h, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app/jobs/abc?verified=1"


def test_signup_ref_over_api_cap_is_truncated_and_submits(client, core, saas_db):
    # #283: SignupIn.ref caps at 40 (Google truncates to 40 too); a 41-64 char ref must not 422 on submit.
    page = client.get(f"/signup?ref={'r' * 50}").text
    m = re.search(r'<input type="hidden" name="ref" value="([^"]*)"', page)
    assert m, page[:500]
    assert m.group(1) == "r" * 40
    r = client.post("/auth/signup", json={"email": "long.ref@example.com",
                                            "password": "Correct-Horse-Battery-42", "name": "Test",
                                            "ref": m.group(1), **form_fields()})
    assert r.status_code == 201, r.text


def test_verify_email_signup_link_keeps_next(client, core):
    # #284 hop 1: "Create the account again" carries next like its sibling sign-in link (:23).
    page = client.get("/verify-email?next=/app/jobs/abc").text
    assert _href(page, "verify-signup") == "/signup?next=/verify-email%3Fnext%3D/app/jobs/abc"
    assert _href(client.get("/verify-email").text, "verify-signup") == "/signup?next=/verify-email"
    hostile = client.get("/verify-email?next=//evil.example/steal").text
    assert "evil.example" not in hostile
    assert _href(hostile, "verify-signup") == "/signup?next=/verify-email"


def test_signed_in_signup_redirect_keeps_next(client, core, saas_db):
    # #284 hop 2: signed-in /signup redirects to safe_next(next), like /login.
    make_user(saas_db, "signedin@example.com")
    login(client, "signedin@example.com")
    r = client.get("/signup?next=/app/jobs/abc", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app/jobs/abc"
    hostile = client.get("/signup?next=//evil.example/steal", follow_redirects=False)
    assert hostile.status_code == 303 and hostile.headers["location"] == "/app"
    assert "evil.example" not in hostile.headers["location"]


def test_verified_verify_email_bounce_keeps_next(client, core, saas_db):
    # #295: a signed-in verified visitor is sent on to next, like login/signup; hostile next falls back.
    make_user(saas_db, "verified.bounce@example.com")
    login(client, "verified.bounce@example.com")
    r = client.get("/verify-email?next=/app/jobs/abc", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app/jobs/abc"
    hostile = client.get("/verify-email?next=//evil.example/steal", follow_redirects=False)
    assert hostile.status_code == 303 and hostile.headers["location"] == "/app"
    assert "evil.example" not in hostile.headers["location"]
    assert client.get("/verify-email", follow_redirects=False).headers["location"] == "/app"


def test_verified_verify_email_bounce_keeps_next_google_only(client, core, saas_db, monkeypatch):
    # #295 google-only branch: same destination preservation for verified users; retired page otherwise.
    make_user(saas_db, "verified.gonly@example.com")
    login(client, "verified.gonly@example.com")
    monkeypatch.setattr(core, "auth_google_only", True)
    r = client.get("/verify-email?next=/app/jobs/abc", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app/jobs/abc"
    hostile = client.get("/verify-email?next=//evil.example/steal", follow_redirects=False)
    assert hostile.headers["location"] == "/app" and "evil.example" not in hostile.headers["location"]
    client.cookies.clear()
    anon = client.get("/verify-email?next=/app/jobs/abc", follow_redirects=False)
    assert anon.status_code == 303 and anon.headers["location"] == "/login?notice=google_only"
    monkeypatch.setattr(core, "auth_google_only", False)
    make_user(saas_db, "unverified.gonly@example.com", verified=False)
    login(client, "unverified.gonly@example.com")
    monkeypatch.setattr(core, "auth_google_only", True)
    unverified = client.get("/verify-email?next=/app/jobs/abc", follow_redirects=False)
    assert unverified.status_code == 303 and unverified.headers["location"] == "/login?notice=google_only"


def test_long_wrapped_verify_next_survives_signup(client, core, saas_db):
    # #295 residual: a 290-char dest survives safe_next unwrapped, but wrapped it is 309 chars and collapsed.
    dest = "/app/jobs/" + "a" * 280
    assert len(dest) == 290
    wrapped = "/verify-email?next=" + dest
    page = client.get("/signup", params={"next": wrapped}).text
    assert f'<input type="hidden" name="next" value="{dest}">' in page
    hostile = "//evil.example/" + "x" * 290
    page = client.get("/signup", params={"next": "/verify-email?next=" + hostile}).text
    assert "evil.example" not in page and '<input type="hidden" name="next" value="/app">' in page
    # end to end: the unwrapped dest is what the verify POST lands on
    r = client.post("/auth/signup", json={"email": "long.next@example.com",
                                          "password": "Correct-Horse-Battery-42", "name": "Test",
                                          "next": dest, **form_fields()})
    assert r.status_code == 201, r.text
    token = outbox_link("/auth/verify/")
    r = client.post(f"/auth/verify/{token}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == dest + "?verified=1"


def test_auth_js_sends_next_on_login_and_forgot():
    js = AUTH_JS.read_text(encoding="utf-8")
    assert 'api("/auth/login", { method: "POST", body: { email, password, next, ...identity(form) } })' in js
    assert 'api("/auth/forgot", { method: "POST", body: { email, next, ...identity(form) } })' in js
    assert 'api("/auth/verify/resend", { method: "POST", body: { next } })' in js
    assert "safeNext(res.next || next)" in js
    # #284 hop 3: resend already_verified goes to the handler's (already safeNext'd) next, not bare /app.
    idx = js.index("already_verified")
    assert "location.assign(safeNext(res.next || next))" in js[idx:idx + 200]
    assert 'location.assign("/app")' not in js
    # #283 sticky ds_ref: the JS fill into the signup ref field is capped at the API's 40 too
    # (site.js stores up to 64, so a pre-existing long ds_ref must not reach the submit).
    assert '(localStorage.getItem("ds_ref") || "").slice(0, 40)' in js
    shell = (ROOT / "saas" / "web" / "static" / "js" / "app-shell.js").read_text(encoding="utf-8")
    assert 'body: { next: location.pathname + location.search }' in shell
