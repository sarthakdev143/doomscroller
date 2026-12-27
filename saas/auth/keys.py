"""API keys: `dsk_live_<40 random chars>`. Shown once; stored as SHA-256; scoped; revocable.

`authenticate` is shared by /api/v1 (FastAPI dependency) and /mcp (ASGI wrapper), and re-checks on
every request that the key is live, the user is active and their plan still includes API access, then
applies the per-key rate limit.
"""
from __future__ import annotations

import secrets
import string
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, Optional

from fastapi import Request
from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from ..common import client_ip, utcnow
from ..config import settings
from ..models.core import ApiKey, User
from . import compat
from .crypto import sha256_hex
from .errors import ApiError

KEY_PREFIX = "dsk_live_"
DEFAULT_SCOPES = ("jobs:read", "jobs:write", "clips:read", "clips:write", "billing:read")
# Posting to a customer's social accounts (saas/publish) is opt-in: never in a key's default set. So are webhooks
# (saas/webhooks): an endpoint receives every job's clip links, so a key may only add one when it was given the right.
OPT_IN_SCOPES = ("publish:read", "publish:write", "webhooks:read", "webhooks:write")
ALL_SCOPES = DEFAULT_SCOPES + OPT_IN_SCOPES
MAX_KEYS_PER_USER = 10
MAX_EXPIRY_DAYS = 365
_ALPHABET = string.ascii_letters + string.digits
_TOUCH_EVERY = timedelta(seconds=60)


@dataclass
class ApiPrincipal:
    user: User
    key: ApiKey

    @property
    def user_id(self) -> str:
        return self.user.id

    def has(self, scope: str) -> bool:
        return scope in (self.key.scopes or [])


def _generate() -> str:
    return KEY_PREFIX + "".join(secrets.choice(_ALPHABET) for _ in range(40))


def plan_allows_api(db: Session, user: User) -> bool:
    from ..billing import catalog

    plan = catalog.plan_for_user(db, user)
    return bool(plan and (plan.features or {}).get("api"))


def expiry_from_days(days: Optional[int]) -> Optional[datetime]:
    if days is None:
        return None
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_EXPIRY_DAYS:
        raise ApiError(400, "invalid_expiry", f"expires_in_days must be between 1 and {MAX_EXPIRY_DAYS}.")
    return utcnow() + timedelta(days=days)


def _live_count(db: Session, user_id: str, now: datetime) -> int:
    return (db.query(ApiKey)
            .filter(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None),
                    or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > now))
            .count())


def create(db: Session, user: User, name: str, scopes: Optional[Iterable[str]] = None, *,
           expires_in_days: Optional[int] = None, expires_at: Optional[datetime] = None) -> tuple[ApiKey, str]:
    wanted = list(dict.fromkeys(scopes)) if scopes else list(DEFAULT_SCOPES)
    bad = [s for s in wanted if s not in ALL_SCOPES]
    if bad:
        raise ApiError(400, "invalid_scope", f"Unknown scope: {bad[0]}.", allowed=list(ALL_SCOPES))
    if expires_in_days is not None:
        expires_at = expiry_from_days(expires_in_days)
    now = utcnow()
    if _live_count(db, user.id, now) >= MAX_KEYS_PER_USER:
        raise ApiError(409, "too_many_keys", f"You can have at most {MAX_KEYS_PER_USER} active keys. Revoke one first.")
    raw = _generate()
    key = ApiKey(user_id=user.id, name=(name or "API key").strip()[:80], prefix=raw[: len(KEY_PREFIX) + 6],
                 secret_hash=sha256_hex(raw), scopes=wanted, expires_at=expires_at)
    db.add(key)
    db.flush()
    # #222: post-insert recount inside the txn. On SQLite the second writer serializes on the insert and
    # then sees the winner; on Postgres READ COMMITTED a still-uncommitted racer stays invisible (same
    # residual as jobs B-M3) — the upgrade path is a per-user row lock.
    if _live_count(db, user.id, now) > MAX_KEYS_PER_USER:
        db.delete(key)
        db.flush()
        raise ApiError(409, "too_many_keys", f"You can have at most {MAX_KEYS_PER_USER} active keys. Revoke one first.")
    return key, raw


def public(key: ApiKey) -> dict:
    return {"id": key.id, "name": key.name, "prefix": key.prefix + "…", "scopes": list(key.scopes or []),
            "created_at": key.created_at.isoformat(),
            "expires_at": key.expires_at.isoformat() if key.expires_at else None,
            "last_used_at": key.last_used_at.isoformat() if key.last_used_at else None,
            "revoked": key.revoked_at is not None,
            "expired": key.expires_at is not None and key.expires_at <= utcnow()}


def rotate(db: Session, user: User, key_id: str) -> Optional[tuple[ApiKey, str]]:
    """Revoke a live key and issue a replacement with the same name, scopes and expiry (never extended). None if
    not live; a concurrent rotation of the same key loses the revoke and also answers None (404)."""
    old = (db.query(ApiKey)
           .filter(ApiKey.id == key_id, ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None)).one_or_none())
    if old is None or (old.expires_at is not None and old.expires_at <= utcnow()):
        return None
    if not revoke(db, user, key_id):
        return None
    # #188: keep the original expiry so rotating cannot extend a key's allowed lifetime.
    return create(db, user, old.name, list(old.scopes or []), expires_at=old.expires_at)


def revoke(db: Session, user: User, key_id: str) -> bool:
    res = db.execute(update(ApiKey).where(ApiKey.id == key_id, ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))
                     .values(revoked_at=utcnow()))
    return res.rowcount == 1


def bearer_token(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    scheme, _, value = authorization.strip().partition(" ")
    if scheme.lower() != "bearer":
        return None
    value = value.strip()
    return value or None


def authenticate(db: Session, raw: Optional[str], request: Optional[Request], scopes: Iterable[str] = ()) -> ApiPrincipal:
    invalid = ApiError(401, "invalid_api_key", "Missing or invalid API key. Send 'Authorization: Bearer dsk_live_...'.",
                       headers={"WWW-Authenticate": 'Bearer realm="api"'})
    if not raw or not raw.startswith(KEY_PREFIX) or len(raw) > 100:
        if request is not None:
            compat.rate_limit(request, "api_bad_key", 30, 60)  # slows key guessing from one IP
        raise invalid
    key = db.query(ApiKey).filter(ApiKey.secret_hash == sha256_hex(raw)).one_or_none()
    now = utcnow()
    if key is None or key.revoked_at is not None or (key.expires_at is not None and key.expires_at <= now):
        if request is not None:
            compat.rate_limit(request, "api_bad_key", 30, 60)
        raise invalid
    user = db.get(User, key.user_id)
    if user is None or user.status != "active":
        raise invalid
    if not plan_allows_api(db, user):
        raise ApiError(403, "plan_required", "API and MCP access come with any paid plan.")
    missing = [s for s in scopes if s not in (key.scopes or [])]
    if missing:
        raise ApiError(403, "insufficient_scope", f"This key lacks the '{missing[0]}' scope.", required=missing)
    # B-S1: a key must not outlive the account state that earned it — verification revoked or a
    # billing hold blocks the web path; API/MCP job creation must stop too.
    if user.email_verified_at is None or user.billing_hold:
        raise ApiError(403, "account_not_ready", "This account can't use API access right now.")
    compat.rate_limit(request, "api_key", settings.api_rate_per_minute, 60, key=f"key:{key.id}")
    if key.last_used_at is None or now - key.last_used_at >= _TOUCH_EVERY:
        ip = client_ip(request) if request is not None else None
        # Reviewer MEDIUM: own-transaction touch (flush-only dies on read-only requests);
        # never commit/rollback the caller's session (A-S5's real rule).
        from ..db import session_scope

        try:
            with session_scope() as own:
                own.execute(update(ApiKey).where(ApiKey.id == key.id)
                            .values(last_used_at=now, last_used_ip=ip))
        except Exception:
            pass
        key.last_used_at = now
    return ApiPrincipal(user=user, key=key)
