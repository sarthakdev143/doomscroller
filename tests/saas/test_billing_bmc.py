"""Buy Me a Coffee: signature, stable-id idempotency (event_id is per delivery), email matching with
pending claims, catalog mapping (levels/extras/amounts), memberships over periods, refunds, test events."""
from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import time

import pytest

from core_fixtures import PASSWORD, core, csrf, form_fields, login, make_user, outbox_link  # noqa: F401

SECRET = "bmc_signing_secret"
_delivery = itertools.count(100)


@pytest.fixture()
def bmc(core, monkeypatch, saas_db):
    from saas.models.billing import Price

    monkeypatch.setattr(core, "bmc_webhook_secret", SECRET)
    monkeypatch.setattr(core, "bmc_page_url", "https://buymeacoffee.com/clipper")
    monkeypatch.setattr(core, "payment_provider_default", "bmc")  # one BMC page takes every currency here
    starter = saas_db.query(Price).filter_by(item_kind="plan", item_slug="starter", interval="month",
                                             currency="USD", tier="default").one()
    starter.provider_refs = {"bmc_level_id": 501, "bmc_url": "https://buymeacoffee.com/clipper/membership"}
    pack = saas_db.query(Price).filter_by(item_kind="pack", item_slug="pack-300", currency="USD", tier="default").one()
    pack.provider_refs = {"bmc_extra_id": 77}
    saas_db.commit()


def send(client, etype, data, *, secret=SECRET, live=True, created=None, event_id=None):
    body = json.dumps({"event_id": event_id or next(_delivery), "type": etype, "live_mode": live,
                       "created": int(time.time()) if created is None else created, "attempt": 1,
                       "data": data}).encode()
    sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/webhooks/bmc", content=body,
                       headers={"x-signature-sha256": sig, "Content-Type": "application/json"})


def extra(pay_id, email, *, amount=35.0, extra_id=77, qty=1):
    return {"id": pay_id, "object": "payment", "transaction_id": f"pi_{pay_id}", "status": "succeeded",
            "refunded": "false", "amount": amount, "currency": "USD", "supporter_email": email,
            "support_type": "Extra", "extras": [{"id": extra_id, "object": "extra", "title": "300 minutes",
                                                 "amount": amount, "quantity": qty, "currency": "USD"}]}


def membership(mem_id, email, *, start, level=501, amount=15.0, status="active", cancel_at_end="false"):
    return {"id": mem_id, "object": "membership", "psp_id": f"sub_{mem_id}", "duration_type": "month",
            "status": status, "canceled": "false", "cancel_at_period_end": cancel_at_end, "paused": "false",
            "supporter_email": email, "membership_level_id": level, "membership_level_name": "Starter",
            "amount": amount, "currency": "USD", "current_period_start": int(start),
            "current_period_end": int(start + 30 * 86400)}


def test_signature_and_configuration(client, core, saas_db, bmc, monkeypatch):
    make_user(saas_db, "sig@example.com")
    assert send(client, "extra_purchase.created", extra(1, "sig@example.com"), secret="wrong").status_code == 400
    r = client.post("/webhooks/bmc", content=b"{}", headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    monkeypatch.setattr(core, "bmc_webhook_secret", "")
    assert send(client, "extra_purchase.created", extra(1, "sig@example.com")).status_code == 503


def test_extra_purchase_credits_once_across_redeliveries(client, core, saas_db, bmc):
    from saas.billing import ledger

    u = make_user(saas_db, "buyer@example.com")
    r = send(client, "extra_purchase.created", extra(9001, "Buyer@Example.com"))
    assert r.json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 300
    # BMC's event_id is per delivery attempt, so a retry arrives with a new one: still credited once.
    assert send(client, "extra_purchase.created", extra(9001, "buyer@example.com")).json()["duplicate"] is True
    assert ledger.balance(saas_db, u.id) == 300


def test_support_payment_matches_pack_by_exact_amount(client, core, saas_db, bmc):
    from saas.billing import ledger

    u = make_user(saas_db, "coffee@example.com")
    data = {"id": 42, "status": "succeeded", "refunded": "false", "amount": 9.0, "currency": "USD",
            "supporter_email": "coffee@example.com", "support_type": "Supporter", "coffee_count": 3, "coffee_price": 3.0}
    assert send(client, "donation.created", data).json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 60  # $9 is the 60-minute pack
    odd = {**data, "id": 43, "amount": 7.0}
    assert send(client, "donation.created", odd).json()["status"] == "deferred"  # no pack costs $7
    assert ledger.balance(saas_db, u.id) == 60


def test_underpayment_is_rejected(client, core, saas_db, bmc):
    from saas.billing import ledger

    u = make_user(saas_db, "cheap@example.com")
    r = send(client, "extra_purchase.created", extra(55, "cheap@example.com", amount=1.0))
    assert r.json()["status"] == "rejected"
    assert ledger.balance(saas_db, u.id) == 0


def test_purchase_before_signup_is_claimed_on_verification(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import PendingClaim
    from saas.models.core import User

    assert send(client, "extra_purchase.created", extra(7, "later@example.com")).json()["status"] == "deferred"
    claim = saas_db.query(PendingClaim).one()
    assert claim.status == "pending" and claim.email == "later@example.com"
    client.post("/auth/signup", json={"email": "later@example.com", "password": PASSWORD, **form_fields()})
    u = saas_db.query(User).filter_by(email="later@example.com").one()
    assert ledger.balance(saas_db, u.id) == 0  # unverified: a squatter can't catch someone's purchase
    client.post(f"/auth/verify/{outbox_link('/auth/verify/')}", follow_redirects=False)
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 300
    assert saas_db.query(PendingClaim).one().status == "claimed"


def test_multi_extra_purchase_credits_every_extra(client, core, saas_db, bmc):
    """Regression (universe-03 F1): a purchase with two extras charged for both packs but
    map_one_off returned only the first, so the buyer silently lost the second pack's credits."""
    from saas.billing import ledger
    from saas.models.billing import Price

    small = saas_db.query(Price).filter_by(item_kind="pack", item_slug="pack-60", currency="USD", tier="default").one()
    small.provider_refs = {"bmc_extra_id": 61}
    saas_db.commit()
    u = make_user(saas_db, "multi@example.com")
    data = extra(9100, "multi@example.com", amount=44.0)
    data["extras"] = [{"id": 61, "object": "extra", "title": "60 minutes", "amount": 9.0,
                       "quantity": 1, "currency": "USD"},
                      {"id": 77, "object": "extra", "title": "300 minutes", "amount": 35.0,
                       "quantity": 1, "currency": "USD"}]
    r = send(client, "extra_purchase.created", data)
    assert r.json()["status"] == "processed", r.text
    assert ledger.balance(saas_db, u.id) == 360  # 60 + 300, both extras


@pytest.mark.parametrize("qty", ["abc", "2.5", 2.5, True, 0, -3])
def test_malformed_quantity_defers_auditably_without_crashing(client, core, saas_db, bmc, qty):
    """Issue #29: a junk quantity on a mapped extra must not raise (500 -> retried forever). It is a
    definitive deferred outcome with a reason, acked once, and credits nothing."""
    from saas.billing import ledger
    from saas.models.billing import PendingClaim, WebhookEvent

    u = make_user(saas_db, "badqty@example.com")
    data = extra(9200, "badqty@example.com")
    data["extras"][0]["quantity"] = qty
    r = send(client, "extra_purchase.created", data)
    assert r.status_code == 200 and r.json()["status"] == "deferred", r.text
    assert ledger.balance(saas_db, u.id) == 0
    claim = saas_db.query(PendingClaim).one()
    assert claim.reason == "invalid_quantity" and claim.status == "unmatched"
    assert saas_db.query(WebhookEvent).filter_by(provider="bmc").one().status == "deferred"
    # BMC retry (new event_id, same payment id) is a duplicate: no second claim, still no credit.
    retry = extra(9200, "badqty@example.com")
    retry["extras"][0]["quantity"] = qty
    assert send(client, "extra_purchase.created", retry).json().get("duplicate") is True
    assert saas_db.query(PendingClaim).count() == 1 and ledger.balance(saas_db, u.id) == 0


@pytest.mark.parametrize("qty", [2, 2.0, "2"])
def test_numeric_quantity_is_accepted(client, core, saas_db, bmc, qty):
    from saas.billing import ledger

    u = make_user(saas_db, "numqty@example.com")
    data = extra(9201, "numqty@example.com", amount=70.0)
    data["extras"][0]["quantity"] = qty
    assert send(client, "extra_purchase.created", data).json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 600


def test_duplicate_extra_lines_add_up_quantities(client, core, saas_db, bmc):
    """Issue #30: two lines for the same extra id are quantity 2, not one silently dropped line."""
    from saas.billing import ledger

    u = make_user(saas_db, "dupextra@example.com")
    data = extra(9103, "dupextra@example.com", amount=70.0)
    data["extras"] = [{"id": 77, "object": "extra", "amount": 35.0, "quantity": 1, "currency": "USD"},
                      {"id": 77, "object": "extra", "amount": 35.0, "quantity": 1, "currency": "USD"}]
    r = send(client, "extra_purchase.created", data)
    assert r.json()["status"] == "processed", r.text
    assert ledger.balance(saas_db, u.id) == 600


def test_unmapped_extra_line_defers_instead_of_silently_dropping(client, core, saas_db, bmc):
    """Issue #30: paid $44 for a mapped $35 pack plus an unmapped extra must not process as if the
    unmapped line bought nothing."""
    from saas.billing import ledger
    from saas.models.billing import PendingClaim

    u = make_user(saas_db, "unmapped@example.com")
    data = extra(9104, "unmapped@example.com", amount=44.0)
    data["extras"].append({"id": 99999, "object": "extra", "amount": 35.0, "quantity": 1, "currency": "USD"})
    r = send(client, "extra_purchase.created", data)
    assert r.json()["status"] == "deferred", r.text
    assert ledger.balance(saas_db, u.id) == 0
    claim = saas_db.query(PendingClaim).one()
    assert claim.reason == "unmapped_extra" and claim.status == "unmatched"


def test_unknown_extra_id_does_not_fall_back_to_exact_amount(client, core, saas_db, bmc):
    """A purchase whose only extra id is unknown must not be guessed by amount match."""
    from saas.billing import ledger
    from saas.models.billing import PendingClaim

    u = make_user(saas_db, "unknownonly@example.com")
    data = extra(9105, "unknownonly@example.com", amount=35.0)
    data["extras"] = [{"id": 99999, "object": "extra", "amount": 35.0, "quantity": 1, "currency": "USD"}]
    r = send(client, "extra_purchase.created", data)
    assert r.json()["status"] == "deferred", r.text
    assert ledger.balance(saas_db, u.id) == 0
    assert saas_db.query(PendingClaim).one().reason == "unmapped_extra"


def test_deferred_purchase_claims_for_a_gmail_alias_account(client, core, saas_db, bmc):
    """Regression (universe-03 F2): a purchase deferred under J.Doe@Gmail.com was never claimed by
    the jdoe@gmail.com account, because claim_pending matched the stored email verbatim. Gmail
    dots/+tags are the same inbox everywhere else (canonical_email)."""
    from saas.billing import ledger
    from saas.models.billing import PendingClaim
    from saas.models.core import User

    assert send(client, "extra_purchase.created", extra(9101, "J.Doe@Gmail.com")).json()["status"] == "deferred"
    assert saas_db.query(PendingClaim).one().status == "pending"
    client.post("/auth/signup", json={"email": "jdoe@gmail.com", "password": PASSWORD, **form_fields()})
    u = saas_db.query(User).filter_by(email="jdoe@gmail.com").one()
    client.post(f"/auth/verify/{outbox_link('/auth/verify/')}", follow_redirects=False)
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 300
    assert saas_db.query(PendingClaim).one().status == "claimed"


def test_membership_periods_renewals_and_cancellation(client, core, saas_db, bmc):
    from saas.billing import ledger, service
    from saas.common import utcnow
    from saas.models.billing import Subscription
    from saas.models.core import User

    u = make_user(saas_db, "member@example.com")
    t0 = time.time() - 3600
    month = 30 * 86400
    assert send(client, "membership.started", membership(300, "member@example.com", start=t0)).json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 150 and saas_db.get(User, u.id).plan_slug == "starter"
    # Same period seen again (an update that changed nothing billable): no second grant.
    r = send(client, "membership.updated", membership(300, "member@example.com", start=t0, cancel_at_end="true"))
    assert r.json()["status"] == "duplicate"
    assert ledger.balance(saas_db, u.id) == 150
    # A new current_period_start is the renewal signal.
    send(client, "membership.updated", membership(300, "member@example.com", start=t0 + month))
    assert ledger.balance(saas_db, u.id) == 300
    bad = send(client, "membership.updated", membership(300, "member@example.com", start=t0 + 2 * month, amount=1.0))
    assert bad.json()["status"] == "rejected"
    r = send(client, "membership.cancelled", membership(300, "member@example.com", start=t0 + month,
                                                         status="canceled", cancel_at_end="true"))
    assert r.json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).one()
    assert sub.cancel_at_period_end is True and saas_db.get(User, u.id).plan_slug == "starter"  # paid-up period
    from datetime import timedelta

    service.expire_ended_subscriptions(saas_db, utcnow() + timedelta(days=61))
    saas_db.commit()
    saas_db.expire_all()
    assert saas_db.get(User, u.id).plan_slug == "free"


def test_subscription_view_carries_the_bmc_portal_across_reloads(client, core, saas_db, bmc):
    """#191 review: GET /api/billing/subscription keeps portal_url/message so a reload still shows the BMC portal."""
    from saas.billing import routes as billing_routes

    make_user(saas_db, "portal@example.com")
    assert send(client, "membership.started", membership(320, "portal@example.com", start=time.time() - 3600)
                ).json()["status"] == "processed"
    h = login(client, "portal@example.com")
    view = client.get("/api/billing/subscription").json()
    assert view["portal_url"] == "https://buymeacoffee.com/clipper"
    assert view["message"] == billing_routes.BMC_PORTAL_MESSAGE
    r = client.post("/api/billing/subscription/cancel", headers=h)
    assert r.status_code == 200 and r.json()["portal_url"] == view["portal_url"]
    assert r.json()["message"] == view["message"]
    saas_db.expire_all()
    after = client.get("/api/billing/subscription").json()
    # #212: cancelling a BMC membership is never flagged locally; BMC keeps billing until cancelled there
    assert after["subscription"]["status"] == "active"
    assert after["subscription"]["cancel_at_period_end"] is False
    assert after["portal_url"] == view["portal_url"] and after["message"] == view["message"]
    # a non-BMC subscription gets no portal fields
    from saas.billing import service
    from saas.models.billing import Subscription
    from saas.models.core import User

    u = saas_db.query(User).filter_by(email="portal@example.com").one()
    saas_db.add(Subscription(user_id=u.id, plan_slug="starter", interval="month", status="active", provider="dev",
                             currency="USD", amount_minor=1500, monthly_credits=150))
    saas_db.query(Subscription).filter_by(provider="bmc").update({"status": "canceled"})
    saas_db.commit()
    other = client.get("/api/billing/subscription").json()
    assert other["portal_url"] is None and other["message"] is None
    assert service.public_subscription(None) is None


def test_subscription_view_portal_copy_follows_the_bmc_membership_state(client, core, saas_db, bmc):
    """#243: past_due and already-cancelled BMC memberships never get the "Cancel ... to stop future billing" copy."""
    from saas.billing import routes as billing_routes

    t0 = time.time() - 3600
    now = int(time.time())
    # past_due (paused at BMC): the portal message points at updating the payment, not cancelling
    make_user(saas_db, "paused-portal@example.com")
    assert send(client, "membership.started", membership(340, "paused-portal@example.com", start=t0),
                created=now - 10).json()["status"] == "processed"
    assert send(client, "membership.paused", membership(340, "paused-portal@example.com", start=t0, status="paused"),
                created=now).json()["status"] == "processed"
    h = login(client, "paused-portal@example.com")
    view = client.get("/api/billing/subscription").json()
    assert view["subscription"]["status"] == "past_due" and view["subscription"]["grace_ends_at"]
    assert view["portal_url"] == "https://buymeacoffee.com/clipper"
    assert view["message"] == billing_routes.BMC_PORTAL_PAST_DUE_MESSAGE
    assert "Update your payment at Buy Me a Coffee" in view["message"]
    r = client.post("/api/billing/subscription/cancel", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["portal_url"] == view["portal_url"] and body["message"] == view["message"]
    assert body["subscription"]["status"] == "past_due"  # #212: BMC cancel is still a no-op locally
    saas_db.expire_all()

    # already cancelled at BMC (cancel_at_period_end): the copy says so, never "Cancel ... to stop future billing"
    make_user(saas_db, "ended-portal@example.com")
    assert send(client, "membership.started", membership(341, "ended-portal@example.com", start=t0),
                created=now - 10).json()["status"] == "processed"
    cancelled = membership(341, "ended-portal@example.com", start=t0, status="canceled", cancel_at_end="true")
    assert send(client, "membership.cancelled", cancelled, created=now).json()["status"] == "processed"
    h2 = login(client, "ended-portal@example.com")
    view2 = client.get("/api/billing/subscription").json()
    assert view2["subscription"]["status"] == "active" and view2["subscription"]["cancel_at_period_end"] is True
    assert view2["portal_url"] == "https://buymeacoffee.com/clipper"
    assert view2["message"] == billing_routes.BMC_PORTAL_CANCELLED_MESSAGE
    assert "already cancelled" in view2["message"]
    r2 = client.post("/api/billing/subscription/cancel", headers=h2)
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["portal_url"] == view2["portal_url"] and body2["message"] == view2["message"]
    assert body2["subscription"]["cancel_at_period_end"] is True and body2["subscription"]["status"] == "active"


def test_bmc_paused_then_cancelled_at_period_end_gets_the_ending_copy(client, core, saas_db, bmc):
    """#245: started -> paused (past_due) -> cancelled with cancel_at_end=true is reachable; the membership
    ends at period end regardless, so the ending copy wins over update-payment in both GET and POST."""
    from datetime import timedelta

    from saas.billing import routes as billing_routes, service
    from saas.common import utcnow
    from saas.models.billing import Subscription
    from saas.models.core import User

    t0 = time.time() - 3600
    now = int(time.time())
    u = make_user(saas_db, "paused-ended@example.com")
    assert send(client, "membership.started", membership(342, "paused-ended@example.com", start=t0),
                created=now - 10).json()["status"] == "processed"
    assert send(client, "membership.paused",
                membership(342, "paused-ended@example.com", start=t0, status="paused"),
                created=now - 5).json()["status"] == "processed"
    cancelled = membership(342, "paused-ended@example.com", start=t0, status="canceled", cancel_at_end="true")
    assert send(client, "membership.cancelled", cancelled, created=now).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).filter_by(provider="bmc").one()
    assert sub.status == "past_due" and sub.cancel_at_period_end is True
    h = login(client, "paused-ended@example.com")
    view = client.get("/api/billing/subscription").json()
    assert view["subscription"]["status"] == "past_due"
    assert view["subscription"]["cancel_at_period_end"] is True
    assert view["subscription"]["grace_ends_at"] == view["subscription"]["current_period_end"]
    assert view["portal_url"] == "https://buymeacoffee.com/clipper"
    assert view["message"] == billing_routes.BMC_PORTAL_CANCELLED_MESSAGE
    assert "already cancelled" in view["message"] and "Update your payment" not in view["message"]
    r = client.post("/api/billing/subscription/cancel", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["portal_url"] == view["portal_url"]
    assert body["message"] == billing_routes.BMC_PORTAL_CANCELLED_MESSAGE
    assert body["subscription"]["status"] == "past_due"
    assert body["subscription"]["cancel_at_period_end"] is True
    # already cancelled: the period-end sweep ends it at period end, not after the past_due grace
    assert service.expire_ended_subscriptions(saas_db, utcnow() + timedelta(days=31)) == 1
    saas_db.commit()
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "canceled"
    assert saas_db.get(User, u.id).plan_slug == "free"


def test_active_bmc_cancel_click_never_traps_the_next_renewal(client, core, saas_db, bmc):
    """#212: the cancel endpoint gives portal guidance only; it must not flag the BMC sub, so the period-end
    sweep never ends a membership BMC is still billing and the next paid renewal still fulfils."""
    from datetime import timedelta

    from saas.billing import ledger, service
    from saas.common import utcnow
    from saas.models.billing import Subscription
    from saas.models.core import User

    u = make_user(saas_db, "bmc-trap@example.com")
    t0, month = time.time() - 3600, 30 * 86400
    assert send(client, "membership.started", membership(330, "bmc-trap@example.com", start=t0)
                ).json()["status"] == "processed"
    h = login(client, "bmc-trap@example.com")
    r = client.post("/api/billing/subscription/cancel", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["portal_url"] == "https://buymeacoffee.com/clipper"
    assert body["message"] == "Cancel your Buy Me a Coffee membership in the portal to stop future billing."
    assert body["subscription"]["status"] == "active" and body["subscription"]["cancel_at_period_end"] is False
    saas_db.expire_all()
    sub = saas_db.query(Subscription).filter_by(provider="bmc").one()
    assert sub.status == "active" and sub.cancel_at_period_end is False and sub.canceled_at is None
    # the sweep at period end does not end a membership BMC is still billing
    assert service.expire_ended_subscriptions(saas_db, utcnow() + timedelta(days=32)) == 0
    saas_db.commit()
    saas_db.expire_all()
    assert saas_db.get(User, u.id).plan_slug == "starter"
    # BMC's next paid period still fulfils after the cancel click
    r = send(client, "membership.updated", membership(330, "bmc-trap@example.com", start=t0 + month))
    assert r.json()["status"] == "processed", r.text
    saas_db.expire_all()
    assert saas_db.get(User, u.id).plan_slug == "starter"
    assert ledger.balance(saas_db, u.id) == 300


def test_refund_reverses_credits(client, core, saas_db, bmc):
    from saas.billing import ledger

    u = make_user(saas_db, "refund-bmc@example.com")
    send(client, "extra_purchase.created", extra(808, "refund-bmc@example.com"))
    assert ledger.balance(saas_db, u.id) == 300
    data = {**extra(808, "refund-bmc@example.com"), "status": "refunded", "refunded": "true"}
    assert send(client, "extra_purchase.refunded", data).json()["status"] == "processed"
    assert ledger.balance(saas_db, u.id) == 0


def test_test_events_and_stale_events_are_ignored(client, core, saas_db, bmc, monkeypatch):
    from saas.billing import ledger

    u = make_user(saas_db, "test-evt@example.com")
    r = send(client, "extra_purchase.created", extra(1, "test-evt@example.com"), live=False, event_id=1)
    assert r.json()["status"] == "ignored"
    old = int(time.time()) - (core.bmc_max_event_age_hours + 1) * 3600
    assert send(client, "extra_purchase.created", extra(2, "test-evt@example.com"), created=old).json()["status"] == "ignored"
    assert ledger.balance(saas_db, u.id) == 0
    monkeypatch.setattr(core, "bmc_accept_test_events", True)
    assert send(client, "extra_purchase.created", extra(3, "test-evt@example.com"), live=False).json()["status"] == "processed"


def test_checkout_redirects_to_bmc_and_webhook_fills_that_order(client, core, saas_db, bmc):
    from saas.models.billing import Payment

    make_user(saas_db, "flow@example.com")
    h = login(client, "flow@example.com")
    out = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "starter"}, headers=h).json()
    assert out["provider"] == "bmc" and out["redirect_url"] == "https://buymeacoffee.com/clipper/membership"
    out2 = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-300"}, headers=h).json()
    assert out2["redirect_url"] == "https://buymeacoffee.com/clipper"
    send(client, "extra_purchase.created", extra(1234, "flow@example.com"))
    p = saas_db.get(Payment, out2["payment_id"])
    saas_db.refresh(p)
    assert p.status == "paid" and p.provider_order_id == "pay:1234"
    r = client.post("/api/billing/subscription/cancel", headers=csrf(client))
    assert r.status_code == 404  # the membership hasn't started yet


def test_bmc_page_in_usd_for_a_rupee_catalog(client, core, saas_db, bmc):
    """BMC accounts default to USD; the item records what BMC really charges and payments are checked against it."""
    from saas.billing import ledger
    from saas.models.billing import Price

    pack = saas_db.query(Price).filter_by(item_kind="pack", item_slug="pack-300", currency="USD", tier="default").one()
    pack.currency, pack.amount_minor = "INR", 34900  # the catalog sells it for ₹349 ...
    pack.provider_refs = {"bmc_extra_id": 77, "bmc_amount_minor": 399, "bmc_currency": "USD"}  # ... BMC asks $3.99
    saas_db.commit()
    u = make_user(saas_db, "usd@example.com")
    assert send(client, "extra_purchase.created", extra(4001, "usd@example.com", amount=3.99)).json()["status"] == \
        "processed"
    assert ledger.balance(saas_db, u.id) == 300
    under = send(client, "extra_purchase.created", extra(4002, "usd@example.com", amount=1.0))
    assert under.json()["status"] == "rejected" and ledger.balance(saas_db, u.id) == 300
    rupees = send(client, "extra_purchase.created", extra(4003, "usd@example.com", amount=349.0) | {"currency": "INR"})
    assert rupees.json()["status"] == "rejected"  # not what the BMC page charges


def test_checkout_formats_amount_in_the_currency_bmc_actually_charges(client, core, saas_db, bmc):
    from saas.models.billing import Payment, Price

    pack = saas_db.query(Price).filter_by(item_kind="pack", item_slug="pack-300", currency="USD", tier="default").one()
    pack.currency, pack.amount_minor = "INR", 34900
    pack.provider_refs = {"bmc_extra_id": 77, "bmc_amount_minor": 399, "bmc_currency": "USD"}  # BMC asks $3.99
    saas_db.commit()
    make_user(saas_db, "fmt@example.com")
    h = login(client, "fmt@example.com")
    r = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-300"}, headers=h)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["amount"] == "$3.99"
    p = saas_db.get(Payment, out["payment_id"])
    assert (p.currency, p.amount_minor) == ("USD", 399)


def test_bmc_charges_one_price_everywhere(client, core, saas_db, bmc, monkeypatch):
    """BMC's page has one fixed price, so regional/PPP tiers and percent codes must not be offered."""
    from saas.billing import ledger
    from saas.models.billing import Payment, PromoCode

    monkeypatch.setattr(core, "trust_proxy", "cloudflare")
    india = client.get("/api/billing/catalog?country=IN").json()
    assert india["currency"] == "USD" and india["provider"] == "bmc" and india["promo_codes_at_checkout"] is False
    make_user(saas_db, "ppp@example.com")
    h = login(client, "ppp@example.com")
    out = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-60"},
                      headers={**h, "CF-IPCountry": "PK"}).json()
    p = saas_db.get(Payment, out["payment_id"])
    assert (p.currency, p.tier, p.amount_minor) == ("USD", "default", 900)
    saas_db.add(PromoCode(code="HALFOFF", kind="percent_off", percent_off=50, applies_to="pack"))
    saas_db.commit()
    r = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-60", "promo": "HALFOFF"}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "promo_not_applicable"
    # A $5 support must not match the cheaper PPP price of the 60-minute pack.
    u = make_user(saas_db, "five@example.com")
    data = {"id": 5005, "status": "succeeded", "refunded": "false", "amount": 5.0, "currency": "USD",
            "supporter_email": "five@example.com"}
    assert send(client, "donation.created", data).json()["status"] == "deferred"
    assert ledger.balance(saas_db, u.id) == 0


# ---- issue fixes: #97, #100, #103 --------------------------------------------------------------------

def test_partial_bmc_refund_reverses_proportionally(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment

    u = make_user(saas_db, "bmc-partial@example.com")
    send(client, "extra_purchase.created", extra(818, "bmc-partial@example.com"))  # 300 credits for $35
    assert ledger.balance(saas_db, u.id) == 300
    r = send(client, "extra_purchase.refunded", {"id": 818, "amount": 5.0, "currency": "USD"})
    assert r.json()["status"] == "processed"
    saas_db.expire_all()
    pay = saas_db.query(Payment).filter_by(provider="bmc", provider_order_id="pay:818").one()
    assert pay.credits_reversed == 43  # half-up of 300 * 500 / 3500
    assert ledger.balance(saas_db, u.id) == 257
    assert pay.status == "partially_refunded"


def test_bmc_repeated_partial_refunds_with_a_new_amount_are_processed(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Payment

    u = make_user(saas_db, "bmc-repeat@example.com")
    send(client, "extra_purchase.created", extra(820, "bmc-repeat@example.com"))
    assert send(client, "extra_purchase.refunded", {"id": 820, "amount": 5.0, "currency": "USD"}).json()["status"] \
        == "processed"
    assert send(client, "extra_purchase.refunded", {"id": 820, "amount": 10.0, "currency": "USD"}).json()["status"] \
        == "processed"
    saas_db.expire_all()
    pay = saas_db.query(Payment).filter_by(provider="bmc", provider_order_id="pay:820").one()
    assert pay.credits_reversed == 86 and pay.status == "partially_refunded"
    assert ledger.balance(saas_db, u.id) == 214
    assert send(client, "extra_purchase.refunded", {"id": 820, "amount": 35.0, "currency": "USD"}).json()["status"] \
        == "processed"
    saas_db.expire_all()
    pay = saas_db.get(Payment, pay.id)
    assert pay.credits_reversed == 300 and pay.status == "refunded" and ledger.balance(saas_db, u.id) == 0


@pytest.mark.parametrize("amount", ["missing", None, "abc", -5.0])
def test_bmc_refund_without_a_readable_amount_falls_back_to_full_and_logs(client, core, saas_db, bmc, amount):
    from saas.billing import ledger
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "bmc-norefund@example.com")
    send(client, "extra_purchase.created", extra(819, "bmc-norefund@example.com"))
    data = {"id": 819}
    if amount != "missing":
        data["amount"] = amount
    assert send(client, "extra_purchase.refunded", data).json()["status"] == "processed"
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 0
    ev = saas_db.query(SecurityEvent).filter_by(kind="refund_amount_unreadable").one()
    assert ev.detail["provider"] == "bmc" and ev.detail["payment"]


def test_bmc_terminal_membership_ignores_late_pause_and_period(client, core, saas_db, bmc):
    from saas.billing import ledger
    from saas.models.billing import Subscription
    from saas.models.core import User

    u = make_user(saas_db, "bmcended@example.com")
    t0, month = time.time() - 3600, 30 * 86400
    assert send(client, "membership.started", membership(310, "bmcended@example.com", start=t0)).json()["status"] \
        == "processed"
    cancelled = membership(310, "bmcended@example.com", start=t0, status="canceled", cancel_at_end="false")
    assert send(client, "membership.cancelled", cancelled).json()["status"] == "processed"
    saas_db.expire_all()
    sub = saas_db.query(Subscription).one()
    assert sub.status == "canceled" and saas_db.get(User, u.id).plan_slug == "free"
    paused = membership(310, "bmcended@example.com", start=t0, status="paused")
    assert send(client, "membership.paused", paused).json()["status"] == "ignored"
    later = membership(310, "bmcended@example.com", start=t0 + month)
    assert send(client, "membership.updated", later).json()["status"] == "rejected"
    saas_db.expire_all()
    assert saas_db.get(Subscription, sub.id).status == "canceled"
    assert saas_db.get(User, u.id).plan_slug == "free" and ledger.balance(saas_db, u.id) == 150


def test_non_ascii_signature_header_is_rejected_not_500(client, core, bmc):
    r = client.post("/webhooks/bmc", content=b"{}", headers={b"x-signature-sha256": b"\xe9\xe9"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_signature"
