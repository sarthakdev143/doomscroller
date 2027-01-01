"""Cycle-11 money regressions (#272-#275).

* #272 BMC stale paid renewal: records its period/credits when a newer snapshot only toggled
  cancel-at-period-end on an active sub (keeping that snapshot's flags), files the terminal claim on a
  terminal sub, never silent-ignores captured money.
* #273 pass mode: refunding any stacked pass trims access by one 30-day slice (earliest included);
  rebuying after a refund still grants credits.
* #274 Dodo: a mismatched renewal's pending Payment row is settled by the authoritative settlement.
* #275 BMC membership.updated as first event settles/cancels the checkout intent row (no orphan pending).
* #280 BMC stale paid event without current_period_end is money-only (no double grant / period rewind).
* #281 BMC updated-first for a different plan supersedes the starter checkout intent + incomplete sub.
* #291 BMC stale grant ignores period start (overlap + far-future stale periods are money-only).
* #292 sweep ending an incomplete sub cancels its open payments (no orphan pending forever).
* #293 BMC ms-vs-seconds period start collapses to one paid row (no phantom credits).
* #300 BMC stale grant bounds: start inside the current window or an unbounded/stretched end is money-only.
* #301 BMC unparseable/missing period start never fabricates a now-period grant (ISO parses; else deferred).
* #309 BMC parseable-but-implausible ancient period starts (negative epoch / year-0001 ISO) defer like garbage.
* #310 BMC year-9999 dates never 500: stale bounds money-only, fresh missing-end deferred, service synthesis guarded.
* #311 BMC renewal with a second active sub files the #206 duplicate claim + high event (deduped), never invisible.
* #312 ceiling period_end + past_due grace READ never raises: public_subscription grace is None at the ceiling.
* #313 subdup:/subterm:/_defer claim keys over 160 chars carry a hash suffix, so distinct long refs never collide.
* c18 webhooks truncation: process_event lookup/insert and _unmatched_payment both use service.claim_key, so a
  >160-char event id dedupes on replay (handler runs once) and two distinct long ids sharing a 160-char prefix
  both record (no IntegrityError rollback-clobber); _unmatched_payment files two claims for two long refs.
* #322 BMC refund-before-claim voids the hashed claim for a >157-char payment id too (refund lookup uses
  claim_key like _defer's store), so a later claim_pending never credits refunded money.
* #323 BMC refund arriving BEFORE any purchase files a deduped unmatched tombstone (claim_key form) and a
  later purchase for that id never grants -- verified direct path, deferred path, and claim replay alike.
* #324 BMC tombstone landing between one_off's first check and its grant (sequential sim during
  map_extras) is rechecked before granting: duplicate, 0 credits, no mutated/orphaned Payment.
* #326 refund-before-paid on Razorpay (pack + subscription), Dodo (pack) and Stripe (subscription
  first charge; pack without metadata.payment_id) files a deduped unmatched tombstone and the later
  paid event (or Razorpay reconcile replay) grants 0; the Stripe pack metadata.payment_id leg stays
  reverse-on-pending -> later paid duplicate.
* #327 dispute-before-paid on Razorpay (pack + subscription), Dodo (pack + subscription) and Stripe
  (subscription first charge via a fetched charge, and via a pi-only tombstone when the fetch fails
  -- invoice.paid then blocks on the pi tombstone too) files a deduped disputed_before_paid unmatched
  tombstone and the later paid event grants 0; the Stripe pack fetch+metadata found leg stays
  reverse-on-pending -> disputed -> later paid duplicate.
"""
from __future__ import annotations

import time
from datetime import timedelta

from core_fixtures import core, login, make_user  # noqa: F401
from test_billing_payments import _buy_in, _sub_event, razorpay, rzp_post  # noqa: F401
from test_cycle5_03_money import _iso, _wire, bmc, bmc_membership, bmc_send, dodo, dodo_map_all, dodo_pay, dodo_post  # noqa: F401
from test_cycle5_03_money import stripe, stripe_buy, stripe_invoice, stripe_post, stripe_session  # noqa: F401


def _dodo_renewed(sub_ext, pay_id, *, amount, start, end, timestamp=None):
    ev = {"type": "subscription.renewed", "data": {
        "payload_type": "Subscription", "subscription_id": sub_ext, "payment_id": pay_id, "status": "active",
        "recurring_pre_tax_amount": amount, "currency": "USD", "previous_billing_date": _iso(start),
        "next_billing_date": _iso(end)}}
    if timestamp is not None:
        ev["timestamp"] = _iso(timestamp)
    return ev


# ---- #272 ------------------------------------------------------------------------------------------

def test_272_bmc_stale_paid_renewal_grants_and_keeps_newer_cancel_snapshot(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "c11bmce@example.com")
    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    assert bmc_send(client, "membership.started", bmc_membership(916, "c11bmce@example.com", start=t0),
                    created=base - 100).json()["status"] == "processed"
    cancel = bmc_membership(916, "c11bmce@example.com", start=t0, status="canceled", cancel_at_end="true")
    assert bmc_send(client, "membership.cancelled", cancel, created=base - 20).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).one()
    assert sub.status == "active" and sub.cancel_at_period_end is True and sub.canceled_at is not None
    canceled_at, old_end = sub.canceled_at, sub.current_period_end

    # The renewal's signed `created` is older than the cancel-at-period-end snapshot, but a paid period
    # is never dropped: grant it and keep the newer snapshot's lifecycle flags.
    renewal = bmc_membership(916, "c11bmce@example.com", start=t0 + month)
    r = bmc_send(client, "membership.updated", renewal, created=base - 40)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert ledger.balance(saas_db, u.id) == 300
    assert sub.status == "active" and sub.cancel_at_period_end is True and sub.canceled_at == canceled_at
    assert saas_db.get(User, u.id).plan_slug == "starter"
    assert sub.current_period_end > old_end
    assert abs(sub.current_period_end.timestamp() - int(t0 + 60 * 86400)) < 2
    ext = f"mem:916:{t0 + month}"
    paid = saas_db.query(Payment).filter_by(provider_payment_id=ext).one()
    assert paid.status == "paid" and paid.credits == 150 and paid.subscription_id == sub.id
    assert saas_db.query(PendingClaim).count() == 0


def test_272_bmc_stale_paid_renewal_on_terminal_sub_claims_and_never_resurrects(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim, Subscription
    from saas.models.core import User
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "c11bmca@example.com")
    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    assert bmc_send(client, "membership.started", bmc_membership(917, "c11bmca@example.com", start=t0),
                    created=base - 100).json()["status"] == "processed"
    cancelled = bmc_membership(917, "c11bmca@example.com", start=t0, status="canceled", cancel_at_end="false")
    assert bmc_send(client, "membership.cancelled", cancelled, created=base - 10).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).one()
    assert sub.status == "canceled" and ledger.balance(saas_db, u.id) == 150

    renewal = bmc_membership(917, "c11bmca@example.com", start=t0 + month)
    r = bmc_send(client, "membership.updated", renewal, created=base - 30)
    assert r.json()["status"] == "rejected", r.text
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "canceled"
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.get(User, u.id).plan_slug == "free"
    ext = f"mem:917:{t0 + month}"
    assert saas_db.query(Payment).filter_by(provider_payment_id=ext).count() == 0
    claim = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id=f"subterm:{ext}").one()
    assert claim.reason == "terminal_subscription" and claim.status == "unmatched"
    assert claim.payload["amount_minor"] == 1500 and claim.payload["currency"] == "USD"
    assert saas_db.query(SecurityEvent).filter_by(kind="payment_rejected_terminal_subscription").count() == 1


def test_272_bmc_stale_paid_renewal_never_downgrades_a_newer_plan_or_period(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "c11bmcp@example.com")
    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    assert bmc_send(client, "membership.started", bmc_membership(919, "c11bmcp@example.com", start=t0),
                    created=base - 100).json()["status"] == "processed"
    pro = bmc_membership(919, "c11bmcp@example.com", start=t0 + month, level=502, amount=39.0)
    assert bmc_send(client, "membership.updated", pro, created=base - 20).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).one()
    end_before, last_before = sub.current_period_end, sub.last_event_at
    assert sub.plan_slug == "pro" and ledger.balance(saas_db, u.id) == 650

    # Delayed starter renewal for the next period is stale against the newer pro snapshot: money only.
    starter = bmc_membership(919, "c11bmcp@example.com", start=t0 + 2 * month)
    r = bmc_send(client, "membership.updated", starter, created=base - 40)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and sub.plan_slug == "pro" and sub.current_period_end == end_before
    assert sub.last_event_at == last_before
    assert saas_db.get(User, u.id).plan_slug == "pro"
    assert ledger.balance(saas_db, u.id) == 650
    row = saas_db.query(Payment).filter_by(provider_payment_id=f"mem:919:{t0 + 2 * month}").one()
    assert row.status == "paid" and row.item_slug == "starter" and row.amount_minor == 1500 and row.credits == 0
    assert saas_db.query(PendingClaim).count() == 0


def test_272_bmc_stale_paid_renewal_does_not_reactivate_paused_sub(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    u = make_user(saas_db, "c11bmcu@example.com")
    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    assert bmc_send(client, "membership.started", bmc_membership(920, "c11bmcu@example.com", start=t0),
                    created=base - 100).json()["status"] == "processed"
    paused = bmc_membership(920, "c11bmcu@example.com", start=t0, status="paused")
    assert bmc_send(client, "membership.paused", paused, created=base - 20).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).one()
    end_before = sub.current_period_end
    assert sub.status == "past_due"

    renewal = bmc_membership(920, "c11bmcu@example.com", start=t0 + month)
    r = bmc_send(client, "membership.updated", renewal, created=base - 40)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "past_due" and sub.current_period_end == end_before
    assert ledger.balance(saas_db, u.id) == 150
    row = saas_db.query(Payment).filter_by(provider_payment_id=f"mem:920:{t0 + month}").one()
    assert row.status == "paid" and row.credits == 0


# ---- #273 ------------------------------------------------------------------------------------------

def test_273_earliest_pass_refund_shortens_access_and_expires(client, core, saas_db, dodo, monkeypatch):
    from saas.billing import ledger, service
    from saas.common import utcnow
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    monkeypatch.setattr(core, "plan_billing", "pass")
    dodo_map_all(saas_db)
    u = make_user(saas_db, "c11pass@example.com")
    h = login(client, "c11pass@example.com")

    def buy_pass():
        r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"},
                        headers=h)
        assert r.status_code == 200, r.text
        p = saas_db.get(Payment, r.json()["payment_id"])
        assert dodo_post(client, dodo_pay(dodo, p.provider_order_id, amount=1500, tax=150)).json()["status"] == "processed"
        return p

    p1 = buy_pass()
    p2 = buy_pass()
    saas_db.expire_all()
    p1, p2 = saas_db.get(Payment, p1.id), saas_db.get(Payment, p2.id)
    sub = saas_db.get(Subscription, p1.subscription_id)
    assert ledger.balance(saas_db, u.id) == 300
    full_start, full_end = sub.current_period_start, sub.current_period_end
    assert timedelta(days=59, hours=23) < full_end - full_start <= timedelta(days=60)

    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_273",
                                                   "payment_id": p1.provider_payment_id, "amount": 1500,
                                                   "currency": "USD", "is_partial": False}}
    assert dodo_post(client, refund).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and sub.cancel_at_period_end is True
    assert ledger.balance(saas_db, u.id) == 150
    assert timedelta(days=29, hours=23) < sub.current_period_end - sub.current_period_start <= timedelta(days=30)
    assert sub.current_period_end < full_end
    assert service.expire_ended_subscriptions(saas_db, utcnow() + timedelta(days=31)) == 1
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "canceled"
    assert saas_db.get(User, u.id).plan_slug == "free"


def test_273_rebuy_after_earliest_refund_grants_credits_and_extends(client, core, saas_db, dodo, monkeypatch):
    from saas.billing import ledger
    from saas.common import utcnow
    from saas.models.billing import Payment, Subscription

    monkeypatch.setattr(core, "plan_billing", "pass")
    dodo_map_all(saas_db)
    u = make_user(saas_db, "c11passb@example.com")
    h = login(client, "c11passb@example.com")

    def buy_pass():
        r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"},
                        headers=h)
        assert r.status_code == 200, r.text
        p = saas_db.get(Payment, r.json()["payment_id"])
        assert dodo_post(client, dodo_pay(dodo, p.provider_order_id, amount=1500, tax=150)).json()["status"] == "processed"
        return p

    p1, p2 = buy_pass(), buy_pass()
    saas_db.expire_all()
    p1 = saas_db.get(Payment, p1.id)
    sub = saas_db.get(Subscription, p1.subscription_id)
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_273b",
                                                   "payment_id": p1.provider_payment_id, "amount": 1500,
                                                   "currency": "USD", "is_partial": False}}
    assert dodo_post(client, refund).json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    p3 = buy_pass()
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert ledger.balance(saas_db, u.id) == 300  # rebought pass grants its credits too
    assert saas_db.get(Payment, p3.id).status == "paid"
    assert sub.status == "active" and sub.cancel_at_period_end is True
    assert sub.current_period_end <= utcnow() + timedelta(days=60, minutes=1)
    assert saas_db.query(Payment).filter_by(subscription_id=sub.id, kind="plan",
                                            status="paid").count() == 2


# ---- #274 ------------------------------------------------------------------------------------------

def test_274_dodo_mismatched_renewal_pending_row_settled_by_authoritative_payment(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    dodo_map_all(saas_db)
    u = make_user(saas_db, "c11dodo@example.com")
    h = login(client, "c11dodo@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"},
                    headers=h)
    assert r.status_code == 200, r.text
    pay = saas_db.get(Payment, r.json()["payment_id"])
    t0, month = time.time(), 30 * 86400
    first = dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=150, sub_ext="sub_c11d",
                     charge_type=None, start=t0)
    assert dodo_post(client, first).json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    sub = saas_db.get(Subscription, pay.subscription_id)
    end1 = sub.current_period_end

    # A renewal event with the wrong pre-tax amount leaves a pending row + mismatch evidence.
    wrong = _dodo_renewed("sub_c11d", "pay_c11d_r3", amount=1234, start=t0 + month, end=t0 + 2 * month)
    assert dodo_post(client, wrong).json()["status"] == "rejected"
    saas_db.expire_all()
    row = saas_db.query(Payment).filter_by(provider_order_id="pay_c11d_r3").one()
    assert row.status == "pending" and "mismatch" in (row.meta or {})

    # The authoritative payment.succeeded for the same charge validates and settles that row.
    ok = {"type": "payment.succeeded", "timestamp": _iso(time.time()), "data": {
        "payload_type": "Payment", "status": "succeeded", "payment_id": "pay_c11d_r3",
        "total_amount": 1650, "tax": 150, "currency": "USD", "subscription_id": "sub_c11d",
        "charge_type": "renewal",
        "service_periods": [{"subscription_id": "sub_c11d", "starts_at": _iso(t0 + month),
                             "ends_at": _iso(t0 + 2 * month)}]}}
    r = dodo_post(client, ok)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    row = saas_db.query(Payment).filter_by(provider_order_id="pay_c11d_r3").one()
    assert row.status == "paid" and row.provider_payment_id == "pay_c11d_r3" and row.credits == 150
    assert ledger.balance(saas_db, u.id) == 300
    sub = saas_db.get(Subscription, sub.id)
    assert abs(sub.current_period_end.timestamp() - int(t0 + 2 * month)) < 2
    assert sub.current_period_end > end1


# ---- #275 ------------------------------------------------------------------------------------------

def test_275_bmc_membership_updated_first_settles_checkout_intent_row(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "c11bmcc@example.com")
    h = login(client, "c11bmcc@example.com")
    chk = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"},
                      headers=h)
    assert chk.status_code == 200, chk.text
    initial = saas_db.get(Payment, chk.json()["payment_id"])
    assert initial.status == "pending" and initial.provider_order_id.startswith("bmc_intent_pay_")
    sub = saas_db.get(Subscription, initial.subscription_id)
    assert sub.status == "incomplete"
    t0, base = int(time.time()) - 7200, int(time.time())
    r = bmc_send(client, "membership.updated", bmc_membership(915, "c11bmcc@example.com", start=t0),
                 created=base - 10)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    ext = f"mem:915:{t0}"
    initial = saas_db.get(Payment, initial.id)
    sub = saas_db.get(Subscription, sub.id)
    assert initial.status == "paid" and initial.provider_payment_id == ext
    assert initial.credits == 150 and initial.amount_minor == 1500
    assert ledger.balance(saas_db, u.id) == 150
    assert sub.status == "active" and sub.plan_slug == "starter"
    assert saas_db.get(User, u.id).plan_slug == "starter"
    assert saas_db.query(Payment).filter_by(subscription_id=sub.id).count() == 1
    assert saas_db.query(Payment).filter_by(subscription_id=sub.id, status="pending").count() == 0
    # A late older membership.started replay adds no row and no credits.
    late = bmc_send(client, "membership.started", bmc_membership(915, "c11bmcc@example.com", start=t0),
                    created=base - 30)
    assert late.json()["status"] == "ignored", late.text
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.query(Payment).filter_by(subscription_id=sub.id).count() == 1


# ---- #280 / #281 -----------------------------------------------------------------------------------

def test_280_bmc_stale_paid_without_period_end_is_money_only(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "c12bmce@example.com")
    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    # Renewal (newer period) processed first: one grant, period t0+30d..t0+60d.
    assert bmc_send(client, "membership.updated",
                    bmc_membership(921, "c12bmce@example.com", start=t0 + month),
                    created=base - 20).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).one()
    assert ledger.balance(saas_db, u.id) == 150
    period = (sub.current_period_start, sub.current_period_end)

    # Late STALE started for the old period, with current_period_end removed (P1):
    # must be money-only — no second grant, no period rewind.
    stale = bmc_membership(921, "c12bmce@example.com", start=t0)
    del stale["current_period_end"]
    r = bmc_send(client, "membership.started", stale, created=base - 40)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert ledger.balance(saas_db, u.id) == 150
    assert (sub.current_period_start, sub.current_period_end) == period
    assert saas_db.get(User, u.id).plan_slug == "starter"
    row = saas_db.query(Payment).filter_by(provider_payment_id=f"mem:921:{t0}").one()
    assert row.status == "paid" and row.credits == 0 and row.subscription_id == sub.id


def test_280_bmc_stale_paid_with_period_end_is_money_only_control(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    u = make_user(saas_db, "c12bmcb@example.com")
    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    assert bmc_send(client, "membership.updated",
                    bmc_membership(922, "c12bmcb@example.com", start=t0 + month),
                    created=base - 20).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).one()
    period = (sub.current_period_start, sub.current_period_end)

    # P1b control: same late stale started WITH its end (<= current end) — money-only, unchanged.
    r = bmc_send(client, "membership.started", bmc_membership(922, "c12bmcb@example.com", start=t0),
                 created=base - 40)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert ledger.balance(saas_db, u.id) == 150
    assert (sub.current_period_start, sub.current_period_end) == period
    row = saas_db.query(Payment).filter_by(provider_payment_id=f"mem:922:{t0}").one()
    assert row.status == "paid" and row.credits == 0


def test_281_bmc_updated_first_different_plan_supersedes_starter_intent(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "c12bmcp@example.com")
    h = login(client, "c12bmcp@example.com")
    chk = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"},
                      headers=h)
    assert chk.status_code == 200, chk.text
    initial = saas_db.get(Payment, chk.json()["payment_id"])
    starter_sub = saas_db.get(Subscription, initial.subscription_id)
    assert initial.status == "pending" and starter_sub.status == "incomplete"

    t0, base = int(time.time()) - 7200, int(time.time())
    r = bmc_send(client, "membership.updated",
                 bmc_membership(923, "c12bmcp@example.com", start=t0, level=502, amount=39.0),
                 created=base - 10)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    initial = saas_db.get(Payment, initial.id)
    starter_sub = saas_db.get(Subscription, starter_sub.id)
    assert initial.status == "canceled"  # not left pending forever
    assert starter_sub.status == "canceled"  # not dangling incomplete
    assert saas_db.query(Payment).filter_by(user_id=u.id, status="pending").count() == 0
    assert saas_db.query(Payment).filter_by(subscription_id=starter_sub.id).count() == 1
    pro_sub = saas_db.query(Subscription).filter_by(user_id=u.id, status="active").one()
    assert pro_sub.plan_slug == "pro"
    assert ledger.balance(saas_db, u.id) == 500  # pro granted exactly once
    assert saas_db.get(User, u.id).plan_slug == "pro"
    paid = saas_db.query(Payment).filter_by(subscription_id=pro_sub.id, status="paid").one()
    assert paid.credits == 500


# ---- #291 ------------------------------------------------------------------------------------------

def test_291_bmc_stale_overlapping_period_is_money_only(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    u = make_user(saas_db, "c13m291a@example.com")
    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    assert bmc_send(client, "membership.updated",
                    bmc_membership(931, "c13m291a@example.com", start=t0 + month),
                    created=base - 20).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).one()
    assert ledger.balance(saas_db, u.id) == 150
    period = (sub.current_period_start, sub.current_period_end)

    stale = bmc_membership(931, "c13m291a@example.com", start=t0)
    stale["current_period_end"] = t0 + 90 * 86400
    r = bmc_send(client, "membership.updated", stale, created=base - 40)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert ledger.balance(saas_db, u.id) == 150  # no second grant
    assert (sub.current_period_start, sub.current_period_end) == period  # no rewind
    row = saas_db.query(Payment).filter_by(provider_payment_id=f"mem:931:{t0}").one()
    assert row.status == "paid" and row.credits == 0


def test_291_bmc_stale_far_future_period_is_money_only(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    u = make_user(saas_db, "c13m291b@example.com")
    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    assert bmc_send(client, "membership.updated",
                    bmc_membership(932, "c13m291b@example.com", start=t0 + month),
                    created=base - 20).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).one()
    period = (sub.current_period_start, sub.current_period_end)

    stale = bmc_membership(932, "c13m291b@example.com", start=t0 + 400 * 86400)
    r = bmc_send(client, "membership.updated", stale, created=base - 40)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert ledger.balance(saas_db, u.id) == 150
    assert (sub.current_period_start, sub.current_period_end) == period
    row = saas_db.query(Payment).filter_by(provider_payment_id=f"mem:932:{t0 + 400 * 86400}").one()
    assert row.status == "paid" and row.credits == 0


# ---- #292 ------------------------------------------------------------------------------------------

def test_292_sweep_ending_incomplete_sub_cancels_its_open_payment(client, core, saas_db, bmc):
    from saas.billing import ledger, service
    from saas.common import utcnow
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "c13m292@example.com")
    h = login(client, "c13m292@example.com")
    chk = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"},
                      headers=h)
    assert chk.status_code == 200, chk.text
    initial = saas_db.get(Payment, chk.json()["payment_id"])
    starter_sub = saas_db.get(Subscription, initial.subscription_id)
    assert initial.status == "pending" and starter_sub.status == "incomplete"

    starter_sub.created_at = utcnow() - timedelta(hours=25)
    saas_db.commit()
    assert service.expire_ended_subscriptions(saas_db, utcnow()) == 1
    saas_db.expire_all()
    assert saas_db.get(Subscription, starter_sub.id).status == "canceled"
    assert saas_db.get(Payment, initial.id).status == "canceled"

    t0, base = int(time.time()) - 7200, int(time.time())
    r = bmc_send(client, "membership.updated",
                 bmc_membership(933, "c13m292@example.com", start=t0, level=502, amount=39.0),
                 created=base - 10)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    assert saas_db.get(Payment, initial.id).status == "canceled"
    assert saas_db.query(Payment).filter_by(user_id=u.id, status="pending").count() == 0
    assert ledger.balance(saas_db, u.id) == 500
    assert saas_db.get(User, u.id).plan_slug == "pro"


# ---- #293 ------------------------------------------------------------------------------------------

def test_293_bmc_ms_period_start_duplicate_collapses_to_one_paid_row(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    u = make_user(saas_db, "c13m293@example.com")
    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    assert bmc_send(client, "membership.started",
                    bmc_membership(934, "c13m293@example.com", start=t0),
                    created=base - 100).json()["status"] == "processed"
    dup = bmc_membership(934, "c13m293@example.com", start=t0 * 1000)
    dup["current_period_end"] = (t0 + month) * 1000
    r = bmc_send(client, "membership.updated", dup, created=base - 20)
    assert r.json()["status"] in ("duplicate", "ignored"), r.text
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    rows = saas_db.query(Payment).filter_by(provider="bmc", status="paid").all()
    assert len(rows) == 1
    assert rows[0].provider_payment_id == f"mem:934:{t0}" and rows[0].credits == 150
    sub = saas_db.query(Subscription).one()
    assert abs(sub.current_period_start.timestamp() - t0) < 2


# ---- #300 ------------------------------------------------------------------------------------------

def test_300_bmc_stale_interior_or_stretched_period_is_money_only(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    # (mem_id, stale start/end offsets in days from t0); current period is t0+30d..t0+60d, balance 150.
    shapes = [(941, 45, 75), (942, 31, 91), (943, 60, 460), (944, 60, 150)]
    for mem_id, start_off, end_off in shapes:
        email = f"c14m300_{mem_id}@example.com"
        u = make_user(saas_db, email)
        assert bmc_send(client, "membership.updated",
                        bmc_membership(mem_id, email, start=t0 + month),
                        created=base - 20).json()["status"] == "processed"
        saas_db.expire_all()
        sub = saas_db.query(Subscription).filter_by(provider_subscription_id=str(mem_id)).one()
        assert ledger.balance(saas_db, u.id) == 150
        period = (sub.current_period_start, sub.current_period_end)

        stale = bmc_membership(mem_id, email, start=t0 + start_off * 86400)
        stale["current_period_end"] = t0 + end_off * 86400
        r = bmc_send(client, "membership.updated", stale, created=base - 40)
        assert r.json()["status"] == "processed", r.text
        saas_db.expire_all()
        sub = saas_db.get(Subscription, sub.id)
        assert ledger.balance(saas_db, u.id) == 150, mem_id  # overstretched/interior stale never re-grants
        assert (sub.current_period_start, sub.current_period_end) == period, mem_id
        row = saas_db.query(Payment).filter_by(
            provider_payment_id=f"mem:{mem_id}:{t0 + start_off * 86400}").one()
        assert row.status == "paid" and row.credits == 0 and row.subscription_id == sub.id


def test_300_bmc_stale_grant_with_legacy_missing_current_dates_is_money_only(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    for mem_id, plant in ((945, "start"), (946, "end")):
        email = f"c14m300_{plant}@example.com"
        u = make_user(saas_db, email)
        assert bmc_send(client, "membership.updated",
                        bmc_membership(mem_id, email, start=t0 + month),
                        created=base - 20).json()["status"] == "processed"
        saas_db.expire_all()
        sub = saas_db.query(Subscription).filter_by(provider_subscription_id=str(mem_id)).one()
        assert ledger.balance(saas_db, u.id) == 150
        orig_end = sub.current_period_end
        if plant == "start":
            sub.current_period_start = None
        else:
            sub.current_period_end = None
        saas_db.commit()
        planted = (sub.current_period_start, sub.current_period_end)

        # Legit-shaped stale renewal (start == the original current end, 30d) still money-only:
        # a missing current date proves nothing about the extension.
        renewal = bmc_membership(mem_id, email, start=int(orig_end.timestamp()))
        r = bmc_send(client, "membership.updated", renewal, created=base - 40)
        assert r.json()["status"] == "processed", r.text
        saas_db.expire_all()
        sub = saas_db.get(Subscription, sub.id)
        assert ledger.balance(saas_db, u.id) == 150, plant
        assert (sub.current_period_start, sub.current_period_end) == planted, plant
        row = saas_db.query(Payment).filter_by(
            provider_payment_id=f"mem:{mem_id}:{int(orig_end.timestamp())}").one()
        assert row.status == "paid" and row.credits == 0


# ---- #301 ------------------------------------------------------------------------------------------

def test_301_bmc_iso_period_start_parses_and_epoch_redelivery_dedupes(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment

    u = make_user(saas_db, "c14m301iso@example.com")
    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    iso = bmc_membership(951, "c14m301iso@example.com", start=t0)
    iso["current_period_start"], iso["current_period_end"] = _iso(t0), _iso(t0 + month)
    assert bmc_send(client, "membership.started", iso, created=base - 100).json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    rows = saas_db.query(Payment).filter_by(provider="bmc", status="paid").all()
    assert len(rows) == 1 and rows[0].provider_payment_id == f"mem:951:{t0}" and rows[0].credits == 150

    epoch = bmc_membership(951, "c14m301iso@example.com", start=t0)
    r = bmc_send(client, "membership.updated", epoch, created=base - 20)
    assert r.json()["status"] in ("duplicate", "ignored"), r.text
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.query(Payment).filter_by(provider="bmc", status="paid").count() == 1


def test_301_bmc_missing_or_unparseable_period_start_defers_then_epoch_grants_once(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.billing.bmc import claim_pending
    from saas.models.billing import Payment, PendingClaim
    from saas.models.core import User

    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    for mem_id, mutate, ext in (
        (952, lambda d: d.pop("current_period_start"), "mem:952:"),
        (953, lambda d: d.__setitem__("current_period_start", "not-a-date"), "mem:953:not-a-date"),
        (955, lambda d: d.__setitem__("current_period_start", "inf"), "mem:955:inf"),
    ):
        email = f"c14m301_{mem_id}@example.com"
        u = make_user(saas_db, email)
        bad = bmc_membership(mem_id, email, start=t0)
        mutate(bad)
        r = bmc_send(client, "membership.started", bad, created=base - 100)
        assert r.json()["status"] == "deferred", r.text
        saas_db.expire_all()
        assert ledger.balance(saas_db, u.id) == 0, mem_id  # no fabricated now-period grant
        assert saas_db.query(Payment).filter_by(user_id=u.id, status="paid").count() == 0
        claim = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id=ext).one()
        assert claim.reason == "missing_or_unparseable_period_start" and claim.status == "unmatched"

        epoch = bmc_membership(mem_id, email, start=t0)
        assert bmc_send(client, "membership.updated", epoch,
                        created=base - 20).json()["status"] == "processed"
        saas_db.expire_all()
        assert ledger.balance(saas_db, u.id) == 150, mem_id  # well-formed event grants exactly once
        assert claim_pending(saas_db, saas_db.get(User, u.id)) == 0  # unmatched deferred claim never replays
        saas_db.expire_all()
        assert ledger.balance(saas_db, u.id) == 150, mem_id
        assert saas_db.query(Payment).filter_by(user_id=u.id, status="paid").count() == 1


def test_301_bmc_fresh_missing_period_end_still_grants_from_parsed_start(client, core, saas_db, bmc):
    # Decision (see lane report): a fresh missing END is not deferred — the end is synthesized
    # deterministically from the parsed start and the ref/ledger key on start, so an epoch
    # redelivery dedupes instead of double-granting. Stale end=None stays money-only (#280).
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    u = make_user(saas_db, "c14m301end@example.com")
    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    fresh = bmc_membership(954, "c14m301end@example.com", start=t0)
    del fresh["current_period_end"]
    assert bmc_send(client, "membership.started", fresh, created=base - 100).json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    sub = saas_db.query(Subscription).one()
    assert abs(sub.current_period_start.timestamp() - t0) < 2
    assert timedelta(days=28) <= sub.current_period_end - sub.current_period_start <= timedelta(days=31)

    epoch = bmc_membership(954, "c14m301end@example.com", start=t0)
    r = bmc_send(client, "membership.updated", epoch, created=base - 20)
    assert r.json()["status"] in ("duplicate", "ignored"), r.text
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.query(Payment).filter_by(provider="bmc", status="paid").count() == 1


# ---- #309 ------------------------------------------------------------------------------------------

def test_309_bmc_implausible_ancient_period_starts_defer_then_epoch_grants_once(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.billing.bmc import claim_pending
    from saas.models.billing import Payment, PendingClaim, Subscription
    from saas.models.core import User

    t0, base = int(time.time()) - 7200, int(time.time())
    for mem_id, mutate, ext in (
        (961, lambda d: d.__setitem__("current_period_start", -1000), "mem:961:-1000"),
        (962, lambda d: d.__setitem__("current_period_start", "0001-01-01T00:00:00Z"),
         "mem:962:0001-01-01T00:00:00Z"),
    ):
        email = f"c15m309_{mem_id}@example.com"
        u = make_user(saas_db, email)
        bad = bmc_membership(mem_id, email, start=t0)
        mutate(bad)
        r = bmc_send(client, "membership.started", bad, created=base - 100)
        assert r.status_code == 200 and r.json()["status"] == "deferred", r.text
        saas_db.expire_all()
        assert ledger.balance(saas_db, u.id) == 0, mem_id  # ancient start never grants a period
        assert saas_db.query(Payment).filter_by(user_id=u.id, status="paid").count() == 0, mem_id
        claim = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id=ext).one()
        assert claim.reason == "missing_or_unparseable_period_start" and claim.status == "unmatched", mem_id

        epoch = bmc_membership(mem_id, email, start=t0)
        assert bmc_send(client, "membership.updated", epoch, created=base - 20).json()["status"] == "processed"
        saas_db.expire_all()
        assert ledger.balance(saas_db, u.id) == 150, mem_id  # corrected redelivery grants exactly once
        assert claim_pending(saas_db, saas_db.get(User, u.id)) == 0, mem_id
        saas_db.expire_all()
        assert ledger.balance(saas_db, u.id) == 150, mem_id
        assert saas_db.query(Payment).filter_by(user_id=u.id, status="paid").count() == 1, mem_id
        assert saas_db.query(Subscription).filter_by(user_id=u.id).count() == 1, mem_id


# ---- #310 ------------------------------------------------------------------------------------------

def test_310_bmc_year9999_stale_event_is_money_only_not_500(client, core, saas_db, bmc):
    import calendar
    from datetime import datetime, timezone

    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    u = make_user(saas_db, "c15m310s@example.com")
    t0, base = int(time.time()) - 7200, int(time.time())
    assert bmc_send(client, "membership.started", bmc_membership(963, "c15m310s@example.com", start=t0),
                    created=base - 100).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).one()
    assert ledger.balance(saas_db, u.id) == 150
    ceiling = datetime(9999, 12, 31, tzinfo=timezone.utc)
    sub.current_period_end = ceiling
    sub.last_event_at = datetime.fromtimestamp(base - 20, tz=timezone.utc)
    saas_db.commit()
    planted = (sub.current_period_start, sub.current_period_end)

    stale = bmc_membership(963, "c15m310s@example.com", start=t0)
    stale["current_period_start"] = "9999-12-31T00:00:00Z"
    stale["current_period_end"] = "9999-12-31T00:00:00Z"
    r = bmc_send(client, "membership.updated", stale, created=base - 40)
    assert r.status_code == 200 and r.json()["status"] == "processed", r.text  # money-only, never a 500 poison loop
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert ledger.balance(saas_db, u.id) == 150
    assert (sub.current_period_start, sub.current_period_end) == planted
    stamp = calendar.timegm((9999, 12, 31, 0, 0, 0, 0, 0, 0))
    row = saas_db.query(Payment).filter_by(provider_payment_id=f"mem:963:{stamp}").one()
    assert row.status == "paid" and row.credits == 0 and row.subscription_id == sub.id


def test_310_bmc_fresh_dec9999_missing_period_end_defers_not_500(client, core, saas_db, bmc):
    import calendar

    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim, Subscription

    u = make_user(saas_db, "c15m310f@example.com")
    t0, base = int(time.time()) - 7200, int(time.time())
    fresh = bmc_membership(964, "c15m310f@example.com", start=t0)
    fresh["current_period_start"] = "9999-12-01T00:00:00Z"
    del fresh["current_period_end"]
    r = bmc_send(client, "membership.started", fresh, created=base - 100)
    assert r.status_code == 200 and r.json()["status"] == "deferred", r.text
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.query(Payment).filter_by(user_id=u.id, status="paid").count() == 0
    assert saas_db.query(Subscription).filter_by(user_id=u.id).count() == 0  # defer before any sub mutation
    stamp = calendar.timegm((9999, 12, 1, 0, 0, 0, 0, 0, 0))
    claim = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id=f"mem:964:{stamp}").one()
    assert claim.reason == "period_end_out_of_range" and claim.status == "unmatched"

    epoch = bmc_membership(964, "c15m310f@example.com", start=t0)
    assert bmc_send(client, "membership.updated", epoch, created=base - 20).json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150  # corrected event still grants exactly once


def test_310_service_missing_end_synthesis_overflow_is_money_only_not_500(client, core, saas_db, bmc):
    from datetime import datetime, timezone

    from saas.billing import service
    from saas.models.billing import Payment, Subscription

    u = make_user(saas_db, "c15m310svc@example.com")
    sub = Subscription(user_id=u.id, plan_slug="starter", interval="month", status="incomplete", provider="bmc",
                       provider_subscription_id="965svc", currency="USD", amount_minor=1500, monthly_credits=150)
    saas_db.add(sub)
    saas_db.commit()
    start = datetime(9999, 12, 1, tzinfo=timezone.utc)
    result = service.record_subscription_payment(
        saas_db, sub, provider_ref="mem:965svc:25337366400", provider_payment_id="mem:965svc:25337366400",
        amount_minor=1500, currency="USD", period_start=start, period_end=None, first=True)
    assert result == "rejected"  # never raises OverflowError/ValueError out of the webhook
    saas_db.expire_all()
    row = saas_db.query(Payment).filter_by(provider_payment_id="mem:965svc:25337366400").one()
    assert row.status == "paid" and row.credits == 0  # captured money recorded, nothing granted
    assert saas_db.get(Subscription, sub.id).status == "incomplete"


def test_310_to_dt_iso_offset_at_ceiling_returns_none():
    # Reviewer LOW on #310: an offset ISO whose UTC instant is out of datetime range must parse to
    # None (defer/money-only downstream), never raise; sane offsets normalize to the same instant.
    from datetime import datetime, timezone

    from saas.billing.bmc import to_dt

    assert to_dt("9999-12-31T23:59:59-14:00") is None
    assert to_dt("0001-01-01T00:00:00+14:00") is None
    assert to_dt("2026-01-01T05:30:00+05:30") == datetime(2026, 1, 1, tzinfo=timezone.utc)


# ---- #311 ------------------------------------------------------------------------------------------

def test_311_bmc_renewal_with_second_active_sub_files_deduped_claim_and_high_event(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim, Subscription
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "c15m311@example.com")
    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    assert bmc_send(client, "membership.started", bmc_membership(965, "c15m311@example.com", start=t0),
                    created=base - 100).json()["status"] == "processed"
    saas_db.expire_all()
    bmc_sub = saas_db.query(Subscription).filter_by(provider_subscription_id="965").one()
    assert ledger.balance(saas_db, u.id) == 150
    saas_db.add(Subscription(user_id=u.id, plan_slug="starter", interval="month", status="active", provider="dodo",
                             provider_subscription_id="sub_c15dup", currency="USD", amount_minor=1500,
                             monthly_credits=150))
    saas_db.commit()

    renewal = bmc_membership(965, "c15m311@example.com", start=t0 + month)
    r = bmc_send(client, "membership.updated", renewal, created=base - 10)
    assert r.status_code == 200 and r.json()["status"] == "rejected", r.text
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    ext = f"mem:965:{t0 + month}"
    assert saas_db.query(Payment).filter_by(provider_payment_id=ext).count() == 0
    claim = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id=f"subdup:{ext}").one()
    assert claim.status == "unmatched" and claim.reason == "duplicate_active_subscription"
    assert claim.email == "c15m311@example.com"
    assert claim.payload["sub_id"] == bmc_sub.id and claim.payload["provider_subscription_id"] == "965"
    assert claim.payload["provider_ref"] == ext
    assert claim.payload["amount_minor"] == 1500 and claim.payload["currency"] == "USD"
    assert (saas_db.query(SecurityEvent)
            .filter_by(kind="payment_rejected_duplicate_subscription").count() == 1)

    replay = bmc_send(client, "membership.updated", renewal, created=base - 5)
    assert replay.json()["status"] == "rejected", replay.text
    saas_db.expire_all()
    assert saas_db.query(PendingClaim).filter_by(provider="bmc").count() == 1  # replay files no second claim
    assert (saas_db.query(SecurityEvent)
            .filter_by(kind="payment_rejected_duplicate_subscription").count() == 1)
    assert ledger.balance(saas_db, u.id) == 150


# ---- #312 ------------------------------------------------------------------------------------------

def test_312_public_subscription_ceiling_grace_never_raises():
    from datetime import datetime, timezone

    from saas.billing.service import public_subscription
    from saas.models.billing import Subscription

    ceiling = datetime(9999, 12, 31, tzinfo=timezone.utc)

    def view(**kw):
        sub = Subscription(plan_slug="starter", interval="month", status="past_due", provider="bmc",
                           currency="USD", amount_minor=1500, monthly_credits=150, **kw)
        return public_subscription(sub)

    # period_end ceiling: grace addition overflows -> None, never a raise on the READ
    assert view(current_period_end=ceiling)["grace_ends_at"] is None
    # canceled_at ceiling branch (no period end): same guard
    assert view(canceled_at=ceiling)["grace_ends_at"] is None
    # cancel-at-period-end branch does no addition: the ceiling end itself (already safe, pinned)
    assert view(current_period_end=ceiling, cancel_at_period_end=True)["grace_ends_at"] == ceiling.isoformat()
    # sane dates are byte-identical: period end + PAST_DUE_GRACE (14d)
    sane = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert view(current_period_end=sane)["grace_ends_at"] == "2026-01-15T00:00:00+00:00"
    assert view(canceled_at=sane)["grace_ends_at"] == "2026-01-15T00:00:00+00:00"


def test_312_ceiling_past_due_subscription_reads_and_cancel_never_500(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Subscription

    u = make_user(saas_db, "c16m312@example.com")
    t0, base = int(time.time()) - 7200, int(time.time())
    fresh = bmc_membership(966, "c16m312@example.com", start=t0)
    fresh["current_period_start"] = "9999-12-01T00:00:00Z"
    fresh["current_period_end"] = "9999-12-31T00:00:00Z"  # end-present ceiling grants by design (#310)
    assert bmc_send(client, "membership.started", fresh, created=base - 100).json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.query(Subscription).one().current_period_end.year == 9999

    paused = bmc_membership(966, "c16m312@example.com", start=t0, status="paused")
    assert bmc_send(client, "membership.paused", paused, created=base - 20).json()["status"] == "processed"
    saas_db.expire_all()
    assert saas_db.query(Subscription).one().status == "past_due"

    headers = login(client, "c16m312@example.com")
    r = client.get("/api/billing/subscription", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["subscription"]["status"] == "past_due"
    assert r.json()["subscription"]["grace_ends_at"] is None
    assert r.json()["subscription"]["current_period_end"].startswith("9999-12-31")
    r = client.post("/api/billing/subscription/cancel", headers=headers)
    assert r.status_code == 200, r.text  # routes.py cancel also renders public_subscription
    assert r.json()["subscription"]["grace_ends_at"] is None


def test_312_grant_due_ceiling_next_grant_advance_never_raises(client, core, saas_db, bmc):
    from datetime import datetime, timezone

    from saas.billing import service
    from saas.models.billing import Subscription

    u = make_user(saas_db, "c16m312g@example.com")
    sub = Subscription(user_id=u.id, plan_slug="starter", interval="year", status="active", provider="bmc",
                       provider_subscription_id="967g", currency="USD", amount_minor=1500, monthly_credits=150,
                       current_period_start=datetime(9999, 1, 1, tzinfo=timezone.utc),
                       current_period_end=datetime(9999, 12, 31, tzinfo=timezone.utc),
                       next_grant_at=datetime(9999, 12, 1, tzinfo=timezone.utc))
    saas_db.add(sub)
    saas_db.commit()
    # Forced ceiling clock (planted shape): the Dec-9999 grant lands once, the +1mo advance
    # overflows -> next_grant_at ends (None), never a ValueError out of the sweep.
    assert service.grant_due_subscription_credits(
        saas_db, now=datetime(9999, 12, 31, tzinfo=timezone.utc)) == 1
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).next_grant_at is None


# ---- #313 ------------------------------------------------------------------------------------------

def test_313_claim_key_short_refs_unchanged_long_refs_distinct():
    import hashlib

    from saas.billing.service import claim_key

    assert claim_key("subdup:mem:965:123456") == "subdup:mem:965:123456"
    assert claim_key("subterm:pay_p2b_r2") == "subterm:pay_p2b_r2"
    assert claim_key("mem:965:123456") == "mem:965:123456"
    assert claim_key("x" * 160) == "x" * 160  # exactly at the column width: unchanged
    for full in ("subdup:mem:" + "a" * 149 + "A:999", "subdup:mem:" + "a" * 149 + "B:999"):
        key = claim_key(full)
        assert len(key) == 160
        assert key == full[:144] + hashlib.sha256(full.encode()).hexdigest()[:16]
    key_a = claim_key("subdup:mem:" + "a" * 149 + "A:999")
    key_b = claim_key("subdup:mem:" + "a" * 149 + "B:999")
    assert key_a != key_b  # distinct refs sharing the old truncated 160-char prefix never collide


def test_313_bmc_long_ref_subdup_files_two_claims_and_logs_with_service_interop(client, core, saas_db, bmc):
    from datetime import datetime, timezone

    from saas.billing import service
    from saas.models.billing import PendingClaim, Subscription
    from saas.models.security import SecurityEvent

    t0, month, base = int(time.time()) - 7200, 30 * 86400, int(time.time())
    prefix = "m" * 149  # "subdup:mem:" (11) + 149 = the old 160-char truncation kept only these
    cases = []
    for suffix, email in (("A-suffix", "c16m313a@example.com"), ("B-suffix", "c16m313b@example.com")):
        mem_id = prefix + suffix
        u = make_user(saas_db, email)
        bmc_sub = Subscription(user_id=u.id, plan_slug="starter", interval="month", status="active",
                               provider="bmc", provider_subscription_id=mem_id, currency="USD",
                               amount_minor=1500, monthly_credits=150)
        saas_db.add(bmc_sub)
        saas_db.add(Subscription(user_id=u.id, plan_slug="starter", interval="month", status="active",
                                 provider="dodo", provider_subscription_id=f"second-{email}", currency="USD",
                                 amount_minor=1500, monthly_credits=150))
        saas_db.commit()
        cases.append((mem_id, email, bmc_sub.id, u.id))

    def claim_count():
        return (saas_db.query(PendingClaim)
                .filter_by(provider="bmc", reason="duplicate_active_subscription").count())

    def log_count():
        return (saas_db.query(SecurityEvent)
                .filter_by(kind="payment_rejected_duplicate_subscription").count())

    for mem_id, email, _sub_id, _uid in cases:
        renewal = bmc_membership(mem_id, email, start=t0 + month)
        r = bmc_send(client, "membership.updated", renewal, created=base - 10)
        assert r.status_code == 200 and r.json()["status"] == "rejected", r.text
    saas_db.expire_all()
    assert claim_count() == 2  # p19 shape: two distinct long refs file two claims, not one
    assert log_count() == 2
    refs = {c.payload["provider_ref"] for c in
            saas_db.query(PendingClaim).filter_by(provider="bmc", reason="duplicate_active_subscription").all()}
    assert refs == {f"mem:{prefix}A-suffix:{t0 + month}", f"mem:{prefix}B-suffix:{t0 + month}"}
    for claim in saas_db.query(PendingClaim).filter_by(provider="bmc", reason="duplicate_active_subscription").all():
        assert len(claim.external_id) <= 160 and claim.external_id.startswith("subdup:mem:")

    for mem_id, email, _sub_id, _uid in cases:  # replay of each files nothing new
        renewal = bmc_membership(mem_id, email, start=t0 + month)
        assert bmc_send(client, "membership.updated", renewal, created=base - 5).json()["status"] == "rejected"
    saas_db.expire_all()
    assert claim_count() == 2 and log_count() == 2

    # BMC<->service interop (#311 p15/p16): the same long ref via the service path dedupes to the BMC claim.
    mem_id, _email, sub_id, _uid = cases[0]
    ext = f"mem:{mem_id}:{t0 + month}"
    result = service.record_subscription_payment(
        saas_db, saas_db.get(Subscription, sub_id), provider_ref=ext, provider_payment_id=ext,
        amount_minor=1500, currency="USD",
        period_start=datetime.fromtimestamp(t0 + month, tz=timezone.utc),
        period_end=datetime.fromtimestamp(t0 + 2 * month, tz=timezone.utc), first=False)
    assert result == "rejected"
    saas_db.expire_all()
    assert claim_count() == 2 and log_count() == 2

    # Reverse interop: the service path files first for a third long ref, then BMC dedupes to it.
    mem_id_c = prefix + "C-suffix"
    u_c = make_user(saas_db, "c16m313c@example.com")
    sub_c = Subscription(user_id=u_c.id, plan_slug="starter", interval="month", status="active",
                         provider="bmc", provider_subscription_id=mem_id_c, currency="USD",
                         amount_minor=1500, monthly_credits=150)
    saas_db.add(sub_c)
    saas_db.add(Subscription(user_id=u_c.id, plan_slug="starter", interval="month", status="active",
                             provider="dodo", provider_subscription_id="second-c16m313c", currency="USD",
                             amount_minor=1500, monthly_credits=150))
    saas_db.commit()
    ext_c = f"mem:{mem_id_c}:{t0 + month}"
    assert service.record_subscription_payment(
        saas_db, saas_db.get(Subscription, sub_c.id), provider_ref=ext_c, provider_payment_id=ext_c,
        amount_minor=1500, currency="USD",
        period_start=datetime.fromtimestamp(t0 + month, tz=timezone.utc),
        period_end=datetime.fromtimestamp(t0 + 2 * month, tz=timezone.utc), first=False) == "rejected"
    saas_db.commit()
    saas_db.expire_all()
    assert claim_count() == 3 and log_count() == 3
    renewal_c = bmc_membership(mem_id_c, "c16m313c@example.com", start=t0 + month)
    assert bmc_send(client, "membership.updated", renewal_c, created=base - 1).json()["status"] == "rejected"
    saas_db.expire_all()
    assert claim_count() == 3 and log_count() == 3


def test_313_subterm_and_defer_long_refs_file_distinct_claims(client, core, saas_db, bmc):
    from saas.billing import service
    from saas.billing.bmc import _defer
    from saas.models.billing import PendingClaim, Subscription
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "c16m313t@example.com")
    sub = Subscription(user_id=u.id, plan_slug="starter", interval="month", status="canceled", provider="bmc",
                       provider_subscription_id="968t", currency="USD", amount_minor=1500, monthly_credits=150)
    saas_db.add(sub)
    saas_db.commit()
    for ref in ("r" * 152 + "A", "r" * 152 + "B"):  # "subterm:" (8) + 152 shared chars = the old 160 truncation
        service.file_terminal_subscription_reject(saas_db, sub, provider_ref=ref, amount_minor=1500, currency="USD")
    saas_db.commit()
    saas_db.expire_all()
    term = saas_db.query(PendingClaim).filter_by(provider="bmc", reason="terminal_subscription").all()
    assert len(term) == 2
    assert {c.payload["provider_ref"][-1] for c in term} == {"A", "B"}
    assert all(len(c.external_id) <= 160 for c in term)
    assert (saas_db.query(SecurityEvent)
            .filter_by(kind="payment_rejected_terminal_subscription").count() == 2)
    for ref in ("r" * 152 + "A", "r" * 152 + "B"):  # replay dedupes on the hashed key
        service.file_terminal_subscription_reject(saas_db, sub, provider_ref=ref, amount_minor=1500, currency="USD")
    saas_db.commit()
    saas_db.expire_all()
    assert saas_db.query(PendingClaim).filter_by(provider="bmc", reason="terminal_subscription").count() == 2

    for suffix in ("A", "B"):  # _defer: externals sharing the old 160-char truncation, differing after
        _defer(saas_db, "membership.updated", "mem:" + "d" * 156 + suffix + ":999",
               {"supporter_email": "c16m313t@example.com"}, "no_matching_plan")
    saas_db.commit()
    saas_db.expire_all()
    deferred = saas_db.query(PendingClaim).filter_by(provider="bmc", reason="no_matching_plan").all()
    assert len(deferred) == 2
    assert all(len(c.external_id) <= 160 for c in deferred)
    for suffix in ("A", "B"):
        _defer(saas_db, "membership.updated", "mem:" + "d" * 156 + suffix + ":999",
               {"supporter_email": "c16m313t@example.com"}, "no_matching_plan")
    saas_db.commit()
    saas_db.expire_all()
    assert saas_db.query(PendingClaim).filter_by(provider="bmc", reason="no_matching_plan").count() == 2


# ---- c18 webhooks truncation (cycle-17 S5/S2) ---------------------------------------------------------

def test_c18_process_event_long_id_replay_runs_handler_once(saas_db):
    import json

    from saas.billing import webhooks
    from saas.models.billing import WebhookEvent

    calls = []

    def handler(db, payload):
        calls.append(1)
        return "processed", "ok"

    event_id = "evt_" + "x" * 196  # 200 chars: stored form must hash, and lookup must use the same form
    first = webhooks.process_event("stripe", event_id, "checkout.session.completed", handler, {})
    second = webhooks.process_event("stripe", event_id, "checkout.session.completed", handler, {})
    assert json.loads(first.body) == {"ok": True, "status": "processed"}
    assert json.loads(second.body) == {"ok": True, "duplicate": True}
    assert len(calls) == 1  # replay dedupes at lookup, never reruns the handler
    saas_db.expire_all()
    rows = saas_db.query(WebhookEvent).filter_by(provider="stripe").all()
    assert len(rows) == 1 and len(rows[0].event_id) == 160


def test_c18_process_event_distinct_long_ids_sharing_prefix_both_record(saas_db):
    import json

    from saas.billing import webhooks
    from saas.models.billing import WebhookEvent

    calls = []

    def handler(db, payload):
        calls.append(1)
        return "processed", "ok"

    prefix = "evt_" + "y" * 156  # exactly 160 shared chars; ids differ only after the old truncation point
    for suffix in ("AAAA", "BBBB"):
        r = webhooks.process_event("stripe", prefix + suffix, "checkout.session.completed", handler, {})
        assert json.loads(r.body) == {"ok": True, "status": "processed"}, r.body
    assert len(calls) == 2  # neither delivery is rollback-clobbered by the other's truncated row
    saas_db.expire_all()
    rows = saas_db.query(WebhookEvent).filter_by(provider="stripe").all()
    assert len(rows) == 2 and len({row.event_id for row in rows}) == 2
    assert all(len(row.event_id) == 160 for row in rows)


def test_c18_unmatched_payment_distinct_long_refs_file_two_claims(saas_db):
    from saas.billing import webhooks
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent

    prefix = "pay_" + "z" * 156  # 160 shared chars
    for suffix in ("AAAA", "BBBB"):
        status, _detail = webhooks._unmatched_payment(saas_db, "stripe", prefix + suffix, "checkout.session.completed",
                                                      "c18@example.com", {})
        assert status == "deferred"
    saas_db.commit()
    saas_db.expire_all()
    claims = saas_db.query(PendingClaim).filter_by(provider="stripe", reason="no_matching_payment").all()
    assert len(claims) == 2  # distinct long refs sharing the old 160-char prefix file two claims, not one
    assert len({c.external_id for c in claims}) == 2 and all(len(c.external_id) == 160 for c in claims)
    # the high log still fires on every call (replay included), now keyed by the hashed form
    assert (saas_db.query(SecurityEvent).filter_by(kind="payment_unmatched_captured").count() == 2)
    for suffix in ("AAAA", "BBBB"):
        webhooks._unmatched_payment(saas_db, "stripe", prefix + suffix, "checkout.session.completed",
                                    "c18@example.com", {})
    saas_db.commit()
    saas_db.expire_all()
    assert saas_db.query(PendingClaim).filter_by(provider="stripe", reason="no_matching_payment").count() == 2
    assert (saas_db.query(SecurityEvent).filter_by(kind="payment_unmatched_captured").count() == 4)


def test_c18_process_event_preexisting_truncated_row_refires_once_then_dedupes(saas_db):
    # Transition (reviewer finding): a prod row stored under the old raw[:160] form misses the hashed
    # lookup, so the first post-deploy replay refires the handler once and commits a second (hashed) row
    # instead of IntegrityError->duplicate; downstream handler guards make that refire benign, and every
    # later replay dedupes on the hashed key. Distinct long ids are never dropped by a legacy truncated row.
    import json

    from saas.billing import service, webhooks
    from saas.models.billing import WebhookEvent

    calls = []

    def handler(db, payload):
        calls.append(1)
        return "processed", "ok"

    raw = "evt_" + "w" * 196
    saas_db.add(WebhookEvent(provider="stripe", event_id=raw[:160], event_type="checkout.session.completed",
                             status="processed", detail="ok"))
    saas_db.commit()
    first = webhooks.process_event("stripe", raw, "checkout.session.completed", handler, {})
    assert json.loads(first.body) == {"ok": True, "status": "processed"}
    assert len(calls) == 1  # one benign refire, handlers are idempotent downstream
    saas_db.expire_all()
    stored = {row.event_id for row in saas_db.query(WebhookEvent).filter_by(provider="stripe").all()}
    assert stored == {raw[:160], service.claim_key(raw)}
    second = webhooks.process_event("stripe", raw, "checkout.session.completed", handler, {})
    assert json.loads(second.body) == {"ok": True, "duplicate": True}
    assert len(calls) == 1  # deduped from here on


# ---- #322 ------------------------------------------------------------------------------------------

def _bmc_extra(pay_id, email):
    return {"id": pay_id, "object": "payment", "transaction_id": f"pi_{pay_id}", "status": "succeeded",
            "refunded": "false", "amount": 35.0, "currency": "USD", "supporter_email": email,
            "support_type": "Extra", "extras": [{"id": 77, "object": "extra", "title": "300 minutes",
                                                  "amount": 35.0, "quantity": 1, "currency": "USD"}]}


def test_322_bmc_refund_before_claim_voids_long_and_short_id_claims(client, core, saas_db, bmc):
    from saas.billing import ledger, service
    from saas.billing.bmc import claim_pending
    from saas.models.billing import PendingClaim, Payment

    for pay_id, tag in (("9" * 170, "long"), ("424242", "short")):
        email = f"c19m322{tag}@example.com"
        assert bmc_send(client, "extra_purchase.created", _bmc_extra(pay_id, email)).json()["status"] == "deferred"
        saas_db.expire_all()
        claim = saas_db.query(PendingClaim).one()
        assert claim.status == "pending"
        assert claim.external_id == service.claim_key(f"pay:{pay_id}")  # #313 store form
        refund = {"id": pay_id, "amount": 35.0, "currency": "USD", "status": "refunded", "refunded": "true"}
        assert bmc_send(client, "extra_purchase.refunded", refund).json()["status"] == "processed"
        saas_db.expire_all()
        claim = saas_db.get(PendingClaim, claim.id)
        assert claim.status == "void" and claim.reason == "refunded before it was claimed"
        # replay of the same refund dedupes via stable_key and leaves the void untouched
        assert bmc_send(client, "extra_purchase.refunded", refund).json().get("duplicate") is True
        saas_db.expire_all()
        assert saas_db.get(PendingClaim, claim.id).status == "void"
        u = make_user(saas_db, email)
        assert claim_pending(saas_db, u) == 0  # refunded money is never credited on verification
        assert ledger.balance(saas_db, u.id) == 0
        saas_db.delete(claim)
        saas_db.commit()

    # normal claimed-payment refund path unchanged (payment-side raw pay:{id} lookup, short and long)
    for pay_id, tag in (("515151", "paidshort"), ("8" * 170, "paidlong")):
        email = f"c19m322{tag}@example.com"
        u = make_user(saas_db, email)
        assert bmc_send(client, "extra_purchase.created", _bmc_extra(pay_id, email)).json()["status"] == "processed"
        assert ledger.balance(saas_db, u.id) == 300
        refund = {"id": pay_id, "amount": 35.0, "currency": "USD", "status": "refunded", "refunded": "true"}
        assert bmc_send(client, "extra_purchase.refunded", refund).json()["status"] == "processed"
        saas_db.expire_all()
        assert ledger.balance(saas_db, u.id) == 0
        pay = saas_db.query(Payment).filter_by(provider="bmc", provider_order_id=f"pay:{pay_id}").one()
        assert pay.status == "refunded" and pay.credits_reversed == 300


# ---- #323 ------------------------------------------------------------------------------------------

def _bmc_refund(pay_id, email=None):
    data = {"id": pay_id, "amount": 35.0, "currency": "USD", "status": "refunded", "refunded": "true"}
    if email is not None:
        data["supporter_email"] = email
    return data


def test_323_bmc_refund_before_purchase_never_grants_verified_purchase(client, core, saas_db, bmc):
    # P11 verbatim: refund first (777777), purchase second must credit 0, not 300.
    from saas.billing import ledger, service
    from saas.billing.bmc import claim_pending, refund as bmc_refund
    from saas.models.billing import PendingClaim, Payment

    email = "c20m323p11@example.com"
    u = make_user(saas_db, email)
    refund = _bmc_refund(777777, "C20M323P11@Example.com")
    assert bmc_send(client, "extra_purchase.refunded", refund).json()["status"] == "processed"
    saas_db.expire_all()
    key = service.claim_key("pay:777777")
    tombstone = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id=key).one()
    assert tombstone.status == "unmatched" and tombstone.reason == "refunded_before_purchase"
    assert tombstone.email == email and tombstone.event_type == "extra_purchase.refunded"
    assert tombstone.payload["id"] == 777777
    # Handler replay (stable_key dedupe covers the webhook replay below) is existence-checked: same
    # tombstone, still unmatched -- never voided into invisibility by a second refund call.
    assert bmc_refund(saas_db, "extra_purchase.refunded", refund) == ("processed", tombstone.id)
    saas_db.flush()
    assert bmc_send(client, "extra_purchase.refunded", refund).json().get("duplicate") is True
    saas_db.expire_all()
    assert saas_db.query(PendingClaim).filter_by(provider="bmc", external_id=key).count() == 1
    assert saas_db.get(PendingClaim, tombstone.id).status == "unmatched"

    assert bmc_send(client, "extra_purchase.created", _bmc_extra(777777, email)).json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.query(Payment).filter_by(provider="bmc", provider_order_id="pay:777777").count() == 0
    assert saas_db.query(PendingClaim).filter_by(provider="bmc", external_id=key).count() == 1
    assert claim_pending(saas_db, u) == 0 and ledger.balance(saas_db, u.id) == 0


def test_323_bmc_refund_before_purchase_blocks_deferred_and_replayed_claims(client, core, saas_db, bmc):
    from saas.billing import ledger, service
    from saas.billing.bmc import claim_pending
    from saas.models.billing import PendingClaim, Payment

    email = "c20m323deferred@example.com"
    assert bmc_send(client, "extra_purchase.refunded", _bmc_refund(888888, email)).json()["status"] == "processed"
    saas_db.expire_all()
    key = service.claim_key("pay:888888")
    # Unverified purchase hits the tombstone BEFORE _defer: no creditable pending claim is created.
    assert bmc_send(client, "extra_purchase.created", _bmc_extra(888888, email)).json()["status"] == "duplicate"
    saas_db.expire_all()
    claims = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id=key).all()
    assert len(claims) == 1 and claims[0].status == "unmatched" and claims[0].reason == "refunded_before_purchase"
    u = make_user(saas_db, email)  # now verified
    assert claim_pending(saas_db, u) == 0 and ledger.balance(saas_db, u.id) == 0
    # A pre-existing/legacy pending row replayed through claim_pending -> handle -> one_off is also
    # intercepted by the tombstone: consumed without granting (balance and Payment count stay 0).
    legacy = PendingClaim(provider="bmc", external_id="pay:legacy-888888", email=email,
                          event_type="extra_purchase.created", payload=_bmc_extra(888888, email),
                          status="pending", reason="no_verified_account")
    saas_db.add(legacy)
    saas_db.commit()
    claim_pending(saas_db, u)
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.query(Payment).filter_by(provider="bmc", provider_order_id="pay:888888").count() == 0
    assert saas_db.get(PendingClaim, legacy.id).status == "claimed"


def test_323_bmc_purchase_replay_after_refund_voided_claim_never_grants(client, core, saas_db, bmc):
    # #322 void path: purchase deferred, refund voids the claim, then a purchase replay for the same id
    # (direct handle, as claim_pending/operator replay would) hits the voided-refund check -- no grant.
    from saas.billing import ledger
    from saas.billing.bmc import claim_pending, handle
    from saas.models.billing import PendingClaim, Payment

    email = "c20m323void@example.com"
    assert bmc_send(client, "extra_purchase.created", _bmc_extra(323777, email)).json()["status"] == "deferred"
    assert bmc_send(client, "extra_purchase.refunded", _bmc_refund(323777, email)).json()["status"] == "processed"
    saas_db.expire_all()
    claim = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id="pay:323777").one()
    assert claim.status == "void" and claim.reason == "refunded before it was claimed"
    u = make_user(saas_db, email)
    assert handle(saas_db, "extra_purchase.created", _bmc_extra(323777, email), user=u) == ("duplicate", "pay:323777")
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.query(Payment).filter_by(provider="bmc", provider_order_id="pay:323777").count() == 0
    assert claim_pending(saas_db, u) == 0 and ledger.balance(saas_db, u.id) == 0


def test_323_bmc_refund_before_purchase_short_and_long_ids_and_unknown_no_purchase(client, core, saas_db, bmc):
    from saas.billing import ledger, service
    from saas.models.billing import PendingClaim, Payment

    for pay_id, tag in (("323323", "short"), ("7" * 170, "long")):
        email = f"c20m323{tag}@example.com"
        u = make_user(saas_db, email)
        assert bmc_send(client, "extra_purchase.refunded",
                        _bmc_refund(pay_id, email)).json()["status"] == "processed"
        saas_db.expire_all()
        tomb = saas_db.query(PendingClaim).filter_by(provider="bmc",
                                                     external_id=service.claim_key(f"pay:{pay_id}")).one()
        assert tomb.status == "unmatched" and tomb.reason == "refunded_before_purchase"
        assert bmc_send(client, "extra_purchase.created",
                        _bmc_extra(pay_id, email)).json()["status"] == "duplicate"
        saas_db.expire_all()
        assert ledger.balance(saas_db, u.id) == 0
        assert saas_db.query(Payment).filter_by(provider="bmc", provider_order_id=f"pay:{pay_id}").count() == 0

    # Refund for an unknown id with NO later purchase: tombstone filed (operator-visible), nothing granted.
    assert bmc_send(client, "extra_purchase.refunded",
                    _bmc_refund(606060, "ghost323@example.com")).json()["status"] == "processed"
    saas_db.expire_all()
    ghost = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id="pay:606060").one()
    assert ghost.status == "unmatched" and ghost.reason == "refunded_before_purchase" and ghost.email == "ghost323@example.com"
    assert saas_db.query(Payment).filter_by(provider="bmc", provider_order_id="pay:606060").count() == 0
    # No id -> ignored, and no pay:None tombstone is filed.
    assert bmc_send(client, "extra_purchase.refunded",
                    {"amount": 35.0, "currency": "USD", "refunded": "true"}).json()["status"] == "ignored"
    saas_db.expire_all()
    assert saas_db.query(PendingClaim).filter_by(provider="bmc", external_id="pay:None").count() == 0

    # Normal refund-after-purchase is unchanged.
    email = "c20m323normal@example.com"
    u = make_user(saas_db, email)
    assert bmc_send(client, "extra_purchase.created", _bmc_extra(323999, email)).json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 300
    assert bmc_send(client, "extra_purchase.refunded", _bmc_refund(323999, email)).json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    pay = saas_db.query(Payment).filter_by(provider="bmc", provider_order_id="pay:323999").one()
    assert pay.status == "refunded" and pay.credits_reversed == 300


def test_323_bmc_no_tombstone_extras_and_unmapped_still_defer(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import PendingClaim

    email = "c20m323defer@example.com"
    u = make_user(saas_db, email)
    unmapped = _bmc_extra(323001, email)
    unmapped["extras"] = [{"id": 999999, "object": "extra", "amount": 35.0, "quantity": 1, "currency": "USD"}]
    assert bmc_send(client, "extra_purchase.created", unmapped).json()["status"] == "deferred"
    saas_db.expire_all()
    claim = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id="pay:323001").one()
    assert claim.status == "unmatched" and claim.reason == "unmapped_extra"
    bad_qty = _bmc_extra(323002, email)
    bad_qty["extras"] = [{"id": 77, "object": "extra", "amount": 35.0, "quantity": 0, "currency": "USD"}]
    assert bmc_send(client, "extra_purchase.created", bad_qty).json()["status"] == "deferred"
    saas_db.expire_all()
    claim = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id="pay:323002").one()
    assert claim.status == "unmatched" and claim.reason == "invalid_quantity"
    assert bmc_send(client, "extra_purchase.created",
                    _bmc_extra(323003, "c20m323ghost@example.com")).json()["status"] == "deferred"
    saas_db.expire_all()
    claim = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id="pay:323003").one()
    assert claim.status == "pending" and claim.reason == "no_verified_account"
    assert ledger.balance(saas_db, u.id) == 0


# ---- #324 ------------------------------------------------------------------------------------------

def _plant_tombstone_on_map_extras(monkeypatch, pay_id, email):
    from saas.billing import bmc as bmc_mod
    from saas.billing import service
    from saas.models.billing import PendingClaim

    orig = bmc_mod.map_extras

    def planted(db, data):
        items, bad = orig(db, data)
        db.add(PendingClaim(provider="bmc", external_id=service.claim_key(f"pay:{pay_id}"), email=email,
                            event_type="extra_purchase.refunded", payload=_bmc_refund(pay_id, email),
                            status="unmatched", reason="refunded_before_purchase"))
        db.flush()
        return items, bad

    monkeypatch.setattr(bmc_mod, "map_extras", planted)


def test_324_bmc_tombstone_landing_during_map_extras_blocks_verified_grant(client, core, saas_db, bmc, monkeypatch):
    # P08 verbatim: tombstone inserted+flushed by map_extras after the first check, verified user.
    from saas.billing import ledger
    from saas.billing.bmc import handle
    from saas.models.billing import Payment, PendingClaim

    email = "c21m324p08@example.com"
    u = make_user(saas_db, email)
    _plant_tombstone_on_map_extras(monkeypatch, 910008, email)
    assert handle(saas_db, "extra_purchase.created", _bmc_extra(910008, email), user=u) == ("duplicate", "pay:910008")
    saas_db.flush()  # clean flush state for the caller transaction
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.query(Payment).filter_by(provider="bmc", provider_order_id="pay:910008").count() == 0
    assert saas_db.query(Payment).count() == 0
    tomb = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id="pay:910008").one()
    assert tomb.status == "unmatched" and tomb.reason == "refunded_before_purchase"


def test_324_bmc_tombstone_landing_during_map_extras_restores_reused_pending(client, core, saas_db, bmc, monkeypatch):
    # Reused pending checkout row: the recheck must restore every mutated field, grant nothing.
    from saas.billing import ledger
    from saas.billing.bmc import handle
    from saas.models.billing import Payment, PendingClaim

    email = "c21m324reuse@example.com"
    u = make_user(saas_db, email)
    pending = Payment(user_id=u.id, provider="bmc", kind="pack", item_slug="pack-300", interval="once",
                      currency="EUR", amount_minor=111, list_amount_minor=222, credits=7,
                      provider_order_id=None, status="pending", tier="default")
    saas_db.add(pending)
    saas_db.commit()
    snapshot = (pending.provider_order_id, pending.currency, pending.amount_minor,
                pending.list_amount_minor, pending.credits, pending.status)
    _plant_tombstone_on_map_extras(monkeypatch, 910009, email)
    assert handle(saas_db, "extra_purchase.created", _bmc_extra(910009, email), user=u) == ("duplicate", "pay:910009")
    saas_db.flush()
    saas_db.expire_all()
    row = saas_db.get(Payment, pending.id)
    assert (row.provider_order_id, row.currency, row.amount_minor,
            row.list_amount_minor, row.credits, row.status) == snapshot
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.query(Payment).filter_by(provider="bmc", provider_order_id="pay:910009").count() == 0
    assert saas_db.query(PendingClaim).filter_by(provider="bmc", external_id="pay:910009").count() == 1


def test_324_bmc_tombstone_landing_during_map_extras_defer_side_still_safe(client, core, saas_db, bmc, monkeypatch):
    # P09: same sim on the unverified path still defers against the tombstone, creates nothing creditable.
    from saas.billing.bmc import claim_pending, handle
    from saas.models.billing import Payment, PendingClaim

    email = "c21m324p09@example.com"
    _plant_tombstone_on_map_extras(monkeypatch, 910010, email)
    assert handle(saas_db, "extra_purchase.created", _bmc_extra(910010, email)) == ("deferred", "no_verified_account")
    saas_db.expire_all()
    claims = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id="pay:910010").all()
    assert len(claims) == 1 and claims[0].status == "unmatched" and claims[0].reason == "refunded_before_purchase"
    assert saas_db.query(Payment).count() == 0
    u = make_user(saas_db, email)
    assert claim_pending(saas_db, u) == 0


def test_324_bmc_no_tombstone_during_map_extras_still_grants(client, core, saas_db, bmc, monkeypatch):
    from saas.billing import bmc as bmc_mod
    from saas.billing import ledger
    from saas.billing.bmc import handle
    from saas.models.billing import Payment

    email = "c21m324normal@example.com"
    u = make_user(saas_db, email)
    orig = bmc_mod.map_extras
    monkeypatch.setattr(bmc_mod, "map_extras", lambda db, data: orig(db, data))
    result, detail = handle(saas_db, "extra_purchase.created", _bmc_extra(910011, email), user=u)
    assert result == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 300
    pay = saas_db.get(Payment, detail)
    assert pay.status == "paid" and pay.provider_order_id == "pay:910011" and pay.credits == 300


# ---- #326 ------------------------------------------------------------------------------------------

def _rzp_refund(pay_id, refund_id, amount):
    return {"event": "refund.processed", "payload": {
        "refund": {"entity": {"id": refund_id, "payment_id": pay_id, "amount": amount}},
        "payment": {"entity": {"id": pay_id, "amount": amount, "amount_refunded": amount}}}}


def test_326_rzp_pack_refund_before_paid_never_grants_including_reconcile(client, core, saas_db, razorpay):
    from saas.billing import ledger, razorpay_sync
    from saas.models.billing import Payment, PendingClaim

    u = make_user(saas_db, "c23m326rp@example.com")
    pay = _buy_in(client, "c23m326rp@example.com", saas_db, kind="pack", slug="pack-60")
    event = razorpay.pay(pay.provider_order_id)
    pid = f"pay_{pay.provider_order_id}"
    refund = _rzp_refund(pid, "rfnd_326_rp", 49900)
    assert rzp_post(client, refund, event_id="evt_326_rp_r1").json()["status"] == "processed"
    saas_db.expire_all()
    # distinct idempotency key replay: deduped tombstone, never double-filed
    assert rzp_post(client, refund, event_id="evt_326_rp_r2").json()["status"] == "processed"
    saas_db.expire_all()
    claims = saas_db.query(PendingClaim).filter_by(provider="razorpay").all()
    assert len(claims) == 1 and claims[0].external_id == pid
    assert claims[0].status == "unmatched" and claims[0].reason == "refunded_before_paid"
    assert rzp_post(client, event, event_id="evt_326_rp_paid").json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Payment, pay.id).status == "pending"
    # reconcile funnels through the same paid handler, so it cannot grant either
    assert razorpay_sync.reconcile(saas_db, saas_db.get(Payment, pay.id)) == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Payment, pay.id).status == "pending"


def test_326_rzp_subscription_refund_before_first_charge_never_activates(client, core, saas_db, razorpay):
    from saas.billing import ledger
    from saas.models.billing import PendingClaim, Price, Subscription
    from saas.models.core import User

    row = saas_db.query(Price).filter_by(item_slug="starter", interval="month", currency="INR").one()
    row.provider_refs = {"razorpay_plan_id": "plan_326"}
    saas_db.commit()
    u = make_user(saas_db, "c23m326rps@example.com")
    pay = _buy_in(client, "c23m326rps@example.com", saas_db, kind="plan", slug="starter", interval="month")
    sub = saas_db.get(Subscription, pay.subscription_id)
    ext = sub.provider_subscription_id
    refund = _rzp_refund("pay_326sub", "rfnd_326_sub", 79900)
    assert rzp_post(client, refund, event_id="evt_326_rps_r1").json()["status"] == "processed"
    saas_db.expire_all()
    assert rzp_post(client, refund, event_id="evt_326_rps_r2").json()["status"] == "processed"
    saas_db.expire_all()
    claims = saas_db.query(PendingClaim).filter_by(provider="razorpay").all()
    assert len(claims) == 1 and claims[0].external_id == "pay_326sub"
    assert claims[0].status == "unmatched" and claims[0].reason == "refunded_before_paid"
    t0, month = time.time(), 30 * 86400
    charged = _sub_event("subscription.charged", ext, pay_id="pay_326sub", start=t0, end=t0 + month)
    assert rzp_post(client, charged, event_id="evt_326_rps_c1").json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Subscription, sub.id).status == "incomplete"
    assert saas_db.get(User, u.id).plan_slug == "free"


def test_326_dodo_pack_refund_before_succeeded_never_grants(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim

    dodo_map_all(saas_db)
    u = make_user(saas_db, "c23m326dodo@example.com")
    h = login(client, "c23m326dodo@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-300"}, headers=h)
    assert r.status_code == 200, r.text
    pay = saas_db.get(Payment, r.json()["payment_id"])
    pid = f"pay_{pay.provider_order_id}"
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_326",
                                                    "payment_id": pid, "amount": pay.amount_minor + 81,
                                                    "currency": "USD", "is_partial": False}}
    assert dodo_post(client, refund).json()["status"] == "processed"
    saas_db.expire_all()
    assert dodo_post(client, refund).json()["status"] == "processed"  # new msg id: no double-file
    saas_db.expire_all()
    claims = saas_db.query(PendingClaim).filter_by(provider="dodo").all()
    assert len(claims) == 1 and claims[0].external_id == pid
    assert claims[0].status == "unmatched" and claims[0].reason == "refunded_before_paid"
    ev = dodo_pay(dodo, pay.provider_order_id, amount=pay.amount_minor, tax=81)
    assert dodo_post(client, ev).json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Payment, pay.id).status == "pending"


def test_326_stripe_first_charge_refund_before_invoice_paid_never_activates(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "c23m326stripe@example.com")
    pay = stripe_buy(client, saas_db, "c23m326stripe@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_326")).json()["status"] == "processed"
    refund = {"id": "evt_326_s_r1", "type": "charge.refunded",
              "data": {"object": {"id": "ch_326", "amount": 1500, "amount_refunded": 1500,
                                  "payment_intent": "pi_326", "invoice": "in_326", "metadata": {}}}}
    assert stripe_post(client, refund).json()["status"] == "processed"
    saas_db.expire_all()
    dup = {**refund, "id": "evt_326_s_r2"}
    assert stripe_post(client, dup).json()["status"] == "processed"  # distinct event id: no double-file
    saas_db.expire_all()
    claims = saas_db.query(PendingClaim).filter_by(provider="stripe").all()
    assert len(claims) == 1 and claims[0].external_id == "in_326"
    assert claims[0].status == "unmatched" and claims[0].reason == "refunded_before_paid"
    t0, month = time.time(), 30 * 86400
    inv = stripe_invoice("in_326", "sub_326", reason="subscription_create", amount=1500,
                         start=t0, end=t0 + month, payment_intent="pi_326")
    assert stripe_post(client, inv).json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Subscription, sub.id).status == "incomplete"
    assert saas_db.get(User, u.id).plan_slug == "free"
    assert saas_db.get(Payment, pay.id).status == "pending"


def test_326_stripe_pack_refund_before_paid_without_metadata_never_grants(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim

    u = make_user(saas_db, "c23m326spack@example.com")
    pay = stripe_buy(client, saas_db, "c23m326spack@example.com", kind="pack", slug="pack-60")
    refund = {"id": "evt_326_sp_r1", "type": "charge.refunded",
              "data": {"object": {"id": "ch_326p", "amount": 900, "amount_refunded": 900,
                                  "payment_intent": "pi_326pack", "metadata": {}}}}
    assert stripe_post(client, refund).json()["status"] == "processed"
    saas_db.expire_all()
    claims = saas_db.query(PendingClaim).filter_by(provider="stripe").all()
    assert len(claims) == 1 and claims[0].external_id == "pi_326pack"
    assert claims[0].status == "unmatched" and claims[0].reason == "refunded_before_paid"
    session = {"id": f"evt_{next(_wire)}", "type": "checkout.session.completed",
               "data": {"object": {"id": pay.provider_order_id, "object": "checkout.session", "mode": "payment",
                                   "client_reference_id": pay.id, "payment_status": "paid",
                                   "amount_total": 900, "currency": "usd", "payment_intent": "pi_326pack"}}}
    assert stripe_post(client, session).json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Payment, pay.id).status == "pending"


def test_326_stripe_pack_with_metadata_payment_id_leg_unchanged(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim

    u = make_user(saas_db, "c23m326smeta@example.com")
    pay = stripe_buy(client, saas_db, "c23m326smeta@example.com", kind="pack", slug="pack-60")
    refund = {"id": "evt_326_sm_r1", "type": "charge.refunded",
              "data": {"object": {"id": "ch_326m", "amount": 900, "amount_refunded": 900,
                                  "payment_intent": "pi_326meta", "metadata": {"payment_id": pay.id}}}}
    assert stripe_post(client, refund).json()["status"] == "processed"
    saas_db.expire_all()
    # found path unchanged: reverse-on-pending, no tombstone filed
    assert saas_db.get(Payment, pay.id).status == "refunded"
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.query(PendingClaim).filter_by(provider="stripe", reason="refunded_before_paid").count() == 0
    session = {"id": f"evt_{next(_wire)}", "type": "checkout.session.completed",
               "data": {"object": {"id": pay.provider_order_id, "object": "checkout.session", "mode": "payment",
                                   "client_reference_id": pay.id, "payment_status": "paid",
                                   "amount_total": 900, "currency": "usd", "payment_intent": "pi_326meta"}}}
    assert stripe_post(client, session).json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Payment, pay.id).status == "refunded"


# ---- #327 ------------------------------------------------------------------------------------------

def _rzp_dispute(pay_id, dispute_id="disp_327", amount=49900):
    return {"event": "payment.dispute.created", "payload": {
        "dispute": {"entity": {"id": dispute_id, "payment_id": pay_id, "amount": amount}},
        "payment": {"entity": {"id": pay_id, "amount": amount}}}}


def _dodo_dispute(pid, dispute_id="dsp_327"):
    return {"type": "dispute.opened", "data": {"payload_type": "Dispute", "dispute_id": dispute_id,
                                                "payment_id": pid, "amount": "981", "currency": "USD",
                                                "dispute_status": "dispute_opened"}}


def test_327_rzp_pack_dispute_before_paid_never_grants(client, core, saas_db, razorpay):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim

    u = make_user(saas_db, "c24m327rp@example.com")
    pay = _buy_in(client, "c24m327rp@example.com", saas_db, kind="pack", slug="pack-60")
    event = razorpay.pay(pay.provider_order_id)
    pid = f"pay_{pay.provider_order_id}"
    dispute = _rzp_dispute(pid)
    assert rzp_post(client, dispute, event_id="evt_327_rp_d1").json()["status"] == "processed"
    saas_db.expire_all()
    assert rzp_post(client, dispute, event_id="evt_327_rp_d2").json()["status"] == "processed"
    saas_db.expire_all()
    claims = saas_db.query(PendingClaim).filter_by(provider="razorpay").all()
    assert len(claims) == 1 and claims[0].external_id == pid
    assert claims[0].status == "unmatched" and claims[0].reason == "disputed_before_paid"
    assert rzp_post(client, event, event_id="evt_327_rp_paid").json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Payment, pay.id).status == "pending"


def test_327_rzp_subscription_dispute_before_first_charge_never_activates(client, core, saas_db, razorpay):
    from saas.billing import ledger
    from saas.models.billing import PendingClaim, Price, Subscription
    from saas.models.core import User

    row = saas_db.query(Price).filter_by(item_slug="starter", interval="month", currency="INR").one()
    row.provider_refs = {"razorpay_plan_id": "plan_327"}
    saas_db.commit()
    u = make_user(saas_db, "c24m327rps@example.com")
    pay = _buy_in(client, "c24m327rps@example.com", saas_db, kind="plan", slug="starter", interval="month")
    sub = saas_db.get(Subscription, pay.subscription_id)
    ext = sub.provider_subscription_id
    dispute = _rzp_dispute("pay_327sub", amount=79900)
    assert rzp_post(client, dispute, event_id="evt_327_rps_d1").json()["status"] == "processed"
    saas_db.expire_all()
    assert rzp_post(client, dispute, event_id="evt_327_rps_d2").json()["status"] == "processed"
    saas_db.expire_all()
    claims = saas_db.query(PendingClaim).filter_by(provider="razorpay").all()
    assert len(claims) == 1 and claims[0].external_id == "pay_327sub"
    assert claims[0].status == "unmatched" and claims[0].reason == "disputed_before_paid"
    t0, month = time.time(), 30 * 86400
    charged = _sub_event("subscription.charged", ext, pay_id="pay_327sub", start=t0, end=t0 + month)
    assert rzp_post(client, charged, event_id="evt_327_rps_c1").json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Subscription, sub.id).status == "incomplete"
    assert saas_db.get(User, u.id).plan_slug == "free"


def test_327_dodo_pack_dispute_before_succeeded_never_grants(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim

    dodo_map_all(saas_db)
    u = make_user(saas_db, "c24m327dodo@example.com")
    h = login(client, "c24m327dodo@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-300"}, headers=h)
    assert r.status_code == 200, r.text
    pay = saas_db.get(Payment, r.json()["payment_id"])
    pid = f"pay_{pay.provider_order_id}"
    dispute = _dodo_dispute(pid)
    assert dodo_post(client, dispute).json()["status"] == "processed"
    saas_db.expire_all()
    assert dodo_post(client, dispute).json()["status"] == "processed"  # new msg id: no double-file
    saas_db.expire_all()
    claims = saas_db.query(PendingClaim).filter_by(provider="dodo").all()
    assert len(claims) == 1 and claims[0].external_id == pid
    assert claims[0].status == "unmatched" and claims[0].reason == "disputed_before_paid"
    ev = dodo_pay(dodo, pay.provider_order_id, amount=pay.amount_minor, tax=81)
    assert dodo_post(client, ev).json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Payment, pay.id).status == "pending"


def test_327_dodo_subscription_dispute_before_first_charge_never_activates(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import PendingClaim, Subscription
    from saas.models.core import User

    dodo_map_all(saas_db)
    u = make_user(saas_db, "c24m327dodos@example.com")
    h = login(client, "c24m327dodos@example.com")
    r = client.post("/api/billing/checkout",
                    json={"kind": "plan", "slug": "starter", "interval": "month"}, headers=h)
    assert r.status_code == 200, r.text
    from saas.models.billing import Payment
    pay = saas_db.get(Payment, r.json()["payment_id"])
    sub = saas_db.get(Subscription, pay.subscription_id)
    pid = f"pay_{pay.provider_order_id}"
    dispute = _dodo_dispute(pid)
    assert dodo_post(client, dispute).json()["status"] == "processed"
    saas_db.expire_all()
    claims = saas_db.query(PendingClaim).filter_by(provider="dodo").all()
    assert len(claims) == 1 and claims[0].external_id == pid
    assert claims[0].status == "unmatched" and claims[0].reason == "disputed_before_paid"
    t0 = time.time()
    ev = dodo_pay(dodo, pay.provider_order_id, amount=pay.amount_minor, tax=81,
                  sub_ext="sub_327", charge_type="new", start=t0)
    assert dodo_post(client, ev).json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Subscription, sub.id).status == "incomplete"
    assert saas_db.get(User, u.id).plan_slug == "free"


def test_327_stripe_first_charge_dispute_before_invoice_paid_never_activates(client, core, saas_db, stripe, monkeypatch):
    from saas.billing import ledger, providers
    from saas.models.billing import Payment, PendingClaim, Subscription
    from saas.models.core import User

    monkeypatch.setattr(providers.StripeProvider, "fetch_charge",
                        lambda self, cid: {"id": cid, "payment_intent": "pi_327", "invoice": "in_327",
                                           "metadata": {}})
    u = make_user(saas_db, "c24m327stripe@example.com")
    pay = stripe_buy(client, saas_db, "c24m327stripe@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_327")).json()["status"] == "processed"
    dispute = {"id": "evt_327_s_d1", "type": "charge.dispute.created",
               "data": {"object": {"id": "dp_327", "charge": "ch_327",
                                   "payment_intent": "pi_327", "amount": 1500}}}
    assert stripe_post(client, dispute).json()["status"] == "processed"
    saas_db.expire_all()
    dup = {**dispute, "id": "evt_327_s_d2"}
    assert stripe_post(client, dup).json()["status"] == "processed"  # distinct event id: no double-file
    saas_db.expire_all()
    claims = saas_db.query(PendingClaim).filter_by(provider="stripe").all()
    assert len(claims) == 1 and claims[0].external_id == "in_327"
    assert claims[0].status == "unmatched" and claims[0].reason == "disputed_before_paid"
    t0, month = time.time(), 30 * 86400
    inv = stripe_invoice("in_327", "sub_327", reason="subscription_create", amount=1500,
                         start=t0, end=t0 + month, payment_intent="pi_327")
    assert stripe_post(client, inv).json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Subscription, sub.id).status == "incomplete"
    assert saas_db.get(User, u.id).plan_slug == "free"
    assert saas_db.get(Payment, pay.id).status == "pending"


def test_327_stripe_first_charge_dispute_fetch_fails_pi_tombstone_blocks_invoice(client, core, saas_db, stripe, monkeypatch):
    # Reviewer leg: fetch_charge returns None (transient Stripe failure), so the dispute tombstone
    # can only land under the PaymentIntent; invoice.paid checks the invoice id, so the pi tombstone
    # must still block activation when the invoice arrives carrying that pi.
    from saas.billing import ledger, providers
    from saas.models.billing import Payment, PendingClaim, Subscription
    from saas.models.core import User

    monkeypatch.setattr(providers.StripeProvider, "fetch_charge", lambda self, cid: None)
    u = make_user(saas_db, "c24m327sfail@example.com")
    pay = stripe_buy(client, saas_db, "c24m327sfail@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_327f")).json()["status"] == "processed"
    dispute = {"id": "evt_327_sf_d1", "type": "charge.dispute.created",
               "data": {"object": {"id": "dp_327f", "charge": "ch_327f",
                                   "payment_intent": "pi_327f", "amount": 1500}}}
    assert stripe_post(client, dispute).json()["status"] == "processed"
    saas_db.expire_all()
    claims = saas_db.query(PendingClaim).filter_by(provider="stripe").all()
    assert len(claims) == 1 and claims[0].external_id == "pi_327f"
    assert claims[0].status == "unmatched" and claims[0].reason == "disputed_before_paid"
    t0, month = time.time(), 30 * 86400
    inv = stripe_invoice("in_327f", "sub_327f", reason="subscription_create", amount=1500,
                         start=t0, end=t0 + month, payment_intent="pi_327f")
    assert stripe_post(client, inv).json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Subscription, sub.id).status == "incomplete"
    assert saas_db.get(User, u.id).plan_slug == "free"
    assert saas_db.get(Payment, pay.id).status == "pending"


def test_327_stripe_pack_fetch_metadata_dispute_leg_unchanged(client, core, saas_db, stripe, monkeypatch):
    from saas.billing import ledger, providers
    from saas.models.billing import Payment, PendingClaim

    u = make_user(saas_db, "c24m327smeta@example.com")
    pay = stripe_buy(client, saas_db, "c24m327smeta@example.com", kind="pack", slug="pack-60")
    monkeypatch.setattr(providers.StripeProvider, "fetch_charge",
                        lambda self, cid, pid=pay.id: {"id": cid, "payment_intent": "pi_327meta",
                                                       "metadata": {"payment_id": pid}})
    dispute = {"id": "evt_327_sm_d1", "type": "charge.dispute.created",
               "data": {"object": {"id": "dp_327m", "charge": "ch_327m",
                                   "payment_intent": "pi_327meta", "amount": 900}}}
    assert stripe_post(client, dispute).json()["status"] == "processed"
    saas_db.expire_all()
    # found path unchanged: reverse-on-pending -> disputed, no tombstone filed
    assert saas_db.get(Payment, pay.id).status == "disputed"
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.query(PendingClaim).filter_by(provider="stripe").count() == 0
    session = {"id": f"evt_{next(_wire)}", "type": "checkout.session.completed",
               "data": {"object": {"id": pay.provider_order_id, "object": "checkout.session", "mode": "payment",
                                   "client_reference_id": pay.id, "payment_status": "paid",
                                   "amount_total": 900, "currency": "usd", "payment_intent": "pi_327meta"}}}
    assert stripe_post(client, session).json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Payment, pay.id).status == "disputed"

