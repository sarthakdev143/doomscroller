"""Checkout, webhooks (signature, replay, tampering, idempotency), subscriptions, refunds, promos, referrals."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import timedelta

import httpx
import pytest

from core_fixtures import PASSWORD, core, csrf, form_fields, login, make_user, outbox_link  # noqa: F401

WHSEC = "whsec_test_secret"
RZP_SECRET = "rzp_webhook_secret"


@pytest.fixture()
def stripe(core, monkeypatch):
    """Stripe configured, its HTTP API mocked. Returns the list of captured requests."""
    from saas.billing import providers

    monkeypatch.setattr(core, "payment_provider_default", "stripe")  # dormant unless selected
    monkeypatch.setattr(core, "stripe_secret_key", "sk_test_123")
    monkeypatch.setattr(core, "stripe_webhook_secret", WHSEC)
    calls: list[httpx.Request] = []
    counter = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/v1/checkout/sessions":
            counter["n"] += 1
            return httpx.Response(200, json={"id": f"cs_test_{counter['n']}", "url": f"https://checkout.stripe.test/{counter['n']}"})
        if request.url.path.startswith("/v1/subscriptions/"):
            return httpx.Response(200, json={"id": "sub_ext", "cancel_at_period_end": True})
        return httpx.Response(404, json={})

    monkeypatch.setattr(providers, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    return calls


def stripe_post(client, event: dict, *, secret: str = WHSEC, ts: int | None = None, tamper: bool = False):
    body = json.dumps(event).encode()
    t = int(time.time()) if ts is None else ts
    sig = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    if tamper:
        body = body.replace(b"900", b"100")
    return client.post("/webhooks/stripe", content=body,
                       headers={"Stripe-Signature": f"t={t},v1={sig},v0=ignored", "Content-Type": "application/json"})


def _buy(client, h, kind="pack", slug="pack-60", **extra):
    r = client.post("/api/billing/checkout", json={"kind": kind, "slug": slug, **extra}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def _session_event(payment, *, evt="evt_1", amount=900, currency="usd", mode="payment", status="paid", sub=None):
    return {"id": evt, "type": "checkout.session.completed",
            "data": {"object": {"id": payment.provider_order_id, "object": "checkout.session", "mode": mode,
                                "client_reference_id": payment.id, "payment_status": status, "amount_total": amount,
                                "currency": currency, "payment_intent": "pi_123", "subscription": sub,
                                "customer": "cus_1"}}}


# ---- catalog & tiers ------------------------------------------------------------------------------

def test_catalog_regional_display(client, core, monkeypatch):
    # Regional tiers apply only with providers that can charge them (not Buy Me a Coffee).
    monkeypatch.setattr(core, "payment_provider_default", "stripe")
    monkeypatch.setattr(core, "payment_provider_inr", "razorpay")
    us = client.get("/api/billing/catalog?country=US").json()
    india = client.get("/api/billing/catalog?country=IN").json()
    ppp = client.get("/api/billing/catalog?country=PK").json()
    assert us["currency"] == "USD" and india["currency"] == "INR"
    starter_us = next(p for p in us["plans"] if p["slug"] == "starter")
    starter_in = next(p for p in india["plans"] if p["slug"] == "starter")
    starter_pk = next(p for p in ppp["plans"] if p["slug"] == "starter")
    assert starter_us["prices"]["month"]["display"] == "$15"
    assert starter_in["prices"]["month"]["currency"] == "INR"
    assert starter_pk["prices"]["month"]["amount_minor"] < starter_us["prices"]["month"]["amount_minor"]
    assert all(p["slug"] != "free" for p in us["plans"])
    assert [k["credits"] for k in us["packs"]] == [60, 300, 1000]


def test_checkout_tier_comes_from_server_country_not_the_client(client, core, saas_db, stripe, monkeypatch):
    from saas.models.billing import Payment

    make_user(saas_db, "tier@example.com")
    h = login(client, "tier@example.com")
    out = _buy(client, h)  # no trusted country header: default USD tier even if the page showed INR
    assert saas_db.get(Payment, out["payment_id"]).currency == "USD"
    monkeypatch.setattr(core, "trust_proxy", "cloudflare")
    out = client.post("/api/billing/checkout?country=US", json={"kind": "pack", "slug": "pack-60"},
                      headers={**h, "CF-IPCountry": "PK"}).json()
    p = saas_db.get(Payment, out["payment_id"])
    assert (p.currency, p.tier, p.amount_minor) == ("USD", "ppp_low", 500)


def test_checkout_sends_server_price_to_stripe(client, core, saas_db, stripe):
    make_user(saas_db, "form@example.com")
    h = login(client, "form@example.com")
    out = _buy(client, h, slug="pack-300")
    assert out["redirect_url"].startswith("https://checkout.stripe.test/")
    req = stripe[-1]
    form = dict(httpx.QueryParams(req.content.decode()))
    assert form["mode"] == "payment" and form["client_reference_id"] == out["payment_id"]
    assert form["line_items[0][price_data][unit_amount]"] == "3500"
    assert form["line_items[0][price_data][currency]"] == "usd"
    assert form["payment_intent_data[metadata][payment_id]"] == out["payment_id"]
    assert req.headers["idempotency-key"] == f"checkout-{out['payment_id']}"
    assert req.headers["authorization"] == "Bearer sk_test_123"


def test_unverified_users_cannot_check_out(client, core, saas_db, stripe):
    make_user(saas_db, "unv@example.com", verified=False)
    h = login(client, "unv@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-60"}, headers=h)
    assert r.status_code == 403 and r.json()["error"] == "email_unverified"


# ---- Stripe webhooks ------------------------------------------------------------------------------

def test_stripe_pack_purchase_is_credited_once(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment

    u = make_user(saas_db, "buyer@example.com")
    h = login(client, "buyer@example.com")
    pay = saas_db.get(Payment, _buy(client, h)["payment_id"])
    assert stripe_post(client, _session_event(pay)).json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 60
    assert stripe_post(client, _session_event(pay)).json()["duplicate"] is True  # same event replayed
    assert stripe_post(client, _session_event(pay, evt="evt_2")).json()["status"] == "duplicate"  # new id, same order
    assert ledger.balance(saas_db, u.id) == 60
    saas_db.refresh(pay)
    assert pay.status == "paid" and pay.provider_payment_id == "pi_123"


def test_stripe_signature_failures(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment

    u = make_user(saas_db, "sig@example.com")
    h = login(client, "sig@example.com")
    pay = saas_db.get(Payment, _buy(client, h)["payment_id"])
    ev = _session_event(pay)
    assert stripe_post(client, ev, secret="whsec_wrong").status_code == 400
    assert stripe_post(client, ev, ts=int(time.time()) - 3600).status_code == 400  # replayed outside tolerance
    assert stripe_post(client, ev, tamper=True).status_code == 400  # body changed after signing
    r = client.post("/webhooks/stripe", content=json.dumps(ev), headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    assert ledger.balance(saas_db, u.id) == 0


def test_stripe_amount_tampering_is_refused(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment
    from saas.models.core import User

    u = make_user(saas_db, "tamper@example.com")
    h = login(client, "tamper@example.com")
    pay = saas_db.get(Payment, _buy(client, h)["payment_id"])
    r = stripe_post(client, _session_event(pay, amount=1))
    assert r.json()["status"] == "rejected"
    r = stripe_post(client, _session_event(pay, evt="evt_cur", currency="inr"))
    assert r.json()["status"] == "rejected"
    assert ledger.balance(saas_db, u.id) == 0
    saas_db.expire_all()
    assert "payment_mismatch" in saas_db.get(User, u.id).flags
    # A real session id for someone else's payment is not accepted either.
    other = _session_event(pay, evt="evt_x")
    other["data"]["object"]["id"] = "cs_someone_else"
    assert stripe_post(client, other).json()["status"] == "ignored"


def test_unpaid_async_session_waits_for_async_success(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment

    u = make_user(saas_db, "async@example.com")
    h = login(client, "async@example.com")
    pay = saas_db.get(Payment, _buy(client, h)["payment_id"])
    assert stripe_post(client, _session_event(pay, status="unpaid")).json()["status"] == "ignored"
    ev = _session_event(pay, evt="evt_async")
    ev["type"] = "checkout.session.async_payment_succeeded"
    assert stripe_post(client, ev).json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 60


def _invoice(evt, inv, sub_ext, *, reason, amount, start, end, meta=None, created=None):
    return {"id": evt, "type": "invoice.paid", "created": int(time.time()) if created is None else created,
            "data": {"object": {"id": inv, "object": "invoice", "billing_reason": reason, "amount_paid": amount,
                                "currency": "usd",
                                "parent": {"type": "subscription_details",
                                           "subscription_details": {"subscription": sub_ext, "metadata": meta or {}}},
                                "lines": {"data": [{"period": {"start": int(start), "end": int(end)}}]}}}}


def test_stripe_subscription_grants_monthly_with_rollover_cap(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "subber@example.com")
    h = login(client, "subber@example.com")
    out = _buy(client, h, kind="plan", slug="starter", interval="month")
    pay = saas_db.get(Payment, out["payment_id"])
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.status == "incomplete" and pay.amount_minor == 1500
    form = dict(httpx.QueryParams(stripe[-1].content.decode()))
    assert form["mode"] == "subscription" and form["line_items[0][price_data][recurring][interval]"] == "month"
    assert form["subscription_data[metadata][sub_id]"] == sub.id

    assert stripe_post(client, _session_event(pay, mode="subscription", sub="sub_ext_1")).json()["status"] == "processed"
    t0 = time.time()
    month = 30 * 86400
    r = stripe_post(client, _invoice("evt_i1", "in_1", "sub_ext_1", reason="subscription_create", amount=1500,
                                     start=t0, end=t0 + month))
    assert r.json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150 and saas_db.get(User, u.id).plan_slug == "starter"
    r = stripe_post(client, _invoice("evt_i2", "in_2", "sub_ext_1", reason="subscription_cycle", amount=1500,
                                     start=t0 + month, end=t0 + 2 * month))
    assert r.json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 300  # 150 carried (cap = 1 month) + 150
    r = stripe_post(client, _invoice("evt_i3", "in_3", "sub_ext_1", reason="subscription_cycle", amount=1500,
                                     start=t0 + 2 * month, end=t0 + 3 * month))
    assert ledger.balance(saas_db, u.id) == 300  # 150 above the cap expired, then 150 granted
    assert stripe_post(client, _invoice("evt_i3b", "in_3", "sub_ext_1", reason="subscription_cycle", amount=1500,
                                        start=t0 + 2 * month, end=t0 + 3 * month)).json()["status"] == "duplicate"
    bad = stripe_post(client, _invoice("evt_i4", "in_4", "sub_ext_1", reason="subscription_cycle", amount=100,
                                       start=t0 + 3 * month, end=t0 + 4 * month))
    assert bad.json()["status"] == "rejected"
    assert ledger.balance(saas_db, u.id) == 300

    deleted = {"id": "evt_del", "type": "customer.subscription.deleted", "created": int(time.time()),
               "data": {"object": {"id": "sub_ext_1"}}}
    assert stripe_post(client, deleted).json()["status"] == "processed"
    saas_db.expire_all()
    assert saas_db.get(User, u.id).plan_slug == "free"
    assert ledger.balance(saas_db, u.id) == 300  # credits already granted stay


def test_invoice_before_link_uses_metadata_or_retries(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment

    u = make_user(saas_db, "early@example.com")
    h = login(client, "early@example.com")
    pay = saas_db.get(Payment, _buy(client, h, kind="plan", slug="starter", interval="month")["payment_id"])
    t0 = time.time()
    r = stripe_post(client, _invoice("evt_e1", "in_e1", "sub_unknown", reason="subscription_create", amount=1500,
                                     start=t0, end=t0 + 86400 * 30))
    assert r.status_code == 503  # Stripe will redeliver after checkout.session.completed links it
    r = stripe_post(client, _invoice("evt_e2", "in_e1", "sub_unknown", reason="subscription_create", amount=1500,
                                     start=t0, end=t0 + 86400 * 30,
                                     meta={"sub_id": pay.subscription_id, "payment_id": pay.id}))
    assert r.json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 150
    forged = stripe_post(client, _invoice("evt_e3", "in_e2", "sub_other", reason="subscription_create", amount=1500,
                                          start=t0, end=t0 + 86400 * 30,
                                          meta={"sub_id": pay.subscription_id, "payment_id": "pay_forged"}))
    assert forged.status_code == 503


def test_zero_dollar_subscription_invoice_activates_and_renews(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "zeroinv@example.com")
    h = login(client, "zeroinv@example.com")
    pay = saas_db.get(Payment, _buy(client, h, kind="plan", slug="starter", interval="month")["payment_id"])
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, _session_event(pay, mode="subscription", sub="sub_ext_z")).json()["status"] == \
        "processed"
    t0, month = time.time(), 30 * 86400
    r = stripe_post(client, _invoice("evt_z1", "in_z1", "sub_ext_z", reason="subscription_create", amount=0,
                                     start=t0, end=t0 + month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    user = saas_db.get(User, u.id)
    assert user.plan_slug == "starter" and "payment_mismatch" not in user.flags
    assert saas_db.get(Subscription, sub.id).status == "active"
    paid = saas_db.get(Payment, pay.id)
    assert paid.status == "paid" and "mismatch" not in (paid.meta or {})
    assert ledger.balance(saas_db, u.id) == 150

    r = stripe_post(client, _invoice("evt_z2", "in_z2", "sub_ext_z", reason="subscription_cycle", amount=0,
                                     start=t0 + month, end=t0 + 2 * month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 300
    assert "payment_mismatch" not in saas_db.get(User, u.id).flags


def test_zero_amount_is_not_accepted_for_one_time_or_wrong_currency(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    # One-time pack: a $0 checkout session is still an amount mismatch.
    u = make_user(saas_db, "zeropack@example.com")
    h = login(client, "zeropack@example.com")
    pay = saas_db.get(Payment, _buy(client, h)["payment_id"])
    r = stripe_post(client, _session_event(pay, amount=0, evt="evt_zp0"))
    assert r.json()["status"] == "rejected"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert "payment_mismatch" in saas_db.get(User, u.id).flags
    assert saas_db.get(Payment, pay.id).status == "pending"

    # Subscription: a $0 invoice in the wrong currency is still refused; the sub stays incomplete.
    u2 = make_user(saas_db, "zerocur@example.com")
    h2 = login(client, "zerocur@example.com")
    pay2 = saas_db.get(Payment, _buy(client, h2, kind="plan", slug="starter", interval="month")["payment_id"])
    sub2 = saas_db.get(Subscription, pay2.subscription_id)
    assert stripe_post(client, _session_event(pay2, mode="subscription", sub="sub_ext_c",
                                              evt="evt_zc0")).json()["status"] == "processed"
    t0, month = time.time(), 30 * 86400
    ev = _invoice("evt_c1", "in_c1", "sub_ext_c", reason="subscription_create", amount=0, start=t0, end=t0 + month)
    ev["data"]["object"]["currency"] = "inr"
    r = stripe_post(client, ev)
    assert r.json()["status"] == "rejected"
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub2.id).status == "incomplete"
    assert ledger.balance(saas_db, u2.id) == 0
    assert "payment_mismatch" in saas_db.get(User, u2.id).flags


def test_refund_after_spending_clamps_and_holds_account(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment
    from saas.models.core import User

    u = make_user(saas_db, "refund@example.com")
    h = login(client, "refund@example.com")
    pay = saas_db.get(Payment, _buy(client, h)["payment_id"])
    stripe_post(client, _session_event(pay))
    ledger.reserve(saas_db, u.id, "job_spent", 50)
    ledger.settle(saas_db, "job_spent", 50)
    saas_db.commit()
    ev = {"id": "evt_ref", "type": "charge.refunded",
          "data": {"object": {"id": "ch_1", "amount": 900, "amount_refunded": 900, "payment_intent": "pi_123",
                              "metadata": {}}}}
    assert stripe_post(client, ev).json()["status"] == "processed"
    saas_db.expire_all()
    user = saas_db.get(User, u.id)
    assert ledger.balance(saas_db, u.id) == 0  # never negative
    assert user.billing_hold is True and user.flags["refund"]["shortfall"] == 50
    assert saas_db.get(Payment, pay.id).status == "refunded"
    r = client.post("/api/jobs", json={"source_url": "https://youtube.com/watch?v=x"}, headers=csrf(client))
    assert r.json()["error"] == "billing_hold"


def test_partial_refund_and_chargeback(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment
    from saas.models.core import User

    u = make_user(saas_db, "partial@example.com")
    h = login(client, "partial@example.com")
    pay = saas_db.get(Payment, _buy(client, h)["payment_id"])
    stripe_post(client, _session_event(pay))
    ev = {"id": "evt_p1", "type": "charge.refunded",
          "data": {"object": {"id": "ch_1", "amount": 900, "amount_refunded": 450, "payment_intent": "pi_123"}}}
    stripe_post(client, ev)
    assert ledger.balance(saas_db, u.id) == 30
    saas_db.expire_all()
    assert saas_db.get(User, u.id).billing_hold is False
    dispute = {"id": "evt_d1", "type": "charge.dispute.created",
               "data": {"object": {"id": "dp_1", "charge": "ch_1", "payment_intent": "pi_123", "amount": 900}}}
    assert stripe_post(client, dispute).json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(User, u.id).billing_hold is True
    assert saas_db.get(Payment, pay.id).status == "disputed"


# ---- Razorpay -------------------------------------------------------------------------------------

class FakeRazorpay(list):
    """The Razorpay API as far as we use it, in memory: the requests it got (the list itself), its payment links,
    subscriptions and plans. Nothing reaches the network."""

    def __init__(self):
        super().__init__()
        self.links: dict[str, dict] = {}
        self.plans: dict[str, dict] = {}
        self.n = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.append(request)
        path, body = request.url.path, json.loads(request.content or b"{}")
        if request.method == "GET" and path.startswith("/v1/payment_links/"):
            link = self.links.get(path.rsplit("/", 1)[1])
            return httpx.Response(200, json=link) if link else httpx.Response(404, json={"error": {}})
        if request.method == "POST" and path.endswith("/cancel"):
            return httpx.Response(200, json={"status": "active"})
        self.n += 1
        if path == "/v1/payment_links":
            link = {"id": f"plink_{self.n}", "amount": body["amount"], "currency": body["currency"], "amount_paid": 0,
                    "reference_id": body["reference_id"], "status": "created", "payments": None,
                    "short_url": f"https://rzp.test/{self.n}"}
            self.links[link["id"]] = link
            return httpx.Response(200, json=link)
        if path == "/v1/subscriptions":
            return httpx.Response(200, json={"id": f"sub_rzp_{self.n}", "short_url": f"https://rzp.test/s{self.n}",
                                             "status": "created"})
        if path == "/v1/plans":
            self.plans[f"plan_{self.n}"] = body
            return httpx.Response(200, json={"id": f"plan_{self.n}", **body})
        return httpx.Response(404, json={})

    def pay(self, link_id: str, amount: int | None = None) -> dict:
        """The buyer pays the link on Razorpay. Returns the matching payment_link.paid webhook event."""
        link = self.links[link_id]
        paid = link["amount"] if amount is None else amount
        link.update(status="paid", amount_paid=paid, payments=[
            {"payment_id": f"pay_{link_id}", "amount": paid, "status": "captured", "method": "upi"}])
        return {"event": "payment_link.paid", "payload": {
            "payment_link": {"entity": {k: v for k, v in link.items() if k != "payments"}},
            "payment": {"entity": {"id": f"pay_{link_id}", "amount": paid, "currency": link["currency"],
                                   "status": "captured"}}}}


@pytest.fixture()
def razorpay(core, monkeypatch):
    from saas.billing import providers

    monkeypatch.setattr(core, "payment_provider_inr", "razorpay")  # dormant unless selected
    monkeypatch.setattr(core, "razorpay_key_id", "rzp_test_key")
    monkeypatch.setattr(core, "razorpay_key_secret", "rzp_test_secret")
    monkeypatch.setattr(core, "razorpay_webhook_secret", RZP_SECRET)
    monkeypatch.setattr(core, "trust_proxy", "cloudflare")
    fake = FakeRazorpay()
    monkeypatch.setattr(providers, "_client", lambda: httpx.Client(transport=httpx.MockTransport(fake.handle)))
    return fake


def rzp_post(client, event, *, secret=RZP_SECRET, event_id="rzp_evt_1"):
    body = json.dumps(event).encode()
    sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/webhooks/razorpay", content=body,
                       headers={"X-Razorpay-Signature": sig, "X-Razorpay-Event-Id": event_id,
                                "Content-Type": "application/json"})


def test_razorpay_inr_pack(client, core, saas_db, razorpay):
    from saas.billing import ledger
    from saas.models.billing import Payment

    u = make_user(saas_db, "india@example.com")
    h = login(client, "india@example.com")
    out = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-60"},
                      headers={**h, "CF-IPCountry": "IN"}).json()
    pay = saas_db.get(Payment, out["payment_id"])
    assert (pay.provider, pay.currency, pay.amount_minor) == ("razorpay", "INR", 49900)
    sent = json.loads(razorpay[-1].content)
    assert sent["amount"] == 49900 and sent["reference_id"] == pay.id and sent["currency"] == "INR"
    event = {"event": "payment_link.paid", "payload": {
        "payment_link": {"entity": {"id": "plink_1", "amount": 49900, "amount_paid": 49900, "currency": "INR",
                                    "reference_id": pay.id, "status": "paid"}},
        "payment": {"entity": {"id": "pay_rzp_1", "amount": 49900, "currency": "INR", "status": "captured"}}}}
    assert rzp_post(client, event, secret="wrong").status_code == 400
    assert rzp_post(client, event).json()["status"] == "processed"
    assert rzp_post(client, event).json()["duplicate"] is True
    assert ledger.balance(saas_db, u.id) == 60
    refund = {"event": "refund.processed", "payload": {
        "refund": {"entity": {"id": "rfnd_1", "payment_id": "pay_rzp_1", "amount": 49900}},
        "payment": {"entity": {"id": "pay_rzp_1", "amount": 49900, "amount_refunded": 49900}}}}
    assert rzp_post(client, refund, event_id="rzp_evt_2").json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 0


def test_razorpay_amount_mismatch(client, core, saas_db, razorpay):
    from saas.billing import ledger
    from saas.models.billing import Payment

    u = make_user(saas_db, "india2@example.com")
    h = login(client, "india2@example.com")
    out = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-60"},
                      headers={**h, "CF-IPCountry": "IN"}).json()
    pay = saas_db.get(Payment, out["payment_id"])
    event = {"event": "payment_link.paid", "payload": {
        "payment_link": {"entity": {"id": "plink_1", "reference_id": pay.id, "status": "paid"}},
        "payment": {"entity": {"id": "pay_rzp_2", "amount": 100, "currency": "INR", "status": "captured"}}}}
    assert rzp_post(client, event).json()["status"] == "rejected"
    assert ledger.balance(saas_db, u.id) == 0


def _manage():
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("saas_manage_rzp", Path(__file__).resolve().parents[2] / "scripts"
                                                  / "saas_manage.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _buy_in(client, email, saas_db, **body):
    from saas.models.billing import Payment

    h = login(client, email)
    r = client.post("/api/billing/checkout", json=body, headers={**h, "CF-IPCountry": "IN"})
    assert r.status_code == 200, r.text
    return saas_db.get(Payment, r.json()["payment_id"])


def _sub_event(name, sub_ext, *, pay_id=None, amount=79900, start=0, end=0, created_at=None):
    payload = {"subscription": {"entity": {"id": sub_ext, "status": "active", "current_start": int(start),
                                           "current_end": int(end)}}}
    if pay_id:
        payload["payment"] = {"entity": {"id": pay_id, "amount": amount, "currency": "INR", "status": "captured"}}
    return {"event": name, "created_at": int(time.time()) if created_at is None else created_at, "payload": payload}


def test_rzp_map_and_subscription_charged_grants_monthly_with_rollover_cap(client, core, saas_db, razorpay, capsys):
    from saas.billing import ledger
    from saas.models.billing import Price, Subscription
    from saas.models.core import User

    assert _manage().main(["rzp-map", "plan", "starter", "--interval", "month", "--plan-id", "plan_ABC",
                           "--tier", "in"]) == 0
    assert "must charge exactly ₹799" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        _manage().main(["rzp-map", "plan", "starter", "--plan-id", "nope"])
    saas_db.expire_all()
    row = saas_db.query(Price).filter_by(item_slug="starter", interval="month", currency="INR").one()
    assert row.provider_refs["razorpay_plan_id"] == "plan_ABC"

    u = make_user(saas_db, "rzpsub@example.com")
    pay = _buy_in(client, "rzpsub@example.com", saas_db, kind="plan", slug="starter", interval="month")
    sent = json.loads(razorpay[-1].content)
    assert razorpay[-1].url.path == "/v1/subscriptions" and sent["plan_id"] == "plan_ABC"
    sub = saas_db.get(Subscription, pay.subscription_id)
    ext = sub.provider_subscription_id
    assert ext.startswith("sub_rzp_") and sub.status == "incomplete" and not sub.manual_renewal

    t0, month = time.time(), 30 * 86400
    for i, expect in ((1, 150), (2, 300), (3, 300)):  # 150 carried at most (cap = 1 month), then 150 more
        ev = _sub_event("subscription.charged", ext, pay_id=f"pay_c{i}", start=t0 + (i - 1) * month, end=t0 + i * month)
        assert rzp_post(client, ev, event_id=f"evt_c{i}").json()["status"] == "processed"
        assert ledger.balance(saas_db, u.id) == expect
    bad = _sub_event("subscription.charged", ext, pay_id="pay_c4", amount=100, start=t0 + 3 * month, end=t0 + 4 * month)
    assert rzp_post(client, bad, event_id="evt_c4").json()["status"] == "rejected"
    assert ledger.balance(saas_db, u.id) == 300
    saas_db.expire_all()
    assert saas_db.get(User, u.id).plan_slug == "starter"


@pytest.mark.parametrize("ending", ["subscription.cancelled", "subscription.completed"])
def test_rzp_subscription_cancelled_or_completed_ends_the_period(client, core, saas_db, razorpay, ending):
    from saas.billing import ledger
    from saas.models.billing import Price, Subscription
    from saas.models.core import User

    row = saas_db.query(Price).filter_by(item_slug="starter", interval="month", currency="INR").one()
    row.provider_refs = {"razorpay_plan_id": "plan_X"}
    saas_db.commit()
    u = make_user(saas_db, "rzpend@example.com")
    pay = _buy_in(client, "rzpend@example.com", saas_db, kind="plan", slug="starter", interval="month")
    ext = saas_db.get(Subscription, pay.subscription_id).provider_subscription_id
    t0 = time.time()
    rzp_post(client, _sub_event("subscription.charged", ext, pay_id="pay_e1", start=t0, end=t0 + 86400 * 30),
             event_id="evt_e1")
    assert rzp_post(client, _sub_event(ending, ext), event_id="evt_e2").json()["status"] == "processed"
    saas_db.expire_all()
    assert saas_db.get(Subscription, pay.subscription_id).status == "canceled"
    assert saas_db.get(User, u.id).plan_slug == "free"
    assert ledger.balance(saas_db, u.id) == 150  # credits stay until used


@pytest.mark.parametrize("order", ["return_page_first", "webhook_first"])
def test_rzp_reconcile_and_webhook_in_either_order_grant_once(client, core, saas_db, razorpay, order):
    from saas.billing import ledger, razorpay_sync
    from saas.models.billing import Payment

    u = make_user(saas_db, f"{order}@example.com")
    pay = _buy_in(client, f"{order}@example.com", saas_db, kind="pack", slug="pack-60")
    event = razorpay.pay(pay.provider_order_id)
    if order == "webhook_first":
        assert rzp_post(client, event).json()["status"] == "processed"
    r = client.get(f"/billing/return?payment_id={pay.id}", follow_redirects=False)
    assert r.headers["location"] == "/app/billing?status=paid"
    if order == "return_page_first":
        assert any(c.method == "GET" for c in razorpay)  # it asked Razorpay instead of waiting
        assert rzp_post(client, event).json()["status"] == "duplicate"
    saas_db.expire_all()
    assert razorpay_sync.reconcile(saas_db, saas_db.get(Payment, pay.id)) == "duplicate"
    assert razorpay_sync.tick(saas_db) == {"reminded": 0}  # nothing open any more
    assert ledger.balance(saas_db, u.id) == 60
    p = saas_db.get(Payment, pay.id)
    assert p.status == "paid" and p.provider_payment_id == f"pay_{pay.provider_order_id}"


def test_rzp_tick_rechecks_the_amount_and_closes_expired_links(client, core, saas_db, razorpay):
    from saas.billing import ledger, razorpay_sync
    from saas.models.billing import Payment
    from saas.models.core import User

    u = make_user(saas_db, "rzptick@example.com")
    short = _buy_in(client, "rzptick@example.com", saas_db, kind="pack", slug="pack-60")
    gone = _buy_in(client, "rzptick@example.com", saas_db, kind="pack", slug="pack-60")
    open_ = _buy_in(client, "rzptick@example.com", saas_db, kind="pack", slug="pack-60")
    razorpay.pay(short.provider_order_id, amount=100)
    razorpay.links[gone.provider_order_id]["status"] = "expired"
    assert razorpay_sync.tick(saas_db) == {"rejected": 1, "canceled": 1, "pending": 1, "reminded": 0}
    assert razorpay_sync.tick(saas_db) == {"pending": 1, "reminded": 0}  # a flagged mismatch is not re-flagged
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert "payment_mismatch" in saas_db.get(User, u.id).flags
    assert saas_db.get(Payment, gone.id).status == "canceled"
    assert client.get(f"/billing/return?payment_id={gone.id}", follow_redirects=False).headers["location"] \
        == "/app/billing?status=failed"
    assert saas_db.get(Payment, open_.id).status == "pending"


def test_rzp_dispute_reverses_and_holds(client, core, saas_db, razorpay):
    from saas.billing import ledger
    from saas.models.billing import Payment
    from saas.models.core import User

    u = make_user(saas_db, "rzpdispute@example.com")
    pay = _buy_in(client, "rzpdispute@example.com", saas_db, kind="pack", slug="pack-60")
    rzp_post(client, razorpay.pay(pay.provider_order_id))
    assert ledger.balance(saas_db, u.id) == 60
    dispute = {"event": "payment.dispute.created", "payload": {
        "dispute": {"entity": {"id": "disp_1", "payment_id": f"pay_{pay.provider_order_id}", "amount": 49900}},
        "payment": {"entity": {"id": f"pay_{pay.provider_order_id}"}}}}
    assert rzp_post(client, dispute, event_id="evt_disp").json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(User, u.id).billing_hold is True
    assert saas_db.get(Payment, pay.id).status == "disputed"


def test_rzp_pass_mode_sells_30_day_passes_to_inr_buyers_only(client, core, saas_db, razorpay, monkeypatch):
    from saas.auth import mailer
    from saas.billing import ledger, razorpay_sync, service
    from saas.models.billing import Subscription
    from saas.models.core import User

    monkeypatch.setattr(core, "plan_billing", "pass")
    india = client.get("/api/billing/catalog?country=IN").json()
    assert (india["plan_billing"], india["plan_label"]) == ("pass", "30-day pass")
    assert all(p["prices"]["year"] is None for p in india["plans"])
    us = client.get("/api/billing/catalog?country=US").json()  # USD goes to Dodo, which sells passes the same way
    assert (us["plan_billing"], us["plan_label"]) == ("pass", "30-day pass")

    u = make_user(saas_db, "pass@example.com")
    h = login(client, "pass@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "year"},
                    headers={**h, "CF-IPCountry": "IN"})
    assert r.status_code == 400
    pay = _buy_in(client, "pass@example.com", saas_db, kind="plan", slug="starter", interval="month")
    sent = json.loads(razorpay[-1].content)
    assert razorpay[-1].url.path == "/v1/payment_links" and sent["amount"] == 79900 and sent["currency"] == "INR"
    assert "30-day pass" in sent["description"]
    client.get(f"/billing/return?payment_id={pay.id}", follow_redirects=False)  # not paid yet: nothing happens
    assert ledger.balance(saas_db, u.id) == 0
    razorpay.pay(pay.provider_order_id)
    assert client.get(f"/billing/return?payment_id={pay.id}", follow_redirects=False).headers["location"] \
        == "/app/billing?status=paid"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    end1 = sub.current_period_end
    assert sub.manual_renewal and sub.status == "active" and sub.cancel_at_period_end
    assert timedelta(days=29, hours=23) < end1 - sub.current_period_start <= timedelta(days=30)
    assert ledger.balance(saas_db, u.id) == 150 and saas_db.get(User, u.id).plan_slug == "starter"
    view = client.get("/api/billing/subscription").json()["subscription"]
    assert view["manual_renewal"] is True and view["label"] == "30-day pass"

    # the reminder: once per period, three days before it ends
    assert razorpay_sync.remind_passes(saas_db, end1 - timedelta(days=4)) == 0
    mailer.outbox.clear()
    assert razorpay_sync.remind_passes(saas_db, end1 - timedelta(days=2)) == 1
    assert razorpay_sync.remind_passes(saas_db, end1 - timedelta(days=1)) == 0
    assert [m.to for m in mailer.outbox] == ["pass@example.com"] and "30-day pass" in mailer.outbox[0].text

    # another plan while a pass runs: refused; the same plan again: renewal, 30 more days, credits with the cap
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "pro", "interval": "month"},
                    headers={**h, "CF-IPCountry": "IN"})
    assert r.status_code == 409
    again = _buy_in(client, "pass@example.com", saas_db, kind="plan", slug="starter", interval="month")
    assert again.subscription_id == sub.id
    assert rzp_post(client, razorpay.pay(again.provider_order_id)).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.current_period_end - end1 == timedelta(days=30)
    assert ledger.balance(saas_db, u.id) == 300
    assert razorpay_sync.remind_passes(saas_db, sub.current_period_end - timedelta(days=2)) == 1  # the new period

    assert service.expire_ended_subscriptions(saas_db, sub.current_period_end + timedelta(seconds=1)) == 1
    saas_db.commit()
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "canceled"
    assert saas_db.get(User, u.id).plan_slug == "free" and ledger.balance(saas_db, u.id) == 300


def test_payment_words_follow_the_per_currency_providers(client, core, monkeypatch):
    from saas.billing import catalog

    # the shipped defaults (2026-12-04): rupees on Buy Me a Coffee, every other currency on Dodo
    assert catalog.payment_words() == {"providers": "Buy Me a Coffee in India and Dodo Payments everywhere else",
                                       "renewal": "Monthly plans renew until you cancel."}
    monkeypatch.setattr(core, "payment_provider_default", "bmc")
    assert catalog.payment_words()["providers"] == "Buy Me a Coffee"
    monkeypatch.setattr(core, "payment_provider_inr", "razorpay")
    assert catalog.payment_words()["providers"] == "Razorpay in India and Buy Me a Coffee everywhere else"
    monkeypatch.setattr(core, "plan_billing", "pass")
    assert "in India, plans are 30-day passes you renew yourself" in catalog.payment_words()["renewal"]
    terms = client.get("/terms").text
    assert "Payments go through Razorpay in India and Buy Me a Coffee everywhere else." in terms
    assert "Buy Me a Coffee" not in client.get("/terms").text.replace(
        "Razorpay in India and Buy Me a Coffee everywhere else", "")


def test_rzp_plans_dry_run_then_create(client, core, saas_db, razorpay, capsys, monkeypatch):
    from saas.models.billing import Price

    manage = _manage()
    assert manage.main(["rzp-plans", "--create"]) == 0  # no --yes: a dry run
    out = capsys.readouterr().out
    assert "starter month INR/in ₹799: not mapped (would create)" in out and "USD" not in out
    assert razorpay.plans == {}
    assert manage.main(["rzp-plans", "--create", "--yes"]) == 0
    assert len(razorpay.plans) == 6  # starter, pro, studio x month, year in INR
    saas_db.expire_all()
    for row in saas_db.query(Price).filter_by(item_kind="plan", currency="INR"):
        plan = razorpay.plans[row.provider_refs["razorpay_plan_id"]]
        assert plan["item"]["amount"] == row.amount_minor and plan["item"]["currency"] == "INR"
        assert plan["period"] == ("monthly" if row.interval == "month" else "yearly")
    assert manage.main(["rzp-plans"]) == 0
    assert "not mapped" not in capsys.readouterr().out
    monkeypatch.setattr(core, "razorpay_key_id", "rzp_live_key")  # test-mode plans don't exist in live mode
    assert manage.main(["rzp-plans"]) == 0
    assert capsys.readouterr().out.count("not mapped") == 6


# ---- dev provider ---------------------------------------------------------------------------------

def test_dev_provider_credits_instantly_only_in_dev(client, core, saas_db, monkeypatch):
    from saas.billing import ledger, providers
    from saas.billing.routes import dev_complete  # noqa: F401
    from saas.models.billing import Payment

    u = make_user(saas_db, "dev@example.com")
    h = login(client, "dev@example.com")
    out = _buy(client, h)
    assert out["provider"] == "dev"
    url = out["redirect_url"]
    bad = url[:-4] + "AAAA"
    assert client.get(bad, follow_redirects=False).status_code == 404
    r = client.get(url, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app/billing?status=paid"
    client.get(url, follow_redirects=False)  # refresh of the page: no double credit
    assert ledger.balance(saas_db, u.id) == 60
    assert saas_db.get(Payment, out["payment_id"]).status == "paid"
    monkeypatch.setattr(core, "env", "prod")
    assert client.get(url, follow_redirects=False).status_code == 404
    with pytest.raises(Exception):
        providers.for_currency("USD")  # no keys in prod -> 503, never the dev provider


def test_annual_plan_grants_monthly(client, core, saas_db):
    from saas.billing import ledger, service
    from saas.common import utcnow
    from saas.models.billing import Subscription

    u = make_user(saas_db, "annual@example.com")
    h = login(client, "annual@example.com")
    out = _buy(client, h, kind="plan", slug="pro", interval="year")
    client.get(out["redirect_url"], follow_redirects=False)
    assert ledger.balance(saas_db, u.id) == 500
    sub = saas_db.query(Subscription).filter(Subscription.user_id == u.id).one()
    assert sub.interval == "year" and sub.status == "active"
    assert service.grant_due_subscription_credits(saas_db, utcnow() + timedelta(days=32)) == 1
    assert service.grant_due_subscription_credits(saas_db, utcnow() + timedelta(days=32)) == 0  # idempotent
    saas_db.commit()
    assert ledger.balance(saas_db, u.id) == 1000


# ---- promos & referrals ---------------------------------------------------------------------------

def _promo(db, code, **kw):
    from saas.models.billing import PromoCode

    p = PromoCode(code=code, **kw)
    db.add(p)
    db.commit()
    return p


def test_credit_promo_single_use_and_limited(client, core, saas_db):
    from saas.billing import ledger
    from saas.common import utcnow

    _promo(saas_db, "WELCOME10", kind="credits", credits=10, max_redemptions=2)
    _promo(saas_db, "OLD", kind="credits", credits=10, expires_at=utcnow() - timedelta(days=1))
    users = [make_user(saas_db, f"promo{i}@example.com") for i in range(3)]
    results = []
    for i, u in enumerate(users):
        h = login(client, f"promo{i}@example.com")
        results.append(client.post("/api/billing/promo", json={"code": "welcome10"}, headers=h).status_code)
        if i == 0:
            again = client.post("/api/billing/promo", json={"code": "WELCOME10"}, headers=h)
            assert again.status_code == 409
            assert client.post("/api/billing/promo", json={"code": "OLD"}, headers=h).status_code == 404
    assert results == [200, 200, 410]
    assert [ledger.balance(saas_db, u.id) for u in users] == [10, 10, 0]


def test_percent_promo_discounts_packs_only(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment

    _promo(saas_db, "HALF", kind="percent_off", percent_off=50, applies_to="pack", max_redemptions=10)
    u = make_user(saas_db, "half@example.com")
    h = login(client, "half@example.com")
    out = _buy(client, h, promo="HALF")
    pay = saas_db.get(Payment, out["payment_id"])
    assert pay.amount_minor == 450 and pay.list_amount_minor == 900
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "promo": "HALF"}, headers=h)
    assert r.json()["error"] == "promo_not_applicable"
    assert stripe_post(client, _session_event(pay, amount=450)).json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 60


def test_percent_promo_redeem_points_at_credit_packs_and_refuses_plan_only(client, core, saas_db):
    _promo(saas_db, "HALFPACK", kind="percent_off", percent_off=50, applies_to="pack", max_redemptions=10)
    _promo(saas_db, "QUARTERANY", kind="percent_off", percent_off=25, applies_to="any", max_redemptions=10)
    _promo(saas_db, "PLANONLY", kind="percent_off", percent_off=50, applies_to="plan", max_redemptions=10)
    make_user(saas_db, "promocode@example.com")
    h = login(client, "promocode@example.com")
    for code in ("HALFPACK", "QUARTERANY"):
        r = client.post("/api/billing/promo", json={"code": code}, headers=h)
        assert r.status_code == 200, r.text
        assert "credit pack" in r.json()["message"].lower() and "checkout" in r.json()["message"].lower()
    r = client.post("/api/billing/promo", json={"code": "PLANONLY"}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "promo_not_applicable"
    assert "%" not in r.json()["message"]  # no promise of a discount it cannot honour
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "promo": "PLANONLY"}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "promo_not_applicable"


def test_referral_rewarded_after_first_paid_purchase_only(client, core, saas_db):
    from saas.billing import ledger
    from saas.models.billing import Referral
    from saas.models.core import User

    referrer = make_user(saas_db, "referrer@example.com")
    client.post("/auth/signup", json={"email": "friend@example.com", "password": PASSWORD, "ref": referrer.referral_code,
                                      **form_fields()})
    client.post(f"/auth/verify/{outbox_link('/auth/verify/')}", follow_redirects=False)
    friend = saas_db.query(User).filter(User.email == "friend@example.com").one()
    assert friend.referred_by == referrer.id
    assert saas_db.query(Referral).one().status == "pending"
    assert ledger.balance(saas_db, referrer.id) == 0  # signup alone earns nothing
    h = csrf(client)
    for _ in range(2):
        out = _buy(client, h)
        client.get(out["redirect_url"], follow_redirects=False)
    saas_db.expire_all()
    assert ledger.balance(saas_db, referrer.id) == core.referral_reward_credits  # once, not per purchase
    assert saas_db.query(Referral).one().status == "rewarded"


def test_grantless_dup_invoice_after_zero_dollar_earns_no_referral(client, core, saas_db, stripe):
    # #335: a $0 first invoice grants but (collected gate, #150) does not set first_paid_at; a
    # distinct-id full-amount invoice for the same period then dedupes the grant (credits=0)
    # and must not set first_paid_at or reward the referrer. A later real granting payment does.
    from saas.billing import ledger
    from saas.models.billing import Payment, Referral, Subscription
    from saas.models.core import User

    referrer = make_user(saas_db, "referrer335@example.com")
    client.post("/auth/signup", json={"email": "friend335@example.com", "password": PASSWORD,
                                      "ref": referrer.referral_code, **form_fields()})
    client.post(f"/auth/verify/{outbox_link('/auth/verify/')}", follow_redirects=False)
    friend = saas_db.query(User).filter(User.email == "friend335@example.com").one()
    assert saas_db.query(Referral).one().status == "pending"
    h = login(client, "friend335@example.com")
    pay = saas_db.get(Payment, _buy(client, h, kind="plan", slug="starter", interval="month")["payment_id"])
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, _session_event(pay, mode="subscription", sub="sub_ext_335",
                                              evt="evt_335s")).json()["status"] == "processed"
    t0, month = time.time(), 30 * 86400
    r = stripe_post(client, _invoice("evt_335_1", "in_335_1", "sub_ext_335", reason="subscription_create",
                                     amount=0, start=t0, end=t0 + month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    assert ledger.balance(saas_db, friend.id) == 150
    assert saas_db.get(User, friend.id).first_paid_at is None
    assert ledger.balance(saas_db, referrer.id) == 0

    r = stripe_post(client, _invoice("evt_335_2", "in_335_2", "sub_ext_335", reason="subscription_create",
                                     amount=1500, start=t0, end=t0 + month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    dup = saas_db.query(Payment).filter(Payment.provider_payment_id == "in_335_2").one()
    assert dup.credits == 0
    assert ledger.balance(saas_db, friend.id) == 150
    assert saas_db.get(User, friend.id).first_paid_at is None
    assert ledger.balance(saas_db, referrer.id) == 0
    assert saas_db.query(Referral).one().status == "pending"

    r = stripe_post(client, _invoice("evt_335_3", "in_335_3", "sub_ext_335", reason="subscription_cycle",
                                     amount=1500, start=t0 + month, end=t0 + 2 * month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    assert saas_db.get(User, friend.id).first_paid_at is not None
    assert ledger.balance(saas_db, referrer.id) == core.referral_reward_credits
    ref = saas_db.query(Referral).one()
    assert ref.status == "rewarded"
    assert ref.payment_id == saas_db.query(Payment).filter(
        Payment.provider_payment_id == "in_335_3").one().id


def test_self_referral_from_same_device_is_void(client, core, saas_db):
    from saas.models.billing import Referral

    fp = "c" * 32
    client.post("/auth/signup", json={"email": "me1@example.com", "password": PASSWORD, **form_fields(), "fp": fp})
    from saas.models.core import User

    me1 = saas_db.query(User).filter(User.email == "me1@example.com").one()
    client.cookies.clear()
    client.post("/auth/signup", json={"email": "me2@example.com", "password": PASSWORD, "ref": me1.referral_code,
                                      **form_fields(), "fp": fp})
    assert saas_db.query(Referral).one().status == "void"


def test_referral_same_ip_household_is_pending_but_same_inbox_is_void(core, saas_db):
    from saas.auth import service as auth
    from saas.models.billing import Referral

    referrer = make_user(saas_db, "househead@example.com")
    referrer.signup_ip, referrer.signup_fingerprint = "203.0.113.7", "a" * 32
    spouse = make_user(saas_db, "spouse@example.com")
    spouse.signup_ip, spouse.signup_fingerprint = "203.0.113.7", "b" * 32
    auth._link_referral(saas_db, spouse, referrer.referral_code)
    saas_db.commit()
    pending = saas_db.query(Referral).filter(Referral.referred_id == spouse.id).one()
    assert pending.status == "pending" and spouse.referred_by == referrer.id  # #105: same IP alone is not fraud

    owner = make_user(saas_db, "owner@gmail.com")
    alias = make_user(saas_db, "owner+promo@gmail.com")
    auth._link_referral(saas_db, alias, owner.referral_code)
    saas_db.commit()
    void = saas_db.query(Referral).filter(Referral.referred_id == alias.id).one()
    assert void.status == "void" and void.reason == "same_identity"


def test_ledger_and_payments_endpoints_are_scoped(client, core, saas_db):
    a = make_user(saas_db, "la@example.com", credits=7)
    make_user(saas_db, "lb@example.com")
    h = login(client, "lb@example.com")
    body = client.get("/api/billing/ledger").json()
    assert body["balance"] == 0 and body["entries"] == []
    assert client.get("/api/billing/payments").json()["payments"] == []
    assert a.id not in json.dumps(client.get("/api/billing/referrals").json())
    assert h


def test_ledger_endpoint_rejects_bogus_and_foreign_cursor(client, core, saas_db):
    from saas.models.billing import CreditEntry

    a = make_user(saas_db, "lca@example.com", credits=7)
    make_user(saas_db, "lcb@example.com", credits=3)
    h = login(client, "lcb@example.com")
    r = client.get("/api/billing/ledger?before=nope", headers=h)
    assert r.status_code == 400 and r.json()["error"] == "bad_cursor"
    foreign = saas_db.query(CreditEntry).filter(CreditEntry.user_id == a.id).one().id
    r = client.get(f"/api/billing/ledger?before={foreign}", headers=h)
    assert r.status_code == 400 and r.json()["error"] == "bad_cursor"
    assert len(client.get("/api/billing/ledger", headers=h).json()["entries"]) == 1


# ---- issue fixes: #97, #98, #99, #102, #103 ---------------------------------------------------------

def test_amount_ok_requires_an_exact_integer_amount(core, saas_db):
    from saas.billing import service
    from saas.models.billing import Payment

    u = make_user(saas_db, "exact@example.com")
    pay = Payment(user_id=u.id, provider="stripe", kind="pack", item_slug="pack-60", interval="once",
                  currency="USD", amount_minor=900, credits=60, status="pending")
    one = Payment(user_id=u.id, provider="stripe", kind="pack", item_slug="pack-60", interval="once",
                  currency="USD", amount_minor=1, credits=60, status="pending")
    saas_db.add_all([pay, one])
    saas_db.commit()
    assert service._amount_ok(saas_db, pay, 900, "USD", provider_ref="r") is True
    assert service._amount_ok(saas_db, pay, 900.0, "USD", provider_ref="r") is True
    assert service._amount_ok(saas_db, pay, "900", "USD", provider_ref="r") is True
    assert service._amount_ok(saas_db, pay, 900.99, "USD", provider_ref="r") is False
    assert service._amount_ok(saas_db, pay, "900.5", "USD", provider_ref="r") is False
    assert service._amount_ok(saas_db, pay, "abc", "USD", provider_ref="r") is False
    assert service._amount_ok(saas_db, pay, None, "USD", provider_ref="r") is False
    assert service._amount_ok(saas_db, one, True, "USD", provider_ref="r") is False
    assert service._amount_ok(saas_db, pay, 0, "USD", provider_ref="r") is False  # no free one-time fulfilment
    assert service._amount_ok(saas_db, pay, 0, "USD", provider_ref="r", allow_zero=True) is True
    assert service._amount_ok(saas_db, pay, 0, "INR", provider_ref="r", allow_zero=True) is False


def test_non_ascii_signature_headers_are_rejected_not_500(client, core, saas_db, stripe, razorpay):
    from saas.billing import providers
    from saas.models.security import SecurityEvent

    now = int(time.time())
    assert providers.verify_stripe_signature(b"{}", f"t={now},v1=éé", "secret", tolerance=300) is False
    assert providers.verify_razorpay_signature(b"{}", "éé", "secret") is False
    assert providers.verify_bmc_signature(b"{}", "éé", "secret") is False
    assert providers.verify_standard_webhook(b"{}", "id1", str(now), "v1,éé", "whsec_" + "a" * 43 + "=",
                                             tolerance=300) is False
    r = client.post("/webhooks/stripe", content=b"{}",
                    headers={b"stripe-signature": b"t=" + str(now).encode() + b",v1=\xe9\xe9"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_signature"
    r = client.post("/webhooks/razorpay", content=b"{}", headers={b"x-razorpay-signature": b"\xe9\xe9"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_signature"
    kinds = {(e.detail or {}).get("provider"): e.kind for e in saas_db.query(SecurityEvent).all()}
    assert kinds.get("stripe") == "webhook_rejected" and kinds.get("razorpay") == "webhook_rejected"


def test_rzp_late_charge_and_halt_after_cancel_do_not_resurrect(client, core, saas_db, razorpay):
    from saas.billing import ledger
    from saas.models.billing import Price, Subscription
    from saas.models.core import User

    row = saas_db.query(Price).filter_by(item_slug="starter", interval="month", currency="INR").one()
    row.provider_refs = {"razorpay_plan_id": "plan_X"}
    saas_db.commit()
    u = make_user(saas_db, "rzplate@example.com")
    pay = _buy_in(client, "rzplate@example.com", saas_db, kind="plan", slug="starter", interval="month")
    sub = saas_db.get(Subscription, pay.subscription_id)
    ext = sub.provider_subscription_id
    t0, month = time.time(), 30 * 86400
    assert rzp_post(client, _sub_event("subscription.charged", ext, pay_id="pay_l1", start=t0, end=t0 + month),
                    event_id="evt_l1").json()["status"] == "processed"
    assert rzp_post(client, _sub_event("subscription.cancelled", ext), event_id="evt_l2").json()["status"] == \
        "processed"
    late = rzp_post(client, _sub_event("subscription.charged", ext, pay_id="pay_l2", start=t0 + month,
                                       end=t0 + 2 * month), event_id="evt_l3")
    assert late.json()["status"] == "rejected"
    halted = rzp_post(client, _sub_event("subscription.halted", ext), event_id="evt_l4")
    assert halted.json()["status"] == "ignored"
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "canceled"
    assert saas_db.get(User, u.id).plan_slug == "free" and ledger.balance(saas_db, u.id) == 150
    # the canceled row no longer blocks buying a plan again (halted used to leave it past_due)
    h = login(client, "rzplate@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"},
                    headers={**h, "CF-IPCountry": "IN"})
    assert r.status_code == 200, r.text


def test_stripe_updated_and_invoice_after_deleted_do_not_resurrect(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    u = make_user(saas_db, "stripeended@example.com")
    h = login(client, "stripeended@example.com")
    pay = saas_db.get(Payment, _buy(client, h, kind="plan", slug="starter", interval="month")["payment_id"])
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert stripe_post(client, _session_event(pay, mode="subscription", sub="sub_ext_1")).json()["status"] == \
        "processed"
    t0, month = time.time(), 30 * 86400
    assert stripe_post(client, _invoice("evt_s1", "in_s1", "sub_ext_1", reason="subscription_create", amount=1500,
                                        start=t0, end=t0 + month)).json()["status"] == "processed"
    deleted = {"id": "evt_del", "type": "customer.subscription.deleted", "created": int(time.time()),
               "data": {"object": {"id": "sub_ext_1"}}}
    assert stripe_post(client, deleted).json()["status"] == "processed"
    updated = {"id": "evt_upd", "type": "customer.subscription.updated",
               "data": {"object": {"id": "sub_ext_1", "status": "active", "cancel_at_period_end": False}}}
    assert stripe_post(client, updated).json()["status"] == "ignored"
    late = stripe_post(client, _invoice("evt_s2", "in_s2", "sub_ext_1", reason="subscription_cycle", amount=1500,
                                        start=t0 + month, end=t0 + 2 * month))
    assert late.json()["status"] == "rejected"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "canceled" and sub.canceled_at is not None
    assert saas_db.get(User, u.id).plan_slug == "free" and ledger.balance(saas_db, u.id) == 150


def test_past_due_period_ends_after_grace_and_frees_the_plan(client, core, saas_db, stripe):
    from saas.billing import catalog, service
    from saas.common import utcnow
    from saas.models.billing import Subscription
    from saas.models.core import User

    u = make_user(saas_db, "lapsed@example.com")
    h = login(client, "lapsed@example.com")
    now = utcnow()
    sub = Subscription(user_id=u.id, plan_slug="starter", interval="month", status="past_due", provider="stripe",
                       provider_subscription_id="sub_lapsed", currency="USD", amount_minor=1500, monthly_credits=150,
                       current_period_start=now - timedelta(days=40), current_period_end=now - timedelta(days=10))
    u.plan_slug = "starter"
    saas_db.add(sub)
    saas_db.commit()
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"},
                    headers=h)
    assert r.status_code == 409  # past_due still blocks re-subscribing
    assert service.expire_ended_subscriptions(saas_db, now) == 0  # inside the grace window
    saas_db.commit()
    assert catalog.features_for(saas_db, u)["watermark"] is False
    assert service.expire_ended_subscriptions(saas_db, now + timedelta(days=5)) == 1
    saas_db.commit()
    saas_db.expire_all()
    sub, u = saas_db.get(Subscription, sub.id), saas_db.get(User, u.id)
    assert sub.status == "canceled" and u.plan_slug == "free"
    assert catalog.features_for(saas_db, u)["watermark"] is True
    h = login(client, "lapsed@example.com")
    assert _buy(client, h, kind="plan", slug="starter", interval="month")["payment_id"]


def test_active_period_without_renewal_ends_after_grace(core, saas_db):
    from saas.billing import catalog, service
    from saas.common import utcnow
    from saas.models.billing import Subscription
    from saas.models.core import User

    u = make_user(saas_db, "staleactive@example.com")
    now = utcnow()
    sub = Subscription(user_id=u.id, plan_slug="starter", interval="month", status="active", provider="stripe",
                       provider_subscription_id="sub_stale", currency="USD", amount_minor=1500, monthly_credits=150,
                       current_period_start=now - timedelta(days=45), current_period_end=now - timedelta(days=20))
    u.plan_slug = "starter"
    saas_db.add(sub)
    saas_db.commit()
    assert service.expire_ended_subscriptions(saas_db, now) == 1
    saas_db.commit()
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "canceled"
    u = saas_db.get(User, u.id)
    assert u.plan_slug == "free" and catalog.features_for(saas_db, u)["watermark"] is True


def test_expired_percent_promo_rejected_at_fulfilment(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.common import utcnow
    from saas.models.billing import Payment, PromoCode, PromoRedemption

    promo = _promo(saas_db, "EXP50", kind="percent_off", percent_off=50, applies_to="pack", max_redemptions=10,
                   expires_at=utcnow() + timedelta(hours=1))
    u = make_user(saas_db, "expired@example.com")
    h = login(client, "expired@example.com")
    pay = saas_db.get(Payment, _buy(client, h, promo="EXP50")["payment_id"])
    assert pay.amount_minor == 450
    saas_db.get(PromoCode, promo.id).expires_at = utcnow() - timedelta(hours=1)
    saas_db.commit()
    r = stripe_post(client, _session_event(pay, amount=450, evt="evt_exp"))
    assert r.json()["status"] == "rejected"
    assert ledger.balance(saas_db, u.id) == 0
    saas_db.expire_all()
    assert saas_db.get(Payment, pay.id).status == "pending"
    assert saas_db.query(PromoRedemption).one().status == "pending"  # not flipped to applied


def test_second_held_first_purchase_promo_rejected_at_fulfilment(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment, PromoCode, PromoRedemption
    from saas.models.core import User

    _promo(saas_db, "FIRSTA", kind="percent_off", percent_off=50, applies_to="pack", first_purchase_only=True,
           max_redemptions=10)
    _promo(saas_db, "FIRSTB", kind="percent_off", percent_off=50, applies_to="pack", first_purchase_only=True,
           max_redemptions=10)
    u = make_user(saas_db, "stacked@example.com")
    h = login(client, "stacked@example.com")
    first = saas_db.get(Payment, _buy(client, h, promo="FIRSTA")["payment_id"])
    second = saas_db.get(Payment, _buy(client, h, promo="FIRSTB")["payment_id"])
    assert first.amount_minor == second.amount_minor == 450
    assert stripe_post(client, _session_event(first, amount=450, evt="evt_a")).json()["status"] == "processed"
    assert stripe_post(client, _session_event(second, amount=450, evt="evt_b")).json()["status"] == "rejected"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 60
    assert saas_db.get(User, u.id).first_paid_at is not None
    assert saas_db.get(Payment, second.id).status == "pending"
    promo_b = saas_db.query(PromoCode).filter_by(code="FIRSTB").one()
    assert saas_db.query(PromoRedemption).filter_by(promo_id=promo_b.id).one().status == "pending"


def test_first_purchase_credit_promo_consumes_first_purchase_status(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.models.billing import Payment

    _promo(saas_db, "CREDITSONCE", kind="credits", credits=25, applies_to="any", first_purchase_only=True,
           max_redemptions=10)
    _promo(saas_db, "CREDITSTWO", kind="credits", credits=25, applies_to="any", first_purchase_only=True,
           max_redemptions=10)
    _promo(saas_db, "FIRSTHALF", kind="percent_off", percent_off=50, applies_to="pack", first_purchase_only=True,
           max_redemptions=10)
    u = make_user(saas_db, "creditfirst@example.com")
    h = login(client, "creditfirst@example.com")
    held = saas_db.get(Payment, _buy(client, h, promo="FIRSTHALF")["payment_id"])  # held before any redemption
    r = client.post("/api/billing/promo", json={"code": "CREDITSONCE"}, headers=h)
    assert r.status_code == 200, r.text
    assert stripe_post(client, _session_event(held, amount=450, evt="evt_cf")).json()["status"] == "rejected"
    assert ledger.balance(saas_db, u.id) == 25
    assert client.post("/api/billing/promo", json={"code": "CREDITSTWO"}, headers=h).status_code == 400
    r = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-60", "promo": "FIRSTHALF"}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "promo_not_applicable"
    saas_db.expire_all()
    assert saas_db.get(Payment, held.id).status == "pending"


def test_refund_of_promo_rejected_pending_payment_reverses_nothing(client, core, saas_db, stripe):
    from saas.billing import ledger
    from saas.common import utcnow
    from saas.models.billing import Payment, PromoCode
    from saas.models.core import User

    promo = _promo(saas_db, "EXPRF", kind="percent_off", percent_off=50, applies_to="pack", max_redemptions=10,
                   expires_at=utcnow() + timedelta(hours=1))
    u = make_user(saas_db, "expromoref@example.com", credits=100)
    h = login(client, "expromoref@example.com")
    pay = saas_db.get(Payment, _buy(client, h, promo="EXPRF")["payment_id"])
    saas_db.get(PromoCode, promo.id).expires_at = utcnow() - timedelta(hours=1)
    saas_db.commit()
    assert stripe_post(client, _session_event(pay, amount=450, evt="evt_xr1")).json()["status"] == "rejected"
    refund = {"id": "evt_xr2", "type": "charge.refunded",
              "data": {"object": {"id": "ch_xr", "amount_refunded": 450, "metadata": {"payment_id": pay.id}}}}
    assert stripe_post(client, refund).json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 100  # never granted the pack, so nothing to claw
    user = saas_db.get(User, u.id)
    assert user.billing_hold is False and "refund" not in (user.flags or {})
    pay = saas_db.get(Payment, pay.id)
    assert pay.status == "refunded" and (pay.credits_reversed or 0) == 0


def test_rzp_halted_before_first_charge_ages_out_and_unblocks_checkout(client, core, saas_db, razorpay):
    from saas.billing import service
    from saas.common import utcnow
    from saas.models.billing import Price, Subscription

    row = saas_db.query(Price).filter_by(item_slug="starter", interval="month", currency="INR").one()
    row.provider_refs = {"razorpay_plan_id": "plan_X"}
    saas_db.commit()
    make_user(saas_db, "rzpnever@example.com")
    pay = _buy_in(client, "rzpnever@example.com", saas_db, kind="plan", slug="starter", interval="month")
    sub = saas_db.get(Subscription, pay.subscription_id)
    ext = sub.provider_subscription_id
    assert rzp_post(client, _sub_event("subscription.halted", ext), event_id="evt_h1").json()["status"] == \
        "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert sub.status == "past_due" and sub.current_period_end is None and sub.canceled_at is not None
    now = utcnow()
    assert service.expire_ended_subscriptions(saas_db, now + timedelta(days=2)) == 0
    assert service.expire_ended_subscriptions(saas_db, now + timedelta(days=15)) == 1
    saas_db.commit()
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "canceled"
    h = login(client, "rzpnever@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter", "interval": "month"},
                    headers={**h, "CF-IPCountry": "IN"})
    assert r.status_code == 200, r.text


def test_billing_return_reports_unmatched_instead_of_pending_for_a_foreign_or_unknown_id(client, core, saas_db):
    """#127: an id that is not this account's gets its own notice, never a forever "pending"."""
    make_user(saas_db, "return-a@example.com")
    make_user(saas_db, "return-b@example.com")
    a = _buy_in(client, "return-a@example.com", saas_db, kind="pack", slug="pack-60")
    b = _buy_in(client, "return-b@example.com", saas_db, kind="pack", slug="pack-60")
    login(client, "return-a@example.com")
    # an open payment of their own is still pending: a webhook or reconciliation may yet settle it
    r = client.get(f"/billing/return?payment_id={a.id}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app/billing?status=pending"
    # an id that does not exist, or belongs to another account, is unmatched (not pending, not a 500)
    for pid in ("pay_doesnotexist", b.id):
        r = client.get(f"/billing/return?payment_id={pid}", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/app/billing?status=unmatched", pid
    # signed out, the id is not looked up at all: still pending, and nothing about the id leaks
    client.cookies.clear()
    r = client.get(f"/billing/return?payment_id={b.id}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app/billing?status=pending"


def test_public_subscription_says_when_a_past_due_plan_ends(client, core, saas_db):
    """#123: the billing page gets the real grace end, so past_due never shows a stale renewal date."""
    from datetime import datetime, timezone

    from saas.billing import service
    from saas.models.billing import Subscription

    t0 = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 9, 3, 12, 0, tzinfo=timezone.utc)
    cases = [
        ("grace", dict(status="past_due", current_period_end=t0, canceled_at=None, cancel_at_period_end=False),
         (t0 + service.PAST_DUE_GRACE).isoformat()),
        ("cancelled", dict(status="past_due", current_period_end=t0, canceled_at=None, cancel_at_period_end=True),
         t0.isoformat()),
        ("halted", dict(status="past_due", current_period_end=None, canceled_at=t1, cancel_at_period_end=False),
         (t1 + service.PAST_DUE_GRACE).isoformat()),
        ("active", dict(status="active", current_period_end=t0, canceled_at=None, cancel_at_period_end=False), None),
    ]
    for i, (who, fields, expected) in enumerate(cases):
        email = f"{who}-grace@example.com"
        u = make_user(saas_db, email)
        sub = Subscription(user_id=u.id, plan_slug="starter", interval="month", provider="stripe",
                           provider_subscription_id=f"sub_{who}_{i}", currency="USD", amount_minor=1500,
                           monthly_credits=150, current_period_start=t0 - timedelta(days=30), **fields)
        saas_db.add(sub)
        saas_db.commit()
        login(client, email)
        got = client.get("/api/billing/subscription").json()["subscription"]
        assert got["status"] == fields["status"], who
        assert got["grace_ends_at"] == expected, who


def test_abandoned_incomplete_checkout_expires_and_unblocks_checkout(client, core, saas_db, stripe):
    from saas.billing import service
    from saas.common import utcnow
    from saas.models.billing import Payment, Subscription

    make_user(saas_db, "abandon@example.com")
    h = login(client, "abandon@example.com")
    out = _buy(client, h, kind="plan", slug="starter", interval="month")
    pay = saas_db.get(Payment, out["payment_id"])
    sub = saas_db.get(Subscription, pay.subscription_id)
    now = utcnow()
    assert service.expire_ended_subscriptions(saas_db, now) == 0  # a fresh incomplete checkout still holds the slot
    assert service.expire_ended_subscriptions(saas_db, now + timedelta(hours=25)) == 1
    saas_db.commit()
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "canceled"
    assert _buy(client, h, kind="plan", slug="starter", interval="month")["payment_id"]


def test_329_rzp_unknown_subscription_ended_stays_ignored(client, core, saas_db, razorpay):
    # #329 sibling verdict: Razorpay links synchronously at checkout creation (the API response id is
    # stored before the redirect) and _rp_subscription also links from notes.sub_id on the event itself,
    # so a miss here is a truly-unknown subscription, not a not-yet-linked one: keep ack-and-ignore.
    for name, eid in (("subscription.cancelled", "evt_c26_rzp_cancel"), ("subscription.halted", "evt_c26_rzp_halt")):
        r = rzp_post(client, _sub_event(name, "sub_never_c26"), event_id=eid)
        assert r.status_code == 200 and r.json()["status"] == "ignored", r.text
