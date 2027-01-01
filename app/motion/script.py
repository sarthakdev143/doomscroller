"""One AI call per video: the narration plus the scene data a template draws, as JSON (the scene schema,
docs/saas/motion-engine.md, version SCHEMA).

Every field the AI returns is checked here before a template sees it: a template is code and must never be handed
a missing number or a 60-character label it cannot fit.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Optional

# Stdlib only at import (the AI client loads in `write`): the SaaS web process validates scripts with this module.
SCHEMA = 2
TEMPLATES = ("ranking", "facts", "sizes", "barrace", "map", "timeline", "globe", "story")
TONES = ("curious", "dramatic", "funny", "inspiring")
# The list each template narrates one line per entry of, between its hook and outro.
_BEATS = {"ranking": "items", "sizes": "items", "barrace": "beats", "map": "countries", "timeline": "events",
          "globe": "places"}

_LANG = {
    "en": ("English for a global audience (US/UK/EU viewers): plain, punchy, spoken, contractions welcome. In every "
           "'say' field write numbers and units as words ('thirty percent', 'zero degrees Celsius'), never digits or "
           "symbols, because the voice reads them aloud"),
    "hi": ("natural spoken Hindi in Devanagari script, the way popular Indian YouTubers talk (English loanwords "
           "written in Devanagari, never stiff Sanskritised Hindi). In every 'say' field write numbers as Hindi "
           "words (e.g. 'आठ सौ अट्ठाईस मीटर'), never digits, because the voice reads them aloud"),
    "mr": ("natural spoken Marathi in Devanagari script, the way popular Marathi YouTubers talk (everyday words, "
           "never bookish). In every 'say' field write numbers as Marathi words (e.g. 'आठशे अठ्ठावीस मीटर'), never "
           "digits, because the voice reads them aloud"),
}

_COMMON = """Topic: {topic!r}. Tone: {tone}. Language for everything spoken and every label: {lang}.
Use real, well-known, verifiable figures (round them); if unsure of one, pick a different item. Every entry must truly
belong to the topic's category by its strict definition (a tower or mast is not a "building", a moon is not a planet).
hook: 8-12 spoken words, a curiosity gap that makes people stay to the end. title: 2-5 words for the screen.
outro: 8-12 spoken words, a question that makes people comment. Every 'say': 9-14 spoken words that add a surprising
detail, not just the number. Reply with JSON only:
"""

_RANKING = """You write a viral {lo}-{hi} second YouTube Short in the "3D ranking" format: {n} things compared on one
measurable number, revealed from smallest to biggest as real 3D objects. """ + _COMMON + """{{"title": "...", "unit": "...", "hook": "...", "items": [{{"name": "...", "emoji": "...", "value": 0, "shown": "...", "say": "..."}}], "outro": "..."}}
items: ascending by value, exactly {n}; name 1-3 words (max 18 characters); emoji pictures it; value a plain number;
shown: the value as printed with its unit, max 10 characters ("828 m", "$2.1T"). unit: what is measured, 1-3 words."""

_SIZES = """You write a viral {lo}-{hi} second YouTube Short in the "3D size comparison" format: {n} real things placed
side by side at true scale, smallest to biggest, the camera pulling back as each bigger one appears. """ + _COMMON + """{{"title": "...", "unit": "length", "hook": "...", "items": [{{"name": "...", "emoji": "...", "value": 0, "shown": "...", "say": "..."}}], "outro": "..."}}
items: ascending, exactly {n}, physical objects or animals; value: the size in METRES as a plain number; shown: max
10 characters ("30 m"); emoji pictures it; name max 18 characters. unit: "height" or "length"."""

_FACTS = """You write a viral {lo}-{hi} second faceless YouTube Short in the "kinetic facts" format (like the best global
fact/what-if channels): a 3D object, big numbers and a narrator, one idea per beat. Topic: {topic!r}.
Tone: {tone}. Language for everything spoken and every on-screen word: {lang}.
Rules:
- {n} scenes. Scene 1 kind "hook", last scene kind "outro", the rest "fact" or "stat" (at least two "stat").
- say: 8-15 spoken words per scene. Build a story with a twist, not a list of trivia. Only well-established,
  textbook-correct science or history; no speculation stated as fact. A stat's number must be the number said.
- headline: 1-3 words for the screen that are NOT in the say line (a label, not a repeat of the narration).
- emoji: one emoji that pictures the scene.
- stat scenes only: number (a plain number, no units, max 1 decimal), prefix (e.g. "$" or ""), suffix (e.g. "%",
  " km", "x", " years", max 8 characters), label (what the number is, max 26 characters).
- title: 2-5 words for the screen.
Reply with JSON only:
{{"title": "...", "scenes": [{{"kind": "hook", "say": "...", "headline": "...", "emoji": "..."}}, {{"kind": "stat", "say": "...", "headline": "...", "emoji": "...", "number": 0, "prefix": "", "suffix": "", "label": "..."}}]}}"""

_BARRACE = """You write a viral {lo}-{hi} second YouTube Short in the "bar chart race" format: 5-7 rivals' values over
time as racing bars. """ + _COMMON + """{{"title": "...", "unit": "...", "hook": "...", "series": [{{"name": "...", "emoji": "..."}}], "frames": [{{"label": "1950", "values": [0]}}], "beats": [{{"say": "..."}}], "outro": "..."}}
series: 5-7 rivals (name max 14 characters, emoji or flag). frames: 4-6 points in time, oldest first, each with one
plain number per series in the same order (no units). beats: exactly {n} narration lines that follow the race in order.
unit: what the numbers measure, with its scale (e.g. "millions of people")."""

_MAP = """You write a viral {lo}-{hi} second YouTube Short in the "true size of countries" format: {n} countries shown
as 3D shapes at their true relative size, smallest to biggest. """ + _COMMON + """{{"title": "...", "hook": "...", "countries": [{{"name": "...", "flag": "...", "shown": "...", "say": "..."}}], "outro": "..."}}
countries: ascending by area; name: the country's common English name; flag: its flag emoji; shown: its area,
max 12 characters ("243,610 km²")."""

_TIMELINE = """You write a viral {lo}-{hi} second YouTube Short in the "3D timeline" format: {n} milestones in order,
the camera travelling along a path from one to the next. """ + _COMMON + """{{"title": "...", "hook": "...", "events": [{{"year": "1969", "title": "...", "emoji": "...", "say": "..."}}], "outro": "..."}}
events: oldest first; year as printed (max 10 characters); title max 22 characters; emoji pictures it."""

_GLOBE = """You write a viral {lo}-{hi} second YouTube Short in the "3D globe" format: {n} real places on Earth, the
camera flying around a globe to each. """ + _COMMON + """{{"title": "...", "hook": "...", "places": [{{"name": "...", "emoji": "...", "lat": 0, "lon": 0, "shown": "...", "say": "..."}}], "outro": "..."}}
places: name max 20 characters; lat/lon in degrees (north and east positive); shown: the headline number with its
unit, max 12 characters ("-89.2°C")."""


def _text(raw: object, limit: int) -> str:
    clean = " ".join(str(raw or "").replace("#", " ").split())
    out = clean if len(clean) <= limit else clean[:limit].rsplit(" ", 1)[0]
    # Invisible-only content is blank for gate purposes (#330 Cf, #331 + Cc/VS/CGJ): such chars survive
    # .split() but render invisible, so judge blankness on the returned text; mixed visible+invisible is
    # returned unchanged (ZWJ/ZWNJ/VS16 shaping inside real words/emoji must survive verbatim).
    return out if any(
        not c.isspace() and unicodedata.category(c) not in ("Cf", "Cc")
        and not 0xFE00 <= ord(c) <= 0xFE0F and not 0xE0100 <= ord(c) <= 0xE01EF and ord(c) != 0x034F
        for c in out) else ""


def _number(raw: object) -> Optional[float]:
    try:
        value = float(re.sub(r"[^\d.\-]", "", str(raw)))
    except ValueError:
        return None
    return value if value == value and abs(value) < 1e15 else None


def _items(rows: object, keep) -> list[dict]:
    """Each dict row passed through keep(row) -> cleaned dict or None; bad rows dropped."""
    return [got for row in (rows if isinstance(rows, list) else []) if isinstance(row, dict) and (got := keep(row))]


def _ranked(raw: dict) -> Optional[dict]:
    value, say, name = _number(raw.get("value")), _text(raw.get("say"), 160), _text(raw.get("name"), 22)
    if value is None or value <= 0 or not say or not name:
        return None
    item = {"name": name, "emoji": _text(raw.get("emoji"), 8), "value": value,
            "shown": _text(raw.get("shown"), 12) or f"{value:g}", "say": say}
    if raw.get("model"):
        item["model"] = _text(raw.get("model"), 24)
    return item


def _scene(raw: dict) -> Optional[dict]:
    if not _text(raw.get("say"), 200):
        return None
    kind = str(raw.get("kind") or "fact").strip().lower()
    scene = {"kind": kind if kind in ("hook", "fact", "stat", "outro") else "fact",
             "say": _text(raw.get("say"), 200), "headline": _text(raw.get("headline"), 26),
             "emoji": _text(raw.get("emoji"), 8)}
    if raw.get("model"):
        scene["model"] = _text(raw.get("model"), 24)
    if scene["kind"] == "stat":
        number = _number(raw.get("number"))
        if number is None:
            scene["kind"] = "fact"
        else:
            suffix = _text(raw.get("suffix"), 8)
            if suffix and str(raw.get("suffix")).startswith(" "):  # "18 mo", not "18mo"; "%" stays tight
                suffix = f" {suffix}"
            scene.update(number=number, prefix=_text(raw.get("prefix"), 3), suffix=suffix,
                         label=_text(raw.get("label"), 30))
    return scene


def _race(reply: dict) -> Optional[dict]:
    # A blank emoji drops the key, never the row: every frame's values align to series by index, so the
    # row (and its bars) must stay even when the renderer has no flag to show for it (#328).
    def _series(r: dict) -> Optional[dict]:
        name, emoji = _text(r.get("name"), 16), _text(r.get("emoji"), 8)
        return {"name": name, **({"emoji": emoji} if emoji else {})} if name else None

    series = _items(reply.get("series"), _series)
    n = len(series)

    # A value _number cannot parse, or a negative one, drops the whole frame: inventing 0.0 or clamping
    # would draw a bar the provider never said, and dropping one value would shift every later series.
    # A provider-said 0 parses to 0.0 and stays. Excess values past the first n are trimmed as before.
    def _frame(r: dict) -> Optional[dict]:
        label = _text(r.get("label"), 10)
        if not label or not isinstance(r.get("values"), list) or len(r["values"]) < n:
            return None
        values = [_number(v) for v in r["values"][:n]]
        return {"label": label, "values": values} if all(v is not None and v >= 0 for v in values) else None

    frames = _items(reply.get("frames"), _frame)
    beats = _items(reply.get("beats"), lambda r: {"say": _text(r.get("say"), 160)} if _text(r.get("say"), 160) else None)
    if not 3 <= n <= 8 or len(frames) < 2 or not beats:
        return None
    return {"unit": _text(reply.get("unit"), 28), "series": series, "frames": frames, "beats": beats}


def clean(template: str, reply: object) -> Optional[dict]:
    """The AI reply made safe for the template, or None when it is unusable (missing scenes or numbers)."""
    if not isinstance(reply, dict) or template not in TEMPLATES:
        return None
    if template == "story":  # story.clean validates the narration, cast and shot plan — against the
        # CARTOON's catalog, the renderer that draws it (offering film names here re-creates the
        # silent office->lake / woman_formal->ranger bridge, 2026-12-27).
        from . import story

        got = story.clean(reply, story.cartoon_catalog())
        return {**got, "template": "story"} if got is not None else None
    head = {"schema": SCHEMA, "template": template, "title": _text(reply.get("title"), 40)}
    if template == "facts":
        scenes = _items(reply.get("scenes"), _scene)
        return {**head, "scenes": scenes} if len(scenes) >= 4 else None
    hook, outro = _text(reply.get("hook"), 160), _text(reply.get("outro"), 160)
    if not hook or not outro:
        return None
    ends = {"hook": hook, "outro": outro}
    if template in ("ranking", "sizes"):
        items = sorted(_items(reply.get("items"), _ranked), key=lambda it: it["value"])
        if len(items) < 3:
            return None
        model = _text(reply.get("model"), 24) if isinstance(reply.get("model"), str) else ""
        extra = {"model": model} if model else {}
        measure = _text(reply.get("measure"), 24) if isinstance(reply.get("measure"), str) else ""
        if measure:  # blank-after-strip drops the key (the renderer then falls back to the model's own
            extra["measure"] = measure  # dimension); any other truthy value still ≠ "volume" -> linear
        return {**head, "unit": _text(reply.get("unit"), 24), **ends, "items": items, **extra}
    if template == "barrace":
        race = _race(reply)
        return {**head, **ends, **race} if race else None
    if template == "map":
        rows = _items(reply.get("countries"), lambda r: {
            "name": _text(r.get("name"), 32), "flag": _text(r.get("flag"), 8), "shown": _text(r.get("shown"), 14),
            "say": _text(r.get("say"), 160)} if _text(r.get("name"), 32) and _text(r.get("say"), 160) else None)
        return {**head, **ends, "countries": rows} if len(rows) >= 2 else None
    if template == "timeline":
        rows = _items(reply.get("events"), lambda r: {
            "year": _text(r.get("year"), 10), "title": _text(r.get("title"), 24), "emoji": _text(r.get("emoji"), 8),
            "say": _text(r.get("say"), 160), **({"model": _text(r["model"], 24)} if r.get("model") else {})}
            if _text(r.get("year"), 10) and _text(r.get("say"), 160) else None)
        return {**head, **ends, "events": rows} if len(rows) >= 3 else None

    def place(r: dict) -> Optional[dict]:
        lat, lon = _number(r.get("lat")), _number(r.get("lon"))
        if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180 or not _text(r.get("say"), 160):
            return None
        return {"name": _text(r.get("name"), 22), "emoji": _text(r.get("emoji"), 8), "lat": lat, "lon": lon,
                "shown": _text(r.get("shown"), 14), "say": _text(r.get("say"), 160)}
    rows = _items(reply.get("places"), place)
    return {**head, **ends, "places": rows} if len(rows) >= 2 else None


def lines(script: dict) -> list[str]:
    """What the narrator says, one line per scene, in scene order."""
    if "scenes" in script:  # facts and story3d
        return [s["say"] for s in script["scenes"]]
    return [script["hook"], *(row["say"] for row in script[_BEATS[script["template"]]]), script["outro"]]


# How many beats (the template's narrated list, or the facts' scenes) a Short of about this many seconds holds.
SIZES = {30: {"ranking": 4, "sizes": 4, "facts": 6, "barrace": 3, "map": 3, "timeline": 4, "globe": 3, "story": 4},
         45: {"ranking": 5, "sizes": 5, "facts": 8, "barrace": 4, "map": 4, "timeline": 5, "globe": 4, "story": 6},
         60: {"ranking": 7, "sizes": 7, "facts": 10, "barrace": 5, "map": 6, "timeline": 7, "globe": 6, "story": 8}}


def write(template: str, topic: str, lang: str, tone: str, seconds: int = 45) -> Optional[dict]:
    """Ask the AI chain once for this video's script; None when no provider answers usably. Raises ai.AIBusy when
    every model is at its limit, so a queued job can wait for one."""
    from app.clipper import ai

    if template == "story":  # the story writer: narration, shot plan and the fact-check, drawn by the 2D cartoon
        from . import story

        got = story.write(topic, seconds, catalog=story.cartoon_catalog())
        if got is not None:
            got["template"] = "story"
        return got
    fill = {"n": SIZES.get(seconds, SIZES[45])[template], "lo": max(20, seconds - 8), "hi": seconds,
            "topic": topic, "tone": tone, "lang": _LANG[lang]}
    prompt = {"ranking": _RANKING, "sizes": _SIZES, "facts": _FACTS, "barrace": _BARRACE, "map": _MAP,
              "timeline": _TIMELINE, "globe": _GLOBE}[template].format(**fill)
    return clean(template, ai.ask_json(prompt))
