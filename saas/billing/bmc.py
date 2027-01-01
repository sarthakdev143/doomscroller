"""Buy Me a Coffee webhooks: the primary payment path (memberships = plans, shop extras = credit packs).

Per BMC's webhook docs (help article "How to setup and use Buy Me a Coffee webhooks" and its OpenAPI
spec, bmc-webhooks-openapi.json v1.0.0):
* `x-signature-sha256` is the hex HMAC-SHA256 of the raw body keyed with the webhook's signing secret.
* Envelope: {event_id, type, live_mode, created, attempt, data}. `event_id` identifies a *delivery
  attempt*, not the business event, so idempotency keys on stable ids instead: the payment id
  (`data.id` on donation/extra events) and the membership id plus its `current_period_start`.
* Amounts are JSON numbers in major units (15.0 = $15; inferred from the documented example, where
  3 coffees x 5.0 = 15.0). Membership timestamps are Unix seconds (milliseconds are detected).
* Dashboard test events have live_mode=false and event_id=1; they are ignored unless
  SAAS_BMC_ACCEPT_TEST_EVENTS is on (never in prod).
* There is no replay header; the signed `created` must be within SAAS_BMC_MAX_EVENT_AGE_HOURS.
* BMC documents no renewal event. A membership period is credited the first time any membership.*
  event shows an active membership with a new `current_period_start`; that is our renewal signal.

Matching: the supporter's email must belong to a *verified* account (a squatter can't register an
unverified address and catch someone else's purchase). Otherwise the payment is stored as a
PendingClaim and credited when that email is verified (see `claim_pending`).
Mapping is catalog data: Price.provider_refs `bmc_level_id` / `bmc_level_name` (memberships -> plans)
and `bmc_extra_id` (extras -> packs), with an exact amount+currency match as the fallback.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..auth import compat
from ..auth.errors import ApiRoute
from ..common import utcnow
from ..config import settings
from ..models.billing import Pack, Payment, PendingClaim, Plan, Price, Subscription
from ..models.core import User
from . import catalog, ledger, providers, service
from .webhooks import _reject, process_event

log = logging.getLogger("saas.billing.bmc")
router = APIRouter(route_class=ApiRoute)

ONE_OFF = ("donation.created", "extra_purchase.created")
REFUNDS = ("donation.refunded", "extra_purchase.refunded")
MEMBERSHIP = ("membership.started", "membership.updated", "membership.cancelled", "membership.paused")
# #309: parseable-but-implausible period dates (negative epoch / year-0001 ISO) must defer like garbage
# instead of granting an ancient period. BMC launched in 2019 and every fixture is post-2000, so
# 2000-01-01 UTC is a generous lower bound. Applied at period start/end only (not to_dt-wide), so
# `created` ordering for stale detection is untouched.
MIN_PLAUSIBLE_PERIOD = datetime(2000, 1, 1, tzinfo=timezone.utc)


# ---- parsing helpers ------------------------------------------------------------------------------

def to_minor(amount: Any, currency: str) -> Optional[int]:
    try:
        value = Decimal(str(amount))
        if not value.is_finite():
            return None
        factor = 1 if currency.upper() in catalog._ZERO_DECIMAL else 100
        return int((value * factor).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except Exception:
        return None


def to_dt(ts: Any):
    if isinstance(ts, bool):
        return None
    n = None
    if isinstance(ts, str):
        s = ts.strip()
        if not s:
            return None
        try:
            n = int(s)
        except ValueError:
            try:
                n = int(float(s))  # fractional epoch strings collapse to the same second (#293)
            except (ValueError, OverflowError):  # "inf"/"1e999" must defer, not 500 (#301 review)
                try:  # #301: ISO-8601 period timestamps parse to the same epoch second
                    parsed = datetime.fromisoformat(s.replace("Z", "+00:00"))
                except ValueError:
                    return None
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                try:  # #310 review: an offset ISO at the ceiling (9999…-14:00) is unrepresentable in UTC
                    parsed = parsed.astimezone(timezone.utc)
                except (OverflowError, ValueError):
                    return None
                return parsed.replace(microsecond=0)
    else:
        try:
            n = int(ts)
        except (TypeError, ValueError, OverflowError):
            return None
    if n > 10**12:  # milliseconds
        n //= 1000
    return service.from_unix(n)


def truthy(v: Any) -> bool:
    return v is True or (isinstance(v, str) and v.strip().lower() == "true")


def stable_key(etype: str, data: dict, created=None) -> str:
    """What makes this business event unique (BMC's event_id is per delivery attempt)."""
    parts = [etype, str(data.get("id", "")), str(data.get("current_period_start", "")), str(data.get("status", "")),
             str(data.get("refunded", "")), str(data.get("cancel_at_period_end", ""))]
    if etype in MEMBERSHIP:  # #149: lifecycle snapshots differ only by their signed `created`
        parts.append(str(created if created is not None else ""))
    if etype in REFUNDS:  # #100 follow-up: a later partial refund changes the amount; it is a new event, not a duplicate
        parts += [str(data.get("refund_id", "")), str(data.get("amount", ""))]
    raw = "|".join(parts)
    return raw if len(raw) <= 150 else "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


def find_verified_user(db: Session, email: Any) -> Optional[User]:
    from ..auth import service as auth_service
    from ..auth.errors import ApiError

    try:
        norm = auth_service.normalise_email(email)
    except ApiError:
        return None
    user = db.query(User).filter(User.email == norm).one_or_none()
    if user is None:
        canon = auth_service.canonical_email(norm)
        matches = db.query(User).filter(User.email_canonical == canon, User.status == "active").all()
        user = matches[0] if len(matches) == 1 else None
    if user is None or user.status != "active" or user.email_verified_at is None:
        return None
    return user


# ---- catalog mapping ------------------------------------------------------------------------------

def bmc_charge(price: Price) -> tuple[int, str]:
    """What Buy Me a Coffee actually charges for this item: provider_refs bmc_amount_minor + bmc_currency when
    set (a BMC page may only price in USD while our catalog is in INR), else our own price."""
    refs = price.provider_refs or {}
    amount, currency = refs.get("bmc_amount_minor"), str(refs.get("bmc_currency") or "").upper()
    try:
        if amount is not None and currency:
            return int(amount), currency
    except (TypeError, ValueError):
        pass
    return price.amount_minor, price.currency


def _prices(db: Session, kind: str) -> list[Price]:
    """Default-tier prices only: BMC charges one fixed price, so a cheaper regional (PPP) price must never
    be what a BMC payment is matched against."""
    catalog.ensure_seeded(db)
    return db.query(Price).filter(Price.item_kind == kind, Price.active.is_(True), Price.tier == "default").all()


def map_membership(db: Session, data: dict) -> Optional[tuple[Plan, Price]]:
    level_id, level_name = data.get("membership_level_id"), str(data.get("membership_level_name") or "").strip().lower()
    interval = "year" if str(data.get("duration_type", "month")).lower().startswith("year") else "month"
    currency = str(data.get("currency") or "").upper()
    paid = to_minor(data.get("amount"), currency or "USD")
    candidates = [p for p in _prices(db, "plan") if p.interval == interval]
    match = None
    for p in candidates:
        refs = p.provider_refs or {}
        if level_id is not None and str(refs.get("bmc_level_id", "")) == str(level_id):
            match = p
            break
        if level_name and str(refs.get("bmc_level_name", "")).strip().lower() == level_name:
            match = p
            break
    if match is None:
        exact = [p for p in candidates if bmc_charge(p) == (paid, currency)]
        match = exact[0] if len(exact) == 1 else None
    if match is None:
        return None
    plan = catalog.get_plan(db, match.item_slug)
    return (plan, match) if plan is not None and plan.active else None


def parse_quantity(raw: Any) -> Optional[int]:
    """Positive whole quantity from BMC; missing/null means 1, anything malformed is None."""
    if raw is None:
        return 1
    if isinstance(raw, bool):  # before int: True is an int in Python
        return None
    if isinstance(raw, int):
        return raw if raw >= 1 else None
    if isinstance(raw, float):
        return int(raw) if raw.is_integer() and raw >= 1 else None
    if isinstance(raw, str):
        try:
            n = int(raw.strip())
        except ValueError:
            return None
        return n if n >= 1 else None
    return None


def map_one_off(db: Session, data: dict) -> Optional[tuple[Pack, Price, int]]:
    """(pack, price, quantity) for a plain support payment matching one pack by exact amount."""
    currency = str(data.get("currency") or "").upper()
    prices = _prices(db, "pack")
    for extra in data.get("extras") or []:
        if not isinstance(extra, dict):
            continue
        for p in prices:
            if str((p.provider_refs or {}).get("bmc_extra_id", "")) == str(extra.get("id")):
                pack = catalog.get_pack(db, p.item_slug)
                qty = parse_quantity(extra.get("quantity"))
                if qty is None:
                    return None
                if pack is not None and pack.active:
                    return pack, p, qty
    paid = to_minor(data.get("amount"), currency or "USD")
    exact = [p for p in prices if bmc_charge(p) == (paid, currency)]
    if len(exact) == 1:
        pack = catalog.get_pack(db, exact[0].item_slug)
        if pack is not None and pack.active:
            return pack, exact[0], 1
    return None


def map_extras(db: Session, data: dict) -> tuple[list[tuple[Pack, Price, int]], Optional[str]]:
    """(every extra as (pack, price, quantity summed per id), bad reason). Unmapped or malformed lines
    are returned as a reason instead of being dropped; duplicate lines for one id add their quantities."""
    prices = _prices(db, "pack")
    by_id = {str((p.provider_refs or {}).get("bmc_extra_id", "")): p for p in prices
             if str((p.provider_refs or {}).get("bmc_extra_id", ""))}
    extras = data.get("extras") or []
    if not isinstance(extras, list):
        return [], "invalid_extras"
    grouped: dict[str, tuple[Pack, Price, int]] = {}
    for extra in extras:
        if not isinstance(extra, dict):
            return [], "invalid_extras"
        key = str(extra.get("id"))
        p = by_id.get(key)
        pack = catalog.get_pack(db, p.item_slug) if p is not None else None
        if p is None or pack is None or not pack.active:
            return [], "unmapped_extra"
        qty = parse_quantity(extra.get("quantity"))
        if qty is None:
            return [], "invalid_quantity"
        prev = grouped.get(key)
        grouped[key] = (pack, p, (prev[2] if prev else 0) + qty)
    return list(grouped.values()), None


# ---- fulfilment -----------------------------------------------------------------------------------

def _defer(db: Session, etype: str, external_id: str, data: dict, reason: str) -> tuple[str, str]:
    email = str(data.get("supporter_email") or "").strip().lower()[:320]
    key = service.claim_key(external_id)  # #313: dedupe lookup and stored key must both be the hashed form
    existing = db.query(PendingClaim).filter(PendingClaim.provider == "bmc",
                                             PendingClaim.external_id == key).one_or_none()
    if existing is None:
        db.add(PendingClaim(provider="bmc", external_id=key, email=email, event_type=etype,
                            payload=data, status="pending" if reason == "no_verified_account" else "unmatched",
                            reason=reason))
    return "deferred", reason


def one_off(db: Session, etype: str, data: dict, user: Optional[User] = None) -> tuple[str, str]:
    external = f"pay:{data.get('id')}"
    if data.get("id") is None or str(data.get("status", "succeeded")) != "succeeded" or truthy(data.get("refunded")):
        return "ignored", "not a succeeded payment"
    if db.query(Payment.id).filter(Payment.provider == "bmc", Payment.provider_order_id == external).first():
        return "duplicate", external
    # #323: a refund that landed first filed an unmatched tombstone under this same claim_key. Check it
    # before every granting AND _defer path so no creditable claim is ever created for refunded money
    # (claim_pending replays through here too). "duplicate" mirrors the payment duplicate above: it is the
    # replay-safe vocabulary -- claim_pending consumes the row without crediting instead of re-looping it.
    # The void pair covers a claim voided by a refund that raced a claim_pending snapshot (#322 path).
    def _refunded_before_purchase() -> bool:
        prior = db.query(PendingClaim).filter(PendingClaim.provider == "bmc",
                                              PendingClaim.external_id == service.claim_key(external)).one_or_none()
        return prior is not None and (prior.status, prior.reason) in (
            ("unmatched", "refunded_before_purchase"), ("void", "refunded before it was claimed"))

    if _refunded_before_purchase():
        return "duplicate", external
    items, bad = map_extras(db, data)
    if bad:
        return _defer(db, etype, external, data, bad)
    if not items:
        mapped = map_one_off(db, data)
        if mapped is None:
            return _defer(db, etype, external, data, "no_matching_pack")
        items = [mapped]
    user = user or find_verified_user(db, data.get("supporter_email"))
    if user is None:
        return _defer(db, etype, external, data, "no_verified_account")
    # Every mapped extra is credited (universe-03 F1): amounts validated against the TOTAL paid
    # before anything mutates, then ONE Payment row carries the whole purchase (a second row with
    # the same provider_order_id would violate its unique index). item_slug names the first pack.
    currency = str(data.get("currency") or "").upper()
    paid = to_minor(data.get("amount"), currency) or 0
    expected_total = sum(bmc_charge(price)[0] * qty for _pack, price, qty in items)
    total_credits = sum(pack.credits * qty for pack, _price, qty in items)
    currencies = {bmc_charge(price)[1] for _pack, price, _qty in items}
    if paid < expected_total or currencies != {currency}:
        return "rejected", external
    pack, price, _qty = items[0]
    charge_currency = bmc_charge(price)[1]
    pending = (db.query(Payment).filter(Payment.user_id == user.id, Payment.provider == "bmc", Payment.kind == "pack",
                                        Payment.item_slug == pack.slug, Payment.promo_code_id.is_(None),
                                        Payment.status.in_(service.OPEN_STATUSES))
               .order_by(Payment.created_at).first())
    payment = pending or Payment(user_id=user.id, provider="bmc", kind="pack", item_slug=pack.slug, interval="once",
                                 currency=charge_currency, tier=price.tier, status="pending")
    saved = (payment.provider_order_id, payment.currency, payment.amount_minor,
             payment.list_amount_minor, payment.credits, payment.status) if pending is not None else None
    payment.provider_order_id = external
    payment.currency = charge_currency
    payment.amount_minor = expected_total
    payment.list_amount_minor = expected_total
    payment.credits = total_credits
    if pending is None:
        db.add(payment)
    db.flush()
    # #324: a tombstone may have landed during map_extras/find_verified_user, after the check above
    # (cross-table: no unique saves the verified path). Recheck before granting; undo the pending
    # mutation so the caller transaction commits no orphaned/mutated Payment.
    if _refunded_before_purchase():
        if pending is None:
            db.delete(payment)
        else:
            (payment.provider_order_id, payment.currency, payment.amount_minor,
             payment.list_amount_minor, payment.credits, payment.status) = saved
        db.flush()
        return "duplicate", external
    if not service._mark_paid(db, payment, str(data.get("transaction_id") or external)):
        return "duplicate", payment.id
    ledger.grant(db, user.id, payment.credits, kind="purchase", idempotency_key=f"purchase:{payment.id}",
                 payment_id=payment.id, note=f"Bought {payment.credits} credits on Buy Me a Coffee")
    service._after_first_payment(db, user, payment)
    return "processed", payment.id


def membership(db: Session, etype: str, data: dict, user: Optional[User] = None,
               created=None) -> tuple[str, str]:
    if data.get("id") is None:
        return "ignored", "no membership id"
    ext_sub = str(data["id"])
    sub = db.query(Subscription).filter(Subscription.provider == "bmc",
                                        Subscription.provider_subscription_id == ext_sub).one_or_none()
    status = str(data.get("status") or "").lower()
    start, end = to_dt(data.get("current_period_start")), to_dt(data.get("current_period_end"))
    created_dt = to_dt(created)
    if start is not None and start < MIN_PLAUSIBLE_PERIOD:
        start = None  # #309: implausible ancient start -> the #301 defer below, never a grant
    if end is not None and end < MIN_PLAUSIBLE_PERIOD:
        end = None  # #309: an ancient end proves nothing; fresh synthesis / stale money-only handles None

    # #149: signed `created` orders lifecycle snapshots; an older snapshot never mutates the subscription.
    # #272: a stale paid membership is never ignored — it still routes through duplicate/terminal/money paths.
    stale = (sub is not None and created_dt is not None and sub.last_event_at is not None
             and created_dt < sub.last_event_at)
    paid_event = etype not in ("membership.cancelled", "membership.paused") and status in ("", "active")
    if stale and not paid_event:
        return "ignored", "stale event"

    def stamp(row: Subscription) -> None:
        if created_dt is not None and (row.last_event_at is None or created_dt > row.last_event_at):
            row.last_event_at = created_dt

    if etype == "membership.cancelled" or status == "canceled":
        if sub is None:
            # #149: remember the cancellation so a later `started` for this membership can't grant a period.
            # #208: cancel_at_period_end with time left honours the paid period instead of blocking it.
            tombstone = f"cancel:{ext_sub}"
            at_period_end = truthy(data.get("cancel_at_period_end", "true")) and end is not None and end > utcnow()
            existing = db.query(PendingClaim).filter(PendingClaim.provider == "bmc",
                                                     PendingClaim.external_id == tombstone).one_or_none()
            if existing is None:
                db.add(PendingClaim(provider="bmc", external_id=tombstone,
                                    email=str(data.get("supporter_email") or "").strip().lower()[:320],
                                    event_type=etype, payload=data, status="unmatched",
                                    reason="cancel_at_period_end" if at_period_end else "cancelled_before_started"))
            elif not at_period_end and existing.reason == "cancel_at_period_end":
                old_created = to_dt((existing.payload or {}).get("_created")) \
                    if isinstance(existing.payload, dict) else None
                if old_created is None or created_dt is None or created_dt >= old_created:
                    existing.reason = "cancelled_before_started"  # a newer immediate cancel overrides end-of-period
            return "processed", tombstone
        sub.cancel_at_period_end = True
        sub.canceled_at = sub.canceled_at or utcnow()
        stamp(sub)
        if end is None or end <= utcnow() or not truthy(data.get("cancel_at_period_end", "true")):
            service.end_subscription(db, sub)
        return "processed", sub.id
    if etype == "membership.paused" or status == "paused":
        if sub is None:
            return "ignored", "unknown membership"
        if sub.status in service.TERMINAL_SUBSCRIPTION_STATUSES:  # #97: pause cannot revive an ended membership
            return "ignored", "membership already ended"
        sub.status = "past_due"
        stamp(sub)
        return "processed", sub.id
    if status not in ("", "active"):
        return "ignored", f"status {status}"

    # #293: ref from the parsed start so ms and seconds forms of one period dedupe to one row.
    external = f"mem:{ext_sub}:{int(start.timestamp()) if start is not None else data.get('current_period_start', '')}"
    mapped = map_membership(db, data)
    if mapped is None:
        return _defer(db, etype, external, data, "no_matching_plan")
    plan, price = mapped
    # A-S4: validate the reported amount against the mapped price BEFORE linking/mutating the
    # subscription. Previously a rejected event still committed provider_subscription_id +
    # amount changes onto the row (process_event commits regardless of handler outcome).
    charge_amount, charge_currency = bmc_charge(price)
    currency = str(data.get("currency") or "").upper()
    reported = to_minor(data.get("amount"), currency or charge_currency)
    if reported is None or reported != charge_amount or (currency and currency != charge_currency):
        # Reviewer LOW: log the mismatch (previously visible via _amount_ok) — silent rejects
        # hid real price-mapping bugs. Still no mutation of the subscription row.
        from ..auth import compat as _compat

        _compat.log_event(db, "bmc_membership_amount_mismatch", "high",
                          detail={"expected": charge_amount, "got": reported, "currency": currency,
                                  "plan": plan.slug, "ref": external})
        return "rejected", external
    if start is None:
        # #301: a missing/unparseable period start must never fabricate a granting period (service
        # defaults start=now). Defer operator-visibly (unmatched PendingClaim: claim_pending only
        # replays "pending" rows, so this never re-grants); the well-formed epoch event still
        # processes normally and grants exactly once.
        return _defer(db, etype, external, data, "missing_or_unparseable_period_start")
    if not stale:
        # #310: a fresh Dec-9999 start makes service's missing-end synthesis (add_months) overflow at
        # the datetime ceiling -> HTTP 500 poison loop, money unrecorded. Defer unmatched like #301
        # (before any sub/payment mutation); stale events instead go money-only below (#280). A yearly
        # start also needs add_months(start, 1) for next_grant_at in service.
        try:
            if end is None:
                service.add_months(start, 12 if price.interval == "year" else 1)
            if price.interval == "year":
                service.add_months(start, 1)
        except (OverflowError, ValueError):
            return _defer(db, etype, external, data, "period_end_out_of_range")
    if sub is not None and service.existing_payment_for_ref(db, "bmc", external) is not None:
        if stale:
            # #149/#272: already recorded; an older event never rewrites the newer snapshot's flags.
            return "ignored", "stale event"
        # #147/#149/#250: same period already recorded is a duplicate (even on an ended membership);
        # only the cancel flags follow the latest snapshot.
        sub.cancel_at_period_end = truthy(data.get("cancel_at_period_end"))
        if not sub.cancel_at_period_end:
            sub.canceled_at = None
        stamp(sub)
        db.flush()
        return "duplicate", sub.id
    if sub is not None and sub.status in service.TERMINAL_SUBSCRIPTION_STATUSES:
        # #97/#250: no late renewal on an ended membership; keep the captured money operator-visible.
        service.file_terminal_subscription_reject(db, sub, provider_ref=external, amount_minor=reported,
                                                  currency=currency or charge_currency)
        return "rejected", external
    tombstone = None
    orphans: list[Subscription] = []  # #281: other incomplete checkouts this activation supersedes
    if sub is None:
        tombstone = (db.query(PendingClaim)
                     .filter(PendingClaim.provider == "bmc", PendingClaim.external_id == f"cancel:{ext_sub}",
                             PendingClaim.status == "unmatched").one_or_none())
        if tombstone is not None and tombstone.reason != "cancel_at_period_end":
            return "rejected", "membership cancelled before start"  # #149: no grant for a cancelled membership
        user = user or find_verified_user(db, data.get("supporter_email"))
        if user is None:
            return _defer(db, etype, external, data, "no_verified_account")
        other = (db.query(Subscription.id)
                 .filter(Subscription.user_id == user.id, Subscription.status.in_(("active", "past_due"))).first())
        if other is not None:
            return _defer(db, etype, external, data, "duplicate_active_subscription")  # #146
        orphans = (db.query(Subscription).filter(Subscription.user_id == user.id,
                                                 Subscription.status == "incomplete").all())
        sub = (db.query(Subscription).filter(Subscription.user_id == user.id, Subscription.provider == "bmc",
                                             Subscription.status == "incomplete", Subscription.plan_slug == plan.slug,
                                             Subscription.provider_subscription_id.is_(None))
               .order_by(Subscription.created_at.desc()).first())
        if sub is not None:
            orphans = [o for o in orphans if o.id != sub.id]  # the reused same-plan checkout is settled below, not orphaned
            other = (db.query(Subscription.id)
                     .filter(Subscription.user_id == user.id, Subscription.id != sub.id,
                             Subscription.status.in_(("active", "past_due"))).first())
            if other is not None:
                return _defer(db, etype, external, data, "duplicate_active_subscription")
        else:
            sub = Subscription(user_id=user.id, plan_slug=plan.slug, interval=price.interval, status="incomplete",
                               provider="bmc", currency=price.currency, amount_minor=price.amount_minor,
                               monthly_credits=plan.monthly_credits)
            db.add(sub)
        sub.provider_subscription_id = ext_sub
        db.flush()
    else:
        other = (db.query(Subscription.id)
                 .filter(Subscription.user_id == sub.user_id, Subscription.id != sub.id,
                         Subscription.status.in_(("active", "past_due"))).first())
        if other is not None:
            # #311: parity with #206 (service.record_subscription_payment) — captured money on a second
            # active subscription files a deduped operator claim + high event, never an invisible reject.
            ext = service.claim_key(f"subdup:{external}")
            if db.query(PendingClaim.id).filter(PendingClaim.provider == "bmc",
                                                PendingClaim.external_id == ext).first() is None:
                owner = db.get(User, sub.user_id)
                db.add(PendingClaim(provider="bmc", external_id=ext,
                                    email=str(owner.email or "").strip().lower()[:320] if owner is not None else "",
                                    event_type="subscription_payment_rejected",
                                    payload={"sub_id": sub.id, "provider_subscription_id": sub.provider_subscription_id,
                                             "provider_ref": external, "amount_minor": reported,
                                             "currency": currency or charge_currency},
                                    status="unmatched", reason="duplicate_active_subscription"))
                compat.log_event(db, "payment_rejected_duplicate_subscription", "high", user_id=sub.user_id,
                                 detail={"provider": "bmc", "sub": sub.id, "ref": external,
                                         "other_sub": other[0], "amount_minor": reported})
            return "rejected", sub.id  # #146: never migrate/activate a second concurrent subscription
    # #272/#280: a paid event older than a newer snapshot grants its period/credits only when that snapshot
    # just toggled flags on an active same-plan sub; an ended/paused/different-plan sub, an older period, or an
    # unknown period end (end is None) gets money-only — it never proves the period extends the current one.
    # #300 (superseding #291's interior-start allowance): a stale grant must be the sane NEXT period —
    # both current dates known (a legacy None proves nothing), start at/after the current end (no
    # interior overlap; the legit #272 shape starts exactly at the current end), start within 2 days
    # after the current end (no far-future jump, #291), and end within the interval length from start
    # plus 2 days slack: BMC monthly periods are start+30d (fixtures) while a calendar month is
    # 28-31d, so +2d covers month-end/February variance (Jan 31 + 30d = add_months + 2d at most).
    # Otherwise money-only. Fresh/non-stale stays provider-trusted.
    try:
        stale_grant = stale and (
            sub.status == "active"
            and (sub.plan_slug, sub.interval) == (plan.slug, price.interval)
            and start is not None
            and end is not None
            and sub.current_period_start is not None
            and sub.current_period_end is not None
            and start >= sub.current_period_start
            and start >= sub.current_period_end
            and start <= sub.current_period_end + timedelta(days=2)
            and start < end
            and end <= service.add_months(start, 12 if price.interval == "year" else 1) + timedelta(days=2))
    except (OverflowError, ValueError):
        stale_grant = False  # #310: year-9999 bound arithmetic overflow -> money-only, never a 500
    stale_money_only = stale and not stale_grant
    # #275: membership.updated as the first paid event settles the checkout intent row when it matches
    # the mapped plan; a different-plan update records its own row and supersedes the intent row.
    intent = None
    if sub.status == "incomplete":
        initial = (db.query(Payment).filter(Payment.subscription_id == sub.id)
                   .order_by(Payment.created_at).first())
        if initial is not None and initial.status in service.OPEN_STATUSES:
            intent = initial
    first = sub.status == "incomplete" and (
        etype != "membership.updated"
        or (intent is not None and (intent.item_slug, intent.interval) == (plan.slug, price.interval)
            and (intent.currency or "").upper() == charge_currency.upper()
            and intent.amount_minor == charge_amount))
    # New period (or first link): migrate the subscription to the mapped plan before recording so the
    # renewal payment and the period grant both use the new plan's amount and credits (#147).
    before = (sub.plan_slug, sub.monthly_credits, sub.interval, sub.currency, sub.amount_minor)
    if not stale_money_only:
        sub.plan_slug = plan.slug
        sub.monthly_credits = plan.monthly_credits
        sub.interval = price.interval
        sub.amount_minor, sub.currency = charge_amount, charge_currency
    result = service.record_subscription_payment(
        db, sub, provider_ref=external, provider_payment_id=external,
        amount_minor=reported, currency=currency or charge_currency,
        period_start=start, period_end=end, first=first, collected_minor=reported,
        collect_minor=reported if stale_money_only else None,
        stale=stale_money_only, keep_lifecycle=stale and not stale_money_only,
        record_item=(plan.slug, price.interval, price.currency, price.amount_minor) if stale_money_only else None)
    if result == "processed":
        if not stale:
            sub.cancel_at_period_end = truthy(data.get("cancel_at_period_end"))
            if not sub.cancel_at_period_end:
                sub.canceled_at = None
        if intent is not None and intent.status in service.OPEN_STATUSES:
            service._cancel_open_payment(db, intent)  # #275: superseded checkout intent is never left pending
        if not stale_money_only:
            for orphan in orphans:  # #281: a different-plan checkout on its own incomplete sub is superseded too
                for pay in (db.query(Payment).filter(Payment.subscription_id == orphan.id,
                                                    Payment.status.in_(service.OPEN_STATUSES)).all()):
                    service._cancel_open_payment(db, pay)
                service.end_subscription(db, orphan)
        if tombstone is not None:  # #208: the earlier cancel_at_period_end applies to the started period
            sub.cancel_at_period_end = True
            sub.canceled_at = sub.canceled_at or utcnow()
            cancel_created = to_dt((tombstone.payload or {}).get("_created")) \
                if isinstance(tombstone.payload, dict) else None
            if cancel_created is not None and (sub.last_event_at is None or cancel_created > sub.last_event_at):
                sub.last_event_at = cancel_created
            tombstone.status, tombstone.claimed_by, tombstone.claimed_at = "claimed", sub.user_id, utcnow()
        stamp(sub)
        db.flush()
    elif result == "duplicate":
        (sub.plan_slug, sub.monthly_credits, sub.interval, sub.currency, sub.amount_minor) = before
        stamp(sub)  # same period already recorded elsewhere; no plan mutation
    else:
        (sub.plan_slug, sub.monthly_credits, sub.interval, sub.currency, sub.amount_minor) = before
    return result, sub.id


def refund(db: Session, etype: str, data: dict) -> tuple[str, str]:
    payment = db.query(Payment).filter(Payment.provider == "bmc",
                                       Payment.provider_order_id == f"pay:{data.get('id')}").one_or_none()
    if payment is None:
        if data.get("id") is None or str(data.get("id")) == "":
            return "ignored", "no matching payment"
        claim = db.query(PendingClaim).filter(PendingClaim.provider == "bmc",
                                              PendingClaim.external_id == service.claim_key(f"pay:{data.get('id')}")).one_or_none()  # #322: _defer stores claim_key form
        if claim is not None:
            if claim.status == "unmatched" and claim.reason == "refunded_before_purchase":
                return "processed", claim.id  # #323 replay: tombstone already filed; keep it intact/visible
            if claim.status in ("pending", "unmatched"):
                claim.status, claim.reason = "void", "refunded before it was claimed"
                return "processed", claim.id
            return "ignored", "no matching payment"
        # #323: refund arrived before any purchase/claim -- file a deduped operator-visible tombstone so
        # the later purchase (one_off) is never granted. "unmatched" is never replay-credited: claim_pending
        # replays only "pending" rows.
        claim = PendingClaim(provider="bmc", external_id=service.claim_key(f"pay:{data.get('id')}"),
                             email=str(data.get("supporter_email") or "").strip().lower()[:320],
                             event_type=etype, payload=data, status="unmatched",
                             reason="refunded_before_purchase")
        db.add(claim)
        db.flush()
        return "processed", claim.id
    # #100: BMC reports the refunded amount in major units; reverse proportionally like the others.
    # An absent/unreadable/non-positive amount falls back to a full refund (never a zero reversal).
    # shortcut: data.amount is assumed to be the cumulative refunded total on the order (the
    # reverse_payment contract); incremental per-refund deltas or two equal-amount partial refunds
    # would under-reverse. Upgrade when BMC's live refund payload/refund id is confirmed.
    raw = data.get("amount")
    currency = str(data.get("currency") or payment.currency or "USD").upper()
    refunded_minor = to_minor(raw, currency) if raw is not None and not isinstance(raw, bool) else None
    if refunded_minor is None or refunded_minor <= 0:
        compat.log_event(db, "refund_amount_unreadable", "medium", user_id=payment.user_id,
                         detail={"provider": "bmc", "payment": payment.id, "ref": f"bmc:{data.get('id')}",
                                 "got": str(raw)[:64]})
        log.warning("bmc refund %s has no readable amount (%r); reversing the full payment", payment.id, raw)
        refunded_minor = payment.amount_minor
    refunded_minor = min(refunded_minor, payment.amount_minor)
    out = service.reverse_payment(db, payment, reason="refund", refunded_minor=refunded_minor,
                                  ref=f"bmc:{data.get('id')}")
    return "processed", f"{payment.id} reversed {out['reversed']}"


def handle(db: Session, etype: str, data: dict, user: Optional[User] = None) -> tuple[str, str]:
    # `_created` (the signed event time) stays in stored claim payloads so a later claim replay keeps #149 ordering.
    created = data.get("_created") if isinstance(data, dict) else None
    if etype in ONE_OFF:
        return one_off(db, etype, data, user)
    if etype in MEMBERSHIP:
        return membership(db, etype, data, user, created=created)
    if etype in REFUNDS:
        return refund(db, etype, data)
    return "ignored", f"unhandled {etype}"


def claim_pending(db: Session, user: User) -> int:
    """Credit purchases made on BMC with this (now verified) email before the account could match.

    Matching is canonical (universe-03 F2): a claim filed under J.Doe@Gmail.com belongs to the
    jdoe@gmail.com account, the same inbox identity the rest of auth already uses."""
    if user.email_verified_at is None:
        return 0
    from ..auth import service as auth_service

    mine = {user.email, auth_service.canonical_email(user.email)}
    rows = [c for c in (db.query(PendingClaim).filter(PendingClaim.provider == "bmc",
                                                     PendingClaim.status == "pending")
                        .order_by(PendingClaim.created_at).all())
            if c.email in mine or auth_service.canonical_email(c.email or "") in mine]
    claimed = 0
    for claim in rows:
        result, _detail = handle(db, claim.event_type, dict(claim.payload or {}), user=user)
        if result in ("processed", "duplicate"):
            claim.status, claim.claimed_by, claim.claimed_at = "claimed", user.id, utcnow()
            claimed += 1
    db.flush()
    return claimed


# ---- route ----------------------------------------------------------------------------------------

def _handler(etype: str, data: dict):
    return lambda db, payload: handle(
        db, etype, data if (payload or {}).get("created") is None else {**data, "_created": payload["created"]})


@router.post("/webhooks/bmc")
async def bmc_webhook(request: Request):
    raw = await request.body()
    if not settings.bmc_webhook_secret:
        return JSONResponse({"error": "not_configured", "message": "Buy Me a Coffee webhooks are not configured."},
                            status_code=503)
    if not providers.verify_bmc_signature(raw, request.headers.get("x-signature-sha256"), settings.bmc_webhook_secret):
        return await run_in_threadpool(_reject, "bmc", request, "signature")
    try:
        event = json.loads(raw)
        etype = str(event["type"])
        data = event.get("data") or {}
        if not isinstance(data, dict):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        return JSONResponse({"error": "invalid_payload", "message": "Unreadable event."}, status_code=400)
    if event.get("live_mode") is False and (settings.is_prod or not settings.bmc_accept_test_events):
        return JSONResponse({"ok": True, "status": "ignored", "detail": "test event"})
    try:
        age = time.time() - int(event.get("created") or 0)
    except (TypeError, ValueError):
        age = 10**9
    if age > settings.bmc_max_event_age_hours * 3600 or age < -3600:  # A-N2: future-dated beyond 1h skew
        return JSONResponse({"ok": True, "status": "ignored", "detail": "stale event"})
    return await run_in_threadpool(process_event, "bmc", stable_key(etype, data, event.get("created")), etype,
                                   _handler(etype, data), event)

