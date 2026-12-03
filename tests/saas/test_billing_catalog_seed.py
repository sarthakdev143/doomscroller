"""The product seed catalog: the owner's prices (rupees in India, US dollars everywhere else), all published, API + MCP on every paid plan, priority on
Studio; unpublished items (an admin can still hide one) are neither listed nor purchasable."""
from __future__ import annotations

import pytest

from core_fixtures import login, make_user  # noqa: F401

PRICES = {("pack", "pack-s", "once"): 9900, ("pack", "pack-m", "once"): 34900, ("pack", "pack-l", "once"): 149900,
          ("plan", "creator", "month"): 29900, ("plan", "creator", "year"): 299000,
          ("plan", "pro", "month"): 79900, ("plan", "pro", "year"): 799000,
          ("plan", "autopilot", "month"): 99900, ("plan", "autopilot", "year"): 999000,
          ("plan", "studio", "month"): 249900, ("plan", "studio", "year"): 2499000}
# Owner, 2026-12-04: the same items in US dollars for every country but India; yearly is ten months.
USD = {("pack", "pack-s", "once"): 179, ("pack", "pack-m", "once"): 699, ("pack", "pack-l", "once"): 2999,
       ("plan", "creator", "month"): 599, ("plan", "creator", "year"): 5990,
       ("plan", "pro", "month"): 1299, ("plan", "pro", "year"): 12990,
       ("plan", "autopilot", "month"): 1999, ("plan", "autopilot", "year"): 19990,
       ("plan", "studio", "month"): 3999, ("plan", "studio", "year"): 39990}
CREDITS = {"creator": 1000, "pro": 3000, "autopilot": 3000, "studio": 10000, "pack-s": 250, "pack-m": 1000,
           "pack-l": 5000}


@pytest.fixture()
def real_catalog(saas_db, monkeypatch):
    from saas.auth import compat
    from saas.billing import catalog
    from saas.config import settings
    from saas.security import limits

    monkeypatch.setattr(settings, "hibp_enabled", False)
    compat._local.reset()
    limits.reset_state()
    catalog.ensure_seeded(saas_db)
    return catalog


def test_seed_is_the_owners_price_table(saas_db, real_catalog):
    from saas.models.billing import Pack, Plan, Price, RegionTier

    prices = {(p.item_kind, p.item_slug, p.interval, p.currency): (p.amount_minor, p.tier) for p in saas_db.query(Price)}
    assert prices == {**{(*k, "INR"): (v, "default") for k, v in PRICES.items()},
                      **{(*k, "USD"): (v, "default") for k, v in USD.items()}}  # no PPP or BYOK rows
    plans = {p.slug: p for p in saas_db.query(Plan)}
    packs = {p.slug: p for p in saas_db.query(Pack)}
    assert set(plans) == {"free", "creator", "pro", "autopilot", "studio"} and set(packs) == {"pack-s", "pack-m", "pack-l"}
    for slug, credits in CREDITS.items():
        row = plans.get(slug) or packs[slug]
        assert (row.monthly_credits if slug in plans else row.credits) == credits and row.published is True
    for slug in ("creator", "pro", "autopilot", "studio"):
        assert plans[slug].features["api"] and plans[slug].features["mcp"] and plans[slug].rollover_months == 1
    assert plans["studio"].features["priority"] > plans["pro"].features["priority"] > plans["free"].features["priority"]
    assert plans["free"].features["free_grant_minutes"] == 10 and plans["free"].features["free_grant_shorts"] == 10
    assert [(r.country, r.currency, r.tier) for r in saas_db.query(RegionTier)] == [("IN", "INR", "default")]


@pytest.mark.parametrize("country, currency", [("IN", "INR"), ("US", "USD"), ("GB", "USD"), ("DE", "USD"),
                                               ("", "USD")])
def test_india_pays_rupees_and_every_other_country_dollars(client, saas_db, real_catalog, monkeypatch, country,
                                                           currency):
    from saas.config import settings

    monkeypatch.setattr(settings, "autopilot_on_sale", True)
    body = client.get(f"/api/billing/catalog?country={country}").json()
    assert body["currency"] == currency
    shown = {k["slug"]: k["price"]["display"] for k in body["packs"]}
    plans = {p["slug"]: (p["prices"]["month"]["display"], p["prices"]["year"]["display"]) for p in body["plans"]}
    if currency == "INR":
        assert shown == {"pack-s": "₹99", "pack-m": "₹349", "pack-l": "₹1,499"}
        assert plans == {"creator": ("₹299", "₹2,990"), "pro": ("₹799", "₹7,990"), "autopilot": ("₹999", "₹9,990"),
                         "studio": ("₹2,499", "₹24,990")}
        assert [k["per_minute"] for k in body["packs"]] == ["₹0.40", "₹0.35", "₹0.30"]
    else:
        assert shown == {"pack-s": "$1.79", "pack-m": "$6.99", "pack-l": "$29.99"}
        assert plans == {"creator": ("$5.99", "$59.90"), "pro": ("$12.99", "$129.90"),
                         "autopilot": ("$19.99", "$199.90"), "studio": ("$39.99", "$399.90")}
        assert [k["per_minute"] for k in body["packs"]] == ["$0.0072", "$0.0070", "$0.0060"]
    assert "3 x" in body["charge_rule"]


def test_dollar_checkout_says_payments_open_soon_until_its_provider_is_live(client, saas_db, real_catalog, monkeypatch):
    """USD goes to the default provider (Dodo), which is not configured yet: a plain 503 and no payment row, while
    rupees still check out."""
    from saas.config import settings
    from saas.models.billing import Payment

    make_user(saas_db, "usd@example.com")
    h = login(client, "usd@example.com")
    monkeypatch.setattr(settings, "trust_proxy", "cloudflare")
    monkeypatch.setattr(settings, "env", "prod")
    monkeypatch.setattr(settings, "bmc_page_url", "https://buymeacoffee.com/example")
    assert settings.payment_provider_default == "dodo"
    for body in ({"kind": "pack", "slug": "pack-s"}, {"kind": "plan", "slug": "pro", "interval": "month"}):
        r = client.post("/api/billing/checkout", json=body, headers={**h, "CF-IPCountry": "US"})
        assert r.status_code == 503 and r.json() == {"error": "payments_unavailable",
                                                     "message": "Payments for your country open soon."}
    assert saas_db.query(Payment).count() == 0
    r = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-s"}, headers={**h, "CF-IPCountry": "IN"})
    assert r.status_code == 200 and r.json()["provider"] == "bmc" and r.json()["amount"] == "₹99"


def test_rupee_checkout_and_unpublished_items(client, saas_db, real_catalog, monkeypatch):
    from saas.config import settings
    from saas.models.billing import Pack, Payment

    monkeypatch.setattr(settings, "trust_proxy", "cloudflare")
    make_user(saas_db, "rupee@example.com")
    h = login(client, "rupee@example.com")
    h = {**h, "CF-IPCountry": "IN"}
    out = client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-s"}, headers=h).json()
    p = saas_db.get(Payment, out["payment_id"])
    assert (p.currency, p.amount_minor, p.credits) == ("INR", 9900, 250) and out["amount"] == "₹99"
    saas_db.query(Pack).filter_by(slug="pack-l").update({"published": False})  # an admin hides one
    saas_db.commit()
    assert "pack-l" not in [k["slug"] for k in client.get("/api/billing/catalog").json()["packs"]]
    assert client.post("/api/billing/checkout", json={"kind": "pack", "slug": "pack-l"}, headers=h).status_code == 404


def test_the_autopilot_plan_is_listed_and_sold_only_while_on_sale(client, saas_db, real_catalog, monkeypatch):
    """SAAS_AUTOPILOT_ON_SALE (saas/billing/catalog.on_sale, default off): the app's catalog, the upsell and checkout follow
    the same flag as the marketing pages, so a plan whose payment link is not mapped is never offered or sold."""
    from saas.autopilot import service as autopilot
    from saas.config import settings
    from saas.models.billing import Payment
    from saas.web import content, routes

    assert settings.autopilot_on_sale is False
    make_user(saas_db, "ap@example.com")
    h = login(client, "ap@example.com")

    def listed() -> dict:
        return {
            "app": [p["slug"] for p in client.get("/api/billing/catalog").json()["plans"]],
            "pricing": [p["slug"] for p in routes.normalise_catalog(real_catalog.public_catalog(saas_db, None))["plans"]],
            "home": [p["name"] for p in content.price_rows()["plans"]],
            "upsell": [p["slug"] for p in autopilot.autopilot_plans(saas_db)],
        }

    assert listed() == {"app": ["creator", "pro", "studio"], "pricing": ["creator", "pro", "studio"],
                        "home": ["Creator", "Pro", "Studio"], "upsell": ["studio"]}
    r = client.post("/api/billing/checkout", json={"kind": "plan", "slug": "autopilot"}, headers=h)
    assert r.status_code == 404 and r.json()["error"] == "not_found"
    assert saas_db.query(Payment).count() == 0
    assert client.post("/api/billing/checkout", json={"kind": "plan", "slug": "pro"}, headers=h).status_code == 200

    monkeypatch.setattr(settings, "autopilot_on_sale", True)
    assert listed() == {"app": ["creator", "pro", "autopilot", "studio"],
                        "pricing": ["creator", "pro", "autopilot", "studio"],
                        "home": ["Creator", "Pro", "Autopilot", "Studio"], "upsell": ["autopilot", "studio"]}
    make_user(saas_db, "ap2@example.com")
    h2 = login(client, "ap2@example.com")
    assert client.post("/api/billing/checkout", json={"kind": "plan", "slug": "autopilot"}, headers=h2).status_code == 200


def test_no_plan_caps_shorts_and_a_live_database_loses_the_old_cap(saas_db, monkeypatch):
    """Owner decision 2026-11-30: no cap on Shorts per job. A database seeded before it keeps its rows (seeding never
    overwrites), so startup (init_db) strips the retired key from them in a session of its own, and nothing serves it
    meanwhile."""
    import json

    from saas.billing import catalog
    from saas.models.billing import Plan

    seed = json.loads(catalog.SEED_PATH.read_text(encoding="utf-8"))
    assert all("max_clips" not in p["features"] for p in seed["plans"])
    assert "max_clips" not in catalog.DEFAULT_FEATURES
    # A live database from before: the old caps are in its rows, beside a value an admin edited.
    saas_db.add(Plan(slug="free", name="Free", features={"max_clips": 5, "watermark": True, "daily_jobs": 7},
                     published=True, public=False))
    saas_db.add(Plan(slug="studio", name="Studio", features={"max_clips": 20, "priority": 10}, published=True))
    saas_db.commit()
    assert "max_clips" not in catalog.public_catalog(saas_db, None)["free"]["features"]
    from saas.db import init_db

    init_db()
    saas_db.expire_all()
    rows = {p.slug: p.features for p in saas_db.query(Plan)}
    assert rows == {"free": {"watermark": True, "daily_jobs": 7}, "studio": {"priority": 10}}
    assert catalog.retire_features(saas_db) == 0  # idempotent
