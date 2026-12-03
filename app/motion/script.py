"""One AI call per video: the narration plus the scene data a template draws, as JSON.

Every field the AI returns is checked here before a template sees it: a template is code and must never be handed
a missing number or a 60-character label it cannot fit.
"""
from __future__ import annotations

import re
from typing import Optional

# Stdlib only at import (the AI client loads in `write`): the SaaS web process validates scripts with this module.
TEMPLATES = ("ranking", "facts")
TONES = ("curious", "dramatic", "funny", "inspiring")

_LANG = {
    "en": ("English for a global audience (US/UK/EU viewers): plain, punchy, spoken, contractions welcome. In every "
           "'say' field write numbers and units as words ('thirty percent', 'zero degrees Celsius'), never digits or "
           "symbols, because the voice reads them aloud"),
    "hi": ("natural spoken Hindi in Devanagari script, the way popular Indian YouTubers talk (English loanwords "
           "written in Devanagari, never stiff Sanskritised Hindi). In every 'say' field write numbers as Hindi "
           "words (e.g. 'आठ सौ अट्ठाईस मीटर'), never digits, because the voice reads them aloud"),
}

_RANKING = """You write a viral {lo}-{hi} second YouTube Short in the "3D ranking" format: {n} things compared on one
measurable number, revealed from smallest to biggest as 3D pillars rise. Topic: {topic!r}. Tone: {tone}.
Language for everything spoken and every label: {lang}.
Rules:
- Use real, well-known, verifiable figures (round them). If unsure of a figure, pick a different item.
- "items" ascending by value, exactly {n}. The last is the biggest and the payoff.
- name: 1-3 words, max 18 characters. emoji: one emoji that pictures it. value: a plain number (no units).
  shown: the value as printed on screen with its unit, max 10 characters (e.g. "828 m", "$2.1T", "1.4B").
- say (per item): 9-14 spoken words that name the item and add a surprising detail, not just the number.
- hook: 8-12 spoken words, a curiosity gap that makes people stay to the end. title: 2-5 words for the screen.
- outro: 8-12 spoken words, a question that makes people comment.
- unit: what the number measures, 1-3 words (e.g. "height", "net worth").
Reply with JSON only:
{{"title": "...", "unit": "...", "hook": "...", "items": [{{"name": "...", "emoji": "...", "value": 0, "shown": "...", "say": "..."}}], "outro": "..."}}"""

_FACTS = """You write a viral {lo}-{hi} second faceless YouTube Short in the "kinetic facts" format (like the best global
fact/what-if channels): big animated words and emoji on screen, a narrator, one idea per beat. Topic: {topic!r}.
Tone: {tone}. Language for everything spoken and every on-screen word: {lang}.
Rules:
- {n} scenes. Scene 1 kind "hook", last scene kind "outro", the rest "fact" or "stat" (at least two "stat").
- say: 8-15 spoken words per scene. Build a story with a twist, not a list of trivia. Only well-established,
  textbook-correct science or history; no speculation stated as fact. A stat's number must be the number said.
- headline: the 1-4 words that hit hardest in that scene (max 22 characters), shown huge on screen.
- emoji: one emoji that pictures the scene.
- stat scenes only: number (a plain number, no units, max 1 decimal), prefix (e.g. "$" or ""), suffix (e.g. "%",
  " km", "x", " years", max 8 characters), label (what the number is, max 26 characters).
- outro: a question that makes people comment.
- title: 2-5 words for the screen.
Reply with JSON only:
{{"title": "...", "scenes": [{{"kind": "hook", "say": "...", "headline": "...", "emoji": "..."}}, {{"kind": "stat", "say": "...", "headline": "...", "emoji": "...", "number": 0, "prefix": "", "suffix": "", "label": "..."}}]}}"""


def _text(raw: object, limit: int) -> str:
    clean = " ".join(str(raw or "").replace("#", " ").split())
    return clean if len(clean) <= limit else clean[:limit].rsplit(" ", 1)[0]


def _number(raw: object) -> Optional[float]:
    try:
        value = float(re.sub(r"[^\d.\-]", "", str(raw)))
    except ValueError:
        return None
    return value if value == value and abs(value) < 1e15 else None


def clean(template: str, reply: object) -> Optional[dict]:
    """The AI reply made safe for the template, or None when it is unusable (missing scenes or numbers)."""
    if not isinstance(reply, dict):
        return None
    title = _text(reply.get("title"), 40)
    if template == "ranking":
        items = []
        for raw in reply.get("items") or []:
            if not isinstance(raw, dict):
                continue
            value = _number(raw.get("value"))
            say = _text(raw.get("say"), 160)
            name = _text(raw.get("name"), 22)
            if value is None or value <= 0 or not say or not name:
                continue
            items.append({"name": name, "emoji": _text(raw.get("emoji"), 8), "value": value,
                          "shown": _text(raw.get("shown"), 12) or f"{value:g}", "say": say})
        hook, outro = _text(reply.get("hook"), 160), _text(reply.get("outro"), 160)
        if len(items) < 3 or not hook or not outro:
            return None
        items.sort(key=lambda it: it["value"])
        return {"template": template, "title": title, "unit": _text(reply.get("unit"), 24),
                "hook": hook, "items": items, "outro": outro}
    scenes = []
    for raw in reply.get("scenes") or []:
        if not isinstance(raw, dict) or not _text(raw.get("say"), 200):
            continue
        kind = str(raw.get("kind") or "fact").strip().lower()
        scene = {"kind": kind if kind in ("hook", "fact", "stat", "outro") else "fact",
                 "say": _text(raw.get("say"), 200), "headline": _text(raw.get("headline"), 26),
                 "emoji": _text(raw.get("emoji"), 8)}
        if scene["kind"] == "stat":
            number = _number(raw.get("number"))
            if number is None:
                scene["kind"] = "fact"
            else:
                scene.update(number=number, prefix=_text(raw.get("prefix"), 3), suffix=_text(raw.get("suffix"), 9),
                             label=_text(raw.get("label"), 30))
        scenes.append(scene)
    if len(scenes) < 4:
        return None
    return {"template": template, "title": title, "scenes": scenes}


def lines(script: dict) -> list[str]:
    """What the narrator says, one line per scene, in scene order."""
    if script["template"] == "ranking":
        return [script["hook"], *(it["say"] for it in script["items"]), script["outro"]]
    return [s["say"] for s in script["scenes"]]


# How many beats a Short of about this many seconds holds (a beat is one spoken line of 4-5 s).
SIZES = {30: {"ranking": 4, "facts": 6}, 45: {"ranking": 5, "facts": 8}, 60: {"ranking": 7, "facts": 10}}


def write(template: str, topic: str, lang: str, tone: str, seconds: int = 45) -> Optional[dict]:
    """Ask the AI chain once for this video's script; None when no provider answers usably. Raises ai.AIBusy when
    every model is at its limit, so a queued job can wait for one."""
    from app.clipper import ai

    n = SIZES.get(seconds, SIZES[45])[template]
    prompt = (_RANKING if template == "ranking" else _FACTS).format(n=n, lo=max(20, seconds - 8), hi=seconds,
                                                                    topic=topic, tone=tone, lang=_LANG[lang])
    return clean(template, ai.ask_json(prompt))
