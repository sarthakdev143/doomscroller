"""Cycle-6 auth fixes #219, #211, #220, #221, #222: issue-by-issue regression tests."""
from __future__ import annotations

import base64
import json
import threading
import time
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from core_fixtures import core, csrf, make_user  # noqa: F401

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


# ---- #219 suspended/banned Gmail account must not re-enter as a fresh active account ----------------

@pytest.mark.parametrize("stored", ["j.doe@gmail.com", "j.doe+saas@gmail.com"])
def test_suspended_gmail_account_is_refused_through_its_alias(client, core, monkeypatch, saas_db, stored):
    from saas.models.core import AuthSession, Identity, User

    u = make_user(saas_db, stored)
    u.status = "suspended"
    saas_db.commit()
    r = _google_round_trip(client, monkeypatch, core, email="jdoe@gmail.com", sub="g-jdoe")
    assert r.status_code == 303 and r.headers["location"] == "/login?error=account_unavailable", r.headers.get("location")
    saas_db.expire_all()
    assert saas_db.query(User).count() == 1
    assert saas_db.query(Identity).count() == 0 and saas_db.query(AuthSession).count() == 0
    assert saas_db.get(User, u.id).status == "suspended"
    assert client.get("/api/me").status_code == 401


def test_suspended_unverified_alias_account_is_not_taken_over(client, core, monkeypatch, saas_db):
    from saas.models.core import User

    u = make_user(saas_db, "j.doe@gmail.com", verified=False)
    u.status = "suspended"
    saas_db.commit()
    old_hash = u.password_hash
    r = _google_round_trip(client, monkeypatch, core, email="jdoe@gmail.com", sub="g-jdoe-u")
    assert r.headers["location"] == "/login?error=account_unavailable", r.headers.get("location")
    saas_db.expire_all()
    gone = saas_db.get(User, u.id)
    assert gone.status == "suspended" and gone.email_verified_at is None and gone.password_hash == old_hash
    assert saas_db.query(User).count() == 1


def test_exact_suspended_account_still_refused_unchanged(client, core, monkeypatch, saas_db):
    from saas.models.core import User

    u = make_user(saas_db, "jdoe@gmail.com")
    u.status = "suspended"
    saas_db.commit()
    r = _google_round_trip(client, monkeypatch, core, email="jdoe@gmail.com", sub="g-exact")
    assert r.headers["location"] == "/login?error=account_unavailable", r.headers.get("location")
    saas_db.expire_all()
    assert saas_db.query(User).count() == 1 and saas_db.get(User, u.id).status == "suspended"


def test_active_verified_alias_still_links_and_signs_in(client, core, monkeypatch, saas_db):
    from saas.models.core import Identity, User

    u = make_user(saas_db, "j.doe+clips@gmail.com")
    r = _google_round_trip(client, monkeypatch, core, email="jdoe@gmail.com", sub="g-active-alias")
    assert r.headers["location"] == "/app", r.headers.get("location")
    saas_db.expire_all()
    assert saas_db.query(User).count() == 1
    assert saas_db.query(Identity).filter_by(user_id=u.id, subject="g-active-alias").count() == 1


# ---- #211/#220 deletion scrub: exact prefilter + every shape/substring, other users untouched -----

def _delete(saas_db, user):
    from saas.auth import service

    service.delete_account(saas_db, user)
    saas_db.commit()
    saas_db.expire_all()


def test_delete_scrub_does_not_touch_like_wildcard_neighbours(core, saas_db):
    from saas.models.security import SecurityEvent

    victim = make_user(saas_db, "a_b@example.com")
    pct = make_user(saas_db, "pro%m@example.com")
    saas_db.add_all([
        SecurityEvent(kind="payment_unmatched_captured", severity="high", detail={"email": "a_b@example.com"}),
        SecurityEvent(kind="payment_unmatched_captured", severity="high", detail={"email": "axb@example.com"}),
        SecurityEvent(kind="payment_unmatched_captured", severity="high", detail={"email": "pro%m@example.com"}),
        SecurityEvent(kind="payment_unmatched_captured", severity="high", detail={"email": "proXXm@example.com"}),
    ])
    saas_db.commit()
    _delete(saas_db, victim)
    _delete(saas_db, pct)
    rows = saas_db.query(SecurityEvent).filter_by(kind="payment_unmatched_captured").all()
    emails = sorted(e.detail["email"] for e in rows)
    assert "axb@example.com" in emails and "proXXm@example.com" in emails  # neighbours untouched
    for e in rows:
        if e.detail["email"] in ("axb@example.com", "proXXm@example.com"):
            continue
        assert e.detail["email"].startswith("deleted-") and e.detail["email"].endswith("@deleted.invalid")


def test_delete_scrub_covers_substrings_and_every_json_shape(core, saas_db):
    from saas.models.core import User
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "mix_ed@example.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    rows = [
        SecurityEvent(kind="k_text", severity="low", detail="mix_ed@example.com"),
        SecurityEvent(kind="k_dict", severity="low",
                      detail={"note": "contact mix_ed@example.com for refund", "email": "mix_ed@example.com"}),
        SecurityEvent(kind="k_list", severity="low",
                      detail=["MIX_ED@example.com", {"deep": [{"note": "cc mix_ed@example.com please"}]}]),
        SecurityEvent(kind="k_other", severity="low", detail={"email": "other@example.com"}),
    ]
    saas_db.add_all(rows)
    saas_db.commit()
    _delete(saas_db, u)
    by_kind = {e.kind: e.detail for e in saas_db.query(SecurityEvent).filter(SecurityEvent.kind.like("k_%")).all()}
    assert by_kind["k_text"] == anon
    assert by_kind["k_dict"] == {"note": f"contact {anon} for refund", "email": anon}
    assert by_kind["k_list"] == [anon, {"deep": [{"note": f"cc {anon} please"}]}]
    assert by_kind["k_other"] == {"email": "other@example.com"}
    assert saas_db.get(User, u.id).email == anon
    for e in saas_db.query(SecurityEvent).all():
        assert "mix_ed@example.com" not in json.dumps(e.detail).lower()


def test_delete_scrub_replaces_canonical_alias_and_pending_claim_notes(core, saas_db):
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "j.doe+clips@gmail.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([
        SecurityEvent(kind="alias_ev", severity="low",
                      detail={"note": "google form jdoe@gmail.com seen", "email": "jdoe@gmail.com"}),
        PendingClaim(provider="bmc", external_id="pay:alias", email="jdoe@gmail.com", event_type="one_off",
                     payload={"supporter_email": "jdoe@gmail.com", "note": "from JDOE@gmail.com"}, status="pending"),
    ])
    saas_db.commit()
    _delete(saas_db, u)
    ev = saas_db.query(SecurityEvent).filter_by(kind="alias_ev").one()
    assert ev.detail == {"note": f"google form {anon} seen", "email": anon}
    claim = saas_db.query(PendingClaim).filter_by(external_id="pay:alias").one()
    assert claim.email == anon
    assert claim.payload == {"supporter_email": anon, "note": f"from {anon}"}


# ---- #221 validate_id_token claim type strictness --------------------------------------------------

def test_validate_id_token_rejects_exp_nan_inf_bool_and_non_dict_payload(core, monkeypatch):
    from saas.auth import google
    from saas.auth.errors import ApiError

    monkeypatch.setattr(core, "google_client_id", "cid")
    good = {"iss": "accounts.google.com", "aud": "cid", "sub": "1", "email": "a@b.com", "email_verified": True,
            "iat": time.time(), "exp": time.time() + 600, "nonce": "n1"}
    assert google.validate_id_token(_id_token(good), nonce="n1")["sub"] == "1"
    for bad in ({**good, "exp": float("nan")}, {**good, "exp": float("inf")},
                {**good, "exp": "not-a-number"}, {**good, "exp": None}):
        with pytest.raises(ApiError) as exc:
            google.validate_id_token(_id_token(bad), nonce="n1")
        assert exc.value.status == 400 and exc.value.code == "oauth_token"
    with pytest.raises(ApiError) as exc:  # a JSON true is not a numeric exp even when "in range"
        google.validate_id_token(_id_token({**good, "exp": True}), nonce="n1", now=0.0)
    assert exc.value.status == 400 and exc.value.code == "oauth_token"
    for payload in (["not", "a", "dict"], "a string", 42, None):
        with pytest.raises(ApiError) as exc:
            google.validate_id_token(_id_token(payload), nonce="n1")
        assert exc.value.status == 400 and exc.value.code == "oauth_token"


# ---- #222 API-key cap count-then-insert race -------------------------------------------------------

def test_parallel_key_creates_never_exceed_the_active_cap(core, tmp_path):
    from saas.auth import keys as keys_mod
    from saas.auth.errors import ApiError
    from saas.db import Base, _make_engine
    from saas.models.core import ApiKey, User

    eng = _make_engine(f"sqlite:///{(tmp_path / 'keys-race.db').as_posix()}")
    Base.metadata.create_all(eng)
    factory = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
    try:
        db = factory()
        try:
            user = make_user(db, "race@example.com", plan="studio")
            user_id = user.id
            for i in range(keys_mod.MAX_KEYS_PER_USER - 1):
                db.add(ApiKey(user_id=user_id, name=f"pre-{i}", prefix=f"dsk_live_pre{i:03d}",
                              secret_hash=f"{i:064d}", scopes=list(keys_mod.DEFAULT_SCOPES)))
            db.commit()
        finally:
            db.close()

        # Two connections, like two requests: both pass the first count before either inserts.
        barrier = threading.Barrier(2)
        counted = {"n": 0}
        count_lock = threading.Lock()

        def before(conn, cursor, statement, params, context, executemany):
            if statement.lstrip().upper().startswith("SELECT") and "FROM api_keys" in statement:
                with count_lock:
                    counted["n"] += 1
                    n = counted["n"]
                if n <= 2:
                    barrier.wait(timeout=15)

        event.listen(eng, "before_cursor_execute", before)
        results: list[object] = [None, None]

        def attempt(i):
            session = factory()
            try:
                keys_mod.create(session, session.get(User, user_id), f"race-{i}")
                session.commit()
                results[i] = "ok"
            except ApiError as exc:
                session.rollback()
                results[i] = exc.code
            except Exception as exc:  # surfaced in the assertion, never hidden
                session.rollback()
                results[i] = f"{type(exc).__name__}: {exc}"
            finally:
                session.close()

        threads = [threading.Thread(target=attempt, args=(i,)) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        assert not any(t.is_alive() for t in threads), "a key-create thread hung"
        assert sorted(map(str, results)) == ["ok", "too_many_keys"], results
        db = factory()
        try:
            live = (db.query(ApiKey).filter(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None)).count())
            assert live == keys_mod.MAX_KEYS_PER_USER
        finally:
            db.close()
    finally:
        eng.dispose()
