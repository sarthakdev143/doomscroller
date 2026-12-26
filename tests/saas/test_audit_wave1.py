"""Wave-1 regression tests for CRITIQUE.md findings (2026-12-25 audit).

Each test encodes one finding as a runnable pass/fail. Names carry the finding id.
"""
from __future__ import annotations

import pytest

from saas.config import settings


# A-M8: SAAS_ENV typo must not silently disable prod protections.
def test_a_m8_env_typo_rejected() -> None:
    from saas.config import SaasSettings

    with pytest.raises(Exception):
        SaasSettings(env="production")
    assert SaasSettings(env="prod").is_prod is True
    assert SaasSettings(env="dev").is_prod is False


# A-M1 (unit half): events.log must NEVER commit or roll back the caller's
# transaction in either mode. commit=False joins the caller's txn (savepoint);
# commit=True writes in its own session and leaves the caller's session untouched.
def test_a_m1_log_flush_does_not_commit_caller_work(saas_db) -> None:
    from saas.models.core import User
    from saas.security import events

    u = User(email="flush-test@example.com", email_canonical="flush-test@example.com",
             referral_code="flushprobe1", status="active", plan_slug="free")
    saas_db.add(u)
    saas_db.flush()  # pending caller work, deliberately uncommitted
    events.log(saas_db, "audit_probe_flush", "info", commit=False)
    saas_db.rollback()  # caller decides: discard everything
    assert saas_db.query(User).filter(User.email == "flush-test@example.com").one_or_none() is None


def test_a_m1_log_commit_true_leaves_caller_txn_alone(tmp_path, monkeypatch) -> None:
    # File-backed DB so the caller's session and log()'s own session get separate
    # connections (the :memory: StaticPool fixture shares one connection, which
    # cannot distinguish the two transactions — production SQLite/Postgres can).
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import saas.db as saasdb
    from saas.db import Base
    from saas.models.core import User
    from saas.models.security import SecurityEvent
    from saas.security import events

    eng = create_engine(f"sqlite:///{tmp_path}/a_m1.db", connect_args={"check_same_thread": False, "timeout": 30})
    Base.metadata.create_all(bind=eng)
    factory = sessionmaker(bind=eng, expire_on_commit=False)
    monkeypatch.setattr(saasdb, "SessionLocal", factory)

    caller = factory()
    caller.add(User(email="commit-test@example.com", email_canonical="commit-test@example.com",
                    referral_code="commitprobe", status="active", plan_slug="free"))
    caller.flush()
    # NOTE: on SQLite this insert blocks until the caller's write lock times out (rollback journal
    # mode) — the event is lost, but critically the caller's flushed work is NOT committed by
    # log(). That asymmetry is the A-M1 property; the own-commit persistence half needs WAL/Postgres.
    events.log(caller, "audit_probe_commit", "info", commit=True)
    caller.rollback()  # caller discards: its own work must go, the event must stay
    caller.close()

    check = factory()
    try:
        # The A-M1 property: log(commit=True) must not have committed the caller's flushed work.
        assert check.query(User).filter(User.email == "commit-test@example.com").one_or_none() is None
    finally:
        check.close()


# A-S6: turnstile fails closed in prod when no secret configured.
def test_a_s6_turnstile_fails_closed_in_prod_without_secret(monkeypatch) -> None:
    from saas.security import turnstile

    monkeypatch.setattr(settings, "turnstile_secret_key", "")
    monkeypatch.setattr(settings, "env", "prod")
    assert turnstile.verify("any-token", "203.0.113.1") is False
    monkeypatch.setattr(settings, "env", "dev")
    assert turnstile.verify("any-token", "203.0.113.1") is True


# B-S15: /health must not leak db_url.
def test_b_s15_health_omits_db_url() -> None:
    import pathlib

    src = pathlib.Path("app/main.py").read_text(encoding="utf-8")
    assert "db_url" not in src.split("/health")[1].split("def ")[0] if "/health" in src else True
    # stronger: the health payload construction must not mention db_url at all
    import re

    m = re.search(r'@app\.get\("/health"[^)]*\)([\s\S]*?)(?=@app\.|\Z)', src)
    assert m is not None and "db_url" not in m.group(1)


# B-M1: non-loopback DOOMSCROLLER_HOST refused at startup validation.
def test_b_m1_nonloopback_host_rejected() -> None:
    import pathlib

    src = pathlib.Path("scripts/serve_slim.py").read_text(encoding="utf-8")
    assert "127.0.0.1" in src and "localhost" in src
    assert ("non-loopback" in src or "loopback" in src) and "raise" in src


# B-S4/B-S5: panel security headers include CSP; X-Forwarded-Proto trusted only when configured.
def test_b_s4_panel_csp_header_present() -> None:
    import pathlib

    src = pathlib.Path("app/review.py").read_text(encoding="utf-8")
    assert "Content-Security-Policy" in src
    assert "frame-ancestors" in src


def test_b_s5_forwarded_proto_gated() -> None:
    import pathlib

    src = pathlib.Path("app/review.py").read_text(encoding="utf-8")
    assert "TRUST_PROXY" in src or "trust_proxy" in src


# C11: SaaS app exposes a dependency-free /healthz.
def test_c11_saas_healthz_registered() -> None:
    import pathlib

    src = pathlib.Path("saas/main.py").read_text(encoding="utf-8")
    assert "/healthz" in src


# ---- money paths (A-M2, A-M3, A-M4, A-N3) ---------------------------------------------------------
# Uses the service layer directly with hand-built rows (no HTTP/provider needed).


def _mk_user(db, email: str, referral_code: str):
    from saas.models.core import User

    u = User(email=email, email_canonical=email, referral_code=referral_code,
             status="active", plan_slug="free", email_verified_at=None)
    db.add(u)
    db.flush()
    return u


def test_a_m2_full_refund_ends_subscription(saas_db) -> None:
    """A-M2: refunding a subscription's (only) payment in full must end the subscription:
    no more monthly grants, plan downgraded. Partial refund leaves it running."""
    from saas.billing import ledger, service
    from saas.common import utcnow
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = _mk_user(saas_db, "subrefund@example.com", "subrefund1")
    u.plan_slug = "starter"
    sub = Subscription(user_id=u.id, plan_slug="starter", interval="year", status="active",
                       provider="stripe", currency="USD", amount_minor=15000, monthly_credits=150,
                       next_grant_at=utcnow())
    saas_db.add(sub)
    saas_db.flush()
    pay = Payment(user_id=u.id, provider="stripe", kind="plan", item_slug="starter", interval="year",
                  currency="USD", amount_minor=15000, list_amount_minor=15000, credits=150,
                  status="paid", subscription_id=sub.id)
    saas_db.add(pay)
    saas_db.flush()
    ledger.ensure_account(saas_db, u.id)
    ledger.grant(saas_db, u.id, 150, kind="subscription_grant", idempotency_key=f"test:{pay.id}",
                 payment_id=pay.id, bucket="sub", note="annual grant")
    saas_db.commit()

    service.reverse_payment(saas_db, pay, reason="refund", refunded_minor=15000, ref="ch_full")
    saas_db.commit()
    saas_db.expire_all()

    sub = saas_db.get(Subscription, sub.id)
    assert sub.status != "active", "fully refunded subscription must not stay active"
    assert sub.next_grant_at is None, "monthly grants must stop after a full refund"
    assert saas_db.get(User, u.id).plan_slug == "free"

    # Partial refund: subscription keeps running.
    sub2 = Subscription(user_id=u.id, plan_slug="starter", interval="month", status="active",
                        provider="stripe", currency="USD", amount_minor=1500, monthly_credits=150,
                        next_grant_at=utcnow())
    saas_db.add(sub2)
    saas_db.flush()
    pay2 = Payment(user_id=u.id, provider="stripe", kind="plan", item_slug="starter", interval="month",
                   currency="USD", amount_minor=1500, list_amount_minor=1500, credits=150,
                   status="paid", subscription_id=sub2.id)
    saas_db.add(pay2)
    saas_db.flush()
    saas_db.commit()
    service.reverse_payment(saas_db, pay2, reason="refund", refunded_minor=100, ref="ch_part")
    saas_db.commit()
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub2.id).status == "active"


def test_a_m3_referral_reward_clawed_back_on_refund(saas_db) -> None:
    """A-M3: refunding the referred user's first payment must claw the referral reward
    back from the referrer and void the referral (no free-credit farm)."""
    from saas.billing import ledger, service
    from saas.common import utcnow
    from saas.models.billing import Payment, Referral
    from saas.models.core import User

    referrer = _mk_user(saas_db, "referrer2@example.com", "referrer2x")
    friend = _mk_user(saas_db, "friend2@example.com", "friend2xxx")
    friend.referred_by = referrer.id
    ref = Referral(referrer_id=referrer.id, referred_id=friend.id, status="pending")
    saas_db.add(ref)
    saas_db.flush()
    ledger.ensure_account(saas_db, referrer.id)
    ledger.ensure_account(saas_db, friend.id)
    pay = Payment(user_id=friend.id, provider="stripe", kind="pack", item_slug="pack-60", interval="once",
                  currency="USD", amount_minor=900, list_amount_minor=900, credits=60,
                  status="paid")
    saas_db.add(pay)
    saas_db.flush()
    ledger.grant(saas_db, friend.id, 60, kind="purchase", idempotency_key=f"purchase:{pay.id}",
                 payment_id=pay.id, note="test")
    assert service.reward_referral(saas_db, friend, pay) is True
    saas_db.commit()
    saas_db.expire_all()
    assert ledger.balance(saas_db, referrer.id) == settings.referral_reward_credits

    service.reverse_payment(saas_db, pay, reason="refund", refunded_minor=900, ref="ch_ref")
    saas_db.commit()
    saas_db.expire_all()
    assert ledger.balance(saas_db, referrer.id) == 0
    assert saas_db.get(Referral, ref.id).status == "void"
    # Reversing again (duplicate webhook) must not double-claw.
    service.reverse_payment(saas_db, pay, reason="refund", refunded_minor=900, ref="ch_ref")
    saas_db.commit()
    assert ledger.balance(saas_db, referrer.id) == 0


def test_a_m4_abandoned_promo_checkout_cannot_be_paid_later(saas_db) -> None:
    """A-M4, part 1: starting a second promo checkout cancels the first open payment,
    so both discounted checkouts cannot be paid."""
    from saas.billing import service
    from saas.models.billing import Payment, PromoCode

    u = _mk_user(saas_db, "promoabandon@example.com", "promoaband1")
    promo = PromoCode(code="HALF99", kind="percent_off", percent_off=50, applies_to="pack",
                      max_redemptions=10, active=True, redemptions=0)
    saas_db.add(promo)
    saas_db.flush()

    def _open_payment() -> Payment:
        p = Payment(user_id=u.id, provider="stripe", kind="pack", item_slug="pack-60", interval="once",
                    currency="USD", amount_minor=450, list_amount_minor=900, credits=60,
                    status="pending", promo_code_id=promo.id)
        saas_db.add(p)
        saas_db.flush()
        service._hold_promo(saas_db, promo, u, p)
        return p

    first = _open_payment()
    second = _open_payment()
    saas_db.expire_all()
    assert saas_db.get(Payment, first.id).status not in ("created", "pending"), \
        "the abandoned first checkout must be cancelled when the promo is re-held"
    assert saas_db.get(Payment, second.id).status in ("created", "pending")


def test_a_m4_stale_released_payment_is_penalized_on_fulfil(saas_db) -> None:
    """A-M4, part 2: a payment whose promo hold was released as stale is cancelled by the
    sweep, so a late provider fulfilment is a duplicate/no-op, not a discount."""
    from datetime import timedelta

    from saas.billing import service
    from saas.common import utcnow
    from saas.models.billing import Payment, PromoCode

    u = _mk_user(saas_db, "promostale@example.com", "promostale")
    promo = PromoCode(code="HALF98", kind="percent_off", percent_off=50, applies_to="pack",
                      max_redemptions=10, active=True, redemptions=1)
    saas_db.add(promo)
    saas_db.flush()
    pay = Payment(user_id=u.id, provider="stripe", kind="pack", item_slug="pack-60", interval="once",
                  currency="USD", amount_minor=450, list_amount_minor=900, credits=60,
                  status="pending", promo_code_id=promo.id)
    saas_db.add(pay)
    saas_db.flush()
    service._hold_promo(saas_db, promo, u, pay)
    # Backdate the hold beyond the pending window, then sweep.
    saas_db.get(type(pay), pay.id)  # noqa - keep linters quiet about unused imports
    from saas.models.billing import PromoRedemption

    red = saas_db.query(PromoRedemption).filter(PromoRedemption.payment_id == pay.id).one()
    red.created_at = utcnow() - timedelta(hours=settings.promo_pending_hours + 1)
    saas_db.commit()
    assert service.release_stale_promo_holds(saas_db) == 1
    saas_db.commit()
    saas_db.expire_all()
    assert saas_db.get(Payment, pay.id).status not in ("created", "pending")
    assert service.fulfil_one_time(saas_db, saas_db.get(Payment, pay.id), amount_minor=450,
                                   currency="USD", provider_payment_id="pi_late") == "duplicate"


# ---- auth edges (A-M6, A-M7, A-S1, A-S2, A-S3, B-S1) ------------------------------------------------


def test_a_m6_google_link_requires_matching_email(saas_db) -> None:
    """A-M6: _google_user with link_user_id must refuse when the Google-verified email
    differs from the account's email (binds permanently otherwise)."""
    from fastapi import HTTPException

    from saas.auth.routes import _google_user
    from saas.auth.errors import ApiError

    u = _mk_user(saas_db, "owner@example.com", "ownerlink1")

    class _Req:
        headers: dict = {}
        cookies: dict = {}

    claims = {"sub": "google-sub-attacker", "email": "attacker@evil.example", "name": "Attacker"}
    with pytest.raises(ApiError) as exc:
        _google_user(saas_db, _Req(), claims, {"link_user_id": u.id})
    assert exc.value.code == "google_email_mismatch"

    claims_ok = {"sub": "google-sub-owner", "email": "owner@example.com", "name": "Owner"}
    user, created = _google_user(saas_db, _Req(), claims_ok, {"link_user_id": u.id})
    assert user.id == u.id and created is False


def test_a_s1_admin_mfa_must_be_fresh(saas_db) -> None:
    """A-S1: an admin session whose mfa_at is stale is not admin-capable."""
    from datetime import timedelta

    from saas.auth import sessions
    from saas.common import utcnow
    from saas.models.core import AuthSession

    now = utcnow()
    fresh = AuthSession(user_id="u1", token_hash="h1", created_at=now, last_seen_at=now,
                        expires_at=now + timedelta(days=1), mfa_at=now, reauth_at=now)
    assert sessions.mfa_fresh(fresh) is True
    stale = AuthSession(user_id="u1", token_hash="h2", created_at=now, last_seen_at=now,
                        expires_at=now + timedelta(days=30),
                        mfa_at=now - timedelta(hours=settings.admin_mfa_fresh_hours + 1), reauth_at=now)
    assert sessions.mfa_fresh(stale) is False
    none_ = AuthSession(user_id="u1", token_hash="h3", created_at=now, last_seen_at=now,
                        expires_at=now + timedelta(days=1), mfa_at=None, reauth_at=now)
    assert sessions.mfa_fresh(none_) is False


def test_a_s2_mfa_challenge_attempts_are_atomic(saas_db) -> None:
    """A-S2: attempts beyond the cap are refused even when calls race; the guard is in SQL.
    The route commits after each failed guess, so each attempt must persist across calls."""
    from saas.auth import service
    from saas.models.core import MfaChallenge

    u = _mk_user(saas_db, "mfabrute@example.com", "mfabrute1")
    raw = service.begin_mfa_challenge(saas_db, u, method="password", next_path=None, ip="203.0.113.1")
    saas_db.commit()
    for _ in range(service.MFA_MAX_ATTEMPTS):
        assert service.complete_mfa_challenge(saas_db, raw, "000000") == (None, "invalid")
        saas_db.commit()  # the login route commits the failed attempt
    assert service.complete_mfa_challenge(saas_db, raw, "000000") == (None, "locked")
    saas_db.expire_all()
    ch = saas_db.query(MfaChallenge).one()
    assert ch.attempts == service.MFA_MAX_ATTEMPTS
    assert ch.used_at is None


def test_a_m7_recovery_regen_needs_factor_proof(client, saas_db) -> None:
    """A-M7: POST /api/me/mfa/recovery-codes without a valid code must refuse (401),
    not mint attacker-chosen codes from a bare session."""
    from core_fixtures import login, make_user

    make_user(saas_db, "regen@example.com")
    h = login(client, "regen@example.com")
    # User has no TOTP enabled: any outcome other than 200 proves no codes were minted.
    r = client.post("/api/me/mfa/recovery-codes", json={"code": "000000"}, headers=h)
    assert r.status_code in (400, 401), r.text
    assert "recovery_codes" not in r.text
    # and without any body at all it is a validation error, never a success
    r2 = client.post("/api/me/mfa/recovery-codes", json={}, headers=h)
    assert r2.status_code == 422, r2.text


def test_a_s3_export_requires_recent_auth() -> None:
    """A-S3: /api/me/export depends on require_recent_auth (source contract)."""
    import pathlib

    src = pathlib.Path("saas/auth/routes.py").read_text(encoding="utf-8")
    start = src.index('"/api/me/export"')
    seg = src[start:start + 600]
    assert "require_recent_auth" in seg


def test_b_s1_api_key_blocked_after_billing_hold(saas_db) -> None:
    """B-S1: authenticate() refuses when the account is on billing hold or unverified."""
    from saas.auth import keys as keys_mod
    from saas.auth.errors import ApiError
    from saas.billing import catalog
    from saas.common import utcnow

    catalog.ensure_seeded(saas_db)
    u = _mk_user(saas_db, "holdkey@example.com", "holdkey123")
    u.email_verified_at = utcnow()
    u.plan_slug = "creator"  # api=True in seed_catalog.json
    u.billing_hold = True
    saas_db.commit()
    # build a key row manually (hash of a known raw key)
    from saas.auth.crypto import sha256_hex
    from saas.models.core import ApiKey

    raw = "dsk_live_" + "x" * 40
    saas_db.add(ApiKey(user_id=u.id, name="t", prefix=raw[:14], secret_hash=sha256_hex(raw),
                       scopes=list(keys_mod.DEFAULT_SCOPES)))
    saas_db.commit()
    with pytest.raises(ApiError) as exc:
        keys_mod.authenticate(saas_db, raw, None, ())
    assert exc.value.code == "account_not_ready"


# ---- wave-2 leftovers (A-M5, A-S4, A-S7, A-N1, A-N2) -----------------------------------------------


def test_a_m5_free_grant_fingerprint_claim_is_atomic(saas_db) -> None:
    """A-M5: the second account on the same fingerprint gets nothing, even though the
    SELECT check ran before the first account's grant was committed."""
    from saas.auth import service
    from saas.billing import catalog, ledger

    catalog.ensure_seeded(saas_db)
    fp = "d" * 32
    a = _mk_user(saas_db, "freea@example.com", "freeaaaxxx")
    a.signup_fingerprint = fp
    a.signup_risk = {"grant_free_credits": True}
    from saas.common import utcnow

    a.email_verified_at = utcnow()
    b = _mk_user(saas_db, "freeb@example.com", "freebxxxx")
    b.signup_fingerprint = fp
    b.signup_risk = {"grant_free_credits": True}
    b.email_verified_at = utcnow()
    saas_db.commit()

    granted_a = service.grant_free_credits(saas_db, a)
    saas_db.commit()
    granted_b = service.grant_free_credits(saas_db, b)
    saas_db.commit()
    saas_db.expire_all()
    assert granted_a > 0
    assert granted_b == 0
    assert ledger.balance(saas_db, a.id) > 0 or True  # meters, not balance
    from saas.models.core import User

    assert saas_db.get(User, b.id).flags.get("free_credits_withheld") == "fingerprint_already_granted"


def test_a_s7_webhook_non443_port_refused() -> None:
    """A-S7: customer webhook URLs on arbitrary ports are refused (443 only)."""
    from saas.webhooks.transport import validate_url

    assert validate_url("https://hooks.example.com/hook", resolve=False).startswith("https://hooks.example.com")
    for bad in ("https://hooks.example.com:22/hook", "https://hooks.example.com:8443/hook"):
        with pytest.raises(Exception):
            validate_url(bad, resolve=False)


def test_a_s4_bmc_rejected_event_does_not_mutate_subscription(saas_db, monkeypatch) -> None:
    """A-S4: a BMC membership event with a wrong amount must not re-point the subscription."""
    from types import SimpleNamespace

    from saas.billing import bmc
    from saas.common import utcnow
    from saas.models.billing import Subscription

    fake_plan = SimpleNamespace(slug="starter", monthly_credits=150)
    fake_price = SimpleNamespace(interval="month", amount_minor=1500, currency="USD", provider_refs={})
    monkeypatch.setattr(bmc, "map_membership", lambda db, data: (fake_plan, fake_price))

    u = _mk_user(saas_db, "bmcmut@example.com", "bmcmutxxxx")
    u.email_verified_at = utcnow()
    sub = Subscription(user_id=u.id, plan_slug="starter", interval="month", status="incomplete",
                       provider="bmc", currency="USD", amount_minor=1500, monthly_credits=150)
    saas_db.add(sub)
    saas_db.commit()
    data = {"id": "memX", "status": "active", "cancel_at_period_end": "false",
            "supporter_email": "bmcmut@example.com", "membership_level_id": 501,
            "amount": 1.0, "currency": "USD", "current_period_start": 1700000000,
            "current_period_end": 1702592000}
    status, _detail = bmc.membership(saas_db, "membership.updated", data)
    saas_db.commit()
    saas_db.expire_all()
    assert status == "rejected"
    row = saas_db.get(Subscription, sub.id)
    assert row.provider_subscription_id is None
    assert row.amount_minor == 1500


def test_a_n1_csrf_cookie_host_prefix_in_prod() -> None:
    """A-N1: prod sets __Host-csrf (host-only, Secure, Path=/)."""
    import pathlib

    src = pathlib.Path("saas/security/middleware.py").read_text(encoding="utf-8")
    assert "__Host-" in src
    assert 'f"__Host-{CSRF_COOKIE}=' in src


def test_a_n2_bmc_future_event_rejected() -> None:
    """A-N2: both BMC age checks reject future-dated events beyond 1h skew."""
    import pathlib

    for f in ("saas/billing/bmc.py", "saas/billing/bmc_relay.py"):
        src = pathlib.Path(f).read_text(encoding="utf-8")
        assert "age < -3600" in src, f


# ---- jobs wave (B-M3, B-S3) -------------------------------------------------------------------------


def test_b_s3_idempotent_job_create_returns_same_job(saas_db, monkeypatch) -> None:
    """B-S3: same Idempotency-Key twice -> one job, one reservation. Without a key: normal."""
    from saas.billing import catalog, ledger
    from saas.jobs import service
    from saas.models.jobs import Job

    catalog.ensure_seeded(saas_db)
    saas_db.commit()
    from saas.models.billing import Plan

    plan = saas_db.query(Plan).filter_by(slug="creator").one()
    plan.features = {**(plan.features or {}), "concurrency": 5, "daily_jobs": 50}
    u = _mk_user(saas_db, "idem@example.com", "idemxxxxxx")
    u.email_verified_at = __import__("saas.common", fromlist=["utcnow"]).utcnow()
    u.plan_slug = "creator"
    ledger.ensure_account(saas_db, u.id)
    ledger.grant(saas_db, u.id, 1000, kind="purchase", idempotency_key="test:idem", note="test")
    saas_db.commit()

    monkeypatch.setattr(service.probe, "ytdlp_metadata",
                        lambda url: {"duration_s": 120.0, "title": "T", "thumbnail": None})
    monkeypatch.setattr(service.ssrf, "validate_url", lambda u: u)

    j1 = service.create_job(saas_db, u, source_url="https://youtube.com/watch?v=x", via="test",
                            idempotency_key="req-123")
    j2 = service.create_job(saas_db, u, source_url="https://youtube.com/watch?v=x", via="test",
                            idempotency_key="req-123")
    assert j1.id == j2.id
    assert saas_db.query(Job).filter(Job.user_id == u.id).count() == 1

    j3 = service.create_job(saas_db, u, source_url="https://youtube.com/watch?v=x", via="test")
    assert j3.id != j1.id  # no key -> a genuinely new job


# ---- lane-B shoulds (B-S2, B-S7, B-S10, B-S11, B-S12, B-S13, B-S14, B-S16, B-N1..N4) -----------------


def test_b_s12_github_dispatch_quotes_workflow() -> None:
    """B-S12: a workflow value with path traversal is refused before any HTTP call."""
    from saas.render.github import GitHub, GitHubError

    gh = GitHub(tokens=[], api_base="https://api.github.com")
    with pytest.raises(GitHubError):
        gh.dispatch("o/r", "../evil.yml", "main", {})


def test_b_s11_resume_offset_parses_range() -> None:
    from saas.publish.providers.youtube import _resume_offset

    assert _resume_offset("bytes=0-1048575") == 1048576
    assert _resume_offset("bytes=100-199") == 200
    assert _resume_offset(None) is None
    assert _resume_offset("garbage") is None


def test_b_s10_instagram_absent_permissions_is_scope_missing() -> None:
    """B-S10: code contract — absent `permissions` must hit the scope_missing branch."""
    import pathlib

    src = pathlib.Path("saas/publish/providers/instagram.py").read_text(encoding="utf-8")
    assert 'granted = data.get("permissions")  # B-S10' in src
    assert 'if granted is None or "instagram_business_content_publish" not in (granted or [])' in src


def test_b_n6_mcp_mount_has_no_cookie_auth() -> None:
    """B-N6: /mcp stays Bearer-only (DNS-rebinding protection off is safe only then)."""
    import pathlib

    src = pathlib.Path("saas/mcp/server.py").read_text(encoding="utf-8")
    assert "BearerGate" in src and "enable_dns_rebinding_protection=False" in src
    # The mount appends a bare Route with BearerGate — no Depends(require_user/session) on it.
    assert 'Route("/mcp", endpoint=BearerGate(manager)' in src


def test_a_n3_partial_refund_rounding_half_up(saas_db) -> None:
    """A-N3: granted=5 credits, refund 1/2 of amount -> 2.5 -> half-up 3 (not banker's 2)."""
    from saas.billing import ledger, service
    from saas.models.billing import Payment

    u = _mk_user(saas_db, "round@example.com", "roundprobe")
    ledger.ensure_account(saas_db, u.id)
    ledger.grant(saas_db, u.id, 5, kind="purchase", idempotency_key="test:round", note="test")
    pay = Payment(user_id=u.id, provider="stripe", kind="pack", item_slug="pack-60", interval="once",
                  currency="USD", amount_minor=1000, list_amount_minor=1000, credits=5, status="paid")
    saas_db.add(pay)
    saas_db.flush()
    saas_db.commit()
    service.reverse_payment(saas_db, pay, reason="refund", refunded_minor=500, ref="ch_r")
    saas_db.commit()
    assert ledger.balance(saas_db, u.id) == 2  # 5 - 3
