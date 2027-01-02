"""Checkout, fulfilment, subscriptions, refunds, promo codes and referrals.

Every money path is driven by our own `Payment` row:
* checkout creates it (price looked up server-side, tier from the server-side country),
* a webhook may only move it from created/pending to paid, and only if the provider reports exactly
  our amount and currency (`fulfil_one_time`, `record_subscription_payment`),
* the status transition is a guarded UPDATE and the grant an idempotent ledger entry, so a replayed
  or duplicated webhook changes nothing.
"""
from __future__ import annotations

import calendar
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from fastapi import Request
from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from ..auth import compat
from ..auth.errors import ApiError
from ..common import client_country, utcnow
from ..config import settings
from ..models.billing import CreditEntry, Payment, PendingClaim, PromoCode, PromoRedemption, Referral, Subscription
from ..models.core import User
from .catalog import on_sale
from . import catalog, ledger, providers

log = logging.getLogger("saas.billing")

OPEN_STATUSES = ("created", "pending")
# A payment in one of these states actually granted its credits; anything still open/canceled never did.
PAID_STATUSES = ("paid", "partially_refunded", "refunded", "disputed")
# #97: a cancelled/ended subscription is terminal — delayed charge events can never resurrect it.
TERMINAL_SUBSCRIPTION_STATUSES = ("canceled", "cancelled", "expired", "failed")
# #98: how long a failed/stale renewal keeps its plan before the sweep ends it. 14 days is the
# longest common provider dunning window (Stripe Smart Retries up to ~2 weeks), so a payment
# that is merely late still succeeds inside grace, while a dead subscription cannot keep paid
# features forever. Passes/cancel_at_period_end still end exactly at period end.
PAST_DUE_GRACE = timedelta(days=14)
# shortcut: fixed 24h incomplete-checkout expiry (matches Stripe Checkout's default session TTL);
# revisit if another provider's checkout lives longer.
INCOMPLETE_TTL = timedelta(hours=24)
# #99: a first-purchase-only credit code has no payment, so it consumes first-purchase status via a flag.
FIRST_PURCHASE_FLAG = "first_purchase_used"
# A currency whose provider is not live yet (USD until Dodo is configured): the buyer's plain answer.
COUNTRY_SOON = "Payments for your country open soon."


class RetryLater(Exception):
    """The webhook arrived before something it depends on; answer 5xx so the provider retries."""


# ---- helpers --------------------------------------------------------------------------------------

def add_months(dt: datetime, months: int) -> datetime:
    month = dt.month - 1 + months
    year = dt.year + month // 12
    month = month % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def from_unix(ts) -> Optional[datetime]:
    if isinstance(ts, bool):
        return None
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def claim_key(full: str) -> str:
    """#313: a PendingClaim external_id within its 160-char column. Over-long keys keep a 144-char
    prefix plus a sha256 suffix of the FULL key, so distinct long refs never collide on truncation;
    keys at or under 160 chars are unchanged byte-for-byte (no migration)."""
    full = str(full)
    if len(full) <= 160:
        return full
    return full[:144] + hashlib.sha256(full.encode()).hexdigest()[:16]


def refunded_before_paid(db: Session, provider: str, *refs) -> bool:
    """#326/#327: was this provider ref refunded (#326) or disputed (#327) before it was ever
    paid? (unmatched tombstone). Both reasons block fulfilment; the parallel dispute reason
    keeps chargebacks operator-distinguishable from refunds on the PendingClaim row."""
    keys = [claim_key(str(r)) for r in refs if r]
    return bool(keys) and db.query(PendingClaim.id).filter(PendingClaim.provider == provider,
                                                          PendingClaim.external_id.in_(keys),
                                                          PendingClaim.status == "unmatched",
                                                          PendingClaim.reason.in_(
                                                              ("refunded_before_paid", "disputed_before_paid"))).first() is not None


def file_refund_tombstone(db: Session, provider: str, ref: str, *, event_type: str, payload: dict,
                          email: str = "", reason: str = "refunded_before_paid") -> PendingClaim:
    """#326: deduped unmatched tombstone under the exact key fulfilment will store/look up, so the
    later paid event grants nothing. "unmatched" is never replay-credited (cf. BMC #323).
    #327: dispute misses file through here with reason="disputed_before_paid"."""
    ext = claim_key(str(ref))
    claim = db.query(PendingClaim).filter(PendingClaim.provider == provider,
                                          PendingClaim.external_id == ext).one_or_none()
    if claim is None:
        claim = PendingClaim(provider=provider, external_id=ext,
                             email=str(email or "").strip().lower()[:320], event_type=event_type[:60],
                             payload=payload or {}, status="unmatched", reason=reason)
        db.add(claim)
        db.flush()
    return claim


def server_country(request: Request) -> Optional[str]:
    """The country used for pricing: Cloudflare's header (when trusted) or the tracker's GeoIP."""
    cc = client_country(request)
    if cc:
        return cc
    try:
        from ..tracking import geo  # optional, owned by the tracking agent

        lookup = getattr(geo, "country_for_request", None) or getattr(geo, "country", None)
        if lookup is not None:
            val = lookup(request)
            if isinstance(val, str) and len(val) == 2:
                return val.upper()
    except Exception:
        pass
    return None


def _flag(user: User, key: str, value) -> None:
    flags = dict(user.flags or {})
    flags[key] = value
    user.flags = flags


def _first_purchase_used(user: User) -> bool:
    return user.first_paid_at is not None or bool((user.flags or {}).get(FIRST_PURCHASE_FLAG))


# ---- checkout -------------------------------------------------------------------------------------

def start_checkout(db: Session, user: User, request: Request, *, kind: str, slug: str, interval: Optional[str],
                   promo_code: Optional[str]) -> dict:
    catalog.ensure_seeded(db)
    if user.billing_hold:
        raise ApiError(403, "billing_hold", f"Your account has a billing hold. Contact {settings.support_email}.")
    country = server_country(request)
    if kind == "plan":
        interval = interval or "month"
        if interval not in ("month", "year"):
            raise ApiError(400, "invalid_interval", "Choose monthly or yearly billing.")
        plan = catalog.get_plan(db, slug)
        if plan is None or not plan.active or not plan.public or not plan.published or not on_sale(plan.slug):
            raise ApiError(404, "not_found", "That plan doesn't exist.")
        credits = 0
    elif kind == "pack":
        interval = "once"
        pack = catalog.get_pack(db, slug)
        if pack is None or not pack.active or not pack.published:
            raise ApiError(404, "not_found", "That credit pack doesn't exist.")
        item_name = f"{pack.name} of clip credits"
        credits = pack.credits
    else:
        raise ApiError(400, "invalid_kind", "kind must be 'plan' or 'pack'.")

    price = catalog.price_for(db, kind, slug, interval, country)
    if price is None:
        raise ApiError(404, "not_found", "No price is available for that item.")
    try:
        provider = providers.for_currency(price.currency)
    except ApiError as exc:
        if exc.code == "payments_unavailable" and price.currency.upper() != "INR":
            raise ApiError(503, "payments_unavailable", COUNTRY_SOON) from None
        raise
    billing = catalog.plan_billing(price.currency) if kind == "plan" else ""
    renewing = None
    if kind == "plan":
        if billing == "pass" and interval != "month":
            raise ApiError(400, "invalid_interval", f"Plans are sold as {catalog.PASS_DAYS}-day passes here.")
        # #146: one live subscription per user; an incomplete checkout also holds the slot until it ends/expires.
        active = (db.query(Subscription)
                  .filter(Subscription.user_id == user.id,
                          Subscription.status.in_(("active", "past_due", "incomplete"))).first())
        if active is not None and billing == "pass" and active.manual_renewal and active.plan_slug == slug:
            renewing = active  # a pass is renewed by buying the next one: it adds PASS_DAYS to the period
        elif active is not None:
            raise ApiError(409, "already_subscribed", "You already have a plan. It has to end before you switch plans."
                           if active.manual_renewal else "You already have a subscription. Cancel it first to switch plans.")
        item_name = f"{plan.name} plan ({catalog.plan_label(billing, interval)})"

    amount = price.amount_minor
    promo: Optional[PromoCode] = None
    if promo_code and not catalog.promo_codes_at_checkout(price.currency):
        raise ApiError(400, "promo_not_applicable",
                       "Discount codes can't be used with this payment method. Credit codes still work on the billing page.")
    if promo_code:
        promo = _checkout_promo(db, user, promo_code, kind)
        amount = max(0, amount - (amount * promo.percent_off) // 100)
        if amount <= 0:
            raise ApiError(400, "promo_not_applicable", "That code can't be used for a free checkout.")

    charge_currency, sub_amount = price.currency, price.amount_minor
    if provider.name == "bmc":
        from . import bmc  # what the BMC page really charges (it may be USD while the catalog is INR)

        # Reviewer LOW (BMC promo): BMC charges its page's fixed price, so a percent discount
        # cannot be honoured on its checkout (promo_codes_at_checkout already refuses this at
        # the promo check above for percent codes; anything reaching here with a promo is a
        # credit code, which never discounts `amount`). Charge the BMC amount undiscounted.
        amount, charge_currency = bmc.bmc_charge(price)
        sub_amount = amount
    payment = Payment(user_id=user.id, provider=provider.name, kind=kind, item_slug=slug, interval=interval,
                      currency=charge_currency, amount_minor=amount, list_amount_minor=price.amount_minor,
                      credits=credits, status="created", country=country, tier=price.tier,
                      promo_code_id=promo.id if promo else None)
    db.add(payment)
    db.flush()
    sub = renewing
    if kind == "plan" and sub is None:
        plan = catalog.get_plan(db, slug)
        sub = Subscription(user_id=user.id, plan_slug=slug, interval=interval, status="incomplete",
                           provider=provider.name, currency=charge_currency, amount_minor=sub_amount,
                           monthly_credits=plan.monthly_credits if plan else 0, manual_renewal=billing == "pass")
        db.add(sub)
        db.flush()
    if sub is not None:
        payment.subscription_id = sub.id
    if promo is not None:
        _hold_promo(db, promo, user, payment)

    session = provider.create_checkout(providers.CheckoutRequest(
        payment_id=payment.id, kind=kind, item_name=item_name,
        interval="once" if billing == "pass" else interval, currency=price.currency,  # a pass is a one-off payment
        amount_minor=amount, customer_email=user.email, user_id=user.id,
        subscription_id=sub.id if sub else None, provider_refs=price.provider_refs or {}))
    payment.provider_order_id = session.provider_order_id
    payment.status = "pending"
    if sub is not None and session.provider_subscription_id:
        sub.provider_subscription_id = session.provider_subscription_id
    db.commit()
    return {"redirect_url": session.redirect_url, "payment_id": payment.id, "provider": provider.name,
            "amount": catalog.format_amount(amount, charge_currency)}


# ---- promo codes ----------------------------------------------------------------------------------

def _find_promo(db: Session, code: str) -> PromoCode:
    norm = "".join(ch for ch in (code or "").upper() if ch.isalnum() or ch in "-_")[:40]
    promo = db.query(PromoCode).filter(PromoCode.code == norm).one_or_none() if norm else None
    now = utcnow()
    if (promo is None or not promo.active or (promo.expires_at and promo.expires_at <= now)
            or (promo.starts_at and promo.starts_at > now)):
        raise ApiError(404, "invalid_promo", "That code isn't valid.")
    return promo


def _claim_slot(db: Session, promo: PromoCode) -> None:
    res = db.execute(update(PromoCode)
                     .where(PromoCode.id == promo.id,
                            or_(PromoCode.max_redemptions.is_(None), PromoCode.redemptions < PromoCode.max_redemptions))
                     .values(redemptions=PromoCode.redemptions + 1))
    if res.rowcount != 1:
        raise ApiError(410, "promo_exhausted", "That code has been used up.")


def _checkout_promo(db: Session, user: User, code: str, kind: str) -> PromoCode:
    promo = _find_promo(db, code)
    if promo.kind != "percent_off" or not (1 <= promo.percent_off <= 100):
        raise ApiError(400, "promo_not_applicable", "That code adds credits; redeem it on the billing page instead.")
    if kind != "pack" or promo.applies_to not in ("any", "pack"):
        raise ApiError(400, "promo_not_applicable", "That code only applies to credit packs.")
    if promo.first_purchase_only and _first_purchase_used(user):
        raise ApiError(400, "promo_not_applicable", "That code is for first purchases only.")
    existing = db.query(PromoRedemption).filter(PromoRedemption.promo_id == promo.id,
                                                PromoRedemption.user_id == user.id).one_or_none()
    if existing is not None and existing.status == "applied":
        raise ApiError(409, "promo_used", "You've already used that code.")
    return promo


def _cancel_open_payment(db: Session, payment: Payment) -> None:
    """Cancel a still-open payment (A-M4): a late provider fulfilment then reads as duplicate."""
    if payment.status in OPEN_STATUSES:
        payment.status = "canceled"
        db.flush()


def _hold_promo(db: Session, promo: PromoCode, user: User, payment: Payment) -> None:
    existing = db.query(PromoRedemption).filter(PromoRedemption.promo_id == promo.id,
                                                PromoRedemption.user_id == user.id).one_or_none()
    if existing is not None:  # an abandoned earlier checkout: reuse its slot
        # A-M4: the earlier checkout is abandoned — cancel its payment so it cannot
        # still be paid at the discounted amount alongside the new one.
        if existing.payment_id and existing.payment_id != payment.id:
            old = db.get(Payment, existing.payment_id)
            if old is not None:
                _cancel_open_payment(db, old)
        if existing.status == "released":
            _claim_slot(db, promo)
        existing.status = "pending"
        existing.payment_id = payment.id
        existing.created_at = utcnow()
    else:
        _claim_slot(db, promo)
        db.add(PromoRedemption(promo_id=promo.id, user_id=user.id, payment_id=payment.id, status="pending"))
    db.flush()


def release_stale_promo_holds(db: Session) -> int:
    cutoff = utcnow() - timedelta(hours=settings.promo_pending_hours)
    stale = db.query(PromoRedemption).filter(PromoRedemption.status == "pending",
                                             PromoRedemption.created_at < cutoff).all()
    for r in stale:
        r.status = "released"
        # A-M4: the held payment is stale too — cancel it so a late fulfilment cannot
        # still collect the discount after the slot was given back.
        if r.payment_id:
            held = db.get(Payment, r.payment_id)
            if held is not None:
                _cancel_open_payment(db, held)
        db.execute(update(PromoCode).where(PromoCode.id == r.promo_id, PromoCode.redemptions > 0)
                   .values(redemptions=PromoCode.redemptions - 1))
    db.flush()
    return len(stale)


def redeem_credit_promo(db: Session, user: User, code: str) -> dict:
    promo = _find_promo(db, code)
    if promo.kind != "credits" or promo.credits <= 0:
        # #108: percent codes are only honoured on credit-pack checkouts; 'plan' rows are a dead end.
        if promo.kind != "percent_off" or not (1 <= promo.percent_off <= 100) \
                or promo.applies_to not in ("any", "pack"):
            raise ApiError(400, "promo_not_applicable", "That code can't be used at checkout.")
        return {"ok": True, "percent_off": promo.percent_off, "applies_to": promo.applies_to,
                "message": f"{promo.percent_off}% off a credit pack at checkout."}
    if promo.first_purchase_only and _first_purchase_used(user):
        raise ApiError(400, "promo_not_applicable", "That code is for new customers only.")
    if db.query(PromoRedemption).filter(PromoRedemption.promo_id == promo.id,
                                        PromoRedemption.user_id == user.id).first() is not None:
        raise ApiError(409, "promo_used", "You've already used that code.")
    _claim_slot(db, promo)
    db.add(PromoRedemption(promo_id=promo.id, user_id=user.id, status="applied"))
    db.flush()  # unique (promo, user): a racing second redemption fails here
    ledger.grant(db, user.id, promo.credits, kind="promo", idempotency_key=f"promo:{promo.id}:{user.id}",
                 note=f"Promo code {promo.code}")
    if promo.first_purchase_only:  # #99: a free credit code is still the customer's one first-purchase use
        _flag(user, FIRST_PURCHASE_FLAG, utcnow().isoformat())
    return {"ok": True, "credits_granted": promo.credits, "balance": ledger.balance(db, user.id)}


# ---- fulfilment -----------------------------------------------------------------------------------

def _exact_int(value) -> Optional[int]:
    """#102: an exact whole amount, or None. Never truncate 900.99 or accept True / non-numeric text."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, Decimal):
        return int(value) if value.is_finite() and value == value.to_integral_value() else None
    if isinstance(value, str):
        try:
            dec = Decimal(value.strip())
        except Exception:
            return None
        return int(dec) if dec.is_finite() and dec == dec.to_integral_value() else None
    return None


def _amount_ok(db: Session, payment: Payment, amount_minor, currency, *, provider_ref: str,
               allow_zero: bool = False) -> bool:
    amount = _exact_int(amount_minor)
    cur = (currency or "").upper()
    if amount is not None and cur == payment.currency.upper():
        if amount == payment.amount_minor:
            return True
        # #104: a provider-confirmed $0 invoice for a priced subscription period (trial/100%-off coupon)
        # activates like a paid one; one-time packs never pass allow_zero.
        if allow_zero and amount == 0 and payment.amount_minor > 0:
            return True
    got = amount if amount is not None else (
        str(amount_minor)[:64] if not isinstance(amount_minor, (type(None), bool)) else amount_minor)
    user = db.get(User, payment.user_id)
    meta = dict(payment.meta or {})
    meta["mismatch"] = {"expected": [payment.amount_minor, payment.currency], "got": [got, cur], "ref": provider_ref}
    payment.meta = meta
    if user is not None:
        _flag(user, "payment_mismatch", {"payment": payment.id, "at": utcnow().isoformat()})
    compat.log_event(db, "payment_amount_mismatch", "high", user_id=payment.user_id,
                     detail={"payment": payment.id, "expected": payment.amount_minor, "got": got, "currency": cur})
    log.error("payment %s amount mismatch: expected %s %s, got %s %s", payment.id, payment.amount_minor,
              payment.currency, got, cur)
    return False


def _mark_paid(db: Session, payment: Payment, provider_payment_id: Optional[str]) -> bool:
    now = utcnow()
    res = db.execute(update(Payment).where(Payment.id == payment.id, Payment.status.in_(OPEN_STATUSES))
                     .values(status="paid", paid_at=now, provider_payment_id=provider_payment_id, updated_at=now))
    if res.rowcount != 1:
        return False
    payment.status = "paid"
    payment.paid_at = now
    payment.provider_payment_id = provider_payment_id
    return True


def _after_first_payment(db: Session, user: User, payment: Payment, collected_minor=None, *, granted: bool = True) -> None:
    if payment.promo_code_id:
        # A-M4: only the payment the redemption currently points at may apply it; a payment
        # whose hold was superseded/released must not consume the redemption.
        db.execute(update(PromoRedemption).where(PromoRedemption.promo_id == payment.promo_code_id,
                                                 PromoRedemption.user_id == user.id,
                                                 PromoRedemption.payment_id == payment.id)
                   .values(status="applied"))
    # #150: only money actually collected counts as the first purchase / earns a referral reward.
    # #335: a subscription payment that granted nothing (period grant deduped, credits=0) is not a
    # first purchase either; only the subscription caller knows, so it threads `granted`.
    collected = payment.amount_minor if collected_minor is None else collected_minor
    first = granted and user.first_paid_at is None and isinstance(collected, int) \
        and not isinstance(collected, bool) and collected > 0
    if first:
        user.first_paid_at = utcnow()
        reward_referral(db, user, payment)


def _promo_ineligible_at_fulfilment(db: Session, user: Optional[User], payment: Payment) -> Optional[str]:
    """#99: why this payment's held promo may no longer apply, or None when it still does."""
    if not payment.promo_code_id:
        return None
    promo = db.get(PromoCode, payment.promo_code_id)
    now = utcnow()
    if promo is None or not promo.active:
        return "promo_inactive"
    if promo.starts_at and promo.starts_at > now:
        return "promo_not_started"
    if promo.expires_at and promo.expires_at <= now:
        return "promo_expired"
    if promo.first_purchase_only and user is not None and _first_purchase_used(user):
        return "first_purchase_used"
    hold = (db.query(PromoRedemption)
            .filter(PromoRedemption.promo_id == promo.id, PromoRedemption.user_id == payment.user_id,
                    PromoRedemption.payment_id == payment.id).one_or_none())
    if hold is None or hold.status != "pending":
        return "promo_hold_not_pending"
    return None


def fulfil_one_time(db: Session, payment: Payment, *, amount_minor, currency, provider_payment_id: Optional[str]) -> str:
    """A one-off payment confirmed by the provider: a pack, or a 30-day pass (SAAS_PLAN_BILLING=pass).
    Returns processed | duplicate | rejected."""
    sub = db.get(Subscription, payment.subscription_id) if payment.subscription_id else None
    if payment.kind != "pack" and (sub is None or not sub.manual_renewal):
        return "rejected"
    if payment.status not in OPEN_STATUSES:
        return "duplicate"
    if refunded_before_paid(db, payment.provider, provider_payment_id):
        return "duplicate"  # #326: refunded before it was paid; never grant it back
    if not _amount_ok(db, payment, amount_minor, currency, provider_ref=provider_payment_id or ""):
        return "rejected"
    user = db.get(User, payment.user_id)
    ineligible = _promo_ineligible_at_fulfilment(db, user, payment)
    if ineligible is not None:
        # #99 money semantics: the provider already took the discounted amount, so crediting the
        # pack would hand out a discount the customer is no longer entitled to (or twice), and
        # un-discounting would overcharge them. Fail safe: leave the payment pending and the hold
        # pending, log it high, and let an operator refund or honour it deliberately.
        compat.log_event(db, "promo_ineligible_at_fulfilment", "high", user_id=payment.user_id,
                         detail={"payment": payment.id, "promo": payment.promo_code_id, "reason": ineligible})
        log.warning("payment %s promo %s ineligible at fulfilment (%s); left pending for review",
                    payment.id, payment.promo_code_id, ineligible)
        return "rejected"
    if not _mark_paid(db, payment, provider_payment_id):
        return "duplicate"
    if sub is not None:
        _open_pass_period(db, sub, payment, user)
    else:
        ledger.grant(db, payment.user_id, payment.credits, kind="purchase", idempotency_key=f"purchase:{payment.id}",
                     payment_id=payment.id, note=f"Bought {payment.credits} credits")
    if user is not None:
        _after_first_payment(db, user, payment)
    db.flush()
    return "processed"


def _open_pass_period(db: Session, sub: Subscription, payment: Payment, user: Optional[User]) -> None:
    """A paid pass: PASS_DAYS more, from now or from the end of the pass still running. It never renews by itself
    (cancel_at_period_end), so expire_ended_subscriptions closes it; the credits come now, with the rollover cap."""
    now = utcnow()
    running = sub.status == "active" and sub.current_period_end is not None and sub.current_period_end > now
    start = sub.current_period_end if running else now  # the bought period's start keys its grant: one per period
    if not running:
        sub.current_period_start = now
    sub.current_period_end = start + timedelta(days=catalog.PASS_DAYS)
    sub.status = "active"
    sub.cancel_at_period_end = True
    sub.canceled_at = None
    _grant_subscription_month(db, sub, start, payment_id=payment.id)
    plan = catalog.get_plan(db, sub.plan_slug)
    payment.credits = sub.monthly_credits or (plan.monthly_credits if plan else 0)
    if user is not None:
        user.plan_slug = sub.plan_slug


def _grant_subscription_month(db: Session, sub: Subscription, at: datetime, *, payment_id: Optional[str]) -> bool:
    plan = catalog.get_plan(db, sub.plan_slug)
    credits = sub.monthly_credits or (plan.monthly_credits if plan else 0)
    rollover = plan.rollover_months if plan else 1
    stamp = int(at.timestamp())
    # #273: a pass grant is keyed by its payment so refunding a slice and rebuying the same date range still grants.
    key = f"subgrant:{sub.id}:{payment_id}" if (sub.manual_renewal and payment_id) else f"subgrant:{sub.id}:{stamp}"
    # #226: each prepaid 30-day pass delivers its full monthly credits; stacked passes are not
    # auto-renewing rollover, so the rollover cap must not trim already-paid pass credits.
    # #332: if this period's grant already landed, re-entry must not expire again (the first expire may
    # have been excess-0, so its key was never stored and re-running it would claw back the new grant).
    if not sub.manual_renewal and ledger._applied(db, key) is None:
        ledger.expire_subscription_excess(db, sub.user_id, credits * max(0, rollover),
                                          idempotency_key=f"subexpire:{sub.id}:{stamp}")
    entry = None
    if credits > 0:
        entry = ledger.grant(db, sub.user_id, credits, kind="subscription_grant",
                             idempotency_key=key, payment_id=payment_id, bucket="sub",
                             note=f"{plan.name if plan else sub.plan_slug} monthly credits")
    sub.grants += 1 if entry is not None else 0
    return entry is not None


def file_terminal_subscription_reject(db: Session, sub: Subscription, *, provider_ref: str,
                                      amount_minor, currency) -> None:
    """#225: captured money on an already-terminal subscription files an operator-visible claim + high event
    (deduped like #206's duplicate-active claim), so a late provider charge can never vanish silently."""
    ext = claim_key(f"subterm:{provider_ref}")
    if db.query(PendingClaim.id).filter(PendingClaim.provider == sub.provider,
                                        PendingClaim.external_id == ext).first() is not None:
        return
    user = db.get(User, sub.user_id)
    db.add(PendingClaim(provider=sub.provider, external_id=ext,
                        email=str(user.email or "").strip().lower()[:320] if user is not None else "",
                        event_type="subscription_payment_rejected",
                        payload={"sub_id": sub.id, "provider_subscription_id": sub.provider_subscription_id,
                                 "provider_ref": provider_ref, "amount_minor": amount_minor,
                                 "currency": currency},
                        status="unmatched", reason="terminal_subscription"))
    compat.log_event(db, "payment_rejected_terminal_subscription", "high", user_id=sub.user_id,
                     detail={"provider": sub.provider, "sub": sub.id, "ref": provider_ref,
                             "amount_minor": amount_minor, "currency": currency})


def existing_payment_for_ref(db: Session, provider: str, provider_ref: str) -> Optional[Payment]:
    """The payment row already recorded for this provider charge reference, if any."""
    return (db.query(Payment)
            .filter(Payment.provider == provider,
                    or_(Payment.provider_order_id == provider_ref, Payment.provider_payment_id == provider_ref))
            .first())


def record_subscription_payment(db: Session, sub: Subscription, *, provider_ref: str, provider_payment_id: Optional[str],
                                amount_minor, currency, period_start: Optional[datetime],
                                period_end: Optional[datetime], first: bool, collected_minor=None,
                                collect_minor: Optional[int] = None, stale: bool = False,
                                record_item: Optional[tuple[str, str, str, int]] = None,
                                keep_lifecycle: bool = False) -> str:
    """A paid subscription period (first or renewal). Returns processed | duplicate | rejected.
    `stale` (#223/#224) records the captured money only: no plan/period/lifecycle writes and no credits.
    `keep_lifecycle` (#231/#232) grants a paid period that is older than a newer lifecycle snapshot while
    preserving that snapshot's status/cancel flags (except incomplete, which a paid period activates)."""
    if refunded_before_paid(db, sub.provider, provider_ref, provider_payment_id):
        return "duplicate"  # #326: refunded before it was paid; never activate or grant it
    existing = existing_payment_for_ref(db, sub.provider, provider_ref)
    if existing is not None and existing.status in PAID_STATUSES:
        return "duplicate"
    if sub.status in TERMINAL_SUBSCRIPTION_STATUSES:
        # #97: cancelled/ended is terminal; a late charge must not resurrect it.
        file_terminal_subscription_reject(db, sub, provider_ref=provider_ref, amount_minor=amount_minor,
                                          currency=currency)
        return "rejected"
    user = db.get(User, sub.user_id)
    if user is None:
        return "rejected"
    other = (db.query(Subscription.id)
             .filter(Subscription.user_id == sub.user_id, Subscription.id != sub.id,
                     Subscription.status.in_(("active", "past_due"))).first())
    if other is not None:
        # #206: captured money on a second subscription must stay operator-visible, never silently dropped.
        ext = claim_key(f"subdup:{provider_ref}")
        if db.query(PendingClaim.id).filter(PendingClaim.provider == sub.provider,
                                            PendingClaim.external_id == ext).first() is None:
            db.add(PendingClaim(provider=sub.provider, external_id=ext,
                                email=str(user.email or "").strip().lower()[:320],
                                event_type="subscription_payment_rejected",
                                payload={"sub_id": sub.id, "provider_subscription_id": sub.provider_subscription_id,
                                         "provider_ref": provider_ref, "amount_minor": amount_minor,
                                         "currency": currency},
                                status="unmatched", reason="duplicate_active_subscription"))
            compat.log_event(db, "payment_rejected_duplicate_subscription", "high", user_id=sub.user_id,
                             detail={"provider": sub.provider, "sub": sub.id, "ref": provider_ref,
                                     "other_sub": other, "amount_minor": amount_minor})
        return "rejected"  # #146: never activate a second concurrent subscription for one user
    initial = (db.query(Payment).filter(Payment.subscription_id == sub.id).order_by(Payment.created_at).first())
    has_baseline = (db.query(Payment.id)
                    .filter(Payment.subscription_id == sub.id, Payment.kind == "plan",
                            Payment.status.in_(PAID_STATUSES), Payment.credits > 0).first()) is not None
    reused_initial = first and initial is not None and initial.status in OPEN_STATUSES
    if reused_initial:
        payment = initial
    else:
        existing = existing_payment_for_ref(db, sub.provider, provider_ref)
        if existing is not None:
            if existing.status not in OPEN_STATUSES or existing.subscription_id != sub.id:
                return "duplicate"
            # #274: an earlier mismatched event left this ref's row pending; the authoritative
            # settlement validates against and settles that row instead of being swallowed.
            payment = existing
        else:
            # #249: a non-first event (update/cycle) must never consume the open initial row; it records
            # its own mapped-plan row and leaves the initial checkout alone.
            slug, iv, cur, list_minor = record_item or (sub.plan_slug, sub.interval, sub.currency, sub.amount_minor)
            payment = Payment(user_id=sub.user_id, provider=sub.provider, kind="plan", item_slug=slug,
                              interval=iv, currency=cur,
                              amount_minor=list_minor if collect_minor is None else collect_minor,
                              list_amount_minor=list_minor, status="pending", provider_order_id=provider_ref,
                              subscription_id=sub.id, tier=initial.tier if initial else "default")
            db.add(payment)
            db.flush()
    if not _amount_ok(db, payment, amount_minor, currency, provider_ref=provider_ref, allow_zero=True):
        return "rejected"
    if not _mark_paid(db, payment, provider_payment_id or provider_ref):
        return "duplicate"
    if stale or (reused_initial and has_baseline
                 and (sub.plan_slug, sub.interval) != (initial.item_slug, initial.interval)):
        # #249: the initial invoice landing after a plan-switch paid period already activated/granted
        # the subscription settles its money on the initial row only (no rewind, no second grant).
        payment.credits = 0
        db.flush()
        return "processed"

    keep = None
    if keep_lifecycle:
        keep = (sub.status, sub.cancel_at_period_end, sub.canceled_at,
                user.plan_slug if user.plan_slug == "free" else None)  # Dodo on_hold dropped the plan to free
    now = utcnow()
    start = period_start or now
    try:
        end = period_end or add_months(start, 12 if sub.interval == "year" else 1)
        next_grant = add_months(start, 1) if sub.interval == "year" else None
    except (OverflowError, ValueError):
        # #310: a provider date at the datetime ceiling (year 9999) overflows synthesis; the payment
        # above is already marked paid, so record it money-only (credits=0) instead of raising a 500
        # that would roll back and poison-loop the webhook. BMC fresh events defer earlier (bmc.py).
        payment.credits = 0
        db.flush()
        return "rejected"
    sub.status = "active"
    sub.current_period_start = start
    sub.current_period_end = end
    # #148: a paid period clears an earlier cancel-at-period-end / canceled marker.
    sub.cancel_at_period_end = False
    sub.canceled_at = None
    user.plan_slug = sub.plan_slug
    if sub.interval == "year":
        # Annual plans pay once a year but get credits monthly (so rollover caps mean the same thing).
        granted = _grant_subscription_month(db, sub, start, payment_id=payment.id)
        sub.next_grant_at = next_grant
    else:
        granted = _grant_subscription_month(db, sub, start, payment_id=payment.id)
        sub.next_grant_at = None
    plan = catalog.get_plan(db, sub.plan_slug)
    # #333: a deduped grant (distinct-id dup for an already-granted period) granted this row
    # nothing, so stamp 0 — refunding it must not debit credits it never granted.
    payment.credits = (sub.monthly_credits or (plan.monthly_credits if plan else 0)) if granted else 0
    _after_first_payment(db, user, payment, collected_minor=collected_minor, granted=granted)
    if keep is not None:
        status, keep_cancel, keep_canceled_at, keep_free = keep
        if status != "incomplete":
            sub.status = status
        sub.cancel_at_period_end, sub.canceled_at = keep_cancel, keep_canceled_at
        if keep_free and status not in ("active", "incomplete"):
            user.plan_slug = keep_free
    db.flush()
    return "processed"


def grant_due_subscription_credits(db: Session, now: Optional[datetime] = None) -> int:
    """Monthly grants inside an annual period. Safe to run often (idempotent per month)."""
    now = now or utcnow()
    due = (db.query(Subscription)
           .filter(Subscription.status == "active", Subscription.next_grant_at.is_not(None),
                   Subscription.next_grant_at <= now).limit(500).all())
    granted = 0
    for sub in due:
        while sub.next_grant_at is not None and sub.next_grant_at <= now:
            if sub.current_period_end is not None and sub.next_grant_at >= sub.current_period_end:
                sub.next_grant_at = None
                break
            if _grant_subscription_month(db, sub, sub.next_grant_at, payment_id=None):
                granted += 1
            try:
                sub.next_grant_at = add_months(sub.next_grant_at, 1)
            except (OverflowError, ValueError):
                sub.next_grant_at = None  # #312 audit: a ceiling next_grant_at has no representable successor
    db.flush()
    return granted


def expire_ended_subscriptions(db: Session, now: Optional[datetime] = None) -> int:
    """End subscriptions whose paid time is over (#98).

    * cancel_at_period_end (passes and cancelled renewals): end exactly at period end;
    * past_due / active whose period ended more than PAST_DUE_GRACE ago: end (drops the plan to
      free). A freshly past_due subscription keeps its plan during grace so a retried payment
      that succeeds still restores it coherently.
    * incomplete checkouts older than INCOMPLETE_TTL: end so an abandoned checkout cannot hold the
      #146 single-subscription slot forever.
    """
    now = now or utcnow()
    cutoff = now - PAST_DUE_GRACE
    due = (db.query(Subscription)
           .filter(or_(
                       Subscription.status.in_(("active", "past_due")),
                       (Subscription.status == "incomplete") & (Subscription.created_at <= now - INCOMPLETE_TTL),
                   ),
                   or_(
                       (Subscription.cancel_at_period_end.is_(True))
                       & Subscription.current_period_end.is_not(None)
                       & (Subscription.current_period_end <= now),
                       Subscription.current_period_end.is_not(None) & (Subscription.current_period_end <= cutoff),
                       (Subscription.status == "past_due") & Subscription.current_period_end.is_(None)
                       & Subscription.canceled_at.is_not(None) & (Subscription.canceled_at <= cutoff),
                       (Subscription.status == "incomplete") & (Subscription.created_at <= now - INCOMPLETE_TTL),
                   ))
           .limit(500).all())
    for sub in due:
        if sub.status == "incomplete":
            # #292: an abandoned incomplete checkout's open payments die with it, so a later
            # activation never leaves them pending forever (paid rows are never OPEN_STATUSES).
            for pay in (db.query(Payment).filter(Payment.subscription_id == sub.id,
                                                Payment.status.in_(OPEN_STATUSES)).all()):
                _cancel_open_payment(db, pay)
        end_subscription(db, sub)
    return len(due)


def end_subscription(db: Session, sub: Subscription, *, status: str = "canceled") -> None:
    sub.status = status
    sub.canceled_at = sub.canceled_at or utcnow()
    sub.next_grant_at = None
    user = db.get(User, sub.user_id)
    other = (db.query(Subscription.id)
             .filter(Subscription.user_id == sub.user_id, Subscription.id != sub.id,
                     Subscription.status.in_(("active", "past_due"))).first())
    if user is not None and other is None and user.plan_slug == sub.plan_slug:
        user.plan_slug = "free"
    db.flush()


def cancel_subscriptions(db: Session, user: User) -> list[Subscription]:
    """Cancel every live subscription of the user. BMC memberships are left untouched: they keep billing
    until cancelled on BMC's portal, so flagging them locally would end a paid period BMC still renews (#212)."""
    subs = (db.query(Subscription).filter(Subscription.user_id == user.id, Subscription.status.in_(("active", "past_due")))
            .order_by(Subscription.created_at.desc()).all())
    if not subs:
        raise ApiError(404, "not_found", "You don't have an active subscription.")
    for sub in subs:
        if sub.provider == "bmc":
            continue
        if sub.provider_subscription_id and sub.provider != "dev":
            providers.get(sub.provider).cancel_subscription(sub.provider_subscription_id)
        sub.cancel_at_period_end = True
        if sub.provider == "dev":
            sub.canceled_at = sub.canceled_at or utcnow()
    db.flush()
    return subs


def cancel_subscription(db: Session, user: User) -> Subscription:
    return cancel_subscriptions(db, user)[0]


# ---- refunds & chargebacks ------------------------------------------------------------------------

def _drop_pass_period(db: Session, sub: Subscription) -> None:
    """#210/#273: shorten a stacked pass subscription by the refunded pass's 30-day slice."""
    now = utcnow()
    if sub.current_period_end is not None:
        new_end = sub.current_period_end - timedelta(days=catalog.PASS_DAYS)
        if new_end <= now:
            end_subscription(db, sub, status="canceled")
            return
        sub.current_period_end = new_end
    sub.cancel_at_period_end = True
    sub.canceled_at = sub.canceled_at or now


def _refresh_reversal_state(db: Session, payment: Payment) -> None:
    """#343 GAP1: serialize on the account row, then re-read the committed money columns.

    ledger._lock is the codebase's existing serialization point (a no-op UPDATE of the account
    row, ledger.py:177-179): a concurrent rescale's restore grant touches the same row, so
    whoever holds the lock commits first and the other's refresh below sees its committed
    booked/epoch. Without this, a snapshot loaded before a concurrent rescale committed would
    debit the pre-rescale delta under the old epoch and advance booked over money the restore
    already returned. Targeted refresh preserves not-yet-flushed handler meta (refund_ids,
    dodo_refunded, dodo_total), which reverse_payment/rescale rely on.
    """
    ledger._lock(db, payment.user_id)
    # Expire before refresh: the identity map (per-delivery SessionLocal, db.py:47) would
    # otherwise hand back the snapshot loaded at handler entry. Expired attributes must be
    # re-SELECTed, and the SELECT runs after the lock, so a competitor that committed while
    # we waited for the lock is visible (PG READ COMMITTED per-statement snapshots; SQLite
    # serializes writers behind the same lock). Columns = everything read pre-decision in
    # reverse_payment/rescale (status/credits/amount_minor for paid+granted+target, booked/
    # epoch/refunded_minor for delta+keys); meta stays untouched (handler mutations), and
    # kind/subscription_id are creation-time immutable and only read post-decision.
    cols = ["credits_reversed", "reverse_epoch", "refunded_minor", "status", "credits", "amount_minor"]
    db.expire(payment, cols)
    db.refresh(payment, attribute_names=cols)


def _reverse_epoch(db: Session, payment: Payment) -> int:
    """#343: the key epoch for reversal transitions of this payment, from committed row state.

    rescale_partial_reversal bumps the stored epoch on every lowering, so concurrent duplicates
    of one (post-rescale) delivery load the same Payment snapshot, derive the same epoch and
    collide on one deterministic key. A row rescaled before the column existed reads 0; heal it
    to epoch 1 (a namespace no pre-fix key ever used) so its next re-hit debits anew instead of
    dying on the consumed epoch-0 transition key. #344: a zero-restore lowering left no restore
    entries to key on, so also heal when a committed refund transition ends above booked —
    booked only ever decreases via a lowering (reverse_payment advances it to the created
    entry's end, rescale lowers it), hence max-end > booked proves a lowering retired it.
    """
    epoch = int(getattr(payment, "reverse_epoch", 0) or 0)
    if epoch:
        return epoch
    restored = db.query(CreditEntry.id).filter(
        CreditEntry.payment_id == payment.id,
        CreditEntry.idempotency_key.startswith(f"reverse-restore:{payment.id}:")).first()
    if restored is None:
        ref = db.query(Referral.id).filter(Referral.payment_id == payment.id).first()
        if ref is not None:
            restored = db.query(CreditEntry.id).filter(
                CreditEntry.idempotency_key.startswith(f"reverse:referral-restore:{ref[0]}:")).first()
    if restored is None:
        booked = int(payment.credits_reversed or 0)
        # Same prefix/kind set the taken-cap sums in rescale_partial_reversal; every era's key
        # ends in :{target} (legacy :{target}, epoch-0 :{booked}:{target}, epoch-n :e{n}:...),
        # and referral/restore keys never match this payment-id prefix. Clamped take-0 debits
        # still carry their end — exactly the entry a zero-restore lowering strands.
        for (key,) in db.query(CreditEntry.idempotency_key).filter(
                CreditEntry.payment_id == payment.id, CreditEntry.kind == "refund",
                CreditEntry.idempotency_key.startswith(f"reverse:{payment.id}:")).all():
            try:
                end = int(str(key).rsplit(":", 1)[-1])
            except ValueError:
                continue
            if end > booked:
                restored = True
                break
    if restored is not None:
        payment.reverse_epoch = epoch = 1
    return epoch


def reverse_payment(db: Session, payment: Payment, *, reason: str, refunded_minor: Optional[int] = None,
                    ref: str = "") -> dict:
    """Take back the credits a refunded or disputed payment granted.

    Rule (CONTRACT.md): reverse up to the current balance, never below zero; record any shortfall;
    flag the user; chargebacks (and refunds with a shortfall) set billing_hold, which blocks new jobs.
    """
    _refresh_reversal_state(db, payment)
    user = db.get(User, payment.user_id)
    # Reviewer HIGH (#99 follow-up): a payment that was never paid (e.g. a promo-rejected pending
    # payment an operator refunds) granted no credits — refunding it must not debit unrelated
    # credits, record a shortfall or set billing_hold.
    paid = payment.status in PAID_STATUSES
    granted = int(payment.credits or 0) if paid else 0
    if reason == "chargeback" or refunded_minor is None or payment.amount_minor <= 0:
        target = granted
    else:
        # A-N3: integer half-up (float round() is banker's and can be off by one credit).
        refunded = min(int(refunded_minor), int(payment.amount_minor))
        target = (2 * refunded * granted + int(payment.amount_minor)) // (2 * int(payment.amount_minor)) if granted else 0
    booked = int(payment.credits_reversed or 0)
    delta = target - booked
    epoch = _reverse_epoch(db, payment)
    shortfall = 0
    if paid and delta > 0:
        # #339: key the (booked -> target) transition, not the target alone — a rescale (#337)
        # lowers booked, so re-reaching a consumed target is a fresh transition, while concurrent
        # duplicates of one delivery share the same booked snapshot and die on the unique key.
        # #343: after a rescale the same (booked -> target) transition may already be consumed
        # (the rescale landed on its start and restored the excess), so post-rescale transitions
        # carry the payment's epoch; epoch 0 keeps the #339 keys byte-identical.
        rev_key = (f"reverse:{payment.id}:{booked}:{target}" if epoch == 0
                   else f"reverse:{payment.id}:e{epoch}:{booked}:{target}")
        entry = ledger.debit(db, payment.user_id, delta, kind="refund", idempotency_key=rev_key,
                             payment_id=payment.id, clamp=True,
                             note="Chargeback: credits reversed" if reason == "chargeback" else "Refund: credits reversed")
        if entry is not None:
            shortfall = int((entry.meta or {}).get("shortfall", 0))
            payment.credits_reversed = target
    if refunded_minor is not None:
        payment.refunded_minor = max(int(payment.refunded_minor or 0), int(refunded_minor))
    if reason == "chargeback":
        payment.status = "disputed"
    else:
        payment.status = "refunded" if payment.refunded_minor >= payment.amount_minor else "partially_refunded"
    if user is not None and paid:
        _flag(user, reason, {"payment": payment.id, "at": utcnow().isoformat(), "shortfall": shortfall, "ref": ref})
        if (reason == "chargeback" and granted > 0) or shortfall > 0:
            user.billing_hold = True
    compat.log_event(db, f"payment_{reason}", "high" if reason == "chargeback" else "medium",
                     user_id=payment.user_id, detail={"payment": payment.id, "reversed": delta, "shortfall": shortfall})

    fully_reversed = (reason == "chargeback"
                      or refunded_minor is None
                      or (payment.amount_minor > 0 and int(refunded_minor or 0) >= int(payment.amount_minor)))
    # #333: a grantless row (deduped dup stamped 0 above; #310 ceiling money-only rows likewise)
    # granted and activated nothing, so refunding it never ends the subscription.
    if paid and granted > 0 and fully_reversed and payment.kind == "plan":
        # A-M2: a fully refunded/charged-back PLAN payment ends the subscription — otherwise
        # monthly grants keep flowing for money that was given back. #210: passes (manual_renewal,
        # kind="plan") stack 30-day periods on one subscription; refunding one pass drops only
        # that pass's period and keeps the other paid passes live.
        sub = db.get(Subscription, payment.subscription_id) if payment.subscription_id else None
        if sub is not None and sub.status in ("active", "past_due"):
            remaining = 0
            if sub.manual_renewal:
                remaining = (db.query(Payment.id)
                             .filter(Payment.subscription_id == sub.id, Payment.id != payment.id,
                                     Payment.kind == "plan", Payment.status.in_(("paid", "partially_refunded")))
                             .count())
            if remaining == 0:
                end_subscription(db, sub, status="canceled")
            elif not (payment.meta or {}).get("pass_dropped"):
                # #227: one pass payment owns one slice; a repeated full-refund event must not drop another.
                _drop_pass_period(db, sub)
                payment.meta = {**(payment.meta or {}), "pass_dropped": True}
    # A-M3 + reviewer MEDIUM: proportional referral clawback on ANY reversal (a 99% refund must
    # not keep 100% of the reward). Cumulative target mirrors credits_reversed; each step's
    # ledger key is idempotent, and the referral voids only at full reversal.
    ref_row = db.query(Referral).filter(Referral.payment_id == payment.id,
                                        Referral.status == "rewarded").one_or_none()
    if ref_row is not None:
        db.expire(ref_row, ["reward_clawed"])  # GAP1: same straddle, referral leg (expire: bust identity cache)
        db.refresh(ref_row, attribute_names=["reward_clawed"])
    if ref_row is not None and payment.amount_minor > 0:
        reward = int(ref_row.reward_credits or settings.referral_reward_credits or 0)
        if reward > 0:
            # Cumulative proportional target from credits reversed so far (mirrors the pack math above).
            granted_total = int(payment.credits or reward)
            already = int(getattr(ref_row, "reward_clawed", 0) or 0)
            if granted_total > 0:
                due = (2 * int(payment.credits_reversed or 0) * reward + granted_total) // (2 * granted_total)
            else:
                due = reward
            claw = max(0, due - already)
            if claw > 0:
                # Guarded advance, mirroring the payment leg: recording an untaken due would
                # lose the delta permanently (later claws are due-minus-recorded). A clamped
                # debit returns an entry, so shortfall claws still record due.
                ref_key = (f"reverse:referral:{ref_row.id}:{already}:{due}" if epoch == 0
                           else f"reverse:referral:{ref_row.id}:e{epoch}:{already}:{due}")
                entry = ledger.debit(db, ref_row.referrer_id, claw, kind="refund",
                                     idempotency_key=ref_key, clamp=True,
                                     note="Referral reward reversed (refund)")
                if entry is not None:
                    ref_row.reward_clawed = due
        if fully_reversed:
            ref_row.status = "void"
            ref_row.reason = "payment_reversed"
        db.flush()
    db.flush()
    return {"reversed": max(0, delta), "shortfall": shortfall}


def rescale_partial_reversal(db: Session, payment: Payment, *, target: int, refunded_minor: int) -> dict:
    """#337: undo only the excess of a partial reversal booked at the wrong scale.

    Downward only: a corrected target at/above the booked reversal is left for the next
    reverse_payment, and a full/chargeback reversal is never touched. Restore is capped at
    what the clamped refund debits actually took (a shortfall debit took less than booked).
    billing_hold is deliberately NOT cleared: it may reflect a genuine shortfall even at the
    corrected scale, and only an operator clears it. Kind/admin_adjust: no grant kind means
    "refund correction", and admin_adjust is the existing either-direction adjustment kind.
    """
    _refresh_reversal_state(db, payment)  # GAP1 mirror: never lower from a stale snapshot
    if payment.status != "partially_refunded" or int(payment.amount_minor or 0) <= 0:
        return {"restored": 0}
    granted = int(payment.credits or 0)
    booked = int(payment.credits_reversed or 0)
    if granted <= 0 or target < 0 or target >= booked:
        return {"restored": 0}
    entries = (db.query(CreditEntry)
               .filter(CreditEntry.payment_id == payment.id, CreditEntry.kind == "refund",
                       CreditEntry.idempotency_key.startswith(f"reverse:{payment.id}:")).all())
    taken = -sum(int(e.amount or 0) for e in entries)
    restore = min(booked - target, max(0, taken - target))
    # GAP2: key restores by the pre-lowering epoch. A genuinely new lowering (booked re-advanced
    # since, epoch bumped) grants anew instead of dying on the consumed restore key and lowering
    # booked over money never returned; grant=None now means a same-epoch concurrent duplicate
    # already restored this exact lowering, so the unconditional advance below stays correct.
    epoch = int(getattr(payment, "reverse_epoch", 0) or 0)
    # The refund debits took the non-sub bucket first, so the excess sits in the sub part last.
    sub_restore = min(restore, sum(int((e.meta or {}).get("sub", 0) or 0) for e in entries))
    if sub_restore > 0:
        ledger.grant(db, payment.user_id, sub_restore, kind="admin_adjust",
                     idempotency_key=f"reverse-restore:{payment.id}:e{epoch}:{target}:sub", payment_id=payment.id,
                     bucket="sub", note="Refund reversal corrected (#337)")
    if restore - sub_restore > 0:
        ledger.grant(db, payment.user_id, restore - sub_restore, kind="admin_adjust",
                     idempotency_key=f"reverse-restore:{payment.id}:e{epoch}:{target}:other", payment_id=payment.id,
                     note="Refund reversal corrected (#337)")
    ref_row = db.query(Referral).filter(Referral.payment_id == payment.id,
                                        Referral.status == "rewarded").one_or_none()
    if ref_row is not None:
        db.expire(ref_row, ["reward_clawed"])  # GAP1: committed clawed, not a stale snapshot
        db.refresh(ref_row, attribute_names=["reward_clawed"])
        reward = int(ref_row.reward_credits or settings.referral_reward_credits or 0)
        already = int(getattr(ref_row, "reward_clawed", 0) or 0)
        if reward > 0:
            granted_total = int(payment.credits or reward)
            due = (2 * target * reward + granted_total) // (2 * granted_total) if granted_total > 0 else reward
            if due < already:
                ref_taken = -sum(int(e.amount or 0) for e in db.query(CreditEntry)
                                 .filter(CreditEntry.user_id == ref_row.referrer_id, CreditEntry.kind == "refund",
                                         CreditEntry.idempotency_key.startswith(
                                             f"reverse:referral:{ref_row.id}:")).all())
                ref_restore = min(already - due, max(0, ref_taken - due))
                if ref_restore > 0:
                    ledger.grant(db, ref_row.referrer_id, ref_restore, kind="referral",
                                 idempotency_key=f"reverse:referral-restore:{ref_row.id}:e{epoch}:{due}",
                                 note="Referral claw corrected (#337)")
                ref_row.reward_clawed = due
    payment.credits_reversed = target
    # #343: every lowering retires the transition keys booked at the old scale (the prefix sums
    # above and in later rescales still match, as epoch keys keep the reverse:{id}: prefix).
    payment.reverse_epoch = int(getattr(payment, "reverse_epoch", 0) or 0) + 1
    payment.refunded_minor = int(refunded_minor)
    compat.log_event(db, "payment_refund_rescaled", "medium", user_id=payment.user_id,
                     detail={"payment": payment.id, "restored": restore, "target": target})
    db.flush()
    return {"restored": restore}


# ---- referrals ------------------------------------------------------------------------------------

def reward_referral(db: Session, referred: User, payment: Payment) -> bool:
    if not referred.referred_by or settings.referral_reward_credits <= 0:
        return False
    ref = db.query(Referral).filter(Referral.referred_id == referred.id).one_or_none()
    if ref is None or ref.status != "pending":
        return False
    referrer = db.get(User, ref.referrer_id)
    if referrer is None or referrer.status != "active":
        ref.status = "void"
        ref.reason = "referrer_unavailable"
        return False
    rewarded = db.query(Referral).filter(Referral.referrer_id == referrer.id, Referral.status == "rewarded").count()
    if rewarded >= settings.referral_max_rewards:
        ref.status = "void"
        ref.reason = "referrer_cap"
        return False
    res = db.execute(update(Referral).where(Referral.id == ref.id, Referral.status == "pending")
                     .values(status="rewarded", rewarded_at=utcnow(), payment_id=payment.id,
                             reward_credits=settings.referral_reward_credits))
    if res.rowcount != 1:
        return False
    ledger.grant(db, referrer.id, settings.referral_reward_credits, kind="referral",
                 idempotency_key=f"referral:{ref.id}", note="Referral reward")
    return True


def referral_summary(db: Session, user: User) -> dict:
    rows = db.query(Referral).filter(Referral.referrer_id == user.id).all()
    return {"code": user.referral_code, "url": f"{settings.public_url.rstrip('/')}/?ref={user.referral_code}",
            "reward_credits": settings.referral_reward_credits,
            "rewarded": sum(1 for r in rows if r.status == "rewarded"),
            "pending": sum(1 for r in rows if r.status == "pending"),
            "credits_earned": sum(r.reward_credits for r in rows if r.status == "rewarded")}


# ---- views ----------------------------------------------------------------------------------------

def public_subscription(sub: Optional[Subscription]) -> Optional[dict]:
    if sub is None:
        return None
    # When a past-due plan is dropped unless the payment clears (expire_ended_subscriptions): at period end
    # for a cancelled plan, else PAST_DUE_GRACE after the period (or cancellation) that started the grace.
    grace_end = None
    if sub.status == "past_due":
        if sub.cancel_at_period_end and sub.current_period_end is not None:
            grace_end = sub.current_period_end
        elif sub.current_period_end or sub.canceled_at:
            try:
                grace_end = (sub.current_period_end or sub.canceled_at) + PAST_DUE_GRACE
            except (OverflowError, ValueError):
                grace_end = None  # #312: a ceiling-dated period has no representable grace end; the READ must not 500
    return {"id": sub.id, "plan": sub.plan_slug, "interval": sub.interval, "status": sub.status,
            "provider": sub.provider, "currency": sub.currency,
            "amount": catalog.format_amount(sub.amount_minor, sub.currency),
            "current_period_end": sub.current_period_end.isoformat() if sub.current_period_end else None,
            "cancel_at_period_end": sub.cancel_at_period_end, "monthly_credits": sub.monthly_credits,
            "manual_renewal": bool(sub.manual_renewal),
            "label": catalog.plan_label("pass" if sub.manual_renewal else "subscription", sub.interval),
            "grace_ends_at": grace_end.isoformat() if grace_end else None}


def public_payment(p: Payment) -> dict:
    return {"id": p.id, "kind": p.kind, "item": p.item_slug, "interval": p.interval, "status": p.status,
            "amount": catalog.format_amount(p.amount_minor, p.currency), "amount_minor": p.amount_minor,
            "currency": p.currency, "credits": p.credits, "provider": p.provider,
            "created_at": p.created_at.isoformat(), "paid_at": p.paid_at.isoformat() if p.paid_at else None}
