"""The webhook thread in the web process: notice what happened, then deliver it, at least once.

    scripts/saas_serve.py starts `run_forever` (like the BMC relay and the waitlist sync); tests call `tick()`.

* **Noticing.** Jobs finish in worker processes, in the web process (a cancel before start) and in the render
  monitor, so nothing is hooked into those paths. Each tick reads the jobs of customers with an endpoint that reached
  a final status since the last pass (a cursor in `webhook_state`, re-reading a 10-minute overlap so a transaction
  that committed late is still seen) and records each event once: its `dedupe_key` is unique, so re-reading costs
  nothing. `credits.low` compares each subscriber's balance with the line once a minute.
* **Delivering.** A due delivery is claimed with a guarded UPDATE on its lease (the rowcount decides), at most one
  in flight per endpoint, and sent by a small pool (saas.webhooks.transport). A sender that dies leaves the lease to
  run out, and the attempt happens again: delivery is at least once, and the event id is the receiver's
  idempotency key.
* **Retrying.** A failed attempt waits 1 min, 5 min, 30 min, 1 h, 3 h, 6 h, then 12 h (about 22.6 h in all, with
  10% jitter); after the last it is `failed`. An endpoint whose attempts have failed `disable_after_failures` times
  in a row, for at least `disable_min_hours`, is switched off with a notice in the app. Its deliveries wait (up to
  `max_age_hours`) and go out when it is switched back on.
* **Housekeeping**, hourly: deliveries left pending too long fail as `expired`, events and deliveries older than
  `retention_days` go, and endpoints of deleted accounts are forgotten.
"""
from __future__ import annotations

import concurrent.futures
import logging
import random
import threading
import time
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from ..common import utcnow
from ..db import SessionLocal
from ..models.core import User
from ..models.webhooks import OutboundEvent, WebhookDelivery, WebhookEndpoint, WebhookState
from . import service, transport
from .config import webhook_settings

log = logging.getLogger("saas.webhooks")

_CURSOR_KEY = "scan:jobs"
_OVERLAP = timedelta(minutes=10)
_CURSOR_EVERY = timedelta(seconds=60)
_CREDITS_KEY = "credits_low:"
_CREDITS_MIN_GAP = timedelta(hours=12)
_PLAN_RETRY = timedelta(hours=1)
_SCAN_BATCH = 500


# ---- small state ---------------------------------------------------------------------------------------------------

def _state(db: Session, key: str) -> dict:
    row = db.get(WebhookState, key)
    return dict(row.value or {}) if row else {}


def _set_state(db: Session, key: str, value: dict) -> None:
    row = db.get(WebhookState, key)
    if row is None:
        db.add(WebhookState(key=key, value=value))
    else:
        row.value = value
        row.updated_at = utcnow()
    db.flush()


def _parse(raw) -> Optional[datetime]:
    try:
        value = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None
    return value if value.tzinfo else None


def _eligible_users(db: Session, user_ids) -> set[str]:
    """Active accounts whose plan still includes the API (webhooks come with it, like keys)."""
    from ..auth import keys

    out = set()
    for user in db.query(User).filter(User.id.in_(list(user_ids)), User.status == "active").all():
        try:
            if keys.plan_allows_api(db, user):
                out.add(user.id)
        except Exception:
            log.exception("webhooks: plan check failed for %s", user.id)
    return out


# ---- noticing ------------------------------------------------------------------------------------------------------

def scan_jobs(db: Session, now: Optional[datetime] = None) -> int:
    """Record an event for every final job of a customer with an endpoint, since the last pass. Returns how many."""
    from ..models.jobs import FINAL_STATUSES, Clip, Job

    now = now or utcnow()
    cursor = _parse(_state(db, _CURSOR_KEY).get("at"))
    since = (cursor - _OVERLAP) if cursor else (now - _OVERLAP)
    since = max(since, now - timedelta(hours=webhook_settings.event_max_age_hours))
    endpoints = db.query(WebhookEndpoint).all()
    by_user: dict[str, list[WebhookEndpoint]] = {}
    for endpoint in endpoints:
        by_user.setdefault(endpoint.user_id, []).append(endpoint)
    recorded = 0
    next_cursor = now
    # Only customers with something new pay for the plan check.
    active = {uid for (uid,) in db.query(Job.user_id).filter(
        Job.user_id.in_(list(by_user)), Job.status.in_(FINAL_STATUSES), Job.finished_at >= since).distinct().all()} \
        if by_user else set()
    for user_id in _eligible_users(db, active) if active else ():
        mine = by_user[user_id]
        earliest = min(e.created_at for e in mine)
        jobs = (db.query(Job).filter(Job.user_id == user_id, Job.status.in_(FINAL_STATUSES),
                                     Job.finished_at.is_not(None), Job.finished_at >= max(since, earliest))
                .order_by(Job.finished_at).limit(_SCAN_BATCH).all())
        if not jobs:
            continue
        if len(jobs) == _SCAN_BATCH:  # more than one pass can take: the next pass starts where this one stopped
            next_cursor = min(next_cursor, jobs[-1].finished_at + _OVERLAP)
        wanted: list[tuple[str, str, Job, Optional[str]]] = []  # (type, dedupe key, job, clip id)
        for job in jobs:
            if job.kind == "clip":
                type_ = service.JOB_EVENTS.get(job.status)
                if type_:
                    wanted.append((type_, f"{type_}:{job.id}", job, None))
                if job.status == "done":
                    clips = (db.query(Clip.id).filter(Clip.job_id == job.id, Clip.user_id == user_id,
                                                      Clip.primary_id.is_(None), Clip.deleted_at.is_(None))
                             .order_by(Clip.idx).all())
                    wanted += [("clip.ready", f"clip.ready:{job.id}:{cid}", job, cid) for (cid,) in clips]
            elif job.kind == "rerender" and job.status == "done" and job.clip_id:
                wanted.append(("clip.ready", f"clip.ready:{job.id}:{job.clip_id}", job, job.clip_id))
        keys = [w[1] for w in wanted]
        seen = {k for (k,) in db.query(OutboundEvent.dedupe_key).filter(OutboundEvent.dedupe_key.in_(keys)).all()} \
            if keys else set()
        for type_, key, job, clip_id in wanted:
            if key in seen:
                continue
            finished = job.finished_at
            targets = [e for e in mine if type_ in (e.events or []) and e.created_at <= finished]
            event = service.record_event(db, user_id, type_, key, job_id=job.id, clip_id=clip_id,
                                         endpoints=targets, created_at=finished)
            if event is not None:
                recorded += 1
    # The overlap re-reads ten minutes anyway, so the cursor is written about once a minute, not on every 3 s tick
    # (and never while nobody has an endpoint: a later endpoint only hears about jobs that finish after it exists).
    if by_user and (cursor is None or next_cursor < now or next_cursor - cursor >= _CURSOR_EVERY):
        _set_state(db, _CURSOR_KEY, {"at": next_cursor.isoformat()})
    return recorded


def check_credits(db: Session, now: Optional[datetime] = None) -> int:
    """credits.low: once when a subscriber's balance falls below the line (and again only after it has been back
    above it, and never twice within 12 hours)."""
    from ..billing import catalog, ledger

    now = now or utcnow()
    threshold = int(webhook_settings.credits_low_threshold)
    subscribers: dict[str, list[WebhookEndpoint]] = {}
    for endpoint in db.query(WebhookEndpoint).all():
        if "credits.low" in (endpoint.events or []):
            subscribers.setdefault(endpoint.user_id, []).append(endpoint)
    sent = 0
    for user_id in _eligible_users(db, subscribers) if subscribers else ():
        key = _CREDITS_KEY + user_id
        state = _state(db, key)
        armed = state.get("armed", True)
        balance = ledger.balance(db, user_id)
        if balance >= threshold:
            if not armed:
                _set_state(db, key, {**state, "armed": True})
            continue
        last = _parse(state.get("sent_at"))
        if not armed or (last is not None and now - last < _CREDITS_MIN_GAP):
            continue
        user = db.get(User, user_id)
        plan = catalog.plan_for_user(db, user) if user else None
        data = {"balance": balance, "threshold": threshold, "plan": plan.slug if plan else None,
                "unit": "1 credit = 1 minute of source video"}
        if service.record_event(db, user_id, "credits.low", f"credits.low:{user_id}:{now.isoformat()}", data=data,
                                endpoints=subscribers[user_id]) is not None:
            sent += 1
        _set_state(db, key, {"armed": False, "sent_at": now.isoformat(), "balance": balance})
    return sent


# ---- delivering ----------------------------------------------------------------------------------------------------

def _due(db: Session, now: datetime, limit: int, busy: set[str]) -> list[str]:
    """Up to `limit` due deliveries to active endpoints, at most one per endpoint, the endpoints that have waited
    longest first, and none for an endpoint with a delivery already in flight (here or in another process).

    Chosen per endpoint in SQL, so one endpoint's backlog (a 30-Short job with clip.ready queues 31 at once) never
    fills the window and holds every other customer's events back behind it."""
    due = [WebhookDelivery.status == "pending", WebhookDelivery.next_attempt_at <= now,
           or_(WebhookDelivery.lease_until.is_(None), WebhookDelivery.lease_until < now)]
    leased = (select(WebhookDelivery.endpoint_id).where(
        WebhookDelivery.status == "pending", WebhookDelivery.lease_until.is_not(None),
        WebhookDelivery.lease_until >= now))
    q = (db.query(WebhookDelivery.endpoint_id, func.min(WebhookDelivery.next_attempt_at).label("first"))
         .join(WebhookEndpoint, WebhookEndpoint.id == WebhookDelivery.endpoint_id)
         .filter(*due, WebhookEndpoint.status == "active", WebhookDelivery.endpoint_id.not_in(leased)))
    if busy:
        q = q.filter(WebhookDelivery.endpoint_id.not_in(list(busy)))
    picked = []
    for endpoint_id, _first in (q.group_by(WebhookDelivery.endpoint_id)
                                .order_by(func.min(WebhookDelivery.next_attempt_at)).limit(max(1, limit)).all()):
        row = (db.query(WebhookDelivery.id).filter(WebhookDelivery.endpoint_id == endpoint_id, *due)
               .order_by(WebhookDelivery.next_attempt_at, WebhookDelivery.created_at).first())
        if row:
            picked.append(row[0])
    return picked


def claim(db: Session, delivery_id: str, now: Optional[datetime] = None) -> bool:
    now = now or utcnow()
    res = db.execute(update(WebhookDelivery).where(
        WebhookDelivery.id == delivery_id, WebhookDelivery.status == "pending",
        or_(WebhookDelivery.lease_until.is_(None), WebhookDelivery.lease_until < now))
        .values(lease_until=now + timedelta(seconds=webhook_settings.lease_seconds)))
    db.commit()
    return res.rowcount == 1


def _excerpt(raw: bytes, limit: int) -> str:
    text = raw[: limit * 4].decode("utf-8", "replace")
    return "".join(c if c.isprintable() or c in "\n\t" else " " for c in text)[:limit]


def _finish(db: Session, delivery: WebhookDelivery, status: str, code: Optional[str], message: str) -> None:
    now = utcnow()
    delivery.status = status
    delivery.lease_until = None
    delivery.completed_at = now
    delivery.error = code
    delivery.error_message = message[:200] if code else None
    db.commit()


def attempt(delivery_id: str, *, session_factory=SessionLocal) -> Optional[str]:
    """Send one claimed delivery and record what happened. Returns the delivery's status afterwards."""
    db = session_factory()
    try:
        delivery = db.get(WebhookDelivery, delivery_id)
        if delivery is None or delivery.status != "pending":
            return delivery.status if delivery else None
        event = db.get(OutboundEvent, delivery.event_id)
        endpoint = db.get(WebhookEndpoint, delivery.endpoint_id)
        user = db.get(User, delivery.user_id)
        if event is None or endpoint is None:
            _finish(db, delivery, "canceled", "gone", "The event or the endpoint was deleted.")
            return "canceled"
        if user is None or user.status != "active":
            _finish(db, delivery, "canceled", "account_inactive", "The account is not active.")
            return "canceled"
        if not event.test and not _eligible_users(db, [user.id]):
            # The plan lost API access: hold the event (it expires with the rest) rather than spend an attempt.
            delivery.lease_until = None
            delivery.next_attempt_at = utcnow() + _PLAN_RETRY
            delivery.error, delivery.error_message = "plan_required", "Webhooks come with any paid plan."
            db.commit()
            return "pending"
        data = service.event_data(db, event)
        if data is None:
            _finish(db, delivery, "canceled", "gone", "The job or clip this event is about was deleted.")
            return "canceled"
        signing = service.signing_secrets(endpoint)
        if not signing:
            _finish(db, delivery, "failed", "secret_unreadable",
                    "This endpoint's secret can't be read any more. Rotate it, then resend.")
            return "failed"
        body = service.body_bytes(service.envelope(event, data))
        headers = service.headers_for(event, delivery, service.signature_header(signing, int(time.time()), body))
        url, test, endpoint_id = endpoint.url, bool(event.test), endpoint.id
        db.commit()  # no transaction stays open across the network call
        result = transport.post(url, body, headers)
        return _record(db, delivery_id, endpoint_id, result, body, test=test)
    except Exception:
        db.rollback()
        log.exception("webhooks: delivery %s crashed", delivery_id)
        return None
    finally:
        db.close()


def _record(db: Session, delivery_id: str, endpoint_id: str, result: transport.Result, body: bytes, *,
            test: bool) -> Optional[str]:
    now = utcnow()
    delivery = db.get(WebhookDelivery, delivery_id)
    if delivery is None or delivery.status != "pending":  # deleted or resent meanwhile
        return delivery.status if delivery else None
    delivery.attempts = int(delivery.attempts or 0) + 1
    delivery.last_attempt_at = now
    delivery.lease_until = None
    delivery.response_status = result.status
    delivery.response_excerpt = _excerpt(result.body, webhook_settings.stored_response_chars)
    delivery.request_excerpt = _excerpt(body, webhook_settings.stored_request_chars)
    delivery.duration_ms = result.duration_ms
    entry = {"at": now.isoformat(), "attempt": delivery.attempts, "status": result.status,
             "error": result.error, "duration_ms": result.duration_ms}
    delivery.attempt_log = (list(delivery.attempt_log or []) + [entry])[-webhook_settings.attempt_log_size:]
    if result.ok:
        delivery.status, delivery.completed_at = "succeeded", now
        delivery.error = delivery.error_message = None
        if not test:
            db.execute(update(WebhookEndpoint).where(WebhookEndpoint.id == endpoint_id).values(
                consecutive_failures=0, failing_since=None, last_success_at=now, last_error=None))
        db.commit()
        return "succeeded"
    delivery.error, delivery.error_message = result.error, (result.message or "")[:200]
    age = now - (delivery.created_at or now)
    if delivery.attempts >= int(delivery.max_attempts or 1) or age >= timedelta(hours=webhook_settings.max_age_hours):
        delivery.status, delivery.completed_at = "failed", now
    else:
        delays = webhook_settings.retry_delays
        wait = delays[min(delivery.attempts - 1, len(delays) - 1)]
        delivery.next_attempt_at = now + timedelta(seconds=wait * random.uniform(0.9, 1.1))
    if not test:  # a test says nothing about the receiver's health: it never counts towards switching it off
        db.execute(update(WebhookEndpoint).where(WebhookEndpoint.id == endpoint_id).values(
            consecutive_failures=WebhookEndpoint.consecutive_failures + 1,
            failing_since=func.coalesce(WebhookEndpoint.failing_since, now),
            last_failure_at=now, last_error=(result.error or "failed")[:40]))
        res = db.execute(update(WebhookEndpoint).where(
            WebhookEndpoint.id == endpoint_id, WebhookEndpoint.status == "active",
            WebhookEndpoint.consecutive_failures >= webhook_settings.disable_after_failures,
            WebhookEndpoint.failing_since <= now - timedelta(hours=webhook_settings.disable_min_hours))
            .values(status="disabled", disabled_reason="failing", disabled_at=now))
        if res.rowcount:
            print(f"[saas] webhooks: endpoint {endpoint_id} switched off after repeated failures", flush=True)
    db.commit()
    return delivery.status


def deliver_now(db: Session, delivery_id: str) -> Optional[str]:
    """Claim and send one delivery in the calling thread (a test event: the answer goes straight to the page)."""
    if not claim(db, delivery_id):
        return None
    return attempt(delivery_id)


# ---- housekeeping --------------------------------------------------------------------------------------------------

def maintenance(db: Session, now: Optional[datetime] = None) -> dict:
    now = now or utcnow()
    expired = db.execute(update(WebhookDelivery).where(
        WebhookDelivery.status == "pending",
        WebhookDelivery.created_at < now - timedelta(hours=webhook_settings.max_age_hours),
        or_(WebhookDelivery.lease_until.is_(None), WebhookDelivery.lease_until < now))
        .values(status="failed", completed_at=now, lease_until=None, error="expired",
                error_message="Not delivered within three days (the endpoint was off or kept failing).")).rowcount
    cutoff = now - timedelta(days=webhook_settings.retention_days)
    old = db.query(WebhookDelivery).filter(WebhookDelivery.status != "pending",
                                           WebhookDelivery.created_at < cutoff).delete(synchronize_session=False)
    live = select(WebhookDelivery.event_id).where(WebhookDelivery.status == "pending")
    db.query(OutboundEvent).filter(OutboundEvent.created_at < cutoff, OutboundEvent.id.not_in(live)) \
        .delete(synchronize_session=False)
    db.execute(update(WebhookEndpoint).where(WebhookEndpoint.previous_secret_expires_at.is_not(None),
                                             WebhookEndpoint.previous_secret_expires_at < now)
               .values(previous_secret_sealed=None, previous_secret_expires_at=None))
    gone = [uid for (uid,) in db.query(WebhookEndpoint.user_id).join(User, User.id == WebhookEndpoint.user_id)
            .filter(User.status == "deleted").distinct().all()]
    for uid in gone:
        service.forget_user(db, uid)
    db.commit()
    return {"expired": int(expired or 0), "pruned": int(old or 0), "forgotten": len(gone)}


# ---- the loop ------------------------------------------------------------------------------------------------------

class Dispatcher:
    def __init__(self, *, session_factory=SessionLocal, workers: Optional[int] = None):
        self.sessions = session_factory
        self.workers = max(1, int(workers or webhook_settings.workers))
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=self.workers,
                                                          thread_name_prefix="saas-webhook-send")
        self.inflight: dict[concurrent.futures.Future, str] = {}  # future -> endpoint id
        self._lock = threading.Lock()
        self._last_credits = 0.0
        self._last_maintenance = 0.0

    def notice(self) -> dict:
        out = {}
        db = self.sessions()
        try:
            out["events"] = scan_jobs(db)
            if time.monotonic() - self._last_credits >= webhook_settings.credits_check_seconds:
                self._last_credits = time.monotonic()
                out["credits_low"] = check_credits(db)
            db.commit()
            if time.monotonic() - self._last_maintenance >= 3600:
                self._last_maintenance = time.monotonic()
                out["maintenance"] = maintenance(db)
        except Exception:
            db.rollback()
            log.exception("webhooks: noticing failed")
            out["error"] = "notice_failed"
        finally:
            db.close()
        return out

    def dispatch(self, *, wait: bool = False) -> int:
        """Start sending what is due; with `wait`, block until those sends are done (tests)."""
        with self._lock:
            for fut in [f for f in self.inflight if f.done()]:
                self.inflight.pop(fut, None)
            room = self.workers - len(self.inflight)
            busy = set(self.inflight.values())
        if room <= 0:
            return 0
        db = self.sessions()
        started = []
        try:
            for delivery_id in _due(db, utcnow(), room, busy):
                if not claim(db, delivery_id):
                    continue
                endpoint_id = db.query(WebhookDelivery.endpoint_id).filter(WebhookDelivery.id == delivery_id).scalar()
                fut = self.pool.submit(attempt, delivery_id, session_factory=self.sessions)
                with self._lock:
                    self.inflight[fut] = endpoint_id or ""
                started.append(fut)
        finally:
            db.close()
        if wait:
            concurrent.futures.wait(started)
        return len(started)

    def tick(self, *, wait: bool = False) -> dict:
        out = self.notice()
        out["sent"] = self.dispatch(wait=wait)
        return out

    def shutdown(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)


def configured() -> bool:
    return bool(webhook_settings.enabled)


def run_forever(stop: threading.Event, interval: Optional[float] = None) -> None:
    """Started by scripts/saas_serve.py in the web process. Prints like the other "[saas]" threads (that process
    configures no logging): a line only when something goes wrong, and then only when the error changes."""
    every = max(0.5, float(interval if interval is not None else webhook_settings.poll_seconds))
    dispatcher = Dispatcher()
    last_error = None
    try:
        while not stop.is_set():
            try:
                out = dispatcher.tick()
                err = out.get("error")
                if err and err != last_error:
                    print(f"[saas] webhooks: {err}", flush=True)
                last_error = err
            except Exception:
                log.exception("webhooks: tick failed")
            stop.wait(every)
    finally:
        dispatcher.shutdown()
