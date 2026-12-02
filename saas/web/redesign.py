"""Two landing directions for the owner to choose between (previews only; the live landing is landing.html).

A "dark studio" and B "dense light" share every section below the hero, so the owner compares design, not copy.
Nothing here is routed: scripts/saas_export_static.py --previews renders them into a scratch folder.

The price comparison is built ONLY from docs/saas/costs-and-pricing.md, section 3 (research memo dated
2026-11-27). Every figure below is copied from that table; tests/saas/test_web_redesign.py checks that each dollar
amount appears in the memo. Our own price is not shown until the owner approves one.
"""
from __future__ import annotations

import json
import math
import struct
from pathlib import Path

MEMO = "docs/saas/costs-and-pricing.md"
MEMO_DATE = "27 November 2026"

# Each figure is the memo's "$/min" for one plan: plan price divided by the source minutes it includes, at full use.
# The plan behind every figure is shown beside it. Alphabetical, so nothing is ranked in our favour.
COMPARISON = [
    {"tool": "Klap", "ref": "C3", "note": "Priced per clip; counted as 8 clips per 30-minute video.",
     "rows": [("Basic, $29 a month, 100 clips", "$0.077"), ("Basic billed yearly, $14.50 a month", "$0.039")]},
    {"tool": "Munch", "ref": "C5", "note": "Same price billed monthly or yearly.",
     "rows": [("Essential, $38 a month, 500 min", "$0.076"), ("Premium, $60 a month, 1,000 min", "$0.060")]},
    {"tool": "Opus Clip", "ref": "C1", "note": "Minutes per plan are second-hand.",
     "rows": [("Starter, $15 a month, 150 min", "$0.100"), ("Pro billed yearly, $14.50 a month, 300 min", "$0.048")]},
    {"tool": "Quso", "ref": "C6", "note": "",
     "rows": [("Growth, $49 a month, 600 credits", "$0.082"), ("Growth billed yearly, $24.50 a month", "$0.041")]},
    {"tool": "Reap", "ref": "C17", "note": "",
     "rows": [("Creator, $24 a month, 600 min", "$0.040"), ("Creator billed yearly, $9.99 a month", "$0.0167")]},
    {"tool": "Submagic", "ref": "C4", "note": "Priced per video; counted as 30-minute videos, at $1 = ₹94.",
     "rows": [("Starter, ₹799 a month, 5 long videos", "~$0.057")]},
    {"tool": "WayinVideo", "ref": "C16", "note": "The lower figure was a Black Friday sale price.",
     "rows": [("Pro at list price, $26.99 a month, 12,000 credits a year", "$0.027"),
              ("Pro on sale, $9.58 a month billed yearly", "$0.0096")]},
]

SOURCES = {
    "C1": ("Opus Clip", "https://www.opus.pro/pricing", "plans seen 27 November 2026; minutes per plan from "
           "castmagic.io and stork.ai (second-hand)"),
    "C3": ("Klap", "https://klap.app/pricing", "page updated 4 November 2026"),
    "C4": ("Submagic", "https://www.submagic.co/pricing", f"seen for the memo of {MEMO_DATE}"),
    "C5": ("Munch", "https://www.munchstudio.com/pricing", f"seen for the memo of {MEMO_DATE}"),
    "C6": ("Quso", "https://quso.ai/pricing", f"seen for the memo of {MEMO_DATE}"),
    "C16": ("WayinVideo", "https://wayin.ai/pricing/", "rendered in a browser 27 November 2026"),
    "C17": ("Reap", "https://reap.video/pricing", f"seen for the memo of {MEMO_DATE}"),
}

# The three clips of the demo episode, as the before/after section shows them. Captions are the renderer's groups
# (at most three words); the hook is the title burned into the opening seconds. Scripted, drawn, not footage.
DEMO_TILES = [
    {"n": 1, "focus": "a", "hook": "The first 100 videos are practice",
     "groups": ["Nobody tells you", "the first hundred", "videos are practice."]},
    {"n": 2, "focus": "b", "hook": "Views are not the score",
     "groups": ["Views tell you", "who clicked.", "Watch time tells", "you who stayed."]},
    {"n": 3, "focus": "a", "hook": "Finish it, then fix the next one",
     "groups": ["Ship it before", "it feels ready,", "then fix", "the next one."]},
]


def demo_videos(static_dir: Path, asset) -> list[dict] | None:
    """Real clips for the before/after section, when the owner has put all three in static/demo/.

    All or nothing: clip-1.mp4 .. clip-3.mp4 plus clip-1.jpg .. clip-3.jpg posters. URLs go through asset() so a
    replaced file gets a new ?v= (static files are cached as immutable)."""
    folder = Path(static_dir) / "demo"
    out = []
    for n in (1, 2, 3):
        video, poster = folder / f"clip-{n}.mp4", folder / f"clip-{n}.jpg"
        if not (video.is_file() and poster.is_file()):
            return None
        out.append({"n": n, "src": asset(f"/static/demo/clip-{n}.mp4"), "poster": asset(f"/static/demo/clip-{n}.jpg")})
    return out


SEED_CATALOG = Path(__file__).resolve().parents[1] / "billing" / "seed_catalog.json"
D_SHORT_SECONDS = 30  # what scene 6 assumes a Short runs: about half a minute (the showcase cuts run 20-27 s)
D_MAX_MINUTES = 120   # scene 6's slider runs 1-120 minutes of source video (Creator's per-job limit)
D_START_MINUTES = 20  # where the live page's slider starts: a typical talk's length


def d_quote(minutes: int, price: dict) -> dict:
    """Scene 6's rule (the frozen approved page's static/js/d/scenes.js quote() computes the same; the live page reads
    d_quotes' table): as many Shorts of about short_seconds as the source minutes pay for under billing's charge rule,
    credits = max(minutes, N x ceil(finished minutes)); one credit costs per_credit_minor paise. There is no cap on
    Shorts per job, so the only other bound is the video itself: Shorts never overlap, so they can't run longer, all
    together, than the video they come from.

    "As many as the minutes pay for" is the largest count whose finished minutes, rounded UP per job as billing rounds
    them, still cost no more than the source: N x ceil(shorts x seconds / 60) <= minutes. (It used to be
    floor(minutes x 60 / (N x seconds)), which skips that rounding: at two minutes in every three it named one Short
    more than the minutes pay for, and priced the video a credit above its minutes, e.g. 20 minutes as 21 credits.)
    A video under N minutes still gets one Short, at N credits. More Shorts than that cost N credits per extra
    finished minute (the page says so under the price)."""
    n, per = int(price["multiplier"]), int(price["short_seconds"])
    most = max(1, int(minutes) * 60 // per)
    shorts = 1
    for k in range(1, most + 1):
        if n <= 0 or n * math.ceil(k * per / 60) <= minutes:
            shorts = k
    credits = max(int(minutes), n * math.ceil(shorts * per / 60))
    return {"minutes": int(minutes), "shorts": shorts, "credits": credits, "amount": d_amount(credits, price)}


def d_amount(credits: int, price: dict) -> str:
    """What `credits` minutes cost at price's per_credit_minor, as scene 6 and /pricing's estimator both write it."""
    return f"{price['symbol']}{credits * price['per_credit_minor'] / 100:,.2f}"


def d_quotes(price: dict) -> dict:
    """Scene 6's whole range, minute by minute, as the live page shows it: the page reads this table and does no price
    arithmetic of its own, so what it shows is d_quote, which the tests hold to billing's charge_for. Each row is
    [minutes, shorts, credits, amount]."""
    rows = []
    for m in range(1, int(price["max_minutes"]) + 1):
        q = d_quote(m, price)
        rows.append([m, q["shorts"], q["credits"], q["amount"]])
    return {"rows": rows}


def d_more(price: dict) -> str:
    """The line under scene 6's price: the count above is the typical case, not a limit."""
    n = int(price["multiplier"])
    if n <= 0:
        return "Or as many as the video holds, at the same price."
    extra = n * price["per_credit_minor"] / 100
    return f"Or as many as the video holds: each extra minute of Shorts adds {price['symbol']}{extra:,.2f}."


def d_context(static_dir: Path, asset) -> dict:
    """Direction D's data (templates/redesign/d.html). Nothing here is typed in by hand:
    - the price per source minute is the cheapest published pack's price per credit in the seed catalog (1 credit =
      1 minute), and scene 6 applies billing's own charge rule, max(ceil(source minutes), N x ceil(finished minutes)),
      with N from config;
    - the free tier comes from the catalog's free plan;
    - suggested post times use the product's own rules (saas.jobs.schedule), computed in the visitor's time zone;
    - the Shorts are the web encodes in static/media/d/shorts.json (scripts/landing_film/shorts.py), or none yet."""
    from ..billing.money import format_per_minute
    from ..config import settings
    from ..jobs import schedule

    cat = json.loads(SEED_CATALOG.read_text(encoding="utf-8"))
    packs = {k["slug"]: k for k in cat["packs"] if k.get("published")}
    rates = [(pr["amount_minor"] / packs[pr["item_slug"]]["credits"], pr["amount_minor"], packs[pr["item_slug"]]["credits"])
             for pr in cat["prices"] if pr["item_kind"] == "pack" and pr["item_slug"] in packs
             and pr["currency"] == "INR" and pr["tier"] == "default"]
    per_credit, cheapest_minor, cheapest_credits = min(rates)
    free = next(pl for pl in cat["plans"] if pl["slug"] == "free")["features"]
    rules = schedule.RULES["youtube_shorts"]
    shorts = None
    manifest = Path(static_dir) / "media" / "d" / "shorts.json"
    if manifest.is_file():
        shorts = []
        for s in json.loads(manifest.read_text(encoding="utf-8"))["shorts"]:
            shorts.append({**s, "src": asset(f"/static/media/d/{s['file']}"),
                           "poster_src": asset(f"/static/media/d/{s['poster']}")})
    price = {"per_credit_minor": round(per_credit, 4), "multiplier": int(settings.finished_minute_multiplier),
             "short_seconds": D_SHORT_SECONDS, "max_minutes": D_MAX_MINUTES, "symbol": "₹"}
    return {
        "per_minute": format_per_minute(cheapest_minor, cheapest_credits, "INR"),  # the rule /pricing and the app use
        "price": price,
        "example": d_quote(30, price),
        "start": d_quote(D_START_MINUTES, price),
        "quotes": d_quotes(price),
        "more": d_more(price),
        "free": {"minutes": int(free["free_grant_minutes"]), "shorts": int(free["free_grant_shorts"])},
        "schedule": {"label": rules["label"], "weekday": rules["weekday"], "weekend": rules["weekend"],
                     "model": schedule.MODEL},
        "shorts": shorts,
        "languages": language_facts(),
    }


def language_facts() -> dict:
    """The languages clipped from their speech, from the engine's registry (app/clipper/languages.py): their names
    (English and Hindi first), and those captioned line by line (hook and summary lines) until a route's word timings
    are measured for them. Hindi is claimed word by word only once the owner has checked Sarvam's timings
    (content.hindi_word_captions); until then it is in neither list and the pages use content.hindi_copy for it.
    ``translated``: how many more of them a job may caption each Short in (the job options' ``caption_languages``;
    0 if the job API has no such option)."""
    from app.clipper import languages

    from . import content
    from ..jobs.service import MAX_CAPTION_LANGUAGES, JobOptions

    def listed(names: list[str]) -> str:
        return ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else "".join(names)

    hindi_word = content.hindi_word_captions()
    names = [lang.name for lang in languages.LANGUAGES]
    word = [lang.name for lang in languages.LANGUAGES if lang.captions == "word" and (lang.code != "hi" or hindi_word)]
    line = [lang.name for lang in languages.LANGUAGES if lang.captions == "line" and lang.code != "hi"]
    return {"names": names, "count": len(names), "word": word, "word_count": len(word),
            "word_text": listed(word), "line_text": listed(line),
            "translated": MAX_CAPTION_LANGUAGES if "caption_languages" in JobOptions.model_fields else 0}


E_RIVAL = "opus-clip"  # the one tool direction E sets beside us row by row
E_ROWS = ("price", "free", "hindi", "captions", "posting", "api", "refunds")  # its rows, in content.OUR_ROWS' words


def e_context(brand: str) -> dict:
    """Direction E's data (templates/redesign/e.html), beside d_context's price, free tier and Shorts. Nothing is typed
    in here: every product fact is content.ours (the catalog, config and code: the same facts the content pages state),
    the Opus Clip rows and each tool's lowest price per minute are content.RIVALS' (every figure held to the research
    memo by tests/saas/test_web_content.py)."""
    from ..jobs.service import JobOptions
    from . import content

    facts = content._facts(content.ours(static=True), brand)
    rival = content.rival_context(E_RIVAL, facts)
    rival["rows"] = [r for r in rival["rows"] if r["key"] in E_ROWS]
    # each tool at its lowest price per minute (its plan used in full, yearly billing included), the cheapest tools
    # without a comparison page among them, against our cheapest pack's: our own plans go lower, so the comparison
    # never flatters us. Every bar links its source.
    lowest = [(f"/alternatives/{slug}/", f"{r['name']} {label}", value, tag) for slug, r in content.RIVALS.items()
              if r["chart"] for label, value, tag in [min(r["chart"], key=lambda c: c[1])]]
    lowest += [("", f"{name} {label}", value, tag) for name, label, value, tag in content.PRICE_ONLY]
    ours_value = float(facts["per_minute"].lstrip("₹"))
    top = max([v for _p, _l, v, _t in lowest] + [ours_value])
    bars = [{"label": f"{brand}, {facts['best_pack']} pack", "value": facts["per_minute"], "tag": "", "path": "",
             "src": "", "w": round(max(ours_value / top, 0.006) * 100, 2)}]
    bars += [{"label": label, "value": f"₹{v:.2f}", "tag": tag, "path": path, "src": content.SOURCES[tag][1],
              "w": round(v / top * 100, 2)} for path, label, v, tag in sorted(lowest, key=lambda x: x[2])]
    from ..publish.config import publish_settings

    return {"ours": facts, "rival": rival, "bars": bars, "youtube_posting": publish_settings.youtube != "off",
            "formats": list(JobOptions.model_fields["aspect"].annotation.__args__[0].__args__),  # the job options'
            "styles": [(n, content.CAPTION_STYLE_LABELS[n]) for n in content._caption_styles()],
            "story": e_story(facts, bars),
            "trailer_seconds": mp4_seconds(Path(__file__).with_name("static") / "media" / "e" / "trailer-desk.mp4")}


def mp4_seconds(path: Path) -> int | None:
    """An MP4's length in whole seconds, from its movie header (mvhd), or None. The trailers are faststart (moov
    first, tests/saas/test_web_redesign_e.py), so the header is in the first bytes."""
    try:
        data = Path(path).open("rb").read(1 << 16)
    except OSError:
        return None
    i = data.find(b"mvhd")
    if i < 0 or len(data) < i + 36:
        return None
    if data[i + 4] == 1:  # version 1: 64-bit times, then timescale and a 64-bit duration
        scale, duration = struct.unpack(">IQ", data[i + 24:i + 36])
    else:
        scale, duration = struct.unpack(">II", data[i + 16:i + 24])
    return round(duration / scale) if scale else None


# The finishing touches a job can ask for (content.API_OPTIONS' names), each shown only while the job options have it.
E_EXTRAS = (("broll", "B-roll", "Stock footage, only where the speaker names something it can show"),
            ("memes", "Reaction memes", "On the moments that land, from the library"),
            ("sfx", "Sound effects", "On the emphasis"),
            ("music", "Music", "A bed under the voice, kept low"),
            ("logo", "Your logo", "From your brand kit"),
            ("custom_memes", "Your memes", "From your brand kit, before the library's"))


def e_story(facts: dict, bars: list[dict]) -> dict:
    """The home page's chapters (docs/saas/home-story.md), each from the code that does it: a chapter whose feature is
    not in the job options is left out, and Autopilot reads "coming" while no plan on sale includes it. Posting is
    claimed only for a platform whose SAAS_PUBLISH_* flag is on (beta is admins only)."""
    from ..autopilot import runner
    from ..jobs.service import JobOptions, highlights_terms
    from ..publish.config import publish_settings
    from ..publish.service import LABELS
    from . import content

    fields = JobOptions.model_fields
    highlights = highlights_terms() if "highlights" in fields["output"].annotation.__args__ else None
    autopilot = [p for p in facts["plans"] if p["autopilot"]]
    posting = [label for key, label in LABELS.items() if getattr(publish_settings, key, "off") == "on"]
    # Autopilot runs only on a YouTube channel the customer has connected (saas.autopilot.service.youtube_connectable)
    autopilot_live = bool(autopilot) and publish_settings.youtube == "on"
    chapters = [
        ("moments", "Finds the moments", "live"),
        ("finish", "Finishes every Short", "live"),
        ("languages", f"{facts['languages']['count']} languages", "live"),
        ("highlights", "Long highlights", "live" if highlights else None),
        ("app", "The editor", "live"),
        ("autopilot", "Autopilot", "live" if autopilot_live else "coming"),
        ("api", "API and MCP", "live"),
        ("compare", "The price", "live"),
    ]
    return {
        "chapters": [{"id": i, "title": t, "state": s} for i, t, s in chapters if s],
        "prompt": "prompt" in fields,
        "extras": [(label, line) for name, label, line in E_EXTRAS if name in fields],
        "highlights": highlights,
        "autopilot": {"live": autopilot_live, "plans": autopilot, "posting": posting, "poll_minutes": int(runner.POLL.total_seconds() // 60),
                      "judge_hours": int(runner.JUDGE_AFTER.total_seconds() // 3600)},
        "api": {"tools": [t[0] for t in content.MCP_TOOLS], "plans": content.api_plans()},
        # "the lowest here" only while our bar is below every other tool's
        "cheapest": all(float(b["value"].lstrip("₹")) > float(bars[0]["value"].lstrip("₹")) for b in bars[1:]),
    }


def context(static_dir: Path, asset) -> dict:
    refs = []
    for row in COMPARISON:
        if row["ref"] not in refs:
            refs.append(row["ref"])
    return {
        "comparison": COMPARISON,
        "comparison_sources": [{"ref": r, "tool": SOURCES[r][0], "url": SOURCES[r][1], "seen": SOURCES[r][2]}
                               for r in sorted(refs, key=lambda r: int(r[1:]))],
        "memo_date": MEMO_DATE,
        "demo_tiles": DEMO_TILES,
        "demo_videos": demo_videos(static_dir, asset),
        "founder": {"name": "Sarthak Parulekar", "initials": "SP"},
        "d": d_context(static_dir, asset),
    }
