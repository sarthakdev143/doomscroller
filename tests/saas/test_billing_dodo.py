"""Dodo Payments (non-INR buyers): checkout, Standard Webhooks signatures, grants, renewals, refunds, disputes,
reconciliation and the dodo-* commands, against an in-memory fake of Dodo's API. Nothing reaches the network."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from core_fixtures import core, login, make_user  # noqa: F401

KEY = b"dodo-signing-key-0123456789abcdef"
SECRET = "whsec_" + base64.b64encode(KEY).decode()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


class FakeDodo(list):
    """Dodo's API as far as we use it: the requests it got (the list itself), its checkouts, payments and products."""

    def __init__(self):
        super().__init__()
        self.sessions: dict[str, dict] = {}
        self.payments: dict[str, dict] = {}
        self.products: dict[str, dict] = {}
        self.n = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.append(request)
        assert request.url.host == "test.dodopayments.com"
        assert request.headers["authorization"] == "Bearer dodo_test_key"
        path, body = request.url.path, json.loads(request.content or b"{}")
        if request.method == "GET" and path.startswith("/checkouts/"):
            s = self.sessions.get(path.rsplit("/", 1)[1])
            return httpx.Response(200, json=s) if s else httpx.Response(404, json={})
        if request.method == "GET" and path.startswith("/payments/"):
            p = self.payments.get(path.rsplit("/", 1)[1])
            return httpx.Response(200, json=p) if p else httpx.Response(404, json={})
        if request.method == "PATCH" and path.startswith("/subscriptions/"):
            return httpx.Response(200, json={"subscription_id": path.rsplit("/", 1)[1], **body})
        self.n += 1
        if path == "/checkouts":
            sid = f"cks_{self.n}"
            self.sessions[sid] = {"id": sid, "payment_id": None, "payment_status": None, "_body": body}
            return httpx.Response(200, json={"session_id": sid, "checkout_url": f"https://test.checkout.dodo.test/{sid}"})
        if path == "/products":
            pid = f"pdt_{self.n}"
            self.products[pid] = body
            return httpx.Response(200, json={"product_id": pid, **body})
        return httpx.Response(404, json={})

    def pay(self, session_id: str, *, amount: int | None = None, tax: int = 81, sub_ext: str | None = None,
            charge_type: str | None = None, start: float | None = None) -> dict:
        """The buyer pays the checkout on Dodo (tax added on top). Returns the payment.succeeded event."""
        s = self.sessions[session_id]
        pid = f"pay_{session_id}"
        pre = s["_price"] if amount is None else amount
        t0 = time.time() if start is None else start
        payment = {"payload_type": "Payment", "payment_id": pid, "status": "succeeded", "checkout_session_id": session_id,
                   "total_amount": pre + tax, "tax": tax, "currency": "USD", "metadata": s["_body"]["metadata"],
                   "subscription_id": sub_ext, "charge_type": charge_type,
                   "service_periods": [{"subscription_id": sub_ext, "starts_at": _iso(t0), "ends_at": _iso(t0 + 30 * 86400),
                                        "proration_factor": "1"}] if sub_ext else []}
        self.payments[pid] = payment
        s.update(payment_id=pid, payment_status="succeeded")
        return {"business_id": "bus_1", "type": "payment.succeeded", "timestamp": _iso(time.time()), "data": payment}


@pytest.fixture()
def dodo(core, monkeypatch):
    from saas.billing import providers

    monkeypatch.setattr(core, "payment_provider_default", "dodo")
    monkeypatch.setattr(core, "dodo_api_key", "dodo_test_key")
    monkeypatch.setattr(core, "dodo_webhook_secret", SECRET)
    monkeypatch.setattr(core, "dodo_env", "test")
    fake = FakeDodo()
    monkeypatch.setattr(providers, "_client", lambda: httpx.Client(transport=httpx.MockTransport(fake.handle)))
    return fake


def _map_all(db):
    from saas.models.billing import Price

    for row in db.query(Price).filter(Price.currency == "USD"):
        row.provider_refs = {"dodo_product_id": f"pdt_{row.id}", "dodo_pass_product_id": f"pdt_pass_{row.id}",
                             "dodo_mode": "test"}
    db.commit()


def post(client, event, *, secret_key=KEY, msg_id="msg_1", ts=None, tamper=False):
    body = json.dumps(event).encode()
    t = int(time.time()) if ts is None else ts
    sig = base64.b64encode(hmac.new(secret_key, f"{msg_id}.{t}.".encode() + body, hashlib.sha256).digest()).decode()
    if tamper:
        body = body.replace(b'"total_amount": 9', b'"total_amount": 1')
    return client.post("/webhooks/dodo", content=body, headers={
        "webhook-id": msg_id, "webhook-timestamp": str(t), "webhook-signature": f"v1,bogus= v1,{sig}",
        "Content-Type": "application/json"})


def _buy(client, saas_db, fake, email, **body):
    from saas.models.billing import Payment

    h = login(client, email)
    r = client.post("/api/billing/checkout", json=body, headers=h)
    assert r.status_code == 200, r.text
    pay = saas_db.get(Payment, r.json()["payment_id"])
    fake.sessions[pay.provider_order_id]["_price"] = pay.amount_minor
    return pay


def _manage():
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("saas_manage_dodo", Path(__file__).resolve().parents[2] / "scripts"
                                                  / "saas_manage.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_pack_checkout_signature_and_single_grant(client, core, saas_db, dodo):
    from saas.billing import ledger

    _map_all(saas_db)
    u = make_user(saas_db, "us@example.com")
    pay = _buy(client, saas_db, dodo, "us@example.com", kind="pack", slug="pack-60")
    assert (pay.provider, pay.currency, pay.amount_minor) == ("dodo", "USD", 900)
    sent = json.loads(dodo[-1].content)
    assert dodo[-1].url.path == "/checkouts"
    assert sent["product_cart"] == [{"product_id": f"pdt_{_price_id(saas_db, 'pack-60')}", "quantity": 1}]
    assert sent["metadata"]["payment_id"] == pay.id and sent["customer"] == {"email": "us@example.com"}
    assert sent["return_url"].endswith(f"/billing/return?ref={pay.id}")
    assert sent["feature_flags"]["allow_discount_code"] is False
    event = dodo.pay(pay.provider_order_id)  # $9.00 + $0.81 tax
    assert post(client, event, secret_key=b"wrong").status_code == 400
    assert post(client, event, ts=int(time.time()) - 3600).status_code == 400  # outside the replay window
    assert post(client, event, tamper=True).status_code == 400  # body changed after signing
    assert client.post("/webhooks/dodo", content=json.dumps(event)).status_code == 400  # unsigned
    assert ledger.balance(saas_db, u.id) == 0
    assert post(client, event).json()["status"] == "processed"
    assert post(client, event).json()["duplicate"] is True  # same webhook-id redelivered
    assert post(client, event, msg_id="msg_2").json()["status"] == "duplicate"  # new id, same payment
    assert ledger.balance(saas_db, u.id) == 60
    saas_db.refresh(pay)
    assert pay.status == "paid" and pay.provider_payment_id == event["data"]["payment_id"]


def _price_id(db, slug, interval="once"):
    from saas.models.billing import Price

    return db.query(Price).filter_by(item_slug=slug, interval=interval, currency="USD", tier="default").one().id


def test_amount_mismatch_is_refused_and_flagged(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.core import User

    _map_all(saas_db)
    u = make_user(saas_db, "short@example.com")
    pay = _buy(client, saas_db, dodo, "short@example.com", kind="pack", slug="pack-60")
    assert post(client, dodo.pay(pay.provider_order_id, amount=500)).json()["status"] == "rejected"
    assert ledger.balance(saas_db, u.id) == 0
    saas_db.expire_all()
    assert "payment_mismatch" in saas_db.get(User, u.id).flags


def test_refunds_and_disputes_reverse_credits(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Payment
    from saas.models.core import User

    _map_all(saas_db)
    u = make_user(saas_db, "refund@example.com")
    pay = _buy(client, saas_db, dodo, "refund@example.com", kind="pack", slug="pack-60")
    ev = dodo.pay(pay.provider_order_id)
    post(client, ev)
    dodo_pid = ev["data"]["payment_id"]
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_1", "payment_id": dodo_pid,
                                                   "amount": 490, "currency": "USD", "is_partial": True}}
    assert post(client, refund, msg_id="msg_r1").json()["status"] == "processed"
    assert post(client, refund, msg_id="msg_r1b").json()["status"] == "duplicate"  # same refund, new delivery id
    assert ledger.balance(saas_db, u.id) == 30  # half of $9.81 back: half the minutes
    saas_db.expire_all()
    assert saas_db.get(User, u.id).billing_hold is False
    dispute = {"type": "dispute.opened", "data": {"payload_type": "Dispute", "dispute_id": "dsp_1", "payment_id": dodo_pid,
                                                  "amount": "981", "currency": "USD", "dispute_status": "dispute_opened"}}
    assert post(client, dispute, msg_id="msg_d1").json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(User, u.id).billing_hold is True
    assert saas_db.get(Payment, pay.id).status == "disputed"


def test_full_refund_after_spending_clamps_and_holds(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.core import User

    _map_all(saas_db)
    u = make_user(saas_db, "spent@example.com")
    pay = _buy(client, saas_db, dodo, "spent@example.com", kind="pack", slug="pack-60")
    ev = dodo.pay(pay.provider_order_id)
    post(client, ev)
    ledger.reserve(saas_db, u.id, "job_spent", 50)
    ledger.settle(saas_db, "job_spent", 50)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"refund_id": "ref_2", "payment_id": ev["data"]["payment_id"],
                                                   "amount": 981, "is_partial": False}}
    assert post(client, refund, msg_id="msg_r2").json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.get(User, u.id).billing_hold is True and saas_db.get(User, u.id).flags["refund"]["shortfall"] == 50


def _renewed(sub_ext, pay_id, *, amount=1500, start, end):
    return {"type": "subscription.renewed", "timestamp": _iso(time.time()), "data": {
        "payload_type": "Subscription", "subscription_id": sub_ext, "payment_id": pay_id, "status": "active",
        "recurring_pre_tax_amount": amount, "currency": "USD", "previous_billing_date": _iso(start),
        "next_billing_date": _iso(end)}}


def _sub_event(kind, sub_ext, status, **extra):
    return {"type": kind, "timestamp": _iso(time.time()),
            "data": {"payload_type": "Subscription", "subscription_id": sub_ext, "status": status, **extra}}


def test_subscription_first_charge_renewals_rollover_cap_and_endings(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Subscription
    from saas.models.core import User

    _map_all(saas_db)
    u = make_user(saas_db, "sub@example.com")
    pay = _buy(client, saas_db, dodo, "sub@example.com", kind="plan", slug="starter", interval="month")
    assert json.loads(dodo[-1].content)["product_cart"][0]["product_id"] == f"pdt_{_price_id(saas_db, 'starter', 'month')}"
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.status == "incomplete" and not sub.manual_renewal
    t0, month = time.time(), 30 * 86400
    renewal_first = _renewed("sub_d1", "pay_r2", start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewal_first, msg_id="early").status_code == 503  # not linked yet: Dodo retries later
    first = dodo.pay(pay.provider_order_id, sub_ext="sub_d1", charge_type="new", start=t0)
    assert post(client, first, msg_id="m1").json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150 and saas_db.get(User, u.id).plan_slug == "starter"
    assert saas_db.get(Subscription, sub.id).provider_subscription_id == "sub_d1"

    # Fresh envelope for the redelivery: reposting renewal_first would keep its pre-link
    # timestamp, which is _paid_stale money-only once a whole-second boundary sits between
    # its build and the first charge (Windows CI flake) — the provider's own retry arrives
    # with the renewal's payment.succeeded companion; here the rebuilt event is that shape.
    assert post(client, _renewed("sub_d1", "pay_r2", start=t0 + month, end=t0 + 2 * month),
                msg_id="m2").json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 300
    # the same renewal also arrives as payment.succeeded: one grant
    dodo.sessions["cks_r2"] = {"_body": {"metadata": {}}, "_price": 1500}
    again = dodo.pay("cks_r2", sub_ext="sub_d1", charge_type="renewal", start=t0 + month)
    again["data"]["payment_id"] = "pay_r2"
    assert post(client, again, msg_id="m2b").json()["status"] == "duplicate"
    assert post(client, _renewed("sub_d1", "pay_r3", start=t0 + 2 * month, end=t0 + 3 * month),
                msg_id="m3").json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 300  # 150 above the one-month cap expired, then 150 granted
    bad = _renewed("sub_d1", "pay_r4", amount=100, start=t0 + 3 * month, end=t0 + 4 * month)
    assert post(client, bad, msg_id="m4").json()["status"] == "rejected"
    assert ledger.balance(saas_db, u.id) == 300

    assert post(client, _sub_event("subscription.on_hold", "sub_d1", "on_hold"), msg_id="m5").json()["status"] \
        == "processed"
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "past_due" and saas_db.get(User, u.id).plan_slug == "free"
    assert post(client, _sub_event("subscription.cancelled", "sub_d1", "cancelled"), msg_id="m6").json()["status"] \
        == "processed"
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "canceled"
    assert ledger.balance(saas_db, u.id) == 300  # credits already granted stay


def test_cancel_at_period_end_keeps_the_plan_until_then(client, core, saas_db, dodo):
    from saas.models.billing import Subscription

    _map_all(saas_db)
    make_user(saas_db, "cancel@example.com")
    pay = _buy(client, saas_db, dodo, "cancel@example.com", kind="plan", slug="starter", interval="month")
    post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_c", charge_type="new"))
    r = client.post("/api/billing/subscription/cancel", headers=login(client, "cancel@example.com"))
    assert r.status_code == 200, r.text
    assert dodo[-1].method == "PATCH" and dodo[-1].url.path == "/subscriptions/sub_c"
    assert json.loads(dodo[-1].content) == {"cancel_at_next_billing_date": True}
    ev = _sub_event("subscription.cancelled", "sub_c", "active", cancel_at_next_billing_date=True)
    assert post(client, ev, msg_id="mc").json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.status == "active" and sub.cancel_at_period_end


@pytest.mark.parametrize("order", ["return_page_first", "webhook_first"])
def test_reconcile_and_webhook_in_either_order_grant_once(client, core, saas_db, dodo, order):
    from saas.billing import dodo_sync, ledger
    from saas.models.billing import Payment

    _map_all(saas_db)
    u = make_user(saas_db, f"{order}@example.com")
    pay = _buy(client, saas_db, dodo, f"{order}@example.com", kind="pack", slug="pack-60")
    assert client.get(f"/billing/return?ref={pay.id}", follow_redirects=False).headers["location"] \
        == "/app/billing?status=pending"  # not paid yet
    event = dodo.pay(pay.provider_order_id)
    if order == "webhook_first":
        assert post(client, event).json()["status"] == "processed"
    # Dodo appends its own payment_id to our return URL
    r = client.get(f"/billing/return?ref={pay.id}&payment_id={event['data']['payment_id']}&status=succeeded",
                   follow_redirects=False)
    assert r.headers["location"] == "/app/billing?status=paid"
    if order == "return_page_first":
        assert any(c.method == "GET" and c.url.path.startswith("/payments/") for c in dodo)
        assert post(client, event).json()["status"] == "duplicate"
    saas_db.expire_all()
    assert dodo_sync.reconcile(saas_db, saas_db.get(Payment, pay.id)) == "duplicate"
    assert dodo_sync.tick(saas_db) == {"reminded": 0}  # nothing open any more
    assert ledger.balance(saas_db, u.id) == 60


def test_tick_rechecks_the_amount_and_leaves_unpaid_checkouts_open(client, core, saas_db, dodo):
    from saas.billing import dodo_sync, ledger

    _map_all(saas_db)
    u = make_user(saas_db, "tick@example.com")
    short = _buy(client, saas_db, dodo, "tick@example.com", kind="pack", slug="pack-60")
    _buy(client, saas_db, dodo, "tick@example.com", kind="pack", slug="pack-60")
    dodo.pay(short.provider_order_id, amount=100)
    assert dodo_sync.tick(saas_db) == {"rejected": 1, "pending": 1, "reminded": 0}
    assert dodo_sync.tick(saas_db) == {"pending": 1, "reminded": 0}  # a flagged mismatch is not asked again
    assert ledger.balance(saas_db, u.id) == 0


def test_pass_mode_sells_a_30_day_pass_through_dodo(client, core, saas_db, dodo, monkeypatch):
    from saas.billing import catalog, ledger
    from saas.models.billing import Subscription

    monkeypatch.setattr(core, "plan_billing", "pass")
    _map_all(saas_db)
    assert catalog.payment_words()["renewal"].startswith("Plans are 30-day passes you renew yourself")
    u = make_user(saas_db, "pass@example.com")
    pay = _buy(client, saas_db, dodo, "pass@example.com", kind="plan", slug="starter", interval="month")
    assert json.loads(dodo[-1].content)["product_cart"][0]["product_id"] \
        == f"pdt_pass_{_price_id(saas_db, 'starter', 'month')}"
    assert post(client, dodo.pay(pay.provider_order_id)).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.manual_renewal and sub.status == "active" and sub.cancel_at_period_end
    assert ledger.balance(saas_db, u.id) == 150


def test_percent_codes_are_refused_for_dodo_checkouts(client, core, saas_db, dodo):
    from saas.models.billing import PromoCode

    _map_all(saas_db)
    saas_db.add(PromoCode(code="HALF", kind="percent_off", percent_off=50, applies_to="pack", max_redemptions=10))
    saas_db.commit()
    make_user(saas_db, "promo@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-60", "promo": "HALF"},
                    headers=login(client, "promo@example.com"))
    assert r.json()["error"] == "promo_not_applicable"
    assert client.get("/api/billing/catalog?country=US").json()["promo_codes_at_checkout"] is False


def test_usd_checkout_before_dodo_keys_says_payments_open_soon(client, core, saas_db, monkeypatch):
    from saas.billing.service import COUNTRY_SOON
    from saas.models.billing import Payment

    monkeypatch.setattr(core, "payment_provider_default", "dodo")
    make_user(saas_db, "soon@example.com")
    h = login(client, "soon@example.com")
    monkeypatch.setattr(core, "env", "prod")  # in dev an unconfigured provider falls back to the dev one
    r = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-60"}, headers=h)
    assert r.status_code == 503 and r.json()["message"] == COUNTRY_SOON
    assert saas_db.query(Payment).count() == 0
    monkeypatch.setattr(core, "dodo_api_key", "dodo_test_key")  # keys set, products not mapped: a clean 503 too
    r = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-60"}, headers=h)
    assert r.status_code == 503 and r.json()["error"] == "plan_not_configured"


def test_dodo_map_and_products_dry_run_then_create(client, core, saas_db, dodo, capsys, monkeypatch):
    from saas.models.billing import Price

    manage = _manage()
    with pytest.raises(SystemExit):
        manage.main(["dodo-map", "pack", "pack-60", "--product-id", "nope"])
    assert manage.main(["dodo-map", "pack", "pack-60", "--product-id", "pdt_MINE"]) == 0
    assert "must charge exactly $9" in capsys.readouterr().out
    assert manage.main(["dodo-products", "--create"]) == 0  # no --yes: a dry run
    out = capsys.readouterr().out
    assert "pack pack-60 once USD/default $9: pdt_MINE" in out
    assert "plan starter month USD/default $15: not mapped (would create)" in out and "INR" not in out
    assert dodo.products == {}
    assert manage.main(["dodo-products", "--create", "--yes"]) == 0
    assert len(dodo.products) == 17  # 6 plan + 3 pack prices x 2 tiers, minus pack-60 mapped by hand
    saas_db.expire_all()
    for row in saas_db.query(Price).filter_by(currency="USD"):
        if row.provider_refs["dodo_product_id"] == "pdt_MINE":
            continue
        body = dodo.products[row.provider_refs["dodo_product_id"]]
        assert body["tax_category"] == "saas" and body["price"]["tax_inclusive"] is False
        assert body["price"]["price"] == row.amount_minor and body["price"]["currency"] == "USD"
        assert body["price"]["type"] == ("one_time_price" if row.item_kind == "pack" else "recurring_price")
        if row.item_kind == "plan":
            assert body["price"]["payment_frequency_interval"] == ("Month" if row.interval == "month" else "Year")
    assert manage.main(["dodo-products"]) == 0
    assert "not mapped" not in capsys.readouterr().out
    monkeypatch.setattr(core, "dodo_env", "live")  # test-mode products don't exist in live mode
    assert manage.main(["dodo-products"]) == 0
    assert capsys.readouterr().out.count("not mapped") == 18


# ---- issue fixes: #97, #101, #103 ---------------------------------------------------------------------

def test_renewal_after_cancellation_is_rejected_not_resurrected(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Subscription
    from saas.models.core import User

    _map_all(saas_db)
    u = make_user(saas_db, "dodolate@example.com")
    pay = _buy(client, saas_db, dodo, "dodolate@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_late", charge_type="new", start=t0),
                msg_id="l1").json()["status"] == "processed"
    assert post(client, _sub_event("subscription.cancelled", "sub_late", "cancelled"), msg_id="l2").json()["status"] \
        == "processed"
    stale = _renewed("sub_late", "pay_late2", start=t0 + month, end=t0 + 2 * month)
    assert post(client, stale, msg_id="l3").json()["status"] == "rejected"
    on_hold = _sub_event("subscription.on_hold", "sub_late", "on_hold")
    assert post(client, on_hold, msg_id="l4").json()["status"] == "ignored"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.status == "canceled" and saas_db.get(User, u.id).plan_slug == "free"
    assert ledger.balance(saas_db, u.id) == 150


def test_renewed_first_then_payment_succeeded_records_the_gross_total(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Payment

    _map_all(saas_db)
    u = make_user(saas_db, "dodototal@example.com")
    pay = _buy(client, saas_db, dodo, "dodototal@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_tot", charge_type="new", start=t0),
                msg_id="t1").json()["status"] == "processed"
    renewed = _renewed("sub_tot", "pay_t2", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="t2").json()["status"] == "processed"
    dodo.sessions["cks_t2"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_t2", sub_ext="sub_tot", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_t2"  # the same renewal arriving as payment.succeeded (1500 + 120 tax)
    assert post(client, succeeded, msg_id="t3").json()["status"] == "duplicate"
    saas_db.expire_all()
    paid = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_t2").one()
    assert paid.meta.get("dodo_total") == 1620
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_t2",
                                                   "payment_id": "pay_t2", "amount": 810, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="t4").json()["status"] == "processed"
    saas_db.expire_all()
    paid = saas_db.get(Payment, paid.id)
    assert paid.credits_reversed == 75  # 50% of 150 credits on the $16.20 gross charge, not 81 on $15.00
    assert ledger.balance(saas_db, u.id) == 225


def test_renewed_first_partial_refund_before_companion_rescales_on_total(client, core, saas_db, dodo):
    # #337: same charges as #101, but the partial refund lands BEFORE the tax-inclusive companion.
    # It books 81 against the $15.00 pre-tax fallback; the companion must rescale it to 75.
    from saas.billing import ledger
    from saas.models.billing import Payment

    _map_all(saas_db)
    u = make_user(saas_db, "dodo337@example.com")
    pay = _buy(client, saas_db, dodo, "dodo337@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_337", charge_type="new", start=t0),
                msg_id="337_1").json()["status"] == "processed"
    renewed = _renewed("sub_337", "pay_337renew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="337_2").json()["status"] == "processed"
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_337",
                                                   "payment_id": "pay_337renew", "amount": 810, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="337_3").json()["status"] == "processed"
    saas_db.expire_all()
    paid = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_337renew").one()
    assert paid.credits_reversed == 81 and ledger.balance(saas_db, u.id) == 219  # pre-tax fallback scale
    dodo.sessions["cks_337"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_337", sub_ext="sub_337", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_337renew"  # companion: $15.00 + $1.20 tax = $16.20 gross
    assert post(client, succeeded, msg_id="337_4").json()["status"] == "duplicate"
    saas_db.expire_all()
    paid = saas_db.get(Payment, paid.id)
    assert paid.meta.get("dodo_total") == 1620
    assert paid.status == "partially_refunded"
    assert paid.credits_reversed == 75  # gross-proportional, not the pre-tax-fallback 81
    assert paid.refunded_minor == 750  # 1500 * 810 // 1620, as if the total had been known at refund time
    assert ledger.balance(saas_db, u.id) == 225
    assert post(client, succeeded, msg_id="337_5").json()["status"] == "duplicate"  # redelivery must not double-restore
    saas_db.expire_all()
    paid = saas_db.get(Payment, paid.id)
    assert paid.credits_reversed == 75 and ledger.balance(saas_db, u.id) == 225


def test_renewed_first_partial_refund_rescales_referral_claw(client, core, saas_db, dodo):
    # #337 referral leg: a rewarded row on the renewal payment is clawed at the pre-tax scale
    # (11 of 20 at 81/150); the companion rescale must restore the excess claw (to 10 at 75/150).
    from saas.billing import ledger
    from saas.models.billing import Payment, Referral

    _map_all(saas_db)
    u = make_user(saas_db, "dodo337ref@example.com")
    pay = _buy(client, saas_db, dodo, "dodo337ref@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_337r", charge_type="new", start=t0),
                msg_id="337r_1").json()["status"] == "processed"
    renewed = _renewed("sub_337r", "pay_337rrenew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="337r_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_337rrenew").one()
    referrer = make_user(saas_db, "ref337referrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test337",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_337r",
                                                   "payment_id": "pay_337rrenew", "amount": 810, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="337r_3").json()["status"] == "processed"
    saas_db.expire_all()
    ref = saas_db.get(Referral, ref.id)
    assert ref.reward_clawed == 11 and ledger.balance(saas_db, referrer.id) == 9  # pre-tax scale claw
    dodo.sessions["cks_337r"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_337r", sub_ext="sub_337r", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_337rrenew"
    assert post(client, succeeded, msg_id="337r_4").json()["status"] == "duplicate"
    saas_db.expire_all()
    ref = saas_db.get(Referral, ref.id)
    assert ref.reward_clawed == 10 and ledger.balance(saas_db, referrer.id) == 10
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.credits_reversed == 75 and ledger.balance(saas_db, u.id) == 225


def test_rescaled_partial_second_partial_on_consumed_target_redebits(client, core, saas_db, dodo):
    # #339: after the companion rescale rolls 81 -> 75, a further partial whose cumulative
    # target is exactly 81 must debit again (the pre-rescale reverse key is still consumed),
    # on both the payment and referral legs.
    from saas.billing import ledger
    from saas.models.billing import Payment, Referral

    _map_all(saas_db)
    u = make_user(saas_db, "dodo339@example.com")
    pay = _buy(client, saas_db, dodo, "dodo339@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_339", charge_type="new", start=t0),
                msg_id="339_1").json()["status"] == "processed"
    renewed = _renewed("sub_339", "pay_339renew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="339_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_339renew").one()
    referrer = make_user(saas_db, "ref339referrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test339",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_339",
                                                   "payment_id": "pay_339renew", "amount": 810, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="339_3").json()["status"] == "processed"
    dodo.sessions["cks_339"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_339", sub_ext="sub_339", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_339renew"  # companion: $15.00 + $1.20 tax = $16.20 gross
    assert post(client, succeeded, msg_id="339_4").json()["status"] == "duplicate"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.credits_reversed == 75 and renewal.refunded_minor == 750
    assert ledger.balance(saas_db, u.id) == 225
    ref = saas_db.get(Referral, ref.id)
    assert ref.reward_clawed == 10 and ledger.balance(saas_db, referrer.id) == 10
    # +65 gross: cumulative 875 gross -> ours 810 -> target 81, the pre-rescale target.
    second = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_339b",
                                                   "payment_id": "pay_339renew", "amount": 65, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, second, msg_id="339_5").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.credits_reversed == 81 and renewal.refunded_minor == 810
    assert ledger.balance(saas_db, u.id) == 219
    ref = saas_db.get(Referral, ref.id)
    assert ref.reward_clawed == 11 and ledger.balance(saas_db, referrer.id) == 9
    # Redelivery of the same refund must not debit twice.
    assert post(client, second, msg_id="339_6").json()["status"] == "duplicate"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.credits_reversed == 81 and ledger.balance(saas_db, u.id) == 219
    assert ledger.balance(saas_db, referrer.id) == 9


def test_rescaled_partial_referral_due_rehit_claws_again(client, core, saas_db, dodo):
    # c91 P1 natural cell: +76 gross lands payment target 82 (fresh) but referral due 11
    # again (the pre-rescale clawed value, restored to 10 by the companion). The claw must
    # debit again: referrer 10 -> 9, clawed 10 -> 11, permanently (no later self-correction).
    from saas.billing import ledger
    from saas.models.billing import Payment, Referral

    _map_all(saas_db)
    u = make_user(saas_db, "dodo339p1@example.com")
    pay = _buy(client, saas_db, dodo, "dodo339p1@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_339p1", charge_type="new", start=t0),
                msg_id="339p1_1").json()["status"] == "processed"
    renewed = _renewed("sub_339p1", "pay_339p1renew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="339p1_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_339p1renew").one()
    referrer = make_user(saas_db, "ref339p1referrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test339p1",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_339p1",
                                                   "payment_id": "pay_339p1renew", "amount": 810, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="339p1_3").json()["status"] == "processed"
    dodo.sessions["cks_339p1"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_339p1", sub_ext="sub_339p1", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_339p1renew"
    assert post(client, succeeded, msg_id="339p1_4").json()["status"] == "duplicate"
    saas_db.expire_all()
    ref = saas_db.get(Referral, ref.id)
    assert ref.reward_clawed == 10 and ledger.balance(saas_db, referrer.id) == 10
    # +76 gross: cumulative 886 -> ours 820 -> payment target 82, referral due 11 again.
    second = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_339p1b",
                                                   "payment_id": "pay_339p1renew", "amount": 76, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, second, msg_id="339p1_5").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.credits_reversed == 82 and renewal.refunded_minor == 820
    assert ledger.balance(saas_db, u.id) == 218
    ref = saas_db.get(Referral, ref.id)
    assert ref.reward_clawed == 11 and ledger.balance(saas_db, referrer.id) == 9


def test_referral_claw_not_recorded_when_debit_not_applied(client, core, saas_db, dodo):
    # c91 P1 ignored-return pin: if the claw debit returns None (key already applied), the
    # recorded claw must NOT advance — every later claw is due-minus-recorded, so recording
    # an untaken due would lose the delta permanently. Pre-apply the exact current-epoch
    # transition key reverse:referral:{ref}:e1:10:11 (#343: the companion rescale above bumped
    # the epoch), then drive a refund whose referral due re-attempts it.
    from saas.billing import ledger
    from saas.models.billing import Payment, Referral

    _map_all(saas_db)
    u = make_user(saas_db, "dodo339p1g@example.com")
    pay = _buy(client, saas_db, dodo, "dodo339p1g@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_339p1g", charge_type="new", start=t0),
                msg_id="339p1g_1").json()["status"] == "processed"
    renewed = _renewed("sub_339p1g", "pay_339p1grenew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="339p1g_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_339p1grenew").one()
    referrer = make_user(saas_db, "ref339p1greferrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test339p1g",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_339p1g",
                                                   "payment_id": "pay_339p1grenew", "amount": 810, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="339p1g_3").json()["status"] == "processed"
    dodo.sessions["cks_339p1g"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_339p1g", sub_ext="sub_339p1g", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_339p1grenew"
    assert post(client, succeeded, msg_id="339p1g_4").json()["status"] == "duplicate"
    saas_db.expire_all()
    ref = saas_db.get(Referral, ref.id)
    assert ref.reward_clawed == 10 and ledger.balance(saas_db, referrer.id) == 10
    applied = ledger.debit(saas_db, referrer.id, 1, kind="refund",
                           idempotency_key=f"reverse:referral:{ref.id}:e1:10:11", clamp=True,
                           note="Referral reward reversed (refund)")
    assert applied is not None
    saas_db.commit()
    assert ledger.balance(saas_db, referrer.id) == 9  # the pre-applied entry took the credit
    # +65 gross: payment target 81 (fresh transition, debits), referral due 11 re-attempts the
    # pre-applied :e1:10:11 key -> debit returns None -> recorded claw must stay 10.
    second = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_339p1gb",
                                                   "payment_id": "pay_339p1grenew", "amount": 65, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, second, msg_id="339p1g_5").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.credits_reversed == 81 and renewal.refunded_minor == 810
    assert ledger.balance(saas_db, u.id) == 219
    ref = saas_db.get(Referral, ref.id)
    assert ref.reward_clawed == 10 and ledger.balance(saas_db, referrer.id) == 9


def test_rescaled_1499_edge_chargeback_reverses_granted_total(client, core, saas_db, dodo):
    # c91 P2: a 1499-gross partial books target 150 (= granted, half-up) pre-companion while
    # staying partially_refunded; the companion rescales to 139; a chargeback then re-targets
    # the granted total 150 and must debit the 11 again (terminal: no later event re-targets
    # anything else), voiding the referral at clawed 20.
    from saas.billing import ledger
    from saas.models.billing import Payment, Referral, Subscription

    _map_all(saas_db)
    u = make_user(saas_db, "dodo339p2@example.com")
    pay = _buy(client, saas_db, dodo, "dodo339p2@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_339p2", charge_type="new", start=t0),
                msg_id="339p2_1").json()["status"] == "processed"
    renewed = _renewed("sub_339p2", "pay_339p2renew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="339p2_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_339p2renew").one()
    referrer = make_user(saas_db, "ref339p2referrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test339p2",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_339p2",
                                                   "payment_id": "pay_339p2renew", "amount": 1499, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="339p2_3").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.status == "partially_refunded" and renewal.credits_reversed == 150
    dodo.sessions["cks_339p2"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_339p2", sub_ext="sub_339p2", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_339p2renew"
    assert post(client, succeeded, msg_id="339p2_4").json()["status"] == "duplicate"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.credits_reversed == 139 and renewal.refunded_minor == 1387
    assert ledger.balance(saas_db, u.id) == 161
    ref = saas_db.get(Referral, ref.id)
    assert ref.reward_clawed == 19 and ledger.balance(saas_db, referrer.id) == 1
    dispute = {"type": "dispute.opened", "data": {"payload_type": "Dispute", "dispute_id": "dsp_339p2",
                                                  "payment_id": "pay_339p2renew", "amount": "1620",
                                                  "currency": "USD", "dispute_status": "dispute_opened"}}
    assert post(client, dispute, msg_id="339p2_5").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.status == "disputed" and renewal.credits_reversed == 150
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.get(Subscription, pay.subscription_id).status == "canceled"
    ref = saas_db.get(Referral, ref.id)
    assert ref.status == "void" and ref.reward_clawed == 20
    assert ledger.balance(saas_db, referrer.id) == 0


def test_two_precompanion_partials_rescale_onto_transition_start_redebits(client, core, saas_db, dodo):
    # #343 P4 (c98): legacy non-granted rows, then a post-fix transition BEFORE the rescale
    # (81:88 / referral 11:12); the companion rescale lowers booked back onto that transition's
    # start (81 / clawed 11); a later partial re-reaching 88 must debit/claw again in a fresh
    # key namespace, landing 88/212 and referral clawed 12/referrer 8 at the resting partial.
    from saas.billing import ledger
    from saas.models.billing import CreditEntry, Payment, Referral

    _map_all(saas_db)
    u = make_user(saas_db, "dodo343p4@example.com")
    pay = _buy(client, saas_db, dodo, "dodo343p4@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_343p4", charge_type="new", start=t0),
                msg_id="343p4_1").json()["status"] == "processed"
    renewed = _renewed("sub_343p4", "pay_343p4renew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="343p4_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_343p4renew").one()
    referrer = make_user(saas_db, "ref343p4referrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test343p4",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343p4",
                                                   "payment_id": "pay_343p4renew", "amount": 810, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="343p4_3").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 81 and ledger.balance(saas_db, u.id) == 219
    assert ref.reward_clawed == 11 and ledger.balance(saas_db, referrer.id) == 9
    # Legacy rows: the first entries predate the transition-key format (non-granted targets).
    pay_entry = saas_db.query(CreditEntry).filter_by(
        idempotency_key=f"reverse:{renewal.id}:0:81").one()
    pay_entry.idempotency_key = f"reverse:{renewal.id}:81"
    ref_entry = saas_db.query(CreditEntry).filter_by(
        idempotency_key=f"reverse:referral:{ref.id}:0:11").one()
    ref_entry.idempotency_key = f"reverse:referral:{ref.id}:11"
    saas_db.commit()
    # +65 gross pre-companion (cum 875, ours 875) -> target 88 via the fresh 81:88 / 11:12.
    second = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343p4b",
                                                   "payment_id": "pay_343p4renew", "amount": 65, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, second, msg_id="343p4_4").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 88 and renewal.refunded_minor == 875
    assert ledger.balance(saas_db, u.id) == 212
    assert ref.reward_clawed == 12 and ledger.balance(saas_db, referrer.id) == 8
    # Companion rescales cum 875 -> ours 810, target 81 = the start of the consumed 81:88.
    dodo.sessions["cks_343p4"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_343p4", sub_ext="sub_343p4", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_343p4renew"
    assert post(client, succeeded, msg_id="343p4_5").json()["status"] == "duplicate"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 81 and renewal.refunded_minor == 810
    assert ledger.balance(saas_db, u.id) == 219
    assert ref.reward_clawed == 11 and ledger.balance(saas_db, referrer.id) == 9
    # Simulate a row rescaled BEFORE #343 shipped: the epoch backfills to 0 while the committed
    # restore entries remain — the re-hit must self-heal into the fresh epoch-1 namespace.
    renewal.reverse_epoch = 0
    saas_db.commit()
    # +76 gross (cum 951, ours 880) -> target 88 again: the re-hit must debit 7 / claw 1 anew.
    third = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343p4c",
                                                  "payment_id": "pay_343p4renew", "amount": 76, "currency": "USD",
                                                  "is_partial": True}}
    assert post(client, third, msg_id="343p4_6").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 88 and renewal.refunded_minor == 880
    assert ledger.balance(saas_db, u.id) == 212
    assert ref.reward_clawed == 12 and ledger.balance(saas_db, referrer.id) == 8
    # Redelivery of the re-hit refund must not debit twice.
    assert post(client, third, msg_id="343p4_7").json()["status"] == "duplicate"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.credits_reversed == 88 and ledger.balance(saas_db, u.id) == 212
    assert ledger.balance(saas_db, referrer.id) == 8


def test_two_precompanion_partials_1499_rescale_onto_transition_start_terminal(client, core, saas_db, dodo):
    # #343 P6 (c98): two pre-companion partials book 0:139 then 139:150 (1499 half-up to the
    # granted total, still partially_refunded); the companion rescales booked to 139, the start
    # of the consumed 139:150. Every later event re-targets 150, so the re-hit must debit in a
    # fresh key namespace or the loss is permanent: end 150 / balance 150 / referrer 0.
    from saas.billing import ledger
    from saas.models.billing import Payment, Referral, Subscription

    _map_all(saas_db)
    u = make_user(saas_db, "dodo343p6@example.com")
    pay = _buy(client, saas_db, dodo, "dodo343p6@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_343p6", charge_type="new", start=t0),
                msg_id="343p6_1").json()["status"] == "processed"
    renewed = _renewed("sub_343p6", "pay_343p6renew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="343p6_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_343p6renew").one()
    referrer = make_user(saas_db, "ref343p6referrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test343p6",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    first = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343p6",
                                                  "payment_id": "pay_343p6renew", "amount": 1390, "currency": "USD",
                                                  "is_partial": True}}
    assert post(client, first, msg_id="343p6_3").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 139 and ledger.balance(saas_db, u.id) == 161
    assert ref.reward_clawed == 19 and ledger.balance(saas_db, referrer.id) == 1
    # +109 gross (cum 1499, ours 1499) -> target 150 via 139:150, still only partially_refunded.
    second = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343p6b",
                                                   "payment_id": "pay_343p6renew", "amount": 109, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, second, msg_id="343p6_4").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.status == "partially_refunded" and renewal.credits_reversed == 150
    assert renewal.refunded_minor == 1499 and ledger.balance(saas_db, u.id) == 150
    assert ref.reward_clawed == 20 and ledger.balance(saas_db, referrer.id) == 0
    # Companion -> corrected 1387, target 139 (the start of the consumed 139:150).
    dodo.sessions["cks_343p6"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_343p6", sub_ext="sub_343p6", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_343p6renew"
    assert post(client, succeeded, msg_id="343p6_5").json()["status"] == "duplicate"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 139 and renewal.refunded_minor == 1387
    assert ledger.balance(saas_db, u.id) == 161
    assert ref.reward_clawed == 19 and ledger.balance(saas_db, referrer.id) == 1
    # +121 gross (cum 1620, ours 1500) -> target 150 via the consumed 139:150: must debit anew.
    third = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343p6c",
                                                  "payment_id": "pay_343p6renew", "amount": 121, "currency": "USD",
                                                  "is_partial": True}}
    assert post(client, third, msg_id="343p6_6").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.status == "refunded" and renewal.credits_reversed == 150
    assert ledger.balance(saas_db, u.id) == 150
    assert saas_db.get(Subscription, pay.subscription_id).status == "canceled"
    assert ref.status == "void" and ref.reward_clawed == 20
    assert ledger.balance(saas_db, referrer.id) == 0
    # Chargeback and declared-full re-target the same 150 (delta 0 now): no movement, terminal 150.
    dispute = {"type": "dispute.opened", "data": {"payload_type": "Dispute", "dispute_id": "dsp_343p6",
                                                  "payment_id": "pay_343p6renew", "amount": "1620",
                                                  "currency": "USD", "dispute_status": "dispute_opened"}}
    assert post(client, dispute, msg_id="343p6_7").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.status == "disputed" and renewal.credits_reversed == 150
    assert ledger.balance(saas_db, u.id) == 150
    full = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343p6full",
                                                 "payment_id": "pay_343p6renew", "amount": 1620, "currency": "USD",
                                                 "is_partial": False}}
    assert post(client, full, msg_id="343p6_8").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.status == "refunded" and renewal.credits_reversed == 150
    assert ledger.balance(saas_db, u.id) == 150
    assert ref.status == "void" and ref.reward_clawed == 20
    assert ledger.balance(saas_db, referrer.id) == 0


def test_stale_snapshot_straddling_committed_rescale_redebits_full_delta(client, core, saas_db, dodo):
    # #343 GAP1 sequential straddle sim: a delivery that loaded the Payment BEFORE the companion
    # rescale committed (booked 88, epoch 0) resumes afterwards with a cumulative target above
    # the pre-rescale booked (93). Driving the debit from that stale snapshot must re-read the
    # committed rescale (booked 81, epoch 1) and debit the full 12 — debiting the stale delta
    # (5, over money the restore already returned as part of the 7) would leave booked/money
    # diverged by the restored excess permanently.
    from saas.billing import ledger, service
    from saas.models.billing import Payment, Referral

    _map_all(saas_db)
    u = make_user(saas_db, "dodo343stale@example.com")
    pay = _buy(client, saas_db, dodo, "dodo343stale@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_343stale", charge_type="new", start=t0),
                msg_id="343stale_1").json()["status"] == "processed"
    renewed = _renewed("sub_343stale", "pay_343stalerenew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="343stale_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_343stalerenew").one()
    referrer = make_user(saas_db, "ref343stalereferrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test343stale",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343stale",
                                                   "payment_id": "pay_343stalerenew", "amount": 810, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="343stale_3").json()["status"] == "processed"
    second = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343staleb",
                                                   "payment_id": "pay_343stalerenew", "amount": 65, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, second, msg_id="343stale_4").json()["status"] == "processed"
    # Stale snapshot: this object keeps booked=88/epoch=0 in the identity map from here on.
    saas_db.expire_all()
    stale = saas_db.get(Payment, renewal.id)
    assert stale.credits_reversed == 88 and int(stale.reverse_epoch or 0) == 0
    # Companion commits the rescale underneath it: booked 88 -> 81, restore 7, epoch -> 1.
    dodo.sessions["cks_343stale"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_343stale", sub_ext="sub_343stale", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_343stalerenew"
    assert post(client, succeeded, msg_id="343stale_5").json()["status"] == "duplicate"
    # The straddled delivery resumes (cum 1004 gross -> ours 929 -> target 93) on the stale object.
    out = service.reverse_payment(saas_db, stale, reason="refund", refunded_minor=929)
    saas_db.commit()
    assert out["reversed"] == 12
    # The held object itself was cache-busted: it now carries the committed epoch/booked,
    # not the pre-rescale snapshot it was loaded with (88/epoch 0).
    assert int(stale.reverse_epoch or 0) == 1 and stale.credits_reversed == 93
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 93 and renewal.refunded_minor == 929
    assert ledger.balance(saas_db, u.id) == 207
    assert ref.reward_clawed == 12 and ledger.balance(saas_db, referrer.id) == 8


def test_second_rescale_to_same_target_restores_excess_again(client, core, saas_db, dodo):
    # #343 GAP2 (c98 P3 commit-once): a second lowering to the SAME target (booked re-advanced
    # between lowerings) must grant the restore anew — keying restore grants by the pre-lowering
    # epoch keeps the second grant out of the first lowering's consumed key, so booked and money
    # cannot diverge when the grant would otherwise return None.
    from saas.billing import ledger, service
    from saas.models.billing import Payment, Referral

    _map_all(saas_db)
    u = make_user(saas_db, "dodo343p3@example.com")
    pay = _buy(client, saas_db, dodo, "dodo343p3@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_343p3", charge_type="new", start=t0),
                msg_id="343p3_1").json()["status"] == "processed"
    renewed = _renewed("sub_343p3", "pay_343p3renew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="343p3_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_343p3renew").one()
    referrer = make_user(saas_db, "ref343p3referrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test343p3",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343p3",
                                                   "payment_id": "pay_343p3renew", "amount": 810, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="343p3_3").json()["status"] == "processed"
    dodo.sessions["cks_343p3"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_343p3", sub_ext="sub_343p3", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_343p3renew"
    assert post(client, succeeded, msg_id="343p3_4").json()["status"] == "duplicate"
    # First lowering (via the companion): 81 -> 75. Re-advance to 81 via the next partial.
    second = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343p3b",
                                                   "payment_id": "pay_343p3renew", "amount": 65, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, second, msg_id="343p3_5").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 81 and ledger.balance(saas_db, u.id) == 219
    assert ref.reward_clawed == 11 and ledger.balance(saas_db, referrer.id) == 9
    # Second lowering to the same target 75: the 6cr/1cr excess must actually be granted again.
    out = service.rescale_partial_reversal(saas_db, renewal, target=75, refunded_minor=750)
    saas_db.commit()
    assert out["restored"] == 6
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 75 and renewal.refunded_minor == 750
    assert ledger.balance(saas_db, u.id) == 225
    assert ref.reward_clawed == 10 and ledger.balance(saas_db, referrer.id) == 10


def test_legacy_row_rescale_first_postfix_then_rehit(client, core, saas_db, dodo):
    # #343 heal-epoch pin: a row rescaled BEFORE #343 shipped (epoch backfilled 0, pre-fix
    # no-e-segment restore keys, epoch-0 transition keys) whose FIRST post-fix reversal event
    # is a rescale (not a reverse_payment heal). The rescale mints its restore under e0 (fresh
    # vs the legacy keys, so it grants), bumps the stored epoch 0 -> 1, and the subsequent
    # re-hit debits under e1 — no namespace collision between e0 restores, e1 debits, e1 restores.
    from saas.billing import ledger, service
    from saas.models.billing import CreditEntry, Payment, Referral

    _map_all(saas_db)
    u = make_user(saas_db, "dodo343leg@example.com")
    pay = _buy(client, saas_db, dodo, "dodo343leg@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_343leg", charge_type="new", start=t0),
                msg_id="343leg_1").json()["status"] == "processed"
    renewed = _renewed("sub_343leg", "pay_343legrenew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="343leg_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_343legrenew").one()
    referrer = make_user(saas_db, "ref343legreferrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test343leg",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343leg",
                                                   "payment_id": "pay_343legrenew", "amount": 810, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="343leg_3").json()["status"] == "processed"
    second = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343legb",
                                                   "payment_id": "pay_343legrenew", "amount": 65, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, second, msg_id="343leg_4").json()["status"] == "processed"
    dodo.sessions["cks_343leg"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_343leg", sub_ext="sub_343leg", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_343legrenew"
    assert post(client, succeeded, msg_id="343leg_5").json()["status"] == "duplicate"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 81 and ledger.balance(saas_db, u.id) == 219
    assert ref.reward_clawed == 11 and ledger.balance(saas_db, referrer.id) == 9
    # Legacy-ify: epoch backfilled to 0 and restore entries renamed to the pre-#343 key format.
    renewal.reverse_epoch = 0
    for e in saas_db.query(CreditEntry).filter(
            CreditEntry.idempotency_key.startswith(f"reverse-restore:{renewal.id}:")).all():
        e.idempotency_key = e.idempotency_key.replace(":e0:", ":")
    for e in saas_db.query(CreditEntry).filter(
            CreditEntry.idempotency_key.startswith(f"reverse:referral-restore:{ref.id}:")).all():
        e.idempotency_key = e.idempotency_key.replace(":e0:", ":")
    # Pre-fix re-advance back up to 88 (money taken, booked/clawed raised). The 81:88 / 11:12
    # epoch-0 transition keys are already consumed by the setup's second partial above, so the
    # re-advance money is taken under neutral keys; taken-cap sums are unaffected (88 / 12).
    ledger.debit(saas_db, u.id, 7, kind="admin_adjust", idempotency_key="test343leg:readvance",
                 clamp=True, note="Simulated pre-fix re-advance")
    ledger.debit(saas_db, referrer.id, 1, kind="admin_adjust", idempotency_key="test343leg:refreadvance",
                 clamp=True, note="Simulated pre-fix re-advance")
    renewal.credits_reversed = 88
    ref.reward_clawed = 12
    saas_db.commit()
    assert ledger.balance(saas_db, u.id) == 212 and ledger.balance(saas_db, referrer.id) == 8
    # FIRST post-fix event is a rescale lowering 88 -> 81 (no reverse_payment heal ran).
    out = service.rescale_partial_reversal(saas_db, renewal, target=81, refunded_minor=810)
    saas_db.commit()
    assert out["restored"] == 7
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 81 and int(renewal.reverse_epoch or 0) == 1
    assert ledger.balance(saas_db, u.id) == 219
    assert ref.reward_clawed == 11 and ledger.balance(saas_db, referrer.id) == 9
    # Subsequent re-hit to 88 debits under e1 (the consumed epoch-0 81:88 no longer matters).
    third = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343legc",
                                                  "payment_id": "pay_343legrenew", "amount": 76, "currency": "USD",
                                                  "is_partial": True}}
    assert post(client, third, msg_id="343leg_6").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 88 and renewal.refunded_minor == 880
    assert ledger.balance(saas_db, u.id) == 212
    assert ref.reward_clawed == 12 and ledger.balance(saas_db, referrer.id) == 8
    assert saas_db.query(CreditEntry).filter_by(
        idempotency_key=f"reverse:{renewal.id}:e1:81:88").count() == 1


def test_clamped_partial_restore_rehit_clamp_debits_anew(client, core, saas_db, dodo):
    # #343 c99 P1 / c100-adjacent: 81:88 clamps take 3 (spend to 3 first), the companion restore
    # is capped at that take (3), and the re-hit to 88 must clamp-debit 3 anew under the new
    # epoch, landing booked 88/balance 0. Continuation to 93 then takes only the fresh delta
    # (5 -> balance 15); the pre-fix inflated 81:93 delta collected the forgiven shortfall (11).
    from saas.billing import ledger
    from saas.models.billing import Payment, Referral

    _map_all(saas_db)
    u = make_user(saas_db, "dodo343c100p1@example.com")
    pay = _buy(client, saas_db, dodo, "dodo343c100p1@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_343c100p1", charge_type="new", start=t0),
                msg_id="343c100p1_1").json()["status"] == "processed"
    renewed = _renewed("sub_343c100p1", "pay_343c100p1renew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="343c100p1_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_343c100p1renew").one()
    referrer = make_user(saas_db, "ref343c100p1referrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test343c100p1",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343c100p1",
                                                   "payment_id": "pay_343c100p1renew", "amount": 810, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="343c100p1_3").json()["status"] == "processed"
    ledger.debit(saas_db, u.id, 216, kind="admin_adjust", idempotency_key="test343c100p1:spend", clamp=True)
    saas_db.commit()
    second = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343c100p1b",
                                                   "payment_id": "pay_343c100p1renew", "amount": 65, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, second, msg_id="343c100p1_4").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.credits_reversed == 88 and ledger.balance(saas_db, u.id) == 0  # 81:88 clamped take 3
    dodo.sessions["cks_343c100p1"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_343c100p1", sub_ext="sub_343c100p1", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_343c100p1renew"
    assert post(client, succeeded, msg_id="343c100p1_5").json()["status"] == "duplicate"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 81 and ledger.balance(saas_db, u.id) == 3  # restore capped at take 3
    assert ref.reward_clawed == 11 and ledger.balance(saas_db, referrer.id) == 9
    third = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343c100p1c",
                                                  "payment_id": "pay_343c100p1renew", "amount": 76, "currency": "USD",
                                                  "is_partial": True}}
    assert post(client, third, msg_id="343c100p1_6").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 88 and renewal.refunded_minor == 880
    assert ledger.balance(saas_db, u.id) == 0  # re-hit clamp-debits 3 anew (pre-fix: stays 81/3)
    assert ref.reward_clawed == 12 and ledger.balance(saas_db, referrer.id) == 8
    ledger.grant(saas_db, u.id, 20, kind="admin_adjust", idempotency_key="test343c100p1:earn",
                 note="Simulated earn")
    saas_db.commit()
    fourth = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343c100p1d",
                                                   "payment_id": "pay_343c100p1renew", "amount": 53, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, fourth, msg_id="343c100p1_7").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 93 and ledger.balance(saas_db, u.id) == 15  # NOT 11 (inflated delta)
    assert ref.reward_clawed == 12 and ledger.balance(saas_db, referrer.id) == 8


def test_referral_only_collision_clamped_take0_claws_under_new_epoch(client, core, saas_db, dodo):
    # #343 c100 P1: payment leg fresh/correct throughout, referral leg alone collides on a
    # clamped take-0 entry (13:14) with zero referral restore at the companion rescale.
    # The +90 re-hit to 103 must claw 1 under the new epoch (referrer 10 -> 9, clawed 14).
    from saas.billing import ledger
    from saas.models.billing import Payment, Referral

    _map_all(saas_db)
    u = make_user(saas_db, "dodo343c100p2@example.com")
    pay = _buy(client, saas_db, dodo, "dodo343c100p2@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_343c100p2", charge_type="new", start=t0),
                msg_id="343c100p2_1").json()["status"] == "processed"
    renewed = _renewed("sub_343c100p2", "pay_343c100p2renew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="343c100p2_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_343c100p2renew").one()
    referrer = make_user(saas_db, "ref343c100p2referrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test343c100p2",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343c100p2",
                                                   "payment_id": "pay_343c100p2renew", "amount": 810, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="343c100p2_3").json()["status"] == "processed"
    ledger.debit(saas_db, referrer.id, 9, kind="admin_adjust", idempotency_key="test343c100p2:refspend",
                 clamp=True)
    saas_db.commit()
    for i in range(3):  # +70 x3 pre-companion: payment 88/95/102, referral 11:12/12:13/13:14 take-0
        part = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": f"ref_343c100p2p{i}",
                                                     "payment_id": "pay_343c100p2renew", "amount": 70, "currency": "USD",
                                                     "is_partial": True}}
        assert post(client, part, msg_id=f"343c100p2_p{i}").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 102 and ledger.balance(saas_db, u.id) == 198
    assert ref.reward_clawed == 14 and ledger.balance(saas_db, referrer.id) == 0
    dodo.sessions["cks_343c100p2"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_343c100p2", sub_ext="sub_343c100p2", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_343c100p2renew"
    assert post(client, succeeded, msg_id="343c100p2_7").json()["status"] == "duplicate"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 94 and renewal.refunded_minor == 944
    assert ledger.balance(saas_db, u.id) == 206
    assert ref.reward_clawed == 13 and ledger.balance(saas_db, referrer.id) == 0  # zero referral restore
    ledger.grant(saas_db, referrer.id, 10, kind="admin_adjust", idempotency_key="test343c100p2:refearn",
                 note="Simulated earn")
    saas_db.commit()
    nxt = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343c100p2q",
                                                "payment_id": "pay_343c100p2renew", "amount": 90, "currency": "USD",
                                                "is_partial": True}}
    assert post(client, nxt, msg_id="343c100p2_8").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 103 and renewal.refunded_minor == 1027
    assert ledger.balance(saas_db, u.id) == 197  # fresh 94:103 take 9, payment leg exact
    assert ref.reward_clawed == 14 and ledger.balance(saas_db, referrer.id) == 9  # claw 1 anew (10 -> 9)


def test_zero_restore_double_clamp_rehit_debits_earned_balance(client, core, saas_db, dodo):
    # #343 c99 P4: first debit clamps take 70/81, second 81:88 is a take-0 entry, rescale
    # restore is 0 yet booked lowers 88 -> 81 and the epoch bumps; the re-hit to 88 with an
    # earned balance must debit 7 (50 -> 43), and the 93 continuation stays referral-correct.
    from saas.billing import ledger
    from saas.models.billing import Payment, Referral

    _map_all(saas_db)
    u = make_user(saas_db, "dodo343c100p4@example.com")
    pay = _buy(client, saas_db, dodo, "dodo343c100p4@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_343c100p4", charge_type="new", start=t0),
                msg_id="343c100p4_1").json()["status"] == "processed"
    renewed = _renewed("sub_343c100p4", "pay_343c100p4renew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="343c100p4_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_343c100p4renew").one()
    referrer = make_user(saas_db, "ref343c100p4referrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test343c100p4",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    ledger.debit(saas_db, u.id, 230, kind="admin_adjust", idempotency_key="test343c100p4:spend", clamp=True)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343c100p4",
                                                   "payment_id": "pay_343c100p4renew", "amount": 810, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="343c100p4_3").json()["status"] == "processed"
    second = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343c100p4b",
                                                   "payment_id": "pay_343c100p4renew", "amount": 65, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, second, msg_id="343c100p4_4").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 88 and ledger.balance(saas_db, u.id) == 0  # take-70 then take-0
    assert ref.reward_clawed == 12 and ledger.balance(saas_db, referrer.id) == 8
    dodo.sessions["cks_343c100p4"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_343c100p4", sub_ext="sub_343c100p4", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_343c100p4renew"
    assert post(client, succeeded, msg_id="343c100p4_5").json()["status"] == "duplicate"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 81 and int(renewal.reverse_epoch or 0) == 1  # zero restore, still bumps
    assert ledger.balance(saas_db, u.id) == 0
    assert ref.reward_clawed == 11 and ledger.balance(saas_db, referrer.id) == 9
    ledger.grant(saas_db, u.id, 50, kind="admin_adjust", idempotency_key="test343c100p4:earn",
                 note="Simulated earn")
    saas_db.commit()
    third = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343c100p4c",
                                                  "payment_id": "pay_343c100p4renew", "amount": 76, "currency": "USD",
                                                  "is_partial": True}}
    assert post(client, third, msg_id="343c100p4_6").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 88 and ledger.balance(saas_db, u.id) == 43  # debit 7 anew (pre-fix: 81/50)
    assert ref.reward_clawed == 12 and ledger.balance(saas_db, referrer.id) == 8
    fourth = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343c100p4d",
                                                   "payment_id": "pay_343c100p4renew", "amount": 53, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, fourth, msg_id="343c100p4_7").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 93 and ledger.balance(saas_db, u.id) == 38
    assert ref.reward_clawed == 12 and ledger.balance(saas_db, referrer.id) == 8


def test_clamped_terminal_1499_chargeback_debits_shortfall(client, core, saas_db, dodo):
    # #343 c100 P2: consumed 139:150 is a take-0 entry (user spent to 0), the rescale restore
    # is 0 yet booked lowers to 139 and the epoch bumps; the chargeback must debit 11 anew
    # (20 -> 9), declared-full is delta-0, and the referrer ends void at clawed 20 / balance 0.
    from saas.billing import ledger
    from saas.models.billing import Payment, Referral, Subscription

    _map_all(saas_db)
    u = make_user(saas_db, "dodo343c100p5@example.com")
    pay = _buy(client, saas_db, dodo, "dodo343c100p5@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_343c100p5", charge_type="new", start=t0),
                msg_id="343c100p5_1").json()["status"] == "processed"
    renewed = _renewed("sub_343c100p5", "pay_343c100p5renew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="343c100p5_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_343c100p5renew").one()
    referrer = make_user(saas_db, "ref343c100p5referrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test343c100p5",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    first = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343c100p5",
                                                  "payment_id": "pay_343c100p5renew", "amount": 1390, "currency": "USD",
                                                  "is_partial": True}}
    assert post(client, first, msg_id="343c100p5_3").json()["status"] == "processed"
    ledger.debit(saas_db, u.id, 161, kind="admin_adjust", idempotency_key="test343c100p5:spend", clamp=True)
    saas_db.commit()
    second = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343c100p5b",
                                                   "payment_id": "pay_343c100p5renew", "amount": 109, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, second, msg_id="343c100p5_4").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.status == "partially_refunded" and renewal.credits_reversed == 150
    assert ledger.balance(saas_db, u.id) == 0  # 139:150 clamped take 0
    assert ref.reward_clawed == 20 and ledger.balance(saas_db, referrer.id) == 0
    dodo.sessions["cks_343c100p5"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_343c100p5", sub_ext="sub_343c100p5", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_343c100p5renew"
    assert post(client, succeeded, msg_id="343c100p5_5").json()["status"] == "duplicate"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 139 and int(renewal.reverse_epoch or 0) == 1  # zero restore, still bumps
    assert ledger.balance(saas_db, u.id) == 0
    assert ref.reward_clawed == 19 and ledger.balance(saas_db, referrer.id) == 1
    ledger.grant(saas_db, u.id, 20, kind="admin_adjust", idempotency_key="test343c100p5:earn",
                 note="Simulated earn")
    saas_db.commit()
    dispute = {"type": "dispute.opened", "data": {"payload_type": "Dispute", "dispute_id": "dsp_343c100p5",
                                                  "payment_id": "pay_343c100p5renew", "amount": "1620",
                                                  "currency": "USD", "dispute_status": "dispute_opened"}}
    assert post(client, dispute, msg_id="343c100p5_6").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.status == "disputed" and renewal.credits_reversed == 150
    assert ledger.balance(saas_db, u.id) == 9  # chargeback debits 11 anew (20 -> 9; pre-fix: stays 139/20)
    assert saas_db.get(Subscription, pay.subscription_id).status == "canceled"
    assert ref.status == "void" and ref.reward_clawed == 20
    assert ledger.balance(saas_db, referrer.id) == 0
    full = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_343c100p5full",
                                                 "payment_id": "pay_343c100p5renew", "amount": 1620, "currency": "USD",
                                                 "is_partial": False}}
    assert post(client, full, msg_id="343c100p5_7").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.status == "refunded" and renewal.credits_reversed == 150
    assert ledger.balance(saas_db, u.id) == 9  # declared-full delta-0, no movement


def test_legacy_zero_restore_terminal_chargeback_debits_anew(client, core, saas_db, dodo):
    # #344 S1 (cycle102): a row rescaled BEFORE #343 with restore 0 on BOTH legs (both users
    # spent to the floor, so the companion granted nothing) has no committed restore entries
    # for the #343 heal to key on. Its first post-fix event is a chargeback re-targeting the
    # consumed epoch-0 transition 139:150 — the debit must land anew in the healed epoch
    # (booked 150 / balance 9 after earn-20, referral clawed 20 / referrer 0), and the
    # terminal state must stay there (declared-full delta-0, earn-10 -> 19, dispute again 19).
    from saas.billing import ledger
    from saas.models.billing import CreditEntry, Payment, Referral, Subscription

    _map_all(saas_db)
    u = make_user(saas_db, "dodo344s1@example.com")
    pay = _buy(client, saas_db, dodo, "dodo344s1@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_344s1", charge_type="new", start=t0),
                msg_id="344s1_1").json()["status"] == "processed"
    renewed = _renewed("sub_344s1", "pay_344s1renew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="344s1_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_344s1renew").one()
    referrer = make_user(saas_db, "ref344s1referrer@example.com")
    ledger.grant(saas_db, referrer.id, 20, kind="referral", idempotency_key="referral:test344s1",
                 note="Referral reward")
    ref = Referral(referrer_id=referrer.id, referred_id=u.id, status="rewarded", reward_credits=20,
                   payment_id=renewal.id)
    saas_db.add(ref)
    saas_db.commit()
    first = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_344s1",
                                                  "payment_id": "pay_344s1renew", "amount": 1390, "currency": "USD",
                                                  "is_partial": True}}
    assert post(client, first, msg_id="344s1_3").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 139 and ledger.balance(saas_db, u.id) == 161
    assert ref.reward_clawed == 19 and ledger.balance(saas_db, referrer.id) == 1
    ledger.debit(saas_db, u.id, 161, kind="admin_adjust", idempotency_key="test344s1:spend", clamp=True)
    ledger.debit(saas_db, referrer.id, 1, kind="admin_adjust", idempotency_key="test344s1:refspend", clamp=True)
    saas_db.commit()
    second = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_344s1b",
                                                   "payment_id": "pay_344s1renew", "amount": 109, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, second, msg_id="344s1_4").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.status == "partially_refunded" and renewal.credits_reversed == 150
    assert renewal.refunded_minor == 1499 and ledger.balance(saas_db, u.id) == 0  # 139:150 take 0
    assert ref.reward_clawed == 20 and ledger.balance(saas_db, referrer.id) == 0  # 19:20 take 0
    # Companion rescales to the pre-fix outcome: corrected 1387, target 139, restore 0 on both legs.
    dodo.sessions["cks_344s1"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_344s1", sub_ext="sub_344s1", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_344s1renew"
    assert post(client, succeeded, msg_id="344s1_5").json()["status"] == "duplicate"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.credits_reversed == 139 and renewal.refunded_minor == 1387
    assert ledger.balance(saas_db, u.id) == 0
    assert ref.reward_clawed == 19 and ledger.balance(saas_db, referrer.id) == 0
    # Legacy-ify: the rescale committed before #343, so the epoch backfills to 0 — and with
    # zero restore on both legs there are no restore entries for the heal to find.
    renewal.reverse_epoch = 0
    saas_db.commit()
    assert saas_db.query(CreditEntry).filter(
        CreditEntry.idempotency_key.startswith(f"reverse-restore:{renewal.id}:")).count() == 0
    assert saas_db.query(CreditEntry).filter(
        CreditEntry.idempotency_key.startswith(f"reverse:referral-restore:{ref.id}:")).count() == 0
    ledger.grant(saas_db, u.id, 20, kind="admin_adjust", idempotency_key="test344s1:earn",
                 note="Simulated earn")
    saas_db.commit()
    dispute = {"type": "dispute.opened", "data": {"payload_type": "Dispute", "dispute_id": "dsp_344s1",
                                                  "payment_id": "pay_344s1renew", "amount": "1620",
                                                  "currency": "USD", "dispute_status": "dispute_opened"}}
    assert post(client, dispute, msg_id="344s1_6").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    ref = saas_db.get(Referral, ref.id)
    assert renewal.status == "disputed" and renewal.credits_reversed == 150
    assert ledger.balance(saas_db, u.id) == 9  # chargeback debits 11 anew (20 -> 9)
    assert saas_db.get(Subscription, pay.subscription_id).status == "canceled"
    assert ref.status == "void" and ref.reward_clawed == 20
    assert ledger.balance(saas_db, referrer.id) == 0
    assert saas_db.query(CreditEntry).filter_by(
        idempotency_key=f"reverse:{renewal.id}:e1:139:150").count() == 1
    assert saas_db.query(CreditEntry).filter_by(
        idempotency_key=f"reverse:referral:{ref.id}:e1:19:20").count() == 1
    full = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_344s1full",
                                                 "payment_id": "pay_344s1renew", "amount": 1620, "currency": "USD",
                                                 "is_partial": False}}
    assert post(client, full, msg_id="344s1_7").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.status == "refunded" and renewal.credits_reversed == 150
    assert ledger.balance(saas_db, u.id) == 9  # declared-full delta-0
    ledger.grant(saas_db, u.id, 10, kind="admin_adjust", idempotency_key="test344s1:earn2",
                 note="Simulated earn")
    saas_db.commit()
    assert post(client, dispute, msg_id="344s1_8").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.credits_reversed == 150 and ledger.balance(saas_db, u.id) == 19  # terminal exact


def test_legacy_zero_restore_intermediate_rehit_debits_anew(client, core, saas_db, dodo):
    # #344 S2 (cycle102): single-leg twin of S1 — no referral at all. A pre-#343 rescaled row
    # with restore 0 (first debit clamped take 70/81, second 81:88 take 0) re-hits 88 under
    # the consumed epoch-0 key; the heal must fire so 88 debits exactly once (88/43 after
    # earn-50), and the continuation to 93 stays exact (93/38).
    from saas.billing import ledger
    from saas.models.billing import CreditEntry, Payment, Referral

    _map_all(saas_db)
    u = make_user(saas_db, "dodo344s2@example.com")
    pay = _buy(client, saas_db, dodo, "dodo344s2@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_344s2", charge_type="new", start=t0),
                msg_id="344s2_1").json()["status"] == "processed"
    renewed = _renewed("sub_344s2", "pay_344s2renew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="344s2_2").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_344s2renew").one()
    assert saas_db.query(Referral).filter_by(payment_id=renewal.id).count() == 0
    ledger.debit(saas_db, u.id, 230, kind="admin_adjust", idempotency_key="test344s2:spend", clamp=True)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_344s2",
                                                    "payment_id": "pay_344s2renew", "amount": 810, "currency": "USD",
                                                    "is_partial": True}}
    assert post(client, refund, msg_id="344s2_3").json()["status"] == "processed"
    second = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_344s2b",
                                                    "payment_id": "pay_344s2renew", "amount": 65, "currency": "USD",
                                                    "is_partial": True}}
    assert post(client, second, msg_id="344s2_4").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.credits_reversed == 88 and ledger.balance(saas_db, u.id) == 0  # take-70 then take-0
    # Companion rescales to the pre-fix outcome: corrected 810, target 81, restore 0.
    dodo.sessions["cks_344s2"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_344s2", sub_ext="sub_344s2", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_344s2renew"
    assert post(client, succeeded, msg_id="344s2_5").json()["status"] == "duplicate"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.credits_reversed == 81 and renewal.refunded_minor == 810
    assert ledger.balance(saas_db, u.id) == 0
    # Legacy-ify: epoch backfills to 0 and there are no restore entries (restore was 0).
    renewal.reverse_epoch = 0
    saas_db.commit()
    assert saas_db.query(CreditEntry).filter(
        CreditEntry.idempotency_key.startswith(f"reverse-restore:{renewal.id}:")).count() == 0
    ledger.grant(saas_db, u.id, 50, kind="admin_adjust", idempotency_key="test344s2:earn",
                 note="Simulated earn")
    saas_db.commit()
    third = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_344s2c",
                                                   "payment_id": "pay_344s2renew", "amount": 76, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, third, msg_id="344s2_6").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.credits_reversed == 88 and ledger.balance(saas_db, u.id) == 43  # debit 7 anew (50 -> 43)
    assert saas_db.query(CreditEntry).filter_by(
        idempotency_key=f"reverse:{renewal.id}:e1:81:88").count() == 1
    fourth = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_344s2d",
                                                    "payment_id": "pay_344s2renew", "amount": 53, "currency": "USD",
                                                    "is_partial": True}}
    assert post(client, fourth, msg_id="344s2_7").json()["status"] == "processed"
    saas_db.expire_all()
    renewal = saas_db.get(Payment, renewal.id)
    assert renewal.credits_reversed == 93 and ledger.balance(saas_db, u.id) == 38


def test_renewed_first_partial_refund_rescale_keeps_shortfall_hold(client, core, saas_db, dodo):
    # #337 shortfall leg: with only 70 left, the 81 debit clamps (shortfall 11, billing_hold set).
    # The companion rescale targets 75 but the clamped debit took only 70, so nothing is
    # restored and the hold is NOT cleared (a genuine shortfall exists at the corrected scale).
    from saas.billing import ledger
    from saas.models.billing import Payment
    from saas.models.core import User

    _map_all(saas_db)
    u = make_user(saas_db, "dodo337short@example.com")
    pay = _buy(client, saas_db, dodo, "dodo337short@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_337s", charge_type="new", start=t0),
                msg_id="337s_1").json()["status"] == "processed"
    renewed = _renewed("sub_337s", "pay_337srenew", amount=1500, start=t0 + month, end=t0 + 2 * month)
    assert post(client, renewed, msg_id="337s_2").json()["status"] == "processed"
    ledger.debit(saas_db, u.id, 230, kind="admin_adjust", idempotency_key="test337:spend", clamp=True)
    saas_db.commit()
    refund = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_337s",
                                                   "payment_id": "pay_337srenew", "amount": 810, "currency": "USD",
                                                   "is_partial": True}}
    assert post(client, refund, msg_id="337s_3").json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0 and saas_db.get(User, u.id).billing_hold is True
    dodo.sessions["cks_337s"] = {"_body": {"metadata": {}}, "_price": 1500}
    succeeded = dodo.pay("cks_337s", sub_ext="sub_337s", charge_type="renewal", start=t0 + month, tax=120)
    succeeded["data"]["payment_id"] = "pay_337srenew"
    assert post(client, succeeded, msg_id="337s_4").json()["status"] == "duplicate"
    saas_db.expire_all()
    paid = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_337srenew").one()
    assert paid.status == "partially_refunded" and paid.credits_reversed == 75 and paid.refunded_minor == 750
    assert ledger.balance(saas_db, u.id) == 0  # clamped take (70) never exceeded the corrected target (75)
    assert saas_db.get(User, u.id).billing_hold is True


def test_plan_change_without_tax_uses_gross_and_rejects_unknown_gross(client, core, saas_db, dodo):
    from saas.billing import ledger
    from saas.models.billing import Subscription

    _map_all(saas_db)
    u = make_user(saas_db, "notaxup@example.com")
    pay = _buy(client, saas_db, dodo, "notaxup@example.com", kind="plan", slug="starter", interval="month")
    sub = saas_db.get(Subscription, pay.subscription_id)
    t0, month = time.time(), 30 * 86400
    first = dodo.pay(pay.provider_order_id, amount=1500, sub_ext="sub_nt", charge_type="new", start=t0)
    assert post(client, first, msg_id="nt1").json()["status"] == "processed"
    # zero-tax plan change: the gross 3900 is the Pro price, no tax to strip
    change = dodo.pay(pay.provider_order_id, amount=3900, tax=0, sub_ext="sub_nt", charge_type="plan_change",
                      start=t0 + month)
    change["data"]["payment_id"] = "pay_nt_change"
    change["data"].pop("tax")
    r = post(client, change, msg_id="nt2")
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)
    assert ledger.balance(saas_db, u.id) == 650
    # a tax-inclusive gross with the tax field missing cannot be matched to a catalog price: rejected, no change
    bad = dodo.pay(pay.provider_order_id, amount=4290, tax=0, sub_ext="sub_nt", charge_type="plan_change",
                   start=t0 + 2 * month)
    bad["data"]["payment_id"] = "pay_nt_bad"
    bad["data"].pop("tax")
    assert post(client, bad, msg_id="nt3").json()["status"] == "rejected"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, sub.id)
    assert (sub.plan_slug, sub.monthly_credits, sub.amount_minor) == ("pro", 500, 3900)


def test_distinct_payment_same_period_reentry_does_not_expire_again(client, core, saas_db, dodo):
    # #332: a distinct payment id for the same service period re-enters after subscription.renewed;
    # the period grant dedupes, so the rollover expire must not run again and claw credits back.
    from saas.billing import ledger
    from saas.models.billing import CreditEntry, Payment

    _map_all(saas_db)
    u = make_user(saas_db, "c39@example.com")
    pay = _buy(client, saas_db, dodo, "c39@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_c39", charge_type="new", start=t0),
                msg_id="c1").json()["status"] == "processed"
    assert post(client, _renewed("sub_c39", "pay_c39renew", start=t0 + month, end=t0 + 2 * month),
                msg_id="c2").json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 300
    dodo.sessions["cks_c39dup"] = {"_body": {"metadata": {}}, "_price": 1500}
    again = dodo.pay("cks_c39dup", sub_ext="sub_c39", charge_type="renewal", start=t0 + month, tax=150)
    assert post(client, again, msg_id="c3").json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 300
    stamp2 = int(t0 + month)
    grants = saas_db.query(CreditEntry).filter_by(idempotency_key=f"subgrant:{pay.subscription_id}:{stamp2}").all()
    assert len(grants) == 1
    expires = saas_db.query(CreditEntry).filter_by(idempotency_key=f"subexpire:{pay.subscription_id}:{stamp2}").all()
    assert expires == []
    dup = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_cks_c39dup").one()
    assert dup.status == "paid"


def test_distinct_dup_payment_refund_reverses_zero_and_keeps_subscription(client, core, saas_db, dodo):
    # #333: a distinct-id dup for an already-granted period granted nothing, so it stamps
    # credits=0; refunding it reverses nothing and must not end the subscription the real
    # payments bought (the dup row itself still records the money moved back).
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    _map_all(saas_db)
    u = make_user(saas_db, "c42money@example.com")
    pay = _buy(client, saas_db, dodo, "c42money@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_c42", charge_type="new", start=t0),
                msg_id="c42_1").json()["status"] == "processed"
    assert post(client, _renewed("sub_c42", "pay_c42renew", start=t0 + month, end=t0 + 2 * month),
                msg_id="c42_2").json()["status"] == "processed"
    dodo.sessions["cks_c42dup"] = {"_body": {"metadata": {}}, "_price": 1500}
    dup_ev = dodo.pay("cks_c42dup", sub_ext="sub_c42", charge_type="renewal", start=t0 + month, tax=150)
    assert post(client, dup_ev, msg_id="c42_3").json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 300
    dup = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_cks_c42dup").one()
    assert dup.status == "paid" and dup.credits == 0  # grant deduped: this row granted nothing

    partial = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_c42p",
                                                     "payment_id": "pay_cks_c42dup", "amount": 825, "currency": "USD",
                                                     "is_partial": True}}
    assert post(client, partial, msg_id="c42_4").json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 300  # partial refund of a grantless row debits nothing
    dup = saas_db.get(Payment, dup.id)
    assert dup.status == "partially_refunded" and dup.credits_reversed == 0

    full = {"type": "refund.succeeded", "data": {"payload_type": "Refund", "refund_id": "ref_c42f",
                                                 "payment_id": "pay_cks_c42dup", "amount": 1650, "currency": "USD",
                                                 "is_partial": False}}
    assert post(client, full, msg_id="c42_5").json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 300
    dup = saas_db.get(Payment, dup.id)
    assert dup.status == "refunded" and dup.credits == 0 and dup.credits_reversed == 0
    assert dup.refunded_minor == 1500  # the refund itself is still recorded as money moved back
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.status == "active" and saas_db.get(User, u.id).plan_slug == "starter"
    assert saas_db.get(User, u.id).billing_hold is False


def test_grantless_dup_chargeback_does_not_set_billing_hold(client, core, saas_db, dodo):
    # #334: a distinct-id dup granted nothing (credits=0), so its chargeback reverses 0 and
    # must not set billing_hold (which blocks new jobs while the sub stays active).
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription
    from saas.models.core import User

    _map_all(saas_db)
    u = make_user(saas_db, "c43money@example.com")
    pay = _buy(client, saas_db, dodo, "c43money@example.com", kind="plan", slug="starter", interval="month")
    t0, month = time.time(), 30 * 86400
    assert post(client, dodo.pay(pay.provider_order_id, sub_ext="sub_c43", charge_type="new", start=t0),
                msg_id="c43_1").json()["status"] == "processed"
    assert post(client, _renewed("sub_c43", "pay_c43renew", start=t0 + month, end=t0 + 2 * month),
                msg_id="c43_2").json()["status"] == "processed"
    dodo.sessions["cks_c43dup"] = {"_body": {"metadata": {}}, "_price": 1500}
    dup_ev = dodo.pay("cks_c43dup", sub_ext="sub_c43", charge_type="renewal", start=t0 + month, tax=150)
    assert post(client, dup_ev, msg_id="c43_3").json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 300
    dup = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_cks_c43dup").one()
    assert dup.status == "paid" and dup.credits == 0

    dispute = {"type": "dispute.opened", "data": {"payload_type": "Dispute", "dispute_id": "dsp_c43",
                                                  "payment_id": "pay_cks_c43dup", "amount": "1650",
                                                  "currency": "USD", "dispute_status": "dispute_opened"}}
    assert post(client, dispute, msg_id="c43_4").json()["status"] == "processed"
    saas_db.expire_all()
    dup = saas_db.get(Payment, dup.id)
    assert dup.status == "disputed" and dup.credits_reversed == 0
    assert ledger.balance(saas_db, u.id) == 300
    assert saas_db.get(Subscription, pay.subscription_id).status == "active"
    assert saas_db.get(User, u.id).billing_hold is False


def test_snapshot_window_renewed_without_period_end_is_money_only(client, core, saas_db, dodo):
    # #336 (c51 P1b2): in the snapshot window (last_event_at <= created < last_snapshot_at) a
    # paid event whose period end is omitted/unparseable never proves the period extends the
    # current one, so it records money only (credits=0, no period rewind, watermarks untouched).
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    _map_all(saas_db)
    u = make_user(saas_db, "c51money@example.com")
    pay = _buy(client, saas_db, dodo, "c51money@example.com", kind="plan", slug="starter", interval="month")
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    first = dodo.pay(pay.provider_order_id, sub_ext="sub_c51money", charge_type="new", start=t0)
    first["timestamp"] = _iso(base)
    assert post(client, first, msg_id="c51_1").json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 150
    cancel = _sub_event("subscription.cancelled", "sub_c51money", "active", cancel_at_next_billing_date=True)
    cancel["timestamp"] = _iso(base + 500)
    assert post(client, cancel, msg_id="c51_2").json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert sub.cancel_at_period_end is True
    before = (sub.current_period_start, sub.current_period_end, sub.last_event_at, sub.last_snapshot_at)
    rewind = _renewed("sub_c51money", "pay_c51rewind", start=t0 - month, end=t0)
    del rewind["data"]["next_billing_date"]
    rewind["timestamp"] = _iso(base + 100)
    assert post(client, rewind, msg_id="c51_3").json()["status"] == "processed"
    saas_db.expire_all()
    row = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_c51rewind").one()
    assert row.status == "paid" and row.credits == 0
    assert ledger.balance(saas_db, u.id) == 150
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert (sub.current_period_start, sub.current_period_end, sub.last_event_at, sub.last_snapshot_at) == before
    assert sub.cancel_at_period_end is True


def test_fresh_renewed_without_period_end_still_grants(client, core, saas_db, dodo):
    # #336 guard: a FRESH event (above both watermarks) with no period end keeps the trusted
    # synthesis path (service.py:649) -- the money-only rule above is snapshot-window only.
    from saas.billing import ledger
    from saas.models.billing import Payment, Subscription

    _map_all(saas_db)
    u = make_user(saas_db, "c51fresh@example.com")
    pay = _buy(client, saas_db, dodo, "c51fresh@example.com", kind="plan", slug="starter", interval="month")
    t0, month, base = time.time(), 30 * 86400, int(time.time())
    first = dodo.pay(pay.provider_order_id, sub_ext="sub_c51fresh", charge_type="new", start=t0)
    first["timestamp"] = _iso(base)
    assert post(client, first, msg_id="c51f_1").json()["status"] == "processed"
    renewed = _renewed("sub_c51fresh", "pay_c51fresh2", start=t0 + month, end=t0 + 2 * month)
    del renewed["data"]["next_billing_date"]
    renewed["timestamp"] = _iso(base + 100)
    assert post(client, renewed, msg_id="c51f_2").json()["status"] == "processed"
    saas_db.expire_all()
    row = saas_db.query(Payment).filter_by(provider="dodo", provider_payment_id="pay_c51fresh2").one()
    assert row.status == "paid" and row.credits == 150
    assert ledger.balance(saas_db, u.id) == 300
    sub = saas_db.get(Subscription, pay.subscription_id)
    assert abs(sub.current_period_end.timestamp() - int(t0 + 2 * month)) < 3 * 86400  # synthesized calendar month


def test_non_ascii_signature_header_is_rejected_not_500(client, core, dodo):
    r = client.post("/webhooks/dodo", content=b"{}", headers={
        b"webhook-id": b"msg_nonascii", b"webhook-timestamp": str(int(time.time())).encode(),
        b"webhook-signature": b"v1,\xe9\xe9"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_signature"
