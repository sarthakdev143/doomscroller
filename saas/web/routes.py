"""Customer pages (saas.web): landing, waitlist thanks, legal pages, icons and the share image.

Pages are server-rendered from saas/web/templates through the shared Jinja environment
(saas.templating), and talk to the JSON endpoints other agents own (docs/saas/CONTRACT.md) with
fetch from saas/web/static/js. These routes only read (the billing catalog seeds itself on first read).
"""
from __future__ import annotations

import importlib
import io
import json
import logging
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response
from sqlalchemy.orm import Session

from ..billing.catalog import on_sale, payment_words
from ..billing.money import SYMBOLS, format_per_minute
from ..common import client_country, utcnow
from ..config import settings
from ..db import get_db
from ..templating import templates
from . import policy

log = logging.getLogger("saas.web")

router = APIRouter(include_in_schema=False)

WEB_DIR = Path(__file__).resolve().parent
STATIC_DIR = WEB_DIR / "static"
SEED_CATALOG = WEB_DIR.parent / "billing" / "seed_catalog.json"

# Job option limits from the jobs contract (POST /api/jobs options): 15-90 s per clip. There is no cap on how many
# clips a job makes (the owner's decision, 2026-11-30): the video's length and its strong moments decide.
CLIP_SECONDS = (15, 90)
# The owner's free tier (2026-11-27): whichever of the two runs out first.
FREE_SHORTS = 10
FREE_MINUTES = 10

_SOURCE_NAMES = {
    "youtube.com": "YouTube", "youtu.be": "YouTube", "m.youtube.com": "YouTube", "vimeo.com": "Vimeo",
    "twitch.tv": "Twitch", "loom.com": "Loom", "x.com": "X", "twitter.com": "X", "tiktok.com": "TikTok",
    "instagram.com": "Instagram", "facebook.com": "Facebook", "fb.watch": "Facebook",
    "drive.google.com": "Google Drive", "dropbox.com": "Dropbox", "rumble.com": "Rumble", "kick.com": "Kick",
}


# ---- pricing ------------------------------------------------------------------------------------
# Two shapes reach the page. The live one is saas.billing.catalog.public_catalog():
#   plans: [{slug, name, description, monthly_credits, rollover_months, features: {api, mcp, ...},
#            prices: {"month": view | None, "year": view | None}}]
#   packs: [{slug, name, description, credits, price: view}]     view = {amount_minor, currency, display}
# The fallback is saas/billing/seed_catalog.json: the same plans and packs with no prices on them, and a
# top-level "prices" list of {item_kind, item_slug, interval, currency, tier, amount_minor}.

_SEED_SYMBOLS = SYMBOLS  # billing's own table (saas/billing/money.py)


def _minor(view: Any) -> int | None:
    if not isinstance(view, dict):
        return None
    amount = view.get("amount_minor")
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not math.isfinite(amount) or amount < 0:
        return None
    return int(amount)


def _display(minor: int, currency: str, view: dict) -> str:
    shown = view.get("display")
    if isinstance(shown, str) and shown.strip():
        return shown.strip()
    major, cents = divmod(minor, 100)  # the seed file has no formatted price; mirror billing's format
    symbol = _SEED_SYMBOLS.get(currency, f"{currency} ")
    return f"{symbol}{major:,}" + (f".{cents:02d}" if cents else "")


def _symbol(display: str) -> str:
    """'$' from '$9', '₹' from '₹499', 'SEK ' from 'SEK 99': whatever the formatter puts before the digits."""
    return re.match(r"^[^\d]*", display).group(0)


def _per_minute(minor: int, credits: int, currency: str) -> str:
    """One source minute, as every page and the app write it: billing's rule (saas/billing/money.py), two decimals."""
    return format_per_minute(minor, credits, currency)


def _seed_as_live(raw: dict, currency: str | None = None) -> dict:
    """Give the seed file the live catalog's shape: default-tier prices in `currency` (default: the default currency)."""
    currency = (currency or settings.default_currency).upper()
    rows = [r for r in raw.get("prices") or [] if isinstance(r, dict)
            and str(r.get("currency", "")).upper() == currency and r.get("tier", "default") == "default"]

    def view(kind: str, slug: Any, interval: str) -> dict | None:
        for r in rows:
            if r.get("item_kind") == kind and r.get("item_slug") == slug and r.get("interval") == interval:
                return {"amount_minor": r.get("amount_minor"), "currency": currency}
        return None

    # Only what the owner has approved: an item is published only when it says so, the same default as
    # saas/billing/catalog.py, so provisional prices in the seed never reach a page.
    def published(item: Any) -> bool:
        return isinstance(item, dict) and item.get("published") is True

    plans = [{**p, "prices": {"month": view("plan", p.get("slug"), "month"), "year": view("plan", p.get("slug"), "year")}}
             for p in raw.get("plans") or [] if published(p)]
    packs = [{**k, "price": view("pack", k.get("slug"), "once")} for k in raw.get("packs") or [] if published(k)]
    out = {"currency": currency, "plans": plans, "packs": packs}
    # the free plan is never listed (public: false), but its limits are what a free account gets (the live catalog's
    # "free" carries the same)
    free = next((p for p in raw.get("plans") or [] if isinstance(p, dict) and p.get("slug") == "free"), None)
    if free and isinstance(free.get("features"), dict):
        out["free"] = {"features": free["features"]}
    return out


def _int(value: Any) -> int | None:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def _limits(features: Any) -> dict:
    """What a plan's features say a customer gets, as the jobs code enforces them (saas/jobs/service.py: the longest
    video, jobs at once, the queue's priority, the watermark; API and MCP keys)."""
    f = features if isinstance(features, dict) else {}
    return {"max_source_minutes": _int(f.get("max_source_minutes")), "concurrency": _int(f.get("concurrency")),
            "priority": _int(f.get("priority")) or 0, "watermark": f.get("watermark") is True,
            "api": bool(f.get("api") or f.get("mcp")),
            "autopilot_channels": _int(f.get("autopilot_channels")) or 0,
            "autopilot_daily_posts": _int(f.get("autopilot_daily_posts")) or 0}


def autopilot_label(limits: dict) -> str | bool:
    """'1 channel, 3 Shorts a day' from a plan's features (saas.autopilot enforces the same two), or False."""
    n, per = limits.get("autopilot_channels") or 0, limits.get("autopilot_daily_posts") or 0
    if not n:
        return False
    return f"{n} channel{'s' if n != 1 else ''}, {per} Short{'s' if per != 1 else ''} a day" + (" each" if n > 1 else "")


def normalise_catalog(raw: Any, currency: str | None = None) -> dict | None:
    """The catalog as the templates use it, or None when nothing in it carries a usable price. A seed file is read in
    `currency` (the static export renders one copy per currency)."""
    if not isinstance(raw, dict):
        return None
    if isinstance(raw.get("prices"), list):
        raw = _seed_as_live(raw, currency)
    currency = str(raw.get("currency") or settings.default_currency).upper()
    out: dict[str, Any] = {"currency": currency, "plans": [], "packs": []}
    for kind in ("plans", "packs"):
        for item in raw.get(kind) or []:
            if not isinstance(item, dict) or item.get("public") is False or item.get("active") is False:
                continue
            if kind == "plans" and not on_sale(item.get("slug")):
                continue
            if kind == "plans":
                view = (item.get("prices") or {}).get("month") if isinstance(item.get("prices"), dict) else None
                credits = item.get("monthly_credits")
            else:
                view = item.get("price")
                credits = item.get("credits")
            minor = _minor(view)
            name = str(item.get("name") or "").strip()
            if minor is None or not name or isinstance(credits, bool) or not isinstance(credits, int) or credits <= 0:
                continue
            features = item.get("features") if isinstance(item.get("features"), dict) else {}
            label = _display(minor, currency, view)
            year = (item.get("prices") or {}).get("year") if kind == "plans" and isinstance(item.get("prices"), dict) else None
            year_minor = _minor(year)
            out[kind].append({
                "amount_minor": minor,
                "year_label": _display(year_minor, currency, year) if year_minor else None,
                "limits": _limits(features),
                "slug": str(item.get("slug") or name),
                "name": name,
                "description": str(item.get("description") or "").strip(),
                "never_expires": "never expire" in str(item.get("description") or "").lower(),
                "credits": credits,
                "price_label": label,
                "symbol": _symbol(label),
                "per_minute": _per_minute(minor, credits, currency) if minor else None,
                "per_minute_value": minor / 100 / credits,
                "api": bool(features.get("api") or features.get("mcp")),
                "rollover_months": item.get("rollover_months") if isinstance(item.get("rollover_months"), int) else 0,
            })
    if not out["plans"] and not out["packs"]:
        return None
    paid = [e for e in out["plans"] + out["packs"] if e["per_minute_value"] > 0]
    out["cheapest"] = min(paid, key=lambda e: e["per_minute_value"]) if paid else None
    out["api_plans"] = [p["name"] for p in out["plans"] if p["api"]]
    free = raw.get("free") if isinstance(raw.get("free"), dict) else None
    out["free"] = _limits(free.get("features")) if free and isinstance(free.get("features"), dict) else None
    return out


def load_pricing(db: Session, country: str | None) -> dict | None:
    """Live catalog if billing has landed, else the seed file, else None (the page hides prices)."""
    raw: Any = None
    try:
        catalog = importlib.import_module("saas.billing.catalog")
        raw = catalog.public_catalog(db, country)
    except Exception as exc:  # not built yet, table missing, bad row: the landing page must still render
        log.debug("live catalog unavailable: %s", type(exc).__name__)
        try:
            db.rollback()
        except Exception:  # pragma: no cover - a dead connection has nothing to roll back
            pass
        raw = None
    pricing = normalise_catalog(raw)
    if pricing is None and SEED_CATALOG.is_file():
        try:
            pricing = normalise_catalog(json.loads(SEED_CATALOG.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pricing = None
    return pricing


# ---- page context -------------------------------------------------------------------------------

def _source_names() -> list[str]:
    names: list[str] = []
    for domain in settings.allowed_source_domain_list:
        name = _SOURCE_NAMES.get(domain, domain)
        if name not in names:
            names.append(name)
    return names


@lru_cache(maxsize=1)
def _waveform(bars: int = 220) -> list[dict]:
    """A deterministic loudness strip for the demo timeline (SVG rects, so no inline styles)."""
    out = []
    for i in range(bars):
        x = i / bars
        level = 0.34 + 0.22 * math.sin(x * 37.0) * math.sin(x * 5.3 + 1.1) + 0.18 * math.sin(x * 211.0 + 0.7)
        level += 0.12 * math.sin(x * 97.0 + 2.3)
        level = max(0.08, min(0.96, abs(level)))
        h = round(level * 56, 1)
        out.append({"x": i * 5, "y": round(30 - h / 2, 1), "h": h})
    return out


# The demo source: a 72:40 episode. Clips sit on sentence boundaries; seconds into the source.
DEMO_SOURCE_SECONDS = 72 * 60 + 40
DEMO_CLIPS = (
    {"n": 1, "start": 14 * 60 + 2.3, "end": 14 * 60 + 17.9},
    {"n": 2, "start": 31 * 60 + 18.0, "end": 31 * 60 + 52.4},
    {"n": 3, "start": 58 * 60 + 40.1, "end": 59 * 60 + 36.9},
)


def _clock(seconds: float, tenths: bool = True) -> str:
    minutes, sec = divmod(seconds, 60)
    return f"{int(minutes)}:{sec:04.1f}" if tenths else f"{int(minutes)}:{int(sec):02d}"


def _demo() -> dict:
    width = 220 * 5
    clips = []
    for clip in DEMO_CLIPS:
        w = max(6.0, (clip["end"] - clip["start"]) / DEMO_SOURCE_SECONDS * width)  # visible even when short
        x = clip["start"] / DEMO_SOURCE_SECONDS * width
        clips.append({
            **clip,
            "x": round(x, 1),
            "w": round(w, 1),
            "x_pct": round(x / width * 100, 3),
            "w_pct": round(w / width * 100, 3),
            "start_label": _clock(clip["start"]),
            "end_label": _clock(clip["end"]),
            "length": f"{clip['end'] - clip['start']:.1f}s",
        })
    return {
        "waveform": _waveform(),
        "width": width,
        "clips": clips,
        "duration_label": "1:12:40",
        "credits": math.ceil(DEMO_SOURCE_SECONDS / 60),
    }


LANDING_EXAMPLES = (("An interview", 18 * 60 + 5), ("Episode 41, above", DEMO_SOURCE_SECONDS),
                    ("A lecture", 1 * 3600 + 58 * 60), ("A stream replay", 3 * 3600 + 4 * 60 + 12))


def _credit_examples(examples=LANDING_EXAMPLES) -> list[dict]:
    """Worked examples of the rounding rule (1 credit per source minute, rounded up per job)."""
    rows = []
    for label, seconds in examples:
        h, rest = divmod(seconds, 3600)
        m, s = divmod(rest, 60)
        length = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
        rows.append({"label": label, "length": length, "credits": math.ceil(seconds / 60)})
    return rows


def common_context(path: str, public_url: str) -> dict:
    """What every page template reads, for a request or for the static export."""
    now = utcnow()
    return {
        "canonical": f"{public_url.rstrip('/')}{path}",
        "year": now.year,
        "now_ms": int(now.timestamp() * 1000),  # the form's render time; waitlist.js refreshes it on load
        "free_shorts": FREE_SHORTS,
        "free_minutes": FREE_MINUTES,
        "retention_days": settings.clip_retention_days,
        "is_dev": not settings.is_prod,
        "static_export": False,
        "analytics": {},
        # The first-party tracker (t.js) or, while it is off, only the fingerprint script (fp.js).
        "first_party_analytics": _analytics_on(),
        "site_url": "",  # the marketing site's origin when it is not this one (_base_context); "" = links stay relative
        # who runs the service, wherever a page names them (partials/operator.html links the name)
        "operator": {"name": settings.operator_name.strip(), "country": settings.operator_country.strip(),
                     "url": settings.operator_url.strip()},
        "policy": policy,  # the GST and refund lines, worded once (saas/web/policy.py)
        "payments": payment_words(),  # who takes payments and how plans renew, per currency (billing/catalog.py)
    }


def _analytics_on() -> bool:
    try:
        from ..tracking import consent  # late: keeps the web package importable on its own

        return consent.analytics_on()
    except Exception:  # tracking module unavailable: the safe answer is off
        return False


API_PLACEHOLDER = "https://<app-host>/api/v1"  # the static site, before the app has an address


def api_links(static: bool) -> dict:
    """The API base and MCP URL the examples show. On the static site there is no API at public_url (Pages
    serves only the marketing pages), so unless SAAS_API_BASE_URL names the app, show a host nobody can mistake
    for a real one."""
    base = settings.api_base_url.strip().rstrip("/")
    if not base:
        base = API_PLACEHOLDER if static else f"{settings.public_url.rstrip('/')}/api/v1"
    origin = base[: -len("/api/v1")] if base.endswith("/api/v1") else base
    return {"api_base": base, "mcp_url": f"{origin}/mcp", "api_is_placeholder": base == API_PLACEHOLDER}


def legal_date(today=None) -> str:
    """'27 November 2026': the configured effective date, else the day of rendering (or of the export)."""
    if settings.legal_effective_date.strip():
        return settings.legal_effective_date.strip()
    d = today or utcnow().date()
    return f"{d.day} {d:%B %Y}"


def _size(mb: int) -> str:
    gb = mb / 1024
    return f"{gb:g} GB" if gb >= 1 else f"{mb} MB"


def upload_limits(db: Session | None = None) -> dict:
    """The upload cap per plan, as saas.jobs.uploads.plan_cap_mb enforces it: the plan's features.max_upload_mb,
    never above SAAS_MAX_UPLOAD_GB (big files go up in parts, saas/jobs/chunked.py). `free` is the free plan's, `paid`
    the largest paid plan's. Live plans when a session is given, else the seed catalog (the static export)."""
    plans: list[tuple[str, dict]] = []
    if db is not None:
        try:
            from ..models.billing import Plan

            plans = [(p.slug, p.features or {}) for p in db.query(Plan).filter(Plan.active.is_(True))]
        except Exception:  # billing tables not there: fall back to the seed
            db.rollback()
            plans = []
    if not plans and SEED_CATALOG.is_file():
        try:
            seed = json.loads(SEED_CATALOG.read_text(encoding="utf-8"))
            plans = [(str(p.get("slug")), p.get("features") or {}) for p in seed.get("plans", [])]
        except (OSError, ValueError):
            plans = []
    cap = int(settings.max_file_mb)
    free_mb, paid_mb = min(500, cap), cap
    paid_seen = [int(f["max_upload_mb"]) for slug, f in plans if slug != "free" and f.get("max_upload_mb")]
    for slug, f in plans:
        if slug == "free" and f.get("max_upload_mb"):
            free_mb = min(int(f["max_upload_mb"]), cap)
    if paid_seen:
        paid_mb = min(max(paid_seen), cap)
    return {"free": _size(free_mb), "paid": _size(paid_mb), "same": free_mb == paid_mb}


def landing_context(pricing: dict | None, ref: str = "", *, static: bool = False, db: Session | None = None) -> dict:
    max_upload_gb = settings.max_file_mb / 1024
    return {
        "upload": upload_limits(db),
        **api_links(static),
        "pricing": pricing,
        "demo": _demo(),
        "credit_examples": _credit_examples(),
        "sources": _source_names(),
        "max_upload": f"{max_upload_gb:g} GB" if max_upload_gb >= 1 else f"{settings.max_file_mb} MB",
        "clip_seconds": CLIP_SECONDS,
        "ref": ref[:64],
    }


# /pricing's worked examples of the rounding rule (its own labels: the classic landing's refer to its demo above them)
PRICING_EXAMPLES = (("An interview", 18 * 60 + 5), ("A podcast episode", DEMO_SOURCE_SECONDS),
                    ("A lecture", 1 * 3600 + 58 * 60))


def estimate(pricing: dict | None) -> dict:
    """/pricing's estimator, as tables the page only looks up (static/js/pricing-d.js does no arithmetic of its own),
    all from billing's own functions (saas/jobs/service.py):
    - the video's term: credits_for; the slider moves in whole minutes, so it is the slider's own number;
    - caps[m-1]: the most Shorts an m-minute video gives (clip_ceiling, one per 30 s: Shorts of about 30 s that never
      overlap fill the video and no more), so "as many as you want, up to what the video holds";
    - shorts[k-1]: the Shorts' term for k Shorts of about short_seconds each (finished_credits: N x their minutes,
      rounded up);
    - amounts[c-1]: what c minutes cost as a share of the pack with the lowest price per minute, written as the home
      page's scene 6 writes it (redesign.d_amount); the page names that pack and its price beside the amount, so the
      sum can be checked (20 minutes of 5,000 at ₹1,499 is ₹6.00); none without a catalog (minutes only).
    A job costs the larger term (charge_for)."""
    from ..jobs.service import clip_ceiling, credits_for, finished_credits
    from .redesign import D_MAX_MINUTES, D_SHORT_SECONDS, D_START_MINUTES, d_amount

    per = D_SHORT_SECONDS
    minutes = range(1, D_MAX_MINUTES + 1)
    if any(credits_for(m * 60) != m for m in minutes):  # pragma: no cover - billing would have to change its unit
        raise ValueError("a whole minute of source no longer costs one credit")
    caps = [clip_ceiling(m * 60) for m in minutes]
    shorts = [finished_credits(k * per) for k in range(1, max(caps) + 1)]
    top = max(D_MAX_MINUTES, max(shorts))
    packs = [p for p in (pricing or {}).get("packs") or [] if p.get("per_minute_value", 0) > 0]
    rate = min(packs, key=lambda p: p["per_minute_value"]) if packs else None
    amounts = None
    if rate:
        price = {"per_credit_minor": round(rate["amount_minor"] / rate["credits"], 4), "symbol": rate["symbol"]}
        amounts = [d_amount(c, price) for c in range(1, top + 1)]
    start_m, start_k = D_START_MINUTES, 3  # a typical talk, and a typical job's three Shorts (the home page's FAQ)
    fin = shorts[start_k - 1]
    charged = max(start_m, fin)
    return {"max_minutes": D_MAX_MINUTES, "short_seconds": per, "multiplier": int(settings.finished_minute_multiplier),
            "caps": caps, "shorts": shorts, "amounts": amounts,
            "rate": {"per_minute": rate["per_minute"], "pack": rate["name"], "price": rate["price_label"]} if rate else None,
            "start": {"minutes": start_m, "shorts": start_k, "cap": caps[start_m - 1], "fin": fin, "charged": charged,
                      "win": "shorts" if fin > start_m else "video",
                      "amount": amounts[charged - 1] if amounts else None}}


def _hours(minutes: int | None) -> str:
    if not minutes:
        return ""
    return f"{minutes // 60} hours" if minutes >= 120 and minutes % 60 == 0 else f"{minutes} min"


def plan_table(pricing: dict | None, upload: dict) -> dict | None:
    """/pricing's comparison: the free tier and every monthly plan, a column each, and rows only for what the jobs
    code enforces or the catalog sells (minutes, the price per minute, the longest video, the upload cap from
    upload_limits, jobs at once, API and MCP, the priority queue where plans differ in it, the watermark, carry-over).
    A cell is a string, or False for "not on this plan"."""
    if not pricing or not pricing.get("plans"):
        return None
    free = pricing.get("free")
    cols = []
    if free:
        symbol = (pricing["plans"][0].get("symbol") or "").strip() or f"{pricing['currency']} "
        cols.append({"slug": "free", "name": "Free", "price": f"{symbol}0",
                     "per": f"your first {FREE_SHORTS} Shorts or {FREE_MINUTES} min", "year": None, "limits": free,
                     "minutes": f"{FREE_MINUTES}, once", "upload": upload["free"], "per_minute": None, "rollover": None})
    for p in pricing["plans"]:
        cols.append({"slug": p["slug"], "name": p["name"], "price": p["price_label"], "per": "a month",
                     "year": p.get("year_label"), "limits": p["limits"], "minutes": f"{p['credits']:,} a month",
                     "upload": upload["paid"], "per_minute": p["per_minute"], "rollover": p["rollover_months"] or None})
    top = max(c["limits"]["priority"] for c in cols)
    rows = [("Minutes", [c["minutes"] for c in cols]),
            ("Per minute", [c["per_minute"] or False for c in cols]),
            ("Longest video", [_hours(c["limits"]["max_source_minutes"]) or False for c in cols]),
            ("Uploads up to", [c["upload"] for c in cols]),
            ("Jobs at once", [str(c["limits"]["concurrency"]) if c["limits"]["concurrency"] else False for c in cols]),
            ("API and MCP", ["Yes" if c["limits"]["api"] else False for c in cols])]
    if any(c["limits"].get("autopilot_channels") for c in cols):
        rows.append(("Autopilot", [autopilot_label(c["limits"]) for c in cols]))
    if len({c["limits"]["priority"] for c in cols if c["slug"] != "free"}) > 1:
        rows.append(("Priority queue", ["Yes" if c["slug"] != "free" and c["limits"]["priority"] == top else False
                                        for c in cols]))
    rows.append(("Watermark", ["On" if c["limits"]["watermark"] else False for c in cols]))
    if any(c["rollover"] for c in cols):
        rows.append(("Unused minutes", [f"Carry over {c['rollover']} month{'s' if c['rollover'] != 1 else ''}"
                                         if c["rollover"] else False for c in cols]))
    return {"cols": cols, "rows": rows}


def pricing_context(pricing: dict | None, db: Session | None = None) -> dict:
    from ..jobs.service import highlights_terms, motion_terms  # the catalog's own "highlights" and "motion" entries
    from .redesign import language_facts

    upload = upload_limits(db)
    return {"pricing": pricing, "policy": policy.for_currency((pricing or {}).get("currency", "")), "credit_examples": _credit_examples(PRICING_EXAMPLES), "ref": "", "upload": upload,
            "estimate": estimate(pricing), "plan_table": plan_table(pricing, upload), "languages": language_facts(),
            "highlights": highlights_terms(), "motion": motion_terms()}


LEGAL = {
    "privacy": ("Privacy policy", "What we collect, why, who processes it, how long we keep it, your choices and "
                                  "how to reach our Grievance Officer."),
    "terms": ("Terms of service", "The agreement between you and us when you use the service: your account, your "
                                  "videos, credits and payment, fair use, copyright and liability."),
    "refunds": ("Refund policy", "Purchases are final, a failed or cancelled job uses no credits, and billing mistakes "
                                 "are corrected. What happens to monthly plans and reversed payments."),
    "cookies": ("Cookie policy", "Every cookie and similar technology we use, what each one is for, how long it "
                                 "lasts, and how to change your choice."),
}


def legal_context(slug: str) -> dict:
    title, description = LEGAL[slug]
    return {"page_title": title, "page_description": description, "legal_slug": slug, "legal_pages": LEGAL,
            "session_days": settings.session_days, "legal_date": legal_date()}


def site_url() -> str:
    """SAAS_SITE_URL without a trailing slash: the marketing site's origin when it is not this app's, else ""."""
    return settings.site_url.strip().rstrip("/")


# The marketing site's own pages. The app still renders them (local development, and the edge redirects them away
# from the app's origin), but when the site has its own origin they belong there. One list, shared with the edge
# and checked against the export and the routes: site_pages.json.
SITE_PAGES_FILE = Path(__file__).with_name("site_pages.json")
MARKETING_PATHS = frozenset(json.loads(SITE_PAGES_FILE.read_text(encoding="utf-8"))["pages"])


def _base_context(request: Request, **extra: Any) -> dict:
    from ..auth import policy  # late: the auth package imports the db layer

    ctx = common_context(request.url.path, settings.public_url)
    site = site_url()
    if site:
        ctx["site_url"] = site
        if (request.url.path.rstrip("/") or "/") in MARKETING_PATHS:
            ctx["canonical"] = f"{site}{request.url.path}"
    ctx["request"] = request
    # Google-only sign-in (SAAS_AUTH_GOOGLE_ONLY). Read per request, never a frozen template global; the static
    # export has no request, so its pages keep their plain /login and /signup links.
    ctx["google_only"] = policy.google_only()
    ctx.update(extra)
    return ctx


def _render(request: Request, template: str, status_code: int = 200, **extra: Any):
    return templates.TemplateResponse(request, template, _base_context(request, **extra), status_code=status_code)


# ---- pages --------------------------------------------------------------------------------------

@router.get("/")
def landing(request: Request, db: Session = Depends(get_db)):
    pricing = load_pricing(db, client_country(request))
    return _render(request, "landing.html", **landing_context(pricing, request.query_params.get("ref") or "", db=db))


@router.get("/pricing")
def pricing_page(request: Request, db: Session = Depends(get_db)):
    return _render(request, "pricing.html", **pricing_context(load_pricing(db, client_country(request)), db))


@router.get("/waitlist/thanks")
def waitlist_thanks(request: Request):
    return _render(request, "waitlist_thanks.html", code=(request.query_params.get("code") or "")[:64])


def _legal_page(slug: str):
    def page(request: Request):
        return _render(request, f"legal/{slug}.html", **legal_context(slug))

    page.__name__ = f"legal_{slug}"
    return page


for _slug in LEGAL:
    router.add_api_route(f"/{_slug}", _legal_page(_slug), methods=["GET"])


# The content pages (saas/web/content.py): comparisons, guides, use cases, the Hindi page, the developer docs. The
# app renders them for local work; with the site on its own origin the edge sends them there. Their footers (and
# D's) list them all: content_index, a template global.
from . import content as _content  # noqa: E402

templates.env.globals["content_index"] = _content.index()


def _content_page(path: str, template: str):
    def page(request: Request):
        from ..templating import asset

        return _render(request, template, **_content.page_context(
            path, brand=settings.brand_name, public_url=site_url() or settings.public_url, static=False,
            with_media=True, static_dir=STATIC_DIR, asset=asset))

    page.__name__ = "content_" + (path.strip("/").replace("/", "_").replace("-", "_") or "home")
    return page


for _path, (_template, _group, _label) in _content.PAGES.items():
    router.add_api_route(_path.rstrip("/"), _content_page(_path, _template), methods=["GET"])


@router.get("/styleguide")
def styleguide(request: Request):
    """Every component on one page, for building and reviewing screens. Not served in production."""
    if settings.is_prod:
        return _render(request, "errors/404.html", status_code=404)
    return _render(request, "styleguide.html")


# ---- icons, share image, crawlers ---------------------------------------------------------------

@router.get("/favicon.ico")
def favicon():
    return FileResponse(STATIC_DIR / "icons" / "favicon.ico", media_type="image/x-icon",
                        headers={"Cache-Control": "public, max-age=604800"})


def manifest_body(brand: str) -> dict:
    return {
        "name": brand,
        "short_name": brand,
        "start_url": "/",
        "display": "standalone",
        "background_color": "#f4f4f0",
        "theme_color": "#f4f4f0",
        "icons": [
            {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
            {"src": "/static/icons/icon-maskable-512.png", "sizes": "512x512", "type": "image/png",
             "purpose": "maskable"},
        ],
    }


@router.get("/site.webmanifest")
def manifest():
    return Response(json.dumps(manifest_body(settings.brand_name)), media_type="application/manifest+json")


def robots_txt(public_url: str) -> str:
    """Every crawler, the AI assistants by name, may read the marketing pages; the app's paths stay closed (seo.py)."""
    from . import seo

    return seo.robots_txt(public_url)


# With the marketing site on its own origin (SAAS_SITE_URL), this origin is the app only: nothing here is for a
# search engine, and the site's own robots.txt and sitemap.xml describe the pages that are.
APP_ONLY_ROBOTS = "User-agent: *\nDisallow: /\n"


@router.get("/robots.txt")
def robots():
    if site_url():
        return PlainTextResponse(APP_ONLY_ROBOTS)
    return PlainTextResponse(robots_txt(settings.public_url))


def sitemap_xml(public_url: str, paths: list[str], lastmod: dict[str, str] | None = None) -> str:
    from . import seo

    return seo.sitemap_xml(public_url, paths, lastmod)


@router.get("/sitemap.xml")
def sitemap():
    if site_url():
        raise HTTPException(status_code=404)  # the site serves the sitemap; this origin lists nothing
    xml = sitemap_xml(settings.public_url, ["/", "/pricing", *(f"/{s}" for s in LEGAL),
                                            *(p.rstrip("/") for p in _content.PAGES)])
    return Response(xml, media_type="application/xml")


@lru_cache(maxsize=4)
def og_png(brand: str, title: str = "") -> bytes:
    """The 1200x630 share card, drawn from the configured brand name so a rename needs no new asset. With a title (a
    page's own card, Latin script only), the title takes the headline's place, its last line marked as the headline's."""
    from PIL import Image, ImageDraw, ImageFont  # lazy: only social crawlers ask for this

    font_path = str(STATIC_DIR / "fonts" / "archivo-latin-wdth-normal.woff2")
    mono_path = str(STATIC_DIR / "fonts" / "ibm-plex-mono-latin-500-normal.woff2")

    def face(size: int, weight: int, width: int) -> ImageFont.FreeTypeFont:
        f = ImageFont.truetype(font_path, size)
        f.set_variation_by_axes([weight, width])
        return f

    img = Image.new("RGB", (1200, 630), "#f4f4f0")
    draw = ImageDraw.Draw(img)
    draw.text((72, 64), brand, font=face(44, 850, 68), fill="#111111")
    if title:
        for size in (96, 84, 72, 64, 56):  # the largest that fits between the logo and the footer line
            headline, step, lines = face(size, 800, 72), round(size * 1.15), [""]
            for word in title.split():
                trial = f"{lines[-1]} {word}".strip()
                if lines[-1] and draw.textlength(trial, font=headline) > 1056:
                    lines.append(word)
                else:
                    lines[-1] = trial
            if len(lines) * step <= 280 and all(draw.textlength(line, font=headline) <= 1056 for line in lines):
                break
        top = 230
    else:
        headline, lines, step, top = face(112, 800, 72), ["Shorts that end", "where the sentence ends."], 120, 170
    for i, line in enumerate(lines):
        if i == len(lines) - 1:
            box = draw.textbbox((72, top + i * step), line, font=headline)
            draw.rectangle((box[0] - 10, box[1] - 8, box[2] + 10, box[3] + 12), fill="#ffe500")
        draw.text((72, top + i * step), line, font=headline, fill="#111111")
    mono = ImageFont.truetype(mono_path, 26)
    draw.text((72, 520), "Long video in. Finished vertical clips out. Priced per source minute.", font=mono,
              fill="#45453f")
    # The logo's mark, as on the favicon (saas/web/icons.py): the strip in the card's ink, the blade red.
    from .icons import draw as draw_mark

    img = draw_mark(156, box=1.0, ground=None, ink="#111111", canvas=img.convert("RGBA"), at=(990, 56)).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


@router.get("/og.png")
def og_image():
    return Response(og_png(settings.brand_name), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=86400"})


# The signed-in product and sign-in pages register on this router (Python app only, never exported).
from . import app_pages  # noqa: E402,F401
