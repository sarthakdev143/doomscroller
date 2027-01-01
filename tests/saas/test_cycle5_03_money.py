"""Cycle-5 money lane regressions: #205-#210 (C5-M1..M4, C5-L1..L2).

* #205 prorated Stripe plan switch migrates; a later full-price cycle at a new plan migrates late;
  Dodo tax-absent plan_change derives pre-tax from the recorded rate; renewed at a new plan migrates late
* #206 second-subscription reject of captured money leaves an operator-visible PendingClaim + high event
* #207 Stripe first-invoice payment matches charge.refunded / charge.dispute.created (invoice id / payment_intent)
* #208 BMC cancel_at_period_end before start keeps the paid period and unwedges claim_pending replay
* #209 Stripe customer.subscription.updated is ordered by event `created` (stale snapshot ignored)
* #210 full refund of one stacked 30-day pass keeps the remaining paid pass active
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import itertools
import json
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from core_fixtures import core, form_fields, login, make_user  # noqa: F401
from core_fixtures import PASSWORD  # noqa: F401

BMC_SECRET = "bmc_signing_secret"
WHSEC = "whsec_test_secret"
DODO_KEY = b"dodo-signing-key-0123456789abcdef"
DODO_SECRET = "whsec_" + base64.b64encode(DODO_KEY).decode()
_bmc_delivery = itertools.count(800)
_wire = itertools.count(8000)


# ---- Buy Me a Coffee helpers -----------------------------------------------------------------------

@pytest.fixture()
def bmc(core, monkeypatch, saas_db):
    from saas.models.billing import Price

    monkeypatch.setattr(core, "bmc_webhook_secret", BMC_SECRET)
    monkeypatch.setattr(core, "bmc_page_url", "https://buymeacoffee.com/clipper")
    monkeypatch.setattr(core, "payment_provider_default", "bmc")
    starter = saas_db.query(Price).filter_by(item_kind="plan", item_slug="starter", interval="month",
                                             currency="USD", tier="default").one()
    starter.provider_refs = {"bmc_level_id": 501, "bmc_url": "https://buymeacoffee.com/clipper/membership"}
    pro = saas_db.query(Price).filter_by(item_kind="plan", item_slug="pro", interval="month",
                                         currency="USD", tier="default").one()
    pro.provider_refs = {"bmc_level_id": 502, "bmc_url": "https://buymeacoffee.com/clipper/pro"}
    pack = saas_db.query(Price).filter_by(item_kind="pack", item_slug="pack-300", currency="USD", tier="default").one()
    pack.provider_refs = {"bmc_extra_id": 77}
    saas_db.commit()


def bmc_send(client, etype, data, *, created=None):
    body = json.dumps({"event_id": next(_bmc_delivery), "type": etype, "live_mode": True,
                       "created": int(time.time()) if created is None else created, "attempt": 1,
                       "data": data}).encode()
    sig = hmac.new(BMC_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/webhooks/bmc", content=body,
                       headers={"x-signature-sha256": sig, "Content-Type": "application/json"})


def bmc_membership(mem_id, email, *, start, level=501, amount=15.0, status="active", cancel_at_end="false"):
    return {"id": mem_id, "object": "membership", "psp_id": f"sub_{mem_id}", "duration_type": "month",
            "status": status, "canceled": "false", "cancel_at_period_end": cancel_at_end, "paused": "false",
            "supporter_email": email, "membership_level_id": level, "membership_level_name": "Starter",
            "amount": amount, "currency": "USD", "current_period_start": int(start),
            "current_period_end": int(start + 30 * 86400)}


# ---- Stripe helpers --------------------------------------------------------------------------------

@pytest.fixture()
def stripe(core, monkeypatch):
    from saas.billing import providers

    monkeypatch.setattr(core, "payment_provider_default", "stripe")
    monkeypatch.setattr(core, "stripe_secret_key", "sk_test_123")
    monkeypatch.setattr(core, "stripe_webhook_secret", WHSEC)
    calls: list[httpx.Request] = []
    counter = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/v1/checkout/sessions":
            counter["n"] += 1
            return httpx.Response(200, json={"id": f"cs_test_{counter['n']}",
                                             "url": f"https://checkout.stripe.test/{counter['n']}"})
        if request.url.path.startswith("/v1/subscriptions/"):
            return httpx.Response(200, json={"id": "sub_ext", "cancel_at_period_end": True})
        return httpx.Response(404, json={})

    monkeypatch.setattr(providers, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    return calls


def stripe_post(client, event):
    body = json.dumps(event).encode()
    t = int(time.time())
    sig = hmac.new(WHSEC.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return client.post("/webhooks/stripe", content=body,
                       headers={"Stripe-Signature": f"t={t},v1={sig}", "Content-Type": "application/json"})


def stripe_session(payment, *, mode="subscription", sub="sub_ext", amount=1500):
    return {"id": f"evt_{next(_wire)}", "type": "checkout.session.completed",
            "data": {"object": {"id": payment.provider_order_id, "object": "checkout.session", "mode": mode,
                                "client_reference_id": payment.id, "payment_status": "paid", "amount_total": amount,
                                "currency": "usd", "payment_intent": "pi_123", "subscription": sub,
                                "customer": "cus_1"}}}


def stripe_invoice(inv, sub_ext, *, reason, amount, start, end, unit=None, status="paid", created=None,
                   payment_intent=None):
    unit = amount if unit is None else unit
    inv_obj = {"id": inv, "object": "invoice", "billing_reason": reason, "amount_paid": amount,
               "currency": "usd", "status": status,
               "parent": {"type": "subscription_details",
                          "subscription_details": {"subscription": sub_ext, "metadata": {}}},
               "lines": {"data": [{"amount": unit, "price": {"id": "price_x", "unit_amount": unit,
                                                              "recurring": {"interval": "month"}},
                                    "period": {"start": int(start), "end": int(end)}}]}}
    if payment_intent is not None:
        inv_obj["payment_intent"] = payment_intent
    event = {"id": f"evt_{next(_wire)}", "type": "invoice.paid", "data": {"object": inv_obj}}
    if created is not None:
        event["created"] = created
    return event


def stripe_buy(client, saas_db, email, *, kind="plan", slug="starter", interval="month"):
    from saas.models.billing import Payment

    h = login(client, email)
    r = client.post("/api/billing/checkout", json={"kind": kind, "slug": slug, "interval": interval}, headers=h)
    assert r.status_code == 200, r.text
    return saas_db.get(Payment, r.json()["payment_id"])


# ---- Dodo helpers ----------------------------------------------------------------------------------

class FakeDodo(list):
    def __init__(self):
        super().__init__()
        self.sessions: dict[str, dict] = {}
        self.n = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.append(request)
        path, body = request.url.path, json.loads(request.content or b"{}")
        self.n += 1
        if path == "/checkouts":
            sid = f"cks_{self.n}"
            self.sessions[sid] = {"id": sid, "payment_id": None, "payment_status": None, "_body": body}
            return httpx.Response(200, json={"session_id": sid, "checkout_url": f"https://test.checkout.dodo.test/{sid}"})
        return httpx.Response(404, json={})


@pytest.fixture()
def dodo(core, monkeypatch):
    from saas.billing import providers

    monkeypatch.setattr(core, "payment_provider_default", "dodo")
    monkeypatch.setattr(core, "dodo_api_key", "dodo_test_key")
    monkeypatch.setattr(core, "dodo_webhook_secret", DODO_SECRET)
    monkeypatch.setattr(core, "dodo_env", "test")
    fake = FakeDodo()
    monkeypatch.setattr(providers, "_client", lambda: httpx.Client(transport=httpx.MockTransport(fake.handle)))
    return fake


def dodo_map_all(saas_db):
    from saas.models.billing import Price

    for row in saas_db.query(Price).filter(Price.currency == "USD"):
        row.provider_refs = {"dodo_product_id": f"pdt_{row.id}", "dodo_pass_product_id": f"pdt_pass_{row.id}",
                             "dodo_mode": "test"}
    saas_db.commit()


def dodo_post(client, event, msg_id=None):
    msg_id = msg_id or f"msg_{next(_wire)}"
    body = json.dumps(event).encode()
    t = int(time.time())
    sig = base64.b64encode(hmac.new(DODO_KEY, f"{msg_id}.{t}.".encode() + body, hashlib.sha256).digest()).decode()
    return client.post("/webhooks/dodo", content=body, headers={
        "webhook-id": msg_id, "webhook-timestamp": str(t), "webhook-signature": f"v1,{sig}",
        "Content-Type": "application/json"})


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def dodo_pay(fake, session_id, *, amount, tax=81, sub_ext=None, charge_type=None, start=None):
    s = fake.sessions[session_id]
    pid = f"pay_{session_id}"
    t0 = time.time() if start is None else start
    data = {"payload_type": "Payment", "status": "succeeded", "checkout_session_id": session_id,
            "total_amount": amount + (tax or 0), "currency": "USD", "metadata": s["_body"]["metadata"],
            "subscription_id": sub_ext, "charge_type": charge_type,
            "service_periods": [{"subscription_id": sub_ext, "starts_at": _iso(t0), "ends_at": _iso(t0 + 30 * 86400)}]
            if sub_ext else []}
    if tax is not None:
        data["tax"] = tax
    data["payment_id"] = pid
    s.update(payment_id=pid, payment_status="succeeded")
    return {"business_id": "bus_1", "type": "payment.succeeded", "timestamp": _iso(time.time()), "data": data}


def dodo_renewed(sub_ext, pay_id, *, amount, start, end):
    return {"type": "subscription.renewed", "data": {
        "payload_type": "Subscription", "subscription_id": sub_ext, "payment_id": pay_id, "status": "active",
        "recurring_pre_tax_amount": amount, "currency": "USD", "previous_billing_date": _iso(start),
        "next_billing_date": _iso(end)}}


# ---- #205 ------------------------------------------------------------------------------------------

def test_205_stripe_prorated_update_migrates_then_full_cycles_process(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim, Subscription
    from saas.models.core import User
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "prorate@example.com")
    pay = stripe_buy(client, saas_db, "prorate@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    session_ev = stripe_session(pay, sub="sub_pr")
    assert stripe_post(client, session_ev).json()["status"] == "processed"
    assert stripe_post(client, session_ev).json().get("duplicate") is True
    t0, month = time.time(), 30 * 86400
    assert stripe_post(client, stripe_invoice("in_pr1", "sub_pr", reason="subscription_create", amount=1500,
                                              start=t0, end=t0 + month)).json()["status"] == "processed"

    # A prorated plan switch (invoice line price = Pro 3900, amount paid = 1800) migrates to Pro and grants
    # the new plan's period credits (mirrors the #147 full-price update path). Stripe puts the old-plan
    # unused-time credit line (negative amount) before the new-plan line on real prorated invoices.
    up_ev = stripe_invoice("in_pr_up", "sub_pr", reason="subscription_update", amount=1800,
                           unit=3900, status="paid", start=t0 + month, end=t0 + 2 * month)
    up_ev["data"]["object"]["lines"]["data"].insert(0, {
        "amount": -1500, "proration": True,
        "price": {"id": "price_starter", "unit_amount": 1500, "recurring": {"interval": "month"}},
        "period": {"start": int(t0), "end": int(t0 + month)}})
    r = stripe_post(client, up_ev)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)
    assert saas_db.get(User, u.id).plan_slug == "pro"
    assert ledger.balance(saas_db, u.id) == 650  # 150 carried + 500 Pro grant
    paid = saas_db.query(Payment).filter_by(provider_order_id="in_pr_up").one()
    assert (paid.status, paid.amount_minor, paid.list_amount_minor) == ("paid", 1800, 3900)

    # An unpaid / over-line / zero prorated update never mutates the subscription.
    for args in ({"amount": 1800, "unit": 3900, "status": "open"},
                 {"amount": 4000, "unit": 3900, "status": "paid"},
                 {"amount": 0, "unit": 3900, "status": "paid"}):
        bad = stripe_post(client, stripe_invoice(f"in_pr_bad_{args['amount']}_{args['status']}", "sub_pr",
                                                 reason="subscription_update", start=t0 + month, end=t0 + 2 * month,
                                                 **args))
        assert bad.json()["status"] == "rejected", bad.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.amount_minor) == ("pro", 3900)

    # The next full-price cycle at the new plan is accepted (no stale-price rejection, no pending mismatch).
    r = stripe_post(client, stripe_invoice("in_pr2", "sub_pr", reason="subscription_cycle", amount=3900, unit=3900,
                                           start=t0 + 2 * month, end=t0 + 3 * month))
    assert r.json()["status"] == "processed", r.text
    r = stripe_post(client, stripe_invoice("in_pr3", "sub_pr", reason="subscription_cycle", amount=3900, unit=3900,
                                           start=t0 + 3 * month, end=t0 + 4 * month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 1000  # Pro cap 500: 650 -> expire 150 + 500 = 1000, then 1000
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.amount_minor) == ("pro", 3900)
    assert saas_db.query(Payment).filter_by(subscription_id=sub.id, status="pending").count() == 0
    assert saas_db.query(PendingClaim).count() == 0
    assert "payment_mismatch" not in (saas_db.get(User, u.id).flags or {})
    assert saas_db.query(SecurityEvent).filter_by(kind="plan_change_unmapped").count() == 3  # only the bad updates
    assert sub.last_event_at is None or sub.last_event_at is not None  # ordering field irrelevant here


def test_205_stripe_cycle_at_new_plan_migrates_when_update_was_never_processed(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "lateplan@example.com")
    pay = stripe_buy(client, saas_db, "lateplan@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_lp")).json()["status"] == "processed"
    t0, month = time.time(), 30 * 86400
    assert stripe_post(client, stripe_invoice("in_lp1", "sub_lp", reason="subscription_create", amount=1500,
                                              start=t0, end=t0 + month)).json()["status"] == "processed"
    # No update event was ever processed: the next full-price cycle at Pro's price migrates the plan.
    r = stripe_post(client, stripe_invoice("in_lp2", "sub_lp", reason="subscription_cycle", amount=3900, unit=3900,
                                           start=t0 + month, end=t0 + 2 * month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)
    assert saas_db.get(User, u.id).plan_slug == "pro"
    assert ledger.balance(saas_db, u.id) == 650
    assert saas_db.query(Payment).filter_by(subscription_id=sub.id, status="pending").count() == 0


def test_205_dodo_tax_absent_plan_change_then_renewed(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Subscription

    dodo_map_all(saas_db)
    u = make_user(saas_db, "dodopr@example.com")
    h = login(client, "dodopr@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"}, headers=h)
    assert r.status_code == 200, r.text
    from saas.models.billing import Payment

    pay = saas_db.get(Payment, r.json()["payment_id"])
    sub = saas_db.get(Subscription, pay.subscription_id)
    t0, month = time.time(), 30 * 86400
    # 10% tax recorded on the first payment: gross 1650 on pre-tax 1500.
    assert dodo_post(client, dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=150, sub_ext="sub_dpr",
                                      charge_type="new", start=t0)).json()["status"] == "processed"
    change = dodo_pay(dodo, pay.provider_order_id, amount=3900, tax=None, sub_ext="sub_dpr",
                      charge_type="plan_change", start=t0 + month)
    change["data"]["total_amount"] = 4290  # gross incl. the same 10% tax, `tax` field absent
    change["data"]["payment_id"] = "pay_dpr_change"
    r = dodo_post(client, change)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)
    assert ledger.balance(saas_db, u.id) == 650
    r = dodo_post(client, dodo_renewed("sub_dpr", "pay_dpr_r2", amount=3900, start=t0 + 2 * month, end=t0 + 3 * month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.amount_minor) == ("pro", 3900)
    assert ledger.balance(saas_db, u.id) == 1000


def test_205_dodo_renewed_at_new_plan_migrates_after_rejected_change(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Subscription
    from saas.models.core import User

    dodo_map_all(saas_db)
    u = make_user(saas_db, "dodolateplan@example.com")
    h = login(client, "dodolateplan@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"}, headers=h)
    assert r.status_code == 200, r.text
    from saas.models.billing import Payment

    pay = saas_db.get(Payment, r.json()["payment_id"])
    sub = saas_db.get(Subscription, pay.subscription_id)
    t0, month = time.time(), 30 * 86400
    # The recorded tax (81 on 1500, 5.4%) implies pre-tax 4070 for gross 4290, which is not a catalog
    # price, so the tax-absent plan_change is rejected; the provider-confirmed renewal at Pro's pre-tax
    # price then migrates the plan.
    assert dodo_post(client, dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=81, sub_ext="sub_dlp",
                                      charge_type="new", start=t0)).json()["status"] == "processed"
    change = dodo_pay(dodo, pay.provider_order_id, amount=3900, tax=None, sub_ext="sub_dlp",
                      charge_type="plan_change", start=t0 + month)
    change["data"]["total_amount"] = 4290
    change["data"]["payment_id"] = "pay_dlp_change"
    assert dodo_post(client, change).json()["status"] == "rejected"
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).plan_slug == "starter"
    r = dodo_post(client, dodo_renewed("sub_dlp", "pay_dlp_r2", amount=3900, start=t0 + month, end=t0 + 2 * month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)
    assert saas_db.get(User, u.id).plan_slug == "pro"
    assert ledger.balance(saas_db, u.id) == 650


def test_205_dodo_tax_absent_plan_change_rounds_recorded_rate(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    dodo_map_all(saas_db)
    u = make_user(saas_db, "dodoround@example.com")
    h = login(client, "dodoround@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"}, headers=h)
    assert r.status_code == 200, r.text
    pay = saas_db.get(Payment, r.json()["payment_id"])
    t0, month = time.time(), 30 * 86400
    # Recorded gross 1581 on pre-tax 1500 (5.4%); Pro's pre-tax 3900 is taxed as 3900 + 211 = 4111.
    # The rounded derivation must recover 3900 (exact divisibility would wrongly reject the switch).
    assert dodo_post(client, dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=81, sub_ext="sub_drd",
                                      charge_type="new", start=t0)).json()["status"] == "processed"
    change = dodo_pay(dodo, pay.provider_order_id, amount=3900, tax=None, sub_ext="sub_drd",
                      charge_type="plan_change", start=t0 + month)
    change["data"]["total_amount"] = 4111
    change["data"]["payment_id"] = "pay_drd_change"
    r = dodo_post(client, change)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)
    assert ledger.balance(saas_db, u.id) == 650
    changed = saas_db.query(Payment).filter_by(provider_order_id="pay_drd_change").one()
    assert (changed.status, changed.amount_minor, changed.list_amount_minor) == ("paid", 3900, 3900)


# ---- #206 ------------------------------------------------------------------------------------------

def test_206_second_subscription_payment_reject_leaves_operator_claim(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, PendingClaim, Subscription
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "captured@example.com")
    pay = stripe_buy(client, saas_db, "captured@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_cap")).json()["status"] == "processed"
    # Another provider's subscription became active first (BMC membership started while checkout was open).
    saas_db.add(Subscription(user_id=u.id, plan_slug="starter", interval="month", status="active", provider="bmc",
                             provider_subscription_id="mem_cap", currency="USD", amount_minor=1500, monthly_credits=150))
    saas_db.commit()
    t0, month = time.time(), 30 * 86400
    ev = stripe_invoice("in_cap1", "sub_cap", reason="subscription_create", amount=1500, start=t0, end=t0 + month)
    r = stripe_post(client, ev)
    assert r.json()["status"] == "rejected"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Subscription, sub.id).status == "incomplete"
    claim = saas_db.query(PendingClaim).filter_by(provider="stripe").one()
    assert claim.status == "unmatched" and claim.reason == "duplicate_active_subscription"
    assert claim.external_id == "subdup:in_cap1"
    assert claim.email == "captured@example.com"
    assert claim.payload["provider_subscription_id"] == "sub_cap"
    assert claim.payload["amount_minor"] == 1500 and claim.payload["sub_id"] == sub.id
    assert saas_db.query(SecurityEvent).filter_by(kind="payment_rejected_duplicate_subscription").count() == 1
    # A redelivery of the same payment (new event id) does not file a second claim or grant anything.
    ev2 = {**ev, "id": f"evt_{next(_wire)}"}
    assert stripe_post(client, ev2).json()["status"] == "rejected"
    assert saas_db.query(PendingClaim).filter_by(provider="stripe").count() == 1
    assert ledger.balance(saas_db, u.id) == 0


# ---- #207 ------------------------------------------------------------------------------------------

def test_207_stripe_first_invoice_matches_refund_and_dispute(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    # Refund: the invoice payload carries no payment_intent; the charge matches by invoice id (stored as
    # the payment's provider_payment_id because the checkout session id is the provider_order_id).
    u = make_user(saas_db, "firstref@example.com")
    pay = stripe_buy(client, saas_db, "firstref@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_fr")).json()["status"] == "processed"
    t0, month = time.time(), 30 * 86400
    assert stripe_post(client, stripe_invoice("in_fr1", "sub_fr", reason="subscription_create", amount=1500,
                                              start=t0, end=t0 + month)).json()["status"] == "processed"
    saas_db.expire_all()
    paid = saas_db.get(Payment, pay.id)
    assert paid.provider_order_id.startswith("cs_") and paid.provider_payment_id == "in_fr1"
    assert ledger.balance(saas_db, u.id) == 150
    refund = {"id": f"evt_{next(_wire)}", "type": "charge.refunded",
              "data": {"object": {"id": "ch_fr1", "amount": 1500, "amount_refunded": 1500,
                                  "payment_intent": "pi_fr1", "invoice": "in_fr1", "metadata": {}}}}
    assert stripe_post(client, refund).json()["status"] == "processed"
    saas_db.expire_all()
    assert saas_db.get(Payment, pay.id).status == "refunded"
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Subscription, sub.id).status == "canceled"

    # Dispute: the invoice carries payment_intent; it is stored on the payment and matches the dispute
    # without needing a charge fetch.
    u2 = make_user(saas_db, "firstdsp@example.com")
    pay2 = stripe_buy(client, saas_db, "firstdsp@example.com")
    sub2 = saas_db.get(Subscription, pay2.subscription_id)
    assert stripe_post(client, stripe_session(pay2, sub="sub_fd")).json()["status"] == "processed"
    assert stripe_post(client, stripe_invoice("in_fd1", "sub_fd", reason="subscription_create", amount=1500,
                                              start=t0, end=t0 + month, payment_intent="pi_fd1")).json()["status"] == "processed"
    saas_db.expire_all()
    assert saas_db.get(Payment, pay2.id).meta.get("stripe_payment_intent") == "pi_fd1"
    dispute = {"id": f"evt_{next(_wire)}", "type": "charge.dispute.created",
               "data": {"object": {"id": "dp_fd1", "charge": "ch_fd1", "payment_intent": "pi_fd1", "amount": 1500}}}
    assert stripe_post(client, dispute).json()["status"] == "processed"
    saas_db.expire_all()
    assert saas_db.get(Payment, pay2.id).status == "disputed"
    assert ledger.balance(saas_db, u2.id) == 0
    assert saas_db.get(Subscription, sub2.id).status == "canceled"
    assert __import__("saas.models.core", fromlist=["User"]).User and saas_db.get(
        __import__("saas.models.core", fromlist=["User"]).User, u2.id).billing_hold is True


# ---- #208 ------------------------------------------------------------------------------------------

def test_208_bmc_cancel_at_period_end_before_start_unwedges_claim_replay(client, core, saas_db, bmc):
    from saas.billing import bmc as bmc_mod
    from saas.billing import ledger, service
    from saas.common import utcnow
    from saas.models.billing import PendingClaim, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "bmccape@example.com", verified=False)
    t0 = int(time.time()) - 7200
    r = bmc_send(client, "membership.started", bmc_membership(802, "bmccape@example.com", start=t0), created=t0)
    assert r.json()["status"] == "deferred"
    cancelled = bmc_membership(802, "bmccape@example.com", start=t0, status="canceled", cancel_at_end="true")
    r = bmc_send(client, "membership.cancelled", cancelled, created=t0 + 60)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    assert saas_db.query(PendingClaim).filter_by(external_id="cancel:802", status="unmatched").one().reason \
        == "cancel_at_period_end"
    # Verifying the account replays the deferred start; the paid period is granted and flagged to end.
    user = saas_db.get(User, u.id)
    user.email_verified_at = utcnow()
    saas_db.commit()
    assert bmc_mod.claim_pending(saas_db, user) == 1
    saas_db.commit()
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.get(User, u.id).plan_slug == "starter"
    sub = saas_db.query(Subscription).filter_by(user_id=u.id, provider="bmc").one()
    assert sub.status == "active" and sub.cancel_at_period_end is True and sub.canceled_at is not None
    new_claim = saas_db.query(PendingClaim).filter_by(external_id=f"mem:802:{t0}").one()
    assert new_claim.status == "claimed"
    assert saas_db.query(PendingClaim).filter_by(status="pending").count() == 0
    assert saas_db.query(PendingClaim).filter_by(external_id="cancel:802", status="unmatched").count() == 0
    assert service.expire_ended_subscriptions(saas_db, utcnow()) == 0
    assert service.expire_ended_subscriptions(saas_db, sub.current_period_end + timedelta(seconds=1)) == 1
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "canceled"
    assert saas_db.get(User, u.id).plan_slug == "free" and ledger.balance(saas_db, u.id) == 150


def test_208_bmc_cancel_at_period_end_before_start_then_start_is_processed(client, core, saas_db, bmc):
    from saas.billing import ledger, service
    from saas.common import utcnow
    from saas.models.billing import Subscription
    from saas.models.core import User

    u = make_user(saas_db, "bmccape2@example.com")
    t0 = int(time.time()) - 7200
    cancelled = bmc_membership(803, "bmccape2@example.com", start=t0, status="canceled", cancel_at_end="true")
    assert bmc_send(client, "membership.cancelled", cancelled, created=t0 + 120).json()["status"] == "processed"
    # A delayed older immediate cancel must not downgrade the newer end-of-period tombstone.
    old_immediate = bmc_membership(803, "bmccape2@example.com", start=t0, status="canceled", cancel_at_end="false")
    assert bmc_send(client, "membership.cancelled", old_immediate, created=t0 + 60).json()["status"] == "processed"
    started = bmc_membership(803, "bmccape2@example.com", start=t0)
    r = bmc_send(client, "membership.started", started, created=t0)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.get(User, u.id).plan_slug == "starter"
    sub = saas_db.query(Subscription).filter_by(user_id=u.id, provider="bmc").one()
    assert sub.status == "active" and sub.cancel_at_period_end is True and sub.canceled_at is not None
    assert service.expire_ended_subscriptions(saas_db, utcnow()) == 0

    # Immediate cancel before start still tombstones and grants nothing (#149 preserved).
    u2 = make_user(saas_db, "bmcimm@example.com")
    immediate = bmc_membership(804, "bmcimm@example.com", start=t0, status="canceled", cancel_at_end="false")
    assert bmc_send(client, "membership.cancelled", immediate, created=t0 + 60).json()["status"] == "processed"
    r = bmc_send(client, "membership.started", bmc_membership(804, "bmcimm@example.com", start=t0), created=t0)
    assert r.json()["status"] == "rejected"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u2.id) == 0
    assert saas_db.get(User, u2.id).plan_slug == "free"


# ---- #209 ------------------------------------------------------------------------------------------

def test_209_stripe_stale_subscription_updated_cannot_override_newer_renewal(client, core, saas_db, stripe):
    from saas.billing import service
    from saas.common import utcnow
    from saas.models.billing import Payment, Subscription

    u = make_user(saas_db, "staleupd@example.com")
    pay = stripe_buy(client, saas_db, "staleupd@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, sub="sub_ord")).json()["status"] == "processed"
    t0, month = time.time(), 30 * 86400
    t1 = int(time.time()) - 1000
    # initial period
    e1 = stripe_invoice("in_ord1", "sub_ord", reason="subscription_create", amount=1500, start=t0, end=t0 + month,
                        created=t1)
    assert stripe_post(client, e1).json()["status"] == "processed"
    # customer cancels (newer), then renews (newer still): #148 clears the cancel flag on the paid cycle
    cancel = {"id": f"evt_{next(_wire)}", "type": "customer.subscription.updated", "created": t1 + 10,
              "data": {"object": {"id": "sub_ord", "status": "active", "cancel_at_period_end": True}}}
    assert stripe_post(client, cancel).json()["status"] == "processed"
    cycle = stripe_invoice("in_ord2", "sub_ord", reason="subscription_cycle", amount=1500, start=t0 + month,
                           end=t0 + 2 * month, created=t1 + 20)
    r = stripe_post(client, cycle)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.cancel_at_period_end is False and sub.canceled_at is None
    # A stale snapshot (older than the renewal event) is ignored: no flag flip, no past_due overwrite.
    stale = {"id": f"evt_{next(_wire)}", "type": "customer.subscription.updated", "created": t1 + 10,
             "data": {"object": {"id": "sub_ord", "status": "past_due", "cancel_at_period_end": True}}}
    assert stripe_post(client, stale).json()["status"] == "ignored"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and sub.cancel_at_period_end is False and sub.canceled_at is None
    assert service.expire_ended_subscriptions(saas_db, utcnow() + timedelta(days=65)) == 0
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "active"
    # A genuinely newer snapshot still applies.
    newer = {"id": f"evt_{next(_wire)}", "type": "customer.subscription.updated", "created": t1 + 30,
             "data": {"object": {"id": "sub_ord", "status": "active", "cancel_at_period_end": True}}}
    assert stripe_post(client, newer).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.cancel_at_period_end is True
    start_before, end_before = sub.current_period_start, sub.current_period_end
    # A newer past_due snapshot, then a delayed older invoice: the money is still recorded, but it
    # cannot overwrite the newer status/cancel snapshot or rewind the newer paid period.
    pd = {"id": f"evt_{next(_wire)}", "type": "customer.subscription.updated", "created": t1 + 40,
          "data": {"object": {"id": "sub_ord", "status": "past_due", "cancel_at_period_end": True}}}
    assert stripe_post(client, pd).json()["status"] == "processed"
    stale_inv = stripe_invoice("in_ord_stale", "sub_ord", reason="subscription_cycle", amount=1500,
                               start=t0 - month, end=t0, created=t1 + 35)
    assert stripe_post(client, stale_inv).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "past_due" and sub.cancel_at_period_end is True
    assert (sub.current_period_start, sub.current_period_end) == (start_before, end_before)
    assert saas_db.query(Payment).filter_by(provider_order_id="in_ord_stale", status="paid").count() == 1


# ---- #210 ------------------------------------------------------------------------------------------

def test_210_refund_one_stacked_pass_keeps_remaining_pass_active(client, core, saas_db, dodo, monkeypatch):
    from saas.billing import ledger, service
    from saas.common import utcnow
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    monkeypatch.setattr(core, "plan_billing", "pass")
    dodo_map_all(saas_db)
    u = make_user(saas_db, "passrefund@example.com")
    h = login(client, "passrefund@example.com")

    def buy_pass():
        r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"},
                        headers=h)
        assert r.status_code == 200, r.text
        p = saas_db.get(Payment, r.json()["payment_id"])
        assert service.fulfil_one_time is not None
        ev = dodo_pay(dodo, p.provider_order_id, amount=1500, tax=150)
        assert dodo_post(client, ev).json()["status"] == "processed"
        return p

    p1 = buy_pass()
    p2 = buy_pass()
    saas_db.expire_all()
    p1, p2 = saas_db.get(Payment, p1.id), saas_db.get(Payment, p2.id)
    sub = saas_db.get(Subscription, p1.subscription_id)
    assert p2.subscription_id == sub.id and sub.manual_renewal and sub.status == "active"
    assert (p1.kind, p2.kind) == ("plan", "plan")
    assert (p1.status, p2.status) == ("paid", "paid")
    assert ledger.balance(saas_db, u.id) == 300
    full_end = sub.current_period_end

    # Full refund of pass 1 only: its credits are clawed back, pass 2's paid period survives.
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_210",
                                                   "payment_id": p1.provider_payment_id, "amount": 1500,
                                                   "currency": "USD", "is_partial": False}}
    assert dodo_post(client, refund).json()["status"] == "processed"
    saas_db.expire_all()
    p1, p2 = saas_db.get(Payment, p1.id), saas_db.get(Payment, p2.id)
    sub = saas_db.get(Subscription, sub.id)
    assert p1.status == "refunded" and p2.status == "paid"
    assert ledger.balance(saas_db, u.id) == 150
    assert sub.status == "active" and sub.cancel_at_period_end is True
    assert saas_db.get(User, u.id).plan_slug == "starter"
    assert sub.current_period_end == full_end - timedelta(days=30)  # #273: one refunded slice trims access
    assert timedelta(days=29, hours=23) < sub.current_period_end - sub.current_period_start <= timedelta(days=30)
    assert service.expire_ended_subscriptions(saas_db, utcnow()) == 0
    assert service.expire_ended_subscriptions(saas_db, sub.current_period_end + timedelta(seconds=1)) == 1
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "canceled"
    assert saas_db.get(User, u.id).plan_slug == "free"
    assert ledger.balance(saas_db, u.id) == 150


def test_210_refund_latest_of_two_passes_shortens_to_remaining_pass(client, core, saas_db, dodo, monkeypatch):
    from saas.billing import ledger, service
    from saas.common import utcnow
    from saas.models.billing import Payment, Subscription

    monkeypatch.setattr(core, "plan_billing", "pass")
    dodo_map_all(saas_db)
    make_user(saas_db, "passlast@example.com")
    h = login(client, "passlast@example.com")
    payments = []
    for _ in range(2):
        r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"},
                        headers=h)
        assert r.status_code == 200, r.text
        p = saas_db.get(Payment, r.json()["payment_id"])
        assert dodo_post(client, dodo_pay(dodo, p.provider_order_id, amount=1500, tax=150)).json()["status"] == "processed"
        payments.append(p)
    saas_db.expire_all()
    p1, p2 = (saas_db.get(Payment, p.id) for p in payments)
    sub = saas_db.get(Subscription, p1.subscription_id)
    full_end = sub.current_period_end
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_211",
                                                   "payment_id": p2.provider_payment_id, "amount": 1500,
                                                   "currency": "USD", "is_partial": False}}
    assert dodo_post(client, refund).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and sub.cancel_at_period_end is True
    assert sub.current_period_end == full_end - timedelta(days=30)
    assert timedelta(days=29, hours=23) < sub.current_period_end - sub.current_period_start <= timedelta(days=30)
    assert service.expire_ended_subscriptions(saas_db, utcnow()) == 0
    assert ledger.balance(saas_db, sub.user_id) == 150


# ---- #329 ------------------------------------------------------------------------------------------

def _wh_count(saas_db, provider, event_id):
    from saas.models.billing import WebhookEvent

    return saas_db.query(WebhookEvent).filter_by(provider=provider, event_id=event_id).count()


def test_329_stripe_updated_before_link_retries_then_applies_and_invoice_preserves_flag(
        client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Subscription

    u = make_user(saas_db, "c26upd@example.com")
    pay = stripe_buy(client, saas_db, "c26upd@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.provider_subscription_id is None  # Stripe links only via session/invoice webhooks
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    upd = {"id": "evt_c26_upd_pre", "type": "customer.subscription.updated", "created": base + 200,
           "data": {"object": {"id": "sub_c26a", "status": "active", "cancel_at_period_end": True}}}
    r = stripe_post(client, upd)
    assert r.status_code == 503 and r.json()["error"] == "retry_later", r.text
    saas_db.expire_all()
    assert _wh_count(saas_db, "stripe", "evt_c26_upd_pre") == 0  # rollback: redelivery must not dedupe
    # Link, then redeliver the SAME event: it applies now.
    assert stripe_post(client, stripe_session(pay, sub="sub_c26a")).json()["status"] == "processed"
    assert stripe_post(client, upd).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.cancel_at_period_end is True and sub.status == "incomplete"  # only a paid invoice activates
    assert _wh_count(saas_db, "stripe", "evt_c26_upd_pre") == 1
    # An older paid invoice still grants its money but preserves the newer cancel snapshot (keep_lifecycle).
    inv = stripe_invoice("in_c26a_1", "sub_c26a", reason="subscription_create", amount=1500,
                         start=t0, end=t0 + month, created=base + 100)
    assert stripe_post(client, inv).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert ledger.balance(saas_db, u.id) == 150
    assert sub.status == "active" and sub.cancel_at_period_end is True
    # Stale snapshot after link is still ignored, flag untouched.
    stale = {"id": "evt_c26_upd_stale", "type": "customer.subscription.updated", "created": base + 50,
             "data": {"object": {"id": "sub_c26a", "status": "past_due", "cancel_at_period_end": False}}}
    assert stripe_post(client, stale).json()["status"] == "ignored"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "active" and sub.cancel_at_period_end is True
    # A never-existent subscription id 503s until Stripe abandons (parity with invoice.paid); nothing recorded.
    never = {"id": "evt_c26_upd_never", "type": "customer.subscription.updated", "created": base + 300,
             "data": {"object": {"id": "sub_never_c26", "status": "active", "cancel_at_period_end": True}}}
    r = stripe_post(client, never)
    assert r.status_code == 503 and r.json()["error"] == "retry_later", r.text
    saas_db.expire_all()
    assert _wh_count(saas_db, "stripe", "evt_c26_upd_never") == 0


def test_329_stripe_deleted_before_link_retries_then_ends_and_terminal_paths_hold(
        client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Subscription

    u = make_user(saas_db, "c26del@example.com")
    pay = stripe_buy(client, saas_db, "c26del@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    deleted = {"id": "evt_c26_del_pre", "type": "customer.subscription.deleted", "created": base + 200,
               "data": {"object": {"id": "sub_c26b", "status": "canceled"}}}
    r = stripe_post(client, deleted)
    assert r.status_code == 503 and r.json()["error"] == "retry_later", r.text
    saas_db.expire_all()
    assert _wh_count(saas_db, "stripe", "evt_c26_del_pre") == 0
    assert stripe_post(client, stripe_session(pay, sub="sub_c26b")).json()["status"] == "processed"
    assert stripe_post(client, deleted).json()["status"] == "processed"
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "canceled"
    # An older paid invoice after the (now-applied) delete grants nothing: terminal reject.
    inv = stripe_invoice("in_c26b_1", "sub_c26b", reason="subscription_create", amount=1500,
                         start=t0, end=t0 + month, created=base + 100)
    assert stripe_post(client, inv).json()["status"] == "rejected"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Subscription, sub.id).status == "canceled"
    # Terminal-status ignored path unchanged: a newer updated snapshot cannot resurrect it.
    upd = {"id": "evt_c26_upd_term", "type": "customer.subscription.updated", "created": base + 400,
           "data": {"object": {"id": "sub_c26b", "status": "active", "cancel_at_period_end": False}}}
    assert stripe_post(client, upd).json()["status"] == "ignored"
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "canceled"


def test_329_dodo_ended_before_link_retries_then_applies(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Subscription

    dodo_map_all(saas_db)
    u = make_user(saas_db, "c26dodo@example.com")
    pay = stripe_buy(client, saas_db, "c26dodo@example.com")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.provider_subscription_id is None  # Dodo links only via payment.succeeded
    t0, base = time.time(), int(time.time())
    ended = {"type": "subscription.cancelled", "timestamp": _iso(base + 200),
             "data": {"payload_type": "Subscription", "subscription_id": "sub_c26d", "status": "cancelled"}}
    r = dodo_post(client, ended, msg_id="msg_c26d_pre")
    assert r.status_code == 503 and r.json()["error"] == "retry_later", r.text
    saas_db.expire_all()
    assert _wh_count(saas_db, "dodo", "msg_c26d_pre") == 0
    first = dodo_pay(dodo, pay.provider_order_id, amount=1500, tax=150, sub_ext="sub_c26d",
                     charge_type="new", start=t0)
    assert dodo_post(client, first).json()["status"] == "processed"
    assert dodo_post(client, ended, msg_id="msg_c26d_pre").json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "canceled" and ledger.balance(saas_db, u.id) == 150  # granted credits stay
    # Never-existent id: 503 until Dodo abandons (parity with renewed), nothing recorded.
    never = {"type": "subscription.cancelled", "timestamp": _iso(base + 300),
             "data": {"payload_type": "Subscription", "subscription_id": "sub_never_c26", "status": "cancelled"}}
    r = dodo_post(client, never, msg_id="msg_c26d_never")
    assert r.status_code == 503 and r.json()["error"] == "retry_later", r.text
    saas_db.expire_all()
    assert _wh_count(saas_db, "dodo", "msg_c26d_never") == 0
