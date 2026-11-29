"""Using a connection's token safely: one holder at a time (a lease on the row), refreshes only under it.

TikTok rotates refresh tokens and Google may, so two processes refreshing the same connection at once could end
with the loser holding a dead token and marking a healthy connection as needing a reconnect. Every refresh
therefore happens inside `lease()`, and is written with a guarded UPDATE on `token_version`.
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Iterator, Optional

from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from ..auth.crypto import seal
from ..common import utcnow
from ..models.publish import PublishConnection
from . import tokens as tokens_mod
from .providers import Provider, PublishError, TokenSet

log = logging.getLogger("saas.publish.access")


class Busy(Exception):
    """Another worker holds this connection right now."""


def try_lease(db: Session, conn_id: str, who: str, minutes: float) -> bool:
    now = utcnow()
    res = db.execute(update(PublishConnection)
                     .where(PublishConnection.id == conn_id,
                            or_(PublishConnection.lease_until.is_(None), PublishConnection.lease_until < now,
                                PublishConnection.leased_by == who))
                     .values(lease_until=now + timedelta(minutes=minutes), leased_by=who)
                     .execution_options(synchronize_session=False))
    db.commit()
    return res.rowcount == 1


def release(db: Session, conn_id: str, who: str) -> None:
    db.execute(update(PublishConnection).where(PublishConnection.id == conn_id, PublishConnection.leased_by == who)
               .values(lease_until=None, leased_by=None).execution_options(synchronize_session=False))
    db.commit()


@contextmanager
def lease(db: Session, conn_id: str, who: str, minutes: float) -> Iterator[None]:
    if not try_lease(db, conn_id, who, minutes):
        raise Busy(conn_id)
    try:
        yield
    finally:
        try:
            release(db, conn_id, who)
        except Exception:  # pragma: no cover - a stuck lease expires on its own
            db.rollback()
            log.exception("could not release connection lease")


def _when(raw) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(raw)) if raw else None
    except ValueError:
        return None


def checked_at(conn: PublishConnection) -> Optional[datetime]:
    return _when((conn.meta or {}).get("checked_at"))


def broken_since(conn: PublishConnection) -> Optional[datetime]:
    return _when((conn.meta or {}).get("broken_since"))


def mark(db: Session, conn: PublishConnection, status: str, reason: str) -> None:
    meta = {**(conn.meta or {}), "broken_since": (conn.meta or {}).get("broken_since") or utcnow().isoformat()}
    db.execute(update(PublishConnection).where(PublishConnection.id == conn.id, PublishConnection.status == "active")
               .values(status=status, last_error=reason[:300], meta=meta).execution_options(synchronize_session=False))
    db.commit()
    db.refresh(conn)


def note_account(db: Session, conn: PublishConnection, acct) -> None:
    """Fresh account details from the platform (shown in the app, never older than 30 days)."""
    meta = {**{k: v for k, v in (conn.meta or {}).items() if k != "broken_since"}, **(acct.meta or {}),
            "checked_at": utcnow().isoformat()}
    avatar = acct.avatar_url if (acct.avatar_url or "").startswith("https://") else None
    db.execute(update(PublishConnection).where(PublishConnection.id == conn.id, PublishConnection.status == "active")
               .values(account_name=acct.name or conn.account_name, account_handle=acct.handle or conn.account_handle,
                       avatar_url=avatar, meta=meta).execution_options(synchronize_session=False))
    db.commit()
    db.refresh(conn)


def _sealed(conn: PublishConnection, t: TokenSet) -> dict:
    p = f"publish:{conn.user_id}:{conn.id}:"
    values = {"access_token": seal(p + "access", t.access_token), "access_expires_at": t.expires_at,
              "refresh_expires_at": t.refresh_expires_at}
    if t.refresh_token:
        values["refresh_token"] = seal(p + "refresh", t.refresh_token)
    if t.scopes:
        values["scopes"] = list(t.scopes)
    return values


def fresh_tokens(db: Session, conn: PublishConnection, provider: Provider, *, may_refresh: bool = True,
                 now: Optional[datetime] = None) -> TokenSet:
    """The connection's tokens, refreshed if they are about to expire. The caller holds the lease when
    `may_refresh` is true. Account-level failures mark the connection and are re-raised."""
    now = now or utcnow()
    db.refresh(conn)  # the row as it is now, under the lease: never refresh with a token someone already rotated
    if conn.status != "active":
        raise PublishError("reconnect_required", "Connect this account again.", kind="account")
    try:
        current = tokens_mod.load(conn)
    except tokens_mod.TokenUnreadable:
        mark(db, conn, "needs_reconnect", "token unreadable")
        raise PublishError("reconnect_required", "Connect this account again.", kind="account")
    if not provider.needs_refresh(current, now):
        return current
    if not may_refresh:
        if current.expires_at is not None and current.expires_at > now:
            return current
        raise PublishError("busy", "This account is busy posting. Try again in a moment.", kind="transient",
                           retry_after=30)
    version = conn.token_version
    try:
        new = provider.refresh(current)
    except PublishError as exc:
        if exc.kind == "account":
            mark(db, conn, "needs_reconnect", exc.code)
        raise
    res = db.execute(update(PublishConnection)
                     .where(PublishConnection.id == conn.id, PublishConnection.token_version == version,
                            PublishConnection.status == "active")
                     .values(token_version=version + 1, **_sealed(conn, new))
                     .execution_options(synchronize_session=False))
    db.commit()
    db.refresh(conn)
    if res.rowcount != 1:  # disconnected meanwhile, or someone else refreshed; never write over either
        if conn.status != "active" or not conn.access_token:
            raise PublishError("reconnect_required", "Connect this account again.", kind="account")
        return tokens_mod.load(conn)
    return new
