"""The pricing page says what billing does, and the live site publishes real prices (2026-11-30).

Before: the exported /pricing said "Prices are announced at launch" while the home page quoted ₹0.30 a minute, and it
said more Shorts "cost nothing extra" while billing charges max(ceil(source minutes), 3 x ceil(finished minutes)).
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_the_site_deploy_publishes_prices_in_rupees():
    script = (ROOT / "scripts" / "deploy_site.ps1").read_text(encoding="utf-8")
    assert re.search(r'\$env:SAAS_DEFAULT_CURRENCY\s*=\s*"INR"', script)


def test_the_seed_catalog_renders_real_rupee_prices(monkeypatch):
    from saas.config import settings
    from saas.web import routes

    monkeypatch.setattr(settings, "default_currency", "INR")
    pricing = routes.normalise_catalog(json.loads(routes.SEED_CATALOG.read_text(encoding="utf-8")))
    assert pricing and pricing["packs"], "the exported /pricing must show prices, not 'announced at launch'"
    assert all("₹" in pack["price_label"] for pack in pricing["packs"])


def test_the_pricing_page_states_the_charge_rule_billing_applies(client):
    from saas.config import settings

    html = client.get("/pricing").text
    assert "costs nothing extra" not in html and "does not change the price" not in html
    assert "three times" in html and settings.finished_minute_multiplier == 3
