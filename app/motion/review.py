"""The trust step of "Prompt to video": a script as the beats a customer reviews, the AI's check of every claim in it,
and a rewrite of one beat. The SaaS worker calls these through saas.jobs.engine; nothing here renders.

AI budget per video: script.write is one call, `check` one more (it also writes the publish package), and each beat
the customer asks to rewrite is one small call (`rewrite`; the SaaS caps how many). A claim the check is not sure of
is flagged for the customer, never fixed or passed silently: only a fix the check is sure of is applied, and it is
shown as a correction.
"""
from __future__ import annotations

import json
import math
from typing import Optional

from app.clipper import languages  # stdlib only; the AI client loads in check and rewrite (the web process uses beats)

from . import script as scripts

CONFIDENT = 70  # a verdict at least this sure is not flagged; a fix at least this sure is applied
VERDICTS = ("ok", "wrong", "unsure", "none")
_FIXED = ("id", "kind")  # what a beat is, never edited
# The most characters script.clean keeps of each field, per template (the review screen's input limits; a test keeps
# them in step with clean).
LIMITS = {
    "ranking": {"title": 40, "unit": 24, "say": 160, "name": 22, "emoji": 8, "shown": 12},
    "sizes": {"title": 40, "unit": 24, "say": 160, "name": 22, "emoji": 8, "shown": 12},
    "facts": {"title": 40, "say": 200, "headline": 26, "emoji": 8, "prefix": 3, "suffix": 9, "label": 30},
    "barrace": {"title": 40, "unit": 28, "say": 160},
    "map": {"title": 40, "say": 160, "name": 32, "flag": 8, "shown": 14},
    "timeline": {"title": 24, "say": 160, "year": 10, "emoji": 8},
    "globe": {"title": 40, "say": 160, "name": 22, "emoji": 8, "shown": 14},
    "story": {"title": 60, "say": 220},
}
_SORTED = ("ranking", "sizes")  # script.clean orders these by value, so an edited number can move its beat


def _jsonable(value: object) -> bool:
    """A fix value that can be stored in the review JSON: no non-finite float anywhere inside it (#278)."""
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(_jsonable(v) for v in value.values())
    if isinstance(value, list):
        return all(_jsonable(v) for v in value)
    return True


def beats(script: dict) -> list[dict]:
    """The script in narration order, one beat per spoken line: {"id", "say", and what the template shows}."""
    if "scenes" in script:  # facts and story3d
        return [{"id": f"scenes.{i}", **s} for i, s in enumerate(script["scenes"])]
    rows = scripts._BEATS[script["template"]]
    return [{"id": "hook", "say": script["hook"]},
            *({"id": f"{rows}.{i}", **row} for i, row in enumerate(script[rows])),
            {"id": "outro", "say": script["outro"]}]


def _shown(script: dict) -> dict:
    """What the screen shows outside the beats (a bar race's series and its numbers over time)."""
    return {k: script[k] for k in ("series", "frames") if k in script}


def rebuild(script: dict, edited: list, heading: Optional[dict] = None) -> tuple[dict, dict]:
    """`script` with these beats (every beat of it once, by id, in narration order) and heading ({"title", "unit"}),
    validated as the AI's own script is (script.clean). -> (the new script, {old beat id: new beat id}): a ranking
    reveals its items smallest first, so a changed number can move a beat. Raises ValueError (customer-safe text)."""
    olds = beats(script)
    by_id = {b.get("id"): b for b in edited if isinstance(b, dict)} if isinstance(edited, list) else {}
    if len(edited or []) != len(olds) or set(by_id) != {b["id"] for b in olds}:
        raise ValueError("Send every beat of the script once.")
    merged = [{**old, **{k: v for k, v in by_id[old["id"]].items() if k in old and k not in _FIXED}} for old in olds]
    if script["template"] in ("story3d", "story"):  # edits change words; the shot plan stays as reviewed
        if script["template"] == "story3d" and not all(
                isinstance(m.get("say"), str) and scripts._text(m.get("say"), 220) for m in merged):
            raise ValueError("Every beat needs its words.")
        out = {**script, "scenes": [{**{k: v for k, v in m.items() if k != "id"},
                                     **({"say": scripts._text(m.get("say"), 220)} if script["template"] == "story3d"
                                        else {})} for m in merged]}
        if not all(scripts._text(s.get("say"), 220) for s in out["scenes"]):
            raise ValueError("Every beat needs its words.")
        if script["template"] == "story":  # the cartoon draws only its catalog; reject undrawable edits now (#116)
            from . import story
            from .cartoon import product

            cast = script.get("cast") if isinstance(script.get("cast"), dict) else {}
            raw = {**out, "cast": [{"id": cid, "kind": str(v.get("model", "")).removeprefix("mpfb:"),
                                    "look": v.get("look", "")} for cid, v in cast.items() if isinstance(v, dict)]}
            cleaned = story.clean(raw, story.cartoon_catalog())
            if cleaned is None:
                raise ValueError("The shots must fit what the cartoon can draw.")
            try:
                product._require_cartoon_drawable({}, cleaned)
            except ValueError as exc:
                raise ValueError(f"The shots must fit what the cartoon can draw: {exc}") from None
            scenes = []
            for i, scene in enumerate(cleaned["scenes"]):
                if out["scenes"][i].get("shots") == script["scenes"][i].get("shots"):
                    scene = {**scene, "shots": script["scenes"][i].get("shots")}
                scenes.append(scene)
            return {**script, **cleaned, "scenes": scenes, "template": "story",
                    "plan_report": script.get("plan_report", cleaned["plan_report"])}, {
                        b["id"]: b["id"] for b in olds}
        return out, {b["id"]: b["id"] for b in olds}
    head = {k: (heading or {}).get(k, script.get(k)) for k in ("title", "unit") if k in script}
    rest = {k: v for k, v in script.items() if k not in ("schema", "template")}
    if script["template"] == "facts":
        raw = {**rest, **head, "scenes": merged}
        ids = [b["id"] for b in merged]
    else:
        middle = merged[1:-1]
        order = list(range(len(middle)))
        if script["template"] in _SORTED:
            order.sort(key=lambda i: scripts._number(middle[i].get("value")) or 0.0)
        raw = {**rest, **head, "hook": merged[0]["say"], scripts._BEATS[script["template"]]: [middle[i] for i in order],
               "outro": merged[-1]["say"]}
        ids = ["hook", *(middle[i]["id"] for i in order), "outro"]
    out = scripts.clean(script["template"], raw)
    if out is None or len(beats(out)) != len(olds):
        raise ValueError("Every beat needs its words, and every number must be a number above zero.")
    return out, dict(zip(ids, (b["id"] for b in beats(out))))


def _lang(lang: str) -> str:
    return scripts._LANG.get(lang) or languages.label(lang) or lang


_CHECK = """You are the fact-checker of a faceless YouTube Short before it is published. Topic: {topic!r}.
Its title: {title!r}. Every beat of its script as JSON (its id, what the narrator says, and what is shown on screen):
{beats}
Also on screen (judge these numbers in the "hook" beat's entry): {shown}
For EVERY beat give one entry: does it state a fact or a number, and is that right by well-established, documented
knowledge (encyclopedias, official figures)? Check EVERY number shown on screen (value, shown, number, year, lat/lon,
the chart's values), not only the narration; a number on screen and the number said must agree.
Check category membership too: every entry of a list must truly belong to the category the title and topic name, by
its strict definition (in "tallest buildings" a tower or mast such as Tokyo Skytree or the CN Tower is NOT a building;
a dwarf planet is not a planet). An entry that does not belong is "wrong", whatever its numbers, and its fix replaces
it with the right member of the category (its name and figures).
- verdict: "ok" (correct), "wrong" (incorrect), "unsure" (you cannot confirm it) or "none" (no factual claim).
- confidence: 0-100, how sure you are of your verdict.
- fix: only when wrong, the corrected fields of that beat under the same names (e.g. {{"value": 828, "shown": "828 m",
  "say": "..."}}), in the script's language and style; otherwise null.
- note: why, at most 20 words. source: where it is documented (name a source; never invent one).
Then the publish package of the corrected video, written in {style}: title (at most 90 characters, a curiosity hook),
description (2-3 sentences), hashtags (3-6, each starting with #).
Reply with JSON only:
{{"claims": [{{"id": "...", "verdict": "ok", "confidence": 90, "fix": null, "note": "...", "source": "..."}}],
"post": {{"title": "...", "description": "...", "hashtags": ["#..."]}}}}"""

_REWRITE = """Rewrite one beat of a faceless YouTube Short about {topic!r}. Tone: {tone}. Language for everything
spoken and shown: {lang}. The whole script as JSON, for context:
{beats}
Rewrite beat {id!r} only: a fresher line doing the same job in the story, with the same fields and the same limits
(a number stays a plain number). Use only well-established, documented facts. Then judge your own beat as a
fact-checker would: verdict "ok", "unsure" or "none" (no factual claim), confidence 0-100, a note (at most 20 words)
and a named source.
Reply with JSON only: {{"beat": {{...the same fields...}}, "verdict": "ok", "confidence": 90, "note": "...", "source": "..."}}"""


def _verdict(raw: dict) -> dict:
    verdict = str(raw.get("verdict") or "").strip().lower()
    try:
        confidence = max(0, min(100, int(float(raw.get("confidence")))))
    except (TypeError, ValueError, OverflowError):
        confidence = 0
    return {"verdict": verdict if verdict in VERDICTS else "unsure", "confidence": confidence,
            "note": scripts._text(raw.get("note"), 160), "source": scripts._text(raw.get("source"), 120)}


def _flagged(entry: dict) -> bool:
    if entry["verdict"] == "none":
        return False
    return entry["verdict"] in ("unsure", "unchecked") or entry["confidence"] < CONFIDENT or (
        entry["verdict"] == "wrong" and not entry.get("corrected"))


def _post(raw: object, script: dict) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    tags: list[str] = []
    for t in raw.get("hashtags") if isinstance(raw.get("hashtags"), list) else []:
        tag = languages.hashtag(t)[:40]
        if tag and f"#{tag}" not in tags:
            tags.append(f"#{tag}")
    return {"title": scripts._text(raw.get("title"), 100) or script.get("title") or "",
            "description": " ".join(str(raw.get("description") or "").split())[:600], "hashtags": tags[:6]}


def check(script: dict, *, topic: str, lang: str) -> dict:
    """One AI call: a verdict on every beat, the fixes it is sure of applied, and the publish package.
    -> {"script", "checks": {beat id: {verdict, confidence, note, source, corrected?, flagged}}, "post"}. A beat the
    reply leaves out, or every beat when no model answers usably, is flagged "unchecked". Raises ai.AIBusy."""
    from app.clipper import ai

    current = beats(script)
    style = languages.get(lang).title_style if languages.get(lang) else "the script's language"
    reply = ai.ask_json(_CHECK.format(topic=topic, style=style, title=script.get("title", ""),
                                      beats=json.dumps(current, ensure_ascii=False),
                                      shown=json.dumps(_shown(script), ensure_ascii=False) if _shown(script) else "nothing"))
    reply = reply if isinstance(reply, dict) else {}
    claims_raw = reply.get("claims")
    claims = ({str(c.get("id")): c for c in claims_raw if isinstance(c, dict)}
              if isinstance(claims_raw, list) else {})
    fixed, checks = [dict(b) for b in current], {}
    for beat in fixed:
        raw = claims.get(beat["id"])
        if raw is None:
            checks[beat["id"]] = {"verdict": "unchecked", "confidence": 0, "source": "",
                                  "note": "Our fact-check could not check this beat. Check it yourself."}
            continue
        entry = _verdict(raw)
        fix = raw.get("fix") if isinstance(raw.get("fix"), dict) else {}
        if entry["verdict"] == "wrong" and entry["confidence"] >= CONFIDENT:
            # A non-finite fix value (1e999/Infinity/NaN) stored raw in corrected would make GET/PUT /script
            # 500 on every load: drop the whole fix, so the beat degrades flagged-uncorrected instead (#278).
            wanted = {k: v for k, v in fix.items() if k in beat and k not in _FIXED and v != beat[k]}
            changes = {} if any(not _jsonable(v) for v in wanted.values()) else \
                {k: [beat[k], v] for k, v in wanted.items()}
            if changes:
                beat.update({k: new for k, (_, new) in changes.items()})
                entry["corrected"] = changes
        checks[beat["id"]] = entry
    try:
        out, moved = rebuild(script, fixed)
    except ValueError:  # a fix the template can't take: none is applied, so each one stays flagged for the customer
        out, moved = script, {b["id"]: b["id"] for b in current}
        for entry in checks.values():
            entry.pop("corrected", None)
    checks = {moved[k]: {**v, "flagged": _flagged(v)} for k, v in checks.items()}
    return {"script": out, "checks": checks, "post": _post(reply.get("post"), out)}


def rewrite(script: dict, beat_id: str, *, topic: str, lang: str, tone: str) -> Optional[tuple[dict, dict, dict]]:
    """One small AI call: beat `beat_id` written afresh, with the AI's verdict on it.
    -> (the new script, {old beat id: new beat id} as rebuild gives it, the beat's check entry), or None when no model
    answers usably. Raises ai.AIBusy."""
    from app.clipper import ai

    current = beats(script)
    old = next((b for b in current if b["id"] == beat_id), None)
    if old is None:
        raise ValueError("No such beat.")
    reply = ai.ask_json(_REWRITE.format(topic=topic, tone=tone, lang=_lang(lang), id=beat_id,
                                        beats=json.dumps(current, ensure_ascii=False)), size=ai.SMALL)
    reply = reply if isinstance(reply, dict) else {}
    new = reply.get("beat")
    if (not isinstance(new, dict) or ("say" in new and not isinstance(new["say"], str))
            or not any(k in old and k not in _FIXED for k in new)):
        return None
    try:
        out, moved = rebuild(script, [{**b, **new, "id": b["id"]} if b["id"] == beat_id else b for b in current])
    except ValueError:
        return None
    entry = {**_verdict(reply), "rewritten": True}
    return out, moved, {**entry, "flagged": _flagged(entry)}
