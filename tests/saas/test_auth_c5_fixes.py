"""Cycle-5 auth fixes #200-#203: issue-by-issue regression tests."""
from __future__ import annotations

import base64
import hashlib
import json
import time

import pytest

from core_fixtures import PASSWORD, core, csrf, form_fields, login, make_user, outbox_link  # noqa: F401


def _id_token(claims):
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"


# ---- #200 password change voids outstanding magic/reset tokens ---------------------------------------

def test_change_password_voids_outstanding_magic_and_reset_tokens(client, core, saas_db):
    make_user(saas_db, "pwchange@example.com")
    h = login(client, "pwchange@example.com")
    assert client.post("/auth/magic", json={"email": "pwchange@example.com", **form_fields()},
                       headers=h).json() == {"ok": True}
    magic_token = outbox_link("/auth/magic/")
    assert client.post("/auth/forgot", json={"email": "pwchange@example.com", **form_fields()},
                       headers=h).json() == {"ok": True}
    reset_token = outbox_link("/reset/")
    r = client.post("/api/me/password",
                    json={"current_password": PASSWORD, "new_password": "Brand-New-Passphrase-77"}, headers=h)
    assert r.status_code == 200, r.text
    client.cookies.clear()
    # pre-change magic link is dead on both GET and POST
    r = client.get(f"/auth/magic/{magic_token}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?error=link_expired"
    r = client.post(f"/auth/magic/{magic_token}", follow_redirects=False)
    assert r.headers["location"] == "/login?error=link_expired"
    assert client.get("/api/me").status_code == 401
    # pre-change reset link cannot set the password again
    r = client.post("/auth/reset", json={"token": reset_token, "password": "Another-Passphrase-88"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_token"
    # the new password works, the old one does not
    assert client.post("/auth/login", json={"email": "pwchange@example.com", "password": PASSWORD,
                                            **form_fields()}).status_code == 401
    r = client.post("/auth/login", json={"email": "pwchange@example.com", "password": "Brand-New-Passphrase-77",
                                         **form_fields()})
    assert r.status_code == 200, r.text


# ---- #201 unmatched-payment event stores no raw email; deletion scrubs legacy rows -------------------

def test_unmatched_payment_event_hashes_email(client, core, saas_db):
    from saas.billing import webhooks
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent

    assert webhooks._unmatched_payment(saas_db, "stripe", "cs_unmatched_1", "checkout.session.completed",
                                       "Payer@Example.com", {"id": "cs_unmatched_1"})[0] == "deferred"
    saas_db.commit()
    ev = saas_db.query(SecurityEvent).filter_by(kind="payment_unmatched_captured").one()
    assert "payer@example.com" not in json.dumps(ev.detail).lower()
    bucket = "acct:" + hashlib.sha256(b"payer@example.com").hexdigest()[:32]
    assert ev.detail == {"provider": "stripe", "ref": "cs_unmatched_1", "email_hash": bucket}
    assert saas_db.query(PendingClaim).one().email == "payer@example.com"  # operator still sees the claim


def test_delete_scrubs_email_from_security_event_detail(client, core, saas_db):
    from saas.models.core import User
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "payer@example.com")
    h = login(client, "payer@example.com")
    saas_db.add_all([
        SecurityEvent(kind="payment_unmatched_captured", severity="high",
                      detail={"provider": "stripe", "ref": "cs_legacy", "email": "payer@example.com"}),
        SecurityEvent(kind="payment_unmatched_captured", severity="high",
                      detail={"provider": "stripe", "ref": "cs_other", "email": "someone@example.com"}),
    ])
    saas_db.commit()
    r = client.post("/api/me/delete", json={"confirm": "DELETE"}, headers=h)
    assert r.status_code == 200, r.text
    saas_db.expire_all()
    rows = saas_db.query(SecurityEvent).filter_by(kind="payment_unmatched_captured").all()
    by_ref = {e.detail["ref"]: e.detail for e in rows}
    assert by_ref["cs_legacy"]["email"] == f"deleted-{u.id}@deleted.invalid"
    assert "payer@example.com" not in json.dumps(by_ref["cs_legacy"])
    assert by_ref["cs_other"]["email"] == "someone@example.com"  # other people's rows untouched
    assert saas_db.get(User, u.id).email != "payer@example.com"


# ---- #202 magic POST refuses to swap a different signed-in account ----------------------------------

def test_magic_post_refuses_other_signed_in_account(client, core, saas_db):
    from saas.auth import service
    from saas.models.core import EmailToken

    owner = make_user(saas_db, "magic-a@example.com")
    make_user(saas_db, "magic-b@example.com")
    raw = service.issue_email_token(saas_db, owner, "magic")
    saas_db.commit()
    login(client, "magic-b@example.com")
    h = csrf(client)
    r = client.post(f"/auth/magic/{raw}", headers=h, follow_redirects=False)
    assert r.status_code == 200 and "another account" in r.text, r.text
    assert client.get("/api/me").json()["email"] == "magic-b@example.com"
    saas_db.expire_all()
    assert saas_db.query(EmailToken).filter(EmailToken.user_id == owner.id).one().used_at is None  # unconsumed
    # the link still works once the other account signs out
    assert client.post("/auth/logout", headers=h).status_code == 200
    r = client.post(f"/auth/magic/{raw}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app"
    assert client.get("/api/me").json()["email"] == "magic-a@example.com"


# ---- #203 id_token claim type strictness -------------------------------------------------------------

def test_validate_id_token_rejects_malformed_claim_types(core, monkeypatch):
    from saas.auth import google
    from saas.auth.errors import ApiError

    monkeypatch.setattr(core, "google_client_id", "cid")
    good = {"iss": "accounts.google.com", "aud": "cid", "sub": "1", "email": "a@b.com", "email_verified": True,
            "iat": time.time(), "exp": time.time() + 600, "nonce": "n1"}
    assert google.validate_id_token(_id_token(good), nonce="n1")["sub"] == "1"
    assert google.validate_id_token(_id_token({**good, "email_verified": "true"}), nonce="n1")["sub"] == "1"
    no_iat = {k: v for k, v in good.items() if k != "iat"}
    for claims in ({**good, "iat": "not-a-number"}, {**good, "iat": True}, {**good, "iat": float("nan")},
                   {**good, "iat": time.time() + 3600}, no_iat,
                   {**good, "email_verified": "false"}, {**good, "email_verified": 1},
                   {**good, "email_verified": False}, {**good, "email_verified": None}):
        with pytest.raises(ApiError) as exc:
            google.validate_id_token(_id_token(claims), nonce="n1")
        assert exc.value.status == 400 and exc.value.code in ("oauth_token", "oauth_unverified_email")
