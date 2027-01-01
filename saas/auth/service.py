"""Account logic shared by every auth entry point (password signup, Google, magic link, API).

`create_account` is the only way a user row is ever created, so the risk verdict,
referral linking and the credit account happen identically whichever door someone came through.
Free credits are not granted at signup: the verdict is stored, and the grant happens when the email
is verified, once per inbox (Gmail dots/+tags folded) and once per device fingerprint.
"""
from __future__ import annotations

import hashlib
import logging
import re
import secrets
import unicodedata
from bisect import bisect_right
from datetime import timedelta
from functools import lru_cache
from typing import Any, Optional

from email_validator import EmailNotValidError, validate_email
from fastapi import Request
from sqlalchemy import String, cast, delete, or_, update
from sqlalchemy.orm import Session

from ..common import client_country, client_ip, utcnow
from ..config import settings
from ..models.core import ApiKey, AuthSession, EmailToken, Identity, MfaChallenge, RecoveryCode, TotpSecret, User
from . import compat, passwords
from .crypto import random_token, sha256_hex
from .errors import ApiError

log = logging.getLogger("saas.auth.service")

_GMAIL = {"gmail.com", "googlemail.com"}
TOKEN_TTL = {
    "verify": lambda: timedelta(hours=settings.verify_token_hours),
    "reset": lambda: timedelta(minutes=settings.reset_token_minutes),
    "magic": lambda: timedelta(minutes=settings.magic_token_minutes),
}
MFA_CHALLENGE_TTL = timedelta(minutes=5)
MFA_MAX_ATTEMPTS = 5


# ---- email helpers --------------------------------------------------------------------------------

def normalise_email(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 320:
        raise ApiError(400, "invalid_email", "Enter a valid email address.")
    try:
        info = validate_email(raw.strip(), check_deliverability=False)
    except EmailNotValidError:
        raise ApiError(400, "invalid_email", "Enter a valid email address.")
    return info.normalized.lower()


def canonical_email(email: str) -> str:
    local, _, domain = email.lower().partition("@")
    local = local.split("+", 1)[0]
    if domain in _GMAIL:
        local = local.replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


def _hash_canonical(email: str) -> str:
    return hashlib.sha256(canonical_email(email).encode("utf-8")).hexdigest()[:40]


def find_user_by_email(db: Session, email: str) -> Optional[User]:
    return db.query(User).filter(User.email == email).one_or_none()


def find_user_for_google(db: Session, email: str) -> Optional[User]:
    """The account a Google sign-in with this (Google-verified) address belongs to.

    Exact address first. After that every canonical-inbox row is considered (#235: no LIMIT before the
    filter, so non-qualifying rows cannot hide one). Any non-active canonical row matches on every domain
    (#236: a suspended/banned address stays refused through +tag aliases too) and is returned so the
    callback refuses it with account_unavailable (#219). For Gmail only, Google owns the namespace and
    dots and +tags reach the same inbox, so a verified account (or an admin row from provision_admin,
    which is unverified until claimed) is the same person; link it only when exactly one qualifies.
    Non-Gmail active rows are never linked (unchanged)."""
    user = find_user_by_email(db, email)
    if user is not None:
        return user
    rows = db.query(User).filter(User.email_canonical == canonical_email(email)).all()
    for row in rows:
        if row.status != "active":
            return row
    if email.rpartition("@")[2] not in _GMAIL:
        return None
    qualifiers = [u for u in rows if u.email_verified_at is not None
                  or (u.flags or {}).get("provisioned") == "admin"]
    if len(qualifiers) > 1:
        # #246: ambiguous active matches must fail closed, never fall through to a fresh account.
        raise ApiError(400, "account_unavailable", "Account unavailable.")
    return qualifiers[0] if qualifiers else None


def find_non_active_alias(db: Session, email: str) -> Optional[User]:
    """A suspended/banned account on the same canonical inbox as `email`, for password signup (#236):
    treated like an exact existing account so an alias gets the non-enumerating response, not a new row."""
    return (db.query(User)
            .filter(User.email_canonical == canonical_email(email), User.status != "active")
            .first())


def apply_admin_list(db: Session, user: User) -> None:
    """SAAS_ADMIN_EMAILS: a verified account on the list is an admin (it still needs 2FA to open /admin)."""
    if user.email_verified_at is not None and user.email in settings.admin_email_set and user.role != "admin":
        user.role = "admin"
        db.flush()


def provision_admin(db: Session, email: str) -> tuple[User, bool]:
    """Make `email` an admin, before or after its first sign-in. -> (user, created).

    With no account yet, a passwordless, unverified admin row is created. The first Google sign-in with that
    address (Google-verified) claims it through the normal pre-hijack path, which marks it verified, so the
    owner gets in any time. Nobody can sign in to it any other way: it has no
    password, and Google-only mode has no magic links.
    """
    from ..billing import ledger

    email = normalise_email(email)
    user = find_user_by_email(db, email)
    if user is not None:
        if user.status != "active":
            raise ValueError(f"{email} is {user.status}; reactivate it first")
        user.role = "admin"
        db.flush()
        return user, False
    user = User(email=email, email_canonical=canonical_email(email), name="", password_hash=None, role="admin",
                status="active", plan_slug="free", referral_code=_new_referral_code(db),
                signup_risk={"score": 0, "reasons": ["provisioned_admin"], "block": False,
                             "grant_free_credits": True},  # the owner sees the free tier as customers do
                flags={"provisioned": "admin"})
    db.add(user)
    db.flush()
    ledger.ensure_account(db, user.id)
    return user, True


_ENCODED_SEPARATOR = re.compile(r"%(?:2f|5c|09|0d|0a)", re.IGNORECASE)  # / \ tab CR LF


def safe_next(raw: Optional[str], default: str = "/app") -> str:
    """Only same-site relative paths: no scheme, no //host, no backslash tricks, no encoded / \\ tab CR LF
    (a decode-then-redirect consumer would read those as a host/line break)."""
    if not raw or not isinstance(raw, str) or len(raw) > 300:
        return default
    if not raw.startswith("/") or raw.startswith("//") or "\\" in raw or any(ord(c) < 32 for c in raw):
        return default
    if _ENCODED_SEPARATOR.search(raw):
        return default
    return raw


def _new_referral_code(db: Session) -> str:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    for _ in range(20):
        code = "".join(secrets.choice(alphabet) for _ in range(8))
        if db.query(User.id).filter(User.referral_code == code).first() is None:
            return code
    return secrets.token_hex(8)


# ---- account creation -----------------------------------------------------------------------------

def signup_gates(db: Session, request: Request, *, email: str, fingerprint: Optional[str],
                 honeypot: Any = None, form_ts: Any = None, turnstile_ok: Optional[bool] = None,
                 method: str = "password", trusted_admin: bool = False) -> dict:
    """The risk verdict. Raises ApiError on refusal.

    Signup runs these *before* it looks at whether the email exists, so a new and an existing address
    get the same refusals (no enumeration).

    `trusted_admin` (a Google-verified address on SAAS_ADMIN_EMAILS) never blocks: the owner must
    never be locked out of their own app by a risk verdict or by signing in over a VPN.
    """
    if trusted_admin:
        verdict = compat.assess_signup(db, request, email, fingerprint, honeypot=honeypot, form_ts=form_ts,
                                       turnstile_ok=turnstile_ok)
        return {**verdict, "block": False}
    verdict = compat.assess_signup(db, request, email, fingerprint, honeypot=honeypot, form_ts=form_ts,
                                   turnstile_ok=turnstile_ok)
    if verdict.get("block"):
        # A-M1 + reviewer MEDIUM #6: discard the caller's flushed work FIRST, then record the
        # refusal in its own transaction so it survives the refusal.
        db.rollback()
        compat.log_event(db, "signup_blocked", "warning", ip=client_ip(request), fingerprint=fingerprint,
                         detail={"reasons": verdict.get("reasons", [])[:10], "method": method}, commit=True)
        raise ApiError(403, "signup_blocked",
                       f"We couldn't create an account from here. Contact {settings.support_email} if this is a mistake.")
    return verdict


def create_account(db: Session, request: Request, *, email: str, password: Optional[str] = None, name: str = "",
                   ref: Optional[str] = None, fingerprint: Optional[str] = None,
                   honeypot: Any = None, form_ts: Any = None, turnstile_ok: Optional[bool] = None,
                   method: str = "password", email_verified: bool = False,
                   gates: Optional[dict] = None) -> User:
    """Create a user (caller has checked the email is free). Raises ApiError on refusal.

    `gates` is the result of `signup_gates` when the caller already ran them; otherwise they run here.
    """
    from ..billing import ledger

    if gates is None:
        gates = signup_gates(db, request, email=email, fingerprint=fingerprint, honeypot=honeypot,
                             form_ts=form_ts, turnstile_ok=turnstile_ok, method=method,
                             trusted_admin=email_verified and email in settings.admin_email_set)
    verdict = gates
    ip = client_ip(request)

    now = utcnow()
    user = User(
        email=email,
        email_canonical=canonical_email(email),
        name=(name or "").strip()[:120],
        password_hash=passwords.hash_password(password) if password else None,
        password_changed_at=now if password else None,
        role="user",
        status="active",
        plan_slug="free",
        signup_ip=ip,
        signup_fingerprint=fingerprint,
        signup_country=client_country(request),
        signup_user_agent=request.headers.get("user-agent", "")[:400],
        visitor_id=compat.visitor_id(request),
        referral_code=_new_referral_code(db),
        signup_risk={k: verdict.get(k) for k in ("score", "reasons", "block", "grant_free_credits")},
        flags={},
    )
    if email in settings.admin_email_set and email_verified:
        user.role = "admin"
    db.add(user)
    db.flush()
    ledger.ensure_account(db, user.id)

    if ref:
        _link_referral(db, user, ref.strip().lower())

    compat.record_signup(db, user.id, email, ip, fingerprint)
    compat.link_identity(db, request, user.id)
    compat.log_event(db, "signup", "info", ip=ip, user_id=user.id, fingerprint=fingerprint,
                     detail={"method": method, "score": verdict.get("score")})
    if email_verified:
        mark_verified(db, user)
    return user


def _link_referral(db: Session, user: User, code: str) -> None:
    from ..models.billing import Referral

    referrer = db.query(User).filter(User.referral_code == code).one_or_none()
    if referrer is None or referrer.id == user.id or referrer.status != "active":
        return
    # #105 (wontfix): only device fingerprint + canonical inbox identify a person; IP would void household/NAT signups.
    same_device = bool(user.signup_fingerprint and user.signup_fingerprint == referrer.signup_fingerprint)
    same_inbox = canonical_email(referrer.email) == canonical_email(user.email)
    user.referred_by = referrer.id
    db.add(Referral(referrer_id=referrer.id, referred_id=user.id,
                    status="void" if (same_device or same_inbox) else "pending",
                    reason="same_identity" if (same_device or same_inbox) else ""))
    db.flush()


def mark_verified(db: Session, user: User) -> None:
    if user.email_verified_at is None:
        user.email_verified_at = utcnow()
    if user.email in settings.admin_email_set and user.role != "admin":
        user.role = "admin"
    db.flush()
    grant_free_credits(db, user)
    from ..billing import bmc

    bmc.claim_pending(db, user)  # purchases made on Buy Me a Coffee before this email was verified


def free_tier_allowance(db: Session) -> tuple[int, int]:
    """(source minutes, shorts) of the one-time free tier, from the free plan row (admin-editable)."""
    from ..billing import catalog

    catalog.ensure_seeded(db)
    plan = catalog.get_plan(db, "free")
    feats = (plan.features or {}) if plan else {}
    return int(feats.get("free_grant_minutes", 10)), int(feats.get("free_grant_shorts", 10))


def grant_free_credits(db: Session, user: User) -> int:
    """The free tier (N source minutes AND M shorts, whichever runs out first), once per verified
    identity: the stored verdict must allow it, and neither this inbox (canonical) nor this device
    fingerprint may have had a grant before. Returns the minutes granted (0 when withheld)."""
    from ..billing import ledger

    amount, shorts = free_tier_allowance(db)
    if amount <= 0 or shorts <= 0 or user.free_credits_granted_at is not None or user.email_verified_at is None:
        return 0
    verdict = user.signup_risk or {}
    reason = None
    if not verdict.get("grant_free_credits"):
        reason = "risk_verdict"
    elif user.signup_fingerprint and db.query(User.id).filter(
            User.signup_fingerprint == user.signup_fingerprint, User.id != user.id,
            User.free_credits_granted_at.is_not(None)).first() is not None:
        reason = "fingerprint_already_granted"
    if reason:
        user.flags = {**(user.flags or {}), "free_credits_withheld": reason}
        db.flush()
        return 0
    # A-M5 (reviewer MEDIUM #4): claim the fingerprint with a UNIQUE-insert marker row BEFORE
    # granting. Insert-or-conflict is atomic on every backend (a NOT EXISTS inside an UPDATE is
    # snapshot-evaluated on Postgres READ COMMITTED and both racers win).
    from sqlalchemy.exc import IntegrityError

    from ..models.core import FreeGrantFingerprint
    from sqlalchemy import insert as _insert

    if user.signup_fingerprint:
        try:
            with db.begin_nested():
                db.execute(_insert(FreeGrantFingerprint).values(
                    fingerprint=user.signup_fingerprint, user_id=user.id, granted_at=utcnow()))
        except IntegrityError:
            user.flags = {**(user.flags or {}), "free_credits_withheld": "fingerprint_already_granted"}
            db.flush()
            return 0
    entry = ledger.grant_free(db, user.id, amount, shorts, idempotency_key=f"free:{_hash_canonical(user.email)}",
                              note=f"Free tier: {amount} minutes or {shorts} shorts")
    if entry is None:
        # Undo the marker claim so a same-inbox retry is withheld by the idempotency key,
        # not by a phantom fingerprint claim.
        if user.signup_fingerprint:
            db.execute(delete(FreeGrantFingerprint).where(
                FreeGrantFingerprint.fingerprint == user.signup_fingerprint,
                FreeGrantFingerprint.user_id == user.id))
        user.flags = {**(user.flags or {}), "free_credits_withheld": "inbox_already_granted"}
        db.flush()
        return 0
    user.free_credits_granted_at = utcnow()
    db.flush()
    return amount


# ---- email tokens ---------------------------------------------------------------------------------

def issue_email_token(db: Session, user: User, purpose: str, *, ip: Optional[str] = None,
                      next_path: Optional[str] = None) -> str:
    """A fresh single-use token; any older unused token of the same purpose is voided."""
    now = utcnow()
    db.execute(update(EmailToken).where(EmailToken.user_id == user.id, EmailToken.purpose == purpose,
                                        EmailToken.used_at.is_(None)).values(used_at=now))
    raw = random_token(32)
    db.add(EmailToken(user_id=user.id, purpose=purpose, token_hash=sha256_hex(raw), email=user.email,
                      next_path=next_path, created_at=now, expires_at=now + TOKEN_TTL[purpose](), ip=ip))
    db.flush()
    return raw


def peek_email_token(db: Session, raw: Optional[str], purpose: str) -> Optional[tuple[EmailToken, User]]:
    """The token and its user if it is valid right now, without consuming it."""
    if not raw or len(raw) > 200:
        return None
    tok = db.query(EmailToken).filter(EmailToken.token_hash == sha256_hex(raw), EmailToken.purpose == purpose).one_or_none()
    if tok is None or tok.used_at is not None or tok.expires_at <= utcnow():
        return None
    user = db.get(User, tok.user_id)
    if user is None or user.status != "active" or user.email != tok.email:
        return None
    return tok, user


def consume_email_token(db: Session, raw: Optional[str], purpose: str) -> Optional[tuple[EmailToken, User]]:
    found = peek_email_token(db, raw, purpose)
    if found is None:
        return None
    tok, user = found
    res = db.execute(update(EmailToken).where(EmailToken.id == tok.id, EmailToken.used_at.is_(None))
                     .values(used_at=utcnow()))
    if res.rowcount != 1:
        return None  # lost a race with another use of the same link
    return tok, user


def void_all_email_tokens(db: Session, user_id: str) -> None:
    """Void every outstanding token for a user (#153): a password reset is the canonical
    compromised-account response, so a pre-reset magic/verify link in the inbox must die with it."""
    db.execute(update(EmailToken).where(EmailToken.user_id == user_id,
                                        EmailToken.used_at.is_(None)).values(used_at=utcnow()))


def token_owner(db: Session, raw: Optional[str], purpose: str) -> Optional[User]:
    """Who a (possibly used or expired) token belonged to. Only for choosing a friendlier redirect."""
    if not raw or len(raw) > 200:
        return None
    tok = db.query(EmailToken).filter(EmailToken.token_hash == sha256_hex(raw), EmailToken.purpose == purpose).one_or_none()
    return db.get(User, tok.user_id) if tok else None


def token_next_path(db: Session, raw: Optional[str], purpose: str) -> str:
    """The safe next path stored on a (possibly used or expired) token, so a stale link keeps its destination."""
    if not raw or len(raw) > 200:
        return "/app"
    tok = db.query(EmailToken).filter(EmailToken.token_hash == sha256_hex(raw), EmailToken.purpose == purpose).one_or_none()
    return safe_next(tok.next_path) if tok else "/app"


# ---- password login & MFA challenge -----------------------------------------------------------------

def authenticate_password(db: Session, email: str, password: str) -> Optional[User]:
    """Constant-work: an unknown email still costs one argon2 verify."""
    user = find_user_by_email(db, email)
    ok = passwords.verify_password(user.password_hash if user else None, password)
    if not ok or user is None or user.status != "active":
        return None
    if passwords.needs_rehash(user.password_hash or ""):
        user.password_hash = passwords.hash_password(password)
        db.flush()
    return user


def has_totp(db: Session, user_id: str) -> bool:
    row = db.get(TotpSecret, user_id)
    return row is not None and row.confirmed_at is not None


def wipe_mfa(db: Session, user_id: str) -> None:
    """Remove every second factor and pending challenge for this user (deletion, Google pre-hijack #237)."""
    db.query(TotpSecret).filter(TotpSecret.user_id == user_id).delete()
    db.query(RecoveryCode).filter(RecoveryCode.user_id == user_id).delete()
    db.query(MfaChallenge).filter(MfaChallenge.user_id == user_id).delete()


def begin_mfa_challenge(db: Session, user: User, *, method: str, next_path: Optional[str], ip: Optional[str]) -> str:
    raw = random_token(32)
    now = utcnow()
    # #157: the attempt cap is per user, not per challenge — minting a new challenge voids unused
    # predecessors (mirrors issue_email_token), so the guessing budget cannot multiply.
    db.execute(update(MfaChallenge).where(MfaChallenge.user_id == user.id,
                                          MfaChallenge.used_at.is_(None)).values(used_at=now))
    db.add(MfaChallenge(user_id=user.id, token_hash=sha256_hex(raw), method=method, next_path=next_path,
                        created_at=now, expires_at=now + MFA_CHALLENGE_TTL, ip=ip))
    db.flush()
    return raw


def complete_mfa_challenge(db: Session, raw: Optional[str], code: str) -> tuple[Optional[tuple[MfaChallenge, User]], str]:
    """(done, why): why is "" on success, else "expired" (no/used/expired challenge), "locked"
    (attempt cap reached) or "invalid" (wrong code) — so the login form can say which happened
    instead of one message for all three (universe-01 B4)."""
    from . import totp

    if not raw or len(raw) > 200:
        return None, "expired"
    ch = db.query(MfaChallenge).filter(MfaChallenge.token_hash == sha256_hex(raw)).one_or_none()
    if ch is None or ch.used_at is not None or ch.expires_at <= utcnow():
        return None, "expired"
    user = db.get(User, ch.user_id)
    if user is None or user.status != "active":
        return None, "expired"
    # A-S2: atomic guarded increment — concurrent guesses cannot all read attempts=4 and slip one
    # more guess each past the cap.
    res = db.execute(update(MfaChallenge).where(MfaChallenge.id == ch.id, MfaChallenge.used_at.is_(None),
                                               MfaChallenge.attempts < MFA_MAX_ATTEMPTS)
                     .values(attempts=MfaChallenge.attempts + 1))
    if res.rowcount != 1:
        return None, "locked"
    # NOTE: do NOT ch.attempts += 1 here — the ORM object already reflects the UPDATE via
    # synchronization, and a second +1 would double-count on flush (caught by test_a_s2).
    db.flush()
    if not totp.verify(db, user, code):
        return None, "invalid"
    res = db.execute(update(MfaChallenge).where(MfaChallenge.id == ch.id, MfaChallenge.used_at.is_(None))
                     .values(used_at=utcnow()))
    if res.rowcount != 1:
        return None, "expired"
    return (ch, user), ""


# ---- password change / reset ------------------------------------------------------------------------

def password_matches_current(user: User, candidate: str) -> bool:
    """#165: resetting/changing to the identical password is refused (one argon2 verify)."""
    return bool(user.password_hash) and passwords.verify_password(user.password_hash, candidate)


def set_password(db: Session, user: User, new_password: str) -> None:
    refusal = passwords.check_new_password(new_password, email=user.email, name=user.name)
    if refusal:
        raise ApiError(400, refusal[0], refusal[1])
    if password_matches_current(user, new_password):
        raise ApiError(400, "same_password", "That's your current password. Choose a different one.")
    user.password_hash = passwords.hash_password(new_password)
    user.password_changed_at = utcnow()
    db.flush()


# ---- views ----------------------------------------------------------------------------------------

def plan_of(db: Session, user: User):
    from ..billing import catalog

    return catalog.plan_for_user(db, user)


def public_user(db: Session, user: User) -> dict:
    from ..billing import ledger

    google = db.query(Identity.id).filter(Identity.user_id == user.id, Identity.provider == "google").first() is not None
    plan = plan_of(db, user)
    free_minutes, free_shorts = ledger.free_balance(db, user.id)
    try:  # the features the account really gets (a paid customer on the free plan gets more), as jobs enforce them
        from ..billing import catalog

        features = catalog.features_for(db, user)
    except Exception:  # billing not seeded: the plan row's own, as before
        db.rollback()
        features = dict(plan.features or {}) if plan else {}
    return {
        "id": user.id,
        "email": user.email,
        "email_verified": user.email_verified_at is not None,
        "name": user.name,
        "role": user.role,
        "status": user.status,
        "plan": {"slug": plan.slug if plan else user.plan_slug, "name": plan.name if plan else user.plan_slug,
                 "features": features},
        "balance": ledger.balance(db, user.id),
        "free": {"minutes": free_minutes, "shorts": free_shorts},
        "timezone": user.timezone or "UTC",
        "notify_ready": user.notify_ready is not False,
        "mfa_enabled": has_totp(db, user.id),
        "has_password": bool(user.password_hash),
        "google_linked": google,
        "referral_code": user.referral_code,
        "referral_url": f"{settings.public_url.rstrip('/')}/?ref={user.referral_code}",
        "free_credits_granted": user.free_credits_granted_at is not None,
        "billing_hold": bool(user.billing_hold),
        "created_at": user.created_at.isoformat(),
    }


# ---- deletion & export ------------------------------------------------------------------------------

def export_account(db: Session, user: User) -> dict:
    from ..models.autopilot import AutopilotChannel
    from ..models.billing import CreditEntry, Payment, Subscription
    from ..models.jobs import Clip, Job

    def rows(q, fields):
        return [{f: _jsonable(getattr(r, f)) for f in fields} for r in q]

    from ..publish import service as publish_service

    return {
        **publish_service.export_rows(db, user.id),
        "exported_at": utcnow().isoformat(),
        "user": public_user(db, user),
        "sessions": rows(db.query(AuthSession).filter(AuthSession.user_id == user.id),
                         ["id", "created_at", "last_seen_at", "ip", "user_agent", "revoked_at"]),
        "api_keys": rows(db.query(ApiKey).filter(ApiKey.user_id == user.id),
                         ["id", "name", "prefix", "scopes", "created_at", "last_used_at", "revoked_at"]),
        "ledger": rows(db.query(CreditEntry).filter(CreditEntry.user_id == user.id).order_by(CreditEntry.created_at),
                       ["id", "kind", "amount", "balance_after", "note", "job_id", "created_at"]),
        "payments": rows(db.query(Payment).filter(Payment.user_id == user.id),
                         ["id", "provider", "kind", "item_slug", "currency", "amount_minor", "status", "created_at"]),
        "subscriptions": rows(db.query(Subscription).filter(Subscription.user_id == user.id),
                              ["id", "plan_slug", "interval", "status", "current_period_end", "created_at"]),
        "jobs": rows(db.query(Job).filter(Job.user_id == user.id),
                     ["id", "status", "source_url", "source_title", "credits_charged", "created_at"]),
        "clips": rows(db.query(Clip).filter(Clip.user_id == user.id, Clip.deleted_at.is_(None)),
                      ["id", "job_id", "title", "description", "hashtags", "duration_s", "created_at"]),
        "autopilot_channels": rows(db.query(AutopilotChannel).filter(AutopilotChannel.user_id == user.id),
                                   ["id", "channel_id", "title", "enabled", "daily_posts", "post_times", "options",
                                    "brain", "memory", "created_at"]),
    }


# #244/#251/#253/#259-#261: free-text address token. Local = ASCII atext plus dots plus any non-ASCII
# character (unicode letters, combining marks, emoji); domain = unicode word/hyphen labels ending in a
# letter or punycode (xn--) TLD. A maximal match can glue prose (CJK on either side, key=value / URL
# prefixes) or the next address across a second '@', so _email_spans resolves matches through
# canonical gates and retries bounded sub-spans at separator/glue boundaries.
# Quantifiers are bounded (RFC local 254 / label 63 / labels 126); the local run is scanned directly
# so one failed token costs one anchored domain match instead of a retry at every start position.
_LOCAL_ASCII = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_"
                         "!#$%&'*+/=?^`{|}~.-")
_EMAIL_DOMAIN = re.compile(
    r"(?:(?:[^\W_]|[\u0300-\u036F\u034f\u17b4-\u17b5\u180b-\u180f\u2460-\u24ff\u2de0-\u2dff\u2f00-\u2fdf\u3300-\u33ff\ufe00-\ufe0f\U000e0100-\U000e01ef]|-){1,63}"
    r"[\.\u3002\uff0e\uff61]){1,126}"
    r"(?:[xX][nN]--[A-Za-z0-9-]{1,59}|[^\W\d_]{2,63})")
_MAX_TRIM = 254  # max local part length; covers any glued prose inside a legal local-part window
_MAX_EMAIL_SPAN = 600  # 254 local + @ + 253 domain + 63 trailing TLD letters consumed by prose
_LEAD_TRIM_ASCII = frozenset("!#$&'*/=?^`{|}~")  # atext specials the pre-#244 ASCII local class broke on
# #259: key=value / query / URL-path separators a maximal span absorbs into its local part. Not '+',
# '.', '-', '_', '!', "'" or '*' (alias/local-part chars: other mailboxes must stay byte-identical).
_SPLIT_AFTER = frozenset("=/?#&")
_MAX_RETRY = 1024  # bounded retries per failed maximal span/kind (#261); global budget caps total work
_MAX_DOMAIN_CUTS = 64  # #261: non-ASCII glue eaten inside a TLD (regex TLD max 63 chars)


# Variation selectors / fillers: NFKC-stable, but signup's UTS46 mapping drops them (a️ -> a).
# Any other char whose NFKC form differs triggers the fold; ASCII/NFKC-stable labels skip it
# (keeps _canon_domain fast on common shapes, #271).
_VS_RE = re.compile(r"[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180d\u180f\u3164\uffa0\ufe00-\ufe0f\U000e0100-\U000e01ef]")
_FOLD_TABLE = {cp: None for lo, hi in ((0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5),
                                      (0x180B, 0x180D), (0x180F, 0x180F), (0x3164, 0x3164),
                                      (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0),
                                      (0xE0100, 0xE01EF)) for cp in range(lo, hi + 1)}
_FOLD_TABLE[0x03F2] = "σ"  # lunate sigma: signup folds to σ (NFKC gives final sigma ς, kept as-is)
_FOLD_TABLE[0x0345] = "ι"  # #289: bare ypogegrammeni signup maps to ι (ᾳ letters above decompose to it)
for _cp in range(0x1F80, 0x2000):  # ypogegrammeni letters: decomposition is <vowel> + U+0345
    _low = chr(_cp).lower()        # signup expands to <vowel> + ι (ᾳ -> αι, ᾀ -> ἀι)
    _parts = unicodedata.decomposition(_low).split()
    if len(_parts) == 2 and _parts[1] == "0345":
        _FOLD_TABLE[_cp] = _FOLD_TABLE[ord(_low)] = \
            chr(int(_parts[0], 16)) + "ι"
del _cp
_FOLD_BAD_RE = re.compile(r"[\s.@\\/_⁄·。．｡()\[\]{}:;,%+?!&*#<>=^`~|$'\"]|[\u00b7\u2010-\u2015\u3014-\u3019]|[\x00-\x1f\x7f-\x9f\ud800-\udfff]")
_DOT_FOLD = {0x3002: ".", 0xFF0E: ".", 0xFF61: "."}  # ideographic/fullwidth dots split labels


@lru_cache(maxsize=8192)
def _fold_label(label: str) -> str:
    """UTS46-style fold of one unicode label (ſ->s, µ->μ, fullwidth, ①->1, ﬁ->fi, VS dropped); the
    label as written when the fold would invent separators/controls signup rejects. Cached (#271)."""
    # lunate sigma before NFKC turns it into final sigma ς; bare U+0345 -> ι before NFC so a
    # following combining mark attaches to the ι (signup's mapping order), not the base (#289)
    folded = label.replace("\u03f2", "σ").replace("\u0345", "ι")
    folded = unicodedata.normalize("NFC", unicodedata.normalize("NFKC", folded)).lower()
    # Re-NFC only when the drop/map changed the string: a VS between U+0345->ι and a mark
    # must not block composition (#306); unchanged labels skip it (perf, #271 shapes).
    translated = folded.translate(_FOLD_TABLE)
    folded = unicodedata.normalize("NFC", translated) if translated != folded else translated
    return folded if folded and _FOLD_BAD_RE.search(folded) is None else label


@lru_cache(maxsize=16384)
def _canon_label(label: str) -> str:
    """Canonical form of one already NFC/lowered label. Cached per label (#271): trimming a glued
    domain re-canonicalises the same leading labels under many different whole domains."""
    if label.startswith("xn--") and len(label) <= 63:
        # #270: manual punycode decode for IDNA2008 A-labels the IDNA2003 codec rejects
        # (xn--strae-oqa = straße). Kept in decoded form (ß != ss), verified to match
        # normalise_email's stored form; bogus A-labels are left as written (below).
        try:
            dec = unicodedata.normalize(
                "NFC", label[4:].encode("ascii").decode("punycode")).lower()
        except (UnicodeError, ValueError):
            dec = ""
        # Accept only canonical A-labels normalise_email's stored form round-trips to:
        # folded form must NFKC-stable and re-encode to this exact A-label. Rejects
        # non-canonical spellings signup rejects (ẞ xn--kkg, Å xn--72g, ligatures,
        # NFD, plain-ASCII xn--abc-, control decodes) — those stay as written.
        if dec and not dec.isascii() and unicodedata.normalize("NFKC", dec) == dec \
                and _fold_label(dec) == dec and _FOLD_BAD_RE.search(dec) is None:
            try:
                if "xn--" + dec.encode("punycode").decode("ascii") == label:
                    return dec
            except (UnicodeError, ValueError):
                pass
        return label
    if not label.isascii() and (_VS_RE.search(label)
                                 or unicodedata.normalize("NFKC", label) != label
                                 or any(ord(c) in _FOLD_TABLE for c in label)):
        return _fold_label(label)
    return label


def _canon_domain(domain: str) -> str:
    if "。" in domain or "．" in domain or "｡" in domain:
        domain = domain.translate(_DOT_FOLD)
    if "\u0345" in domain:  # #289: map before NFC reorders a following mark onto the base
        domain = domain.replace("\u0345", "ι")
    domain = unicodedata.normalize("NFC", domain).lower()
    if "xn--" in domain or not domain.isascii():  # per-label cache gates the fold itself
        raw_labels = domain.split(".")
        labels = [_canon_label(label) for label in raw_labels]
        if labels != raw_labels:
            domain = ".".join(labels)
    return "gmail.com" if domain in _GMAIL else domain


def _canon_local(local: str, gmail: bool) -> str:
    local = local.lower().split("+", 1)[0] if local.isascii() \
        else unicodedata.normalize("NFC", local).lower().split("+", 1)[0]
    return local.replace(".", "") if gmail else local


def _canonical_token(token: str) -> str:
    """Canonical inbox of an address spelling found in text (#253): NFC-normalise and decode punycode
    labels like normalise_email does on signup, then fold case/aliases like canonical_email."""
    local, sep, domain = token.rpartition("@")
    if not sep:
        return canonical_email(token)
    domain = _canon_domain(domain)
    return f"{_canon_local(local, domain == 'gmail.com')}@{domain}"


def _canon_domain_cached(domain: str, cache: Optional[dict] = None) -> str:
    if cache is None:
        return _canon_domain(domain)
    hit = cache.get(domain)
    if hit is None:
        hit = cache[domain] = _canon_domain(domain)
    return hit


def _domain_end(text: str, at: int, e: int, target_domain: str,
                canon_cache: Optional[dict] = None) -> Optional[int]:
    """End of the domain inside text[at + 1:e] whose canonical form is target_domain, trimming glued
    trailing non-ASCII prose and cutting non-ASCII glue swallowed into a TLD (#251/#261)."""
    j, n = e, 0
    while True:
        if _canon_domain_cached(text[at + 1:j], canon_cache) == target_domain:
            return j
        if n >= _MAX_TRIM or j <= at + 1 or ord(text[j - 1]) < 0x80:
            break
        j -= 1
        n += 1
    cuts = 0
    for k in range(j - 1, at + 1, -1):  # candidates >= j already failed in the trim loop above
        if ord(text[k]) >= 0x80:
            if _canon_domain_cached(text[at + 1:k], canon_cache) == target_domain:
                return k
            cuts += 1
            if cuts >= _MAX_DOMAIN_CUTS:
                break
    return None


def _resolve_span(text: str, s: int, e: int, target_local: str, target_domain: str,
                  gmail: bool, canon_cache: Optional[dict] = None,
                  dend_cache: Optional[dict] = None) -> Optional[tuple[int, int]]:
    """(start, end) of the target inbox inside one regex match, or None when its canonical gate fails."""
    at = text.find("@", s, e)
    if at < 0:
        return None
    # #271: separator retries on one token re-resolve the identical (at, e) domain; the domain-end
    # search (trim + cut canon calls) is independent of the local start s, so memoize it per scan.
    if dend_cache is not None and (at, e) in dend_cache:
        j = dend_cache[(at, e)]
    else:
        j = _domain_end(text, at, e, target_domain, canon_cache)
        if dend_cache is not None:
            dend_cache[(at, e)] = j
    if j is None:
        return None
    left = [s]
    base_sp = None  # S/P-ness of the last non-VS/ZWJ char stepped over (#307 lead loop:
    # carried so a mid-VS-run token start rescans to its base once, not per step)
    while len(left) <= _MAX_TRIM and left[-1] < at - 1:
        c = text[left[-1]]
        # Step over lead specials and prose glue only: stepping over any non-ASCII splits a
        # longer mailbox whose local starts non-ASCII (приветalice@, éalice@ — #269).
        if ord(c) < 0x80:
            if c not in _LEAD_TRIM_ASCII:
                break
            base_sp = unicodedata.category(c)[0] in "SP"
        elif _is_vs_zwj(c):
            if base_sp is None:
                jj = left[-1] - 1
                while jj >= 0 and _is_vs_zwj(text[jj]):
                    jj -= 1
                base_sp = jj >= 0 and unicodedata.category(text[jj])[0] in "SP"
            if not base_sp:
                break
        elif _is_prose_glue(c):
            base_sp = unicodedata.category(c)[0] in "SP"
        else:
            break
        left.append(left[-1] + 1)
    for i in left:
        if _canon_local(text[i:at], gmail) == target_local:
            return (i, j)
    return None


def _is_prose_glue(c: str) -> bool:
    """True for chars that read as prose between addresses, not local-part content (#251/#269):
    CJK/Hangul/Kana letters, symbols and punctuation. Latin/Cyrillic/Greek/Hebrew/Arabic
    letters, ª/µ-style letters and combining marks are local content, never glue."""
    if unicodedata.category(c)[0] in "SP":
        return True
    o = ord(c)  # fast path for the common prose scripts; name() only for rarer letters
    # #308/#316: halfwidth kana/Hangul, Jamo Ext-A/B, CJK compat + Ext-C..H, kana ext
    # blocks (range ends at Small Kana Extension block end U+1B16F, before Nushu)
    if (0x3400 <= o <= 0x9FFF or 0x3040 <= o <= 0x31FF or 0xAC00 <= o <= 0xD7AF
            or 0x1100 <= o <= 0x11FF or 0x3130 <= o <= 0x318F or 0x20000 <= o <= 0x2A6DF
            or 0xFF66 <= o <= 0xFFDC or 0xA960 <= o <= 0xA97C or 0xD7B0 <= o <= 0xD7FB
            or 0xF900 <= o <= 0xFAFF or 0x2A700 <= o <= 0x2FA1F or 0x30000 <= o <= 0x323AF
            or 0x1AFF0 <= o <= 0x1B16F):
        return True
    name = unicodedata.name(c, "")
    return "CJK" in name or "HIRAGANA" in name or "KATAKANA" in name or "HANGUL" in name


def _is_script_prose(c: str) -> bool:
    """Prose by script (CJK/Hangul/Kana blocks), unlike symbol/punct prose (#251/#308):
    the same fast-path ranges as _is_prose_glue, else its name fallback minus S/P chars."""
    o = ord(c)
    if (0x3400 <= o <= 0x9FFF or 0x3040 <= o <= 0x31FF or 0xAC00 <= o <= 0xD7AF
            or 0x1100 <= o <= 0x11FF or 0x3130 <= o <= 0x318F or 0x20000 <= o <= 0x2A6DF
            or 0xFF66 <= o <= 0xFFDC or 0xA960 <= o <= 0xA97C or 0xD7B0 <= o <= 0xD7FB
            or 0xF900 <= o <= 0xFAFF or 0x2A700 <= o <= 0x2FA1F or 0x30000 <= o <= 0x323AF
            or 0x1AFF0 <= o <= 0x1B16F):
        return True
    if unicodedata.category(c)[0] in "SP":
        return False
    name = unicodedata.name(c, "")
    return "CJK" in name or "HIRAGANA" in name or "KATAKANA" in name or "HANGUL" in name


def _is_vs_zwj(c: str) -> bool:
    o = ord(c)
    return o == 0x200D or 0xFE00 <= o <= 0xFE0F or 0xE0100 <= o <= 0xE01EF


def _glue_at(text: str, i: int) -> bool:
    """_is_prose_glue at text[i], plus VS/ZWJ as glue only as grapheme continuations: scanning
    back over VS/ZWJ, the base char must be S/P category (#307: 💩️/👨‍👩‍👧 count as the bare
    emoji; keycap/digit/letter/Indic bases keep VS/ZWJ as local content, never glue)."""
    c = text[i]
    o = ord(c)
    if o == 0x200D or 0xFE00 <= o <= 0xFE0F or 0xE0100 <= o <= 0xE01EF:
        j = i - 1
        while j >= 0 and _is_vs_zwj(text[j]):
            j -= 1
        return j >= 0 and unicodedata.category(text[j])[0] in "SP"
    return _is_prose_glue(c)


def _lead_steps(text: str, k: int, at: int) -> int:
    """How far _resolve_span's lead trim can step from k (upper bound is safe for callers)."""
    n = 0
    while n <= _MAX_TRIM and k + n < at - 1:
        c = text[k + n]
        if c not in _LEAD_TRIM_ASCII and (ord(c) < 0x80 or not _glue_at(text, k + n)):
            break
        n += 1
    return n


def _shrink_bound(text: str, lo: int, hi: int) -> int:
    """Upper bound on NFC length shrink in text[lo:hi]: only combining marks, Hangul jamo,
    and Mn/Me/Mc vowel signs can be the eliminated second char of a composition (41
    canonical pairs compose with a ccc==0 Mn/Mc second, e.g. Bengali vowel signs).
    Unique-char scan keeps this cheap; overcounting only widens the caller's bound."""
    s = 0
    for c in set(text[lo:hi]):
        o = ord(c)
        if unicodedata.combining(c) or unicodedata.category(c) in ("Mn", "Me", "Mc") \
                or 0x1100 <= o <= 0x11FF or 0xA960 <= o <= 0xA97C or 0xD7B0 <= o <= 0xD7FB:
            s += text.count(c, lo, hi)
    return s


_LOCAL_RUN_RE = re.compile(r"[\x80-\U0010ffffA-Za-z0-9_!#$%&'*+/=?^`{|}~.-]*")
_NONASCII_RUN_RE = re.compile(r"[^\x00-\x7f]+")
_RUN_OR_END_RE = re.compile(r"[^\x00-\x7f]+|[@ \t\n\r\x0b\x0c]")
# #319/#321: final-label tail past a TLD match that stopped at a digit/hyphen/
# underscore tail (jos1, jos-1, jos_1), then an optional single ASCII dot, then
# an ideographic dot opening the closer run.
_LABEL_TAIL_DOT_RE = re.compile(r"[A-Za-z0-9_-]*\.?(?=[。．｡])")


def _token_at(text: str, s: int, dom_cache: Optional[dict] = None) -> Optional[tuple[int, int, int]]:
    """Anchor a maximal address token at s: (start, end, at) or None (local run up to 254 then @domain)."""
    at = _LOCAL_RUN_RE.match(text, s, min(len(text), s + 254)).end()
    if at == s or at >= len(text) or text[at] != "@":
        return None
    if dom_cache is not None and at in dom_cache:
        e = dom_cache[at]
    else:
        m = _EMAIL_DOMAIN.match(text, at + 1)
        e = -1 if m is None else m.end()
        if dom_cache is not None:
            dom_cache[at] = e
    return None if e < 0 else (s, e, at)


def _email_spans(text: str, canon: str):
    """Yield (start, end) spans in `text` of address spellings whose canonical inbox is `canon`.
    One iterator serves the mention gate, the scrubber and dict-key path so they always agree."""
    target_local, _, target_domain = canon.partition("@")
    gmail = target_domain == "gmail.com"
    tlen = len(target_local)
    n = len(text)
    sep_starts = [i + 1 for i, c in enumerate(text) if c in _SPLIT_AFTER and i + 1 < n]
    budget = _MAX_RETRY + n  # #271: total retry attempts per text, however many failed tokens
    # (one per char: a dense 8-sep/15-char failed span burns 0.53 attempts/char, so n/2 starved a
    # late glued target; n keeps work linear while always leaving budget for later spans)
    canon_cache: dict = {}
    dend_cache: dict = {}
    dom_cache: dict = {}
    rev = text[::-1]  # scan-back over the local run as one C regex match on the reversed text
    pos = 0
    while pos < n:
        at = text.find("@", pos)
        if at < 0:
            return
        rp = n - at
        run = _LOCAL_RUN_RE.match(rev, rp, min(n, rp + 254)).end() - rp
        s = max(pos, at - run)
        if s == at:
            pos = at + 1
            continue
        m = _EMAIL_DOMAIN.match(text, at + 1)
        if m is None:
            pos = at + 1
            continue
        e = m.end()
        if e - s > _MAX_EMAIL_SPAN:
            pos = e
            continue
        hit = _resolve_span(text, s, e, target_local, target_domain, gmail, canon_cache, dend_cache)
        if hit is not None:
            yield hit
            pos = hit[1]
            continue
        # #259/#261/#269: the maximal token may glue a key/URL prefix (valid retry after =/?#&) or
        # swallow a following address's local after a completed domain plus non-ASCII prose glue.
        # A retry never starts inside the local part of a longer non-ASCII mailbox (joséalice@,
        # com123приветalice@): glue runs qualify only after a dotted completed-domain prefix, each
        # extension fragment is judged on its own (letters before any prose run may be the next
        # mailbox's ASCII local prefix), a trim candidate opens with prose, and a glue-sourced hit must either
        # trim only prose chars (_glue_at) or start at a boundary that is not local
        # content. Separator and glue attempts are capped separately so neither starves the
        # other (round-3 review).
        glue_direct: set = set()
        glue_trim: set = set()

        def _add_run(r0: int, r1: int) -> None:
            # A trim candidate starts at r0 only when the run itself opens with prose glue:
            # a run opening with a letter (é in xémile@) is inside a longer local, never glue.
            if _glue_at(text, r0):
                glue_trim.add(r0)
            # All-glue check in one pass, carrying the last non-VS/ZWJ base (#307 semantics
            # without per-index scan-back, which is O(n^2) on long VS/ZWJ runs): a VS/ZWJ
            # is glue iff that base is S/P (the char before the run is its initial base).
            base_sp = r0 > 0 and unicodedata.category(text[r0 - 1])[0] in "SP"
            for i in range(r0, r1):
                c = text[i]
                if _is_vs_zwj(c):
                    if not base_sp:
                        break
                elif _is_prose_glue(c):
                    base_sp = unicodedata.category(c)[0] in "SP"
                else:
                    break
            else:
                glue_direct.add(r1)

        seen_prose = False
        seen_internal = False  # #305: all-script opener tracking for scoped internal runs
        prev_start = prev_end = None
        sep_positions = ideo_positions = None  # built lazily on the first internal run
        for m in _NONASCII_RUN_RE.finditer(text, at + 1, e):
            r0, r1 = m.start(), m.end()
            if r1 == e and e < n and ord(text[e]) >= 0x80:  # run crosses the match end: take it whole
                r1 = _NONASCII_RUN_RE.match(text, r0).end()
            if sep_positions is None:
                sep_positions = [i for i in range(at + 1, e) if text[i] in ".。．｡"]
                ideo_positions = [i for i in sep_positions if text[i] in "。．｡"]
            ii = bisect_right(ideo_positions, r0 - 1) - 1
            scoped = prev_end is not None and ii >= 0 and sep_positions[0] < ideo_positions[ii]
            frag_start = prev_end
            if not scoped:
                # #315: mixed separator order escapes the #305 gate above when the last
                # separator before the run is ASCII but an ideographic one precedes it
                # (b。com.jos给jos给: engagement must persist for later runs in the same
                # label, frag measured since the previous run), and the adjacent-closer
                # geometry (first run opens with an ideographic dot merged into the
                # closer run, so prev_end is None and bisect excludes the dot at r0:
                # com123.jos。给). The #305 condition/frag above are unchanged when they
                # already engage; for later runs the frag is measured since the previous
                # run exactly like the #305 branch (#318: trimming a separator inside
                # that frag flips eligibility vs the mirrors). Trimming to after the
                # last separator applies only to a first closer run — prev_end is None
                # (adjacent closer, frag label after the last separator), or the
                # previous run is separator-only and a label follows that separator
                # (b。com.x给 vs the trailing-separator b。com123.jos.给, where the
                # trimmed frag is empty and the since-previous-run frag must stand).
                li = bisect_right(sep_positions, r0 - 1) - 1
                if li >= 0 and sep_positions[0] < sep_positions[li]:
                    if prev_end is None:
                        if text[r0] in "。．｡":
                            scoped, frag_start = True, sep_positions[li] + 1
                    elif bisect_right(ideo_positions, sep_positions[li] - 1):
                        scoped = True
                        if sep_positions[li] + 1 < r0 and all(
                                c in "。．｡" for c in text[prev_start:prev_end]):
                            frag_start = sep_positions[li] + 1
            if scoped:
                # #305: a run after a non-first ideographic separator (a completed domain
                # precedes it) gets extension frag-eligibility on the fragment since the
                # previous run, instead of unconditional _add_run: a letter fragment is
                # eligible only once an eligible all-script internal run has opened glue
                # and this run is itself all-script (#298 invariant via the dot route).
                # True targets behind <dot>123给/<dot>x给 keep their digit/single frags.
                frag = text[frag_start:r0]
                if not any(c.isalpha() for c in frag) or len(frag) <= 1 \
                        or (seen_internal and all(_is_script_prose(c) for c in text[r0:r1])):
                    _add_run(r0, r1)
                    seen_internal = seen_internal \
                        or all(_is_script_prose(c) for c in text[r0:r1])
            elif any(text.find(d, at + 1, r0) >= 0 for d in ".。．｡") and (text[r0 - 1].isalnum()
                    or (text[r0 - 1] in ".-。．｡" and r0 > at + 2 and text[r0 - 2].isalnum())):
                # #287: a domain-internal run (CJK domain label, glue eaten into the TLD)
                # never opens prose for extension eligibility: it is part of this domain,
                # not prose between addresses. Only extension runs set seen_prose (below).
                _add_run(r0, r1)
            prev_start, prev_end = r0, r1
        # Enumerate every non-ASCII run past the match: the target may sit after a second
        # digit fragment/run (com123<run>456<run>alice@). A run is a glue candidate when the
        # fragment right before it (since the previous run; for the first, since the previous
        # run inside the match only when no domain-label dot lies between it and e — a run in
        # an earlier label makes the fragment ".com123", so it is measured from e, #288)
        # holds no letters, is a single letter, or — once an eligible script-prose run has opened
        # the glue — the run itself is script prose. Multi-letter fragments before any prose
        # run may be a protected local's prefix (com123jose.../com+x*70+jose.../#269).
        if any(text.find(d, at + 1, e) >= 0 for d in ".。．｡") and (text[e - 1].isalnum()  # #288: ideographic dots are label dots too
                or (text[e - 1] in ".-" and e > at + 2 and text[e - 2].isalnum())):
            frag0 = e
            lb = e
            while lb > at + 1 and ord(text[lb - 1]) < 0x80 and text[lb - 1] != ".":
                lb -= 1
            if lb > at + 1 and ord(text[lb - 1]) >= 0x80 and text[lb - 1] not in "。．｡":
                frag0 = lb  # previous run sits in the final label: fragment starts after it
            elif lb > at + 1 and text[lb - 1] in "。．｡" \
                    and any(c.isalpha() for c in text[lb:e]):
                # #305: a dot run ending the final label must not reset frag0 past a letter
                # TLD segment when an earlier separator precedes the dot run (completed
                # domain before it): the segment stays in the fragment, so a following
                # non-script closer cannot bypass the letter fragment. First-separator
                # cases (b。com123给) keep the #288 reset and digit-frag eligibility.
                rs = lb
                while rs > at + 1 and ord(text[rs - 1]) >= 0x80:
                    rs -= 1
                if any(text.find(d, at + 1, rs) >= 0 for d in ".。．｡"):
                    frag0 = lb
            elif lb > at + 1 and text[lb - 1] == "." \
                    and any(c.isalpha() for c in text[lb:e]) \
                    and (any(text.find(d, at + 1, lb - 1) >= 0 for d in "。．｡")
                         or (e < n and (text[e] in "。．｡"
                                        or _LABEL_TAIL_DOT_RE.match(text, e))
                             and any(text.find(d, at + 1, lb - 1) >= 0 for d in ".。．｡"))):
                # #315: ASCII dot before the final label must not reset frag0 past a
                # letter segment when a completed domain precedes that label via a
                # mixed-order ideographic separator (b。com.jos💩), nor when the
                # closer run at e opens with an ideographic dot after an earlier
                # separator (com123.jos。💩 adjacent closer, mirroring the #305
                # ideographic branch above). Pure-ASCII com123.jos💩 keeps frag0=e.
                # #319: same when a single trailing ASCII dot sits between the
                # label and that closer (com123.jos.。给; com123.jos1.。给 has
                # the TLD match stopped at the digit, e inside the label).
                # #321: the tail may also hold -/_ digits with no letter after
                # e and no trailing dot at all (jos1。💩, jos_1。给, jos-1.。给).
                frag0 = lb
            for m in _RUN_OR_END_RE.finditer(text, e):
                if ord(text[m.start()]) < 0x80:  # '@' or whitespace ends the extension region
                    break
                frag = text[frag0:m.start()]
                if not any(c.isalpha() for c in frag) or len(frag) <= 1 \
                        or (seen_prose and all(_is_script_prose(c) for c in text[m.start():m.end()])):
                    _add_run(m.start(), m.end())
                    # #298: only an all-script-prose run opens the letter-fragment bypass;
                    # emoji/punct glue (So/Po qualify as prose glue) must not, or it scrubs a
                    # protected mailbox whose local merely contains emoji before script prose.
                    seen_prose = seen_prose or all(_is_script_prose(c) for c in text[m.start():m.end()])
                frag0 = m.end()
        sep_lo, si = bisect_right(sep_starts, s), bisect_right(sep_starts, e - 1) - 1
        raw_seps = sep_starts[sep_lo:si + 1] if si >= sep_lo else []
        # One candidate per separator run: _resolve_span lead-steps over the rest of the run.
        sep_cands = [k for i, k in enumerate(raw_seps) if i == 0 or k != raw_seps[i - 1] + 1][::-1]
        hit = None
        seen: set = set()
        # Separate caps per candidate kind: direct tries must not starve the trim try that
        # reaches a non-ASCII-initial glued target (émile@ after 8 prose-glued runs). Within a
        # kind, alternate latest/earliest so neither end starves (target after many glue runs,
        # or target local itself containing many glue runs).
        def _ends_first(cands: list) -> list:
            out, lo, hi = [], 0, len(cands) - 1
            while lo <= hi:
                out.append(cands[hi])
                hi -= 1
                if lo <= hi:
                    out.append(cands[lo])
                    lo += 1
            return out

        tries = {"sep": 0, "direct": 0, "trim": 0}
        for starts, kind in ((sep_cands, "sep"),
                             (_ends_first(sorted(glue_direct)), "direct"),
                             (_ends_first(sorted(glue_trim)), "trim")):
            if hit is not None:
                break
            is_glue = kind != "sep"
            for k in starts:
                if k in seen or budget <= 0:
                    continue
                seen.add(k)
                # Cheap necessary condition before token_at/resolve: a hit's canonical local
                # has length tlen, and (no '+', non-Gmail) its raw length can shrink by at
                # most the lead trim plus NFC composition. Longer candidates cannot hit.
                at2 = text.find("@", k)
                if at2 < 0 or at2 - k > 254:
                    continue
                if not gmail and text.find("+", k, at2) < 0:
                    excess = at2 - k - _lead_steps(text, k, at2) - tlen
                    if excess > 0 and _shrink_bound(text, k, at2) < excess:
                        continue
                if tries[kind] >= _MAX_RETRY:
                    break
                tries[kind] += 1
                budget -= 1
                token = _token_at(text, k, dom_cache)
                if token is None:
                    continue
                s2, e2, _ = token
                if e2 - s2 > _MAX_EMAIL_SPAN:
                    continue
                hit = _resolve_span(text, s2, e2, target_local, target_domain, gmail,
                                    canon_cache, dend_cache)
                if hit is not None and is_glue:
                    if hit[0] > k:
                        if any(not _glue_at(text, i) for i in range(k, hit[0])):
                            hit = None
                    elif k > 0 and ((ord(text[k - 1]) < 0x80
                                     and (text[k - 1].isalnum() or text[k - 1] in _LOCAL_ASCII))
                                    or (ord(text[k - 1]) >= 0x80
                                        and not _glue_at(text, k - 1))):
                        # Target starts exactly at the candidate but the char before it is local
                        # content (xémile@, x中文@): the hit splits a longer non-ASCII local.
                        hit = None
                if hit is not None:
                    break
        if hit is not None:
            yield hit
            pos = hit[1]
        else:
            # #271: advance past this token's '@' only, so a glued following address in the same
            # maximal span is rescanned as its own token instead of being skipped wholesale.
            pos = at + 1


def _scrub_email_text(text: str, canon: str, anon_email: str) -> str:
    """Replace every address span whose canonical inbox is `canon` (alias spellings included)."""
    parts, pos = [], 0
    for start, end in _email_spans(text, canon):
        parts.extend((text[pos:start], anon_email))
        pos = end
    if not parts:
        return text
    parts.append(text[pos:])
    return "".join(parts)


def _scrub_email(payload: Any, old_email: str, anon_email: str) -> Any:
    """Replace the deleted inbox in a stored payload (#155/#220/#238/#239): whole address tokens that
    canonical-match it (dots/+tags/case aliases), in string values, JSON keys and email-named fields, in
    any JSON shape and at any nesting depth. Surrounding text is kept; other addresses are left alone."""
    canon = _canonical_token(old_email)

    def scrub(value: Any) -> Any:
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if isinstance(k, str):
                    nk = anon_email if _canonical_token(k.strip()) == canon else _scrub_email_text(k, canon, anon_email)
                else:
                    nk = k
                if isinstance(k, str) and k.lower() in ("email", "supporter_email") and isinstance(v, str) \
                        and _canonical_token(v.strip()) == canon:
                    out[nk] = anon_email
                else:
                    out[nk] = scrub(v)
            return out
        if isinstance(value, list):
            return [scrub(v) for v in value]
        if isinstance(value, str):
            return _scrub_email_text(value, canon, anon_email)
        return value

    return scrub(payload)


def _mentions_email(payload: Any, canon: str) -> bool:
    """True when any string key or value in this JSON shape contains an address token of `canon`'s inbox."""
    if isinstance(payload, dict):
        return any(_mentions_email(k, canon) or _mentions_email(v, canon) for k, v in payload.items())
    if isinstance(payload, list):
        return any(_mentions_email(v, canon) for v in payload)
    if not isinstance(payload, str):
        return False
    return next(_email_spans(payload, canon), None) is not None


def _jsonable(v: Any) -> Any:
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


def delete_account(db: Session, user: User) -> None:
    """Soft delete: personal data is wiped, files removed, credentials revoked. Ledger and payment
    rows stay (accounting), keyed to the anonymised row."""
    from . import sessions as sess_mod
    from ..jobs import service as job_service

    now = utcnow()
    from ..publish import service as publish_service

    # First, before this transaction writes anything: it calls each platform's revoke endpoint over the network.
    publish_service.forget_user(db, user.id)  # revoke and wipe social tokens, cancel waiting posts
    from ..webhooks import service as webhook_service

    webhook_service.forget_user(db, user.id)  # endpoints, their sealed secrets, events and deliveries
    from ..autopilot import service as autopilot_service

    autopilot_service.forget_user(db, user.id)  # watched channels, their uploads and queue
    job_service.purge_user_content(db, user)
    # #155: erase the personal data deletion used to leave behind. Collected BEFORE the user row is
    # anonymised below (signup_fingerprint / visitor_id / email are about to be wiped).
    from ..models.billing import PendingClaim
    from ..models.security import Ban, SecurityEvent, SeenSignal
    from ..models.tracking import Visitor, VisitorLink
    from ..tracking import retention

    old_email, old_fp = user.email, user.signup_fingerprint
    canon = _canonical_token(old_email)
    anon_email = f"deleted-{user.id}@deleted.invalid"
    visitor_ids = {v.id for v in db.query(Visitor.id).filter(Visitor.user_id == user.id).all()}
    visitor_ids |= {vid for (vid,) in db.query(VisitorLink.visitor_id).filter(VisitorLink.user_id == user.id).all()}
    if user.visitor_id:
        visitor_ids.add(user.visitor_id)
    for vid in visitor_ids:  # wipes Visitor fields/linkage + its TrackSession/Event/PageView/ReplayChunk/VisitorLink/SeenSignal
        retention.forget_visitor(db, vid)
    db.query(VisitorLink).filter(VisitorLink.user_id == user.id).delete()  # links whose visitor row is gone
    db.execute(update(AuthSession).where(AuthSession.user_id == user.id)
               .values(ip=None, user_agent=None, country=None))
    db.query(SeenSignal).filter(SeenSignal.subject_kind == "user",
                                SeenSignal.subject_id == user.id).delete()
    db.query(SeenSignal).filter(SeenSignal.kind == "email",
                                SeenSignal.value.in_([old_email, canon])).delete()
    # #238: alias-spelled email rows of the same inbox go too (canonical-equivalent values).
    # #252: SQLite ilike folds ASCII only, and unicode fold spellings of an ASCII domain (ſ, fullwidth,
    # ideographic dots) cannot be prefiltered soundly in SQL; take every address value, gate in Python.
    seen_rows = db.query(SeenSignal).filter(
        SeenSignal.kind == "email", SeenSignal.value.ilike("%@%", escape="\\")).all()
    seen_ids = [s.id for s in seen_rows if _canonical_token((s.value or "").strip()) == canon]
    if seen_ids:
        db.query(SeenSignal).filter(SeenSignal.id.in_(seen_ids)).delete()
    # SecurityEvent rows SURVIVE (append-only abuse stream, models/security.py "must outlive the user",
    # 365-day retention purge) but keep no identifiers: ip/fingerprint/visitor wiped; user_id stays as the
    # opaque key to the anonymised row, like the ledger. Detail JSON holds hashes/reasons; any legacy row
    # carrying the raw address (e.g. payment_unmatched_captured, #201) is scrubbed right below.
    se_filters = [SecurityEvent.user_id == user.id]
    if visitor_ids:
        se_filters.append(SecurityEvent.visitor_id.in_(visitor_ids))
    db.execute(update(SecurityEvent).where(or_(*se_filters))
               .values(ip=None, fingerprint=None, visitor_id=None))
    # #201/#211/#220/#238: redact the deleted address (and canonical/dot/+tag aliases) from any surviving
    # SecurityEvent.detail. #252: SQLite lower()/LIKE folds ASCII only, JSON \\uXXXX escapes differ per
    # codepoint, and unicode fold spellings of an ASCII address (ſ, fullwidth, ideographic dots, Gmail
    # dot variants) cannot be prefiltered soundly in SQL; take every detail carrying an address and let
    # the exact Python token gate decide (#239 leaves other people's addresses alone).
    detail_text = cast(SecurityEvent.detail, String)
    se_rows = db.query(SecurityEvent).filter(detail_text.like("%@%")).all()
    for ev in se_rows:
        if not _mentions_email(ev.detail, canon):
            continue
        cleaned = _scrub_email(ev.detail, old_email, anon_email)
        if cleaned != ev.detail:
            ev.detail = cleaned
    # Bans tied to THIS person (email/visitor/fingerprint values) go with the account; shared
    # infrastructure bans (ip / asn / email_domain) stay — they may cover many others and are not
    # this user's profile.
    ban_values = {"email": [b.value for b in db.query(Ban).filter(Ban.kind == "email").all()
                            if _canonical_token((b.value or "").strip()) == canon],
                  "fingerprint": [old_fp] if old_fp else [],
                  "visitor": sorted(visitor_ids)}
    for kind, values in ban_values.items():
        if values:
            db.query(Ban).filter(Ban.kind == kind, Ban.value.in_(values)).delete()
    try:
        from ..security import bans as ban_mod

        ban_mod.invalidate()
    except Exception:  # cache refreshes on its own TTL anyway
        pass
    # PendingClaim rows stay (payment accounting, like the ledger) but carry no address any more —
    # including inside the replay payload. #238: match by canonical equivalence, not raw spelling.
    claims = [c for c in db.query(PendingClaim).all()
              if c.claimed_by == user.id or _canonical_token((c.email or "").strip()) == canon]
    for claim in claims:
        claim.email = anon_email
        claim.payload = _scrub_email(claim.payload or {}, old_email, anon_email)
    # FreeGrantFingerprint rows are KEPT deliberately (#155 adjudication): the opaque fingerprint ->
    # anonymised user_id marker is what stops the same device claiming the free grant again on a fresh
    # signup; it holds no address, name or journey. (user.signup_fingerprint itself is wiped below.)
    sess_mod.revoke_all(db, user.id, reason="account_deleted")
    db.execute(update(ApiKey).where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None)).values(revoked_at=now))
    wipe_mfa(db, user.id)
    db.query(Identity).filter(Identity.user_id == user.id).delete()
    db.query(EmailToken).filter(EmailToken.user_id == user.id).delete()
    user.email_canonical = _hash_canonical(user.email)  # keeps one-grant-per-inbox without the address
    user.email = f"deleted-{user.id}@deleted.invalid"
    user.name = ""
    user.password_hash = None
    user.signup_ip = None
    user.signup_fingerprint = None
    user.signup_country = None
    user.signup_user_agent = None
    user.visitor_id = None
    user.notify_ready = False
    user.status = "deleted"
    user.deleted_at = now
    db.flush()
