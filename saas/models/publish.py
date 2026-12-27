"""Social publishing tables: a customer's connected YouTube / Instagram / TikTok accounts and their posts.

Owned by the publishing agent (docs/saas/CONTRACT.md, "Publishing"). New tables only: `init_db()` is a bare
`create_all`, so nothing here may add a column to another module's table.

* `publish_connections` holds one row per (user, platform, platform account). Tokens are AES-GCM sealed with a
  purpose that names the row (saas.publish.tokens), so a blob copied onto another row does not decrypt. A
  re-authorisation that comes back as a different platform account makes a new row; it never overwrites one.
* `publish_posts` is one clip going to one connection, now or at a time. Every transition is a guarded UPDATE on
  the expected status (saas.publish.runner), and `dedupe_key` is unique while a post is live, so the same clip
  cannot be queued twice for the same account.
* `publish_oauth_states` is the connect flow's own state table (not the sign-in one), single use, 10 minutes.
* `publish_quota` counts project-wide API units per platform per day (YouTube's quota is shared by every customer).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..common import new_id, utcnow
from ..db import Base
from .core import UTCDateTime

PLATFORMS = ("youtube", "instagram", "tiktok")
CONNECTION_STATUSES = ("active", "needs_reconnect", "mismatch", "revoked")
POST_STATUSES = ("scheduled", "uploading", "processing", "checking", "published", "failed", "canceled")
LIVE_POST_STATUSES = ("scheduled", "uploading", "processing", "checking")  # dedupe_key is set while in these
IN_FLIGHT_STATUSES = ("uploading", "processing", "checking")
FINAL_POST_STATUSES = ("published", "failed", "canceled")


def _dict() -> dict:
    return {}


def _list() -> list:
    return []


class PublishConnection(Base):
    __tablename__ = "publish_connections"
    __table_args__ = (UniqueConstraint("user_id", "platform", "account_id", name="uq_publish_connection"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("pcn_"))
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    platform: Mapped[str] = mapped_column(String(16))
    account_id: Mapped[str] = mapped_column(String(128))  # YouTube channel id, Instagram user id, TikTok open_id
    account_name: Mapped[str] = mapped_column(String(200), default="")
    account_handle: Mapped[str] = mapped_column(String(200), default="")
    avatar_url: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="active")
    scopes: Mapped[list] = mapped_column(JSON, default=_list)  # what the platform says was granted
    access_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # sealed
    refresh_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # sealed
    access_expires_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    refresh_expires_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0)  # bumped by every refresh (guarded)
    lease_until: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)  # one runner per account
    leased_by: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    meta: Mapped[dict] = mapped_column(JSON, default=_dict)  # account_type, privacy options, ...
    last_error: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)


class PublishPost(Base):
    __tablename__ = "publish_posts"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("pst_"))
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    clip_id: Mapped[str] = mapped_column(String(40), ForeignKey("clips.id", ondelete="CASCADE"), index=True)
    connection_id: Mapped[Optional[str]] = mapped_column(
        String(40), ForeignKey("publish_connections.id", ondelete="SET NULL"), nullable=True, index=True)
    platform: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="scheduled", index=True)
    mode: Mapped[str] = mapped_column(String(12), default="direct")  # direct | inbox (TikTok drafts)
    run_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)  # when our runner acts
    publish_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)  # platform-side schedule
    requested_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)  # the time the user chose
    title: Mapped[str] = mapped_column(String(200), default="")
    caption: Mapped[str] = mapped_column(Text, default="")  # YouTube description, Instagram / TikTok caption
    tags: Mapped[list] = mapped_column(JSON, default=_list)
    options: Mapped[dict] = mapped_column(JSON, default=_dict)  # per platform: privacy, made_for_kids, toggles...
    clip_version: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # the version that was sent
    remote_ref: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)  # container id / publish id
    upload_session: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # sealed resumable-upload URL
    remote_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    remote_url: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)  # attempts that counted (content or unknown)
    tries: Mapped[int] = mapped_column(Integer, default=0)  # every claim, for backoff
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    lease_until: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    leased_by: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    error_code: Mapped[Optional[str]] = mapped_column(String(48), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    notice: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)  # customer-safe status line
    dedupe_key: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, unique=True)
    # #217: client Idempotency-Key and a hash of the request fields, so a retry returns this post in any state
    # (even canceled/failed, whose dedupe_key is cleared) and the same key on another request is a 409.
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    request_fingerprint: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    via: Mapped[str] = mapped_column(String(12), default="web")  # web | api | mcp | autopilot
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    started_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)


Index("ix_publish_posts_due", PublishPost.status, PublishPost.run_at)
Index("ix_publish_posts_user_created", PublishPost.user_id, PublishPost.created_at)
# #217: one post per (user, Idempotency-Key); partial because most rows have no key.
Index("uq_publish_posts_user_idempotency", PublishPost.user_id, PublishPost.idempotency_key, unique=True,
      sqlite_where=PublishPost.idempotency_key.is_not(None), postgresql_where=PublishPost.idempotency_key.is_not(None))


class PublishOAuthState(Base):
    """One connect attempt: state (hashed), PKCE verifier, the user who started it, bound to the browser by a cookie."""

    __tablename__ = "publish_oauth_states"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("pos_"))
    state_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    platform: Mapped[str] = mapped_column(String(16))
    code_verifier: Mapped[str] = mapped_column(String(128))
    next_path: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    used_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)


class PublishQuota(Base):
    """API units spent per platform per quota day (YouTube's day is Pacific time), shared by every customer."""

    __tablename__ = "publish_quota"
    __table_args__ = (UniqueConstraint("platform", "day", name="uq_publish_quota_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(16))
    day: Mapped[str] = mapped_column(String(10))  # YYYY-MM-DD in the platform's quota time zone
    units: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class PublishDeletion(Base):
    """A platform's data-deletion request (Meta's signed_request callback), so the user can check its status."""

    __tablename__ = "publish_deletions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("pdl_"))
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    platform: Mapped[str] = mapped_column(String(16))
    account_hash: Mapped[str] = mapped_column(String(64))  # sha256 of the platform account id, never the id
    connections_removed: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
