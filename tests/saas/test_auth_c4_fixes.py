"""Cycle-4 auth fixes #153-#165: issue-by-issue regression tests."""
from __future__ import annotations

import base64
import json
import time

import pyotp

from core_fixtures import PASSWORD, core, csrf, form_fields, login, make_user, outbox_link  # noqa: F401


def _signup(client, email, password=PASSWORD, **extra):
    return client.post("/auth/signup", json={"email": email, "password": password, "name": "Test", **form_fields(),
                                             **extra})


def _enable_totp(client, h):
    r = client.post("/api/me/mfa/totp/setup", headers=h)
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    r = client.post("/api/me/mfa/totp/confirm", json={"code": pyotp.TOTP(secret).now()}, headers=csrf(client))
    assert r.status_code == 200, r.text
    return secret, r.json()["recovery_codes"]


def _id_token(claims):
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"


def _google_round_trip(client, monkeypatch, core, *, email, sub, query=""):
    from urllib.parse import parse_qs, urlparse

    from saas.auth import google

    monkeypatch.setattr(core, "google_client_id", "cid.apps.googleusercontent.com")
    monkeypatch.setattr(core, "google_client_secret", "secret")
    r = client.get(f"/auth/google/start{query}", follow_redirects=False)
    assert r.status_code == 303, r.text
    q = parse_qs(urlparse(r.headers["location"]).query)
    claims = {"iss": "https://accounts.google.com", "aud": core.google_client_id, "sub": sub, "email": email,
              "email_verified": True, "exp": time.time() + 600, "iat": time.time(), "nonce": q["nonce"][0],
              "name": "G User"}
    monkeypatch.setattr(google, "exchange_code",
                        lambda code, verifier, client=None: {"id_token": _id_token(claims)})
    return client.get(f"/auth/google/callback?state={q['state'][0]}&code=abc", follow_redirects=False)


# ---- #153 reset voids outstanding magic/verify tokens ----------------------------------------------

def test_reset_voids_outstanding_magic_token(client, core, saas_db):
    make_user(saas_db, "reset-void@example.com")
    assert client.post("/auth/magic", json={"email": "reset-void@example.com", **form_fields()}).json() == {"ok": True}
    magic_token = outbox_link("/auth/magic/")
    assert client.post("/auth/forgot", json={"email": "reset-void@example.com", **form_fields()}).json() == {"ok": True}
    reset_token = outbox_link("/reset/")
    r = client.post("/auth/reset", json={"token": reset_token, "password": "Brand-New-Passphrase-77"})
    assert r.status_code == 200, r.text
    client.cookies.clear()
    r = client.get(f"/auth/magic/{magic_token}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?error=link_expired"
    r = client.post(f"/auth/magic/{magic_token}", follow_redirects=False)
    assert r.headers["location"] == "/login?error=link_expired"
    assert client.get("/api/me").status_code == 401  # the pre-reset magic link no longer signs in


def test_reset_voids_outstanding_verify_token(client, core, saas_db):
    # Unverified signup -> verify token outstanding; a reset voids it (and marks verified itself).
    assert _signup(client, "reset-void-verify@example.com").status_code == 201
    verify_token = outbox_link("/auth/verify/")
    assert client.post("/auth/forgot", json={"email": "reset-void-verify@example.com", **form_fields()}).json() == {"ok": True}
    reset_token = outbox_link("/reset/")
    assert client.post("/auth/reset", json={"token": reset_token,
                                           "password": "Brand-New-Passphrase-77"}).status_code == 200
    client.cookies.clear()
    r = client.get(f"/auth/verify/{verify_token}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?verified=1", r.text  # spent, not a confirm form
    assert not client.cookies.get("sid")


# ---- #154 Google link marks verified ---------------------------------------------------------------

def test_google_link_marks_password_account_verified(client, core, monkeypatch, saas_db):
    from saas.models.core import User

    u = make_user(saas_db, "link-verify@example.com", verified=False)
    login(client, "link-verify@example.com")
    r = _google_round_trip(client, monkeypatch, core, email="link-verify@example.com",
                           sub="sub-link-154", query="?link=1")
    assert r.status_code == 303 and r.headers["location"] in ("/app", "/app?welcome=1"), r.text
    saas_db.expire_all()
    assert saas_db.get(User, u.id).email_verified_at is not None
    assert saas_db.get(User, u.id).free_credits_granted_at is not None


def test_google_identity_signin_marks_previously_linked_unverified(client, core, monkeypatch, saas_db):
    """Leftover state from the old link bug (Identity exists, unverified): next Google sign-in via the
    identity branch must mark verified, as the identity itself is Google-proven."""
    from saas.models.core import Identity, User

    u = make_user(saas_db, "ident-verify@example.com", verified=False)
    saas_db.add(Identity(user_id=u.id, provider="google", subject="sub-ident-154",
                         email="ident-verify@example.com"))
    saas_db.commit()
    r = _google_round_trip(client, monkeypatch, core, email="ident-verify@example.com", sub="sub-ident-154")
    assert r.status_code == 303, r.text
    saas_db.expire_all()
    assert saas_db.get(User, u.id).email_verified_at is not None


# ---- #155 deletion erases linked stores ------------------------------------------------------------

def test_delete_account_erases_tracking_security_and_claim_stores(client, core, saas_db):
    from saas.auth import service
    from saas.common import utcnow
    from saas.models.billing import PendingClaim
    from saas.models.core import AuthSession, FreeGrantFingerprint, User
    from saas.models.security import Ban, SecurityEvent, SeenSignal
    from saas.models.tracking import PageView, ReplayChunk, TrackEvent, TrackSession, Visitor, VisitorLink

    u = make_user(saas_db, "gone@example.com")
    u.signup_fingerprint = "fp-gone-123"
    u.signup_ip = "203.0.113.9"
    u.visitor_id = "v_gone123"
    saas_db.commit()
    h = login(client, "gone@example.com")
    sess = saas_db.query(AuthSession).filter(AuthSession.user_id == u.id).one()
    assert sess.ip and sess.user_agent

    now = utcnow()
    saas_db.add_all([
        Visitor(id="v_gone123", user_id=u.id, fingerprint="fp-gone-123", user_agent="UA-gone",
                first_ip="203.0.113.9", last_ip="203.0.113.9"),
        VisitorLink(visitor_id="v_gone123", user_id=u.id),
        TrackSession(id="ts_gone", visitor_id="v_gone123", started_at=now, last_seen_at=now),
        PageView(id="p_gone", visitor_id="v_gone123", session_id="ts_gone", started_at=now, last_seen_at=now),
        TrackEvent(visitor_id="v_gone123", session_id="ts_gone", page_id="p_gone", ts=now, type="click"),
        ReplayChunk(visitor_id="v_gone123", session_id="ts_gone", page_id="p_gone", seq=0,
                    created_at=now, data=b"gzip-bytes"),
        SeenSignal(kind="email", value="gone@example.com", subject_kind="user", subject_id=u.id),
        SeenSignal(kind="email", value="gone@example.com", subject_kind="visitor", subject_id="v_gone123"),
        SecurityEvent(kind="login_failed", severity="low", ip="203.0.113.9", user_id=u.id,
                      fingerprint="fp-gone-123", visitor_id="v_gone123"),
        Ban(kind="email", value="gone@example.com"),
        Ban(kind="visitor", value="v_gone123"),
        Ban(kind="fingerprint", value="fp-gone-123"),
        Ban(kind="ip", value="198.51.100.7"),
        PendingClaim(provider="bmc", external_id="pay:gone", email="gone@example.com", event_type="one_off",
                     payload={"supporter_email": "gone@example.com", "id": "gone"}, status="pending"),
        FreeGrantFingerprint(fingerprint="fp-gone-123", user_id=u.id),
    ])
    saas_db.commit()

    service.delete_account(saas_db, u)
    saas_db.commit()
    saas_db.expire_all()

    s = saas_db.get(AuthSession, sess.id)
    assert s.ip is None and s.user_agent is None
    assert saas_db.query(VisitorLink).filter(VisitorLink.user_id == u.id).count() == 0
    assert saas_db.query(VisitorLink).filter(VisitorLink.visitor_id == "v_gone123").count() == 0
    v = saas_db.get(Visitor, "v_gone123")
    assert v.user_id is None and v.fingerprint is None and v.user_agent is None
    assert v.first_ip is None and v.last_ip is None
    assert saas_db.query(TrackSession).filter(TrackSession.visitor_id == "v_gone123").count() == 0
    assert saas_db.query(PageView).filter(PageView.visitor_id == "v_gone123").count() == 0
    assert saas_db.query(TrackEvent).filter(TrackEvent.visitor_id == "v_gone123").count() == 0
    assert saas_db.query(ReplayChunk).filter(ReplayChunk.visitor_id == "v_gone123").count() == 0
    assert saas_db.query(SeenSignal).filter(SeenSignal.subject_id == u.id).count() == 0
    assert saas_db.query(SeenSignal).filter(SeenSignal.value == "gone@example.com").count() == 0
    ev = saas_db.query(SecurityEvent).filter(SecurityEvent.user_id == u.id).one()  # row survives, identifiers wiped
    assert ev.ip is None and ev.fingerprint is None and ev.visitor_id is None
    assert saas_db.query(Ban).filter(Ban.kind == "email", Ban.value == "gone@example.com").count() == 0
    assert saas_db.query(Ban).filter(Ban.kind == "visitor", Ban.value == "v_gone123").count() == 0
    assert saas_db.query(Ban).filter(Ban.kind == "fingerprint", Ban.value == "fp-gone-123").count() == 0
    assert saas_db.query(Ban).filter(Ban.kind == "ip", Ban.value == "198.51.100.7").count() == 1  # shared signal stays
    claim = saas_db.query(PendingClaim).filter(PendingClaim.external_id == "pay:gone").one()
    assert claim.email != "gone@example.com" and "gone@example.com" not in json.dumps(claim.payload)
    # Adjudicated KEEP: one-free-grant-per-device marker (opaque fp + anonymised user id only).
    assert saas_db.get(FreeGrantFingerprint, "fp-gone-123") is not None
    gone = saas_db.get(User, u.id)
    assert gone.status == "deleted" and "gone@example.com" not in gone.email


# ---- #156 dedicated google_email_mismatch page ------------------------------------------------------

def test_google_email_mismatch_gets_dedicated_retry_page(client, core, monkeypatch, saas_db):
    make_user(saas_db, "mismatch@example.com")
    login(client, "mismatch@example.com")
    r = _google_round_trip(client, monkeypatch, core, email="someone.else@example.com",
                           sub="sub-mismatch-156", query="?link=1")
    assert r.headers["location"] == "/login?error=google_email_mismatch&link=1", r.headers.get("location")
    page = client.get("/login?error=google_email_mismatch&link=1")
    assert page.status_code == 200
    assert "google_email_mismatch" in page.text and "generic" not in page.text.lower().split("google_email_mismatch")[0][-200:]
    assert "link=1" in page.text  # retry restarts the LINK attempt, not a plain sign-in


# ---- #157 new MFA challenge voids prior ones --------------------------------------------------------

def test_new_mfa_challenge_voids_prior_challenge(client, core, saas_db):
    make_user(saas_db, "void-challenge@example.com")
    h = login(client, "void-challenge@example.com")
    secret, recovery = _enable_totp(client, h)
    client.cookies.clear()
    first = client.post("/auth/login", json={"email": "void-challenge@example.com", "password": PASSWORD,
                                             **form_fields()}).json()
    second = client.post("/auth/login", json={"email": "void-challenge@example.com", "password": PASSWORD,
                                              **form_fields()}).json()
    # recovery codes avoid the confirm-step replay guard on a same-step TOTP code
    r1 = client.post("/auth/login/mfa", json={"mfa_token": first["mfa_token"], "code": recovery[0]})
    assert r1.status_code == 401 and r1.json()["error"] == "mfa_expired"
    r2 = client.post("/auth/login/mfa", json={"mfa_token": second["mfa_token"], "code": recovery[1]})
    assert r2.status_code == 200, r2.text


# ---- #158 reauth with both password and code verifies/consumes the code -----------------------------

def test_reauth_password_and_code_both_checked(client, core, saas_db):
    from datetime import timedelta

    from sqlalchemy import update

    from saas.common import utcnow
    from saas.models.core import AuthSession

    make_user(saas_db, "reauth-both@example.com")
    h = login(client, "reauth-both@example.com")
    _secret, recovery = _enable_totp(client, h)
    old = utcnow() - timedelta(hours=13)
    saas_db.execute(update(AuthSession).values(mfa_at=old, reauth_at=old))
    saas_db.commit()
    bad = client.post("/auth/reauth", json={"password": PASSWORD, "code": "000000"}, headers=h)
    assert bad.status_code == 401  # stricter: a supplied wrong code fails even with a valid password
    good = client.post("/auth/reauth", json={"password": PASSWORD, "code": recovery[0]}, headers=h)
    assert good.status_code == 200, good.text
    h = csrf(client)
    saas_db.expire_all()
    sess = saas_db.query(AuthSession).filter(AuthSession.revoked_at.is_(None)).one()
    assert sess.mfa_at is not None and utcnow() - sess.mfa_at < timedelta(minutes=1)  # stamped via the code
    again = client.post("/auth/reauth", json={"password": PASSWORD, "code": recovery[0]}, headers=h)
    assert again.status_code == 401  # the code was consumed by the mixed reauth


# ---- #159 TOTP confirm when already enabled -> 409 ---------------------------------------------------

def test_totp_confirm_when_already_enabled_is_409(client, core, saas_db):
    make_user(saas_db, "confirm-twice@example.com")
    h = login(client, "confirm-twice@example.com")
    secret, _ = _enable_totp(client, h)
    # Advance one step so a valid-looking code is definitely not the replayed confirm step.
    code = pyotp.TOTP(secret).at(time.time() + 30)
    r = client.post("/api/me/mfa/totp/confirm", json={"code": code}, headers=csrf(client))
    assert r.status_code == 409 and r.json()["error"] == "mfa_already_enabled"
    r = client.post("/api/me/mfa/totp/confirm", json={"code": "000000"}, headers=csrf(client))
    assert r.status_code == 409  # already-enabled is reported before any code check


# ---- #160 Google callback session swap / ambiguous start -------------------------------------------

def test_google_start_link_and_reauth_together_is_400(client, core, monkeypatch, saas_db):
    monkeypatch.setattr(core, "google_client_id", "cid")
    make_user(saas_db, "ambig@example.com")
    login(client, "ambig@example.com")
    r = client.get("/auth/google/start?link=1&reauth=1", follow_redirects=False)
    assert r.status_code == 400, r.text


def test_google_callback_refuses_mid_flow_session_swap(client, core, monkeypatch, saas_db):
    from urllib.parse import parse_qs, urlparse

    from saas.auth import google

    monkeypatch.setattr(core, "google_client_id", "cid.apps.googleusercontent.com")
    monkeypatch.setattr(core, "google_client_secret", "secret")
    make_user(saas_db, "start-a@example.com")
    make_user(saas_db, "swap-b@example.com")
    login(client, "start-a@example.com")
    r = client.get("/auth/google/start?reauth=1", follow_redirects=False)
    assert r.status_code == 303
    q = parse_qs(urlparse(r.headers["location"]).query)
    state_cookie = client.cookies.get("g_state")
    # Swap the browser session to B mid-flow (state cookie stays with the browser that started).
    login(client, "swap-b@example.com")
    client.cookies.set("g_state", state_cookie)
    claims = {"iss": "https://accounts.google.com", "aud": core.google_client_id, "sub": "sub-start-a-160",
              "email": "start-a@example.com", "email_verified": True, "exp": time.time() + 600,
              "iat": time.time(), "nonce": q["nonce"][0], "name": "A"}
    monkeypatch.setattr(google, "exchange_code",
                        lambda code, verifier, client=None: {"id_token": _id_token(claims)})
    r = client.get(f"/auth/google/callback?state={q['state'][0]}&code=abc", follow_redirects=False)
    assert r.status_code == 303 and "error=google_session_changed" in r.headers["location"], r.headers.get("location")
    assert client.get("/api/me").json()["email"] == "swap-b@example.com"  # B's session untouched
    page = client.get(r.headers["location"])
    assert page.status_code == 200 and "google_session_changed" in page.text


# ---- #161 mfa_at cleared on disable ------------------------------------------------------------------

def test_disabling_totp_clears_mfa_at(client, core, saas_db):
    from saas.models.core import AuthSession

    make_user(saas_db, "disable-mfa@example.com")
    h = login(client, "disable-mfa@example.com")
    _secret, recovery = _enable_totp(client, h)
    saas_db.expire_all()
    assert saas_db.query(AuthSession).one().mfa_at is not None
    r = client.post("/api/me/mfa/totp/disable", json={"code": recovery[0]}, headers=csrf(client))
    assert r.status_code == 200, r.text
    saas_db.expire_all()
    assert saas_db.query(AuthSession).one().mfa_at is None


# ---- #162 verify POST must not silently replace another signed-in user -------------------------------

def test_verify_post_does_not_replace_other_signed_in_user(client, core, saas_db):
    assert _signup(client, "verify-owner@example.com").status_code == 201
    token = outbox_link("/auth/verify/")
    su = client.cookies.get("su")
    make_user(saas_db, "verify-other@example.com")
    login(client, "verify-other@example.com")  # clears cookies, incl. su
    client.cookies.set("su", su)               # same-browser signup cookie restored
    page = client.get(f"/auth/verify/{token}")
    assert "another account" in page.text  # surfaced, like the magic-link page
    r = client.post(f"/auth/verify/{token}", headers=csrf(client), follow_redirects=False)
    assert client.get("/api/me").json()["email"] == "verify-other@example.com"  # session NOT replaced
    assert r.status_code == 200  # refusal page, token unconsumed
    # Same-browser signup verify (no other session) still signs the owner in: covered by
    # test_signup_then_verify_logs_in_same_browser_and_grants_free_credits in test_auth_flows.


# ---- #163 suspended magic -> account_disabled --------------------------------------------------------

def test_suspended_magic_link_says_account_disabled(client, core, saas_db):
    from saas.auth import service
    from saas.models.core import User

    u = make_user(saas_db, "suspended-magic@example.com")
    raw = service.issue_email_token(saas_db, u, "magic")
    saas_db.commit()
    u.status = "suspended"
    saas_db.commit()
    r = client.get(f"/auth/magic/{raw}", follow_redirects=False)
    assert r.headers["location"] == "/login?error=account_disabled"
    r = client.post(f"/auth/magic/{raw}", follow_redirects=False)
    assert r.headers["location"] == "/login?error=account_disabled"


# ---- #164 existing-account signup mints no VALID su binding ------------------------------------------

def test_existing_account_signup_mints_no_valid_su_binding(client, core, saas_db):
    assert _signup(client, "su-leak@example.com").status_code == 201  # new account: valid su + verify mail
    token = outbox_link("/auth/verify/")
    client.cookies.clear()  # attacker's browser
    r = _signup(client, "su-leak@example.com")  # existing account
    assert r.status_code == 201 and client.cookies.get("su")  # cookie present (indistinguishable shape)...
    res = client.post(f"/auth/verify/{token}", follow_redirects=False)
    assert res.headers["location"] == "/login?verified=1"  # ...but grants no sign-in
    assert not client.cookies.get("sid")


# ---- #165 same-password rejection ---------------------------------------------------------------------

def test_same_password_rejected_on_change_and_reset(client, core, saas_db):
    make_user(saas_db, "samepw@example.com")
    h = login(client, "samepw@example.com")
    r = client.post("/api/me/password", json={"current_password": PASSWORD, "new_password": PASSWORD}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "same_password"
    assert client.post("/auth/forgot", json={"email": "samepw@example.com", **form_fields()},
                       headers=csrf(client)).json() == {"ok": True}
    token = outbox_link("/reset/")
    r = client.post("/auth/reset", json={"token": token, "password": PASSWORD}, headers=csrf(client))
    assert r.status_code == 400 and r.json()["error"] == "same_password"
    # The reset link is not burned by the refusal: a different password still works.
    r = client.post("/auth/reset", json={"token": token, "password": "Brand-New-Passphrase-77"}, headers=csrf(client))
    assert r.status_code == 200, r.text
