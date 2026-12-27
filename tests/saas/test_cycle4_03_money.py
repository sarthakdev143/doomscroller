"""Cycle-4 money lane regressions: #146-#152.

* #146 one active subscription per user, cancel addresses every active sub (BMC routed to its portal)
* #147 provider-confirmed plan switch migrates the subscription and grants the new plan's period
* #148 a paid period clears cancel_at_period_end
* #149 BMC lifecycle events ordered by signed `created`; cancel-before-started is not granted; un-cancel clears canceled_at
* #150 $0 collected does not burn first-purchase status or pay a referral reward
* #151 unmatched Stripe/Dodo/Razorpay payments become PendingClaims for operator review
* #152 Dodo first purchase without a tax field derives pre-tax from our recorded payment amount
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import itertools
import json
import time

import httpx
import pytest

from core_fixtures import PASSWORD, core, csrf, form_fields, login, make_user, outbox_link  # noqa: F401

BMC_SECRET = "bmc_signing_secret"
WHSEC = "whsec_test_secret"
DODO_KEY = b"dodo-signing-key-0123456789abcdef"
DODO_SECRET = "whsec_" + base64.b64encode(DODO_KEY).decode()
RZP_SECRET = "rzp_webhook_secret"
_bmc_delivery = itertools.count(400)
_wire = itertools.count(4000)


# ---- Buy Me a Coffee fixture and helpers -----------------------------------------------------------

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


# ---- Stripe fixture and helpers --------------------------------------------------------------------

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


def stripe_session(payment, *, mode="payment", amount=900, sub=None):
    return {"id": f"evt_{next(_wire)}", "type": "checkout.session.completed",
            "data": {"object": {"id": payment.provider_order_id, "object": "checkout.session", "mode": mode,
                                "client_reference_id": payment.id, "payment_status": "paid", "amount_total": amount,
                                "currency": "usd", "payment_intent": "pi_123", "subscription": sub,
                                "customer": "cus_1"}}}


def stripe_invoice(inv, sub_ext, *, reason, amount, start, end, price_id="price_x", unit=None):
    unit = amount if unit is None else unit
    return {"id": f"evt_{next(_wire)}", "type": "invoice.paid",
            "data": {"object": {"id": inv, "object": "invoice", "billing_reason": reason, "amount_paid": amount,
                                "currency": "usd",
                                "parent": {"type": "subscription_details",
                                           "subscription_details": {"subscription": sub_ext, "metadata": {}}},
                                "lines": {"data": [{"amount": unit, "price": {"id": price_id, "unit_amount": unit,
                                                                             "recurring": {"interval": "month"}},
                                                    "period": {"start": int(start), "end": int(end)}}]}}}}


def stripe_buy(client, saas_db, email, *, kind="pack", slug="pack-60", interval=None):
    from saas.models.billing import Payment

    h = login(client, email)
    body = {"kind": kind, "slug": slug}
    if interval:
        body["interval"] = interval
    r = client.post("/api/billing/checkout", json=body, headers=h)
    assert r.status_code == 200, r.text
    return saas_db.get(Payment, r.json()["payment_id"])


# ---- Dodo fixture and helpers ----------------------------------------------------------------------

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


def _iso(ts):
    from datetime import datetime, timezone

    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


# ---- #146 ------------------------------------------------------------------------------------------

def test_146_second_plan_checkout_blocked_while_one_is_incomplete(client, core, saas_db, bmc):
    make_user(saas_db, "two@example.com")
    h = login(client, "two@example.com")
    assert client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter"}, headers=h).status_code == 200
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter"}, headers=h)
    assert r.status_code == 409 and r.json()["error"] == "already_subscribed"
    assert client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-300"}, headers=h).status_code == 200


def test_146_bmc_membership_deferred_while_another_active_sub_exists(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import PendingClaim, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "double@example.com")
    saas_db.add(Subscription(user_id=u.id, plan_slug="starter", interval="month", status="active", provider="stripe",
                             provider_subscription_id="sub_live", currency="USD", amount_minor=1500,
                             monthly_credits=150))
    saas_db.commit()
    t0 = time.time()
    r = bmc_send(client, "membership.started", bmc_membership(700, "double@example.com", start=t0))
    assert r.json()["status"] == "deferred", r.text
    saas_db.expire_all()
    assert saas_db.query(Subscription).filter_by(user_id=u.id, status="active").count() == 1
    claim = saas_db.query(PendingClaim).filter_by(provider="bmc").one()
    assert claim.reason == "duplicate_active_subscription" and claim.status == "unmatched"
    assert ledger.balance(saas_db, u.id) == 0


def test_146_record_payment_rejects_second_active_sub(client, core, saas_db, stripe):
    from saas.billing import ledger, service
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "crosspay@example.com")
    active = Subscription(user_id=u.id, plan_slug="starter", interval="month", status="active", provider="stripe",
                          provider_subscription_id="sub_one", currency="USD", amount_minor=1500, monthly_credits=150)
    saas_db.add(active)
    saas_db.flush()
    second = Subscription(user_id=u.id, plan_slug="starter", interval="month", status="incomplete", provider="stripe",
                          currency="USD", amount_minor=1500, monthly_credits=150)
    saas_db.add(second)
    saas_db.flush()
    pay = Payment(user_id=u.id, provider="stripe", kind="plan", item_slug="starter", interval="month",
                  currency="USD", amount_minor=1500, list_amount_minor=1500, status="pending",
                  provider_order_id="in_two", subscription_id=second.id)
    saas_db.add(pay)
    saas_db.commit()
    now = time.time()
    result = service.record_subscription_payment(
        saas_db, second, provider_ref="in_two", provider_payment_id="in_two", amount_minor=1500, currency="USD",
        period_start=service.from_unix(now), period_end=service.from_unix(now + 30 * 86400), first=True)
    assert result == "rejected"
    saas_db.flush()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(Subscription, active.id).status == "active"
    assert saas_db.get(Subscription, second.id).status == "incomplete"


def test_146_cancel_addresses_every_active_sub_and_routes_bmc_to_portal(client, core, saas_db, stripe):
    from saas.models.billing import Subscription

    u = make_user(saas_db, "both@example.com")
    stripe_sub = Subscription(user_id=u.id, plan_slug="starter", interval="month", status="active", provider="stripe",
                              provider_subscription_id="sub_both", currency="USD", amount_minor=1500,
                              monthly_credits=150)
    bmc_sub = Subscription(user_id=u.id, plan_slug="starter", interval="month", status="active", provider="bmc",
                           provider_subscription_id="mem_both", currency="USD", amount_minor=1500,
                           monthly_credits=150)
    saas_db.add_all([stripe_sub, bmc_sub])
    saas_db.commit()
    h = login(client, "both@example.com")
    r = client.post("/api/billing/subscription/cancel", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and len(body["subscriptions"]) == 2
    assert body["portal_url"].startswith("https://buymeacoffee.com/")
    assert body["message"]
    saas_db.expire_all()
    assert saas_db.get(Subscription, stripe_sub.id).cancel_at_period_end is True
    assert saas_db.get(Subscription, bmc_sub.id).cancel_at_period_end is False  # #212: portal handles BMC


# ---- #147 ------------------------------------------------------------------------------------------

def test_147_bmc_plan_switch_migrates_plan_credits_and_amount(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Subscription
    from saas.models.core import User

    u = make_user(saas_db, "upgrade@example.com")
    t0, month = time.time() - 7200, 30 * 86400
    assert bmc_send(client, "membership.started", bmc_membership(701, "upgrade@example.com", start=t0)).json()[
        "status"] == "processed"
    pro = bmc_membership(701, "upgrade@example.com", start=t0 + month, level=502, amount=39.0)
    pro["membership_level_name"] = "Pro"
    r = bmc_send(client, "membership.updated", pro)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.query(Subscription).filter_by(user_id=u.id, provider="bmc").one()
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)
    assert saas_db.get(User, u.id).plan_slug == "pro"
    assert ledger.balance(saas_db, u.id) == 650  # 150 starter carried + 500 pro period grant


def test_147_bmc_same_period_plan_switch_is_duplicate_without_amount_mutation(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Subscription

    u = make_user(saas_db, "sameperiod@example.com")
    t0 = time.time() - 7200
    assert bmc_send(client, "membership.started", bmc_membership(702, "sameperiod@example.com", start=t0)).json()[
        "status"] == "processed"
    same = bmc_membership(702, "sameperiod@example.com", start=t0, level=502, amount=39.0)
    assert bmc_send(client, "membership.updated", same).json()["status"] == "duplicate"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).filter_by(user_id=u.id).one()
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("starter", 150, 1500)
    assert ledger.balance(saas_db, u.id) == 150


def test_147_stripe_subscription_update_migrates_plan_and_period(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Subscription
    from saas.models.core import User

    u = make_user(saas_db, "stripeup@example.com")
    pay = stripe_buy(client, saas_db, "stripeup@example.com", kind="plan", slug="starter", interval="month")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, mode="subscription", sub="sub_up")).json()["status"] == "processed"
    t0, month = time.time(), 30 * 86400
    assert stripe_post(client, stripe_invoice("in_up1", "sub_up", reason="subscription_create", amount=1500,
                                              start=t0, end=t0 + month)).json()["status"] == "processed"
    r = stripe_post(client, stripe_invoice("in_up2", "sub_up", reason="subscription_update", amount=3900,
                                           start=t0 + month, end=t0 + 2 * month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)
    assert saas_db.get(User, u.id).plan_slug == "pro"
    assert ledger.balance(saas_db, u.id) == 650
    # A wrong amount on an update never mutates the subscription.
    bad = stripe_post(client, stripe_invoice("in_up3", "sub_up", reason="subscription_update", amount=100,
                                             start=t0 + 2 * month, end=t0 + 3 * month))
    assert bad.json()["status"] == "rejected"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)


def test_147_dodo_plan_change_migrates_plan_and_grants_new_plan_period(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Subscription
    from saas.models.core import User

    dodo_map_all(saas_db)
    u = make_user(saas_db, "dodoup@example.com")
    h = login(client, "dodoup@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"}, headers=h)
    assert r.status_code == 200, r.text
    from saas.models.billing import Payment

    pay = saas_db.get(Payment, r.json()["payment_id"])
    sub = saas_db.get(Subscription, pay.subscription_id)
    t0, month = time.time(), 30 * 86400
    assert dodo_post(client, dodo_pay(dodo, pay.provider_order_id, amount=1500, sub_ext="sub_du",
                                      charge_type="new", start=t0)).json()["status"] == "processed"
    change = dodo_pay(dodo, pay.provider_order_id, amount=3900, tax=390, sub_ext="sub_du",
                      charge_type="plan_change", start=t0 + month)
    change["data"]["payment_id"] = "pay_du_change"
    r = dodo_post(client, change)
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)
    assert saas_db.get(User, u.id).plan_slug == "pro"
    assert ledger.balance(saas_db, u.id) == 650


# ---- #148 ------------------------------------------------------------------------------------------

def test_148_paid_renewal_clears_cancel_at_period_end(client, core, saas_db, stripe):
    from saas.billing import service
    from saas.common import utcnow
    from saas.models.billing import Payment, Subscription

    u = make_user(saas_db, "renew@example.com")
    pay = stripe_buy(client, saas_db, "renew@example.com", kind="plan", slug="starter", interval="month")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, mode="subscription", sub="sub_re")).json()["status"] == "processed"
    t0, month = time.time(), 30 * 86400
    assert stripe_post(client, stripe_invoice("in_re1", "sub_re", reason="subscription_create", amount=1500,
                                              start=t0, end=t0 + month)).json()["status"] == "processed"
    updated = {"id": f"evt_{next(_wire)}", "type": "customer.subscription.updated", "created": int(time.time()),
               "data": {"object": {"id": "sub_re", "status": "active", "cancel_at_period_end": True}}}
    assert stripe_post(client, updated).json()["status"] == "processed"
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).cancel_at_period_end is True
    assert stripe_post(client, stripe_invoice("in_re2", "sub_re", reason="subscription_cycle", amount=1500,
                                              start=t0 + month, end=t0 + 2 * month)).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.cancel_at_period_end is False and sub.canceled_at is None
    assert service.expire_ended_subscriptions(saas_db, utcnow() + __import__("datetime").timedelta(days=65)) == 0


# ---- #149 ------------------------------------------------------------------------------------------

def test_149_bmc_stale_event_dropped_and_real_un_cancel_clears_canceled_at(client, core, saas_db, bmc):
    from saas.common import utcnow
    from saas.models.billing import Subscription

    u = make_user(saas_db, "order@example.com")
    t = int(time.time()) - 7200
    assert bmc_send(client, "membership.started", bmc_membership(710, "order@example.com", start=t),
                    created=t).json()["status"] == "processed"
    cancelled = bmc_membership(710, "order@example.com", start=t, status="canceled", cancel_at_end="true")
    assert bmc_send(client, "membership.cancelled", cancelled, created=t + 10).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).one()
    assert sub.cancel_at_period_end is True and sub.canceled_at is not None
    stale = bmc_membership(710, "order@example.com", start=t, cancel_at_end="false")
    assert bmc_send(client, "membership.updated", stale, created=t + 5).json()["status"] == "ignored"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.cancel_at_period_end is True and sub.canceled_at is not None
    real = bmc_membership(710, "order@example.com", start=t, cancel_at_end="false")
    bmc_send(client, "membership.updated", real, created=t + 20)
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.cancel_at_period_end is False and sub.canceled_at is None


def test_149_bmc_cancel_before_started_does_not_grant_a_period(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.core import User

    u = make_user(saas_db, "cancelrace@example.com")
    t = int(time.time()) - 7200
    cancelled = bmc_membership(711, "cancelrace@example.com", start=t, status="canceled", cancel_at_end="false")
    r = bmc_send(client, "membership.cancelled", cancelled, created=t)
    assert r.status_code == 200 and r.json()["status"] in ("processed", "deferred")
    started = bmc_membership(711, "cancelrace@example.com", start=t)
    r = bmc_send(client, "membership.started", started, created=t + 1)
    assert r.json()["status"] in ("deferred", "rejected")
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(User, u.id).plan_slug == "free"


# ---- #150 ------------------------------------------------------------------------------------------

def test_150_zero_collected_invoice_does_not_reward_referral_or_burn_first_purchase(client, core, saas_db, stripe):
    from saas.billing import ledger, service
    from saas.models.billing import Payment, Referral, Subscription
    from saas.models.core import User

    referrer = make_user(saas_db, "refz@example.com")
    client.post("/auth/signup", json={"email": "friendz@example.com", "password": PASSWORD,
                                      "ref": referrer.referral_code, **form_fields()})
    client.post(f"/auth/verify/{outbox_link('/auth/verify/')}", follow_redirects=False)
    friend = saas_db.query(User).filter(User.email == "friendz@example.com").one()
    pay = stripe_buy(client, saas_db, "friendz@example.com", kind="plan", slug="starter", interval="month")
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, stripe_session(pay, mode="subscription", sub="sub_z")).json()["status"] == "processed"
    t0, month = time.time(), 30 * 86400
    assert stripe_post(client, stripe_invoice("in_z", "sub_z", reason="subscription_create", amount=0,
                                              start=t0, end=t0 + month)).json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, sub.user_id) == 150  # credits still granted for the $0 trial period
    assert ledger.balance(saas_db, referrer.id) == 0
    assert saas_db.query(Referral).one().status == "pending"
    friend = saas_db.get(User, friend.id)
    assert friend.first_paid_at is None and service._first_purchase_used(friend) is False
    # The next invoice that actually collects money sets first-paid and pays the referral once.
    assert stripe_post(client, stripe_invoice("in_z2", "sub_z", reason="subscription_cycle", amount=1500,
                                              start=t0 + month, end=t0 + 2 * month)).json()["status"] == "processed"
    saas_db.expire_all()
    assert saas_db.get(User, friend.id).first_paid_at is not None
    assert ledger.balance(saas_db, referrer.id) == core.referral_reward_credits
    assert saas_db.query(Referral).one().status == "rewarded"


# ---- #151 ------------------------------------------------------------------------------------------

def test_151_unmatched_provider_payments_become_pending_claims(client, core, saas_db, stripe, dodo, monkeypatch):
    from saas.billing import bmc
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent

    # Stripe: a checkout session whose payment id we have never heard of (e.g. after a restore).
    unknown_session = {"id": f"evt_{next(_wire)}", "type": "checkout.session.completed",
                       "data": {"object": {"id": "cs_unknown", "object": "checkout.session", "mode": "payment",
                                           "client_reference_id": "pay_missing", "payment_status": "paid",
                                           "amount_total": 900, "currency": "usd", "payment_intent": "pi_unknown",
                                           "customer_email": "lost@example.com"}}}
    assert stripe_post(client, unknown_session).json()["status"] == "deferred"
    claim = saas_db.query(PendingClaim).filter_by(provider="stripe").one()
    assert claim.status == "unmatched" and claim.reason == "no_matching_payment"
    assert claim.email == "lost@example.com"

    # Dodo: payment.succeeded with no subscription and no local checkout row.
    dodo_map_all(saas_db)
    lost = {"type": "payment.succeeded", "data": {
        "payload_type": "Payment", "payment_id": "pay_lost", "status": "succeeded",
        "checkout_session_id": "cks_lost", "total_amount": 981, "tax": 81, "currency": "USD", "metadata": {},
        "customer": {"email": "lostd@example.com"}}}
    assert dodo_post(client, lost).json()["status"] == "deferred"
    claim = saas_db.query(PendingClaim).filter_by(provider="dodo").one()
    assert claim.status == "unmatched" and claim.reason == "no_matching_payment"
    assert claim.external_id == "pay:pay_lost"

    # Razorpay: payment_link.paid for a link we have never seen.
    monkeypatch.setattr(core, "razorpay_webhook_secret", RZP_SECRET)
    event = {"event": "payment_link.paid", "payload": {
        "payment_link": {"entity": {"id": "plink_lost", "reference_id": "pay_missing", "status": "paid"}},
        "payment": {"entity": {"id": "pay_rzp_lost", "amount": 49900, "currency": "INR", "status": "captured"}}}}
    body = json.dumps(event).encode()
    sig = hmac.new(RZP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    r = client.post("/webhooks/razorpay", content=body,
                    headers={"X-Razorpay-Signature": sig, "X-Razorpay-Event-Id": "evt_lost",
                             "Content-Type": "application/json"})
    assert r.json()["status"] == "deferred"
    claim = saas_db.query(PendingClaim).filter_by(provider="razorpay").one()
    assert claim.status == "unmatched" and claim.reason == "no_matching_payment"

    # Logged high and visible to an operator; BMC's auto-claim ignores them.
    assert saas_db.query(SecurityEvent).filter_by(kind="payment_unmatched_captured").count() >= 3
    u = make_user(saas_db, "operator@example.com")
    assert bmc.claim_pending(saas_db, u) == 0
    assert saas_db.query(PendingClaim).filter_by(status="unmatched").count() == 3


# ---- #152 ------------------------------------------------------------------------------------------

def test_152_dodo_tax_absent_derives_pre_tax_from_recorded_amount(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Payment
    from saas.models.core import User

    dodo_map_all(saas_db)
    u = make_user(saas_db, "notax@example.com")
    h = login(client, "notax@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-60"}, headers=h)
    pay = saas_db.get(Payment, r.json()["payment_id"])
    ev = dodo_pay(dodo, pay.provider_order_id, amount=900, tax=None)
    ev["data"]["total_amount"] = 1079
    assert dodo_post(client, ev).json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 60
    paid = saas_db.get(Payment, pay.id)
    assert paid.meta.get("dodo_total") == 1079

    # gross below list stays a mismatch
    h2 = login(client, "notax@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-60"}, headers=h2)
    under = saas_db.get(Payment, r.json()["payment_id"])
    ev = dodo_pay(dodo, under.provider_order_id, amount=900, tax=None)
    ev["data"]["total_amount"] = 500
    assert dodo_post(client, ev).json()["status"] == "rejected"
    saas_db.expire_all()
    assert "payment_mismatch" in saas_db.get(User, u.id).flags and ledger.balance(saas_db, u.id) == 60

    # tax present but inconsistent stays a mismatch
    r = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-60"}, headers=h2)
    wrong = saas_db.get(Payment, r.json()["payment_id"])
    ev = dodo_pay(dodo, wrong.provider_order_id, amount=900, tax=81)
    ev["data"]["total_amount"] = 1100
    assert dodo_post(client, ev).json()["status"] == "rejected"
