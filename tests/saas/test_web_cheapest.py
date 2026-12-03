"""The price claim (owner, 2026-12-04: the most affordable per minute worldwide, on every item). Every item on sale, in
each currency the site is priced in, costs less a minute than the best price of every tool the site charts; the home
page says "the lowest of the tools here" only while that is true, and its bars are in the visitor's currency."""
from __future__ import annotations

import pytest


@pytest.mark.parametrize("currency", ["USD", "INR"])
def test_every_item_on_sale_is_the_cheapest_minute(currency, monkeypatch):
    from saas.config import settings
    from saas.web import content

    for on_sale in (False, True):  # the Autopilot plan, whenever it goes on sale, has to hold too
        monkeypatch.setattr(settings, "autopilot_on_sale", on_sale)
        c = content.cheapest(currency)
        assert c["currency"] == currency and len(c["items"]) == 6 + on_sale
        dearer = [i["name"] for i in c["items"] if i["value"] >= c["rival_value"]]
        assert not dearer, f"{dearer} no longer cost less a minute than {c['rival']} ({c['rival_per_minute']})"
        assert c["holds"] is True


def test_the_claim_is_withdrawn_the_moment_one_item_is_dearer(monkeypatch):
    from saas.web import content

    monkeypatch.setattr(content, "PRICE_ONLY", [*content.PRICE_ONLY, ("Cheapo", "Max", 0.10, "SS1")])
    for currency in content.SITE_CURRENCIES:
        assert content.cheapest(currency)["holds"] is False


def test_rival_figures_convert_at_the_memos_rate():
    from saas.web import content

    assert content.INR_PER_USD == 92.67
    assert content.money(content.rival_value(0.74, "USD"), "USD") == "$0.0080"
    assert content.money(content.rival_value(0.74, "INR"), "INR") == "₹0.74"


@pytest.mark.parametrize("currency, symbol", [("USD", "$"), ("INR", "₹")])
def test_the_home_page_bars_and_claim_are_in_the_visitors_currency(currency, symbol, monkeypatch):
    from saas.config import settings
    from saas.web import redesign

    monkeypatch.setattr(settings, "autopilot_on_sale", False)
    ctx = redesign.e_context("Zebracut", currency)
    assert ctx["story"]["cheapest"] is True and all(b["value"].startswith(symbol) for b in ctx["bars"])
    assert all(b.get("fx") is (currency != "INR") for b in ctx["bars"][1:])  # converted figures carry no memo mark
    assert ctx["policy"].GST == ("Prices exclude GST." if currency == "INR" else "Prices exclude tax.")


@pytest.mark.parametrize("currency, said", [("USD", "under 1¢"), ("INR", "₹0.30")])
def test_the_price_in_words_is_true(currency, said, monkeypatch):
    """A dollar minute is a fraction of a cent, which reads like a typo: the words say "under 1¢", and only while every
    item on sale costs under a cent a minute; rupees keep the figure."""
    from saas.web import content

    facts = content.ours(static=True, currency=currency)
    assert facts["per_minute_said"] == said
    if currency == "USD":
        assert all(i["value"] < 0.01 for i in facts["cheapest"]["items"])
        dear = [{**i, "value": 0.012} for i in facts["cheapest"]["items"]]
        monkeypatch.setattr(content, "cheapest", lambda cur=None: {**facts["cheapest"], "items": dear})
        assert content.ours(static=True, currency="USD")["per_minute_said"] == facts["per_minute"]
