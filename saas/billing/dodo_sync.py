"""Dodo without waiting for its webhook (docs/saas/dodo.md).

The app runs on the owner's laptop: while it is off, Dodo's deliveries fail and stop after 8 attempts (about a day
and a half). So an open checkout is also checked by asking Dodo:
* `reconcile(db, payment)`: `GET /checkouts/{id}`; once its payment succeeded, `GET /payments/{id}` goes through the
  webhook's own payment.succeeded handler, so the amount is re-checked against our Payment row and the grant takes the
  same guarded status change and ledger key: webhook and reconcile, in either order, grant once. Called by
  /billing/return when the buyer comes back, and by `tick`.
* `tick`: every open Dodo checkout younger than WINDOW, then the 30-day pass reminders (pass mode sells through Dodo
  too; `remind_passes` claims each email, so running it here and in razorpay_sync sends it once).
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from ..common import utcnow
from ..db import SessionLocal
from ..models.billing import Payment
from . import providers, razorpay_sync, webhooks
from .service import OPEN_STATUSES, RetryLater

log = logging.getLogger("saas.billing.dodo_sync")

WINDOW = timedelta(days=7)
_BATCH = 50


def reconcile(db: Session, payment: Payment) -> str:
    """Ask Dodo about one checkout. Commits. Returns the outcome; never raises."""
    dodo = providers.DodoProvider()
    session = dodo.fetch(f"/checkouts/{payment.provider_order_id}") if payment.provider_order_id else None
    if session is None:
        return "unreachable"
    if session.get("payment_status") != "succeeded" or not session.get("payment_id"):
        return "pending"  # a failed attempt can still be paid on the same checkout page
    paid = dodo.fetch(f"/payments/{session['payment_id']}")
    if paid is None:
        return "unreachable"
    try:
        result, _ = webhooks._dodo_payment_succeeded(db, paid, created=webhooks._iso(paid.get("created_at")))
        db.commit()
        return result
    except RetryLater:
        db.rollback()
        return "pending"
    except Exception:
        db.rollback()
        log.exception("dodo reconcile of %s failed", payment.id)
        return "error"


def tick(db: Session, now: Optional[datetime] = None) -> dict:
    now = now or utcnow()
    out: dict[str, int] = {}
    open_ = (db.query(Payment)
             .filter(Payment.provider == "dodo", Payment.status.in_(OPEN_STATUSES),
                     Payment.provider_order_id.is_not(None), Payment.created_at >= now - WINDOW)
             .order_by(Payment.created_at).limit(_BATCH).all())
    for payment in open_:
        if (payment.meta or {}).get("mismatch"):
            continue  # already flagged for the owner; asking again would only flag it again
        result = reconcile(db, payment)
        out[result] = out.get(result, 0) + 1
    out["reminded"] = razorpay_sync.remind_passes(db, now)
    return out


def run_forever(stop: threading.Event, interval: float = 300.0) -> None:
    """Started by scripts/saas_serve.py in the web process when Dodo is configured."""
    while not stop.is_set():
        db = SessionLocal()
        try:
            tick(db)
        except Exception:
            db.rollback()
            log.exception("dodo sync: tick failed")
        finally:
            db.close()
        stop.wait(interval)
