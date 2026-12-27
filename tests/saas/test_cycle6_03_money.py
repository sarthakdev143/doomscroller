"""Cycle-6 money regressions: #223-#227 (C6-M1, C6-M2, C6-L1, C6-L2).

* #223 stale Stripe invoices record money without migrating the plan or trimming credits
* #224 Dodo/Razorpay lifecycle ordering by signed event timestamp (stale cancels/charges)
* #225 terminal-rejected captured subscription payments leave an operator PendingClaim + high event
* #226 stacked passes each deliver their credits (prepaid pass grants are not rollover-trimmed)
* #227 duplicate refund events drop a stacked pass slice once
"""
from __future__ import annotations

import time
from datetime import timedelta

from core_fixtures import core, login, make_user  # noqa: F401
from test_billing_payments import RZP_SECRET, _buy_in, _sub_event, razorpay, rzp_post  # noqa: F401
from test_cycle5_03_money import (  # noqa: F401
    _iso,
    dodo,
    dodo_map_all,
    dodo_pay,
    dodo_post,
    stripe,
    stripe_buy,
    stripe_invoice,
    stripe_post,
    stripe_session,
)


def _dodo_renewed(sub_ext, pay_id, *, amount, start, end, timestamp):
    return {"type": "subscription.renewed", "timestamp": _iso(timestamp), "data": {
        "payload_type": "Subscription", "subscription_id": sub_ext, "payment_id": pay_id, "status": "active",
        "recurring_pre_tax_amount": amount, "currency": "USD", "previous_billing_date": _iso(start),
        "next_billing_date": _iso(end)}}


def _dodo_ended(sub_ext, status, *, timestamp):
    return {"type": "subscription.cancelled", "timestamp": _iso(timestamp), "data": {
        "payload_type": "Subscription", "subscription_id": sub_ext, "status": status}}


def _dodo_buy(client, saas_db, dodo, email, slug="starter"):
    from saas.models.billing import Payment

    h = login(client, email)
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": slug, "interval": "month"}, headers=h)
    assert r.status_code == 200, r.text
    return saas_db.get(Payment, r.json()["payment_id"])


# ---- #223 ------------------------------------------------------------------------------------------

def test_223_stripe_stale_update_records_money_without_migrating_or_trimming(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "p1a@example.com")
    pay = stripe_buy(client, saas_db, "p1a@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_p1a")).json()["status"] == "processed"
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    assert stripe_post(client, stripe_invoice(
        "in_p1a_1", "sub_p1a", reason="subscription_create", amount=1500, start=t0, end=t0 + month,
        created=base)).json()["status"] == "processed"
    studio = stripe_invoice("in_p1a_studio", "sub_p1a", reason="subscription_update", amount=4000, unit=9900,
                            start=t0 + month, end=t0 + 2 * month, created=base + 200)
    assert stripe_post(client, studio).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("studio", 1500, 9900)
    assert ledger.balance(saas_db, u.id) == 1650
    # A delayed older Starter->Pro switch records its payment but must not move the live Studio sub.
    pro = stripe_invoice("in_p1a_pro", "sub_p1a", reason="subscription_update", amount=1800, unit=3900,
                         start=t0 + month, end=t0 + 2 * month, created=base + 100)
    assert stripe_post(client, pro).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("studio", 1500, 9900)
    assert saas_db.get(User, u.id).plan_slug == "studio"
    assert ledger.balance(saas_db, u.id) == 1650
    paid = saas_db.query(Payment).filter_by(provider_order_id="in_p1a_pro").one()
    assert (paid.status, paid.amount_minor, paid.list_amount_minor) == ("paid", 1800, 3900)


def test_223_stripe_stale_cycle_records_money_without_downgrading(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "p1b@example.com")
    pay = stripe_buy(client, saas_db, "p1b@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_p1b")).json()["status"] == "processed"
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    assert stripe_post(client, stripe_invoice(
        "in_p1b_1", "sub_p1b", reason="subscription_create", amount=1500, start=t0, end=t0 + month,
        created=base)).json()["status"] == "processed"
    pro = stripe_invoice("in_p1b_pro", "sub_p1b", reason="subscription_update", amount=1800, unit=3900,
                         start=t0 + month, end=t0 + 2 * month, created=base + 200)
    assert stripe_post(client, pro).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)
    assert ledger.balance(saas_db, u.id) == 650
    stale_cycle = stripe_invoice("in_p1b_old", "sub_p1b", reason="subscription_cycle", amount=1500, unit=1500,
                                 start=t0 + month, end=t0 + 2 * month, created=base + 100)
    assert stripe_post(client, stale_cycle).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)
    assert saas_db.get(User, u.id).plan_slug == "pro"
    assert ledger.balance(saas_db, u.id) == 650
    paid = saas_db.query(Payment).filter_by(provider_order_id="in_p1b_old").one()
    assert (paid.status, paid.amount_minor, paid.list_amount_minor) == ("paid", 1500, 1500)


# ---- #224 + #225 -----------------------------------------------------------------------------------

def test_224_dodo_stale_cancel_after_renewal_is_ignored(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Subscription
    from saas.models.core import User

    dodo_map_all(saas_db)
    u = make_user(saas_db, "p2a@example.com")
    pay = _dodo_buy(client, saas_db, dodo, "p2a@example.com")
    t0, month = time.time(), 30 * 86400
    assert dodo_post(client, dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=150, sub_ext="sub_p2a",
                                      charge_type="new", start=t0)).json()["status"] == "processed"
    renewed_at = int(time.time())
    r = dodo_post(client, _dodo_renewed("sub_p2a", "pay_p2a_r2", amount=1500, start=t0 + month,
                                        end=t0 + 2 * month, timestamp=renewed_at))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    end_before = sub.current_period_end
    assert ledger.balance(saas_db, u.id) == 300
    stale_cancel = _dodo_ended("sub_p2a", "cancelled", timestamp=renewed_at - 60)
    assert dodo_post(client, stale_cancel).json()["status"] == "ignored"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and not sub.cancel_at_period_end and sub.canceled_at is None
    assert sid_u_plan(saas_db, u) == "starter"
    assert ledger.balance(saas_db, u.id) == 300
    assert abs((sub.current_period_end - end_before).total_seconds()) < 1


def sid_u_plan(saas_db, u):
    from saas.models.core import User

    return saas_db.get(User, u.id).plan_slug


def test_224_dodo_stale_renewal_after_cancel_claims_captured_money(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim, Subscription
    from saas.models.core import User
    from saas.models.security import SecurityEvent

    dodo_map_all(saas_db)
    u = make_user(saas_db, "p2b@example.com")
    pay = _dodo_buy(client, saas_db, dodo, "p2b@example.com")
    t0, month = time.time(), 30 * 86400
    assert dodo_post(client, dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=150, sub_ext="sub_p2b",
                                      charge_type="new", start=t0)).json()["status"] == "processed"
    cancel_at = int(time.time())
    assert dodo_post(client, _dodo_ended("sub_p2b", "cancelled", timestamp=cancel_at)).json()["status"] == "processed"
    saas_db.expire_all()
    assert saas_db.get(Subscription, pay.subscription_id).status == "canceled"
    assert ledger.balance(saas_db, u.id) == 150
    late = _dodo_renewed("sub_p2b", "pay_p2b_r2", amount=1500, start=t0 + month, end=t0 + 2 * month,
                         timestamp=cancel_at - 60)
    r = dodo_post(client, late)
    assert r.json()["status"] == "rejected", r.text
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.query(Payment).filter_by(provider_payment_id="pay_p2b_r2").count() == 0
    claim = saas_db.query(PendingClaim).filter_by(provider="dodo").one()
    assert claim.external_id == "subterm:pay_p2b_r2" and claim.reason == "terminal_subscription"
    assert claim.status == "unmatched" and claim.payload["amount_minor"] == 1500
    assert saas_db.query(SecurityEvent).filter_by(kind="payment_rejected_terminal_subscription").count() == 1
    # A redelivery of the same captured charge (new webhook id) files no second claim or event.
    assert dodo_post(client, late, msg_id="msg_p2b_again").json()["status"] == "rejected"
    saas_db.expire_all()
    assert saas_db.query(PendingClaim).filter_by(provider="dodo").count() == 1
    assert saas_db.query(SecurityEvent).filter_by(kind="payment_rejected_terminal_subscription").count() == 1
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.get(Subscription, pay.subscription_id).status == "canceled"
    assert saas_db.get(User, u.id).plan_slug == "free"


def test_224_razorpay_stale_cancel_ignored_and_stale_charge_keeps_lifecycle(client, core, saas_db, razorpay):
    from saas.billing import ledger
    from saas.models.billing import Payment, Price, Subscription
    from saas.models.core import User

    row = saas_db.query(Price).filter_by(item_slug="starter", interval="month", currency="INR").one()
    row.provider_refs = {"razorpay_plan_id": "plan_P6"}
    saas_db.commit()
    u = make_user(saas_db, "p6@example.com")
    pay = _buy_in(client, "p6@example.com", saas_db, kind="plan", slug="starter", interval="month")
    sub = saas_db.get(Subscription, pay.subscription_id)
    ext = sub.provider_subscription_id
    t0, month = int(time.time()), 30 * 86400
    e1 = _sub_event("subscription.charged", ext, pay_id="pay_p6_1", start=t0, end=t0 + month)
    e1["created_at"] = t0
    e2 = _sub_event("subscription.charged", ext, pay_id="pay_p6_2", start=t0 + month, end=t0 + 2 * month)
    e2["created_at"] = t0 + month
    assert rzp_post(client, e1, event_id="evt_p6_1").json()["status"] == "processed"
    assert rzp_post(client, e2, event_id="evt_p6_2").json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 300
    cancel = _sub_event("subscription.cancelled", ext)
    cancel["created_at"] = t0 + month - 60
    assert rzp_post(client, cancel, event_id="evt_p6_c").json()["status"] == "ignored"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and saas_db.get(User, u.id).plan_slug == "starter"
    assert ledger.balance(saas_db, u.id) == 300
    end_before = sub.current_period_end
    # A delayed older paid charge still records its money but does not rewind the newer paid period.
    old_charge = _sub_event("subscription.charged", ext, pay_id="pay_p6_3", start=t0, end=t0 + month)
    old_charge["created_at"] = t0 + month - 30
    assert rzp_post(client, old_charge, event_id="evt_p6_3").json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and abs((sub.current_period_end - end_before).total_seconds()) < 1
    assert ledger.balance(saas_db, u.id) == 300
    assert saas_db.query(Payment).filter_by(provider_payment_id="pay_p6_3", status="paid").count() == 1


def test_225_terminal_rejects_claim_for_stripe(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import PendingClaim, Subscription
    from saas.models.security import SecurityEvent

    # Stripe: a late invoice after the subscription was deleted.
    u = make_user(saas_db, "p225s@example.com")
    pay = stripe_buy(client, saas_db, "p225s@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_225s")).json()["status"] == "processed"
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    assert stripe_post(client, stripe_invoice(
        "in_225s_1", "sub_225s", reason="subscription_create", amount=1500, start=t0, end=t0 + month,
        created=base)).json()["status"] == "processed"
    deleted = {"id": "evt_225s_del", "type": "customer.subscription.deleted", "created": base + 10,
               "data": {"object": {"id": "sub_225s"}}}
    assert stripe_post(client, deleted).json()["status"] == "processed"
    late = stripe_invoice("in_225s_late", "sub_225s", reason="subscription_cycle", amount=1500,
                          start=t0 + month, end=t0 + 2 * month, created=base + 20)
    assert stripe_post(client, late).json()["status"] == "rejected"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    claim = saas_db.query(PendingClaim).filter_by(provider="stripe", external_id="subterm:in_225s_late").one()
    assert claim.reason == "terminal_subscription" and claim.status == "unmatched"
    assert saas_db.query(SecurityEvent).filter_by(kind="payment_rejected_terminal_subscription").count() == 1
    late2 = {**late, "id": "evt_225s_late_again"}
    assert stripe_post(client, late2).json()["status"] == "rejected"
    assert saas_db.query(PendingClaim).filter_by(provider="stripe").count() == 1
    assert saas_db.query(SecurityEvent).filter_by(kind="payment_rejected_terminal_subscription").count() == 1


def test_225_terminal_rejects_claim_for_razorpay(client, core, saas_db, razorpay):
    from saas.billing import ledger
    from saas.models.billing import PendingClaim, Price, Subscription
    from saas.models.security import SecurityEvent

    # Razorpay: a late charge after a newer cancel files its claim too.
    row = saas_db.query(Price).filter_by(item_slug="starter", interval="month", currency="INR").one()
    row.provider_refs = {"razorpay_plan_id": "plan_225"}
    saas_db.commit()
    u2 = make_user(saas_db, "p225r@example.com")
    pay2 = _buy_in(client, "p225r@example.com", saas_db, kind="plan", slug="starter", interval="month")
    sub2 = saas_db.get(Subscription, pay2.subscription_id)
    ext = sub2.provider_subscription_id
    t0, month = int(time.time()), 30 * 86400
    c1 = _sub_event("subscription.charged", ext, pay_id="pay_225r1", start=t0, end=t0 + month)
    c1["created_at"] = t0
    assert rzp_post(client, c1, event_id="evt_225r1").json()["status"] == "processed"
    cancel = _sub_event("subscription.cancelled", ext)
    cancel["created_at"] = t0 + 100
    assert rzp_post(client, cancel, event_id="evt_225r_c").json()["status"] == "processed"
    late_r = _sub_event("subscription.charged", ext, pay_id="pay_225r_late", start=t0 + month, end=t0 + 2 * month)
    late_r["created_at"] = t0 + 200
    assert rzp_post(client, late_r, event_id="evt_225r2").json()["status"] == "rejected"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u2.id) == 150
    claim_r = saas_db.query(PendingClaim).filter_by(provider="razorpay",
                                                     external_id="subterm:pay_225r_late").one()
    assert claim_r.reason == "terminal_subscription" and claim_r.status == "unmatched"
    assert saas_db.query(SecurityEvent).filter_by(kind="payment_rejected_terminal_subscription").count() == 1


# ---- #226 ------------------------------------------------------------------------------------------

def test_226_stacked_passes_each_deliver_their_credits(client, core, saas_db, dodo, monkeypatch):
    from saas.billing import ledger
    from saas.models.billing import Subscription
    from saas.models.core import User

    monkeypatch.setattr(core, "plan_billing", "pass")
    dodo_map_all(saas_db)
    u = make_user(saas_db, "p3b@example.com")
    h = login(client, "p3b@example.com")
    from saas.models.billing import Payment

    observed = []
    for n in range(1, 5):
        r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"},
                        headers=h)
        assert r.status_code == 200, r.text
        pay = saas_db.get(Payment, r.json()["payment_id"])
        assert dodo_post(client, dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=150)).json()["status"] \
            == "processed"
        saas_db.expire_all()
        sub = saas_db.get(Subscription, pay.subscription_id)
        days = round((sub.current_period_end - sub.current_period_start).total_seconds() / 86400)
        observed.append((days, ledger.balance(saas_db, u.id)))
    assert observed == [(30, 150), (60, 300), (90, 450), (120, 600)]
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.status == "active" and sub.manual_renewal and sub.cancel_at_period_end
    assert saas_db.get(User, u.id).plan_slug == "starter"


# ---- #227 ------------------------------------------------------------------------------------------

def test_227_razorpay_duplicate_refund_events_drop_one_pass_only(client, core, saas_db, razorpay, monkeypatch):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    monkeypatch.setattr(core, "plan_billing", "pass")
    u = make_user(saas_db, "p5b@example.com")
    h = login(client, "p5b@example.com")
    pays = []
    for n in range(2):
        r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"},
                        headers={**h, "CF-IPCountry": "IN"})
        assert r.status_code == 200, r.text
        pay = saas_db.get(Payment, r.json()["payment_id"])
        assert rzp_post(client, razorpay.pay(pay.provider_order_id), event_id=f"evt_p5b_pay_{n}").json()["status"] \
            == "processed"
        pays.append(pay)
    saas_db.expire_all()
    p1, p2 = (saas_db.get(Payment, p.id) for p in pays)
    sub = saas_db.get(Subscription, p1.subscription_id)
    assert sub.status == "active" and sub.manual_renewal
    assert ledger.balance(saas_db, u.id) == 300
    pid = p2.provider_payment_id
    refund = {"event": "payment.refunded", "payload": {
        "refund": {"entity": {"id": "rfnd_p5b_1", "payment_id": pid, "amount": 79900}},
        "payment": {"entity": {"id": pid, "amount": 79900, "amount_refunded": 79900}}}}
    assert rzp_post(client, refund, event_id="evt_p5b_r1").json()["status"] == "processed"
    saas_db.expire_all()
    p2 = saas_db.get(Payment, p2.id)
    sub = saas_db.get(Subscription, sub.id)
    assert p2.status == "refunded" and ledger.balance(saas_db, u.id) == 150
    assert sub.status == "active" and sub.cancel_at_period_end is True
    end_after = sub.current_period_end
    assert timedelta(days=29, hours=23) < end_after - sub.current_period_start <= timedelta(days=30)
    # The same physical refund arrives under the other Razorpay event name (and a new event id).
    dup = {**refund, "event": "refund.processed"}
    r = rzp_post(client, dup, event_id="evt_p5b_r2")
    assert r.json()["status"] == "duplicate", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and sub.current_period_end == end_after
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.get(User, u.id).plan_slug == "starter"


def test_227_stripe_duplicate_charge_refund_is_noop(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment
    from saas.models.core import User

    u = make_user(saas_db, "p227s@example.com")
    h = login(client, "p227s@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-60"}, headers=h)
    assert r.status_code == 200, r.text
    pay = saas_db.get(Payment, r.json()["payment_id"])
    session = {"id": "evt_227s_buy", "type": "checkout.session.completed",
               "data": {"object": {"id": pay.provider_order_id, "object": "checkout.session", "mode": "payment",
                                   "client_reference_id": pay.id, "payment_status": "paid", "amount_total": 900,
                                   "currency": "usd", "payment_intent": "pi_227s"}}}
    assert stripe_post(client, session).json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 60
    refund = {"id": "evt_227s_r1", "type": "charge.refunded",
              "data": {"object": {"id": "ch_227s", "amount": 900, "amount_refunded": 900,
                                  "payment_intent": "pi_227s", "metadata": {}}}}
    assert stripe_post(client, refund).json()["status"] == "processed"
    saas_db.expire_all()
    assert saas_db.get(Payment, pay.id).status == "refunded" and ledger.balance(saas_db, u.id) == 0
    dup = {**refund, "id": "evt_227s_r2"}
    r = stripe_post(client, dup)
    assert r.json()["status"] == "duplicate", r.text
    saas_db.expire_all()
    assert saas_db.get(Payment, pay.id).status == "refunded" and ledger.balance(saas_db, u.id) == 0
