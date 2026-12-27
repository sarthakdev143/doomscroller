"""Cycle-9 money regressions: #249 (C8-M1) and #250 (C8-L1).

* #249 a Stripe subscription_update/cycle arriving before subscription_create never consumes or
  validates against the open initial Payment row: it records its captured money on its own row
  (mapped plan/list/collect amounts), leaves the initial row untouched, and the later create
  settles the initial row normally.
* #250 BMC terminal membership parity: a paid renewal on a terminal membership files the
  terminal-reject claim + high event (no grant/resurrection); replay of an already-recorded
  period on a terminal membership is a duplicate, not a rejection/claim.
"""
from __future__ import annotations

import time

from core_fixtures import core, login, make_user  # noqa: F401
from test_cycle5_03_money import bmc, bmc_membership, bmc_send, dodo, dodo_map_all, dodo_pay, dodo_post, \
    stripe, stripe_buy, stripe_invoice, stripe_post, stripe_session  # noqa: F401


# ---- #249 ------------------------------------------------------------------------------------------

def test_249_stripe_update_before_create_records_own_row_and_settles_initial(client, core, saas_db, stripe):
    """P1A: prorated update (1800 / list 3900) arrives while the sub is still incomplete."""
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "c9p1a@example.com")
    pay = stripe_buy(client, saas_db, "c9p1a@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_c9p1a")).json()["status"] == "processed"
    t0, month = time.time(), 30 * 86400
    initial_id = pay.id

    r = stripe_post(client, stripe_invoice("in_c9p1a_up", "sub_c9p1a", reason="subscription_update",
                                           amount=1800, unit=3900, start=t0, end=t0 + month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    initial = saas_db.get(Payment, initial_id)
    assert initial.status == "pending" and initial.provider_payment_id is None
    assert "mismatch" not in (initial.meta or {})  # open initial row untouched by the update
    assert initial.amount_minor == 1500 and initial.item_slug == "starter"
    up = saas_db.query(Payment).filter_by(provider_order_id="in_c9p1a_up").one()
    assert up.id != initial_id and up.status == "paid"
    assert (up.item_slug, up.interval, up.currency) == ("pro", "month", "USD")
    assert (up.amount_minor, up.list_amount_minor) == (1800, 3900)
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)
    assert "payment_mismatch" not in (saas_db.get(User, u.id).flags or {})

    # A second non-first paid event before create must also keep its own row and never touch the initial one.
    r = stripe_post(client, stripe_invoice("in_c9p1a_up2", "sub_c9p1a", reason="subscription_update",
                                           amount=600, unit=3900, start=t0 + 3 * month, end=t0 + 4 * month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    initial = saas_db.get(Payment, initial_id)
    assert initial.status == "pending" and initial.provider_payment_id is None
    assert "mismatch" not in (initial.meta or {})
    up2 = saas_db.query(Payment).filter_by(provider_order_id="in_c9p1a_up2").one()
    assert up2.id not in (initial_id, up.id) and up2.status == "paid" and up2.amount_minor == 600
    balance_before_create = ledger.balance(saas_db, u.id)

    r = stripe_post(client, stripe_invoice("in_c9p1a_1", "sub_c9p1a", reason="subscription_create",
                                           amount=1500, start=t0, end=t0 + month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    initial = saas_db.get(Payment, initial_id)
    assert initial.status == "paid" and initial.provider_payment_id == "in_c9p1a_1"
    assert "mismatch" not in (initial.meta or {})
    assert "payment_mismatch" not in (saas_db.get(User, u.id).flags or {})
    assert saas_db.query(Payment).filter_by(subscription_id=sub.id, status="pending").count() == 0
    assert saas_db.query(PendingClaim).count() == 0
    assert ledger.balance(saas_db, u.id) == balance_before_create  # late create is money-only, no second grant
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and (sub.plan_slug, sub.amount_minor) == ("pro", 3900)
    assert abs(sub.current_period_end.timestamp() - int(t0 + 4 * month)) < 2  # late create never rewinds period
    assert saas_db.get(Payment, up.id).status == "paid"


def test_249_stripe_update_before_create_p1c_update_equal_to_starter_amount(client, core, saas_db, stripe):
    """P1C: the early update collects exactly 1500 against a Pro 3900 line."""
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "c9p1c@example.com")
    pay = stripe_buy(client, saas_db, "c9p1c@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_c9p1c")).json()["status"] == "processed"
    t0, month = time.time(), 30 * 86400

    r = stripe_post(client, stripe_invoice("in_c9p1c_up", "sub_c9p1c", reason="subscription_update",
                                           amount=1500, unit=3900, start=t0 + month, end=t0 + 2 * month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    initial = saas_db.get(Payment, pay.id)
    assert initial.status == "pending" and initial.provider_payment_id is None
    assert "mismatch" not in (initial.meta or {})
    up = saas_db.query(Payment).filter_by(provider_order_id="in_c9p1c_up").one()
    assert up.id != pay.id and up.status == "paid"
    assert (up.item_slug, up.amount_minor, up.list_amount_minor) == ("pro", 1500, 3900)
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and (sub.plan_slug, sub.amount_minor) == ("pro", 3900)

    r = stripe_post(client, stripe_invoice("in_c9p1c_1", "sub_c9p1c", reason="subscription_create",
                                           amount=1500, start=t0, end=t0 + month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    initial = saas_db.get(Payment, pay.id)
    assert initial.status == "paid" and initial.provider_payment_id == "in_c9p1c_1"
    assert initial.item_slug == "starter" and initial.amount_minor == 1500
    assert "mismatch" not in (initial.meta or {})
    assert "payment_mismatch" not in (saas_db.get(User, u.id).flags or {})
    assert saas_db.query(Payment).filter_by(subscription_id=sub.id, status="pending").count() == 0
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and (sub.plan_slug, sub.amount_minor) == ("pro", 3900)
    assert abs(sub.current_period_end.timestamp() - int(t0 + 2 * month)) < 2  # update period kept
    assert ledger.balance(saas_db, u.id) == 500


def test_249_stripe_normal_create_then_update_still_migrates_and_grants(client, core, saas_db, stripe):
    """Order control: create first then the same prorated update keeps #205/#147 semantics."""
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "c9p1n@example.com")
    pay = stripe_buy(client, saas_db, "c9p1n@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_c9p1n")).json()["status"] == "processed"
    t0, month = time.time(), 30 * 86400
    assert stripe_post(client, stripe_invoice("in_c9p1n_1", "sub_c9p1n", reason="subscription_create",
                                              amount=1500, start=t0, end=t0 + month)).json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 150
    assert stripe_post(client, stripe_invoice("in_c9p1n_up", "sub_c9p1n", reason="subscription_update",
                                              amount=1800, unit=3900, start=t0 + month,
                                              end=t0 + 2 * month)).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)
    assert saas_db.get(User, u.id).plan_slug == "pro"
    assert ledger.balance(saas_db, u.id) == 650
    paid = saas_db.query(Payment).filter_by(provider_order_id="in_c9p1n_up").one()
    assert (paid.status, paid.amount_minor, paid.list_amount_minor) == ("paid", 1800, 3900)


def test_249_stripe_cycle_before_create_records_own_row_without_stealing_initial(client, core, saas_db, stripe):
    """Order-independent control: a full-price cycle first settles on its own row; no double grant."""
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "c9p1b@example.com")
    pay = stripe_buy(client, saas_db, "c9p1b@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_c9p1b")).json()["status"] == "processed"
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    r = stripe_post(client, stripe_invoice("in_c9p1b_cyc", "sub_c9p1b", reason="subscription_cycle",
                                           amount=1500, unit=1500, start=t0 + month, end=t0 + 2 * month,
                                           created=base + month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    initial = saas_db.get(Payment, pay.id)
    assert initial.status == "pending" and "mismatch" not in (initial.meta or {})
    cyc = saas_db.query(Payment).filter_by(provider_order_id="in_c9p1b_cyc").one()
    assert cyc.id != pay.id and cyc.status == "paid" and cyc.amount_minor == 1500
    r = stripe_post(client, stripe_invoice("in_c9p1b_1", "sub_c9p1b", reason="subscription_create",
                                           amount=1500, start=t0, end=t0 + month, created=base))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    initial = saas_db.get(Payment, pay.id)
    assert initial.status == "paid" and initial.provider_payment_id == "in_c9p1b_1"
    assert "mismatch" not in (initial.meta or {})
    assert "payment_mismatch" not in (saas_db.get(User, u.id).flags or {})
    assert saas_db.query(Payment).filter_by(subscription_id=sub.id, status="pending").count() == 0
    # Two monthly invoices = two months of credits regardless of order (lane P1B control).
    assert ledger.balance(saas_db, u.id) == 300
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and abs(sub.current_period_end.timestamp() - int(t0 + 2 * month)) < 2


def test_249_dodo_plan_change_before_initial_payment_records_own_row(client, core, saas_db, dodo):
    """Non-create Dodo charge (plan_change) before the initial payment must not steal the checkout row."""
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    dodo_map_all(saas_db)
    u = make_user(saas_db, "c9dodo@example.com")
    h = login(client, "c9dodo@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"},
                    headers=h)
    assert r.status_code == 200, r.text
    pay = saas_db.get(Payment, r.json()["payment_id"])
    sub = saas_db.get(Subscription, pay.subscription_id)
    t0, month = time.time(), 30 * 86400

    change = dodo_pay(dodo, pay.provider_order_id, amount=3900, tax=0, sub_ext="sub_c9d",
                      charge_type="plan_change", start=t0 + month)
    change["data"]["payment_id"] = "pay_c9_d_chg"
    r = dodo_post(client, change)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    initial = saas_db.get(Payment, pay.id)
    assert initial.status == "pending" and initial.provider_payment_id is None
    assert "mismatch" not in (initial.meta or {})
    assert initial.item_slug == "starter" and initial.amount_minor == 1500
    chg = saas_db.query(Payment).filter_by(provider_order_id="pay_c9_d_chg").one()
    assert chg.id != pay.id and chg.status == "paid" and chg.item_slug == "pro"
    assert (chg.amount_minor, chg.list_amount_minor) == (3900, 3900)
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and (sub.plan_slug, sub.amount_minor) == ("pro", 3900)
    assert ledger.balance(saas_db, u.id) == 500
    assert "payment_mismatch" not in (saas_db.get(User, u.id).flags or {})

    first = dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=150, sub_ext="sub_c9d",
                     charge_type="new", start=t0)
    r = dodo_post(client, first)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    initial = saas_db.get(Payment, pay.id)
    assert initial.status == "paid" and initial.provider_payment_id == first["data"]["payment_id"]
    assert "mismatch" not in (initial.meta or {})
    assert "payment_mismatch" not in (saas_db.get(User, u.id).flags or {})
    assert saas_db.query(Payment).filter_by(subscription_id=sub.id, status="pending").count() == 0
    assert ledger.balance(saas_db, u.id) == 500  # late create after switch is money-only
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and (sub.plan_slug, sub.amount_minor) == ("pro", 3900)
    assert abs(sub.current_period_end.timestamp() - int(t0 + 2 * month)) < 2


# ---- #250 ------------------------------------------------------------------------------------------

def test_250_bmc_terminal_renewal_claims_and_recorded_replay_is_duplicate(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim, Subscription
    from saas.models.core import User
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "c9bmc@example.com")
    t0, month = int(time.time()) - 7200, 30 * 86400
    assert bmc_send(client, "membership.started",
                    bmc_membership(810, "c9bmc@example.com", start=t0)).json()["status"] == "processed"
    cancelled = bmc_membership(810, "c9bmc@example.com", start=t0, status="canceled", cancel_at_end="false")
    assert bmc_send(client, "membership.cancelled", cancelled).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).one()
    assert sub.status == "canceled" and ledger.balance(saas_db, u.id) == 150

    # A new paid period on the ended membership: rejected, money visible via terminal claim + high event.
    renewal = bmc_membership(810, "c9bmc@example.com", start=t0 + month)
    r = bmc_send(client, "membership.updated", renewal)
    assert r.json()["status"] == "rejected", r.text
    saas_db.expire_all()
    sub_id, sub_status = sub.id, saas_db.get(Subscription, sub.id).status
    assert sub_status == "canceled"  # never resurrected
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.get(User, u.id).plan_slug == "free"
    ext = f"mem:810:{int(t0 + month)}"
    assert saas_db.query(Payment).filter_by(provider_order_id=ext).count() == 0
    claim = saas_db.query(PendingClaim).filter_by(provider="bmc", external_id=f"subterm:{ext}").one()
    assert claim.reason == "terminal_subscription" and claim.status == "unmatched"
    assert claim.payload["amount_minor"] == 1500 and claim.payload["currency"] == "USD"
    assert saas_db.query(SecurityEvent).filter_by(kind="payment_rejected_terminal_subscription").count() == 1
    # Redelivery of the same captured renewal files no second claim/event.
    again = bmc_membership(810, "c9bmc@example.com", start=t0 + month)
    assert bmc_send(client, "membership.updated", again, created=int(time.time()) + 1).json()["status"] \
        == "rejected"
    saas_db.expire_all()
    assert saas_db.query(PendingClaim).filter_by(provider="bmc").count() == 1
    assert saas_db.query(SecurityEvent).filter_by(kind="payment_rejected_terminal_subscription").count() == 1

    # Replay of the originally recorded period on the terminal membership: duplicate (no claim/reject).
    recorded = bmc_membership(810, "c9bmc@example.com", start=t0)
    r = bmc_send(client, "membership.updated", recorded)
    assert r.json()["status"] == "duplicate", r.text
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub_id).status == "canceled"
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.get(User, u.id).plan_slug == "free"
    assert saas_db.query(PendingClaim).filter_by(provider="bmc").count() == 1
    assert saas_db.query(SecurityEvent).filter_by(kind="payment_rejected_terminal_subscription").count() == 1
