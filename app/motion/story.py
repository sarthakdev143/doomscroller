"""The story3d writer: a topic in, a narrated story and the shot plan that depicts it out (docs/saas/story-playbook.md).

    script = story.write("the woman who survived falling 10,000 metres")   # 3 AI calls

1. One call writes the story the Zack D. Films way (the playbook in the prompt) and, per line, the shots that show it:
   the subject, its action clip, expression, props, the place and the camera move, from the catalogs below only.
2. One call scores it on hook, curiosity gap, escalation, twist and payoff and rewrites it once when any score is weak.
3. review.check fact-checks every line and applies the fixes it is sure of.
``clean`` validates the reply: anything outside a catalog becomes the closest real entry, or is dropped, and every such
substitution is listed in the script's ``plan_report`` so a beat never silently shows something generic.
Stdlib only at import (the AI client loads in ``write``).
"""
from __future__ import annotations

import difflib
import json
import re
from typing import Optional

from . import film3d
from . import script as scripts

# Who can be cast: MPFB presets (app/motion/blender/people.py) and the committed animal models (dim, real size).
PEOPLE = {"woman": "a young woman in casual clothes", "woman_formal": "a young woman in a smart suit, hair in a bun "
          "(a flight attendant, an office worker)", "woman_athletic": "a woman in a dark tight sports suit (a diver, "
          "an athlete)", "man": "a young man in casual clothes", "man_formal": "a man in a suit",
          "man_worker": "a man in work overalls (a mechanic, a doctor's scrubs stand-in)"}
ANIMALS = {"whale": ("l", 30), "shark": ("l", 6), "trex": ("l", 12), "horse": ("l", 2.4), "dog": ("l", 0.9),
           "cat": ("l", 0.5), "cow": ("l", 2.4)}
EXPRESSIONS = ("neutral", "smile", "shock", "fear", "sad", "tired", "asleep", "pain")
MOVES = ("push_in", "pull_out", "orbit", "follow", "crane_up", "crane_down", "static", "reveal")
SIZES = ("wide", "medium", "close", "ecu")
KINDS = ("hook", "beat", "reveal", "outro")
# Words the writer may use for a catalog entry. Anything else goes to difflib's closest match, else it is dropped.
SYNONYMS = {
    "action": {"sleep": "lie", "sleeping": "lie", "lying": "lie", "nap": "lie", "faint": "fall", "collapse": "fall",
               "scream": "shock", "panic": "shock", "gasp": "shock", "surprised": "shock", "phone": "talk",
               "call": "talk", "speak": "talk", "explain": "gesture", "point": "gesture", "sip": "drink",
               "stand": "idle", "wait": "idle", "look": "idle", "think": "idle", "jog": "run", "sprint": "run",
               "sitting": "sit", "typing": "type", "work": "type", "stretch": "yawn", "weep": "cry", "sob": "cry",
               "float": "swim", "fly": "swim", "freefall": "fall", "grab": "pickup", "pick": "pickup"},
    "place": {"airplane": "cabin", "plane": "cabin", "aircraft": "cabin", "clouds": "sky", "air": "sky",
              "mountain": "snow", "forest": "snow", "winter": "snow", "living room": "room", "apartment": "room",
              "home": "room", "house": "room", "bed": "bedroom", "city": "street", "road": "street",
              "sea": "ocean", "underwater": "ocean", "clinic": "hospital", "ward": "hospital", "desk": "office"},
    "expression": {"happy": "smile", "scared": "fear", "afraid": "fear", "terrified": "fear", "surprised": "shock",
                   "exhausted": "tired", "sleepy": "tired", "sleeping": "asleep", "hurt": "pain", "calm": "neutral",
                   "worried": "sad", "confused": "neutral"},
}


def _props() -> dict:
    return {k: v for k, v in film3d.MANIFEST["props"].items() if not k.startswith("_")}


def _closest(value: object, allowed, field: str, where: str, report: list, default: Optional[str] = None):
    """``value`` if it is in ``allowed``, else its synonym or closest entry (reported), else ``default`` (reported)."""
    raw = str(value or "").strip().lower().replace("-", "_")
    if raw in allowed:
        return raw
    pick = SYNONYMS.get(field, {}).get(raw.replace("_", " "))
    if field == "prop":
        props = _props()
        pick = next((k for k, v in props.items() if raw.replace("_", " ") in v.get("words", [])), None)
    if pick is None:
        near = difflib.get_close_matches(raw, list(allowed), n=1, cutoff=0.6)
        pick = near[0] if near else default
    if raw:
        report.append({"at": where, "field": field, "asked": raw, "used": pick})
    return pick


def clean(reply: object) -> Optional[dict]:
    """The writer's reply made safe for film3d: the cast, scenes with their shots, every name from a catalog.
    None when fewer than 4 scenes survive or a scene has no shot that shows anyone."""
    if not isinstance(reply, dict):
        return None
    report: list = []
    props = _props()
    cast = {}
    for c in reply.get("cast") if isinstance(reply.get("cast"), list) else []:
        cid = re.sub(r"[^a-z0-9_]", "", str((c or {}).get("id", "")).lower())[:16] if isinstance(c, dict) else ""
        if not cid or cid in cast:
            continue
        kind = _closest(c.get("kind"), {*PEOPLE, *ANIMALS}, "cast", f"cast {cid}", report, "woman")
        dim, size = ANIMALS.get(kind, ("h", 1.75 if kind.startswith("man") else 1.66))
        cast[cid] = {"model": kind if kind in ANIMALS else f"mpfb:{kind}", "size": size, "dim": dim,
                     "look": scripts._text(c.get("look"), 160)}
    if not cast:
        return None
    scenes = []
    for i, s in enumerate(reply.get("scenes") if isinstance(reply.get("scenes"), list) else []):
        say = scripts._text((s or {}).get("say"), 220) if isinstance(s, dict) else ""
        if not say:
            continue
        place = _closest(s.get("place"), film3d.PLACES, "place", f"scene {i}", report, "room")
        shots = []
        for j, sh in enumerate(s.get("shots") if isinstance(s.get("shots"), list) else []):
            if not isinstance(sh, dict):
                continue
            where = f"scene {i} shot {j}"
            who = str(sh.get("subject") or "").lower()
            if who not in cast:
                report.append({"at": where, "field": "subject", "asked": who, "used": None})
                continue
            others = []
            for o in sh.get("others") if isinstance(sh.get("others"), list) else []:
                ow = str((o or {}).get("who") or "").lower() if isinstance(o, dict) else ""
                if ow in cast and ow != who:
                    others.append({"who": ow, "action": _closest(o.get("action"), film3d.ACTIONS, "action", where,
                                                                 report, "idle"),
                                   "expression": _closest(o.get("expression"), EXPRESSIONS, "expression", where,
                                                          report, "neutral")})
            shot_props = []
            for p in sh.get("props") if isinstance(sh.get("props"), list) else []:
                name = _closest(p, props, "prop", where, report)
                if name and name not in shot_props:
                    shot_props.append(name)
            shots.append({
                "cut_on": scripts._text(sh.get("cut_on"), 30),
                "subject": who, "others": others[:3], "props": shot_props[:3],
                "action": _closest(sh.get("action"), film3d.ACTIONS, "action", where, report, "idle"),
                "expression": _closest(sh.get("expression"), EXPRESSIONS, "expression", where, report, "neutral"),
                "camera": _closest(sh.get("camera"), MOVES, "camera", where, report, "push_in"),
                "size": _closest(sh.get("size"), SIZES, "size", where, report, "medium"),
                "shows": scripts._text(sh.get("shows"), 160)})
        if not shots:
            return None
        kind = str(s.get("kind") or "beat").lower()
        scenes.append({"kind": kind if kind in KINDS else "beat", "say": say, "place": place, "shots": shots[:3]})
    if len(scenes) < 4:
        return None
    return {"schema": scripts.SCHEMA, "template": "story3d", "title": scripts._text(reply.get("title"), 60),
            "cast": cast, "scenes": scenes, "plan_report": report}


_RULES = """How Zack D. Films tells a story (docs/saas/story-playbook.md):
- HOOK: the very first words state the strange true event, mid-action, third person, past tense, about one concrete
  person ("The dog was hit by a car, and although he survived...", "She rolled the last body into the cooler, then...").
  Never open on a date, a name or a summary; never "Did you know", "Imagine", "In this video", no question first.
- CURIOSITY GAP: the hook leaves out the why; line 2 adds an odd detail that makes the viewer need the answer.
- ESCALATION: 3-5 lines, each raising the stakes or the strangeness, chained by cause and effect with "but", "so",
  "then", "until", "eventually". A story, never a list of facts. One line may explain the mechanism plainly.
- TWIST or REVEAL at about 80%: the fact that changes how everything before it reads.
- PAYOFF: a short last line that resolves the gap with irony or feeling. No call to action, no "comment below".
- PACE: {words} words in total (2.7 words a second), 8-18 words a line, plain everyday words, numbers as people say
  them. Tone: calm, confident, intrigued, a touch of drama by understatement; no exclamation marks, no hype words.
- Punctuation is delivery: a comma where the narrator breathes, "..." only right before the twist.
- EVERY line is something a camera can film: a person doing a concrete thing in a concrete place.
- Only well-established, documented facts. Real people keep their real names, dates and places."""

_WRITE = """You write and direct a {lo}-{hi} second 3D-animated YouTube Short in the style of Zack D. Films about:
{topic!r}. Language: English.
""" + _RULES + """
Then direct it. Each line happens in ONE place (all its shots share it). Give each line 1-2 shots (3 only for the
twist): a new shot ONLY when the story moves to a new time, a reaction, a reveal or a new person; otherwise one shot
holds while the camera moves. Each shot literally depicts its words: who is seen, what they do, their expression,
what they hold or use, where they are. Props must fit the era and place.
Choose only from these lists (the renderer has nothing else):
- cast kinds: {people} | animals: {animals}
- places: {places}
- actions (motion capture): {actions}
- expressions: {expressions}
- props: {props}
- camera moves: {moves} (reveal = pull back from a small subject to show something huge behind it); sizes: {sizes}
Reply with JSON only:
{{"title": "2-6 words", "cast": [{{"id": "vesna", "kind": "woman_formal", "look": "who they are, 10-20 words"}}],
"scenes": [{{"kind": "hook|beat|reveal|outro", "say": "...", "place": "...",
"shots": [{{"cut_on": "the word of this line where the shot starts (first shot: the first word)", "subject": "vesna",
"action": "...", "expression": "...", "props": ["..."], "camera": "...", "size": "...",
"others": [{{"who": "...", "action": "...", "expression": "..."}}], "shows": "what the viewer sees, 8-20 words"}}]}}]}}"""

_REVIEW = """You are the story editor of Zack D. Films. Score this Short's script from 1 to 10 on each of: hook (the
strange event stated in the first words), curiosity (a gap the viewer needs closed), escalation (each line raises
the stakes, cause and effect), twist (a late reveal that reframes the story), payoff (a short satisfying last line),
picture (every shot literally shows its words with the listed assets). The rules it must follow:
""" + _RULES + """
The script: {script}
If every score is 8 or more, reply {{"scores": {{...}}, "rewrite": null}}. Otherwise rewrite the whole script to fix
the weak parts (same JSON shape, same catalogs, same facts, same length) and reply
{{"scores": {{...}}, "weak": "what was weak, 20 words", "rewrite": {{...the full script...}}}}. JSON only."""


def write(topic: str, seconds: int = 38) -> Optional[dict]:
    """The story and its shot plan, self-reviewed and fact-checked. -> the script (with ``review`` scores, the
    fact-check ``checks`` and the ``plan_report``), or None when no model answers usably. Raises ai.AIBusy."""
    from app.clipper import ai
    from . import review

    words = round(seconds * 2.7)
    fill = {"topic": topic, "lo": seconds - 6, "hi": seconds + 4, "words": f"{words - 10}-{words + 10}",
            "people": ", ".join(f"{k} ({v})" for k, v in PEOPLE.items()), "animals": ", ".join(ANIMALS),
            "places": ", ".join(film3d.PLACES), "actions": ", ".join(film3d.ACTIONS),
            "expressions": ", ".join(EXPRESSIONS), "props": ", ".join(_props()), "moves": ", ".join(MOVES),
            "sizes": ", ".join(SIZES)}
    first = ai.ask_json(_WRITE.format(**fill))
    out = clean(first)
    if out is None:
        return None
    reply = ai.ask_json(_REVIEW.format(script=json.dumps(first, ensure_ascii=False), **fill)) or {}
    better = clean(reply.get("rewrite")) if reply.get("rewrite") else None
    scores = reply.get("scores") if isinstance(reply.get("scores"), dict) else {}
    out = better or out
    out["review"] = {"scores": scores, "weak": scripts._text(reply.get("weak"), 200), "rewritten": better is not None}
    checked = review.check(out, topic=topic, lang="en")
    return {**checked["script"], "review": out["review"], "plan_report": out["plan_report"],
            "checks": checked["checks"], "post": checked["post"]}


if __name__ == "__main__":  # python -m app.motion.story "the topic" OUT.json
    import sys
    from pathlib import Path

    got = write(sys.argv[1])
    if got is None:
        raise SystemExit("no model wrote a usable story")
    Path(sys.argv[2]).write_text(json.dumps(got, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"review": got["review"], "substitutions": len(got["plan_report"]),
                      "flagged": [k for k, v in got["checks"].items() if v.get("flagged")]}, indent=1))
