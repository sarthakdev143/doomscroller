"""Plans, packs and prices: DB rows seeded once from seed_catalog.json, editable afterwards (admin).

Prices resolve per (currency, tier). A country maps to a (currency, tier) through
`billing_region_tiers` (seeded: IN -> INR); every other country, and an unknown one, pays the
default currency (SAAS_DEFAULT_CURRENCY, USD) at the default tier. A missing regional price falls back to the default tier.

The tier a customer is *charged* comes from the server-side country (Cloudflare header / GeoIP),
never from a query parameter: `?country=` on the public catalog only changes what is displayed.

There is no cap on Shorts per job (owner decision, 2026-11-30): plans differ by credits, price and the features
below, never by how many Shorts one video gives. `RETIRED_FEATURES` are keys earlier catalogs carried; they are never
read, never served, and `retire_features` (run at startup by saas.db.init_db, and by `saas_manage.py
seed-catalog`) removes them from rows already in a live database.
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..config import settings
from ..models.billing import Pack, Plan, Price, RegionTier
from .money import SYMBOLS, ZERO_DECIMAL, format_per_minute

log = logging.getLogger("saas.billing.catalog")

AUTOPILOT_PLAN = "autopilot"


def on_sale(slug: object) -> bool:
    """Whether a plan is on sale: listed on the marketing pages (home, /pricing, the content pages) and in the app's
    billing catalog, and open to checkout. Every plan, except the Autopilot plan until SAAS_AUTOPILOT_ON_SALE says
    its payment link is mapped."""
    return slug != AUTOPILOT_PLAN or settings.autopilot_on_sale


SEED_PATH = Path(__file__).with_name("seed_catalog.json")
_SYMBOLS = SYMBOLS  # one table (saas/billing/money.py), so a price and a price per minute share their symbol
_ZERO_DECIMAL = ZERO_DECIMAL
_seed_lock = threading.Lock()
DEFAULT_FEATURES: dict[str, Any] = {"api": False, "mcp": False, "priority": 0, "watermark": True,
                                    "max_source_minutes": 30, "concurrency": 1, "daily_jobs": 3,
                                    "max_upload_mb": 500, "autopilot_channels": 0, "autopilot_daily_posts": 0}
RETIRED_FEATURES = ("max_clips",)  # Shorts per job: no longer capped by plan


def _live(features: Optional[dict]) -> dict:
    return {k: v for k, v in (features or {}).items() if k not in RETIRED_FEATURES}


def seed_catalog(db: Session, path: Path = SEED_PATH) -> dict:
    """Insert seed rows that are missing (by natural key). Never overwrites an existing row or a value in it; a plan
    that exists gains only the feature keys it lacks (a live Studio row gets Autopilot, keeping whatever an admin set)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    added = {"plans": 0, "packs": 0, "prices": 0, "region_tiers": 0, "features": 0}
    have_plans = {p.slug: p for p in db.query(Plan)}
    for p in data.get("plans", []):
        row = have_plans.get(p["slug"])
        if row is not None:
            missing = {k: v for k, v in _live(p.get("features")).items() if k not in (row.features or {})}
            if missing:
                row.features = {**(row.features or {}), **missing}  # a new dict: in-place JSON changes are not saved
                added["features"] += len(missing)
        else:
            db.add(Plan(slug=p["slug"], name=p["name"], description=p.get("description", ""),
                        monthly_credits=int(p.get("monthly_credits", 0)), rollover_months=int(p.get("rollover_months", 1)),
                        features=_live(p.get("features")), sort=int(p.get("sort", 0)), public=bool(p.get("public", True)),
                        published=bool(p.get("published", False))))
            added["plans"] += 1
    have_packs = {p.slug for p in db.query(Pack.slug)}
    for p in data.get("packs", []):
        if p["slug"] not in have_packs:
            db.add(Pack(slug=p["slug"], name=p["name"], credits=int(p["credits"]), sort=int(p.get("sort", 0)),
                        description=p.get("description", ""), published=bool(p.get("published", False))))
            added["packs"] += 1
    have_prices = {(r.item_kind, r.item_slug, r.interval, r.currency, r.tier) for r in
                   db.query(Price.item_kind, Price.item_slug, Price.interval, Price.currency, Price.tier)}
    for p in data.get("prices", []):
        k = (p["item_kind"], p["item_slug"], p["interval"], p["currency"].upper(), p.get("tier", "default"))
        if k not in have_prices:
            db.add(Price(item_kind=k[0], item_slug=k[1], interval=k[2], currency=k[3], tier=k[4],
                         amount_minor=int(p["amount_minor"]), provider_refs=p.get("provider_refs", {})))
            added["prices"] += 1
    have_regions = {r.country for r in db.query(RegionTier.country)}
    for r in data.get("region_tiers", []):
        if r["country"].upper() not in have_regions:
            db.add(RegionTier(country=r["country"].upper(), currency=r["currency"].upper(), tier=r.get("tier", "default"),
                              note=r.get("note", "")))
            added["region_tiers"] += 1
    db.flush()
    return added


def retire_features(db: Session) -> int:
    """Remove RETIRED_FEATURES from every stored plan (a live database seeded before they were retired). Idempotent;
    flushes, returns how many plans changed. Only those keys go: anything else an admin set stays as it is."""
    changed = 0
    for plan in db.query(Plan).all():
        feats = plan.features or {}
        if any(k in feats for k in RETIRED_FEATURES):
            plan.features = _live(feats)  # a new dict: an in-place change to a JSON column is not saved
            changed += 1
    if changed:
        db.flush()
        log.info("catalog: removed %s from %d plan(s)", ", ".join(RETIRED_FEATURES), changed)
    return changed


def ensure_seeded(db: Session) -> None:
    if db.query(Plan.id).first() is not None:
        return
    with _seed_lock:
        if db.query(Plan.id).first() is None:
            # A-S5: flush-only. Callers (checkout paths) commit at their own boundary;
            # committing here would silently persist half-finished caller work.
            seed_catalog(db)


def region_for(db: Session, country: Optional[str]) -> tuple[str, str]:
    cc = (country or "").strip().upper()
    if len(cc) == 2:
        row = db.get(RegionTier, cc)
        if row is not None:
            return row.currency.upper(), row.tier
    return settings.default_currency.upper(), "default"


# Providers whose hosted page charges one fixed price whatever the buyer's country: regional (PPP / INR)
# tiers and percent-off codes can't be honoured through them, so the default tier is used.
FIXED_PRICE_PROVIDERS = {"bmc"}


def provider_name_for(currency: str) -> str:
    return settings.payment_provider_inr if currency.upper() == "INR" else settings.payment_provider_default


def fixed_price_checkout(currency: str) -> bool:
    return provider_name_for(currency) in FIXED_PRICE_PROVIDERS


def promo_codes_at_checkout(currency: str) -> bool:
    """Percent-off codes need a provider that charges the amount we send; Dodo charges its product's price."""
    return provider_name_for(currency) not in FIXED_PRICE_PROVIDERS | {"dodo"}


PROVIDER_LABELS = {"bmc": "Buy Me a Coffee", "razorpay": "Razorpay", "stripe": "Stripe", "dodo": "Dodo Payments"}
PASS_DAYS = 30


def payment_words() -> dict:
    """What pages say about who takes payments and how plans renew, from the per-currency selection (INR buyers get
    SAAS_PAYMENT_PROVIDER_INR, everyone else SAAS_PAYMENT_PROVIDER_DEFAULT), never hard-coded: templates read it as
    `payments` (saas.web.routes.common_context)."""
    inr_name, other_name = settings.payment_provider_inr, settings.payment_provider_default
    inr, other = PROVIDER_LABELS.get(inr_name, inr_name), PROVIDER_LABELS.get(other_name, other_name)
    inr_pass, other_pass = plan_billing("INR") == "pass", plan_billing(settings.default_currency) == "pass"
    renewal = "Monthly plans renew until you cancel."
    if inr_pass and other_pass:
        renewal = f"Plans are {plan_label('pass')}es you renew yourself."
    elif inr_pass:
        renewal = f"Monthly plans renew until you cancel; in India, plans are {plan_label('pass')}es you renew yourself."
    elif other_pass:
        renewal = f"Plans are {plan_label('pass')}es you renew yourself; in India, monthly plans renew until you cancel."
    return {"providers": other if inr == other else f"{inr} in India and {other} everywhere else",
            "renewal": renewal}


def plan_billing(currency: str) -> str:
    """How plans are sold in this currency: "subscription" (renews by itself) or "pass" (SAAS_PLAN_BILLING=pass, only
    with Razorpay or Dodo: a one-off payment for a PASS_DAYS period, renewed by hand)."""
    return ("pass" if settings.plan_billing == "pass" and provider_name_for(currency) in ("razorpay", "dodo")
            else "subscription")


def plan_label(billing: str, interval: str = "month") -> str:
    """The words for a plan period, everywhere it is shown: "30-day pass", "monthly" or "yearly"."""
    if billing == "pass":
        return f"{PASS_DAYS}-day pass"
    return "yearly" if interval == "year" else "monthly"


def pricing_region(db: Session, country: Optional[str]) -> tuple[str, str]:
    """The (currency, tier) a buyer from `country` is actually charged in."""
    currency, tier = region_for(db, country)
    if fixed_price_checkout(currency):
        # A fixed-price page has one price, so no regional tier; and one currency, so a currency keeps its own only
        # while it has a provider of its own (rupees on Buy Me a Coffee, dollars on Dodo), else the default's.
        default = settings.default_currency.upper()
        return (currency if provider_name_for(currency) != provider_name_for(default) else default), "default"
    return currency, tier


def price_for(db: Session, kind: str, slug: str, interval: str, country: Optional[str]) -> Optional[Price]:
    currency, tier = pricing_region(db, country)
    base = db.query(Price).filter(Price.item_kind == kind, Price.item_slug == slug, Price.interval == interval,
                                  Price.active.is_(True))
    for cur, tr in ((currency, tier), (currency, "default"), (settings.default_currency.upper(), "default")):
        row = base.filter(Price.currency == cur, Price.tier == tr).first()
        if row is not None:
            return row
    # A catalog priced in one currency only (e.g. INR) still sells when SAAS_DEFAULT_CURRENCY says otherwise.
    return base.filter(Price.tier == "default").order_by(Price.currency).first()


def format_amount(amount_minor: int, currency: str) -> str:
    cur = currency.upper()
    symbol = _SYMBOLS.get(cur, cur + " ")
    if cur in _ZERO_DECIMAL:
        return f"{symbol}{amount_minor:,}"
    major, minor = divmod(int(amount_minor), 100)
    return f"{symbol}{major:,}" if minor == 0 else f"{symbol}{major:,}.{minor:02d}"


def _price_view(p: Optional[Price]) -> Optional[dict]:
    if p is None:
        return None
    return {"amount_minor": p.amount_minor, "currency": p.currency, "display": format_amount(p.amount_minor, p.currency),
            "tier": p.tier}


def get_plan(db: Session, slug: str) -> Optional[Plan]:
    return db.query(Plan).filter(Plan.slug == slug).one_or_none()


def plan_for_price(db: Session, amount_minor, currency: str, interval: Optional[str] = None
                   ) -> Optional[tuple[Plan, Price]]:
    """The single active plan whose price is this exact amount in this currency (#147 provider plan switches).

    None when nothing (or more than one plan) matches, so an unknown amount is refused instead of guessed."""
    if not isinstance(amount_minor, int) or isinstance(amount_minor, bool):
        return None
    cur = str(currency or "").upper()
    if not cur:
        return None
    rows = (db.query(Price)
            .filter(Price.item_kind == "plan", Price.active.is_(True), Price.currency == cur,
                    Price.amount_minor == amount_minor)
            .all())
    rows = [p for p in rows if p.interval in ("month", "year") and (interval is None or p.interval == interval)]
    rows.sort(key=lambda p: (p.tier != "default", p.interval != (interval or "month"), p.item_slug))
    found: dict[str, tuple[Plan, Price]] = {}
    for row in rows:
        plan = get_plan(db, row.item_slug)
        if plan is not None and plan.active and row.item_slug not in found:
            found[row.item_slug] = (plan, row)
    return next(iter(found.values())) if len(found) == 1 else None


def get_pack(db: Session, slug: str) -> Optional[Pack]:
    return db.query(Pack).filter(Pack.slug == slug).one_or_none()


def plan_for_user(db: Session, user) -> Optional[Plan]:
    ensure_seeded(db)
    plan = get_plan(db, user.plan_slug or "free")
    return plan if plan is not None else get_plan(db, "free")


def features_for(db: Session, user) -> dict:
    plan = plan_for_user(db, user)
    feats = {**DEFAULT_FEATURES, **(_live(plan.features) if plan else {})}
    # A customer who has paid for credits is not on the free tier, even without a subscription.
    if user.first_paid_at is not None and (plan is None or plan.slug == "free"):
        feats["watermark"] = False
        feats["max_source_minutes"] = max(int(feats.get("max_source_minutes", 30)), 90)
        feats["daily_jobs"] = max(int(feats.get("daily_jobs", 3)), 20)
        feats["max_upload_mb"] = max(int(feats.get("max_upload_mb", 500)), 2048)
    return feats


def public_catalog(db: Session, country: Optional[str]) -> dict:
    ensure_seeded(db)
    currency, tier = pricing_region(db, country)
    billing = plan_billing(currency)
    plans = []
    for p in db.query(Plan).filter(Plan.active.is_(True), Plan.published.is_(True)).order_by(Plan.sort, Plan.slug):
        if not p.public or not on_sale(p.slug):
            continue
        month = price_for(db, "plan", p.slug, "month", country)
        year = None if billing == "pass" else price_for(db, "plan", p.slug, "year", country)  # a pass is 30 days
        if month is None and year is None:
            continue
        plans.append({"slug": p.slug, "name": p.name, "description": p.description,
                      "monthly_credits": p.monthly_credits, "rollover_months": p.rollover_months,
                      "features": {**DEFAULT_FEATURES, **_live(p.features)},
                      "prices": {"month": _price_view(month), "year": _price_view(year)}})
    packs = []
    for k in db.query(Pack).filter(Pack.active.is_(True), Pack.published.is_(True)).order_by(Pack.sort, Pack.slug):
        pr = price_for(db, "pack", k.slug, "once", country)
        if pr is None:
            continue
        packs.append({"slug": k.slug, "name": k.name, "description": k.description, "credits": k.credits,
                      "price": _price_view(pr),
                      "per_credit_minor": round(pr.amount_minor / max(1, k.credits), 2),
                      # written once, here, by the rule every page uses (money.py): the app prints it as it is
                      "per_minute": format_per_minute(pr.amount_minor, k.credits, pr.currency)})
    free = get_plan(db, "free")
    free_feats = {**DEFAULT_FEATURES, **(_live(free.features) if free else {})}
    shown = [v["currency"] for p in plans for v in p["prices"].values() if v] + [k["price"]["currency"] for k in packs]
    if shown and currency not in shown:
        currency = max(set(shown), key=shown.count)  # the currency the prices are actually in
    from ..jobs.service import MAX_CAPTION_LANGUAGES, highlights_terms, motion_terms  # late: jobs imports billing

    return {"currency": currency, "tier": tier, "country": (country or "").upper() or None,
            "highlights": highlights_terms(), "motion": motion_terms(),
            "translated_caption_languages": MAX_CAPTION_LANGUAGES,
            "provider": provider_name_for(currency), "promo_codes_at_checkout": promo_codes_at_checkout(currency),
            "plan_billing": billing, "plan_label": plan_label(billing),
            "credit_unit": "1 credit = 1 minute of source video (rounded up per job)",
            "charge_rule": (f"a job costs max(ceil(source minutes), {settings.finished_minute_multiplier} x "
                            "ceil(finished minutes))" if settings.finished_minute_multiplier > 0
                            else "a job costs ceil(source minutes)"),
            "free": {"minutes": int(free_feats.get("free_grant_minutes", 10)),
                     "shorts": int(free_feats.get("free_grant_shorts", 10)),
                     "rule": "once per verified person; ends when either runs out", "features": free_feats},
            "plans": plans, "packs": packs}
