"""Webhook endpoints, their signing secrets, events and payloads (docs/saas/CONTRACT.md, "Webhooks").

* A secret (`whsec_...`) is shown once, at creation and at each rotation. It is needed in the clear to sign every
  delivery, so it is sealed (AES-256-GCM, saas.auth.crypto.seal) rather than hashed, with a purpose naming the user,
  the endpoint and the field: a blob copied onto another row, or swapped between current and previous, fails to open.
* Signing follows Stripe's scheme: `Webhook-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256>` where the HMAC key
  is the whole secret string and the message is `<t>.<raw body>`. During a rotation's overlap the header carries a
  `v1=` for each live secret. Receivers reject a `t` more than `TOLERANCE_S` (5 minutes) from their clock.
* An event is recorded once (`dedupe_key` unique) and fans out to every active endpoint subscribed to its type. The
  body is built at send time, so each attempt carries freshly signed download links (`links_expire_at` on each clip);
  the event id (`id`, `Idempotency-Key`) stays the same across attempts.

Functions flush, never commit: the caller commits.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from datetime import timedelta
from typing import Iterable, Optional, Sequence

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth.crypto import seal, sha256_hex, unseal
from ..auth.errors import ApiError
from ..common import new_id, utcnow
from ..config import settings
from ..models.core import User
from ..models.webhooks import WebhookDelivery, WebhookEndpoint, OutboundEvent
from . import transport
from .config import webhook_settings

API_VERSION = "2026-11-30"
SIGNATURE_HEADER = "Webhook-Signature"
TOLERANCE_S = 300
SECRET_PREFIX = "whsec_"
MAX_DESCRIPTION = 200
MAX_ROTATION_OVERLAP_HOURS = 24

# Every event the service sends, with what it means. A test can send any of them (with sample data).
EVENT_TYPES: dict[str, str] = {
    "job.completed": "A job finished: its clips are in the payload with signed download links.",
    "job.failed": "A job stopped without clips; its credits came back.",
    "job.canceled": "A job was canceled; its credits came back.",
    "clip.ready": "One clip is ready: each Short of a finished job, and each new version saved from the editor.",
    "credits.low": "Your balance dropped below the low-credit line.",
}
DEFAULT_EVENTS = ("job.completed", "job.failed", "job.canceled")
JOB_EVENTS = {"done": "job.completed", "failed": "job.failed", "canceled": "job.canceled"}


# ---- secrets and signatures --------------------------------------------------------------------------------------

def new_secret() -> str:
    return SECRET_PREFIX + secrets.token_urlsafe(32)


def fingerprint(secret: str) -> str:
    return sha256_hex(secret)[:12]


def _purpose(endpoint: WebhookEndpoint, field: str) -> str:
    return f"webhook:{endpoint.user_id}:{endpoint.id}:{field}"


def _set_secret(endpoint: WebhookEndpoint, secret: str) -> None:
    if not endpoint.id or not endpoint.user_id:
        raise ValueError("an endpoint needs its id and user before its secret is sealed")
    endpoint.secret_sealed = seal(_purpose(endpoint, "secret"), secret)
    endpoint.secret_fingerprint = fingerprint(secret)


def signing_secrets(endpoint: WebhookEndpoint, now=None) -> list[str]:
    """The secrets a delivery is signed with: the current one, then the previous one while its overlap lasts.
    An unreadable blob (SAAS_SECRET_KEY changed) yields none, and the delivery is not sent unsigned."""
    now = now or utcnow()
    out = []
    try:
        out.append(unseal(_purpose(endpoint, "secret"), endpoint.secret_sealed))
    except Exception:
        return []
    if endpoint.previous_secret_sealed and endpoint.previous_secret_expires_at and \
            endpoint.previous_secret_expires_at > now:
        try:
            out.append(unseal(_purpose(endpoint, "previous"), endpoint.previous_secret_sealed))
        except Exception:
            pass
    return out


def compute_signature(secret: str, timestamp: int, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), f"{int(timestamp)}.".encode("ascii") + body, hashlib.sha256).hexdigest()


def signature_header(secrets_: Sequence[str], timestamp: int, body: bytes) -> str:
    return ",".join([f"t={int(timestamp)}"] + [f"v1={compute_signature(s, timestamp, body)}" for s in secrets_])


def verify_signature(header: str, body: bytes, secret: str, *, tolerance: int = TOLERANCE_S,
                     now: Optional[float] = None) -> bool:
    """The receiver's check, as the docs give it: a fresh `t` and any `v1` matching. Used by the tests."""
    t, sigs = None, []
    for part in str(header or "").split(","):
        key, _, value = part.strip().partition("=")
        if key == "t" and value.isdigit():
            t = int(value)
        elif key == "v1" and value:
            sigs.append(value)
    if t is None or not sigs:
        return False
    if abs((now if now is not None else time.time()) - t) > tolerance:
        return False
    expected = compute_signature(secret, t, body)
    return any(hmac.compare_digest(expected, s) for s in sigs)


# ---- endpoints ---------------------------------------------------------------------------------------------------

def _events(raw: Optional[Iterable[str]], *, default: Sequence[str] = DEFAULT_EVENTS) -> list[str]:
    if raw is None:
        return list(default)
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise ApiError(400, "invalid_events", "events must be a list of event types.", allowed=list(EVENT_TYPES))
    wanted = list(dict.fromkeys(str(e).strip() for e in raw))
    bad = [e for e in wanted if e not in EVENT_TYPES]
    if bad:
        raise ApiError(400, "invalid_events", f"Unknown event type: {bad[0]}.", allowed=list(EVENT_TYPES))
    if not wanted:
        raise ApiError(400, "invalid_events", "Choose at least one event.", allowed=list(EVENT_TYPES))
    return [e for e in EVENT_TYPES if e in wanted]  # catalogue order


def _description(raw: Optional[str]) -> str:
    text = " ".join(str(raw or "").split())
    return "".join(c for c in text if c.isprintable())[:MAX_DESCRIPTION]


def get_endpoint(db: Session, user_id: str, endpoint_id: str) -> WebhookEndpoint:
    row = (db.query(WebhookEndpoint).filter(WebhookEndpoint.id == str(endpoint_id or ""),
                                            WebhookEndpoint.user_id == user_id).one_or_none())
    if row is None:
        raise ApiError(404, "not_found", "Webhook endpoint not found.")
    return row


def list_endpoints(db: Session, user_id: str) -> list[WebhookEndpoint]:
    return (db.query(WebhookEndpoint).filter(WebhookEndpoint.user_id == user_id)
            .order_by(WebhookEndpoint.created_at.desc()).limit(webhook_settings.max_endpoints_per_user * 2).all())


def create_endpoint(db: Session, user: User, url: str, *, description: Optional[str] = None,
                    events: Optional[Iterable[str]] = None) -> tuple[WebhookEndpoint, str]:
    count = db.query(WebhookEndpoint).filter(WebhookEndpoint.user_id == user.id).count()
    if count >= webhook_settings.max_endpoints_per_user:
        raise ApiError(409, "too_many_endpoints",
                       f"You can have at most {webhook_settings.max_endpoints_per_user} webhook endpoints. "
                       f"Delete one first.")
    clean = transport.validate_url(url)
    if db.query(WebhookEndpoint.id).filter(WebhookEndpoint.user_id == user.id, WebhookEndpoint.url == clean).first():
        raise ApiError(409, "endpoint_exists", "That URL is already one of your endpoints.")
    secret = new_secret()
    endpoint = WebhookEndpoint(id=new_id("whe_"), user_id=user.id, url=clean, description=_description(description),
                               events=_events(events), status="active")
    _set_secret(endpoint, secret)
    db.add(endpoint)
    db.flush()
    return endpoint, secret


def update_endpoint(db: Session, user: User, endpoint_id: str, *, url: Optional[str] = None,
                    description: Optional[str] = None, events: Optional[Iterable[str]] = None,
                    enabled: Optional[bool] = None) -> WebhookEndpoint:
    endpoint = get_endpoint(db, user.id, endpoint_id)
    if url is not None:
        clean = transport.validate_url(url)
        if clean != endpoint.url and db.query(WebhookEndpoint.id).filter(
                WebhookEndpoint.user_id == user.id, WebhookEndpoint.url == clean,
                WebhookEndpoint.id != endpoint.id).first():
            raise ApiError(409, "endpoint_exists", "That URL is already one of your endpoints.")
        endpoint.url = clean
    if description is not None:
        endpoint.description = _description(description)
    if events is not None:
        endpoint.events = _events(events)
    if enabled is True and endpoint.status != "active":
        endpoint.status = "active"
        endpoint.disabled_reason = None
        endpoint.disabled_at = None
        endpoint.consecutive_failures = 0
        endpoint.failing_since = None
    elif enabled is False and endpoint.status == "active":
        endpoint.status = "disabled"
        endpoint.disabled_reason = "owner"
        endpoint.disabled_at = utcnow()
    endpoint.updated_at = utcnow()
    db.flush()
    return endpoint


def delete_endpoint(db: Session, user: User, endpoint_id: str) -> None:
    endpoint = get_endpoint(db, user.id, endpoint_id)
    db.query(WebhookDelivery).filter(WebhookDelivery.endpoint_id == endpoint.id).delete(synchronize_session=False)
    db.delete(endpoint)
    db.flush()


def rotate_secret(db: Session, user: User, endpoint_id: str, *,
                  overlap_hours: float = MAX_ROTATION_OVERLAP_HOURS) -> tuple[WebhookEndpoint, str]:
    """A new secret, shown once. The old one keeps signing (a second `v1=`) for `overlap_hours` (0 ends it now)."""
    endpoint = get_endpoint(db, user.id, endpoint_id)
    try:
        hours = float(overlap_hours)
    except (TypeError, ValueError):
        hours = -1
    if not 0 <= hours <= MAX_ROTATION_OVERLAP_HOURS:
        raise ApiError(400, "invalid_overlap",
                       f"expire_previous_after_hours must be between 0 and {MAX_ROTATION_OVERLAP_HOURS}.")
    now = utcnow()
    current = signing_secrets(endpoint, now)[:1]
    if current and hours > 0:
        endpoint.previous_secret_sealed = seal(_purpose(endpoint, "previous"), current[0])
        endpoint.previous_secret_expires_at = now + timedelta(hours=hours)
    else:
        endpoint.previous_secret_sealed = None
        endpoint.previous_secret_expires_at = None
    secret = new_secret()
    _set_secret(endpoint, secret)
    endpoint.secret_rotated_at = now
    endpoint.updated_at = now
    db.flush()
    return endpoint, secret


def _iso(value) -> Optional[str]:
    return value.isoformat() if value else None


def notice(endpoint: WebhookEndpoint) -> Optional[str]:
    """The one line the app shows on an endpoint that is off."""
    if endpoint.status == "active":
        return None
    if endpoint.disabled_reason == "failing":
        return (f"Turned off after {endpoint.consecutive_failures} failed deliveries in a row. Fix the endpoint, "
                f"send a test, then turn it back on: waiting events go out then.")
    return "Turned off. Events wait for up to three days; turn it back on to receive them."


def endpoint_view(endpoint: WebhookEndpoint) -> dict:
    now = utcnow()
    overlap = endpoint.previous_secret_expires_at if (endpoint.previous_secret_sealed and
                                                      endpoint.previous_secret_expires_at and
                                                      endpoint.previous_secret_expires_at > now) else None
    return {"id": endpoint.id, "url": endpoint.url, "description": endpoint.description,
            "events": list(endpoint.events or []), "enabled": endpoint.status == "active", "status": endpoint.status,
            "disabled_reason": endpoint.disabled_reason, "disabled_at": _iso(endpoint.disabled_at),
            "notice": notice(endpoint), "secret_fingerprint": endpoint.secret_fingerprint,
            "secret_rotated_at": _iso(endpoint.secret_rotated_at), "previous_secret_expires_at": _iso(overlap),
            "consecutive_failures": int(endpoint.consecutive_failures or 0),
            "failing_since": _iso(endpoint.failing_since), "last_success_at": _iso(endpoint.last_success_at),
            "last_failure_at": _iso(endpoint.last_failure_at), "last_error": endpoint.last_error,
            "created_at": _iso(endpoint.created_at), "updated_at": _iso(endpoint.updated_at)}


def delivery_view(delivery: WebhookDelivery, event: Optional[OutboundEvent] = None) -> dict:
    return {"id": delivery.id, "endpoint_id": delivery.endpoint_id,
            "event": {"id": delivery.event_id, "type": event.type if event else None,
                      "test": bool(event.test) if event else False,
                      "created_at": _iso(event.created_at) if event else None},
            "status": delivery.status, "attempts": int(delivery.attempts or 0),
            "max_attempts": int(delivery.max_attempts or 0),
            "next_attempt_at": _iso(delivery.next_attempt_at) if delivery.status == "pending" else None,
            "last_attempt_at": _iso(delivery.last_attempt_at), "response_status": delivery.response_status,
            "response_body": delivery.response_excerpt or "", "request_body": delivery.request_excerpt or "",
            "error": ({"code": delivery.error, "message": delivery.error_message or ""} if delivery.error else None),
            "duration_ms": delivery.duration_ms, "attempt_log": list(delivery.attempt_log or []),
            "created_at": _iso(delivery.created_at), "completed_at": _iso(delivery.completed_at)}


def list_deliveries(db: Session, user_id: str, endpoint_id: str, *, limit: int = 20, before: Optional[str] = None,
                    status: Optional[str] = None) -> list[tuple[WebhookDelivery, Optional[OutboundEvent]]]:
    get_endpoint(db, user_id, endpoint_id)
    q = (db.query(WebhookDelivery, OutboundEvent).outerjoin(OutboundEvent, OutboundEvent.id == WebhookDelivery.event_id)
         .filter(WebhookDelivery.endpoint_id == endpoint_id, WebhookDelivery.user_id == user_id))
    if status:
        q = q.filter(WebhookDelivery.status == status)
    if before:
        anchor = (db.query(WebhookDelivery.created_at, WebhookDelivery.id)
                  .filter(WebhookDelivery.id == before, WebhookDelivery.user_id == user_id,
                          WebhookDelivery.endpoint_id == endpoint_id).first())
        if anchor is None:
            raise ApiError(400, "bad_cursor", "That page cursor is not valid. Reload the delivery log.")
        q = q.filter(or_(WebhookDelivery.created_at < anchor[0],
                         and_(WebhookDelivery.created_at == anchor[0], WebhookDelivery.id < anchor[1])))
    return q.order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id.desc()).limit(max(1, min(int(limit), 100))).all()


def get_delivery(db: Session, user_id: str, endpoint_id: str, delivery_id: str) -> WebhookDelivery:
    row = (db.query(WebhookDelivery).filter(WebhookDelivery.id == str(delivery_id or ""),
                                            WebhookDelivery.endpoint_id == endpoint_id,
                                            WebhookDelivery.user_id == user_id).one_or_none())
    if row is None:
        raise ApiError(404, "not_found", "Delivery not found.")
    return row


def redeliver(db: Session, user_id: str, endpoint_id: str, delivery_id: str) -> WebhookDelivery:
    """Queue a finished delivery again, now (same event id, so a receiver that already has it can skip it)."""
    delivery = get_delivery(db, user_id, endpoint_id, delivery_id)
    if delivery.status == "pending":
        raise ApiError(409, "delivery_pending", "That delivery is still being retried.")
    event = db.get(OutboundEvent, delivery.event_id)
    if event is None:
        raise ApiError(410, "event_gone", "That event has expired.")
    now = utcnow()
    delivery.status = "pending"
    delivery.next_attempt_at = now
    delivery.lease_until = None
    delivery.completed_at = None
    delivery.attempts = 0  # a fresh round of retries; the attempt log keeps the earlier ones
    delivery.max_attempts = 1 if event.test else webhook_settings.max_attempts
    delivery.created_at = now  # its age (the three-day expiry) counts from the resend
    db.flush()
    return delivery


# ---- events --------------------------------------------------------------------------------------------------------

def record_event(db: Session, user_id: str, type_: str, dedupe_key: str, *, job_id: Optional[str] = None,
                 clip_id: Optional[str] = None, data: Optional[dict] = None, test: bool = False,
                 endpoints: Optional[Sequence[WebhookEndpoint]] = None,
                 created_at=None) -> Optional[OutboundEvent]:
    """Record an event once and queue a delivery to each endpoint that wants it. None when the key already exists
    (another pass recorded it) or no endpoint wants it (no row is written: nothing would ever read it).

    An endpoint that is off still gets its delivery queued: it waits (up to `max_age_hours`) and goes out once the
    endpoint is turned back on, so fixing a broken receiver loses nothing."""
    if endpoints is None:
        endpoints = [e for e in db.query(WebhookEndpoint).filter(WebhookEndpoint.user_id == user_id).all()
                     if type_ in (e.events or [])]
    if not endpoints:
        return None
    now = utcnow()
    event = OutboundEvent(id=new_id("evt_"), user_id=user_id, type=type_, dedupe_key=dedupe_key[:200], job_id=job_id,
                         clip_id=clip_id, data=data or {}, test=test, created_at=created_at or now)
    nested = db.begin_nested()
    try:
        db.add(event)
        db.flush()
        for endpoint in endpoints:
            db.add(WebhookDelivery(event_id=event.id, endpoint_id=endpoint.id, user_id=user_id, status="pending",
                                   next_attempt_at=now, max_attempts=1 if test else webhook_settings.max_attempts))
        db.flush()
        nested.commit()
    except IntegrityError:
        nested.rollback()
        return None
    return event


def _public(path: str) -> str:
    return f"{settings.public_url.rstrip('/')}{path}"


def envelope(event: OutboundEvent, data: dict) -> dict:
    return {"id": event.id, "object": "event", "type": event.type, "api_version": API_VERSION,
            "created": int(event.created_at.timestamp()), "created_at": _iso(event.created_at),
            "test": bool(event.test), "data": data}


def event_data(db: Session, event: OutboundEvent) -> Optional[dict]:
    """The payload's `data`, built now (signed links valid from this attempt), or None when its subject is gone."""
    from ..jobs import service as jobs
    from ..models.jobs import Clip, Job

    if event.test or event.type == "credits.low":
        return dict(event.data or {})
    if event.type.startswith("job."):
        job = db.query(Job).filter(Job.id == event.job_id, Job.user_id == event.user_id).one_or_none()
        if job is None:
            return None
        return {"job": jobs.job_view(db, job, signed=True, include_clips=True)}
    if event.type == "clip.ready":
        clip = (db.query(Clip).filter(Clip.id == event.clip_id, Clip.user_id == event.user_id,
                                      Clip.deleted_at.is_(None)).one_or_none())
        if clip is None:
            return None
        frames = (db.query(Clip).filter(Clip.primary_id == clip.id, Clip.user_id == clip.user_id,
                                        Clip.deleted_at.is_(None)).order_by(Clip.idx).all())
        view = jobs.with_formats([clip, *frames], signed=True)[0]
        view["version"] = int(clip.version or 1)
        return {"clip": view, "job_id": event.job_id}
    return dict(event.data or {})


def body_bytes(payload: dict) -> bytes:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


# ---- test events -------------------------------------------------------------------------------------------------

def _sample_clip(n: int) -> dict:
    exp = int(time.time()) + int(settings.signed_url_ttl_s)
    clip_id = f"clp_test_{n:04d}"
    links = {kind: _public(f"/files/clips/{clip_id}/{kind}?exp={exp}&sig=test") for kind in
             ("video", "download", "thumbnail")}
    return {"id": clip_id, "job_id": "job_test_0000", "index": n, "title": f"Sample Short {n + 1}",
            "description": "A sample clip from a test event.", "hashtags": ["#shorts"], "duration_s": 28.4,
            "start_s": 61.2, "end_s": 89.6, "score": 82, "score_reason": "Strong hook; steady pacing.",
            "score_parts": {"hook": 88, "pacing": 80, "completeness": 79, "story": 81, "relevance": None},
            "aspect": "9:16", "primary_id": None, "language": "en", "size_bytes": 7_340_032,
            "created_at": _iso(utcnow()), "video_url": links["video"], "download_url": links["download"],
            "thumbnail_url": links["thumbnail"], "links_expire_at": exp,
            "formats": [{"aspect": "9:16", "clip_id": clip_id, "video_url": links["video"],
                         "download_url": links["download"], "thumbnail_url": links["thumbnail"]}]}


def sample_data(type_: str) -> dict:
    """What a test event carries: the real shape, with ids that start `job_test_` / `clp_test_`."""
    now = utcnow()
    if type_ == "credits.low":
        return {"balance": max(0, webhook_settings.credits_low_threshold - 1),
                "threshold": webhook_settings.credits_low_threshold, "plan": "creator",
                "unit": "1 credit = 1 minute of source video"}
    if type_ == "clip.ready":
        return {"clip": {**_sample_clip(0), "version": 1}, "job_id": "job_test_0000"}
    status = {"job.completed": "done", "job.failed": "failed", "job.canceled": "canceled"}[type_]
    done = status == "done"
    job = {"id": "job_test_0000", "kind": "clip", "clip_id": None, "status": status, "stage": status,
           "progress": 1.0 if done else 0.4,
           "source": {"kind": "url", "url": "https://www.youtube.com/watch?v=VIDEO_ID", "upload_id": None,
                      "title": "Sample video", "duration_s": 1260.0, "thumbnail": None},
           "options": {"clips": 3}, "credits_reserved": 21 if done else 0, "credits_charged": 21 if done else 0,
           "funding": "credits", "charge_basis": "source", "shorts_reserved": 0, "shorts_charged": 0,
           "watermark": False, "via": "api", "created_at": _iso(now - timedelta(minutes=25)),
           "started_at": _iso(now - timedelta(minutes=24)), "finished_at": _iso(now),
           "cancel_requested": status == "canceled", "notes": [],
           "error": None if done else ({"code": "canceled", "message": "Canceled."} if status == "canceled" else
                                       {"code": "no_clips", "message": "We couldn't find any good moments in that "
                                                                       "video. Your credits were returned."}),
           "clips": [_sample_clip(i) for i in range(3)] if done else []}
    return {"job": job}


def headers_for(event: OutboundEvent, delivery: WebhookDelivery, signature: str) -> dict[str, str]:
    return {"User-Agent": f"{settings.brand_name}-webhooks/1", "Content-Type": "application/json",
            SIGNATURE_HEADER: signature,
            "Webhook-Event-Id": event.id, "Webhook-Event": event.type,
            "Webhook-Delivery-Id": delivery.id, "Webhook-Attempt": str(int(delivery.attempts or 0) + 1),
            "Idempotency-Key": event.id}


def forget_user(db: Session, user_id: str) -> None:
    """Account deletion: every endpoint (and its sealed secrets), event and delivery of the user goes."""
    db.query(WebhookDelivery).filter(WebhookDelivery.user_id == user_id).delete(synchronize_session=False)
    db.query(WebhookEndpoint).filter(WebhookEndpoint.user_id == user_id).delete(synchronize_session=False)
    db.query(OutboundEvent).filter(OutboundEvent.user_id == user_id).delete(synchronize_session=False)
    db.flush()
