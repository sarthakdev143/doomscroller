"""The pricing page says what billing does, and the live site publishes real prices (2026-11-30).

Before: the exported /pricing said "Prices are announced at launch" while the home page quoted ₹0.30 a minute, and it
said more Shorts "cost nothing extra" while billing charges max(ceil(source minutes), 3 x ceil(finished minutes)).
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_the_site_deploy_publishes_dollars_by_default():
    """Owner, 2026-12-04: the world pays US dollars; India gets the rupee copy (/inr/) from the edge."""
    script = (ROOT / "scripts" / "deploy_site.ps1").read_text(encoding="utf-8")
    assert re.search(r'\$env:SAAS_DEFAULT_CURRENCY\s*=\s*"USD"', script)


def test_the_seed_catalog_renders_real_prices_in_both_currencies():
    from saas.web import routes

    seed = json.loads(routes.SEED_CATALOG.read_text(encoding="utf-8"))
    for currency, symbol in (("USD", "$"), ("INR", "₹")):
        pricing = routes.normalise_catalog(seed, currency)
        assert pricing and pricing["packs"], "the exported /pricing must show prices, not 'announced at launch'"
        assert pricing["currency"] == currency and all(symbol in p["price_label"] for p in pricing["packs"])


def test_the_pricing_page_states_the_charge_rule_billing_applies(client):
    from saas.config import settings

    html = client.get("/pricing").text
    assert "costs nothing extra" not in html and "does not change the price" not in html
    assert "three times" in html and settings.finished_minute_multiplier == 3


def test_no_page_puts_a_cap_on_shorts_per_job(client):
    """The owner's decision (2026-11-30): as many Shorts as the customer wants, up to what the video holds. Plans differ
    by credits and price, never by a Shorts limit, and no page names one."""
    from saas.web import routes

    pricing = client.get("/pricing").text
    assert "As many Shorts as you want, up to what the video holds." in pricing
    landing = client.get("/").text
    for html in (pricing, landing):
        assert not re.search(r"Up to \d+ Shorts per job|1 to \d+\)|costs the same as taking one", html)
        assert "does not change the price" not in html and "costs nothing extra" not in html
    assert "as many as the video holds" in landing
    assert "max_clips" not in routes.landing_context(pricing=None, static=True)
    assert "max_clips" not in routes.pricing_context(None)
    for name in ("redesign/a.html", "redesign/b.html", "redesign/c.html", "redesign/_parts.html", "landing.html",
                 "pricing.html"):
        source = (ROOT / "saas" / "web" / "templates" / name).read_text(encoding="utf-8")
        assert "max_clips" not in source and "three clips or\n            twenty costs the same" not in source, name
