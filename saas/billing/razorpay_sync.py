"""Razorpay without waiting for its webhook, and the 30-day pass reminder (docs/saas/razorpay.md).

The app runs on the owner's laptop: while it is off, Razorpay's webhook deliveries fail, and after 24 hours of
failures Razorpay disables the webhook. So a payment link is also checked by asking Razorpay:
* `reconcile(db, payment)`: `GET /v1/payment_links/{id}`. Paid -> the webhook's own handler with the captured
  payment, so the amount is re-checked against our Payment row and the grant goes through the same guarded status
  change and ledger key: webhook and reconcile, in either order, grant once. Expired or cancelled -> `canceled`.
  Called by /billing/return when the buyer comes back, and by `tick`.
* `tick`: every open Razorpay payment link younger than WINDOW (a link expires after 24 hours; the window covers a
  laptop that was off for days), then `remind_passes`.
* `remind_passes`: one email per pass period, REMIND_BEFORE its end, claimed with a guarded UPDATE on
  `renew_reminded_for` before it is sent (at most once, like saas.jobs.ready_mail).
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from ..auth import mailer
from ..common import utcnow
from ..config import settings
from ..db import SessionLocal
from ..models.billing import Payment, Subscription
from ..models.core import User
from . import catalog, providers, webhooks
from .service import OPEN_STATUSES

log = logging.getLogger("saas.billing.razorpay_sync")

WINDOW = timedelta(days=7)
REMIND_BEFORE = timedelta(days=3)
_BATCH = 50


def reconcile(db: Session, payment: Payment) -> str:
    """Ask Razorpay about one payment link. Commits. Returns the outcome; never raises."""
    link = providers.RazorpayProvider().fetch_payment_link(payment.provider_order_id or "")
    if link is None:
        return "unreachable"
    try:
        if link.get("status") in ("expired", "cancelled"):
            db.execute(update(Payment).where(Payment.id == payment.id, Payment.status.in_(OPEN_STATUSES))
                       .values(status="canceled", updated_at=utcnow()))
            db.commit()
            return "canceled"
        paid = next((p for p in link.get("payments") or [] if isinstance(p, dict) and p.get("status") == "captured"),
                    None)
        if link.get("status") != "paid" or paid is None:
            return "pending"
        event = {"payload": {"payment_link": {"entity": link},
                             "payment": {"entity": {"id": paid.get("payment_id"), "amount": paid.get("amount"),
                                                    "currency": paid.get("currency") or link.get("currency"),
                                                    "status": "captured"}}}}
        result, _ = webhooks._rp_payment_link_paid(db, event)
        db.commit()
        return result
    except Exception:
        db.rollback()
        log.exception("razorpay reconcile of %s failed", payment.id)
        return "error"


def _unreminded():
    return or_(Subscription.renew_reminded_for.is_(None),
               Subscription.renew_reminded_for != Subscription.current_period_end)


def remind_passes(db: Session, now: Optional[datetime] = None) -> int:
    """Email every pass that ends within REMIND_BEFORE, once per period. Returns how many were sent."""
    now = now or utcnow()
    due = (db.query(Subscription)
           .filter(Subscription.manual_renewal.is_(True), Subscription.status == "active",
                   Subscription.current_period_end > now, Subscription.current_period_end <= now + REMIND_BEFORE,
                   _unreminded()).limit(_BATCH).all())
    sent = 0
    for sub in due:
        end = sub.current_period_end
        res = db.execute(update(Subscription).where(Subscription.id == sub.id, _unreminded())
                         .values(renew_reminded_for=end))
        db.commit()
        if res.rowcount != 1:
            continue  # another process has it
        user = db.get(User, sub.user_id)
        if user is None or user.status != "active":
            continue
        plan = catalog.get_plan(db, sub.plan_slug)
        what = f"{plan.name if plan else sub.plan_slug} {catalog.plan_label('pass')}"
        day = f"{end.day} {end:%B %Y}"
        mailer.send(user.email, f"Your {settings.brand_name} {what} ends on {day}",
                    [f"Your {what} ends on {day}. It doesn't renew by itself.",
                     "Renew it on the billing page to keep getting your plan's minutes. "
                     "Minutes you already have stay until you use them."],
                    ("Renew", f"{settings.public_url.rstrip('/')}/app/billing"))
        sent += 1
    return sent


def tick(db: Session, now: Optional[datetime] = None) -> dict:
    now = now or utcnow()
    out: dict[str, int] = {}
    open_links = (db.query(Payment)
                  .filter(Payment.provider == "razorpay", Payment.status.in_(OPEN_STATUSES),
                          Payment.provider_order_id.like("plink_%"), Payment.created_at >= now - WINDOW)
                  .order_by(Payment.created_at).limit(_BATCH).all())
    for payment in open_links:
        if (payment.meta or {}).get("mismatch"):
            continue  # already flagged for the owner; asking again would only flag it again
        result = reconcile(db, payment)
        out[result] = out.get(result, 0) + 1
    out["reminded"] = remind_passes(db, now)
    return out


def run_forever(stop: threading.Event, interval: float = 300.0) -> None:
    """Started by scripts/saas_serve.py in the web process when Razorpay is configured."""
    while not stop.is_set():
        db = SessionLocal()
        try:
            tick(db)
        except Exception:
            db.rollback()
            log.exception("razorpay sync: tick failed")
        finally:
            db.close()
        stop.wait(interval)
