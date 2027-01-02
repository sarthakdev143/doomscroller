"""Stripe, Razorpay and Dodo webhooks: signature-verified over the raw body, idempotent on the event id.

Flow per delivery: verify the signature (Stripe and Dodo also check its timestamp, a 5-minute replay window)
-> refuse if this (provider, event id) was already processed -> run the handler, record the event
and commit in ONE transaction. A handler that needs a row which has not arrived yet raises RetryLater
and we answer 503 so the provider redelivers. Payloads are parsed defensively: Stripe moved invoice
fields under `parent.subscription_details` in recent API versions, so both shapes are read.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import compat
from ..auth.errors import ApiRoute
from ..common import client_ip, utcnow
from ..config import settings
from ..db import SessionLocal
from ..models.billing import Payment, PendingClaim, Subscription, WebhookEvent
from . import catalog, providers, service
from .service import RetryLater, from_unix

log = logging.getLogger("saas.billing.webhooks")
router = APIRouter(route_class=ApiRoute)

Handler = Callable[[Session, dict], tuple[str, str]]


def _get(d: Any, *path: str) -> Any:
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def process_event(provider: str, event_id: str, event_type: str, handler: Optional[Handler], payload: dict) -> JSONResponse:
    db = SessionLocal()
    try:
        # c18 (#313 family): lookup and insert must use the SAME stored key form; claim_key hashes >160-char ids
        # (<=160 unchanged byte-for-byte) so a long-id replay dedupes instead of rerunning, and distinct long ids
        # sharing a 160-char prefix never collide into the unique constraint.
        key = service.claim_key(event_id)
        if db.query(WebhookEvent.id).filter(WebhookEvent.provider == provider, WebhookEvent.event_id == key).first():
            return JSONResponse({"ok": True, "duplicate": True})
        if handler is None:
            status, detail = "ignored", "unhandled event type"
        else:
            status, detail = handler(db, payload)
        db.add(WebhookEvent(provider=provider, event_id=key, event_type=event_type[:80], status=status,
                            detail=detail[:1000] if detail else None))
        db.commit()
        return JSONResponse({"ok": True, "status": status})
    except IntegrityError:
        db.rollback()  # a concurrent delivery of the same event won
        return JSONResponse({"ok": True, "duplicate": True})
    except RetryLater as exc:
        db.rollback()
        log.info("%s %s deferred: %s", provider, event_type, exc)
        return JSONResponse({"error": "retry_later", "message": str(exc)}, status_code=503)
    except Exception:
        db.rollback()
        log.exception("%s webhook %s (%s) failed", provider, event_id, event_type)
        return JSONResponse({"error": "internal_error", "message": "Processing failed."}, status_code=500)
    finally:
        db.close()


def _unmatched_payment(db: Session, provider: str, external_id: str, event_type: str, email: str,
                       payload: dict) -> tuple[str, str]:
    """#151: a captured payment we could not match to a local Payment. Keep it for an operator review
    (never silently drop collected money) and log it high. Unmatched claims are not auto-claimed."""
    ext = service.claim_key(external_id)  # c18 (#313 family): hashed >160 form dedupes and stores alike; <=160 unchanged
    existing = db.query(PendingClaim).filter(PendingClaim.provider == provider,
                                             PendingClaim.external_id == ext).one_or_none()
    if existing is None:
        db.add(PendingClaim(provider=provider, external_id=ext, email=str(email or "").strip().lower()[:320],
                            event_type=event_type[:60], payload=payload or {}, status="unmatched",
                            reason="no_matching_payment"))
    norm_email = str(email or "").strip().lower()
    # #201: hash the payer address (same `acct:` bucket as login_failed) instead of storing it raw; the
    # operator reviews the PendingClaim row above, which still carries the address until deletion scrubs it.
    email_hash = "acct:" + hashlib.sha256(norm_email.encode("utf-8")).hexdigest()[:32]
    compat.log_event(db, "payment_unmatched_captured", "high",
                     detail={"provider": provider, "ref": ext, "email_hash": email_hash})
    return "deferred", "no_matching_payment"


def _reject(provider: str, request: Request, reason: str) -> JSONResponse:
    db = SessionLocal()
    try:
        compat.log_event(db, "webhook_rejected", "medium", ip=client_ip(request), detail={"provider": provider,
                                                                                          "reason": reason})
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()
    return JSONResponse({"error": "invalid_signature", "message": "Signature verification failed."}, status_code=400)


# ---- Stripe ---------------------------------------------------------------------------------------

def _stripe_payment_for_session(db: Session, obj: dict) -> Optional[Payment]:
    pid = obj.get("client_reference_id") or _get(obj, "metadata", "payment_id")
    if not pid:
        return None
    payment = db.get(Payment, str(pid))
    if payment is None or payment.provider != "stripe" or payment.provider_order_id != obj.get("id"):
        return None
    return payment


def _stripe_checkout_completed(db: Session, obj: dict) -> tuple[str, str]:
    payment = _stripe_payment_for_session(db, obj)
    if payment is None:
        pid = obj.get("client_reference_id") or _get(obj, "metadata", "payment_id")
        local = db.get(Payment, str(pid)) if pid else None
        if local is None and obj.get("payment_status") in ("paid", "no_payment_required"):
            email = obj.get("customer_email") or _get(obj, "customer_details", "email") or ""
            return _unmatched_payment(db, "stripe", f"cs:{obj.get('id')}", "checkout.session.completed",
                                      email, obj)
        return "ignored", "no matching payment"
    if obj.get("mode") == "subscription":
        sub = db.get(Subscription, payment.subscription_id) if payment.subscription_id else None
        if sub is None:
            return "ignored", "no subscription row"
        if obj.get("subscription"):
            sub.provider_subscription_id = str(obj["subscription"])
        if obj.get("customer"):
            sub.provider_customer_id = str(obj["customer"])
        return "processed", "subscription linked"
    if obj.get("payment_status") != "paid":
        return "ignored", "not paid yet"
    result = service.fulfil_one_time(db, payment, amount_minor=obj.get("amount_total"), currency=obj.get("currency"),
                                     provider_payment_id=obj.get("payment_intent"))
    return result, payment.id


def _stripe_invoice_subscription(obj: dict) -> tuple[Optional[str], dict]:
    sub_id = obj.get("subscription") or _get(obj, "parent", "subscription_details", "subscription")
    meta = (_get(obj, "parent", "subscription_details", "metadata") or _get(obj, "subscription_details", "metadata")
            or {})
    if isinstance(sub_id, dict):
        sub_id = sub_id.get("id")
    return (str(sub_id) if sub_id else None), (meta if isinstance(meta, dict) else {})


def _stripe_invoice_period(obj: dict):
    for line in _get(obj, "lines", "data") or []:
        if not isinstance(line, dict):
            continue
        line_amount = service._exact_int(line.get("amount"))
        if line_amount is not None and line_amount < 0:
            continue  # #205: the period comes from the new-plan line, not an old-plan credit line
        period = line.get("period")
        if isinstance(period, dict) and period.get("start") and period.get("end"):
            return from_unix(period["start"]), from_unix(period["end"])
    return from_unix(obj.get("period_start")), from_unix(obj.get("period_end"))


def _plan_state(sub: Subscription) -> tuple:
    return (sub.plan_slug, sub.monthly_credits, sub.interval, sub.currency, sub.amount_minor)


def _restore_plan_state(sub: Subscription, state: tuple) -> None:
    (sub.plan_slug, sub.monthly_credits, sub.interval, sub.currency, sub.amount_minor) = state


def _migrate_plan(sub: Subscription, plan, price) -> None:
    sub.plan_slug = plan.slug
    sub.monthly_credits = plan.monthly_credits
    sub.interval = price.interval
    sub.currency = price.currency
    sub.amount_minor = price.amount_minor


def _stamp_sub(sub: Subscription, created) -> None:
    """#231: paid-invoice/charge watermark (`last_event_at`). Snapshot-only events never call this."""
    if created is not None and (sub.last_event_at is None or created > sub.last_event_at):
        sub.last_event_at = created


def _stamp_snapshot(sub: Subscription, created) -> None:
    """#231: lifecycle-snapshot watermark (`last_snapshot_at`), separate from the paid-grant watermark."""
    if created is not None and (sub.last_snapshot_at is None or created > sub.last_snapshot_at):
        sub.last_snapshot_at = created


def _snapshot_stale(sub: Subscription, created) -> bool:
    """#231/#224 stale against newer paid grant or snapshot; #233 fail-closed when timestamp missing/unparseable."""
    if created is None:
        return True
    return ((sub.last_event_at is not None and created < sub.last_event_at)
            or (sub.last_snapshot_at is not None and created < sub.last_snapshot_at))


def _snapshot_newer(sub: Subscription, created) -> bool:
    """#231/#232/#224: an older paid event still grants its money/period but keeps the newer snapshot's lifecycle state."""
    return created is not None and sub.last_snapshot_at is not None and created < sub.last_snapshot_at


def _paid_stale(sub: Subscription, created, period_end=None) -> bool:
    """#223/#231: a paid invoice/charge is stale against the paid-grant watermark only; a newer
    snapshot event that granted nothing never makes a later-delivered renewal/switch stale. The one
    snapshot case kept (#209): an invoice older than a newer snapshot that would rewind the newer paid
    period stays money-only. #336: in that snapshot window an unknown period end also stays money-only
    (it never proves the period extends the current one, BMC #280 shape); a fresh event above both
    watermarks keeps the trusted synthesis path. #233: money events with no timestamp keep the legacy
    unordered record path (captured money must still be recorded; existing providers/tests omit them)."""
    if created is None:
        return False
    if sub.last_event_at is not None and created < sub.last_event_at:
        return True
    return (sub.last_snapshot_at is not None and created < sub.last_snapshot_at
            and (period_end is None or (sub.current_period_end is not None
                                         and period_end < sub.current_period_end)))


def _stripe_invoice_plan_price(obj: dict) -> tuple[Optional[int], Optional[str]]:
    """(unit amount, interval) of the first priced invoice line, for a subscription_update plan switch."""
    for line in _get(obj, "lines", "data") or []:
        if not isinstance(line, dict):
            continue
        line_amount = service._exact_int(line.get("amount"))
        if line_amount is not None and line_amount < 0:
            continue  # #205: skip negative proration credit lines (unused time on the old plan)
        price = line.get("price") if isinstance(line.get("price"), dict) else {}
        recurring = price.get("recurring") if isinstance(price.get("recurring"), dict) else {}
        amount = price.get("unit_amount") if price.get("unit_amount") is not None else line.get("amount")
        interval = recurring.get("interval") if recurring.get("interval") in ("month", "year") else None
        if amount is not None:
            return service._exact_int(amount), interval
    return None, None


def _stripe_invoice_paid(db: Session, obj: dict, created=None) -> tuple[str, str]:
    reason = obj.get("billing_reason")
    if reason not in ("subscription_create", "subscription_cycle", "subscription_update"):
        return "ignored", f"billing_reason {reason}"
    ext_id, meta = _stripe_invoice_subscription(obj)
    sub = None
    if ext_id:
        sub = db.query(Subscription).filter(Subscription.provider == "stripe",
                                            Subscription.provider_subscription_id == ext_id).one_or_none()
    linked = False
    if sub is None and meta.get("sub_id"):
        cand = db.get(Subscription, str(meta["sub_id"]))
        if cand is not None and cand.provider == "stripe" and (cand.provider_subscription_id in (None, ext_id)):
            initial = db.query(Payment).filter(Payment.subscription_id == cand.id).order_by(Payment.created_at).first()
            if initial is not None and str(meta.get("payment_id") or "") == initial.id:
                sub = cand
                if ext_id:
                    linked = sub.provider_subscription_id is None
                    sub.provider_subscription_id = ext_id
    if sub is None:
        raise RetryLater("subscription not linked yet")
    # #327: a pre-invoice dispute (or #326 refund) whose charge fetch carried no invoice id files
    # its tombstone under the PaymentIntent alone, while record_subscription_payment checks only the
    # invoice refs below -- so a pi tombstone for this invoice's pi must block activation here too.
    _pi = obj.get("payment_intent")
    _pi = _pi.get("id") if isinstance(_pi, dict) else _pi
    if _pi and service.refunded_before_paid(db, "stripe", str(_pi)):
        return "duplicate", sub.id
    # #209 review: a delayed older invoice still records money/credits, but never rewrites the newer
    # status/cancel snapshot or rewinds a newer period. #223: a stale update/cycle records money only —
    # it never migrates the plan or trims/grants credits (the newer event already did that).
    start, end = _stripe_invoice_period(obj)
    stale = _paid_stale(sub, created, end)
    snapshot_newer = _snapshot_newer(sub, created)
    keep_status = sub.status if stale else None
    keep_flags = (sub.cancel_at_period_end, sub.canceled_at) if stale else None
    keep_period = (sub.current_period_start, sub.current_period_end) if stale else None
    before = None
    prorated_paid = None
    stale_item = None
    if reason == "subscription_update" and sub.status not in service.TERMINAL_SUBSCRIPTION_STATUSES:
        # #147: the provider confirmed a plan switch; map the invoice line's price to a catalog plan and
        # validate the collected amount BEFORE migrating or recording anything (a wrong amount mutates nothing).
        # #205: Stripe prorates a mid-cycle switch, so the collected amount is >0 and <= the new plan's price.
        unit, interval = _stripe_invoice_plan_price(obj)
        mapped = catalog.plan_for_price(db, unit, obj.get("currency"), interval or sub.interval)
        paid = service._exact_int(obj.get("amount_paid"))
        currency = str(obj.get("currency") or "").upper()
        if mapped is None or paid is None or obj.get("status") not in (None, "paid") \
                or currency != mapped[1].currency.upper() or paid <= 0 or paid > mapped[1].amount_minor:
            compat.log_event(db, "plan_change_unmapped", "high",
                             detail={"provider": "stripe", "sub": sub.id, "unit": unit,
                                     "amount_paid": obj.get("amount_paid"), "currency": obj.get("currency")})
            if linked:
                sub.provider_subscription_id = None  # a rejected switch links nothing
            return "rejected", "no matching plan price"
        if stale:
            stale_item = (mapped[0].slug, mapped[1].interval, mapped[1].currency, mapped[1].amount_minor)
        else:
            before = _plan_state(sub)
            _migrate_plan(sub, mapped[0], mapped[1])
            if paid != mapped[1].amount_minor:
                prorated_paid = paid
    elif reason == "subscription_cycle" and sub.status not in service.TERMINAL_SUBSCRIPTION_STATUSES:
        # #205: a later full-price cycle at a different known plan (the switch's update was lost or
        # rejected) migrates the subscription instead of rejecting every invoice against the stale price.
        unit, interval = _stripe_invoice_plan_price(obj)
        mapped = catalog.plan_for_price(db, unit, obj.get("currency"), interval or sub.interval)
        paid = service._exact_int(obj.get("amount_paid"))
        if mapped is not None and paid == mapped[1].amount_minor \
                and str(obj.get("currency") or "").upper() == mapped[1].currency.upper():
            if stale:
                stale_item = (mapped[0].slug, mapped[1].interval, mapped[1].currency, mapped[1].amount_minor)
            elif mapped[1].amount_minor != sub.amount_minor or mapped[0].slug != sub.plan_slug:
                before = _plan_state(sub)
                _migrate_plan(sub, mapped[0], mapped[1])
    stale_record = stale and reason in ("subscription_update", "subscription_cycle")
    paid_exact = service._exact_int(obj.get("amount_paid"))
    result = service.record_subscription_payment(
        db, sub, provider_ref=str(obj.get("id")), provider_payment_id=str(obj.get("id")),
        amount_minor=obj.get("amount_paid"), currency=obj.get("currency"), period_start=start, period_end=end,
        first=(reason == "subscription_create"), collected_minor=obj.get("amount_paid"),
        collect_minor=paid_exact if stale_record else prorated_paid,
        stale=stale_record, record_item=stale_item if stale_record else None, keep_lifecycle=snapshot_newer)
    if before is not None and result != "processed":
        _restore_plan_state(sub, before)  # a rejected switch never leaves the sub half-migrated
    if result == "processed":
        if stale:
            if keep_status != "incomplete":
                sub.status = keep_status
            sub.cancel_at_period_end, sub.canceled_at = keep_flags
            if keep_period[1] is not None and end is not None and end < keep_period[1]:
                sub.current_period_start, sub.current_period_end = keep_period
        # #207: keep the PaymentIntent on subscription invoice payments (session id stays provider_order_id).
        pi = obj.get("payment_intent")
        if isinstance(pi, dict):
            pi = pi.get("id")
        if pi:
            paid_row = service.existing_payment_for_ref(db, "stripe", str(obj.get("id")))
            if paid_row is not None:
                paid_row.meta = {**(paid_row.meta or {}), "stripe_payment_intent": str(pi)}
        if not stale:
            _stamp_sub(sub, created)
    return result, sub.id


_STRIPE_SUB_STATUS = {"active": "active", "trialing": "active", "past_due": "past_due", "unpaid": "past_due",
                      "canceled": "canceled", "incomplete_expired": "canceled", "incomplete": "incomplete"}


def _stripe_subscription_updated(db: Session, obj: dict, created=None) -> tuple[str, str]:
    sub = db.query(Subscription).filter(Subscription.provider == "stripe",
                                        Subscription.provider_subscription_id == obj.get("id")).one_or_none()
    if sub is None:
        raise RetryLater("subscription not linked yet")  # #329: snapshot may precede the link event; never ack-and-drop it
    if sub.status in service.TERMINAL_SUBSCRIPTION_STATUSES:  # #97: never resurrect a deleted subscription
        return "ignored", "subscription already ended"
    # #209/#149/#231: signed event `created` orders lifecycle snapshots against the newer paid grant or
    # snapshot; an older one never mutates the sub. #233: an unparseable/missing one is ignored once ordered.
    if _snapshot_stale(sub, created):
        return "ignored", "stale event"
    sub.cancel_at_period_end = bool(obj.get("cancel_at_period_end"))
    status = _STRIPE_SUB_STATUS.get(str(obj.get("status")), sub.status)
    if status == "canceled":
        service.end_subscription(db, sub)
    elif sub.status != "incomplete":  # only a paid invoice activates an incomplete subscription
        sub.status = status
    _stamp_snapshot(sub, created)
    return "processed", sub.id


def _stripe_subscription_deleted(db: Session, obj: dict, created=None) -> tuple[str, str]:
    sub = db.query(Subscription).filter(Subscription.provider == "stripe",
                                        Subscription.provider_subscription_id == obj.get("id")).one_or_none()
    if sub is None:
        raise RetryLater("subscription not linked yet")  # #329: same pre-link reorder window as updated
    if _snapshot_stale(sub, created):
        return "ignored", "stale event"
    service.end_subscription(db, sub)
    _stamp_snapshot(sub, created)
    return "processed", sub.id


def _stripe_find_payment_for_charge(db: Session, charge: dict) -> Optional[Payment]:
    pi = charge.get("payment_intent")
    if isinstance(pi, dict):
        pi = pi.get("id")
    if pi:
        p = db.query(Payment).filter(Payment.provider == "stripe", Payment.provider_payment_id == str(pi)).first()
        if p is not None:
            return p
        # #207: subscription invoice payments keep the PaymentIntent in meta (invoice id is provider_payment_id).
        p = (db.query(Payment)
             .filter(Payment.provider == "stripe",
                     Payment.meta["stripe_payment_intent"].as_string() == str(pi)).first())
        if p is not None:
            return p
    pid = _get(charge, "metadata", "payment_id")
    if pid:
        p = db.get(Payment, str(pid))
        if p is not None and p.provider == "stripe":
            return p
    inv = charge.get("invoice")
    if isinstance(inv, dict):
        inv = inv.get("id")
    if inv:
        # #207: the first subscription invoice payment keeps provider_order_id = checkout session id
        # and stores the invoice id as provider_payment_id; renewals store it as provider_order_id.
        return (db.query(Payment)
                .filter(Payment.provider == "stripe",
                        or_(Payment.provider_order_id == str(inv), Payment.provider_payment_id == str(inv)))
                .first())
    return None


def _stripe_charge_refunded(db: Session, obj: dict) -> tuple[str, str]:
    payment = _stripe_find_payment_for_charge(db, obj)
    if payment is None:
        compat.log_event(db, "refund_unmatched", "high", detail={"provider": "stripe", "charge": obj.get("id")})
        # #326: tombstone under the key fulfilment stores/looks up (invoice id for subscription
        # charges, else the PaymentIntent a pack fulfilment stores), so the later paid event grants 0.
        inv = obj.get("invoice")
        inv = inv.get("id") if isinstance(inv, dict) else inv
        pi = obj.get("payment_intent")
        pi = pi.get("id") if isinstance(pi, dict) else pi
        if inv or pi:
            claim = service.file_refund_tombstone(db, "stripe", str(inv or pi), event_type="charge.refunded",
                                                  payload=obj)
            return "processed", claim.id
        return "ignored", "no matching payment"
    refunded = int(obj.get("amount_refunded") or 0)
    key = f"{obj.get('id') or ''}:{refunded}"
    seen = list((payment.meta or {}).get("stripe_refunds", []))
    if key in seen:
        return "duplicate", "refund already counted"
    seen.append(key)
    payment.meta = {**(payment.meta or {}), "stripe_refunds": seen}
    out = service.reverse_payment(db, payment, reason="refund", refunded_minor=refunded, ref=str(obj.get("id")))
    return "processed", f"{payment.id} reversed {out['reversed']}"


def _stripe_dispute_created(db: Session, obj: dict) -> tuple[str, str]:
    charge: dict = {"payment_intent": obj.get("payment_intent"), "id": obj.get("charge")}
    payment = _stripe_find_payment_for_charge(db, charge) if charge.get("payment_intent") else None
    fetched = None
    if payment is None and obj.get("charge"):
        fetched = providers.StripeProvider().fetch_charge(str(obj["charge"]))
        if fetched:
            payment = _stripe_find_payment_for_charge(db, fetched)
    if payment is None:
        compat.log_event(db, "chargeback_unmatched", "critical", detail={"provider": "stripe", "dispute": obj.get("id")})
        # #327: tombstone under the key fulfilment stores/looks up (invoice id for subscription
        # charges, else the PaymentIntent), mirroring the refund leg incl. fetched-charge fields
        # when the fetch returned a charge but the lookup still missed, so later paid grants 0.
        inv = pi = None
        for src in ((fetched, obj) if fetched else (obj,)):
            if inv is None:
                v = src.get("invoice")
                inv = v.get("id") if isinstance(v, dict) else v
            if pi is None:
                v = src.get("payment_intent")
                pi = v.get("id") if isinstance(v, dict) else v
        if inv or pi:
            payload = {**obj, "fetched_charge": fetched} if fetched else obj
            claim = service.file_refund_tombstone(db, "stripe", str(inv or pi), event_type="charge.dispute.created",
                                                  payload=payload, reason="disputed_before_paid")
            return "processed", claim.id
        return "ignored", "no matching payment"
    out = service.reverse_payment(db, payment, reason="chargeback", ref=str(obj.get("id")))
    return "processed", f"{payment.id} reversed {out['reversed']}"


_STRIPE: dict[str, Handler] = {
    "checkout.session.completed": _stripe_checkout_completed,
    "checkout.session.async_payment_succeeded": _stripe_checkout_completed,
    "invoice.paid": _stripe_invoice_paid,
    "customer.subscription.updated": _stripe_subscription_updated,
    "customer.subscription.deleted": _stripe_subscription_deleted,
    "charge.refunded": _stripe_charge_refunded,
    "charge.dispute.created": _stripe_dispute_created,
}


def _stripe_handler(event: dict) -> Optional[Handler]:
    etype = str(event.get("type"))
    fn = _STRIPE.get(etype)
    if fn is None:
        return None
    if etype in ("invoice.paid", "customer.subscription.updated", "customer.subscription.deleted"):
        created = from_unix(event.get("created"))
        return lambda db, payload: fn(db, _get(payload, "data", "object") or {}, created=created)
    return lambda db, payload: fn(db, _get(payload, "data", "object") or {})


@router.post("/webhooks/stripe")
async def stripe_webhook(request: Request):
    raw = await request.body()
    if not settings.stripe_webhook_secret:
        return JSONResponse({"error": "not_configured", "message": "Stripe webhooks are not configured."}, status_code=503)
    if not providers.verify_stripe_signature(raw, request.headers.get("stripe-signature"),
                                             settings.stripe_webhook_secret, tolerance=settings.webhook_tolerance_s):
        return await run_in_threadpool(_reject, "stripe", request, "signature")
    try:
        event = json.loads(raw)
        event_id = str(event["id"])
    except (ValueError, KeyError, TypeError):
        return JSONResponse({"error": "invalid_payload", "message": "Unreadable event."}, status_code=400)
    return await run_in_threadpool(process_event, "stripe", event_id, str(event.get("type", "")),
                                   _stripe_handler(event), event)


# ---- Razorpay -------------------------------------------------------------------------------------

def _rp_entity(payload: dict, name: str) -> dict:
    return _get(payload, "payload", name, "entity") or {}


def _rp_payment_link_paid(db: Session, payload: dict) -> tuple[str, str]:
    link = _rp_entity(payload, "payment_link")
    pay = _rp_entity(payload, "payment")
    pid = link.get("reference_id") or _get(link, "notes", "payment_id")
    local = db.get(Payment, str(pid)) if pid else None
    payment = local if local is not None and local.provider == "razorpay" \
        and local.provider_order_id == link.get("id") else None
    if payment is None:
        captured = (link.get("status") == "paid" or pay.get("status") == "captured") \
            and link.get("status") in (None, "paid") and pay.get("status") in (None, "captured")
        if local is None and captured:
            email = _get(pay, "email") or _get(link, "notes", "email") or _get(link, "customer", "email") or ""
            return _unmatched_payment(db, "razorpay", f"pay:{pay.get('id') or link.get('id') or pid}",
                                      "payment_link.paid", email, payload)
        return "ignored", "no matching payment"
    if link.get("status") not in (None, "paid") or pay.get("status") not in (None, "captured"):
        return "ignored", "not captured"
    result = service.fulfil_one_time(db, payment, amount_minor=pay.get("amount", link.get("amount_paid")),
                                     currency=pay.get("currency") or link.get("currency"),
                                     provider_payment_id=pay.get("id"))
    return result, payment.id


def _rp_subscription(db: Session, entity: dict) -> Optional[Subscription]:
    sub = db.query(Subscription).filter(Subscription.provider == "razorpay",
                                        Subscription.provider_subscription_id == entity.get("id")).one_or_none()
    if sub is None and _get(entity, "notes", "sub_id"):
        cand = db.get(Subscription, str(entity["notes"]["sub_id"]))
        if cand is not None and cand.provider == "razorpay" and cand.provider_subscription_id in (None, entity.get("id")):
            sub = cand
            sub.provider_subscription_id = entity.get("id")
    return sub


def _rp_subscription_charged(db: Session, payload: dict, created=None) -> tuple[str, str]:
    ent = _rp_entity(payload, "subscription")
    pay = _rp_entity(payload, "payment")
    sub = _rp_subscription(db, ent)
    if sub is None:
        raise RetryLater("subscription not known yet")
    if not pay.get("id"):
        return "ignored", "no payment in event"
    first = sub.status == "incomplete"
    period_start, period_end = from_unix(ent.get("current_start")), from_unix(ent.get("current_end"))
    stale = _paid_stale(sub, created, period_end)
    snapshot_newer = _snapshot_newer(sub, created)
    result = service.record_subscription_payment(
        db, sub, provider_ref=str(pay["id"]), provider_payment_id=str(pay["id"]), amount_minor=pay.get("amount"),
        currency=pay.get("currency"), period_start=period_start,
        period_end=period_end, first=first, collected_minor=pay.get("amount"),
        collect_minor=(service._exact_int(pay.get("amount")) if stale else None), stale=stale,
        keep_lifecycle=snapshot_newer)
    if result == "processed" and not stale:
        _stamp_sub(sub, created)
    return result, sub.id


def _rp_subscription_ended(db: Session, payload: dict, created=None) -> tuple[str, str]:
    sub = _rp_subscription(db, _rp_entity(payload, "subscription"))
    if sub is None:
        return "ignored", "unknown subscription"
    if _snapshot_stale(sub, created):
        return "ignored", "stale event"  # #224/#231/#233: created_at orders lifecycle snapshots (fail-closed)
    if payload.get("event") == "subscription.halted":
        if sub.status in service.TERMINAL_SUBSCRIPTION_STATUSES:  # #97: halted after cancel stays canceled
            return "ignored", "subscription already ended"
        sub.status = "past_due"
        sub.canceled_at = sub.canceled_at or utcnow()  # #98: a never-charged halted sub still ages out after grace
    else:
        service.end_subscription(db, sub)
    _stamp_snapshot(sub, created)
    return "processed", sub.id


def _rp_payment_for(db: Session, razorpay_payment_id: Optional[str]) -> Optional[Payment]:
    if not razorpay_payment_id:
        return None
    return db.query(Payment).filter(Payment.provider == "razorpay",
                                    Payment.provider_payment_id == str(razorpay_payment_id)).first()


def _rp_refund(db: Session, payload: dict) -> tuple[str, str]:
    refund = _rp_entity(payload, "refund")
    pay = _rp_entity(payload, "payment")
    payment = _rp_payment_for(db, refund.get("payment_id") or pay.get("id"))
    if payment is None:
        compat.log_event(db, "refund_unmatched", "high", detail={"provider": "razorpay", "refund": refund.get("id")})
        # #326: tombstone under the provider payment id fulfilment stores/looks up, so the later
        # paid event (webhook or reconcile) grants 0. No link id exists in any in-repo refund shape.
        key = refund.get("payment_id") or pay.get("id")
        if key:
            claim = service.file_refund_tombstone(db, "razorpay", str(key), event_type="refund.processed",
                                                  payload=payload, email=pay.get("email") or "")
            return "processed", claim.id
        return "ignored", "no matching payment"
    # #227: honor refund_ids even when the payment snapshot carries amount_refunded; the same refund
    # arrives under both payment.refunded and refund.processed with distinct event ids.
    rid = refund.get("id")
    seen = list((payment.meta or {}).get("refund_ids", []))
    if rid is not None and rid in seen:
        return "duplicate", "refund already counted"
    if rid is not None:
        seen.append(rid)
        payment.meta = {**(payment.meta or {}), "refund_ids": seen}
    if pay.get("amount_refunded") is not None:
        total = int(pay["amount_refunded"])
    else:
        total = int(payment.refunded_minor or 0) + int(refund.get("amount") or 0)
    out = service.reverse_payment(db, payment, reason="refund", refunded_minor=total, ref=str(refund.get("id")))
    return "processed", f"{payment.id} reversed {out['reversed']}"


def _rp_dispute(db: Session, payload: dict) -> tuple[str, str]:
    dispute = _rp_entity(payload, "dispute")
    pay = _rp_entity(payload, "payment")
    key = dispute.get("payment_id") or pay.get("id")
    payment = _rp_payment_for(db, key)
    if payment is None:
        compat.log_event(db, "chargeback_unmatched", "critical", detail={"provider": "razorpay", "dispute": dispute.get("id")})
        # #327: tombstone under the provider payment id fulfilment stores/looks up, so the later
        # paid event grants 0 (mirrors the #326 refund leg).
        if key:
            claim = service.file_refund_tombstone(db, "razorpay", str(key), event_type="payment.dispute.created",
                                                  payload=payload, email=pay.get("email") or "",
                                                  reason="disputed_before_paid")
            return "processed", claim.id
        return "ignored", "no matching payment"
    out = service.reverse_payment(db, payment, reason="chargeback", ref=str(dispute.get("id")))
    return "processed", f"{payment.id} reversed {out['reversed']}"


_RAZORPAY: dict[str, Handler] = {
    "payment_link.paid": _rp_payment_link_paid,
    "subscription.charged": _rp_subscription_charged,
    "subscription.cancelled": _rp_subscription_ended,
    "subscription.completed": _rp_subscription_ended,
    "subscription.halted": _rp_subscription_ended,
    "refund.processed": _rp_refund,
    "payment.refunded": _rp_refund,
    "payment.dispute.created": _rp_dispute,
}


@router.post("/webhooks/razorpay")
async def razorpay_webhook(request: Request):
    raw = await request.body()
    if not settings.razorpay_webhook_secret:
        return JSONResponse({"error": "not_configured", "message": "Razorpay webhooks are not configured."},
                            status_code=503)
    if not providers.verify_razorpay_signature(raw, request.headers.get("x-razorpay-signature"),
                                               settings.razorpay_webhook_secret):
        return await run_in_threadpool(_reject, "razorpay", request, "signature")
    try:
        event = json.loads(raw)
        etype = str(event.get("event", ""))
    except (ValueError, TypeError, AttributeError):
        return JSONResponse({"error": "invalid_payload", "message": "Unreadable event."}, status_code=400)
    event_id = request.headers.get("x-razorpay-event-id") or ("sha256:" + hashlib.sha256(raw).hexdigest())
    fn = _RAZORPAY.get(etype)
    handler = fn
    if fn is not None and etype in ("subscription.charged", "subscription.cancelled", "subscription.completed",
                                    "subscription.halted"):
        created = from_unix(event.get("created_at"))
        handler = lambda db, payload, fn=fn, created=created: fn(db, payload, created=created)
    return await run_in_threadpool(process_event, "razorpay", event_id, etype, handler, event)


# ---- Dodo -----------------------------------------------------------------------------------------
# `data` is the Payment, Subscription, Refund or Dispute object (docs.dodopayments.com/developer-resources/webhooks).

def _iso(value) -> Optional[datetime]:
    """#233: Dodo's signed envelope `timestamp` is an ISO-8601 string (docs/fixtures); numeric epoch
    seconds (int/float) are accepted too. Comparisons use whole seconds like Stripe/Razorpay
    (`from_unix`), so a sub-second ISO fraction cannot make an equal-second event look older."""
    try:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            parsed = datetime.fromtimestamp(float(value), tz=timezone.utc)
        else:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return parsed.replace(microsecond=0)


def _dodo_payment_for_checkout(db: Session, data: dict) -> Optional[Payment]:
    pid = _get(data, "metadata", "payment_id")
    payment = db.get(Payment, str(pid)) if pid else None
    if payment is None or payment.provider != "dodo" or payment.provider_order_id != data.get("checkout_session_id"):
        return None
    return payment


def _dodo_paid(db: Session, dodo_payment_id) -> Optional[Payment]:
    if not dodo_payment_id:
        return None
    return db.query(Payment).filter(Payment.provider == "dodo",
                                    Payment.provider_payment_id == str(dodo_payment_id)).first()


def _dodo_subscription(db: Session, ext_id) -> Optional[Subscription]:
    if not ext_id:
        return None
    return db.query(Subscription).filter(Subscription.provider == "dodo",
                                         Subscription.provider_subscription_id == str(ext_id)).one_or_none()


def _dodo_charge(db: Session, sub: Subscription, dodo_payment_id: str, *, amount_minor, currency, start, end,
                 first: bool, total=None, collected_minor=None, stale: bool = False, record_item=None,
                 keep_lifecycle: bool = False) -> str:
    """One paid subscription period, whichever event reports it (payment.succeeded or subscription.renewed)."""
    existing = _dodo_paid(db, dodo_payment_id)
    if existing is not None:
        if total is not None:  # #101: a later payment.succeeded carries the tax-inclusive total the renewal lacked
            new_total = int(total)
            old_basis = service._exact_int((existing.meta or {}).get("dodo_total")) \
                or int(existing.amount_minor or 0)
            existing.meta = {**(existing.meta or {}), "dodo_total": new_total}
            # #337: a partial refund booked before this companion scaled against the pre-tax
            # fallback (old_basis). Rescale late rather than deferring refunds on RetryLater:
            # the companion is not guaranteed to arrive, and the reversal is already booked.
            gross_refunded = service._exact_int((existing.meta or {}).get("dodo_refunded")) or 0
            if gross_refunded > 0 and new_total != old_basis and new_total > 0 \
                    and int(existing.amount_minor or 0) > 0 and int(existing.credits or 0) > 0:
                # Mirror _dodo_refund's floor scale so the result matches companion-first order.
                corrected = min(int(existing.amount_minor),
                                int(existing.amount_minor) * gross_refunded // new_total)
                amount = int(existing.amount_minor)
                target = (2 * corrected * int(existing.credits) + amount) // (2 * amount)
                service.rescale_partial_reversal(db, existing, target=target, refunded_minor=corrected)
        return "duplicate"
    result = service.record_subscription_payment(
        db, sub, provider_ref=dodo_payment_id, provider_payment_id=dodo_payment_id, amount_minor=amount_minor,
        currency=currency, period_start=start, period_end=end, first=first,
        collected_minor=collected_minor, stale=stale,
        collect_minor=(service._exact_int(amount_minor) if stale else None),
        record_item=record_item if stale else None, keep_lifecycle=keep_lifecycle)
    paid = _dodo_paid(db, dodo_payment_id) if result == "processed" and total is not None else None
    if paid is not None:
        paid.meta = {**(paid.meta or {}), "dodo_total": int(total)}  # with tax: scales a partial refund
    return result


def _dodo_total_and_tax(data: dict) -> tuple[Optional[int], Optional[int]]:
    total = data.get("total_amount")
    try:
        total_int = int(total) if total is not None and not isinstance(total, bool) else None
    except (TypeError, ValueError):
        total_int = None
    tax = data.get("tax")
    pre_tax: Optional[int] = None
    if total_int is not None and tax is not None and not isinstance(tax, bool):
        try:
            pre_tax = total_int - int(tax)  # our prices exclude tax
        except (TypeError, ValueError):
            pre_tax = None
    return total_int, pre_tax


def _dodo_recorded_pretax(db: Session, sub: Subscription, total: int) -> Optional[int]:
    """#205: Dodo omitted `tax`; derive the pre-tax amount from the tax rate recorded on earlier payments."""
    rows = (db.query(Payment)
            .filter(Payment.provider == "dodo", Payment.subscription_id == sub.id,
                    Payment.status.in_(service.PAID_STATUSES))
            .order_by(Payment.created_at.desc()).all())
    for row in rows:
        recorded_total = service._exact_int((row.meta or {}).get("dodo_total"))
        if recorded_total and recorded_total > 0 and row.amount_minor and row.amount_minor > 0 \
                and recorded_total > row.amount_minor:
            # Round half-up: the recorded gross was itself rounded to minor units (e.g. 81 on 1500
            # taxes a 3900 price as 4111, which does not divide exactly back to 3900).
            q, rem = divmod(total * row.amount_minor, recorded_total)
            return q + (1 if 2 * rem >= recorded_total else 0)
    return None


def _dodo_payment_succeeded(db: Session, data: dict, created=None) -> tuple[str, str]:
    if data.get("status") not in (None, "succeeded") or not data.get("payment_id"):
        return "ignored", "not succeeded"
    total, pre_tax = _dodo_total_and_tax(data)
    ext = data.get("subscription_id")
    if ext:
        if data.get("charge_type") == "on_demand":
            return "ignored", f"charge_type {data.get('charge_type')}"
        sub = _dodo_subscription(db, ext)
        linked = False
        if sub is None:
            first = _dodo_payment_for_checkout(db, data)
            cand = db.get(Subscription, first.subscription_id) if first and first.subscription_id else None
            if cand is not None and cand.provider_subscription_id in (None, ext):
                sub = cand
                linked = sub.provider_subscription_id is None
        if sub is None:
            raise RetryLater("subscription not known yet")
        period = next((p for p in data.get("service_periods") or [] if isinstance(p, dict)
                       and p.get("subscription_id") == ext), None)
        if period is None and data.get("charge_type") == "renewal":
            return "ignored", "usage-only renewal"
        start, end = _iso((period or {}).get("starts_at")), _iso((period or {}).get("ends_at"))
        # #232: payment.succeeded is a paid-money event ordered by the signed envelope timestamp;
        # a stale one records its captured money only and never mutates plan/period/link/cancel state.
        stale = _paid_stale(sub, created, end)
        snapshot_newer = _snapshot_newer(sub, created)
        if linked and not stale:
            sub.provider_subscription_id = str(ext)
        amount = pre_tax
        if amount is None and total is not None:
            # #152: Dodo omitted `tax`; trust our recorded price when the gross covers it, else compare the
            # gross as pre-tax so the mismatch is refused and flagged. #205: a plan change has no recorded
            # price for the new plan yet — derive pre-tax from the tax rate recorded on earlier payments,
            # and fall back to the gross itself (which only matches a zero-tax catalog price).
            if data.get("charge_type") == "plan_change":
                derived = _dodo_recorded_pretax(db, sub, total)
                amount = total
                if derived is not None and catalog.plan_for_price(
                        db, derived, data.get("currency"), sub.interval) is not None:
                    amount = derived  # only trust the recorded rate when it lands on a catalog price
            else:
                amount = sub.amount_minor if total >= sub.amount_minor else total
        before = None
        mapped = None
        if data.get("charge_type") == "plan_change" and _dodo_paid(db, str(data.get("payment_id"))) is None:
            if linked and not stale:
                sub.provider_subscription_id = None  # a rejected switch links nothing
            mapped = catalog.plan_for_price(db, service._exact_int(amount), data.get("currency"), sub.interval)
            if stale:
                pass  # #232: older switch records money only; mapped price keeps the payment item honest
            elif sub.status in service.TERMINAL_SUBSCRIPTION_STATUSES:
                service.file_terminal_subscription_reject(db, sub, provider_ref=str(data.get("payment_id")),
                                                          amount_minor=amount, currency=data.get("currency"))
                return "rejected", sub.id  # #97/#225: a switch cannot resurrect an ended subscription; keep money visible
            elif mapped is None:
                # #147: provider-confirmed plan switch; map the pre-tax amount to a catalog plan before migrating.
                compat.log_event(db, "plan_change_unmapped", "high",
                                 detail={"provider": "dodo", "sub": sub.id, "amount": amount,
                                         "currency": data.get("currency")})
                return "rejected", "no matching plan price"
            else:
                plan, price = mapped
                before = _plan_state(sub)
                sub.plan_slug = plan.slug
                sub.monthly_credits = plan.monthly_credits
                sub.interval = price.interval
                sub.currency = price.currency
                sub.amount_minor = price.amount_minor
        record_item = None
        if stale:
            if mapped is None and amount is not None:
                mapped = catalog.plan_for_price(db, service._exact_int(amount), data.get("currency"), sub.interval)
            if mapped is not None and str(data.get("currency") or "").upper() == mapped[1].currency.upper():
                record_item = (mapped[0].slug, mapped[1].interval, mapped[1].currency, mapped[1].amount_minor)
        result = _dodo_charge(db, sub, str(data.get("payment_id")), amount_minor=amount, currency=data.get("currency"),
                              start=start, end=end, first=data.get("charge_type") in (None, "new"),
                              total=total, collected_minor=amount, stale=stale, record_item=record_item,
                              keep_lifecycle=snapshot_newer)
        if before is not None and result != "processed":
            _restore_plan_state(sub, before)
        if result == "processed" and not stale:
            _stamp_sub(sub, created)
        return result, sub.id
    payment = _dodo_payment_for_checkout(db, data)
    if payment is None:
        pid = _get(data, "metadata", "payment_id")
        local = db.get(Payment, str(pid)) if pid else None
        if local is None:
            email = _get(data, "customer", "email") or ""
            return _unmatched_payment(db, "dodo", f"pay:{data.get('payment_id')}", "payment.succeeded",
                                      email, data)
        return "ignored", "no matching payment"
    amount = pre_tax
    if amount is None and total is not None:
        amount = payment.amount_minor if total >= payment.amount_minor else total
    result = service.fulfil_one_time(db, payment, amount_minor=amount, currency=data.get("currency"),
                                     provider_payment_id=data.get("payment_id"))
    if result == "processed" and total is not None:
        payment.meta = {**(payment.meta or {}), "dodo_total": int(total)}
    return result, payment.id


def _dodo_subscription_renewed(db: Session, data: dict, created=None) -> tuple[str, str]:
    sub = _dodo_subscription(db, data.get("subscription_id"))
    if sub is None:
        raise RetryLater("subscription not known yet")
    if not data.get("payment_id"):
        return "ignored", "no payment in event"
    start, end = _iso(data.get("previous_billing_date")), _iso(data.get("next_billing_date"))
    stale = _paid_stale(sub, created, end)
    snapshot_newer = _snapshot_newer(sub, created)
    before = None
    mapped = None
    amount = service._exact_int(data.get("recurring_pre_tax_amount"))
    if sub.status not in service.TERMINAL_SUBSCRIPTION_STATUSES:
        # #205: a renewal at a different known plan's full pre-tax price (the plan_change was lost) migrates.
        mapped = catalog.plan_for_price(db, amount, data.get("currency"), sub.interval)
        if not stale and mapped is not None and str(data.get("currency") or "").upper() == mapped[1].currency.upper() \
                and (mapped[1].amount_minor != sub.amount_minor or mapped[0].slug != sub.plan_slug):
            before = _plan_state(sub)
            _migrate_plan(sub, mapped[0], mapped[1])
    record_item = None
    if stale and mapped is not None and str(data.get("currency") or "").upper() == mapped[1].currency.upper():
        record_item = (mapped[0].slug, mapped[1].interval, mapped[1].currency, mapped[1].amount_minor)
    result = _dodo_charge(db, sub, str(data["payment_id"]), amount_minor=data.get("recurring_pre_tax_amount"),
                          currency=data.get("currency"), start=start, end=end,
                          first=False, collected_minor=data.get("recurring_pre_tax_amount"),
                          stale=stale, record_item=record_item, keep_lifecycle=snapshot_newer)
    if before is not None and result != "processed":
        _restore_plan_state(sub, before)
    if result == "processed" and not stale:
        _stamp_sub(sub, created)
    return result, sub.id


def _dodo_subscription_ended(db: Session, data: dict, created=None) -> tuple[str, str]:
    sub = _dodo_subscription(db, data.get("subscription_id"))
    if sub is None:
        raise RetryLater("subscription not known yet")  # #329: Dodo links only via payment.succeeded; lifecycle may precede it
    if _snapshot_stale(sub, created):
        return "ignored", "stale event"  # #224/#231/#233: signed envelope timestamp orders snapshots
    status = data.get("status")
    if status == "on_hold":  # a renewal failed: the plan stops; a later subscription.renewed restores it
        if sub.status in service.TERMINAL_SUBSCRIPTION_STATUSES:  # #97: on_hold cannot revive a cancelled sub
            return "ignored", "subscription already ended"
        service.end_subscription(db, sub, status="past_due")
    elif status in ("cancelled", "expired", "failed"):
        if sub.status in service.TERMINAL_SUBSCRIPTION_STATUSES:
            return "ignored", "subscription already ended"
        service.end_subscription(db, sub)
    elif data.get("cancel_at_next_billing_date"):  # cancelled for the end of the period: it runs until then
        if sub.status in service.TERMINAL_SUBSCRIPTION_STATUSES:
            return "ignored", "subscription already ended"
        sub.cancel_at_period_end = True
    else:
        return "ignored", f"status {status}"
    _stamp_snapshot(sub, created)
    return "processed", sub.id


def _dodo_refund(db: Session, data: dict) -> tuple[str, str]:
    payment = _dodo_paid(db, data.get("payment_id"))
    if payment is None:
        compat.log_event(db, "refund_unmatched", "high", detail={"provider": "dodo", "refund": data.get("refund_id")})
        # #326: tombstone under the payment id fulfilment stores/looks up, so the later
        # payment.succeeded grants 0. No checkout_session_id exists in any in-repo refund shape.
        if data.get("payment_id"):
            claim = service.file_refund_tombstone(db, "dodo", str(data["payment_id"]),
                                                  event_type="refund.succeeded", payload=data,
                                                  email=_get(data, "customer", "email") or "")
            return "processed", claim.id
        return "ignored", "no matching payment"
    seen = list((payment.meta or {}).get("refund_ids", []))
    if data.get("refund_id") in seen:
        return "duplicate", "refund already counted"
    seen.append(data.get("refund_id"))
    refunded = int((payment.meta or {}).get("dodo_refunded", 0)) + int(data.get("amount") or 0)
    payment.meta = {**(payment.meta or {}), "refund_ids": seen, "dodo_refunded": refunded}
    charged = int((payment.meta or {}).get("dodo_total") or payment.amount_minor or 1)
    ours = payment.amount_minor if data.get("is_partial") is False else payment.amount_minor * refunded // max(1, charged)
    out = service.reverse_payment(db, payment, reason="refund", refunded_minor=ours, ref=str(data.get("refund_id")))
    return "processed", f"{payment.id} reversed {out['reversed']}"


def _dodo_dispute(db: Session, data: dict) -> tuple[str, str]:
    payment = _dodo_paid(db, data.get("payment_id"))
    if payment is None:
        compat.log_event(db, "chargeback_unmatched", "critical", detail={"provider": "dodo",
                                                                          "dispute": data.get("dispute_id")})
        # #327: tombstone under the payment id fulfilment stores/looks up, so the later
        # payment.succeeded grants 0 (mirrors the #326 refund leg).
        if data.get("payment_id"):
            claim = service.file_refund_tombstone(
                db, "dodo", str(data["payment_id"]),
                event_type="dispute.lost" if str(data.get("dispute_status") or "").endswith("lost") else "dispute.opened",
                payload=data, email=_get(data, "customer", "email") or "", reason="disputed_before_paid")
            return "processed", claim.id
        return "ignored", "no matching payment"
    out = service.reverse_payment(db, payment, reason="chargeback", ref=str(data.get("dispute_id")))
    return "processed", f"{payment.id} reversed {out['reversed']}"


_DODO: dict[str, Handler] = {
    "payment.succeeded": _dodo_payment_succeeded,
    "subscription.renewed": _dodo_subscription_renewed,
    "subscription.on_hold": _dodo_subscription_ended,
    "subscription.cancelled": _dodo_subscription_ended,
    "subscription.expired": _dodo_subscription_ended,
    "subscription.failed": _dodo_subscription_ended,
    "refund.succeeded": _dodo_refund,
    "dispute.opened": _dodo_dispute,
    "dispute.lost": _dodo_dispute,  # a Visa RDR dispute arrives already lost, with no dispute.opened
}


@router.post("/webhooks/dodo")
async def dodo_webhook(request: Request):
    raw = await request.body()
    if not settings.dodo_webhook_secret:
        return JSONResponse({"error": "not_configured", "message": "Dodo webhooks are not configured."}, status_code=503)
    h = request.headers
    if not providers.verify_standard_webhook(raw, h.get("webhook-id"), h.get("webhook-timestamp"),
                                             h.get("webhook-signature"), settings.dodo_webhook_secret,
                                             tolerance=settings.webhook_tolerance_s):
        return await run_in_threadpool(_reject, "dodo", request, "signature")
    try:
        event = json.loads(raw)
        etype = str(event.get("type", ""))
    except (ValueError, TypeError, AttributeError):
        return JSONResponse({"error": "invalid_payload", "message": "Unreadable event."}, status_code=400)
    fn = _DODO.get(etype)
    if fn is None:
        handler = None
    elif etype in ("payment.succeeded", "subscription.renewed", "subscription.on_hold", "subscription.cancelled",
                   "subscription.expired", "subscription.failed"):
        created = _iso(event.get("timestamp"))
        handler = lambda db, payload, fn=fn, created=created: fn(db, payload.get("data") or {}, created=created)
    else:
        handler = lambda db, payload: fn(db, payload.get("data") or {})
    return await run_in_threadpool(process_event, "dodo", h["webhook-id"], etype, handler, event)
