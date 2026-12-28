"""The story3d writer: a topic in, a narrated story and the shot plan that depicts it out (docs/saas/story-playbook.md).

    script = story.write("the woman who survived falling 10,000 metres")   # 7 AI calls

1. Five calls (one angle each, in parallel) write the story the Zack D. Films way (the playbook in the prompt) and,
   per line, the shots that show it: the subject, its action clip, expression, props, the place and the camera move,
   from the catalogs below only.
2. One call scores the drafts on a viral rubric (hook, irony, comment bait, twist, punchline payoff, picture), picks
   the best and rewrites it once when any of its scores is under 8.
3. review.check fact-checks every line and applies the fixes it is sure of.
``clean`` validates the reply: anything outside a catalog becomes the closest real entry, or is dropped, and every such
substitution is listed in the script's ``plan_report`` so a beat never silently shows something generic.
Stdlib only at import (the AI client loads in ``write``).
"""
from __future__ import annotations

import difflib
import json
import math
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


def _finite(value: object) -> object:
    """AI numbers headed for stored JSON, made finite: a 1e999 score would make the script unserialisable (#278)."""
    if isinstance(value, float):
        return value if math.isfinite(value) else 0
    if isinstance(value, dict):
        return {k: _finite(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_finite(v) for v in value]
    return value


def _props() -> dict:
    return {k: v for k, v in film3d.MANIFEST["props"].items() if not k.startswith("_")}


def film_catalog() -> dict:
    """What the Blender film (film3d) can draw: the default catalog a plan is written and checked against. Another
    renderer passes its own of the same shape (app/motion/cartoon/short.CATALOG)."""
    return {"people": PEOPLE, "animals": ANIMALS, "places": film3d.PLACES, "actions": film3d.ACTIONS,
            "props": _props(), "expressions": EXPRESSIONS, "moves": MOVES, "sizes": SIZES}


def cartoon_catalog() -> dict:
    """What the 2D cartoon (app/motion/cartoon/short.CATALOG) can draw, as a writer's catalog. Loaded lazily:
    the cartoon imports skia, which the film writer must not pull in on idle import."""
    from .cartoon.short import CATALOG

    return CATALOG


def _closest(value: object, allowed, field: str, where: str, report: list, default: Optional[str] = None,
             *, exact_only: bool = False):
    """``value`` if it is in ``allowed``, else its synonym or closest entry (reported), else ``default`` (reported).
    For props ``allowed`` is the catalog's {name: {"words": [...]}}, so a prop's own words match too.

    ``exact_only`` (an explicitly supplied catalog): no synonym, difflib or default rescue — a name the
    renderer cannot draw is reported and returns None, so the caller fails instead of silently drawing
    something else. A synonym is only ever accepted when its target is itself in ``allowed``."""
    raw = str(value or "").strip().lower().replace("-", "_")
    if raw in allowed:
        return raw
    if exact_only:
        if raw:
            report.append({"at": where, "field": field, "asked": raw, "used": None})
        return None
    pick = SYNONYMS.get(field, {}).get(raw.replace("_", " "))
    if pick not in allowed:
        pick = None
    if field == "prop":
        pick = next((k for k, v in allowed.items() if raw.replace("_", " ") in v.get("words", [])), None)
    if pick is None:
        near = difflib.get_close_matches(raw, list(allowed), n=1, cutoff=0.6)
        pick = near[0] if near else default
    if raw:
        report.append({"at": where, "field": field, "asked": raw, "used": pick})
    return pick


def clean(reply: object, catalog: Optional[dict] = None) -> Optional[dict]:
    """The writer's reply made safe for its renderer (``catalog``, film3d's by default): the cast, scenes with their
    shots, every name from the catalog. None when fewer than 4 scenes survive or a scene has no shot that shows
    anyone. Optional fields kept when valid: a scene's ``year``, a shot's own ``place`` (a line that moves between a
    truck and its cab) and its ``strike`` (the word of the line on which something visibly hits the subject).

    With an explicit catalog the clean is exact-only: any name the renderer cannot draw (cast kind, place,
    action, expression, camera, size, prop), a non-list ``props``/``others`` or an unknown or incomplete
    other in ``others`` makes the whole reply None — never a closest-match substitute or silent drop baked
    into the script (2026-12-27). The film default keeps its reported closest-match behaviour."""
    if not isinstance(reply, dict):
        return None
    strict = catalog is not None
    cat = catalog or film_catalog()
    report: list = []
    props = cat["props"]
    people, animals = cat["people"], cat["animals"]
    first_person = next(iter(people))
    cast = {}
    if strict and not isinstance(reply.get("cast"), list):
        return None
    for c in reply.get("cast") if isinstance(reply.get("cast"), list) else []:
        if strict and not isinstance(c, dict):
            return None
        cid = re.sub(r"[^a-z0-9_]", "", str((c or {}).get("id", "")).lower())[:16] if isinstance(c, dict) else ""
        if not cid or cid in cast:
            if strict:
                return None
            continue
        kind = _closest(c.get("kind"), {*people, *animals}, "cast", f"cast {cid}", report,
                        "woman" if "woman" in people else first_person, exact_only=strict)
        if kind is None:
            if strict:
                return None
            continue
        dim, size = animals.get(kind, ("h", 1.75 if kind.startswith("man") else 1.66))
        cast[cid] = {"model": kind if kind in animals else f"mpfb:{kind}", "size": size, "dim": dim,
                     "look": scripts._text(c.get("look"), 160)}
    if not cast:
        return None
    scenes = []
    if strict and not isinstance(reply.get("scenes"), list):
        return None
    for i, s in enumerate(reply.get("scenes") if isinstance(reply.get("scenes"), list) else []):
        if strict and not isinstance(s, dict):
            return None
        say = scripts._text((s or {}).get("say"), 220) if isinstance(s, dict) else ""
        if not say:
            if strict:
                return None
            continue
        places = cat["places"]
        place = _closest(s.get("place"), places, "place", f"scene {i}", report, "room" if "room" in places else
                         places[0], exact_only=strict)
        if strict and place is None:
            return None
        said = {re.sub(r"[^a-z0-9]", "", w.lower()) for w in say.split()}
        raw_shots = s.get("shots")
        if strict and not isinstance(raw_shots, list):
            return None
        if strict and isinstance(raw_shots, list) and len(raw_shots) > 3:
            return None
        shots = []
        for j, sh in enumerate(raw_shots if isinstance(raw_shots, list) else []):
            if not isinstance(sh, dict):
                if strict:
                    return None
                continue
            where = f"scene {i} shot {j}"
            who = str(sh.get("subject") or "").lower()
            if who not in cast and who != film3d.SETUP:
                report.append({"at": where, "field": "subject", "asked": who, "used": None})
                continue
            others = []
            raw_others = sh.get("others")
            if strict and "others" in sh and not isinstance(raw_others, list):
                return None
            if strict and isinstance(raw_others, list) and len(raw_others) > 3:
                return None
            for o in raw_others if isinstance(raw_others, list) else []:
                ow = str((o or {}).get("who") or "").lower() if isinstance(o, dict) else ""
                if ow not in cast or ow == who:
                    if strict:
                        return None
                    continue
                o_action = _closest(o.get("action"), cat["actions"], "action", where, report, "idle",
                                    exact_only=strict)
                o_expression = _closest(o.get("expression"), cat["expressions"], "expression", where, report,
                                        "neutral", exact_only=strict)
                if strict and (o_action is None or o_expression is None):
                    return None
                others.append({"who": ow, "action": o_action, "expression": o_expression})
            shot_props = []
            raw_props = sh.get("props")
            if strict and "props" in sh and not isinstance(raw_props, list):
                return None
            if strict and isinstance(raw_props, list) and len(raw_props) > (8 if who == film3d.SETUP else 3):
                return None
            for p in raw_props if isinstance(raw_props, list) else []:
                if strict and (not isinstance(p, str) or not p.strip()):
                    return None
                name = _closest(p, props, "prop", where, report, exact_only=strict)
                if name and name not in shot_props:
                    shot_props.append(name)
            shot = {
                "cut_on": scripts._text(sh.get("cut_on"), 30),
                "subject": who, "others": others[:3], "props": shot_props[:8 if who == film3d.SETUP else 3],
                "action": _closest(sh.get("action"), cat["actions"], "action", where, report, "idle",
                                   exact_only=strict),
                "expression": _closest(sh.get("expression"), cat["expressions"], "expression", where, report,
                                       "neutral", exact_only=strict),
                "camera": _closest(sh.get("camera"), cat["moves"], "camera", where, report, "push_in",
                                   exact_only=strict),
                "size": _closest(sh.get("size"), cat["sizes"], "size", where, report, "medium",
                                 exact_only=strict),
                "build": sh.get("build") is True and who == film3d.SETUP,
                "shows": scripts._text(sh.get("shows"), 160)}
            if sh.get("place") and sh.get("place") != place:
                shot["place"] = _closest(sh.get("place"), places, "place", where, report, place,
                                         exact_only=strict)
            if strict and (shot["action"] is None or shot["expression"] is None or shot["camera"] is None
                           or shot["size"] is None):
                return None
            strike = re.sub(r"[^a-z0-9]", "", str(sh.get("strike") or "").lower())
            if strike in said:
                shot["strike"] = strike
            shots.append(shot)
        if not shots:
            return None
        kind = str(s.get("kind") or "beat").lower()
        if strict and kind not in KINDS:
            return None
        scene = {"kind": kind if kind in KINDS else "beat", "say": say, "place": place, "shots": shots[:3]}
        if isinstance(s.get("year"), int) and 1000 <= s["year"] <= 2100:
            scene["year"] = s["year"]
        scenes.append(scene)
    if len(scenes) < 4 or (strict and report):
        return None
    return {"schema": scripts.SCHEMA, "template": "story3d", "title": scripts._text(reply.get("title"), 60),
            "cast": cast, "scenes": scenes, "plan_report": report}


_RULES = """How Zack D. Films tells a story (docs/saas/story-playbook.md):
- HOOK: 6-14 words, the very first words state the strange true event, mid-action, third person, past tense, about one
  concrete person ("The dog was hit by a car, and although he survived...", "She rolled the last body into the cooler,
  then..."). Never open on a date, a name or a summary; never "Did you know", "Imagine", "In this video", no question
  first.
- CURIOSITY GAP: the hook leaves out the why; line 2 adds an odd detail that makes the viewer need the answer.
- ESCALATION: 3-5 lines, each raising the stakes or the strangeness, chained by cause and effect with "but", "so",
  "then", "until", "eventually". A story, never a list of facts. One line may explain the mechanism plainly.
- MIDPOINT RE-HOOK: at line 4-5 a new complication or a bigger number; never two middle lines without raising the stakes.
- TWIST: exactly one line, kind "reveal", between 70% and 85% of the lines, a NEW fact the viewer did not have yet.
  The last line is kind "outro": it is the payoff, never the twist.
- PAYOFF: 10 words or fewer, calling back the hook's own detail (its object, number, place or phrase) now changed;
  never a moral or a summary. No call to action, no "comment below".
- PACE: {words} words in total (2.7 words a second), 8-18 words a line, plain everyday words, numbers as people say
  them; an exact specific (3 metres, 11 seconds, 67 bears) beats a vague one (huge, many, some). Tone: calm, confident,
  intrigued, a touch of drama by understatement; no exclamation marks, no hype words.
- Punctuation is delivery: a comma where the narrator breathes, "..." only right before the twist.
- EVERY line is something a camera can film: a person doing a concrete thing in a concrete place.
- Only well-established, documented facts. Real people keep their real names, dates and places.
What makes people comment (the reason Zack's Shorts get millions of comments):
- IRONY: at least one true detail that is ironic, absurd or darkly funny, stated deadpan, never explained as a joke
  ("she still holds the record, and she never even wanted to be a flight attendant"). The absurd detail is delivered
  as plain fact, flat, the way a bored narrator reads a weather report.
- WAIT-WHAT: the twist must make a viewer rewind or type "wait, what?" in the comments.
- ARGUMENT: a relatable or debatable angle the viewer wants to argue about or tag a friend with (who was to blame,
  would you have done it, the unfairness of it), implied by the story, never asked.
- PUNCHLINE: the payoff lands like the last line of a joke: short, dry, surprising, and it reframes the story."""

_RULES_SETUP = """How Blueprintoon builds a "Problem -> Fix -> Perfect setup" Short (docs/saas/story-playbook.md):
- HOOK: a warning in the first words, second person, present tense: "NEVER ...", "Your X is NOT ...", "Stop ...,
  do this instead". It names a common setup the viewer may own right now.
- THE WRONG SETUP FAILS: 2 lines that show the common setup going wrong on screen, concretely and visibly (what the
  animal suffers, what breaks), with the plain reason why. No gore, no blame on the viewer.
- THE FIX, STEP BY STEP: 3-4 lines, each adds ONE real item and says why it matters in a few words ("a filter, so the
  water stays clean"). Each step is built on screen: the item appears and snaps into place.
- THE PERFECT SETUP: one line reveals the finished setup and how the animal is better off in it.
- COMMENT TRIGGER: the last line asks one easy question that makes viewers answer or show their own build ("Which one
  would you build?", "What would you add?"). This is the only question in the script.
- PACE: {words} words in total (2.7 words a second), 6-16 words a line, plain everyday words, numbers as people say
  them. Tone: confident, friendly, a little urgent in the hook, satisfied at the end; no exclamation marks.
- Only well-established care facts (sizes, needs and dangers as vets and keepers state them). No brand names.
What makes people comment and share: the "wait, I do that" sting of the hook, a visible failure, the satisfying
build, and a question that is easy to answer."""

_DIRECT = {"story": """Then direct it. Each line happens in ONE place (all its shots share it). Give each line 1-2 shots (3 only for
the twist): a new shot ONLY when the story moves to a new time, a reaction, a reveal or a new person; otherwise one
shot holds while the camera moves. Each shot literally depicts its words: who is seen, what they do, their
expression, what they hold or use, where they are. Props must fit the era and place. The hook's first shot is
mid-action, the strange thing already happening: no establishing wide, no empty place, no title card. Never two
people standing still; never "X stands near Y". Every shot has someone doing something, and a small named object (a
toenail, a bolt, a ring) gets a close or an ecu. Every prop the line names is visible in its shot. No two consecutive
shots repeat the same subject, size and camera. When no action fits the verb, compose it from the nearest action plus
the prop plus the gag.""",
           "setup": """Then direct it. Each line happens in ONE place with a table (room, kitchen or bedroom; all its shots share
it). The setup itself is a subject: "subject": "setup" frames the setup on the table, and its "props" are the
setup's items. A step's shot has "build": true: its props appear one by one and snap into place as the line says
them; every later setup shot lists the items already built plus the new one, so the setup grows. The failing setup
and the finished one are setup shots too. A person (the owner) may appear in 1-2 shots reacting or pointing.
Give each line 1-2 shots."""}

_WRITE = """You write and direct a {lo}-{hi} second 3D-animated YouTube Short about: {topic!r}. Language: English.
{rules}
{direct}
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
"action": "...", "expression": "...", "props": ["..."], "camera": "...", "size": "...", "build": false,
"others": [{{"who": "...", "action": "...", "expression": "..."}}], "shows": "what the viewer sees, 8-20 words"}}]}}]}}"""

_RUBRIC = {"story": """You are the story editor of Zack D. Films, whose Shorts get millions of views and thousands of comments.
Score each candidate script from 1 to 10 on: hook (the strange event in the first words), irony (an ironic, absurd or
darkly funny true detail), comment_bait (a relatable or debatable angle people will argue about or tag a friend
with), twist (a late "wait, what?" reveal that reframes the story), payoff (the last line lands like a punchline),
picture (every shot literally shows its words with the listed assets).""",
           "setup": """You are the editor of Blueprintoon, whose pet and home setup Shorts get millions of views. Score each candidate
script from 1 to 10 on: hook (a warning that makes an owner think "wait, I do that"), failure (the wrong setup fails
visibly and believably), build (each step adds one clear item with its reason, satisfying to watch), payoff (the
finished setup is a clear, satisfying upgrade), comment_bait (an easy question viewers will answer), picture (every
shot literally shows its words with the listed assets, the setup growing step by step)."""}

_REVIEW = """{rubric} The rules they must follow:
{rules}
The candidates: {candidates}
Pick the best one. If every score of the best is 8 or more, reply
{{"scores": [{{...per candidate, in order...}}], "best": index, "rewrite": null}}. Otherwise rewrite the best one to
fix its weak parts (same JSON shape, same catalogs, true facts only, same length) and reply
{{"scores": [...], "best": index, "weak": "what was weak, 20 words", "rewrite": {{...the full script...}}}}. JSON only."""
# One angle per candidate, so the five drafts differ in more than wording.
ANGLES = {"story": ("Open on the most absurd true detail.", "Start the moment everything went wrong.",
                    "Build the whole story towards an ironic punchline.", "Lead with the detail nobody believes is true.",
                    "Tell it as a darkly funny twist of fate."),
          "setup": ("Open on the most common mistake.", "Make the failure as visible as possible.",
                    "Make each build step feel satisfying.", "Lead with the surprising fact behind the warning.",
                    "End on the most satisfying finished setup.")}
STYLES = {"story": _RULES, "setup": _RULES_SETUP}


def write(topic: str, seconds: int = 38, style: str = "story", catalog: Optional[dict] = None) -> Optional[dict]:
    """The story and its shot plan: five drafts, the best by a viral rubric (rewritten once when weak), fact-checked.
    ``style`` "story" is the Zack D. Films true story, "setup" the Blueprintoon problem -> fix -> perfect setup.
    ``catalog`` is the renderer's own lists (film3d's by default): the drafts are offered only what that
    renderer can draw, and cleaned against it, so a name it cannot draw never reaches the render.
    -> the script (with ``review`` scores, the fact-check ``checks`` and the ``plan_report``), or None when no model
    answers usably. Raises ai.AIBusy."""
    from concurrent.futures import ThreadPoolExecutor

    from app.clipper import ai
    from . import review

    cat = catalog or film_catalog()
    words = round(seconds * 2.7)
    fill = {"topic": topic, "lo": seconds - 6, "hi": seconds + 4, "words": f"{words - 10}-{words + 10}",
            "people": ", ".join(f"{k} ({v})" for k, v in cat["people"].items()),
            "animals": ", ".join(f"{k} ({v[0]}, {v[1]}m)" if isinstance(v, tuple) else k for k, v in cat["animals"].items()),
            "places": ", ".join(cat["places"]), "actions": ", ".join(cat["actions"]),
            "expressions": ", ".join(cat["expressions"]), "props": ", ".join(cat["props"]),
            "moves": ", ".join(cat.get("moves", MOVES)), "sizes": ", ".join(cat.get("sizes", SIZES))}
    fill["rules"] = STYLES[style].format(**fill)
    write_prompt = _WRITE.replace("{direct}", _DIRECT[style]).format(**fill)
    with ThreadPoolExecutor(len(ANGLES[style])) as pool:
        drafts = list(pool.map(lambda a: ai.ask_json(write_prompt + f"\nAngle for this draft: {a}"), ANGLES[style]))
    drafts = [d for d in drafts if clean(d, cat)]
    if not drafts:
        return None
    reply = ai.ask_json(_REVIEW.format(rubric=_RUBRIC[style], candidates=json.dumps(drafts, ensure_ascii=False),
                                       **fill)) or {}
    best = reply.get("best") if isinstance(reply.get("best"), int) and 0 <= reply.get("best") < len(drafts) else 0
    better = clean(reply.get("rewrite"), cat) if reply.get("rewrite") else None
    every = reply.get("scores") if isinstance(reply.get("scores"), list) else []
    scores = every[best] if best < len(every) and isinstance(every[best], dict) else {}
    out = better or clean(drafts[best], cat)
    out["review"] = {"scores": _finite(scores), "weak": scripts._text(reply.get("weak"), 200),
                     "rewritten": better is not None, "drafts": len(drafts), "best": best, "style": style}
    # With an explicit (cartoon) catalog the draft is a "story": its fact-check must validate fixes against
    # that catalog, not skip it as story3d (#277). The default film write stays story3d and checked as such.
    draft = {**out, "template": "story"} if catalog is not None else out
    checked = review.check(draft, topic=topic, lang="en")
    return {**checked["script"], "style": style, "review": out["review"], "plan_report": out["plan_report"],
            "checks": checked["checks"], "post": checked["post"]}


_DIRECT_ONLY = """You direct a {seconds}-second animated YouTube Short about {topic!r}. Its narration is final (the owner
approved it): never change, add or drop a word, one scene per line, in this order:
{lines}
{direct} A shot may name its own "place" when its line moves between two of them (outside a truck, then in its cab).
Give each scene its "year" (when the line happens, a number, or null) and each shot a "strike": the word of its line
on which lightning or another sudden blow visibly hits someone in that shot, or null. Prefer camera moves that show
depth: a dolly across a wide establishing shot, a reveal (focus pulls to what appears) on a surprise.
Choose only from these lists (the renderer has nothing else):
- cast kinds: {people} | animals: {animals}
- places: {places}
- actions: {actions}
- expressions: {expressions}
- props: {props}
- camera moves: {moves}; sizes: {sizes}
Reply with JSON only:
{{"title": "2-6 words", "cast": [{{"id": "roy", "kind": "...", "look": "who they are, 10-20 words"}}],
"scenes": [{{"kind": "hook|beat|reveal|outro", "say": "the line, exactly", "place": "...", "year": 1977,
"shots": [{{"cut_on": "the word of this line where the shot starts (first shot: the first word)", "subject": "roy",
"place": "only if it differs from the scene's", "action": "...", "expression": "...", "props": ["..."],
"camera": "...", "size": "...", "strike": null, "others": [{{"who": "...", "action": "...", "expression": "..."}}],
"shows": "what the viewer sees, 8-20 words"}}]}}]}}"""


def direct(lines: list[str], topic: str, catalog: Optional[dict] = None, seconds: int = 42) -> Optional[dict]:
    """The shot plan for a narration someone already approved (one AI call): ``lines`` one per scene, directed from
    ``catalog`` (film3d's by default) under the same directing rules ``write`` uses. -> the script (its ``say``s
    exactly ``lines``, with the ``plan_report`` of substitutions), or None when the reply is unusable or changed a
    line. Raises ai.AIBusy."""
    from app.clipper import ai

    cat = catalog or film_catalog()
    fill = {"topic": topic, "seconds": seconds, "lines": "\n".join(f"{i + 1}. {line}" for i, line in enumerate(lines)),
            "direct": _DIRECT["story"], "people": ", ".join(f"{k} ({v})" for k, v in cat["people"].items()),
            "animals": ", ".join(cat["animals"]), "places": ", ".join(cat["places"]),
            "actions": ", ".join(cat["actions"]), "expressions": ", ".join(cat["expressions"]),
            "props": ", ".join(cat["props"]), "moves": ", ".join(cat["moves"]), "sizes": ", ".join(cat["sizes"])}
    out = clean(ai.ask_json(_DIRECT_ONLY.format(**fill)), cat)
    if out is None or [s["say"] for s in out["scenes"]] != [scripts._text(line, 220) for line in lines]:
        return None
    return out


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def phrases(line: str) -> list[str]:
    """A line as the phrases a storyboard draws one gag for: its sentences, each split at a comma only where both
    sides keep three words or more ("and said, I'll see you later." stays whole; "Untouched." is its own)."""
    out = []
    for sentence in (s for s in _SENTENCE_END.split(line.strip()) if s):
        words, chunk = sentence.split(), []
        for k, w in enumerate(words):
            chunk.append(w)
            if w.endswith(",") and len(chunk) >= 3 and len(words) - k - 1 >= 3:
                out.append(" ".join(chunk))
                chunk = []
        if chunk:
            out.append(" ".join(chunk))
    return out


_BOARD = """You storyboard a 2D cartoon YouTube Short in the style of the Infographics Show and Zack D. Films. The
narration is final. For EVERY phrase below, write one concrete visual gag that shows the phrase LITERALLY and makes it
FUNNY: what the viewer sees, the key action, the camera, and the payoff frame. It must read with the sound OFF. Never
"X stands near Y"; never two people standing still; every shot has a character moving the whole time. Small details
(a toenail, eyebrows, a wheel, a mark on a wall) get an extreme close-up (size ecu, focus on that thing) so they are
BIG on screen. Use cartoon devices: speed lines, impact frames, dust clouds, slow motion, inserts, reaction shots.
A phrase's words set its shots: 1-4 words, 1 shot; 5-9 words, 2; 10 or more, 3. Each shot needs at least 0.6 s of
words after its "cut_on" word (a cut under the minimum shot length is silently dropped), so each later "cut_on" is a
later word. One gag per line, never repeated on every shot.
The bar, for example:
- "took his big toenail": ECU of his boot; the bolt hits, the sole blasts off, the toenail spins through the air in
  slow motion with a ping and lands in the grass; then Roy hopping on one foot.
- "took his eyebrows": close-up; the bolt zaps his face; his eyebrows burn into two smoking tufts and float away; he
  touches his bare brow ridge in shock.
- "his truck rolled to a cliff edge": the truck rolling; cut to an ECU of the front wheel stopping half over the edge,
  a pebble falling, a long beat; Roy's terrified face.
- "I'll see you later": the chief glances at the far-off bolt, says it, and sprints off so fast he leaves a dust cloud
  and his hat hanging in mid-air.
- "Untouched": the wife frizzy and smoking, the laundry singed; Roy beside her, perfectly fine, sipping coffee.
- "the sixty-seventh bear": an ECU of a wall of tally marks; he carves the 67th.
The cast: {cast}
The lines, each with its place, its year and its phrases (keep each phrase exactly):
{lines}
Choose only from these lists (the renderer has nothing else):
- places: {places}
- actions: {actions}
- expressions: {expressions}
- focus (what an ecu or close shot frames): {focus}
- gags (effects on top): {gags}
- props: {props}
- camera moves: {moves}; sizes: {sizes}
"strike" is the word of the phrase on which lightning (or a blow, for "swing") lands, else null; "count" a number the
gags show (icons, tally marks), else null. Reply with JSON only:
{{"phrases": [{{"phrase": "exactly as given", "sees": "what the viewer sees, 15-35 words", "action": "the key
action, 5-15 words", "camera": "the camera, 4-12 words", "payoff": "the payoff frame, 5-15 words", "shots":
[{{"cut_on": "a word of the phrase", "shows": "this shot's own part, 8-20 words", "place": "...",
"subject": "a cast id", "focus": "body|...", "size": "...",
"camera": "...", "acts": {{"a cast id": ["action", "expression"]}}, "props": ["..."], "gags": ["..."],
"strike": null, "count": null}}]}}]}}"""

_BOARD_REVIEW = """You are the story editor. Here is a storyboard, one entry per narrated phrase:
{board}
For each phrase: would a viewer with the sound OFF understand the line from the pictures alone, and laugh? Score it
1-10. Rewrite every entry under 8 to be more literal, bigger on screen and funnier, with the same lists and JSON
shape (keep each "phrase" exactly). Reply JSON only: {{"scores": [one number per phrase, in order], "weak": "what was
weak, 20 words", "phrases": [the full storyboard, rewritten where weak]}}"""


def clean_board(reply: object, script: dict, catalog: dict) -> Optional[dict]:
    """A storyboard reply made safe for the renderer: one entry per phrase of every line (in order, the text exactly
    the narration's), each with 1-3 shots whose names come from ``catalog``. None when a phrase has no usable
    shot, or when any name had to be substituted or dropped — a silent closest-match is how an office worker
    became a ranger at a lake (job_784ca5f8, 2026-12-27), so the caller fails instead of drawing the wrong beat.
    Required direction (line/shot place, subject, acts for the subject with action and expression, focus, size,
    camera) is never defaulted; props and gags may be absent or empty, but a non-list or empty entry fails."""
    entries = reply.get("phrases") if isinstance(reply, dict) and isinstance(reply.get("phrases"), list) else []
    report: list = []

    def need(value, allowed, field, where, default=None):
        if not str(value or "").strip():
            report.append({"at": where, "field": field, "asked": "", "used": None})
            return None
        return _closest(value, allowed, field, where, report, default)

    out, n = [], 0
    for i, scene in enumerate(script["scenes"]):
        # The line's place goes through the same catalog mapping as shots: a script cleaned against the film
        # catalog says "office"/"room", which the cartoon cannot draw (KeyError at first frame, 2026-12-26).
        line_place = need(scene.get("place"), catalog["places"], "place", f"line {i}")
        if line_place is None:
            return None
        line = {"say": scene["say"], "place": line_place, "kind": scene["kind"], "keys": scene.get("keys", []),
                "phrases": []}
        if scene.get("year"):
            line["year"] = scene["year"]
        for text in phrases(scene["say"]):
            got = entries[n] if n < len(entries) and isinstance(entries[n], dict) else {}
            n += 1
            words = [re.sub(r"[^a-z0-9]", "", w.lower()) for w in text.split()]
            raw_shots = got.get("shots") if isinstance(got.get("shots"), list) else []
            if len(raw_shots) > 3:
                report.append({"at": f"line {i} phrase '{text[:24]}'", "field": "shots",
                               "asked": str(len(raw_shots)), "used": None})
            shots = []
            for j, sh in enumerate(raw_shots):
                where = f"line {i} phrase '{text[:24]}' shot {j}"
                if not isinstance(sh, dict):
                    report.append({"at": where, "field": "shot", "asked": type(sh).__name__, "used": None})
                    continue
                who = str(sh.get("subject") or "").lower()
                if who not in script["cast"]:
                    report.append({"at": where, "field": "subject", "asked": who, "used": None})
                    continue
                cut = re.sub(r"[^a-z0-9]", "", str(sh.get("cut_on") or "").lower())
                acts = {}
                raw_acts = sh.get("acts")
                if not isinstance(raw_acts, dict):
                    report.append({"at": where, "field": "acts", "asked": str(raw_acts)[:40], "used": None})
                else:
                    for w, ae in raw_acts.items():
                        key = str(w).lower()
                        if key not in script["cast"]:
                            report.append({"at": where, "field": "subject", "asked": key, "used": None})
                            continue
                        if not isinstance(ae, list) or len(ae) != 2:
                            report.append({"at": where, "field": "act", "asked": str(ae)[:40], "used": None})
                            continue
                        acts[key] = [need(ae[0], catalog["actions"], "action", where),
                                     need(ae[1], catalog["expressions"], "expression", where)]
                if who not in acts:
                    report.append({"at": where, "field": "acts", "asked": who, "used": None})
                strike = re.sub(r"[^a-z0-9]", "", str(sh.get("strike") or "").lower())
                if cut not in words and j:
                    report.append({"at": where, "field": "cut_on", "asked": cut, "used": words[0]})
                count = sh.get("count")
                if count is not None and (isinstance(count, bool) or not isinstance(count, int)
                                          or not 0 < count < 1000):
                    report.append({"at": where, "field": "count", "asked": str(count)[:40], "used": None})
                    count = None
                shot = {"cut_on": cut if cut in words and j else words[0],
                        "place": need(sh.get("place"), catalog["places"], "place", where),
                        "subject": who,
                        "focus": need(sh.get("focus"), catalog["focus"], "focus", where),
                        "size": need(sh.get("size"), catalog["sizes"], "size", where),
                        "camera": need(sh.get("camera"), catalog["moves"], "camera", where),
                        "acts": acts,
                        "strike": strike if strike in words else None,
                        "count": count if isinstance(count, int) and not isinstance(count, bool)
                        and 0 < count < 1000 else None,
                        "shows": scripts._text(sh.get("shows"), 160)}
                for key, allowed, label in (("props", catalog["props"], "prop"), ("gags", catalog["gags"], "gag")):
                    shot[key] = []
                    if key not in sh:
                        continue
                    raw_items = sh[key]
                    if not isinstance(raw_items, list):
                        report.append({"at": where, "field": key, "asked": str(raw_items)[:40], "used": None})
                        continue
                    for x in raw_items:
                        name = need(x, allowed, label, where)
                        if name and name not in shot[key]:
                            shot[key].append(name)
                shots.append(shot)
            if not shots or report:
                return None
            line["phrases"].append({"phrase": text, **{k: scripts._text(got.get(k), 240) for k in
                                                        ("sees", "action", "camera", "payoff")}, "shots": shots})
        out.append(line)
    if report:
        return None
    return {"title": script.get("title", ""), "cast": script["cast"], "lines": out, "plan_report": report}


def storyboard(script: dict, catalog: dict) -> Optional[dict]:
    """The storyboard of a directed script (two AI calls): a literal, funny visual gag for every phrase of every line,
    then the editor's sound-off review, which rewrites every phrase it scores under 8. -> the clean storyboard (with
    the review's scores and notes), or None. Raises ai.AIBusy."""
    from app.clipper import ai

    cast = ", ".join(f"{k} ({v['model'].removeprefix('mpfb:')}: {v.get('look', '')})" for k, v in script["cast"].items())
    lines = "\n".join(f"{i + 1}. [{s['place']}, {s.get('year') or 'same year'}] " + " | ".join(phrases(s["say"]))
                      for i, s in enumerate(script["scenes"]))
    fill = {"cast": cast, "lines": lines, **{k: ", ".join(catalog[k]) for k in
                                             ("places", "actions", "expressions", "focus", "gags", "props", "moves",
                                              "sizes")}}
    first = ai.ask_json(_BOARD.format(**fill))
    board = clean_board(first, script, catalog)
    if board is None:
        return None
    review = ai.ask_json(_BOARD_REVIEW.format(board=json.dumps(first, ensure_ascii=False))) or {}
    better = clean_board(review, script, catalog) if review.get("phrases") else None
    out = better or board
    scores = review.get("scores") if isinstance(review.get("scores"), list) else []
    out["review"] = {"scores": _finite(scores), "weak": scripts._text(review.get("weak"), 200),
                     "rewritten": better is not None}
    return out


if __name__ == "__main__":  # python -m app.motion.story "the topic" OUT.json [story|setup]
    import sys
    from pathlib import Path

    got = write(sys.argv[1], style=sys.argv[3] if len(sys.argv) > 3 else "story")
    if got is None:
        raise SystemExit("no model wrote a usable story")
    Path(sys.argv[2]).write_text(json.dumps(got, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"review": got["review"], "substitutions": len(got["plan_report"]),
                      "flagged": [k for k, v in got["checks"].items() if v.get("flagged")]}, indent=1))
