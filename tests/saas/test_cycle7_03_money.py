"""Cycle-7 money regressions: #231-#234 (C7-H1, C7-H2, C7-M1, C7-L1).

* #231 Stripe subscription.updated stamps only a snapshot watermark; a later-delivered paid renewal/switch
  invoice still grants credits/period/migrates
* #232 Dodo payment.succeeded is ordered by envelope timestamp (watermark stamped, stale cancel ignored;
  stale plan_change records money only without downgrading/trimming)
* #233 parseable epoch timestamps + missing-timestamp lifecycle snapshots ignored once ordering exists
* #234 already-recorded payment redelivery on a terminal subscription is a duplicate, not a claim
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from core_fixtures import core, make_user  # noqa: F401
from test_billing_payments import _buy_in, _sub_event, razorpay, rzp_post  # noqa: F401
from test_cycle5_03_money import _iso, dodo, dodo_map_all, dodo_pay, dodo_post, stripe, stripe_buy, \
    stripe_invoice, stripe_post, stripe_session  # noqa: F401
from test_cycle6_03_money import _dodo_buy, _dodo_ended, _dodo_renewed  # noqa: F401


def _dodo_paid_event(sub_ext, pay_id, *, total, tax, charge_type, start, end, timestamp):
    data = {"payload_type": "Payment", "status": "succeeded", "payment_id": pay_id,
            "total_amount": total, "tax": tax, "currency": "USD", "subscription_id": sub_ext,
            "charge_type": charge_type,
            "service_periods": [{"subscription_id": sub_ext, "starts_at": _iso(start), "ends_at": _iso(end)}]}
    ev = {"business_id": "bus_1", "type": "payment.succeeded", "data": data}
    if timestamp is not None:
        ev["timestamp"] = _iso(timestamp) if isinstance(timestamp, (int, float)) else timestamp
    return ev


# ---- #231 ------------------------------------------------------------------------------------------

def test_231_stripe_updated_does_not_make_later_renewal_invoice_stale(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    u = make_user(saas_db, "c7p1a@example.com")
    pay = stripe_buy(client, saas_db, "c7p1a@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_c7p1a")).json()["status"] == "processed"
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    assert stripe_post(client, stripe_invoice(
        "in_c7p1a_1", "sub_c7p1a", reason="subscription_create", amount=1500, start=t0, end=t0 + month,
        created=base)).json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 150
    updated = {"id": "evt_c7p1a_upd", "type": "customer.subscription.updated", "created": base + month + 5,
               "data": {"object": {"id": "sub_c7p1a", "status": "active", "cancel_at_period_end": False}}}
    assert stripe_post(client, updated).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.last_event_at == datetime.fromtimestamp(base, tz=timezone.utc)
    renewal = stripe_invoice("in_c7p1a_2", "sub_c7p1a", reason="subscription_cycle", amount=1500,
                             start=t0 + month, end=t0 + 2 * month, created=base + month)
    r = stripe_post(client, renewal)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert ledger.balance(saas_db, u.id) == 300
    assert abs(sub.current_period_end.timestamp() - int(t0 + 2 * month)) < 2
    paid = saas_db.query(Payment).filter_by(provider_order_id="in_c7p1a_2").one()
    assert paid.status == "paid" and paid.credits == 150


def test_231_stripe_updated_does_not_stop_later_prorated_switch_migration(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "c7p1b@example.com")
    pay = stripe_buy(client, saas_db, "c7p1b@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_c7p1b")).json()["status"] == "processed"
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    assert stripe_post(client, stripe_invoice(
        "in_c7p1b_1", "sub_c7p1b", reason="subscription_create", amount=1500, start=t0, end=t0 + month,
        created=base)).json()["status"] == "processed"
    updated = {"id": "evt_c7p1b_upd", "type": "customer.subscription.updated", "created": base + 205,
               "data": {"object": {"id": "sub_c7p1b", "status": "active", "cancel_at_period_end": False}}}
    assert stripe_post(client, updated).json()["status"] == "processed"
    switch = stripe_invoice("in_c7p1b_up", "sub_c7p1b", reason="subscription_update", amount=1800, unit=3900,
                            start=t0 + month, end=t0 + 2 * month, created=base + 200)
    r = stripe_post(client, switch)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)
    assert saas_db.get(User, u.id).plan_slug == "pro"
    assert ledger.balance(saas_db, u.id) == 650
    paid = saas_db.query(Payment).filter_by(provider_order_id="in_c7p1b_up").one()
    assert (paid.status, paid.amount_minor, paid.list_amount_minor) == ("paid", 1800, 3900)


# ---- #232 ------------------------------------------------------------------------------------------

def test_232_dodo_first_payment_stamps_watermark_and_stale_cancel_ignored(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Subscription
    from saas.models.core import User

    dodo_map_all(saas_db)
    u = make_user(saas_db, "c7p2g@example.com")
    pay = _dodo_buy(client, saas_db, dodo, "c7p2g@example.com")
    t0 = time.time()
    first = dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=150, sub_ext="sub_c7p2g",
                     charge_type="new", start=t0)
    assert dodo_post(client, first).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.last_event_at is not None and ledger.balance(saas_db, u.id) == 150
    stale = _dodo_ended("sub_c7p2g", "cancelled", timestamp=t0 - 600)
    assert dodo_post(client, stale).json()["status"] == "ignored"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and sub.canceled_at is None
    assert saas_db.get(User, u.id).plan_slug == "starter"
    assert ledger.balance(saas_db, u.id) == 150


def test_232_dodo_renewal_payment_succeeded_stamps_and_stale_cancel_ignored(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Subscription
    from saas.models.core import User

    dodo_map_all(saas_db)
    u = make_user(saas_db, "c7p2a@example.com")
    pay = _dodo_buy(client, saas_db, dodo, "c7p2a@example.com")
    t0, month = time.time(), 30 * 86400
    first = dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=150, sub_ext="sub_c7p2a",
                     charge_type="new", start=t0)
    assert dodo_post(client, first).json()["status"] == "processed"
    t1 = time.time() + 5
    renewal = _dodo_paid_event("sub_c7p2a", "pay_c7p2a_r2", total=1650, tax=150, charge_type="renewal",
                               start=t1, end=t1 + month, timestamp=t1)
    assert dodo_post(client, renewal).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    end_after = sub.current_period_end
    assert ledger.balance(saas_db, u.id) == 300
    assert abs(end_after.timestamp() - int(t1 + month)) < 2
    stale = _dodo_ended("sub_c7p2a", "cancelled", timestamp=int(t1) - 60)
    assert dodo_post(client, stale).json()["status"] == "ignored"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and sub.canceled_at is None
    assert abs((sub.current_period_end - end_after).total_seconds()) < 1
    assert saas_db.get(User, u.id).plan_slug == "starter"
    assert ledger.balance(saas_db, u.id) == 300


def test_232_dodo_stale_plan_change_records_money_only_no_downgrade_or_trim(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    dodo_map_all(saas_db)
    u = make_user(saas_db, "c7p2d@example.com")
    pay = _dodo_buy(client, saas_db, dodo, "c7p2d@example.com")
    t0, month = time.time(), 30 * 86400
    first = dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=150, sub_ext="sub_c7p2d",
                     charge_type="new", start=t0)
    assert dodo_post(client, first).json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 150
    studio = _dodo_paid_event("sub_c7p2d", "pay_c7p2d_studio", total=10450, tax=550,
                              charge_type="plan_change", start=t0 + month, end=t0 + 2 * month,
                              timestamp=int(t0) + 200)
    assert dodo_post(client, studio).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("studio", 1500, 9900)
    assert saas_db.get(User, u.id).plan_slug == "studio"
    assert ledger.balance(saas_db, u.id) == 1650
    pro = _dodo_paid_event("sub_c7p2d", "pay_c7p2d_pro", total=4150, tax=250,
                           charge_type="plan_change", start=t0 + month, end=t0 + 2 * month,
                           timestamp=int(t0) + 100)
    r = dodo_post(client, pro)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("studio", 1500, 9900)
    assert saas_db.get(User, u.id).plan_slug == "studio"
    assert ledger.balance(saas_db, u.id) == 1650
    paid = saas_db.query(Payment).filter_by(provider_order_id="pay_c7p2d_pro").one()
    assert (paid.status, paid.amount_minor, paid.credits) == ("paid", 3900, 0)


# ---- #231/#232/#224 newer snapshots survive delayed older paid events -----------------------------

def test_231_stripe_delayed_older_renewal_keeps_newer_cancel_snapshot(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    u = make_user(saas_db, "c7ordstripe@example.com")
    pay = stripe_buy(client, saas_db, "c7ordstripe@example.com")
    assert stripe_post(client, stripe_session(pay, sub="sub_c7ord_s")).json()["status"] == "processed"
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    assert stripe_post(client, stripe_invoice(
        "in_c7ord_s1", "sub_c7ord_s", reason="subscription_create", amount=1500, start=t0, end=t0 + month,
        created=base)).json()["status"] == "processed"
    cancel = {"id": "evt_c7ord_sc", "type": "customer.subscription.updated", "created": base + 20,
              "data": {"object": {"id": "sub_c7ord_s", "status": "active", "cancel_at_period_end": True}}}
    assert stripe_post(client, cancel).json()["status"] == "processed"
    renewal = stripe_invoice("in_c7ord_s2", "sub_c7ord_s", reason="subscription_cycle", amount=1500,
                             start=t0 + month, end=t0 + 2 * month, created=base + 10)
    r = stripe_post(client, renewal)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.status == "active" and sub.cancel_at_period_end is True
    assert abs(sub.current_period_end.timestamp() - int(t0 + 2 * month)) < 2
    assert ledger.balance(saas_db, u.id) == 300
    paid = saas_db.query(Payment).filter_by(provider_order_id="in_c7ord_s2").one()
    assert paid.status == "paid" and paid.credits == 150


def test_232_dodo_delayed_older_renewal_keeps_newer_cancel_snapshot(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    dodo_map_all(saas_db)
    u = make_user(saas_db, "c7orddodo@example.com")
    pay = _dodo_buy(client, saas_db, dodo, "c7orddodo@example.com")
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    first = dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=150, sub_ext="sub_c7ord_d",
                     charge_type="new", start=t0)
    first["timestamp"] = _iso(base)
    assert dodo_post(client, first).json()["status"] == "processed"
    cancel = {"type": "subscription.cancelled", "timestamp": _iso(base + 20), "data": {
        "payload_type": "Subscription", "subscription_id": "sub_c7ord_d", "status": "active",
        "cancel_at_next_billing_date": True}}
    assert dodo_post(client, cancel).json()["status"] == "processed"
    renewal = _dodo_paid_event("sub_c7ord_d", "pay_c7ord_d2", total=1650, tax=150, charge_type="renewal",
                               start=t0 + month, end=t0 + 2 * month, timestamp=base + 10)
    r = dodo_post(client, renewal)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.status == "active" and sub.cancel_at_period_end is True
    assert abs(sub.current_period_end.timestamp() - int(t0 + 2 * month)) < 2
    assert ledger.balance(saas_db, u.id) == 300
    paid = saas_db.query(Payment).filter_by(provider_order_id="pay_c7ord_d2").one()
    assert paid.status == "paid" and paid.credits == 150


def test_232_dodo_delayed_older_renewed_keeps_newer_on_hold_snapshot(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    dodo_map_all(saas_db)
    u = make_user(saas_db, "c7ordhold@example.com")
    pay = _dodo_buy(client, saas_db, dodo, "c7ordhold@example.com")
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    first = dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=150, sub_ext="sub_c7ord_h",
                     charge_type="new", start=t0)
    first["timestamp"] = _iso(base)
    assert dodo_post(client, first).json()["status"] == "processed"
    hold = _dodo_ended("sub_c7ord_h", "on_hold", timestamp=base + 20)
    assert dodo_post(client, hold).json()["status"] == "processed"
    renewal = _dodo_renewed("sub_c7ord_h", "pay_c7ord_h2", amount=1500, start=t0 + month,
                            end=t0 + 2 * month, timestamp=base + 10)
    r = dodo_post(client, renewal)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.status == "past_due" and sub.canceled_at is not None
    assert abs(sub.current_period_end.timestamp() - int(t0 + 2 * month)) < 2
    assert saas_db.get(User, u.id).plan_slug == "free"
    assert ledger.balance(saas_db, u.id) == 300
    paid = saas_db.query(Payment).filter_by(provider_order_id="pay_c7ord_h2").one()
    assert paid.status == "paid" and paid.credits == 150


def test_224_razorpay_delayed_older_charge_keeps_newer_halted_snapshot(client, core, saas_db, razorpay):
    from saas.billing import ledger
    from saas.models.billing import Payment, Price, Subscription

    row = saas_db.query(Price).filter_by(item_slug="starter", interval="month", currency="INR").one()
    row.provider_refs = {"razorpay_plan_id": "plan_c7ord"}
    saas_db.commit()
    u = make_user(saas_db, "c7ordrzp@example.com")
    pay = _buy_in(client, "c7ordrzp@example.com", saas_db, kind="plan", slug="starter", interval="month")
    sub = saas_db.get(Subscription, pay.subscription_id)
    ext = sub.provider_subscription_id
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    first = _sub_event("subscription.charged", ext, pay_id="pay_c7ord_r1", start=t0, end=t0 + month)
    first["created_at"] = base
    assert rzp_post(client, first, event_id="evt_c7ord_r1").json()["status"] == "processed"
    halt = _sub_event("subscription.halted", ext)
    halt["created_at"] = base + 20
    assert rzp_post(client, halt, event_id="evt_c7ord_rh").json()["status"] == "processed"
    saas_db.expire_all()
    canceled_at = saas_db.get(Subscription, sub.id).canceled_at
    renewal = _sub_event("subscription.charged", ext, pay_id="pay_c7ord_r2",
                         start=t0 + month, end=t0 + 2 * month)
    renewal["created_at"] = base + 10
    r = rzp_post(client, renewal, event_id="evt_c7ord_r2")
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "past_due" and sub.canceled_at == canceled_at
    assert abs(sub.current_period_end.timestamp() - int(t0 + 2 * month)) < 2
    assert ledger.balance(saas_db, u.id) == 300
    paid = saas_db.query(Payment).filter_by(provider_payment_id="pay_c7ord_r2").one()
    assert paid.status == "paid" and paid.credits == 150


# ---- #233 ------------------------------------------------------------------------------------------

def test_233_dodo_numeric_epoch_stale_cancel_is_ignored(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Subscription
    from saas.models.core import User

    dodo_map_all(saas_db)
    u = make_user(saas_db, "c7p2b@example.com")
    pay = _dodo_buy(client, saas_db, dodo, "c7p2b@example.com")
    t0, month = time.time(), 30 * 86400
    assert dodo_post(client, dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=150,
                                      sub_ext="sub_c7p2b", charge_type="new", start=t0)).json()["status"] \
        == "processed"
    renewed_at = int(time.time()) + 10
    assert dodo_post(client, _dodo_renewed("sub_c7p2b", "pay_c7p2b_r2", amount=1500, start=t0 + month,
                                            end=t0 + 2 * month, timestamp=renewed_at)).json()["status"] \
        == "processed"
    assert ledger.balance(saas_db, u.id) == 300
    numeric = {"type": "subscription.cancelled", "timestamp": renewed_at - 60, "data": {
        "payload_type": "Subscription", "subscription_id": "sub_c7p2b", "status": "cancelled"}}
    assert dodo_post(client, numeric).json()["status"] == "ignored"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.status == "active" and sub.canceled_at is None
    assert saas_db.get(User, u.id).plan_slug == "starter"
    assert ledger.balance(saas_db, u.id) == 300


def test_233_dodo_missing_timestamp_cancel_is_ignored_once_ordered(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Subscription
    from saas.models.core import User

    dodo_map_all(saas_db)
    u = make_user(saas_db, "c7miss@example.com")
    pay = _dodo_buy(client, saas_db, dodo, "c7miss@example.com")
    t0, month = time.time(), 30 * 86400
    assert dodo_post(client, dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=150,
                                      sub_ext="sub_c7miss", charge_type="new", start=t0)).json()["status"] \
        == "processed"
    renewed_at = int(time.time()) + 10
    assert dodo_post(client, _dodo_renewed("sub_c7miss", "pay_c7miss_r2", amount=1500, start=t0 + month,
                                            end=t0 + 2 * month, timestamp=renewed_at)).json()["status"] \
        == "processed"
    no_ts = {"type": "subscription.cancelled", "data": {
        "payload_type": "Subscription", "subscription_id": "sub_c7miss", "status": "cancelled"}}
    assert dodo_post(client, no_ts).json()["status"] == "ignored"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.status == "active" and sub.canceled_at is None
    assert saas_db.get(User, u.id).plan_slug == "starter"
    assert ledger.balance(saas_db, u.id) == 300


def test_233_stripe_missing_or_unparseable_snapshot_timestamp_is_ignored(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Subscription

    u = make_user(saas_db, "c7missstripe@example.com")
    pay = stripe_buy(client, saas_db, "c7missstripe@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_c7miss")).json()["status"] == "processed"
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    assert stripe_post(client, stripe_invoice(
        "in_c7miss_1", "sub_c7miss", reason="subscription_create", amount=1500, start=t0, end=t0 + month,
        created=base)).json()["status"] == "processed"
    for bad in (None, "not-a-timestamp", 10 ** 30):
        ev = {"id": f"evt_c7miss_{bad}", "type": "customer.subscription.updated",
              "data": {"object": {"id": "sub_c7miss", "status": "past_due", "cancel_at_period_end": True}}}
        if bad is not None:
            ev["created"] = bad
        assert stripe_post(client, ev).json()["status"] == "ignored"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and sub.cancel_at_period_end is False
    assert ledger.balance(saas_db, u.id) == 150


# ---- #234 ------------------------------------------------------------------------------------------

def test_234_stripe_terminal_replay_of_recorded_invoice_is_duplicate_without_claim(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim, Subscription
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "c7p3s@example.com")
    pay = stripe_buy(client, saas_db, "c7p3s@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_c7p3s")).json()["status"] == "processed"
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    assert stripe_post(client, stripe_invoice(
        "in_c7p3s_1", "sub_c7p3s", reason="subscription_create", amount=1500, start=t0, end=t0 + month,
        created=base)).json()["status"] == "processed"
    deleted = {"id": "evt_c7p3s_del", "type": "customer.subscription.deleted", "created": base + 10,
               "data": {"object": {"id": "sub_c7p3s"}}}
    assert stripe_post(client, deleted).json()["status"] == "processed"
    replay = stripe_invoice("in_c7p3s_1", "sub_c7p3s", reason="subscription_create", amount=1500,
                            start=t0, end=t0 + month, created=base + 20)
    replay["id"] = "evt_c7p3s_replay"
    assert stripe_post(client, replay).json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.query(PendingClaim).filter_by(provider="stripe").count() == 0
    assert saas_db.query(SecurityEvent).filter_by(kind="payment_rejected_terminal_subscription").count() == 0
    assert saas_db.query(Payment).filter_by(provider_payment_id="in_c7p3s_1", status="paid").count() == 1


def test_234_razorpay_terminal_replay_of_recorded_charge_is_duplicate_without_claim(client, core, saas_db, razorpay):
    from saas.billing import ledger
    from saas.models.billing import PendingClaim, Price, Subscription
    from saas.models.security import SecurityEvent

    row = saas_db.query(Price).filter_by(item_slug="starter", interval="month", currency="INR").one()
    row.provider_refs = {"razorpay_plan_id": "plan_c7p3"}
    saas_db.commit()
    u = make_user(saas_db, "c7p3r@example.com")
    pay = _buy_in(client, "c7p3r@example.com", saas_db, kind="plan", slug="starter", interval="month")
    sub = saas_db.get(Subscription, pay.subscription_id)
    ext = sub.provider_subscription_id
    t0, month = int(time.time()), 30 * 86400
    charged = _sub_event("subscription.charged", ext, pay_id="pay_c7p3r_1", start=t0, end=t0 + month)
    charged["created_at"] = t0
    assert rzp_post(client, charged, event_id="evt_c7p3r_1").json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 150
    cancel = _sub_event("subscription.cancelled", ext)
    cancel["created_at"] = t0 + 100
    assert rzp_post(client, cancel, event_id="evt_c7p3r_c").json()["status"] == "processed"
    replay = _sub_event("subscription.charged", ext, pay_id="pay_c7p3r_1", start=t0, end=t0 + month)
    replay["created_at"] = t0 + 200
    assert rzp_post(client, replay, event_id="evt_c7p3r_replay").json()["status"] == "duplicate"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.query(PendingClaim).filter_by(provider="razorpay").count() == 0
    assert saas_db.query(SecurityEvent).filter_by(kind="payment_rejected_terminal_subscription").count() == 0
