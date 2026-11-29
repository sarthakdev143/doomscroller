"""Tokens at rest: AES-256-GCM via saas.auth.crypto.seal, with a purpose that names the user, the connection and the
field. The purpose is both the key-derivation label and the AEAD's associated data, so a sealed blob copied onto
another user's row (or swapped between the access and refresh fields) fails to decrypt instead of being used.

Rotating SAAS_SECRET_KEY makes every stored token unreadable; `load` then raises `TokenUnreadable` and the
connection asks to be reconnected. Plain tokens never leave this module except into a provider call.
"""
from __future__ import annotations

from typing import Optional

from ..auth.crypto import seal, unseal
from ..models.publish import PublishConnection, PublishPost
from .providers import TokenSet


class TokenUnreadable(Exception):
    pass


def _purpose(conn: PublishConnection, field: str) -> str:
    return f"publish:{conn.user_id}:{conn.id}:{field}"


def store(conn: PublishConnection, tokens: TokenSet) -> None:
    if not conn.id or not conn.user_id:
        raise ValueError("connection needs its id and user before tokens are sealed")
    conn.access_token = seal(_purpose(conn, "access"), tokens.access_token)
    conn.refresh_token = seal(_purpose(conn, "refresh"), tokens.refresh_token) if tokens.refresh_token else None
    conn.access_expires_at = tokens.expires_at
    conn.refresh_expires_at = tokens.refresh_expires_at
    if tokens.scopes:
        conn.scopes = list(tokens.scopes)


def load(conn: PublishConnection) -> TokenSet:
    if not conn.access_token:
        raise TokenUnreadable("no token stored")
    try:
        access = unseal(_purpose(conn, "access"), conn.access_token)
        refresh = unseal(_purpose(conn, "refresh"), conn.refresh_token) if conn.refresh_token else None
    except Exception as exc:  # wrong key, tampered or moved blob
        raise TokenUnreadable(type(exc).__name__) from None
    return TokenSet(access_token=access, refresh_token=refresh, expires_at=conn.access_expires_at,
                    refresh_expires_at=conn.refresh_expires_at, scopes=list(conn.scopes or []),
                    account_hint=conn.account_id)


def wipe(conn: PublishConnection) -> None:
    conn.access_token = None
    conn.refresh_token = None
    conn.access_expires_at = None
    conn.refresh_expires_at = None


def seal_session(post: PublishPost, url: str) -> str:
    return seal(f"publish-session:{post.user_id}:{post.id}", url)


def open_session(post: PublishPost) -> Optional[str]:
    """The saved upload session, or None when none was saved. An unreadable one raises TokenUnreadable: "can't
    read it" must never be taken for "never started", or a finished upload could be sent again."""
    if not post.upload_session:
        return None
    try:
        return unseal(f"publish-session:{post.user_id}:{post.id}", post.upload_session)
    except Exception:
        raise TokenUnreadable("upload session") from None
