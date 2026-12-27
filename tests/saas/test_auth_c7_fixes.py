"""Cycle-7 auth fixes #235-#240: issue-by-issue regression tests."""
from __future__ import annotations

import base64
import json
import time
from urllib.parse import parse_qs, urlparse

import pyotp
import pytest

from core_fixtures import PASSWORD, core, csrf, form_fields, login, make_user, outbox_link  # noqa: F401

CID = "cid.apps.googleusercontent.com"


def _id_token(claims):
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"


def _google_round_trip(client, monkeypatch, core, *, email, sub):
    from saas.auth import google

    monkeypatch.setattr(core, "google_client_id", CID)
    monkeypatch.setattr(core, "google_client_secret", "secret")
    r = client.get("/auth/google/start", follow_redirects=False)
    assert r.status_code == 303, r.text
    q = parse_qs(urlparse(r.headers["location"]).query)
    claims = {"iss": "https://accounts.google.com", "aud": CID, "sub": sub, "email": email,
              "email_verified": True, "exp": time.time() + 600, "iat": time.time(),
              "nonce": q["nonce"][0], "name": "G User"}
    monkeypatch.setattr(google, "exchange_code", lambda code, verifier, client=None: {"id_token": _id_token(claims)})
    return client.get(f"/auth/google/callback?state={q['state'][0]}&code=abc", follow_redirects=False)


def _signup(client, email, password=PASSWORD, **extra):
    return client.post("/auth/signup", json={"email": email, "password": password, "name": "Test", **form_fields(),
                                             **extra})


def _delete(saas_db, user):
    from saas.auth import service

    service.delete_account(saas_db, user)
    saas_db.commit()
    saas_db.expire_all()


# ---- #235 canonical rows are all evaluated; any non-active match refuses ----------------------------

def test_suspended_alias_refused_when_an_active_alias_also_matches(client, core, monkeypatch, saas_db):
    from saas.models.core import AuthSession, Identity, User

    active = make_user(saas_db, "j.doe@gmail.com")
    suspended = make_user(saas_db, "jdoe+alt@gmail.com")
    suspended.status = "suspended"
    saas_db.commit()
    r = _google_round_trip(client, monkeypatch, core, email="jdoe@gmail.com", sub="g-multi")
    assert r.status_code == 303 and r.headers["location"] == "/login?error=account_unavailable", r.headers.get("location")
    saas_db.expire_all()
    assert saas_db.query(User).count() == 2
    assert saas_db.get(User, active.id).status == "active"
    assert saas_db.get(User, suspended.id).status == "suspended"
    assert saas_db.query(Identity).count() == 0 and saas_db.query(AuthSession).count() == 0
    assert client.get("/api/me").status_code == 401


def test_suspended_alias_not_hidden_behind_five_unverified_alias_rows(client, core, monkeypatch, saas_db):
    from saas.models.core import AuthSession, Identity, User

    for i in range(5):
        make_user(saas_db, f"jdoe+x{i}@gmail.com", verified=False, password="Brand-New-Passphrase-77")
    suspended = make_user(saas_db, "j.doe@gmail.com")
    suspended.status = "suspended"
    saas_db.commit()
    r = _google_round_trip(client, monkeypatch, core, email="jdoe@gmail.com", sub="g-limit")
    assert r.status_code == 303 and r.headers["location"] == "/login?error=account_unavailable", r.headers.get("location")
    saas_db.expire_all()
    assert saas_db.query(User).count() == 6
    assert saas_db.query(User).filter(User.email == "jdoe@gmail.com").count() == 0
    assert saas_db.query(Identity).count() == 0 and saas_db.query(AuthSession).count() == 0


def test_second_qualifying_active_alias_is_not_hidden_by_limit_5(core, saas_db):
    from saas.auth import service
    from saas.models.core import User

    for i in range(4):
        make_user(saas_db, f"jdoe+u{i}@gmail.com", verified=False, password="Brand-New-Passphrase-77")
    make_user(saas_db, "j.doe@gmail.com")
    make_user(saas_db, "jdoe+x@gmail.com")
    assert saas_db.query(User).count() == 6
    # Two active qualifiers are ambiguous -> None (pre-existing active-only ambiguity behaviour, unchanged).
    assert service.find_user_for_google(saas_db, "jdoe@gmail.com") is None


# ---- #236 non-Gmail +tag Google refusal and password-signup canonical non-active refusal ------------

def test_non_gmail_suspended_account_refused_through_plus_tag_google_alias(client, core, monkeypatch, saas_db):
    from saas.models.core import AuthSession, Identity, User

    u = make_user(saas_db, "alice@example.com")
    u.status = "suspended"
    saas_db.commit()
    r = _google_round_trip(client, monkeypatch, core, email="alice+alt@example.com", sub="g-n2")
    assert r.status_code == 303 and r.headers["location"] == "/login?error=account_unavailable", r.headers.get("location")
    saas_db.expire_all()
    assert saas_db.query(User).count() == 1 and saas_db.get(User, u.id).status == "suspended"
    assert saas_db.query(Identity).count() == 0 and saas_db.query(AuthSession).count() == 0
    assert client.get("/api/me").status_code == 401


def test_active_non_gmail_plus_tag_google_signin_still_creates_as_before(client, core, monkeypatch, saas_db):
    from saas.models.core import User

    make_user(saas_db, "bob@example.com")
    r = _google_round_trip(client, monkeypatch, core, email="bob+alt@example.com", sub="g-control")
    assert r.status_code == 303 and r.headers["location"] == "/app?welcome=1", r.headers.get("location")
    saas_db.expire_all()
    assert saas_db.query(User).count() == 2
    assert saas_db.query(User).filter(User.email == "bob+alt@example.com").count() == 1
    assert client.get("/api/me").status_code == 200


@pytest.mark.parametrize("stored,alias", [
    ("jdoe@gmail.com", "j.doe@gmail.com"),
    ("alice@example.com", "Alice+Alt@Example.com"),
])
def test_suspended_alias_password_signup_gets_existing_account_response(client, core, saas_db, stored, alias):
    from saas.auth import mailer
    from saas.models.core import EmailToken, User

    u = make_user(saas_db, stored)
    u.status = "suspended"
    saas_db.commit()
    mailer.outbox.clear()
    r = _signup(client, alias, password="Brand-New-Passphrase-77")
    assert r.status_code == 201 and r.json() == {"ok": True, "verify_required": True}
    assert saas_db.query(User).count() == 1
    assert saas_db.query(User).filter(User.email == alias.lower()).count() == 0
    assert saas_db.query(EmailToken).count() == 0
    assert not mailer.outbox  # non-active existing account never gets the account-exists mail
    su = r.cookies.get("su")
    assert su and su.split(".")[-1] == "A" * 32  # #164 decoy cookie, indistinguishable from exact existing
    # Exact-spelling duplicate signup has the same response shape.
    r2 = _signup(client, stored, password="Brand-New-Passphrase-77")
    assert r2.status_code == r.status_code and r2.json() == r.json()
    assert r2.cookies.get("su") and r2.cookies["su"].split(".")[-1] == "A" * 32
    assert saas_db.query(User).count() == 1


def test_active_canonical_alias_password_signup_still_creates(client, core, saas_db):
    from saas.models.core import User

    make_user(saas_db, "active@gmail.com")
    r = _signup(client, "a.c.tive+new@gmail.com", password="Brand-New-Passphrase-77")
    assert r.status_code == 201 and r.json() == {"ok": True, "verify_required": True}
    saas_db.expire_all()
    assert saas_db.query(User).count() == 2
    assert saas_db.query(User).filter(User.email == "a.c.tive+new@gmail.com").count() == 1
    assert outbox_link("/auth/verify/")  # a real verify link was mailed for the new alias account


# ---- #237 Google pre-hijack takeover wipes squatted TOTP factors and challenges ---------------------

def test_google_takeover_wipes_squatted_totp_recovery_codes_and_challenges(client, core, monkeypatch, saas_db):
    from saas.models.core import MfaChallenge, RecoveryCode, TotpSecret, User

    u = make_user(saas_db, "victim@example.com", verified=False)
    h = login(client, "victim@example.com")
    r = client.post("/api/me/mfa/totp/setup", headers=h)
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    r = client.post("/api/me/mfa/totp/confirm", json={"code": pyotp.TOTP(secret).now()}, headers=csrf(client))
    assert r.status_code == 200 and len(r.json()["recovery_codes"]) > 0
    # Mint a pending MFA challenge as the squatter.
    client.cookies.clear()
    r = client.post("/auth/login", json={"email": "victim@example.com", "password": PASSWORD, **form_fields()})
    assert r.status_code == 200 and r.json().get("mfa_required") is True, r.text
    assert saas_db.query(TotpSecret).count() == 1
    assert saas_db.query(RecoveryCode).count() > 0
    assert saas_db.query(MfaChallenge).filter(MfaChallenge.user_id == u.id).count() == 1

    client.cookies.clear()
    r = _google_round_trip(client, monkeypatch, core, email="victim@example.com", sub="g-owner")
    assert r.status_code == 303, r.text
    assert r.headers["location"] in ("/app", "/app?welcome=1") and "mfa" not in r.headers["location"], r.headers.get("location")
    saas_db.expire_all()
    owner = saas_db.get(User, u.id)
    assert owner.status == "active" and owner.email_verified_at is not None and owner.password_hash is None
    assert saas_db.query(TotpSecret).filter(TotpSecret.user_id == u.id).count() == 0
    assert saas_db.query(RecoveryCode).filter(RecoveryCode.user_id == u.id).count() == 0
    assert saas_db.query(MfaChallenge).filter(MfaChallenge.user_id == u.id).count() == 0
    assert client.get("/api/me").status_code == 200


# ---- #238/#239 deletion scrub: alias-aware, key-aware, boundary-aware -------------------------------

def test_delete_scrub_alias_spelled_email_fields_and_pending_claim_rows(core, saas_db):
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "jdoe@gmail.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([
        SecurityEvent(kind="alias_fields", severity="low", detail={
            "supporter_email": "J.Doe@Gmail.com", "email": "JDOE+alt@googlemail.com",
            "note": "from j.doe@gmail.com", "list": ["J.Doe+clips@Gmail.com"]}),
        PendingClaim(provider="bmc", external_id="pay:claimed_alias", email="joe.other@gmail.com",
                     event_type="one_off", claimed_by=u.id,
                     payload={"supporter_email": "J.Doe@Gmail.com", "note": "from j.doe@gmail.com",
                              "deep": [{"email": "jdoe+alt@googlemail.com"}]}, status="claimed"),
        PendingClaim(provider="bmc", external_id="pay:unclaimed_alias", email="j.doe@gmail.com",
                     event_type="one_off", status="pending",
                     payload={"supporter_email": "J.Doe@Gmail.com", "note": "from j.doe@gmail.com"}),
        PendingClaim(provider="bmc", external_id="pay:other", email="other@example.com",
                     event_type="one_off", status="pending",
                     payload={"email": "other@example.com", "note": "keep"}),
    ])
    saas_db.commit()
    _delete(saas_db, u)

    ev = saas_db.query(SecurityEvent).filter_by(kind="alias_fields").one()
    assert ev.detail == {"supporter_email": anon, "email": anon, "note": f"from {anon}", "list": [anon]}
    claimed = saas_db.query(PendingClaim).filter_by(external_id="pay:claimed_alias").one()
    assert claimed.email == anon
    assert claimed.payload == {"supporter_email": anon, "note": f"from {anon}", "deep": [{"email": anon}]}
    unclaimed = saas_db.query(PendingClaim).filter_by(external_id="pay:unclaimed_alias").one()
    assert unclaimed.email == anon
    assert unclaimed.payload == {"supporter_email": anon, "note": f"from {anon}"}
    other = saas_db.query(PendingClaim).filter_by(external_id="pay:other").one()
    assert other.email == "other@example.com" and other.payload == {"email": "other@example.com", "note": "keep"}
    for row in saas_db.query(SecurityEvent).all():
        assert "jdoe" not in json.dumps(row.detail).lower().replace("deleted-", "")


def test_delete_scrub_non_gmail_plus_tag_alias_in_claim_and_event(core, saas_db):
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "alice+news@example.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([
        SecurityEvent(kind="n5_ev", severity="low",
                      detail={"email": "alice+other@example.com", "note": "ref alice+other@example.com"}),
        PendingClaim(provider="bmc", external_id="pay:n5", email="alice+other@example.com", event_type="one_off",
                     payload={"support_email": "alice+other@example.com", "note": "ref Alice+Other@Example.com",
                              "email": "Alice@Example.com"}, status="pending"),
    ])
    saas_db.commit()
    _delete(saas_db, u)
    ev = saas_db.query(SecurityEvent).filter_by(kind="n5_ev").one()
    assert ev.detail == {"email": anon, "note": f"ref {anon}"}
    claim = saas_db.query(PendingClaim).filter_by(external_id="pay:n5").one()
    assert claim.email == anon
    assert claim.payload == {"support_email": anon, "note": f"ref {anon}", "email": anon}


def test_delete_scrub_traverses_and_rewrites_dict_keys(core, saas_db):
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "ann@example.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    make_user(saas_db, "keep@example.com")
    saas_db.add_all([
        SecurityEvent(kind="key_only", severity="low", detail={"ann@example.com": "seen"}),
        SecurityEvent(kind="key_nested", severity="low",
                      detail={"note": "x", "ann@example.com": {"ann@example.com": "inner"},
                              "text key ann@example.com": 1, "other@example.com": "keep"}),
    ])
    saas_db.commit()
    _delete(saas_db, u)
    key_only = saas_db.query(SecurityEvent).filter_by(kind="key_only").one()
    assert key_only.detail == {anon: "seen"}
    nested = saas_db.query(SecurityEvent).filter_by(kind="key_nested").one()
    assert nested.detail == {"note": "x", anon: {anon: "inner"},
                             f"text key {anon}": 1, "other@example.com": "keep"}
    for ev in saas_db.query(SecurityEvent).all():
        assert "ann@example.com" not in json.dumps(ev.detail)


def test_delete_scrub_gmail_alias_used_as_dict_key(core, saas_db):
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "jdoe@gmail.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([
        SecurityEvent(kind="gkey", severity="low", detail={"J.Doe@Gmail.com": "seen"}),
        SecurityEvent(kind="gkey_collide", severity="low",
                      detail={"J.Doe@Gmail.com": "a", "jdoe+alt@gmail.com": "b"}),
    ])
    saas_db.commit()
    _delete(saas_db, u)
    ev = saas_db.query(SecurityEvent).filter_by(kind="gkey").one()
    assert ev.detail == {anon: "seen"}
    collide = saas_db.query(SecurityEvent).filter_by(kind="gkey_collide").one()
    assert len(collide.detail) == 1 and list(collide.detail) == [anon]  # colliding alias keys merge under anon


def test_delete_scrub_boundary_does_not_corrupt_longer_addresses(core, saas_db):
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "an@gmail.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    make_user(saas_db, "johan@gmail.com")
    saas_db.add_all([
        SecurityEvent(kind="neighbour_only", severity="low",
                      detail={"email": "johan@gmail.com", "note": "invite to johan@gmail.com"}),
        SecurityEvent(kind="boundary_mixed", severity="low", detail={
            "email": "johan@gmail.com", "note": "invite to johan@gmail.com",
            "list": ["xan@gmail.com", "an@gmail.com.evil", "an@gmail.com.au", "mail an@gmail.com.", "an@gmail.com"]}),
    ])
    saas_db.commit()
    _delete(saas_db, u)
    only = saas_db.query(SecurityEvent).filter_by(kind="neighbour_only").one()
    assert only.detail == {"email": "johan@gmail.com", "note": "invite to johan@gmail.com"}
    mixed = saas_db.query(SecurityEvent).filter_by(kind="boundary_mixed").one()
    assert mixed.detail == {
        "email": "johan@gmail.com", "note": "invite to johan@gmail.com",
        "list": ["xan@gmail.com", "an@gmail.com.evil", "an@gmail.com.au", f"mail {anon}.", anon]}


def test_delete_scrub_removes_alias_spelled_seen_signals_and_email_bans(core, saas_db):
    from saas.models.security import Ban, SeenSignal

    u = make_user(saas_db, "jdoe@gmail.com")
    saas_db.add_all([
        SeenSignal(kind="email", value="J.Doe@Gmail.com", subject_kind="visitor", subject_id="v_other"),
        SeenSignal(kind="email", value="jdoe+x@googlemail.com", subject_kind="user", subject_id="u_other"),
        SeenSignal(kind="email", value="other@gmail.com", subject_kind="visitor", subject_id="v_other"),
        Ban(kind="email", value="j.doe@gmail.com"),
        Ban(kind="email", value="other@example.com"),
    ])
    saas_db.commit()
    _delete(saas_db, u)
    assert sorted(s.value for s in saas_db.query(SeenSignal).filter(SeenSignal.kind == "email").all()) == \
        ["other@gmail.com"]
    assert sorted(b.value for b in saas_db.query(Ban).filter(Ban.kind == "email").all()) == ["other@example.com"]


# ---- #240 validate_id_token: finite iat and non-empty string sub ------------------------------------

def test_validate_id_token_rejects_negative_inf_iat_and_non_string_sub(core, monkeypatch):
    from saas.auth import google
    from saas.auth.errors import ApiError

    monkeypatch.setattr(core, "google_client_id", "cid")
    good = {"iss": "accounts.google.com", "aud": "cid", "sub": "1", "email": "a@b.com", "email_verified": True,
            "iat": time.time(), "exp": time.time() + 600, "nonce": "n1"}
    assert google.validate_id_token(_id_token(good), nonce="n1")["sub"] == "1"
    bad_claims = ({**good, "iat": float("-inf")}, {**good, "iat": float("inf")},
                  {**good, "sub": ["x"]}, {**good, "sub": 42}, {**good, "sub": {"x": 1}},
                  {**good, "sub": ""}, {**good, "sub": None})
    for claims in bad_claims:
        with pytest.raises(ApiError) as exc:
            google.validate_id_token(_id_token(claims), nonce="n1")
        assert exc.value.status == 400 and exc.value.code == "oauth_token", (claims, exc.value.code)
