"""Webhook tables: a customer's endpoints, the events their account produced, and each delivery of an event.

Owned by the API team (saas/webhooks). New tables only: nothing here adds a column to another module's table.

* `webhook_endpoints`: one URL a customer registered. The signing secret is AES-GCM sealed with a purpose naming the
  user, the row and the field (saas.webhooks.service), so a blob copied onto another row does not decrypt. A rotation
  keeps the previous secret, sealed the same way, until `previous_secret_expires_at`.
* `webhook_events`: what happened, once. `dedupe_key` is unique (`job.completed:<job id>`, ...), so a job is announced
  once however many times the scanner looks at it; the event id is the receiver's idempotency key.
* `webhook_deliveries`: one event to one endpoint. Claimed with a guarded UPDATE on `lease_until`, retried on the
  schedule in saas.webhooks.config, and kept (truncated) as the delivery log.
* `webhook_state`: small named values the delivery thread keeps (the scan cursor, credits.low arming).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Boolean, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..common import new_id, utcnow
from ..db import Base
from .core import UTCDateTime

ENDPOINT_STATUSES = ("active", "disabled")
DELIVERY_STATUSES = ("pending", "succeeded", "failed", "canceled")


def _list() -> list:
    return []


def _dict() -> dict:
    return {}


class WebhookEndpoint(Base):
    __tablename__ = "webhook_endpoints"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("whe_"))
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(String(2000))
    description: Mapped[str] = mapped_column(String(200), default="")
    events: Mapped[list] = mapped_column(JSON, default=_list)
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    # Why it is off: "failing" (switched off by us after repeated failures) or "owner" (the customer switched it off).
    disabled_reason: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    disabled_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    secret_sealed: Mapped[str] = mapped_column(Text)
    secret_fingerprint: Mapped[str] = mapped_column(String(16), default="")  # sha256 of the secret, first 12 hex
    previous_secret_sealed: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    previous_secret_expires_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    secret_rotated_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    failing_since: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    last_success_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    last_failure_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class OutboundEvent(Base):
    __tablename__ = "webhook_events"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("evt_"))
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    type: Mapped[str] = mapped_column(String(32))
    dedupe_key: Mapped[str] = mapped_column(String(200), unique=True)
    job_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    clip_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    data: Mapped[dict] = mapped_column(JSON, default=_dict)  # a snapshot, for events that are not a job or a clip
    test: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (UniqueConstraint("event_id", "endpoint_id", name="uq_webhook_delivery"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("whd_"))
    event_id: Mapped[str] = mapped_column(String(40), ForeignKey("webhook_events.id", ondelete="CASCADE"), index=True)
    endpoint_id: Mapped[str] = mapped_column(String(40), ForeignKey("webhook_endpoints.id", ondelete="CASCADE"),
                                             index=True)
    user_id: Mapped[str] = mapped_column(String(40), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=8)
    next_attempt_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    lease_until: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    response_status: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    response_excerpt: Mapped[str] = mapped_column(Text, default="")
    request_excerpt: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    attempt_log: Mapped[list] = mapped_column(JSON, default=_list)  # the last few attempts, newest last
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)


Index("ix_webhook_deliveries_due", WebhookDelivery.status, WebhookDelivery.next_attempt_at)


class WebhookState(Base):
    __tablename__ = "webhook_state"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=_dict)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
