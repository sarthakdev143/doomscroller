"""The marketing site's content pages: comparisons, guides, use cases, the Hindi page and the developer docs.

Nothing on these pages is typed in twice:
- our prices come from saas/billing/seed_catalog.json (the same numbers /pricing and the home page show, through
  redesign.d_context and the same formatting), the free tier from the catalog's free plan, the upload cap from
  routes.upload_limits (the catalog capped by SAAS_MAX_UPLOAD_MB), the link sources from config, the posting times
  from saas/jobs/schedule.py, the API's limits from the job options model;
- every competitor figure is copied from docs/saas/competitive-analysis-2026-11.md (research of 30 November 2026,
  each source fetched again on 2 December 2026: the memo's "Re-check" section) with the source tag the memo gives it;
  tests/saas/test_web_content.py checks each figure against the memo and each tag's URL against the memo's Sources
  list. A tool's price is its whole range, yearly billing included, so ours is never set against their dearest plan;
- what Hindi clips get is read from the clipper itself (hindi_word_captions), so the copy changes when the clipper
  does; the languages clipped, and how many, from its registry (app/clipper/languages.py, redesign.language_facts).

Markup in the copy below: {name} is a value from ours() (brand, per_minute, ...); [[TAG:words]] is a competitor fact
from the memo, rendered as <span data-src="TAG">words</span> so the tests can tell their figures from ours.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from markupsafe import Markup, escape

from . import policy
from ..billing.catalog import format_amount, on_sale
from ..billing.money import SYMBOLS, format_per_minute

ROOT = Path(__file__).resolve().parents[2]
MEMO = "docs/saas/competitive-analysis-2026-11.md"
MEMO_DATE = "2 December 2026"  # the day every source below was last fetched
SEED_CATALOG = ROOT / "saas" / "billing" / "seed_catalog.json"

# ---- sources ------------------------------------------------------------------------------------------------------
# The memo's tag -> (who, URL, kind). URL is the first one the memo lists for the tag; kind is the memo's own: "own"
# (the vendor's page, fetched), "2nd" (a third party's page, fetched) or "snip" (seen in a search result).
SOURCES = {
    "OP1": ("Opus Clip pricing", "https://www.opus.pro/pricing", "own"),
    "OP2": ("Opus Clip help: plans and credits", "https://help.opus.pro/docs/article/plans-and-credits", "own"),
    "OP3": ("Opus Clip API reference", "https://help.opus.pro/api-reference/overview", "own"),
    "OP4": ("Opus Clip help: video languages", "https://help.opus.pro/docs/article/video-languages-supported", "own"),
    "OP5": ("Opus Clip help: failed tasks", "https://help.opus.pro/docs/article/why-did-my-task-fail-or-processing",
            "own"),
    "OP9": ("Opus Clip help: Hindi", "https://help.opus.pro/docs/article/does-opusclip-support-hindi", "own"),
    "OP20": ("Opus Clip help: refunding a project", "https://help.opus.pro/docs/article/can-i-reprocess-a-project",
             "own"),
    "VZ1": ("Vizard pricing", "https://vizard.ai/pricing", "own"),
    "VZ3": ("Vizard API pricing", "https://docs.vizard.ai/docs/pricing", "own"),
    "VZ4": ("Layer3 Labs: Vizard pricing", "https://www.layer3labs.io/guides/vizard-ai-pricing", "2nd"),
    "VZ6": ("Vizard help: refunds", "https://help.vizard.ai/en/articles/8766984-can-i-request-a-refund", "own"),
    "KL1": ("Klap pricing", "https://klap.app/pricing", "own"),
    "KL3": ("Klap API pricing", "https://docs.klap.app/pricing", "own"),
    "SM1": ("Submagic pricing", "https://www.submagic.co/pricing", "own"),
    "SM2": ("Submagic", "https://www.submagic.co/", "own"),
    "SM5": ("Submagic help: account", "https://care.submagic.co/en/category/account-related-vey66l", "own"),
    "SM8": ("Submagic vs Captions (Hindi)", "https://www.submagic.co/hi/vs/submagic-vs-captions-ai", "snip"),
    "QU1": ("Quso pricing", "https://quso.ai/pricing", "own"),
    "QU2": ("Quso", "https://quso.ai/", "own"),
    "QU4": ("Quso terms of service", "https://quso.ai/terms-of-service", "own"),
    "TS1": ("2short.ai pricing", "https://www.2short.ai/pricing", "own"),
    "TS2": ("2short.ai", "https://www.2short.ai/", "own"),
    "CC1": ("CapCut: long video to Shorts", "https://www.capcut.com/tools/long-video-to-shorts", "own"),
    "CC6": ("FluxNote: CapCut in India", "https://fluxnote.io/guides/capcut-alternative-india", "snip"),
    "YT1": ("YouTube Help: Shorts from your videos", "https://support.google.com/youtube/answer/15824265", "own"),
    "TT2": ("Business Standard: TikTok in India",
            "https://www.business-standard.com/india-news/tiktok-return-india-bytedance-job-openings-gurugram-office-"
            "125083100202_1.html", "snip"),
    "SS1": ("Ssemble pricing", "https://www.ssemble.com/pricing", "own"),
    "WV1": ("WayinVideo pricing", "https://wayin.ai/pricing/", "own"),
    "RP1": ("Reap pricing", "https://reap.video/pricing", "own"),
    "FX1": ("FRED: Indian rupees to one US dollar", "https://fred.stlouisfed.org/series/DEXINUS", "own"),
}
# How the sources list names each kind.
KINDS = {"own": "their own page", "2nd": "a third-party page", "snip": "a search result"}

# ---- what Hindi clips get ------------------------------------------------------------------------------------------
# Hindi clips get word-by-word captions only when Sarvam returns per-word timings for the speech (team/captions:
# standalone.py `timed = languages.word_timed(transcript)`), and nobody has yet checked that against a live
# Sarvam reply. The owner flips this to True once the stt-eval workflow (language hi) confirms Sarvam's per-word timings on
# real Hindi speech; until then the pages state only what is guaranteed: line captions (the hook and summary lines)
# on every Hindi clip, never word by word. This is the one place the claim is decided.
HINDI_WORD_CAPTIONS_VERIFIED = False


def hindi_word_captions() -> bool:
    """Whether the pages may say Hindi clips are captioned word by word (HINDI_WORD_CAPTIONS_VERIFIED)."""
    return bool(HINDI_WORD_CAPTIONS_VERIFIED)


_HI_NAMES = {"English": "अंग्रेज़ी", "Hindi": "हिंदी"}  # the registry's names as the Hindi page writes them


def hindi_copy() -> dict:
    """The caption and Hindi lines every page uses, in English and in Hindi, from the language registry
    (redesign.language_facts: how many languages, which are word by word) and HINDI_WORD_CAPTIONS_VERIFIED.
    Verified: Hindi word by word in Devanagari. Not yet: Hindi gets line captions, its hook and summary lines on
    screen in Hindi, and no page says word by word for it."""
    from .redesign import language_facts

    lang = language_facts()
    word, others, extra = lang["word"], lang["count"] - lang["word_count"], lang["translated"]
    more = f"; translated captions in up to {extra} more per Short" if extra else ""
    hi_more = f"; हर Short के अनुवादित कैप्शन {extra} और भाषाओं तक" if extra else ""
    shared = {
        "captions": f"{lang['count']} languages; word by word in {_and(word)}, line captions in the other {others}{more}",
        "captions_tail": f"{lang['count']} languages: {_and(word)} word by word, the other {others} with line captions",
        "hi_captions": (f"{lang['count']} भाषाएँ; {' और '.join(_HI_NAMES.get(n, n) for n in word)} में शब्द-दर-शब्द, "
                        f"बाकी {others} में लाइन कैप्शन{hi_more}"),
    }
    if hindi_word_captions():
        return {
            "word": True,
            "row": "Clipped from the Hindi speech and captioned word by word in Devanagari",
            "line": "picks the moments from the Hindi speech itself and captions every word in Devanagari",
            "hi_line": "हिंदी क्लिप में हर शब्द का कैप्शन देवनागरी में आता है।",
            **shared,
        }
    return {
        "word": False,
        "row": "Clipped from the Hindi speech, with line captions: the hook and summary lines on screen in Hindi",
        "line": ("picks the moments from the Hindi speech itself and gives them line captions: the hook and summary "
                 "lines on screen in Hindi"),
        "hi_line": "हिंदी क्लिप पर लाइन कैप्शन आते हैं: हुक और सारांश की लाइनें स्क्रीन पर हिंदी में।",
        **shared,
    }


# ---- our facts -----------------------------------------------------------------------------------------------------
# The caption looks a job can ask for (saas/jobs/service.py CAPTION_STYLES), with the labels the app's picker shows
# (app/clipper/caption_styles.py); tests/saas/test_web_content.py keeps all three in step.
CAPTION_STYLE_LABELS = {"bold": "Bold", "minimal": "Minimal", "karaoke": "Karaoke", "pop": "Pop", "boxed": "Boxed",
                        "twotone": "Two-tone"}
_COUNTS = {2: "Two", 3: "Three", 4: "Four", 5: "Five", 6: "Six", 7: "Seven", 8: "Eight", 9: "Nine", 10: "Ten"}


def site_currency(currency: str | None = None) -> str:
    """The currency a page is priced in: the one asked for, else SAAS_DEFAULT_CURRENCY (USD). The export renders every
    page in each of SITE_CURRENCIES; the edge serves India the rupee copy (edge/functions/_middleware.js)."""
    from ..config import settings  # late: the export imports this module before its environment is set

    return (currency or settings.default_currency).upper()


SITE_CURRENCIES = ("USD", "INR")  # the site's root pages, then /inr/ (India)
# FRED DEXINUS, 20 November 2026 [FX1]: every rival figure is converted at it, both ways, and nothing else is.
INR_PER_USD = 92.67


def money(major: float, currency: str) -> str:
    """A rival's price per minute in a page's currency, written as ours is (billing/money.format_per_minute): rupees
    to the paisa, dollars to a hundredth of a cent."""
    if currency == "INR":
        return f"₹{major:.2f}"
    return f"{SYMBOLS.get(currency, currency + ' ')}{major:.4f}"


def rival_value(inr: float, currency: str) -> float:
    """A rival chart's figure (kept in rupees, as the memo's table gives them) in `currency`."""
    return inr if currency == "INR" else inr / INR_PER_USD


def _catalog(path: Path = SEED_CATALOG) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def price_rows(catalog: dict | None = None, currency: str | None = None) -> dict:
    """Packs and monthly plans as /pricing shows them (published, default tier, in `currency`), each with its price per
    minute; the cheapest and dearest minute among them."""
    cat = catalog or _catalog()
    currency = site_currency(currency)
    prices = {(p["item_kind"], p["item_slug"], p["interval"]): p["amount_minor"] for p in cat["prices"]
              if p["currency"] == currency and p.get("tier", "default") == "default"}
    packs = []
    for k in sorted((k for k in cat["packs"] if k.get("published")), key=lambda k: k.get("sort", 0)):
        minor = prices[("pack", k["slug"], "once")]
        packs.append({"name": k["name"], "price": format_amount(minor, currency), "minutes": f"{k['credits']:,}",
                      "per_minute": format_per_minute(minor, k["credits"], currency), "value": minor / k["credits"]})
    plans = []
    for p in sorted((p for p in cat["plans"] if p.get("public") and p.get("published") and on_sale(p["slug"])),
                    key=lambda p: p["sort"]):
        minor = prices[("plan", p["slug"], "month")]
        plans.append({"name": p["name"], "price": format_amount(minor, currency), "minutes": f"{p['monthly_credits']:,}",
                      "per_minute": format_per_minute(minor, p["monthly_credits"], currency),
                      "value": minor / p["monthly_credits"],
                      "max_source_minutes": int(p["features"]["max_source_minutes"]),
                      "autopilot": int(p["features"].get("autopilot_channels") or 0),
                      "autopilot_daily": int(p["features"].get("autopilot_daily_posts") or 0)})
    rows = packs + plans
    lo, hi = min(rows, key=lambda r: r["value"]), max(rows, key=lambda r: r["value"])
    free = next(p for p in cat["plans"] if p["slug"] == "free")["features"]
    return {"packs": packs, "plans": plans, "lo": lo["per_minute"], "hi": hi["per_minute"],
            "free": {"shorts": int(free["free_grant_shorts"]), "minutes": int(free["free_grant_minutes"]),
                     "max_source_minutes": int(free["max_source_minutes"])}}


def _and(items: list[str]) -> str:
    return ", ".join(items[:-1]) + " and " + items[-1] if len(items) > 1 else "".join(items)


def _hours(minutes: int) -> str:
    return f"{minutes // 60} hours" if minutes % 60 == 0 else f"{minutes} minutes"


def _caption_styles() -> tuple[str, ...]:
    from ..jobs.service import CAPTION_STYLES

    return tuple(CAPTION_STYLES)


def job_limits() -> dict:
    """The job options' ranges, read from the model the API validates with (saas/jobs/service.py JobOptions)."""
    from ..jobs.service import JobOptions

    def bounds(name: str) -> tuple[int, int]:
        meta = JobOptions.model_fields[name].metadata
        lo = next(m.ge for m in meta if hasattr(m, "ge"))
        hi = next(m.le for m in meta if hasattr(m, "le"))
        return int(lo), int(hi)

    fields = JobOptions.model_fields
    return {"clip_seconds": bounds("max_clip_seconds"),
            "clips_default": fields["clips"].default, "clip_seconds_default": fields["max_clip_seconds"].default,
            "language": list(fields["language"].annotation.__args__),
            "layout": list(fields["layout"].annotation.__args__)}


def cheapest(currency: str | None = None) -> dict:
    """The one ground for "the lowest of the tools here", in `currency`: every item on sale (each pack, each plan at
    its monthly price) against the lowest price per minute of any tool we chart (RIVALS' charts and PRICE_ONLY, each
    at its best). `holds` only when every item is below it; tests/saas/test_web_cheapest.py fails when one is not."""
    currency = site_currency(currency)
    rows = price_rows(currency=currency)
    theirs = [(f"{r['name']} {label}", v) for r in RIVALS.values() for label, v, _t in r["chart"]]
    theirs += [(f"{name} {label}", v) for name, label, v, _t in PRICE_ONLY]
    rival, inr = min(theirs, key=lambda x: x[1])
    best = rival_value(inr, currency)
    items = [{"name": r["name"], "per_minute": r["per_minute"], "value": r["value"] / 100}
             for r in rows["packs"] + rows["plans"]]
    return {"currency": currency, "rival": rival, "rival_value": best, "rival_per_minute": money(best, currency),
            "items": items, "holds": all(i["value"] < best for i in items)}


def ours(*, static: bool, currency: str | None = None) -> dict:
    """Every fact about the product the content pages state, from the catalog, config and code, priced in
    `currency` (site_currency)."""
    from ..config import settings
    from ..jobs import package, schedule
    from ..jobs.service import highlights_terms
    from . import redesign, routes

    currency = site_currency(currency)
    rows = price_rows(currency=currency)
    cheap = cheapest(currency)
    d = redesign.d_context(routes.STATIC_DIR, lambda u: u, currency)
    uploads = routes.upload_limits()
    upload = uploads["free"] if uploads["same"] else f"{uploads['free']} free, {uploads['paid']} on paid plans"
    sources = routes._source_names()
    plans = rows["plans"]
    rules = schedule.RULES
    examples = [redesign.d_quote(m, d["price"]) for m in (10, 30, 60, 120)]
    links = routes.api_links(static)
    limits = job_limits()
    return {
        "per_minute": d["per_minute"],  # the home page's price: the cheapest published pack's minute
        "best_pack": min(rows["packs"], key=lambda r: r["value"])["minutes"] + "-minute",
        "best_plan": min(plans, key=lambda r: r["value"])["name"],
        "lo": rows["lo"], "hi": rows["hi"],
        "packs": rows["packs"], "plans": plans,
        "pack_from": rows["packs"][0]["price"], "pack_from_minutes": rows["packs"][0]["minutes"],
        "free_shorts": rows["free"]["shorts"], "free_minutes": rows["free"]["minutes"],
        "free_source": rows["free"]["max_source_minutes"],
        "longest": {p["name"]: _hours(p["max_source_minutes"]) for p in plans},
        "longest_min": _hours(min(p["max_source_minutes"] for p in plans)),
        "longest_max": _hours(max(p["max_source_minutes"] for p in plans)),
        "longest_plan": max(plans, key=lambda p: p["max_source_minutes"])["name"],
        "longest_text": _and([f"{_hours(p['max_source_minutes'])} on {p['name']}" for p in plans]),
        "multiplier": int(settings.finished_minute_multiplier),
        "upload": upload, "upload_max": uploads["paid"],
        "upload_hi": (f"{uploads['free']} तक" if uploads["same"] else
                      f"{uploads['free']} तक (पेड प्लान पर {uploads['paid']} तक)"),
        "sources": sources, "sources_count": len(sources),
        "sources_text": _and(sources),
        "sources_text_hi": ", ".join(sources[:-1]) + " और " + sources[-1] if len(sources) > 1 else "".join(sources),
        "retention_days": int(settings.clip_retention_days),
        "rerenders": int(settings.rerender_free_per_clip),
        "rate_per_minute": int(settings.api_rate_per_minute),
        "link_ttl_minutes": int(settings.signed_url_ttl_s) // 60,
        "examples": examples,
        "currency": currency, "inr": currency == "INR",
        # the copy's money words: rupees on India's pages, nothing to say about dollars on everyone else's
        "billed": ", billed in rupees" if currency == "INR" else "",
        "billed_in": "Rupees" if currency == "INR" else "US dollars",
        "in_rupees": " in rupees" if currency == "INR" else "",
        "or_rupees": ", or want to pay in rupees" if currency == "INR" else "",
        "bills": " bills in rupees," if currency == "INR" else "",
        "cheapest": cheap,
        # the price in a sentence: a dollar minute is a fraction of a cent, which reads like a typo, so it is "under
        # 1¢" while every item on sale is; the exact figure stays in the bars and tables
        "per_minute_said": ("under 1¢" if currency == "USD" and all(i["value"] < 0.01 for i in cheap["items"])
                            else d["per_minute"]),
        # no cap on Shorts per video (team/no-clip-cap): the line under the price, from the same rule as the home page
        "more": d["more"],
        "guard_seconds": int(settings.seconds_per_short_guard),
        "schedule": {k: {"label": v["label"], "weekday": v["weekday"], "weekend": v["weekend"]}
                     for k, v in rules.items()},
        "api_base": links["api_base"], "mcp_url": links["mcp_url"], "api_is_placeholder": links["api_is_placeholder"],
        "hindi": hindi_copy(),
        "languages": d["languages"],  # the engine's registry (redesign.language_facts)
        "memo_date": MEMO_DATE,
        "caption_styles_text": _and([CAPTION_STYLE_LABELS[n] for n in _caption_styles()]),
        "caption_styles_count": _COUNTS.get(len(_caption_styles()), str(len(_caption_styles()))),
        "limits": limits,
        # the publish package's limits per platform (saas/jobs/package.py)
        "pkg": {"yt_title": package.YT_TITLE_MAX, "yt_desc": f"{package.YT_DESC_MAX:,}",
                "yt_tags_chars": package.YT_TAGS_MAX_CHARS, "yt_tags": 15,
                "ig_caption": f"{package.IG_CAPTION_MAX:,}", "ig_hashtags": package.IG_HASHTAGS_MAX,
                "tt_caption": f"{package.TT_CAPTION_MAX:,}", "tt_hashtags": package.TT_HASHTAGS_MAX},
        "lead_minutes": int(schedule.MIN_LEAD.total_seconds() // 60),
        "clip_lo": limits["clip_seconds"][0], "clip_hi": limits["clip_seconds"][1],
        # Long highlights (saas/jobs/service.py): a highlights video costs exactly the minutes sent
        "highlights": {**highlights_terms(), "examples": [(m, redesign.d_amount(m, d["price"])) for m in (60, 120, 180)]},
    }


# ---- the copy's markup ---------------------------------------------------------------------------------------------

_THEIRS = re.compile(r"\[\[([A-Z]+\d+):(.+?)\]\]")
_FIELD = re.compile(r"\{([a-z_]+)\}")


# A dollar figure's rupee conversion: "(about ₹4.48)", "(₹4.48 to ₹9.27)" inside a figure, ", about [[TAG:₹...]]" after
# one. Pages priced in dollars leave it out (localised); a rupee-only figure (Submagic's ₹799) stays as its page gives it.
_RUPEE_ASIDE = re.compile(r",? about \[\[[A-Z]+\d+:₹[^\]]*\]\]|\s*\((?:about )?₹[\d.,]+(?: to ₹[\d.,]+)?\)")


def _localised(text: str, facts: dict) -> str:
    return text if facts.get("inr", True) else _RUPEE_ASIDE.sub("", text)


def rich(text: str, facts: dict) -> Markup:
    """Copy with {field} filled from our facts and [[TAG:words]] marked as the memo's, everything else escaped."""
    text = _localised(text, facts)

    def field(m: re.Match) -> str:
        value = facts[m.group(1)]
        return str(value)

    out: list[str] = []
    pos = 0
    for m in _THEIRS.finditer(text):
        out.append(str(escape(_FIELD.sub(field, text[pos:m.start()]))))
        tag = m.group(1)
        if tag not in SOURCES:
            raise KeyError(f"unknown source tag {tag}")
        out.append(f'<span class="ct-their" data-src="{tag}">{escape(_FIELD.sub(field, m.group(2)))}</span>')
        pos = m.end()
    out.append(str(escape(_FIELD.sub(field, text[pos:]))))
    return Markup("".join(out))


def plain(text: str, facts: dict) -> str:
    """The same copy as text (titles and descriptions, which carry no markup)."""
    return _FIELD.sub(lambda m: str(facts[m.group(1)]), _THEIRS.sub(lambda m: m.group(2), _localised(text, facts)))


def tags_in(*texts: str) -> list[str]:
    found: list[str] = []
    for text in texts:
        for tag in _THEIRS.findall(text):
            if tag[0] not in found:
                found.append(tag[0])
    return found


# ---- the alternatives ----------------------------------------------------------------------------------------------
# A line that holds only while Hindi clips have no word captions (hindi_word_captions) starts with this.
UNCAPTIONED = "?uncaptioned:"
# A line only India's pages (priced in rupees) carry starts with this.
INR_ONLY = "?inr:"

# Rows of the at-a-glance table: our side, from our facts. A rival lists only the rows the memo verifies for it.
OUR_ROWS = {
    "price": ("Price per minute of video", "{lo} to {hi}, on a pack or a plan"),
    "cost": ("Price", "{per_minute} a minute of video; packs from {pack_from}"),
    "free": ("Free to try", "Your first {free_shorts} Shorts or {free_minutes} minutes of video, once, watermarked"),
    "hindi": ("Hindi videos", "{hindi_row}"),
    "captions": ("Captions", "{hindi_captions}"),
    "styles": ("Caption look", "{caption_styles_count} styles, chosen per job: {caption_styles_text}"),
    "layouts": ("Framing", "A wide shot kept whole over a dimmed copy of itself, zoomed on whoever is talking"),
    "editing": ("The cut", "Whole sentences; filler, stutters and pauses taken out (English)"),
    "broll": ("B-roll", "Stock footage, only where the speaker names something it can show"),
    "posting": ("Posting", "A ready package for YouTube Shorts, Reels and TikTok: title, description, hashtags, "
                           "thumbnail and three suggested times"),
    "links": ("Sources", "Links from {sources_count} sites, or a file up to {upload}"),
    "upload": ("Biggest upload", "{upload}"),
    "longest": ("Longest video", "{free_source} minutes free; {longest_min} to {longest_max} on a plan"),
    "formats": ("Output", "9:16 at 1080 × 1920 for Shorts, Reels and TikTok; 1:1, 4:5 and 16:9 when you ask"),
    "api": ("API and MCP", "Both, on every paid plan"),
    "refunds": ("Refunds", f"{policy.NO_REFUNDS} {policy.FAILED_JOB}"),
    "billing": ("Billing", "Packs that never expire, or monthly plans"),
    "currency": ("Billed in", "{billed_in}"),
    "india": ("In India", "Works in India, in the browser; billed in rupees"),
}

RIVALS: dict[str, dict] = {
    "opus-clip": {
        "name": "Opus Clip",
        "title": "Opus Clip alternative with Hindi, priced by the minute",
        "description": "{brand} and Opus Clip side by side: price per minute of video, Hindi videos, refunds, "
                       "posting and captions, every figure linked to its source.",
        "h1": "An Opus Clip alternative at {per_minute} a minute.",
        "answer": "{brand} turns a long video into captioned vertical Shorts the way Opus Clip does, for {per_minute} "
                  "a minute of video against [[OP1:$0.048 a minute (about ₹4.48)]] on Opus Clip's lowest, Pro billed "
                  "yearly. It also clips Hindi videos, which [[OP9:Opus Clip does not support]]. Opus Clip is ahead "
                  "on posting straight to platforms, caption languages, a free allowance every month, and refunds.",
        "rows": {
            "price": ("[[OP1:$0.048 to $0.100 (₹4.48 to ₹9.27)]]", ["OP1", "OP2"]),
            "free": ("[[OP1:60 credits a month, watermarked]]", ["OP1"]),
            "hindi": ("[[OP9:Not supported]]", ["OP9"]),
            "captions": ("[[OP4:25+ languages, many in beta]]", ["OP4"]),
            "styles": ("[[OP1:Caption templates]]", ["OP1"]),
            "broll": ("[[OP1:AI B-roll]]", ["OP1"]),
            "posting": ("[[OP1:Straight to YouTube, TikTok and Instagram; nine platforms and a scheduler on Pro]]",
                        ["OP1"]),
            "upload": ("[[OP1:10 GB; 30 GB on Pro]]", ["OP1"]),
            "api": ("[[OP1:Limited API access on Pro, the full API on Business, and an MCP server]]", ["OP1"]),
            "refunds": ("[[OP5:Credits back when a job fails or runs over 90 minutes]]; [[OP20:on Pro, a project's "
                        "credits back within 14 days if no clip was downloaded]]", ["OP5", "OP20"]),
            "currency": ("[[OP1:US dollars]]", ["OP1"]),
        },
        "prices": [
            ("Starter", "[[OP1:$15 a month]]", "[[OP2:150 minutes]]", "[[OP1:$0.100]]", "[[OP1:₹9.27]]", ["OP1", "OP2"]),
            ("Pro", "[[OP1:$29 a month]]", "[[OP2:300 minutes]]", "[[OP1:$0.097]]", "[[OP1:₹8.96]]", ["OP1", "OP2"]),
            ("Pro, billed yearly", "[[OP1:$14.50 a month ($174 a year)]]", "[[OP1:3,600 minutes a year]]",
             "[[OP1:$0.048]]", "[[OP1:₹4.48]]", ["OP1", "OP2"]),
        ],
        "chart": [("Starter", 9.27, "OP1"), ("Pro", 8.96, "OP1"), ("Pro, yearly", 4.48, "OP1")],
        "them": [
            "post straight to YouTube, TikTok and Instagram from the app, on a schedule",
            "want caption templates of your own, or captions in one of 25+ languages",
            "send files bigger than {upload_max}",
            "want a whole batch back in minutes rather than half an hour",
            "want a free allowance every month, or the option of a refund on Pro",
        ],
        "us": [
            "make videos in Hindi{or_rupees}",
            "post a few Shorts a week and would rather buy minutes than a plan: packs never expire",
            "want every Short to start and end on a whole sentence, with the filler taken out",
            "want the full API and an MCP server on the cheapest paid plan",
        ],
        "faq": [
            ("Is there a cheaper alternative to Opus Clip?",
             "Yes. {brand} costs {per_minute} a minute of video on its {best_pack} pack and {lo} on the {best_plan} "
             "plan. Opus Clip's plans work out at [[OP1:$0.048 to $0.100 a minute]], about "
             "[[OP1:₹4.48 to ₹9.27]], the lowest on Pro billed yearly."),
            ("Does Opus Clip support Hindi?",
             "No. Its help centre says [[OP9:OpusClip does not support Hindi at this time]]. {brand} "
             "{hindi_line}."),
            ("What happens to my credits if a job fails?",
             "On {brand} they go back to your balance by themselves, and a job you cancel costs nothing; past that, "
             "{brand}'s purchases are final. Opus Clip [[OP5:gives credits back for jobs that fail or run over 90 "
             "minutes]], and on Pro [[OP20:you can refund a project's credits within 14 days if you haven't "
             "downloaded a clip]]."),
            ("Can I post to YouTube from {brand}?",
             "You post each Short yourself, with everything ready: a title, description and hashtags for YouTube "
             "Shorts, Instagram Reels and TikTok, a thumbnail, and three suggested times for each. Opus Clip "
             "[[OP1:posts for you and schedules on Pro]]."),
            ("Do both have an API and an MCP server?",
             "Yes. {brand} includes both on every paid plan. Opus Clip has "
             "[[OP1:limited API access on Pro, the full API on Business, and an MCP server]]."),
            ("Is there a free plan?",
             "Your first {free_shorts} Shorts or {free_minutes} minutes of video are free, with a watermark. "
             "Opus Clip gives [[OP1:60 credits a month, watermarked]]."),
        ],
    },
    "vizard": {
        # Vizard's paid prices are second-hand in the memo and listed as unverified there, so none is stated.
        "name": "Vizard",
        "title": "Vizard alternative: free plan, posting, uploads and refunds",
        "description": "{brand} and Vizard side by side: the free plan, posting, uploads, the API and refunds, every "
                       "figure linked to its source.",
        "h1": "A Vizard alternative at {per_minute} a minute.",
        "answer": "{brand} turns a long video into captioned vertical Shorts like Vizard, for {per_minute} a minute "
                  "of video{billed}, with packs that never expire. Vizard is ahead on posting to six "
                  "platforms, team seats and very large uploads; {brand} cuts every Short on whole sentences and "
                  "gives a failed job's credits back by itself.",
        "rows": {
            "free": ("[[VZ1:60 minutes a month, at 720p, no watermark]]", ["VZ1"]),
            "styles": ("[[VZ1:A brand kit on every plan]]", ["VZ1"]),
            "posting": ("[[VZ1:Straight to six platforms, with a scheduler]]", ["VZ1"]),
            "upload": ("[[VZ1:1 GB free; 30 GB paid]]", ["VZ1"]),
            "longest": ("[[VZ1:60 minutes free; 10 hours paid]]", ["VZ1"]),
            "api": ("[[VZ3:An API on every paid plan]]", ["VZ3"]),
            "refunds": ("[[VZ6:Within 7 days of purchase, if unused]]", ["VZ6"]),
        },
        "prices": [],
        "chart": [],
        "them": [
            "post to six platforms from the app, on a schedule",
            "want a free allowance every month, or a refund window",
            "work in a team, with a seat each",
            "upload files of many gigabytes, or videos up to 10 hours",
            "want captions translated into other languages",
        ],
        "us": [
            "want to pay by the minute{in_rupees}, with packs that never expire",
            "make videos in Hindi",
            "want a failed job's credits back without asking",
            "want every Short to start and end on a whole sentence",
        ],
        "faq": [
            ("How much does {brand} cost?",
             "{per_minute} a minute of video on a pack, from {pack_from} for {pack_from_minutes} minutes that never "
             "expire, or {lo} a minute on a plan. Your first {free_shorts} Shorts or {free_minutes} minutes of video "
             "are free."),
            ("Does Vizard refund unused credits?",
             "Vizard refunds [[VZ6:a request made within 7 days of purchase, if you haven't used it]]. {brand}'s "
             "purchases are final, but a failed or cancelled job puts its credits back by itself, and packs never "
             "expire, so unused minutes wait for your next video."),
            ("Can I post to YouTube from {brand}?",
             "You post each Short yourself, with its title, description, hashtags, thumbnail and three suggested "
             "times ready. Vizard [[VZ1:posts to six platforms and schedules]]."),
            ("Is there a free plan?",
             "Your first {free_shorts} Shorts or {free_minutes} minutes of video are free, with a watermark. Vizard "
             "gives [[VZ1:60 minutes a month at 720p]]."),
            ("Does {brand} have an API?",
             "Yes, a REST API and an MCP server, both on every paid plan. Vizard has "
             "[[VZ3:an API on every paid plan]]."),
        ],
    },
    "klap": {
        "name": "Klap",
        "title": "Klap alternative priced by the minute, not the clip",
        "description": "{brand} and Klap side by side: price per minute of video, the API's price, layouts, posting "
                       "and captions, every figure linked to its source.",
        "h1": "A Klap alternative at {per_minute} a minute.",
        "answer": "{brand} turns a long video into captioned vertical Shorts like Klap, but charges by the minute of "
                  "video instead of by the clip: {per_minute} a minute, against [[KL1:$0.025 to $0.077 a minute "
                  "(about ₹2.34 to ₹7.17)]] on Klap's plans, counted as 8 clips from a 30-minute video. Klap is ahead "
                  "on posting straight to platforms, post analytics and caption languages.",
        "rows": {
            "price": ("[[KL1:$0.025 to $0.077 (₹2.34 to ₹7.17)]], counted as 8 clips per 30-minute video", ["KL1"]),
            "free": ("[[KL1:One video, no download]]", ["KL1"]),
            "captions": ("[[KL1:99+ languages]]", ["KL1"]),
            "styles": ("[[KL1:Animated caption styles]]", ["KL1"]),
            "layouts": ("[[KL1:Active-speaker reframing]]", ["KL1"]),
            "broll": ("[[KL1:B-roll]]", ["KL1"]),
            "posting": ("[[KL1:Straight to five platforms, with a scheduler]]", ["KL1"]),
            "longest": ("[[KL1:3 hours]]", ["KL1"]),
            "api": ("[[KL3:An API priced per use]]", ["KL3"]),
            "currency": ("[[KL1:US dollars]]", ["KL1"]),
        },
        "prices": [
            ("Basic", "[[KL1:$29 a month]]", "[[KL1:100 clips]]", "[[KL1:$0.077]]", "[[KL1:₹7.17]]", ["KL1"]),
            ("Basic, billed yearly", "[[KL1:$14.50 a month]]", "[[KL1:100 clips]]", "[[KL1:$0.039]]",
             "[[KL1:₹3.58]]", ["KL1"]),
            ("Pro+, billed yearly", "[[KL1:$94.50 a month]]", "[[KL1:1,000 clips]]", "[[KL1:$0.025]]",
             "[[KL1:₹2.34]]", ["KL1"]),
            ("API", "[[KL3:$0.44 per video, $0.32 per Short, $0.48 per export]]", "[[KL3:per use]]",
             "[[KL3:$0.228]]", "[[KL3:₹21.13]]", ["KL3"]),
        ],
        "chart": [("Basic", 7.17, "KL1"), ("Basic, yearly", 3.58, "KL1"), ("Pro+, yearly", 2.34, "KL1"),
                  ("API", 21.13, "KL3")],
        "them": [
            "want post analytics and unlimited social accounts",
            "post to five platforms from the app, on a schedule",
            "caption in one of 99+ languages",
            "work with videos up to three hours long",
        ],
        "us": [
            "would rather pay for the video's minutes than for each clip",
            "use an API and want the app's price per minute there too",
            "make videos in Hindi{or_rupees}",
            "want every Short to start and end on a whole sentence",
        ],
        "faq": [
            ("How much does Klap cost per minute?",
             "Klap prices by the clip. Counted as 8 clips from a 30-minute video, its plans work out at "
             "[[KL1:$0.025 to $0.077 a minute]], about [[KL1:₹2.34 to ₹7.17]]. {brand} is {per_minute} a minute "
             "of video on a pack and {lo} on a plan, and the price stays the same for more Shorts until together "
             "they run longer than a third of the video."),
            ("How much is Klap's API?",
             "Klap's API [[KL3:costs $0.44 per video, $0.32 per Short and $0.48 per export]], about "
             "[[KL3:$0.228 a minute]] for a 30-minute video cut into 8 Shorts. {brand}'s API comes with a monthly "
             "plan and spends the same credits as the app: {lo} to {hi} a minute."),
            ("Does Klap have a free plan?",
             "Klap's free plan is [[KL1:one video, without a download]]. On {brand}, your first {free_shorts} Shorts "
             "or {free_minutes} minutes of video are free to download, with a watermark."),
            ("Can {brand} make split-screen clips?",
             "No. A wide shot stays whole, centred over a dimmed copy of itself, and zooms on whoever is talking. "
             "Klap [[KL1:reframes on the active speaker]] too."),
            ("Can I post to YouTube from {brand}?",
             "You post each Short yourself, with its title, description, hashtags, thumbnail and three suggested "
             "times ready. Klap [[KL1:posts to five platforms and schedules]]."),
        ],
    },
    "submagic": {
        "name": "Submagic",
        "title": "Submagic alternative: price per minute, refunds and Hindi",
        "description": "{brand} and Submagic side by side: price per minute of video{in_rupees}, Hindi, refunds, "
                       "posting and caption styles, every figure linked to its source.",
        "h1": "A Submagic alternative at {per_minute} a minute.",
        "answer": "{brand} turns a long video into captioned vertical Shorts like Submagic, for {per_minute} a minute "
                  "of video. Submagic prices by the video: its plans work out at [[SM1:₹3.70 to ₹5.40 a minute]] "
                  "when each video runs 30 minutes, from [[SM1:₹799 a month for 5 long videos]]. Submagic is ahead "
                  "on {submagic_ahead}; {brand} costs less per minute and gives a failed job's credits back by "
                  "itself.",
        "rows": {
            "price": ("[[SM1:₹3.70 to ₹5.40]], counted as 30-minute videos", ["SM1"]),
            "free": ("[[SM1:A trial, no card]]", ["SM1"]),
            "hindi": ("[[SM8:Hindi among its caption languages]]", ["SM8"]),
            "captions": ("[[SM2:118 languages]]", ["SM2"]),
            "styles": ("[[SM2:Dozens of caption styles]]", ["SM2"]),
            "broll": ("[[SM1:A free library, or Storyblocks]]", ["SM1"]),
            "posting": ("[[SM2:Publishes for you]]", ["SM2"]),
            "api": ("[[SM1:An API, 100 minutes a month on Business]]", ["SM1"]),
            "refunds": ("[[SM5:No refunds]]", ["SM5"]),
            "currency": ("[[SM1:Rupees, on its Indian page]]", ["SM1"]),
        },
        "prices": [
            ("Starter", "[[SM1:₹799 a month]]", "[[SM1:5 videos]]", "[[SM1:$0.058]]", "[[SM1:₹5.33]]", ["SM1"]),
            ("Pro", "[[SM1:₹1,999 a month]]", "[[SM1:15 videos]]", "[[SM1:$0.048]]", "[[SM1:₹4.44]]", ["SM1"]),
            ("Business", "[[SM1:₹5,999 a month]]", "[[SM1:37 videos]]", "[[SM1:$0.058]]", "[[SM1:₹5.40]]", ["SM1"]),
            ("Pro, billed yearly", "[[SM1:₹1,666 a month]]", "[[SM1:15 videos]]", "[[SM1:$0.040]]", "[[SM1:₹3.70]]",
             ["SM1"]),
        ],
        "chart": [("Starter", 5.33, "SM1"), ("Pro", 4.44, "SM1"), ("Business", 5.40, "SM1"), ("Pro, yearly", 3.70, "SM1")],
        "them": [
            UNCAPTIONED + "need Hindi captioned word by word today",
            "want dozens of caption styles to choose from",
            "caption or translate many languages",
            "edit by deleting sentences from the transcript",
            "post straight to platforms from the app",
        ],
        "us": [
            "want to pay for minutes of video, not a set number of videos a month",
            "want a failed or cancelled job's credits back without asking",
            "post a few Shorts a week: packs never expire",
            "want an API and an MCP server on every paid plan",
        ],
        "faq": [
            ("How much does Submagic cost in India?",
             "Submagic shows prices in rupees, from [[SM1:₹799 a month for 5 long videos on Starter]]. Its plans "
             "work out at [[SM1:₹3.70 to ₹5.40 a minute]] when each video runs 30 minutes. {brand} is "
             "{per_minute} a minute of video on a pack and {lo} on a plan."),
            ("Does Submagic caption Hindi?",
             "Yes, [[SM8:Hindi is among its caption languages]]. {brand} {hindi_line}."),
            ("Does Submagic give refunds?",
             "Its help centre says [[SM5:it does not offer refunds]]. On {brand}, a job that fails or that you "
             "cancel puts its credits back by itself, and a clip that is wrong on our side gets its credits back "
             "when you tell us."),
            ("Can I post to YouTube from {brand}?",
             "You post each Short yourself, with its title, description, hashtags, thumbnail and three suggested "
             "times ready. Submagic [[SM2:publishes for you]]."),
            ("Is there an API?",
             "{brand} has a REST API and an MCP server on every paid plan, spending the same credits as the app. "
             "Submagic has [[SM1:an API, with 100 minutes a month on Business]]."),
        ],
    },
    "quso": {
        "name": "Quso",
        "title": "Quso alternative: price per minute, refunds and posting",
        "description": "{brand} and Quso side by side: price per minute of video, the free plan, posting, MCP and "
                       "refunds, every figure linked to its source.",
        "h1": "A Quso alternative at {per_minute} a minute.",
        "answer": "{brand} turns a long video into captioned vertical Shorts like Quso, for {per_minute} a minute "
                  "of video against [[QU1:$0.041 a minute (about ₹3.78)]] on Quso's lowest, Growth billed yearly. "
                  "Quso is ahead on posting to seven platforms, Zoom imports and an MCP server on its free plan; "
                  "{brand}{bills} keeps unused minutes for good and gives a failed job's credits back by "
                  "itself.",
        "rows": {
            "price": ("[[QU1:$0.041 to $0.29]] at full use", ["QU1"]),
            "free": ("[[QU1:75 credits at 720p, watermarked]]", ["QU1"]),
            "captions": ("[[QU1:99 languages]]", ["QU1"]),
            "editing": ("[[QU1:Filler and silence removal on Essential and up]]", ["QU1"]),
            "posting": ("[[QU1:Straight to seven platforms, with a scheduler, on Essential and up]]", ["QU1"]),
            "links": ("[[QU2:Links from 11 sites, Zoom included]]", ["QU2"]),
            "api": ("[[QU1:Works inside Claude and ChatGPT on every plan, free included]]", ["QU1"]),
            "refunds": ("[[QU4:No refunds]]", ["QU4"]),
            "currency": ("[[QU1:US dollars]]", ["QU1"]),
        },
        "prices": [
            ("Lite", "[[QU1:$29 a month]]", "[[QU1:100 credits]]", "[[QU1:$0.29]]", "", ["QU1"]),
            ("Essential", "[[QU1:$39 a month]]", "[[QU1:300 credits]]", "[[QU1:$0.13]]", "", ["QU1"]),
            ("Growth", "[[QU1:$49 a month]]", "[[QU1:600 credits]]", "[[QU1:$0.082]]", "[[QU1:₹7.57]]", ["QU1"]),
            ("Growth, billed yearly", "[[QU1:$24.50 a month ($294 a year)]]", "[[QU1:600 credits]]",
             "[[QU1:$0.041]]", "[[QU1:₹3.78]]", ["QU1"]),
        ],
        "chart": [("Growth", 7.57, "QU1"), ("Growth, yearly", 3.78, "QU1")],
        "them": [
            "import recordings straight from Zoom",
            "post to seven platforms from the app, on a schedule",
            "want an MCP server without paying",
            "see how your posts do, on Growth",
        ],
        "us": [
            "want to pay by the minute{in_rupees}",
            "post a few Shorts a week: packs never expire",
            "make videos in Hindi",
            "want a failed job's credits back without asking",
        ],
        "faq": [
            ("How much does Quso cost per minute?",
             "Quso's credits are about a minute each, so its plans work out at [[QU1:$0.041 to $0.29 a minute]] "
             "at full use, the lowest on Growth billed yearly, about [[QU1:₹3.78]]. {brand} is {per_minute} a minute of video "
             "on a pack and {lo} on a plan."),
            ("Does Quso give refunds?",
             "No: its terms say [[QU4:payments are non-refundable]]. Neither does {brand}, but a failed or cancelled "
             "job puts its credits back by itself."),
            ("Does Quso have an MCP server?",
             "Yes, [[QU1:on every plan, free included]]. {brand} has an MCP server and a REST API on every paid "
             "plan."),
            ("Is there a free plan?",
             "Your first {free_shorts} Shorts or {free_minutes} minutes of video are free, with a watermark. Quso "
             "gives [[QU1:75 credits at 720p, watermarked]]."),
            ("Can I post to YouTube from {brand}?",
             "You post each Short yourself, with its title, description, hashtags, thumbnail and three suggested "
             "times ready. Quso [[QU1:posts to seven platforms on Essential and up]]."),
        ],
    },
    "2short": {
        "name": "2short.ai",
        "title": "2short.ai alternative with minutes that never expire and an API",
        "description": "{brand} and 2short.ai side by side: price per minute of video, billing, captions, sources "
                       "and the API, every figure linked to its source.",
        "h1": "A 2short.ai alternative at {per_minute} a minute.",
        "answer": "{brand} turns a long video into captioned vertical Shorts like 2short.ai, for {per_minute} a "
                  "minute of video. 2short.ai's lowest rate is [[TS1:$0.0166 a minute (about ₹1.54)]] on its "
                  "Premium plan, [[TS1:billed monthly only]]. {brand} sells minutes that never expire as well as "
                  "monthly plans, takes links from {sources_count} sites and uploads, and has an API and an MCP "
                  "server on every paid plan.",
        "rows": {
            "price": ("[[TS1:$0.0166 to $0.033 (₹1.54 to ₹3.06)]]", ["TS1"]),
            "free": ("[[TS1:15 to 30 minutes a month]]", ["TS1"]),
            "captions": ("[[TS1:26 languages]]", ["TS1"]),
            "styles": ("[[TS1:Brand presets]]", ["TS1"]),
            "links": ("[[TS2:YouTube, Google Drive and video links]]", ["TS2"]),
            "formats": ("[[TS1:1080p]]", ["TS1"]),
            "billing": ("[[TS1:Monthly plans only]]", ["TS1"]),
            "currency": ("[[TS1:US dollars]]", ["TS1"]),
        },
        "prices": [
            ("Lite", "[[TS1:$9.90 a month]]", "[[TS1:5 hours]]", "[[TS1:$0.033]]", "[[TS1:₹3.06]]", ["TS1"]),
            ("Pro", "[[TS1:$19.90 a month]]", "[[TS1:15 hours]]", "[[TS1:$0.022]]", "[[TS1:₹2.05]]", ["TS1"]),
            ("Premium", "[[TS1:$49.90 a month]]", "[[TS1:50 hours]]", "[[TS1:$0.0166]]", "[[TS1:₹1.54]]", ["TS1"]),
        ],
        "chart": [("Lite", 3.06, "TS1"), ("Pro", 2.05, "TS1"), ("Premium", 1.54, "TS1")],
        "them": [
            "caption in one of 26 languages",
            "clip many hours a month on one flat monthly price",
        ],
        "us": [
            "post now and then and want minutes that never expire",
            INR_ONLY + "want to pay in rupees",
            "make videos in Hindi",
            "build on an API or connect an AI assistant over MCP",
            "want suggested posting times with every Short",
        ],
        "faq": [
            ("How much does 2short.ai cost per minute?",
             "Its plans work out at [[TS1:$0.0166 to $0.033 a minute]] at full use, about "
             "[[TS1:₹1.54 to ₹3.06]]. {brand} is {per_minute} a minute of video on a pack and {lo} on a plan."),
            ("Does 2short.ai have a yearly plan?",
             "Its plans are [[TS1:billed monthly only]]. {brand} sells packs of minutes that never expire, and "
             "monthly plans."),
            ("Which languages does each caption?",
             "2short.ai captions [[TS1:26 languages]]. {brand} captions {hindi_captions_tail}."),
            ("Is there a free plan?",
             "Your first {free_shorts} Shorts or {free_minutes} minutes of video are free, with a watermark. "
             "2short.ai gives [[TS1:15 to 30 minutes a month]]."),
            ("Does {brand} have an API?",
             "Yes, a REST API and an MCP server, both on every paid plan, spending the same credits as the app."),
        ],
    },
    "capcut": {
        "name": "CapCut",
        "title": "CapCut alternative in India for long video to Shorts",
        "description": "CapCut is blocked in India. {brand} cuts long videos into captioned YouTube Shorts and Reels "
                       "in the browser{billed}.",
        "h1": "A CapCut alternative that works in India.",
        "answer": "CapCut has been [[CC6:blocked in India since 2020]], so its long-video-to-Shorts tool is out of "
                  "reach for creators here. {brand} does that job in the browser: send a link or a file, and it "
                  "cuts captioned vertical Shorts with their titles, descriptions and hashtags, for {per_minute} a "
                  "minute of video{billed}.",
        "rows": {
            "india": ("[[CC6:Blocked in India since 2020]]", ["CC6"]),
            "captions": ("[[CC1:Automatic captions in various languages]]", ["CC1"]),
            "formats": ("[[CC1:9:16 and 16:9]]", ["CC1"]),
            "posting": ("[[CC1:Exports to platforms]]", ["CC1"]),
        },
        "prices": [],
        "chart": [],
        "them": [
            "live outside India and want a full video editor around the clipping",
            "would rather edit every clip by hand on a timeline",
        ],
        "us": [
            "create in India and want it to just open in the browser",
            "make videos in Hindi",
            "want Shorts and Reels with their titles, descriptions and hashtags written",
            "want to pay by the minute{in_rupees}",
        ],
        "faq": [
            ("Is CapCut banned in India?",
             "Yes. CapCut has been [[CC6:blocked in India since 2020]], and [[TT2:TikTok is still blocked]] too, so "
             "Shorts from India go to YouTube and Instagram."),
            ("What can I use instead of CapCut to make Shorts from long videos?",
             "{brand}. Send a YouTube link or a video file and it finds the moments worth posting, cuts each on a "
             "sentence, captions it and frames it for 9:16, with a title, description and hashtags for YouTube "
             "Shorts and Instagram Reels."),
            ("Does {brand} work on a phone?",
             "Yes, in the phone's browser. There is no app to install."),
            ("How much does it cost?",
             "{per_minute} a minute of video on a pack, from {pack_from} for {pack_from_minutes} minutes that never "
             "expire, or {lo} a minute on a plan. Your first {free_shorts} Shorts or {free_minutes} minutes of video "
             "are free."),
            ("Does it work with Hindi videos?",
             "Yes. It {hindi_line}."),
        ],
    },
}


# The clippers with the lowest price per minute in the memo (section 1c) that have no comparison page: the home page's
# price chart shows them too, so it is never only the tools we beat by most. Each at its lowest, as RIVALS' charts.
PRICE_ONLY = [("Ssemble", "Business, yearly", 0.74, "SS1"), ("WayinVideo", "Pro, yearly", 0.89, "WV1"),
              ("Reap", "Creator, yearly", 1.54, "RP1")]


def rival_pages() -> list[tuple[str, str]]:
    return [(slug, f"/alternatives/{slug}/") for slug in RIVALS]


# ---- the hub pages ---------------------------------------------------------------------------------------------------
# The "alternative" and "use case" clusters' middle level: one page per cluster listing its pages, so a reader and a
# crawler reach every child from one URL. A rival's cell is the row its own page already states (RIVALS), marked as the
# memo's; a row the memo does not verify for it is "Not compared", never a new figure.
HUB_COLUMNS = (("price", "Price a minute"), ("hindi", "Hindi"), ("captions", "Captions"),
               ("posting", "Posting"), ("api", "API and MCP"), ("free", "Free to try"))


def alternatives_context(facts: dict) -> dict:
    """The comparison table and the "which to pick" lines of /alternatives/, from RIVALS and OUR_ROWS."""
    tools = []
    for slug, path in rival_pages():
        r = RIVALS[slug]
        them = [t.removeprefix(UNCAPTIONED) for t in r["them"]
                if not (t.startswith(UNCAPTIONED) and facts["hindi"]["word"])]
        us = [t.removeprefix(INR_ONLY) for t in r["us"]
              if not (t.startswith(INR_ONLY) and not facts.get("inr", True))]
        tools.append({
            "slug": slug, "name": r["name"], "path": path,
            "cells": [rich(r["rows"][k][0], facts) if k in r["rows"] else "Not compared" for k, _label in HUB_COLUMNS],
            "pick": rich(them[0], facts) if them else "",
            "pick_us": rich(us[0], facts) if us else "",
        })
    return {"columns": [label for _k, label in HUB_COLUMNS],
            "ours": [rich(OUR_ROWS[k][1], facts) for k, _label in HUB_COLUMNS], "tools": tools}


# ---- every content page ----------------------------------------------------------------------------------------------
# path -> (template, the index's group, its link label). Titles, descriptions and H1s live with each page.
GROUPS = ("Compare", "Guides", "Use cases", "Developers")
PAGES: dict[str, tuple[str, str, str]] = {
    "/alternatives/": ("pages/alternatives.html", "Compare", "All alternatives"),
    **{path: ("pages/alternative.html", "Compare", f"{RIVALS[slug]['name']} alternative")
       for slug, path in rival_pages()},
    "/long-video-to-shorts/": ("pages/long_video_to_shorts.html", "Guides", "Long video to Shorts"),
    "/youtube-shorts-maker/": ("pages/youtube_shorts_maker.html", "Guides", "YouTube Shorts maker"),
    "/youtube-shorts-specs/": ("pages/youtube_shorts_specs.html", "Guides", "YouTube Shorts specs"),
    "/shorts-captions/": ("pages/shorts_captions.html", "Guides", "Shorts captions"),
    "/instagram-reels-maker/": ("pages/instagram_reels_maker.html", "Guides", "Instagram Reels maker"),
    "/translate-shorts-captions/": ("pages/translate_captions.html", "Guides", "Translate Shorts captions"),
    "/hi/": ("pages/hi.html", "Guides", "हिंदी में"),
    "/use-cases/": ("pages/use_cases.html", "Use cases", "All use cases"),
    "/use-cases/podcasts/": ("pages/use_podcasts.html", "Use cases", "Podcasts"),
    "/use-cases/hindi-podcasts/": ("pages/use_hindi_podcasts.html", "Use cases", "Hindi podcasts"),
    "/use-cases/gaming/": ("pages/use_gaming.html", "Use cases", "Gaming"),
    "/use-cases/cricket-highlights/": ("pages/use_cricket_highlights.html", "Use cases", "Cricket highlights"),
    "/use-cases/education/": ("pages/use_education.html", "Use cases", "Education"),
    "/use-cases/hindi-creators/": ("pages/use_hindi_creators.html", "Use cases", "Hindi creators"),
    "/docs/": ("pages/docs.html", "Developers", "All docs"),
    "/docs/api/": ("pages/docs_api.html", "Developers", "API"),
    "/docs/mcp/": ("pages/docs_mcp.html", "Developers", "MCP server"),
}
# The Hindi page and its English counterpart: the home page, which is also the default for any other language.
HREFLANG_PAGES = ("/", "/hi/")


def index() -> list[dict]:
    """The content pages by group, for the footers (the home page's and every content page's)."""
    return [{"group": g, "links": [{"path": p, "label": label, "track": "site-" + (p.strip("/").replace("/", "-"))}
                                   for p, (_t, group, label) in PAGES.items() if group == g]}
            for g in GROUPS]


def hreflang(public_url: str) -> list[tuple[str, str]]:
    base = public_url.rstrip("/")
    return [("en", f"{base}/"), ("hi", f"{base}/hi/"), ("x-default", f"{base}/")]


def _facts(base: dict, brand: str) -> dict:
    hindi = base["hindi"]
    return {**base, "brand": brand, "hindi_line": hindi["line"], "hindi_row": hindi["row"],
            "hindi_captions": hindi["captions"], "hindi_captions_tail": hindi["captions_tail"],
            # what Submagic is ahead on, which includes Hindi word captions only while ours have none
            "submagic_ahead": ("caption styles and caption languages" if hindi["word"] else
                               "caption styles, caption languages and word-by-word Hindi captions")}


def media(static_dir: Path, asset) -> dict | None:
    """Direction D's Shorts and stills, for the pages to show when the export publishes static/media/d/ (D as the
    home page, or the previews); None otherwise, and the pages show none."""
    folder = Path(static_dir) / "media" / "d"
    manifest = folder / "shorts.json"
    if not manifest.is_file():
        return None
    shorts = [{"title": s["title"], "duration": round(float(s["duration"])),
               "src": asset(f"/static/media/d/{s['file']}"), "poster": asset(f"/static/media/d/{s['poster']}")}
              for s in json.loads(manifest.read_text(encoding="utf-8"))["shorts"]]
    stills = {n: {"desk": asset(f"/static/media/d/desk-s{n}.jpg"), "phone": asset(f"/static/media/d/phone-s{n}.jpg")}
              for n in (1, 2, 3) if (folder / f"desk-s{n}.jpg").is_file() and (folder / f"phone-s{n}.jpg").is_file()}
    return {"shorts": shorts, "stills": stills}


def page_context(path: str, *, brand: str, public_url: str, static: bool, with_media: bool, static_dir: Path,
                 asset, currency: str | None = None) -> dict:
    """Everything one content page's template reads, priced in `currency` (site_currency)."""
    if path not in PAGES:
        raise KeyError(path)
    facts = _facts(ours(static=static, currency=currency), brand)
    ctx: dict = {"ours": facts, "content_path": path, "content_index": index(),
                 "currency": facts["currency"], "policy": policy.for_currency(facts["currency"]),
                 "content_media": media(static_dir, asset) if with_media else None,
                 # what saas/web/seo.py reads to state this page's offers (only what the page shows)
                 "d": {"per_minute": facts["per_minute"],
                       "free": {"shorts": facts["free_shorts"], "minutes": facts["free_minutes"]}}}
    if path in HREFLANG_PAGES:
        ctx["hreflang"] = hreflang(public_url)
    if path == "/hi/":
        ctx["page_lang"] = "hi"
    if path == "/alternatives/":
        ctx["alternatives"] = alternatives_context(facts)
    elif path.startswith("/alternatives/"):
        slug = path.split("/")[2]
        ctx["rival"] = rival_context(slug, facts)
    if path.startswith("/docs/"):
        ctx["docs"] = docs_context()
    return ctx


def rival_context(slug: str, facts: dict) -> dict:
    r = RIVALS[slug]
    rows = []
    for key, (theirs, tags) in r["rows"].items():  # in the rival's own order: what matters most against it first
        label, ours_text = OUR_ROWS[key]
        rows.append({"key": key, "label": label, "ours": rich(ours_text, facts), "theirs": rich(theirs, facts),
                     "tags": tags})
    prices = [{"plan": plan, "price": rich(price, facts), "includes": rich(inc, facts), "usd": rich(usd, facts),
               "inr": rich(inr, facts) if inr else "", "tags": tags} for plan, price, inc, usd, inr, tags in r["prices"]]
    texts = [r["answer"], *(q for q, _a in r["faq"]), *(a for _q, a in r["faq"]), *(t for t, _ in r["rows"].values()),
             *(cell for row in r["prices"] for cell in row[1:5])]
    used = tags_in(*texts)
    for _t, tags in r["rows"].values():
        used += [t for t in tags if t not in used]
    for row in r["prices"]:
        used += [t for t in row[5] if t not in used]
    chart = []
    if r["chart"]:
        currency = facts.get("currency", "INR")
        ours_value = min(p["value"] for p in facts["packs"]) / 100  # the per_minute shown: the cheapest pack's
        theirs = [(label, rival_value(v, currency), tag) for label, v, tag in r["chart"]]
        top = max([v for _l, v, _t in theirs] + [ours_value])
        chart = [{"label": facts["brand"], "value": facts["per_minute"], "ours": True, "tag": "",
                  "w": round(max(ours_value / top, 0.006) * 100, 2)}]
        # fx: converted from the memo's rupees at INR_PER_USD, so not the memo's own figure
        chart += [{"label": f"{r['name']} {label}", "value": money(v, currency), "ours": False, "tag": tag,
                   "fx": currency != "INR", "w": round(v / top * 100, 2)} for label, v, tag in theirs]
    others = [{"slug": s, "name": RIVALS[s]["name"], "path": p} for s, p in rival_pages() if s != slug]
    return {
        "slug": slug, "name": r["name"],
        "title": plain(r["title"], facts), "description": plain(r["description"], facts),
        "h1": plain(r["h1"], facts), "answer": rich(r["answer"], facts),
        "rows": rows, "prices": prices, "chart": chart,
        "them": [rich(t.removeprefix(UNCAPTIONED), facts) for t in r["them"]
                 if not (t.startswith(UNCAPTIONED) and facts["hindi"]["word"])],
        "us": [rich(t.removeprefix(INR_ONLY), facts) for t in r["us"]
               if not (t.startswith(INR_ONLY) and not facts.get("inr", True))],
        "faq": [(plain(q, facts), rich(a, facts)) for q, a in r["faq"]],
        "sources": [{"tag": t, "who": SOURCES[t][0], "url": SOURCES[t][1], "kind": KINDS[SOURCES[t][2]]}
                    for t in used],
        "others": others,
        "source_names": {t: SOURCES[t][0] for t in used},
    }


# ---- the developer docs (docs/saas/CONTRACT.md "Jobs", docs/saas/MCP.md) ---------------------------------------------
# Every endpoint is a route of saas/jobs/api_v1.py and every tool a tool of saas/mcp/server.py; the tests check both.
API_ENDPOINTS = [
    ("GET", "/balance", "Credits left (1 credit is 1 minute of video) and your plan", "billing:read"),
    ("POST", "/estimate", "Title, length, the cost range and how many Shorts your balance covers; for highlights "
     "(output, minutes, url or urls) the exact price; free", "jobs:read"),
    ("POST", "/jobs", "Start a job from a link; it holds its first Short's cost and adds each further Short's before "
     "making it. Highlights: one link or source_urls, held and charged exactly as estimated", "jobs:write"),
    ("GET", "/jobs", "Your recent jobs, newest first (status, limit, before)", "jobs:read"),
    ("GET", "/jobs/{id}", "One job: status, stage, progress, credits, and its clips when done", "jobs:read"),
    ("POST", "/jobs/{id}/cancel", "Cancel a queued or running job; its credits come back in full", "jobs:write"),
    ("GET", "/jobs/{id}/script", "Prompt to video: the script's beats, each with its fact-check, and the exact price",
     "jobs:read"),
    ("PUT", "/jobs/{id}/script", "Prompt to video: edit the script (every beat once, by id) while it is in review",
     "jobs:write"),
    ("POST", "/jobs/{id}/script/rewrite", "Prompt to video: have the AI write one beat afresh (beat)", "jobs:write"),
    ("POST", "/jobs/{id}/confirm", "Prompt to video: render the reviewed script; holds the price (accept_flags when "
     "facts are flagged)", "jobs:write"),
    ("POST", "/jobs/{id}/remake", "Prompt to video: a finished video's script again, as a new job in review",
     "jobs:write"),
    ("GET", "/clips", "Finished clips, newest first (job_id, limit, before)", "clips:read"),
    ("GET", "/clips/{id}", "One clip: title, description, hashtags, length, score, language", "clips:read"),
    ("GET", "/clips/{id}/links", "Fresh signed links to the video, the download and the thumbnail", "clips:read"),
    ("GET", "/clips/{id}/package", "The words for YouTube Shorts, Reels and TikTok, and suggested times (tz=)",
     "clips:read"),
    ("PATCH", "/clips/{id}", "Change a clip's title, description or hashtags", "clips:write"),
    ("DELETE", "/clips/{id}", "Delete a clip and its files", "clips:write"),
]
API_SCOPES = [
    ("jobs:read", "Estimate links and read jobs"),
    ("jobs:write", "Start and cancel jobs"),
    ("clips:read", "Read clips, their links and their packages"),
    ("clips:write", "Edit and delete clips"),
    ("billing:read", "Read the balance"),
]
API_OPTIONS = [  # (option, what it does); allowed values and defaults come from the model (api_options)
    ("clips", "How many Shorts to cut; auto cuts as many as the video holds"),
    ("language", "The spoken language, as an ISO 639-1 code; auto detects it"),
    ("layout", "framed keeps the whole frame over a dimmed copy of itself; fill crops to fill 9:16"),
    ("captions", "Burn in word-by-word captions"),
    ("caption_style", "The captions' look: bold is the house look"),
    ("broll", "Add stock B-roll where the speaker names something it can show"),
    ("memes", "Add reaction memes on the moments that land"),
    ("sfx", "Add sound effects"),
    ("music", "Add a music bed under the voice"),
    ("max_clip_seconds", "How long a Short may run at most, as a number of seconds"),
    ("logo", "Show your brand-kit logo"),
    ("custom_memes", "Offer your brand-kit memes before the library's"),
    ("prompt", "What the Shorts should be about, such as \"the part about pricing\"; only matching moments are cut"),
    ("aspect", "The frames each clip is rendered in, the first one first: 9:16 for Shorts, Reels and TikTok"),
    ("caption_languages", "More languages to caption each Short in: each comes again, its captions translated line by "
                          "line on the speech and its title, description and hashtags translated; free, like frames "
                          "(Shorts only)"),
    ("output", "shorts, or highlights for one long 16:9 video with chapters (send several links as source_urls)"),
    ("minutes", "How long the highlights video runs at most (highlights only; 5 when not set)"),
]
API_ERRORS = [
    ("400", "invalid_options, source_not_allowed, source_too_long, source_too_short, duplicate_source",
     "The request or the link cannot be used"),
    ("401", "invalid_api_key", "The key is missing, wrong or revoked"),
    ("402", "insufficient_credits", "The job needs more credits than you have"),
    ("403", "insufficient_scope, plan_required, email_unverified, billing_hold",
     "The key or the account is not allowed to do this"),
    ("429", "too_many_active_jobs, daily_limit, rate limit", "Too many at once; wait and try again"),
]
JOB_FLOW = ("queued", "fetching", "transcribing", "selecting", "writing", "rendering")  # writing: Prompt to video
JOB_ENDS = ("done", "failed", "canceled")
MCP_TOOLS = [
    ("get_balance", "", "Credits left (1 credit is 1 minute of video) and your plan", "billing:read"),
    ("estimate_video", "url, clips, max_clip_seconds",
     "Title, length, the cost range and how many Shorts your balance covers, or why it cannot be clipped; free",
     "jobs:read"),
    ("create_clips", "url, clips, language, layout, captions, caption_style, broll, memes, sfx, music, "
     "max_clip_seconds, prompt, aspect, caption_languages, idempotency_key", "Starts a job; clips is a number or auto, for as many as the "
     "video holds; prompt cuts only what matches; aspect adds 1:1, 4:5 or 16:9 frames; caption_languages adds each "
     "Short captioned in more languages; idempotency_key makes retries return the original job", "jobs:write"),
    ("estimate_highlights", "urls, minutes",
     "The exact price of one highlights video from one or several links, or why they cannot make one; free",
     "jobs:read"),
    ("create_highlights", "urls, minutes, language, sfx, idempotency_key",
     "Starts a highlights job: one 16:9 video with chapters, charged exactly as estimated; no captions", "jobs:write"),
    ("create_motion_video", "prompt, template, language, tone, seconds, voice, idempotency_key",
     "Prompt to video: the AI writes and fact-checks a script for a faceless Short; nothing is charged yet",
     "jobs:write"),
    ("get_motion_script", "job_id", "The script's beats with their fact-checks, and the exact price", "jobs:read"),
    ("update_motion_script", "job_id, beats, heading", "Edit the script while it is in review", "jobs:write"),
    ("render_motion_video", "job_id, accept_flags", "Render the reviewed script; holds and then charges the price",
     "jobs:write"),
    ("get_job", "job_id", "Status, progress, credits charged, and the clips with download links when done",
     "jobs:read"),
    ("list_jobs", "status, limit", "Recent jobs", "jobs:read"),
    ("list_clips", "job_id, limit", "Finished clips with their titles, descriptions, hashtags and links", "clips:read"),
    ("get_clip_links", "clip_id", "Fresh signed links to the video, the download and the thumbnail", "clips:read"),
    ("get_publish_package", "clip_id, timezone",
     "The words for YouTube Shorts, Reels and TikTok, suggested times and a zip link", "clips:read"),
    ("cancel_job", "job_id", "Cancels a queued or running job; its credits come back in full", "jobs:write"),
    ("get_autopilot", "", "Autopilot's channels, their settings, the pace the channel brain chose and why", "jobs:read"),
    ("set_autopilot", "channel_id, channel, enabled, daily_posts, post_times, options, made_for_kids, resume",
     "Adds a YouTube channel to Autopilot or changes one: on or off, Shorts a day, posting times, job options",
     "jobs:write, publish:write"),
    ("list_autopilot_queue", "channel_id, limit", "Autopilot's Shorts, upcoming first, with their times and status",
     "jobs:read"),
]


def api_options() -> list[dict]:
    """The job options as the API validates them (saas/jobs/service.py JobOptions): allowed values and defaults from
    the model, never typed in here."""
    from ..jobs.service import JobOptions

    rows = []
    for name, what in API_OPTIONS:
        field = JobOptions.model_fields[name]
        ann = field.annotation
        meta = field.metadata
        if name == "clips":  # service.ClipCount: a whole number of 1 or more, or "auto"; tests hold this to the model
            allowed = "1 or more, or auto"
        elif name == "prompt":
            limit = next(m.max_length for m in meta if hasattr(m, "max_length"))
            allowed = f"text, up to {limit} characters"
        elif name == "aspect":
            frames = list(ann.__args__[0].__args__)  # list[Literal["9:16", "1:1", "4:5", "16:9"]]
            allowed = _and(frames).replace(" and ", " or ") + ", or a list of them"
        elif name == "caption_languages":
            limit = next(m.max_length for m in meta if hasattr(m, "max_length"))
            allowed = f"a list of up to {limit} codes, as for language (not auto)"
        elif name == "minutes":  # Optional[Literal[3, 5, 10]]
            allowed = _and([str(m) for m in ann.__args__[0].__args__]).replace(" and ", " or ")
        elif any(hasattr(m, "ge") for m in meta):
            lo = next(m.ge for m in meta if hasattr(m, "ge"))
            hi = next(m.le for m in meta if hasattr(m, "le"))
            allowed = f"{lo} to {hi}"
        elif getattr(ann, "__args__", None):
            allowed = _and(list(ann.__args__)).replace(" and ", " or ")
        elif ann is bool:
            allowed = "true or false"
        else:
            allowed = ann.__name__
        default = field.get_default(call_default_factory=True)
        if isinstance(default, bool):
            shown = "true" if default else "false"
        elif default is None or default == []:
            shown = "none"
        elif isinstance(default, list):
            shown = ", ".join(default)
        else:
            shown = str(default)
        rows.append({"name": name, "allowed": allowed, "what": what, "default": shown})
    return rows


_MOTION_OUTPUT = ("; motion makes a video from a prompt instead, with its own options (prompt, template, language, "
                  "tone, voice, seconds) and no source")


def api_plans() -> list[str]:
    """The public plans whose features include the API (and MCP)."""
    cat = _catalog()
    return [p["name"] for p in sorted(cat["plans"], key=lambda p: p["sort"])
            if p.get("public") and p.get("published") and on_sale(p["slug"])
            and p["features"].get("api") and p["features"].get("mcp")]


def docs_context() -> dict:
    from ..webhooks import docs as webhook_docs  # routes, events, signature and snippets, from saas/webhooks

    from ..jobs.service import motion_enabled

    # Switched off, "Prompt to video" (its routes, tools, option and "writing" stage) is not in the docs at all.
    motion = motion_enabled()
    options = [{**o, "what": o["what"] + _MOTION_OUTPUT} if motion and o["name"] == "output" else o
               for o in api_options()]
    return {"endpoints": [e for e in API_ENDPOINTS if motion or not e[2].startswith("Prompt to video")],
            "scopes": API_SCOPES, "options": options, "errors": API_ERRORS,
            "flow": JOB_FLOW if motion else tuple(s for s in JOB_FLOW if s != "writing"), "ends": JOB_ENDS,
            "tools": [t for t in MCP_TOOLS if motion or "motion" not in t[0]], "plans": api_plans(),
            "motion": motion, "webhooks": webhook_docs.context()}
