"""A full story Short in the 2.5D cartoon style, drawn from a shot plan (app/motion/story.py's schema).

    python -m app.motion.cartoon.short plan LINES.txt TOPIC OUT.json    # the AI planner directs approved lines
    python -m app.motion.cartoon.short render PLAN.json OUT_DIR [--stills 1.0,4.2 [--estimate]]

render: the narration in the default narrator with the music arc (pipeline.voice_plan), the shots cut on the plan's
words (film3d._cut_times), each frame drawn on the CPU with skia, the foley and the -14 LUFS mix
(pipeline.soundtrack), and the story captions (lightning_mix.caption_ass: spoken numbers as digits, the plan's key
words red). Writes OUT_DIR/short.mp4, OUT_DIR/render.json (CPU seconds, pace, the critic's findings) and
OUT_DIR/frame_sheet.jpg. --stills draws only OUT_DIR/still_<t>.png; with --estimate the words are spread by length
instead of voiced (a design review where the voice stack is not installed).

The picture: every set a multiplane (sets.SETS). Each layer takes the camera's zoom as zoom ** depth and its travel in
proportion to depth, so a dolly slides the far mountains a little, the cast and ground fully and the foreground past
the lens; out-of-focus planes are drawn small and scaled up (cheap depth of field: deep for a wide, shallow for a
close-up, a rack focus on a reveal). The focus actor's head sits under the fixed caption line in every framing.
A plan shot's "strike" word lands lightning (a bolt, two flashes, an x-ray flicker, soot) on its subject, or on the
set's strike point when the subject runs from it; on a "swing" it is the moment the blow lands.
"""
from __future__ import annotations

import json
import math
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import skia

from app.winproc import background_subprocess_kwargs

from . import anim, bear as bears, fx, paint, ranger as rangers, sets
from .paint import fill, oval, rgb, rrect, shape, smooth, stroke, tone
from .rig import Pose

# What this renderer can draw: the catalog the planner directs from (story.direct) and checks against (story.clean).
CATALOG = {
    "people": {"ranger": "a park ranger in a tan uniform and campaign hat (the lead; drawn older with the year)",
               "ranger_chief": "an older chief ranger, grey moustache, darker uniform",
               "worker": "a young park worker in a blue work shirt, no hat",
               "woman": "a woman in a 1970s house dress, hair in a bun"},
    "animals": {"bear": ("l", 1.0)},
    "places": tuple(sets.SETS),
    "actions": ("idle", "fish", "slap_fire", "shock", "run", "fall", "sit_hurt", "drive", "place", "walk",
                "hurry_off", "wave", "hang_laundry", "hold_basket", "swing", "steal", "flee"),
    "props": {"rod": {"words": ["fishing rod", "pole", "line"]}, "trout": {"words": ["fish", "trout"]},
              "water_can": {"words": ["can", "water", "bucket", "bottle"]}, "stick": {"words": ["branch", "club"]},
              "laundry": {"words": ["clothes", "sheets", "clothesline", "washing"]},
              "truck": {"words": ["car", "pickup", "vehicle"]}},
    "expressions": ("neutral", "smile", "shock", "fear", "sad", "tired", "pain", "deadpan"),
    "moves": ("push_in", "pull_out", "dolly", "follow", "static", "reveal", "orbit"),
    "sizes": ("wide", "medium", "close"),
}

FPS, W, H = 24, sets.W, sets.H
O = (W / 2, H / 2)  # the screen point the camera's focus maps to
CAPTION_LINE = 0.41  # the captions' fixed line (fraction of the height)
HEAD_LINE = 0.47  # the focus actor's head top on screen: just under the caption line
SCREEN = {"medium": 0.78, "close": 1.15}  # a whole body's height on screen per size (fraction of the frame)
SHARP = {"wide": 2.5, "medium": 6.0, "close": 9.0}  # how fast focus falls off with depth (deep to shallow)
STORM = rgb("3C4660")
FACES = {"neutral": "calm", "smile": "smile", "shock": "shock", "fear": "panic", "sad": "sad", "tired": "deadpan",
         "pain": "pain", "deadpan": "deadpan"}

# The cast on one rig: palette (rangers.C keys) and switches (rangers.Look fields) per kind
PALETTES = {
    "ranger": {},
    "ranger_chief": {"shirt": rgb("7E8C5A"), "shirt_dark": rgb("65724A"), "trousers": rgb("3F4630"),
                     "hat": rgb("5E4A2E"), "band": rgb("B8962E"), "hair": rgb("D4D0C8"), "brow": rgb("BDBAB2"),
                     "tie": rgb("2A2F22")},
    "worker": {"shirt": rgb("6E9CC8"), "shirt_dark": rgb("5585B2"), "trousers": rgb("4A505C"), "hair": rgb("9A5B2A"),
               "brow": rgb("6E3E1C"), "patch": rgb("6E9CC8")},
    "woman": {"shirt": rgb("E89AA6"), "shirt_dark": rgb("CF7F8C"), "hair": rgb("A0522D"), "brow": rgb("7A3E20"),
              "mouth": rgb("B03045"), "belt": rgb("C77584"), "buckle": rgb("F6D7DC"), "boot": rgb("8C3A4A"),
              "sole": rgb("5A2430"), "trousers": rgb("F5C6A0")},
}
SWITCHES = {
    "ranger": {},
    "ranger_chief": {"paunch": 0.7},
    "worker": {"hat_on": False, "mustache": False, "badge": False, "tie": False},
    "woman": {"hat_on": False, "hair": "bun", "mustache": False, "badge": False, "tie": False, "skirt": True,
              "lashes": True},
}


def aged(kind: str, year: int, born: int = 1912) -> tuple[dict, dict]:
    """The lead drawn at his age that year: dark-haired and trim young, greying in his fifties, grey with a paunch
    past sixty."""
    palette, switches = dict(PALETTES.get(kind, {})), dict(SWITCHES.get(kind, {}))
    if kind != "ranger":
        return palette, switches
    age = year - born
    hair = rgb("3E2614") if age < 40 else rgb("7B6B5C") if age < 63 else rgb("B9B3AA")
    palette.update({"hair": hair, "brow": tone(hair, 0.85)})
    switches["paunch"] = 0.0 if age < 40 else 0.3 if age < 63 else 0.55
    return palette, switches


def _norm(word: str) -> str:
    return re.sub(r"[^a-z0-9]", "", word.lower())


# ------------------------------------------------------------------ the plan in time

@dataclass
class Shot:
    start: float
    end: float
    scene: int
    k: int
    place: str
    subject: str
    camera: str
    size: str
    acts: dict  # who -> (action, expression) in this shot
    props: list
    strike: float | None
    shows: str = ""


@dataclass
class Beat:
    """One line: its place, its cast (who stands where), its shots, and the state it opens in."""
    i: int
    start: float
    end: float
    place: str
    year: int
    say: str
    shots: list = field(default_factory=list)
    order: list = field(default_factory=list)  # who, in order of first appearance (their spot)


def timeline(script: dict, spans: list, words: list[dict], duration: float) -> list[Beat]:
    """The plan's scenes on the narration's clock: each a Beat with its shots cut on their words."""
    from .. import film3d
    beats, year = [], 1977
    for i, (scene, (s, _, e)) in enumerate(zip(script["scenes"], spans)):
        e = duration if i == len(spans) - 1 else e
        year = scene.get("year") or year
        beat = Beat(i, s, e, scene["place"], year, scene["say"])
        cuts = film3d._cut_times(scene, s, e, words)
        said = [w for w in words if s - 0.05 <= w["start"] < e]
        for k, (at, sh) in enumerate(cuts):
            end = cuts[k + 1][0] if k + 1 < len(cuts) else e
            acts = {sh["subject"]: (sh["action"], sh["expression"])}
            acts.update({o["who"]: (o["action"], o["expression"]) for o in sh["others"]})
            for who in acts:
                if who not in beat.order:
                    beat.order.append(who)
            strike = next((w["start"] for w in said if sh.get("strike") and _norm(w["text"]) == sh["strike"]
                           and at - 0.05 <= w["start"] < end), None)
            beat.shots.append(Shot(at, end, i, k, sh.get("place") or scene["place"], sh["subject"], sh["camera"],
                                   sh["size"], acts, list(sh.get("props", [])), strike, sh.get("shows", "")))
        beats.append(beat)
    return beats


# ------------------------------------------------------------------ the cast

class Actor:
    """One cast member in one beat: its rig, where it stands, how it looks, and its action over the beat."""

    def __init__(self, who: str, kind: str, beat: Beat, n: int):
        self.who, self.kind, self.beat, self.n = who, kind, beat, n
        self.is_bear = kind == "bear"
        self.rig, self.parts = bears.bear() if self.is_bear else rangers.ranger()
        self.ankles = bears.ANKLES if self.is_bear else rangers.ANKLES
        self.height = 950.0 if self.is_bear else 1000.0
        self.palette, self.switches = aged(kind, beat.year)
        self.struck_at = None  # when lightning hits this actor in this beat
        self.burning = self.pre_struck = False  # the line opens with him already struck (and on fire)
        self.stand(sets.SETS[beat.place])

    def stand(self, set_: sets.Set) -> None:
        """Take this actor's spot (by order of appearance) in the set of the shot being drawn."""
        x, y, depth, size = set_.spots[min(self.n, len(set_.spots) - 1)]
        self.x, self.y, self.depth = float(x), float(y if y is not None else set_.floor), depth
        self.s = set_.scale * size

    def act(self, t: float) -> tuple[str, str, float]:
        """(action, expression, when that action began) at ``t``: an actor not in a shot keeps its last action."""
        best, began = None, self.beat.start
        for sh in self.beat.shots:
            if sh.start <= t and self.who in sh.acts:
                if best is None or sh.acts[self.who][0] != best[0]:
                    began = sh.start
                best = sh.acts[self.who]
        if best is None:
            best = next((sh.acts[self.who] for sh in self.beat.shots if self.who in sh.acts), ("idle", "neutral"))
        return best[0], best[1], began


# ------------------------------------------------------------------ poses

def _planted(actor: Actor, p: Pose, root: skia.Matrix) -> None:
    """The feet stay where they stand: the legs aim at them and foreshorten (the knees bend towards the camera)."""
    rig = actor.rig
    reach = rig.bones["leg_r"].length + rig.bones["shin_r"].length
    for side in "rl":
        leg = f"leg_{side}"
        p.rot[leg] = p.rot[f"shin_{side}"] = 0.0
        p.scale.pop(leg, None)
        inv = skia.Matrix()
        rig.matrices(root, p)[leg].invert(inv)
        dx, dy = inv.mapXY(*root.mapXY(*actor.ankles[side]))
        k = min(1.0, max(0.3, math.hypot(dx, dy) / reach))
        p.rot[leg] = math.degrees(math.atan2(dy, dx)) - 90
        p.scale[leg] = (1.0, k)
        p.rot[f"foot_{side}"] = -p.rot[leg]
        p.scale[f"foot_{side}"] = (1.0, 1 / k)


def _reach(actor: Actor, p: Pose, root: skia.Matrix, side: str, x: float, y: float, bend: float | None = None):
    """The ``side`` hand to (x, y) in the actor's own units."""
    sx = -1 if side == "r" else 1
    actor.rig.ik(f"arm_{side}", f"fore_{side}", tuple(root.mapXY(x, y)), root, p, bend=bend if bend else -sx)


def _stride(p: Pose, phase: float, amp: float, lean: float) -> float:
    """A walk or run cycle's legs and arms; -> the hips' bob."""
    for side, off in (("r", 0.0), ("l", math.pi)):
        ph = phase + off
        p.rot[f"leg_{side}"] = amp * 30 * math.sin(ph)
        p.rot[f"shin_{side}"] = -amp * 55 * max(0.0, math.sin(ph + 1.2))
        p.rot[f"foot_{side}"] = -(p.rot[f"leg_{side}"] + p.rot[f"shin_{side}"]) * 0.6
        sx = -1 if side == "r" else 1
        p.rot[f"arm_{side}"] = -amp * 34 * math.sin(ph) - sx * 8
        p.rot[f"fore_{side}"] = -sx * (20 + 30 * amp)
    p.rot["torso"] = lean
    return -amp * 22 * abs(math.sin(phase))


SHOCK = {"arm_r": 148, "fore_r": 32, "arm_l": -148, "fore_l": -32}
DOWN = {"arm_r": 10, "fore_r": 8, "arm_l": -10, "fore_l": -8}


def pose(actor: Actor, action: str, u: float, t: float, ctx: dict) -> dict:
    """The actor's body at ``u`` seconds into its action: -> {"pose", "root", "dx", "turn", "props", "face"}, the root
    already moved (walking, running, falling) and the legs set."""
    p = Pose()
    out = {"dx": 0.0, "dy": 0.0, "tilt": 0.0, "turn": 0.15, "props": {}, "face": {}}
    breathe = math.sin(2 * math.pi * t / 3.2 + actor.x)
    p.scale["torso"] = (1.0, 1.0 + 0.012 * breathe)
    p.rot["head"] = 2.5 * anim.noise(t, 1 + len(actor.who), 0.8)
    hx, hy = 4 * anim.noise(t, 9 + len(actor.who), 0.6), 0.0
    planted = True
    for b, v in DOWN.items():
        p.rot[b] = v + 2 * anim.noise(t, hash(b) % 7, 0.7)
    arms = []  # IK requests (side, x, y), done once the root is known
    face_dir = 1 if actor.x < W / 2 else -1  # turned in towards the middle of the frame
    impact = ctx.get("impact")  # a swing's blow (s, from the action's start)
    if action == "fish":
        arms.append(("l", 175, -360))
        out["turn"], out["props"]["rod"] = 0.45, True
    elif action == "slap_fire":
        for side, phase in (("r", 0.0), ("l", 0.5)):
            v = (u * 2.6 + phase) % 1.0
            hit = anim.pulse(v, 0.0, 0.12, 0.25)
            sx = -1 if side == "r" else 1
            arms.append((side, sx * 230 + (sx * 50 - sx * 230) * hit, -930 + 100 * hit))
        hy += 22 * abs(math.sin(u * math.pi * 5.5))
        p.rot["head"] += 6 * math.sin(t * 31)
        out["turn"], out["face"] = 0.0, {"hands_front": True}
    elif action == "shock":
        k = anim.back_out(u / 0.12)
        sink = anim.ease_in_out((u - 0.7) / 0.8)
        for b in SHOCK:
            p.rot[b] = SHOCK[b] * k + (DOWN[b] - SHOCK[b]) * sink + 6 * anim.noise(t * 9, 6, 3.0) * (1 - sink)
        hy += 30 * anim.pulse(u, 0.0, 0.05, 0.3)
        out["turn"] = 0.0
    elif action in ("run", "walk", "hurry_off"):
        planted = False
        rate, amp, speed = {"run": (2.6, 1.0, 500), "walk": (1.7, 0.55, 260), "hurry_off": (2.2, 0.8, 560)}[action]
        go = 1 if action != "hurry_off" else (1 if actor.x > W * 0.45 else -1)
        start = 0.35 if action == "hurry_off" else 0.0  # hurrying off: a nervous half-turn, then away
        moving = max(0.0, u - start)
        hy += _stride(p, moving * rate * 2 * math.pi, amp * anim.clamp(moving / 0.2), 7 * go * amp)
        out["dx"] = go * speed * moving
        out["turn"] = 0.62 * go * anim.ease_out(u / 0.3)
        if action == "hurry_off" and u < 0.9:
            arms.append(("l" if go > 0 else "r", go * 190, -700 - 40 * math.sin(u * 18)))
    elif action == "fall":
        planted = False
        out["tilt"] = -82 * anim.back_out(u / 0.4, 1.2)
        for b in SHOCK:
            p.rot[b] = SHOCK[b] * 0.6
    elif action == "sit_hurt":
        planted = False
        hy += 190
        for side, sx in (("r", 1), ("l", -1)):
            p.rot[f"leg_{side}"] = sx * 72
            p.rot[f"shin_{side}"] = -sx * 64
            p.rot[f"foot_{side}"] = -(p.rot[f"leg_{side}"] + p.rot[f"shin_{side}"])
        if actor.struck_at is None or t >= actor.struck_at + 0.4:  # once hit: both hands on the hurt (right) foot
            rub = 10 * math.sin(u * 14)
            arms += [("r", -210 + rub, -70), ("l", -150 + rub, -60)]
        out["turn"] = -0.2
    elif action == "drive":
        wheel = ctx.get("wheel")
        if wheel:
            for side, dx in (("r", -165), ("l", 165)):
                arms.append((side, *ctx["to_actor"](wheel[0] + dx + 8 * math.sin(t * 2), wheel[1] - 10)))
        hy += 4 * math.sin(t * 9)
        out["turn"] = 0.3
    elif action == "place":
        wheel = ctx.get("wheel")
        reach = anim.ease_in_out(u / 0.55) * (1 - anim.ease_in_out((u - 0.75) / 0.5))
        arms.append(("r", -150 - 120 * reach, -470 + 300 * reach))
        if wheel:
            arms.append(("l", *ctx["to_actor"](wheel[0] + 165, wheel[1] - 10)))
        out["turn"], out["props"]["can"] = 0.25, u < 0.62
        if ctx.get("glance") is not None and t >= ctx["glance"]:  # a wary look up at the roof
            out["face"] = {"gaze": (0.0, -1.0), "brow_raise": 16, "brow_tilt": 12}
    elif action == "wave":
        arms.append(("l", 200 + 50 * math.sin(u * 16), -720))
    elif action == "hang_laundry":
        for side, sx in (("r", -1), ("l", 1)):
            arms.append((side, sx * (70 + 18 * math.sin(u * 3 + sx)), -700 + 12 * math.sin(u * 5)))
        out["turn"] = 0.2 * face_dir
    elif action == "hold_basket":
        arms += [("r", -95, -300), ("l", 95, -300)]
        out["props"]["basket"] = True
        out["turn"] = 0.25 * face_dir
    elif action == "swing":
        hit = impact if impact is not None else 0.8
        if u < hit - 0.4:
            grip = (40, -760)
        elif u < hit - 0.08:  # the wind-up: up and back, a held anticipation
            e = anim.ease_out((u - hit + 0.4) / 0.32)
            grip = (40 - 120 * e, -760 - 70 * e)
        else:  # the blow: a fast arc across, then the follow-through
            e = anim.ease_in((u - hit + 0.08) / 0.08) if u < hit else 1.0
            follow = anim.ease_out((u - hit) / 0.35) if u >= hit else 0.0
            grip = (-80 + 400 * e - 40 * follow, -830 + 420 * e + 90 * follow)
        arms.append(("l", *grip))
        p.rot["torso"] = -6 + 14 * anim.clamp((u - hit + 0.1) / 0.15)
        out["turn"], out["props"]["stick"] = 0.5, True
    elif action == "steal":
        p.rot["torso"] = 9 + 3 * math.sin(u * 3)
        arms += [("r", -40, -600 + 20 * math.sin(u * 4)), ("l", 150, -420)]
        out["turn"], out["props"]["trout"] = -0.35, True
        out["face"] = {"gaze": (-0.8, 0.0), "brow_tilt": -14, "smile": 0.8}
    elif action == "flee":
        hit = impact if impact is not None else 0.0
        if u < hit:  # still stealing, until the stick lands
            p.rot["torso"] = 9
            arms += [("r", -40, -600), ("l", 150, -420)]
            out["turn"], out["props"]["trout"] = -0.35, True
            out["face"] = {"gaze": (-0.8, 0.0), "brow_tilt": -14, "smile": 0.8}
        elif u < hit + 0.3:  # the blow: a squashed jolt, eyes wide, the trout dropped
            k = anim.pulse(u, hit, 0.05, 0.25)
            for b in SHOCK:
                p.rot[b] = SHOCK[b] * 0.7 * k
            hy += 40 * k
            out["face"] = {"pupil": 0.3, "mouth_open": 0.8, "brow_tilt": 20}
            out["props"]["dropped"] = u - hit
        else:  # away, fast
            planted = False
            moving = u - hit - 0.3
            hy += _stride(p, moving * 3.0 * 2 * math.pi, 1.0, 10)
            out["dx"] = 950 * moving
            out["turn"] = 0.75
            out["face"] = {"pupil": 0.3, "mouth_open": 0.6, "brow_tilt": 20}
            out["props"]["dropped"] = u - hit
    else:  # idle: weight on one hip, a hand on it now and then; holding a stick, it rests on his shoulder
        if ctx.get("stick"):
            arms.append(("l", 200, -530))
            out["props"]["shoulder"] = True
        elif actor.kind != "bear" and math.sin(actor.x) > 0.3:
            arms.append(("r", -150, -300))
        out["turn"] = 0.2 * face_dir
    struck = actor.struck_at
    if struck is not None and 0 <= t - struck < 1.4 and action not in ("run", "swing", "fall", "sit_hurt"):
        k = anim.back_out((t - struck) / 0.12)
        sink = anim.ease_in_out((t - struck - 0.7) / 0.7)
        arms = []
        for b in SHOCK:
            p.rot[b] = SHOCK[b] * k + (DOWN[b] - SHOCK[b]) * sink + 6 * anim.noise(t * 9, 6, 3.0) * (1 - sink)
        hy += 34 * anim.pulse(t, struck, 0.05, 0.3)
        out["turn"] = 0.0
    p.shift["hips"] = (hx, hy)
    root = skia.Matrix()
    root.preTranslate(actor.x + out["dx"] * actor.s, actor.y + out["dy"])
    root.preRotate(out["tilt"])
    root.preScale(actor.s, actor.s)
    if planted:
        _planted(actor, p, root)
    for side, x, y in arms:
        _reach(actor, p, root, side, x, y)
    out["pose"], out["root"] = p, root
    return out


# ------------------------------------------------------------------ props

def draw_rod(c, hand, t: float, line_to=None, angle: float = -48.0) -> None:
    a = math.radians(angle + 3 * math.sin(t * 1.3))
    tip = (hand[0] + math.cos(a) * 520, hand[1] + math.sin(a) * 520)
    rod = skia.Path()
    rod.moveTo(hand[0] - math.cos(a) * 90, hand[1] - math.sin(a) * 90)
    rod.quadTo(hand[0] + math.cos(a) * 300, hand[1] + math.sin(a) * 300 + 20, *tip)
    stroke(c, rod, rgb("4A2B17"), 11)
    stroke(c, rod, rgb("8A5A33"), 5)
    if line_to:
        line = skia.Path()
        line.moveTo(*tip)
        line.quadTo((tip[0] + line_to[0]) / 2, max(tip[1], line_to[1]) + 40, *line_to)
        stroke(c, line, rgb("FFFFFF", 0.8), 2.5)
        shape(c, oval(line_to[0], line_to[1] - 6, 11, 11), rgb("E8423A"), shade=0.8, line=3)


def draw_trout(c, x: float, y: float, s: float, angle: float = 0.0) -> None:
    c.save()
    c.translate(x, y)
    c.rotate(angle)
    c.scale(s, s)
    body = smooth([(-70, 0), (-30, -24), (30, -22), (70, -4), (70, 6), (30, 22), (-30, 22)], tension=0.9)
    tail = smooth([(60, 0), (100, -30), (92, 0), (100, 30)], tension=0.4)
    shape(c, tail, rgb("7E9B6E"), shade=0.85, line=3)
    shape(c, body, rgb("A8C28E"), shade=0.85, line=3.5)
    fill(c, smooth([(-60, 4), (60, 4), (40, 14), (-40, 14)], tension=0.8), rgb("E59A9A", 0.8))  # the pink stripe
    for k in range(6):
        fill(c, oval(-30 + k * 16, -8 + (k % 2) * 6, 3, 3), rgb("3E4A30"))
    fill(c, oval(-50, -4, 6, 6), rgb("FFFFFF"))
    fill(c, oval(-51, -4, 3, 3), rgb("1A1A1A"))
    c.restore()


def draw_can(c, x: float, y: float, s: float) -> None:
    """A red metal water can with a handle and a spout, standing on (x, y)."""
    c.save()
    c.translate(x, y)
    c.scale(s, s)
    stroke(c, smooth([(-40, -150), (0, -200), (40, -150)], closed=False), rgb("7A1E18"), 10)
    stroke(c, smooth([(50, -120), (100, -150)], closed=False), rgb("7A1E18"), 14)
    shape(c, rrect(-60, -150, 60, 0, 16), rgb("C0392B"), shade=0.82)
    fill(c, rrect(-45, -110, 45, -60, 8), rgb("F2E6C9"))
    fill(c, rrect(-30, -92, 30, -80, 3), rgb("2E86C1"))  # "WATER", as a blue stripe
    c.restore()


def draw_stick(c, hand, angle: float) -> None:
    a = math.radians(angle)
    tip = (hand[0] + math.cos(a) * 330, hand[1] + math.sin(a) * 330)
    stick = skia.Path()
    stick.moveTo(hand[0] - math.cos(a) * 40, hand[1] - math.sin(a) * 40)
    stick.lineTo(*tip)
    stroke(c, stick, rgb("4A2E1A"), 22)
    stroke(c, stick, rgb("7A5232"), 12)
    twig = skia.Path()
    mid = (hand[0] + math.cos(a) * 200, hand[1] + math.sin(a) * 200)
    twig.moveTo(*mid)
    twig.lineTo(mid[0] + math.cos(a - 0.7) * 70, mid[1] + math.sin(a - 0.7) * 70)
    stroke(c, twig, rgb("5E3E22"), 9)


def draw_basket(c, a, b) -> None:
    cx, cy = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2 + 30
    basket = smooth([(cx - 120, cy - 40), (cx + 120, cy - 40), (cx + 95, cy + 70), (cx - 95, cy + 70)], tension=0.3)
    fill(c, oval(cx, cy - 46, 110, 34), rgb("FFFFFF"))  # the folded laundry in it
    shape(c, basket, rgb("C49A5A"), shade=0.82)
    for k in range(5):
        stroke(c, smooth([(cx - 110 + k * 55, cy - 36), (cx - 88 + k * 44, cy + 66)], closed=False), rgb("9C7440"), 4)


# ------------------------------------------------------------------ the film

def _hat_flight(c, start, age: float, s: float) -> None:
    x = start[0] - 300 * age * s
    y = start[1] - 1700 * age * s + 2400 * age * age * s
    c.save()
    c.translate(x, y)
    c.rotate(-400 * age)
    c.scale(s, s)
    rangers.draw_hat(c)
    c.restore()


class Film:
    """The whole Short as a function of time: the beats, their casts, the camera, the effects."""

    def __init__(self, script: dict, beats: list[Beat], words: list[dict], duration: float):
        self.script, self.beats, self.words, self.duration = script, beats, words, duration
        self.cast = {}
        for beat in beats:
            for n, who in enumerate(beat.order):
                actor = Actor(who, script["cast"][who]["model"].removeprefix("mpfb:"), beat, n)
                if actor.kind == "ranger":
                    self._state(actor, beat)
                self.cast[(beat.i, who)] = actor
        self.shots = [sh for b in beats for sh in b.shots]
        for sh in self.shots:
            for s, target in self._strikes(sh):
                if target is not None and target.struck_at is None:
                    target.struck_at = s

    def _state(self, actor: Actor, beat: Beat) -> None:
        """What the line says about him at the start: already struck (hair on fire, "still burning")."""
        words = {_norm(w) for w in beat.say.split()}
        acts = [a for sh in beat.shots for w, (a, _) in sh.acts.items() if w == actor.who]
        on_fire = "hair" in words and bool({"fire", "burning"} & words)  # his hair, not a burning tower
        actor.burning = actor.pre_struck = on_fire and ("slap_fire" in acts or "burning" in words)

    # ---------------------------------------------------------------- per frame

    def shot_at(self, t: float) -> Shot:
        return next((sh for sh in reversed(self.shots) if sh.start <= t), self.shots[0])

    def _look(self, actor: Actor, expression: str, t: float, extra: dict) -> rangers.Look:
        face = dict(rangers.EXPRESSIONS[FACES.get(expression, "calm")])
        struck = actor.struck_at is not None and t >= actor.struck_at
        if struck and t - actor.struck_at < 0.7:
            face = dict(rangers.EXPRESSIONS["shock"])
        lids = face.pop("lids")
        lids = max(lids, anim.pulse((t + actor.x * 0.37) % 3.7, 3.2, 0.08, 0.12))  # blinks, out of step
        look = rangers.Look(**face, lids=lids, **{k: v for k, v in actor.switches.items()})
        after = struck or getattr(actor, "pre_struck", False)
        say = {_norm(w) for w in actor.beat.say.split()}
        if after and not actor.is_bear:
            look.hat_on = False
            look.hair = "frazzled"
            look.soot = 1.0 if not struck else anim.ease_out((t - actor.struck_at - 0.04) / 0.25)
            look.hair_burnt = 0.5
            if "eyebrows" in say:
                look.brows = False
            if "toenail" in say:
                look.bare_foot = True
        if struck and t - actor.struck_at < 0.5:
            look.tint = (1.0 if int((t - actor.struck_at) * 16) % 2 == 0 else 0.3) * (1 - (t - actor.struck_at) / 0.5)
        look.sway = 12 * anim.noise(t, 2, 2.0)
        for k, v in extra.items():
            setattr(look, k, v)
        return look

    def xray(self, actor: Actor, t: float) -> bool:
        """The cartoon x-ray flicker on the thunder: skeleton two frames, the actor two, three times over."""
        if actor.struck_at is None or t < actor.struck_at or actor.is_bear:
            return False
        k = int((t - actor.struck_at) * FPS)
        return k < 10 and (k // 2) % 2 == 0

    def _head(self, mats, actor: Actor) -> tuple:
        top = rangers.HEAD_TOP if not actor.is_bear else bears.HEAD_TOP
        p = mats["head"].mapXY(0, top - 20)
        return p.x(), p.y()

    def _ctx(self, actor: Actor, shot: Shot, action: str, began: float) -> dict:
        """What an action needs from the shot: a swing's moment of impact, the cab's wheel, when to look up."""
        ctx = {"impact": None, "wheel": None, "glance": None}
        if shot.strike is not None and shot.acts.get(shot.subject, ("",))[0] == "swing":
            ctx["impact"] = shot.strike - began
        if shot.place == "cab":
            ctx["wheel"] = sets.WHEEL
        ctx["stick"] = "stick" in shot.props and actor.who == shot.subject
        if action == "place":
            ctx["glance"] = next((w["start"] for w in self.words if _norm(w["text"]) == "hair" and
                                  actor.beat.start <= w["start"] < actor.beat.end), None)
        inv = self._inverse(actor, skia.Matrix())
        ctx["to_actor"] = lambda x, y: (inv.mapXY(x, y).x(), inv.mapXY(x, y).y())
        return ctx

    def head_top(self, actor: Actor, shot: Shot) -> tuple:
        """Where the top of his head (or hat) is in this shot, held steady (taken once, early in the shot) so the
        framing never jitters with a slap or a jolt; a mover's x is tracked separately."""
        t = min(shot.start + 0.4, shot.end)
        action, expression, began = actor.act(t)
        got = pose(actor, action, t - began, t, self._ctx(actor, shot, action, began))
        mats = actor.rig.matrices(got["root"], got["pose"])
        if actor.is_bear:
            p = mats["head"].mapXY(0, bears.HEAD_TOP - 30)
        else:
            hat = self._look(actor, expression, t, {}).hat_on
            p = mats["head"].mapXY(0, rangers.HEAD_TOP - (150 if hat else 70))
        return p.x() - got["dx"] * actor.s, p.y()

    def draw_actor(self, c, actor: Actor, t: float, shot: Shot, faces: list | None = None, cam=None) -> None:
        action, expression, began = actor.act(t)
        actor.stand(sets.SETS[shot.place])
        got = pose(actor, action, t - began, t, self._ctx(actor, shot, action, began))
        root, p = got["root"], got["pose"]
        look = self._look(actor, expression, t, got["face"])
        look.turn = got["turn"]
        truck = "truck" in shot.props and shot.place == "road" and actor.who == shot.subject
        if truck:
            self._truck(c, actor, t, shot, look, p)
            return
        mats = actor.rig.matrices(root, p)
        if faces is not None and cam is not None:
            hx, hy = self._head(mats, actor)
            r = 150 * actor.s
            faces.append((actor.who, cam(hx, hy + r, actor.depth), r * cam.zoom(actor.depth)))
        parts = actor.parts
        if shot.place == "cab":  # seated behind the dashboard: no legs
            parts = [q for q in parts if not q.bone.startswith(("leg", "shin", "foot"))]
        else:
            fill(c, oval(actor.x + got["dx"] * actor.s, actor.y + 6, 150 * actor.s, 24 * actor.s),
                 rgb("1F3A1A", 0.32), 8 * actor.s)  # contact shadow
        xray = self.xray(actor, t)
        with rangers.dressed(actor.palette):
            if xray:
                paint.XRAY = (rangers.C["xray"], rangers.C["xray_line"])
            actor.rig.draw(c, parts, mats, look)
            paint.XRAY = None
            if xray:
                rangers.draw_skeleton(c, mats, look)
        self._props(c, actor, mats, got, t, shot)
        head = self._head(mats, actor)
        if actor.burning:
            fx.flames(c, head[0], head[1] + 40 * actor.s, 150 * actor.s, t, 1.0, seed=3)
            fx.smoke(c, [(t - k * 0.35 - (t % 0.35), head[0], head[1], 15 * actor.s, 0.4) for k in range(4)], t)
        elif actor.struck_at is not None and t > actor.struck_at + 0.3 or getattr(actor, "pre_struck", False):
            fx.smoke(c, [(math.floor(t / 0.5) * 0.5 - k * 0.5, head[0], head[1], 11 * actor.s, 0.4)
                         for k in range(3)], t)
        if actor.struck_at is not None and 0 <= t - actor.struck_at < 1.2 and not actor.is_bear:
            if actor.switches.get("hat_on", True):
                _hat_flight(c, (head[0], head[1] + 40 * actor.s), t - actor.struck_at, actor.s)
            if 0 <= t - actor.struck_at < 0.5 and not xray:
                mid = mats["torso"].mapXY(0, -120)
                fx.crackle(c, mid.x(), mid.y(), 280 * actor.s, t, 1)

    def _inverse(self, actor: Actor, inv: skia.Matrix) -> skia.Matrix:
        root = skia.Matrix()
        root.preTranslate(actor.x, actor.y)
        root.preScale(actor.s, actor.s)
        root.invert(inv)
        return inv

    def _props(self, c, actor: Actor, mats, got: dict, t: float, shot: Shot) -> None:
        props, s = got["props"], actor.s
        hand_l = mats["hand_l"].mapXY(0, 40)
        hand_r = mats["hand_r"].mapXY(0, 40)
        if props.get("rod") or ("rod" in shot.props and actor.who == shot.subject and actor.kind == "ranger"):
            struck = actor.struck_at
            if struck is not None and t >= struck:  # flung from his hands by the strike
                age = t - struck
                x = hand_l.x() + 500 * age * s
                y = hand_l.y() - 1200 * age * s + 1900 * age * age * s
                if age < 1.2:
                    c.save()
                    c.translate(x, y)
                    c.rotate(500 * age)
                    c.scale(s, s)
                    draw_rod(c, (0, 0), t)
                    c.restore()
            elif props.get("rod"):
                c.save()
                c.translate(hand_l.x(), hand_l.y())
                c.scale(s, s)
                draw_rod(c, (0, 0), t, line_to=((880 - hand_l.x()) / s, (1300 - hand_l.y()) / s))
                c.restore()
        if props.get("stick") or ("stick" in shot.props and actor.who == shot.subject):
            fore = mats["fore_l"].mapXY(0, 0)
            ang = math.degrees(math.atan2(hand_l.y() - fore.y(), hand_l.x() - fore.x()))
            c.save()
            c.translate(hand_l.x(), hand_l.y())
            c.scale(s, s)
            draw_stick(c, (0, 0), -52 if props.get("shoulder") else ang - 20)  # up and back over his shoulder, or swung
            c.restore()
        if props.get("trout"):
            mouth = mats["head"].mapXY(got["turn"] * 56, -50)
            draw_trout(c, mouth.x() + 20 * s, mouth.y() + 30 * s, s * 1.2, -70 + 8 * math.sin(t * 6))
        if "dropped" in props:
            age = props["dropped"]
            mouth = mats["head"].mapXY(0, -50)
            y = min(actor.y - 20 * s, mouth.y() + 1800 * age * age * s)
            draw_trout(c, mouth.x() - 120 * age * s, y, s * 1.2, -70 + 400 * min(age, 0.4))
        if props.get("can"):
            draw_can(c, hand_r.x(), hand_r.y() + 140 * s, s * 0.9)
        elif "water_can" in shot.props and actor.who == shot.subject and got["props"].get("can") is False:
            draw_can(c, actor.x - 300 * s, 1600, s * 0.9)  # set down on the seat beside him
        if props.get("basket"):
            draw_basket(c, (hand_r.x(), hand_r.y()), (hand_l.x(), hand_l.y()))
        if actor.struck_at is not None and "toenail" in {_norm(w) for w in actor.beat.say.split()}:
            age = t - actor.struck_at
            if 0 <= age < 1.3:  # the boot blown off, and the toenail spinning away
                foot = mats["foot_r"].mapXY(0, 0)
                bx, by = foot.x() - 380 * age * s, foot.y() - 1500 * age * s + 2200 * age * age * s
                c.save()
                c.translate(bx, by)
                c.rotate(-600 * age)
                c.scale(s, s)
                shape(c, smooth([(-30, -40), (30, -40), (40, 12), (0, 22), (-40, 12)]), rangers.C["boot"])
                c.restore()
                fill(c, oval(foot.x() + 260 * age * s, foot.y() - 2000 * age * s + 2600 * age * age * s, 12 * s,
                             8 * s), rgb("FFF6E8"))

    def truck_state(self, actor: Actor, t: float, shot: Shot) -> tuple[float, float, float]:
        """(x, speed, tilt) of his truck: driving, or (the line ends at a cliff) rolling to a stop with its front
        wheel over the edge, teetering."""
        u = t - shot.start
        if "cliff" in {_norm(w) for w in actor.beat.say.split()}:
            stop = sets.CLIFF_X - 300 * actor.s + 70  # the front wheel just past the edge
            roll = anim.clamp(u / 1.8)
            after = max(0.0, u - 1.8)
            nose = 5 * (1 - math.exp(-after * 3)) + 5 * math.sin(after * 9) * math.exp(-after * 1.5)
            return stop - 450 * (1 - roll) ** 2, 500 * (1 - roll), nose if u > 1.8 else 0.0
        return actor.x + 900 * u, 900.0, 0.0

    def _truck(self, c, actor: Actor, t: float, shot: Shot, look, p: Pose) -> None:
        """The lead in his truck on the road, seen through its window."""
        x, speed, tilt = self.truck_state(actor, t, shot)
        s = actor.s

        def driver(c2, bob):  # seated at the wheel, his head in the window, whatever the plan's action does to legs
            root = skia.Matrix()
            root.preTranslate(-150, -12 + bob)
            root.preScale(0.3, 0.3)
            seated = Pose(rot={"arm_r": 40, "fore_r": -60, "arm_l": -40, "fore_l": 60,
                               "head": p.rot.get("head", 0.0)})
            mats = actor.rig.matrices(root, seated)
            parts = [q for q in actor.parts if not q.bone.startswith(("leg", "shin", "foot"))]
            xray = self.xray(actor, t)
            with rangers.dressed(actor.palette):
                if xray:
                    paint.XRAY = (rangers.C["xray"], rangers.C["xray_line"])
                actor.rig.draw(c2, parts, mats, look)
                paint.XRAY = None
            if actor.struck_at is not None and t > actor.struck_at:
                head = mats["head"].mapXY(0, rangers.HEAD_TOP)
                fx.smoke(c2, [(math.floor(t / 0.5) * 0.5 - k * 0.5, head.x(), head.y(), 20, 0.4) for k in range(3)], t)
        sets.truck(c, x, actor.y, s, t, speed, tilt, look_in=driver)

    # ---------------------------------------------------------------- the camera

    def camera(self, t: float, shot: Shot) -> "Camera":
        focus = self.cast.get((shot.scene, shot.subject))
        u = anim.ease_in_out((t - shot.start) / max(shot.end - shot.start, 0.01))
        if focus is None:
            return Camera(1.0, (W / 2, H / 2), 1.0, SHARP["wide"])
        focus.stand(sets.SETS[shot.place])
        fx_, fy = self.head_top(focus, shot)
        action, _, began = focus.act(t)
        truck = "truck" in shot.props and shot.place == "road"
        moving = action in ("run", "walk", "flee")  # tracked; someone hurrying off is let walk out of shot
        if truck:
            fx_, fy = self.truck_state(focus, t, shot)[0] + 60 * focus.s, focus.y - 330 * focus.s
        elif moving:  # the camera tracks a mover, easing in
            got = pose(focus, action, t - began, t, self._ctx(focus, shot, action, began))
            fx_ += got["dx"] * focus.s
        if shot.size == "wide":  # the whole set; framed up only as far as keeps every face under the captions
            z = 1.0
            cast = [self.cast[(shot.scene, w)] for w in shot.acts if (shot.scene, w) in self.cast]
            cx = fx_ if truck or moving or not cast else sum(a.x for a in cast) / len(cast)
            line = H * (HEAD_LINE + 0.025)  # with room to spare: wide shots hold their framing while the cast moves
            lift = fy - line  # how far the frame may sit before a face rises into the captions; a face on a
            if not truck:  # farther plane takes only its depth's share of the camera's lift
                for a in cast:
                    a.stand(sets.SETS[shot.place])
                    lift = min(lift, (self.head_top(a, shot)[1] - line) / a.depth)
            center = [cx, max(H / 2 - 300, min(H / 2, O[1] + lift))]
        else:
            z = max(1.0, SCREEN[shot.size] * H / (focus.height * focus.s))
            center = None
            others = [self.cast[(shot.scene, w)] for w in shot.acts if w != shot.subject
                      and (shot.scene, w) in self.cast]
            if others and (shot.size == "medium" or shot.camera == "reveal") and not moving:
                for a in others:
                    a.stand(sets.SETS[shot.place])
                fx_ = 0.65 * fx_ + 0.35 * sum(a.x for a in others) / len(others)  # a two-shot, the subject leading
        move = shot.camera
        if move == "push_in":
            z *= 0.86 + 0.14 * u
        elif move == "pull_out":
            z *= 1.16 - 0.16 * u
        elif move == "orbit":
            z *= 1.0 + 0.06 * u
        elif move == "reveal":
            z *= 1.0 + 0.05 * u
        z = max(1.0, z)
        if center is None:  # the focus's head top on the head line
            center = [fx_ - (W / 2 - O[0]) / z, fy - (H * HEAD_LINE - O[1]) / z]
        travel = {"dolly": 230, "orbit": 200, "static": 40, "push_in": 60, "pull_out": 60, "reveal": 50,
                  "follow": 0}.get(move, 0)
        center[0] += travel * (1 - 2 * u) / z ** 0.5
        sharp = SHARP[shot.size]
        focus_depth = focus.depth
        if move == "reveal":  # the focus pulls from the nearest other to the subject
            first = next((self.cast[(shot.scene, w)] for w in shot.acts if w != shot.subject
                          and (shot.scene, w) in self.cast), None)
            start_depth = first.depth if first else 1.7
            pull = anim.ease_in_out((t - shot.start - 0.15) / 0.6)
            focus_depth = start_depth + (focus.depth - start_depth) * pull
            sharp = max(sharp, 10.0)
        shake = (0.0, 0.0)
        # lightning punches in and shakes; a stick's blow does not (a punch-in lifts the faces into the captions)
        strikes = [a.struck_at for a in self.cast.values() if a.beat.i == shot.scene and a.struck_at is not None]
        strikes += [s for s, _ in self._strikes(shot)]
        for s_ in strikes:
            if s_ is not None and shot.start <= s_ <= shot.end + 0.01:
                if t >= s_:
                    z *= 1 + 0.12 * anim.ease_out((t - s_) / 0.08)
                sx, sy = fx.shake(t, s_, 34.0)
                shake = (shake[0] + sx, shake[1] + sy)
        if action == "sit_hurt" and shot.size != "wide":  # seated hurt: his feet (the hurt one) stay in frame
            z = max(1.0, min(z, (0.95 - HEAD_LINE) * H / (700 * focus.s)))
            center = [fx_ - (W / 2 - O[0]) / z, fy - (H * HEAD_LINE - O[1]) / z]
        return Camera(z, tuple(center), focus_depth, sharp, shake)

    # ---------------------------------------------------------------- one frame

    def draw(self, c, t: float, faces: list | None = None) -> None:
        shot = self.shot_at(t)
        set_ = sets.SETS[shot.place]
        beat = self.beats[shot.scene]
        cam = self.camera(t, shot)
        burn = 0.0
        struck = None
        for a in self.cast.values():
            if a.beat.i == beat.i and a.struck_at is not None and t >= a.struck_at:
                struck = t - a.struck_at
        tower_hit = shot.strike if (shot.place == "tower" and shot.acts.get(shot.subject, ("",))[0] == "run") else None
        if tower_hit is not None and t >= tower_hit - 0.3:
            burn = anim.ease_out((t - tower_hit + 0.3) / 0.4)
        elif shot.place == "tower" and shot.k > 0:
            burn = 1.0
        st = {"storm": 1.0 if shot.place != "lake" else 0.9, "t": t - beat.start, "burn": burn, "struck": struck,
              "speed": 900.0 if shot.place == "cab" else 0.0, "ripples": []}
        layers = [(d, 0, n, ("set", fn)) for n, (fn, d) in enumerate(set_.layers)]
        for s in self._far_bolts(shot):  # lightning far off, in the sky over the mountains
            if s - 0.02 <= t < s + 0.1 or s + 0.2 <= t < s + 0.28:
                layers.append((0.13, 0, -1, ("set", lambda cc, *_, s=s: fx.bolt(cc, (230, 60), (330, 1010), 21))))
        actors = [a for (i, _), a in self.cast.items() if i == beat.i]
        layers += [(a.depth, 1, n, ("actor", a)) for n, a in enumerate(actors)]
        layers.sort(key=lambda x: x[:3])
        for depth, _, _, (kind, what) in layers:
            if kind == "set":
                cam.layer(c, depth, lambda cc, fn=what: fn(cc, st["t"], st))
            else:
                cam.layer(c, depth, lambda cc, a=what: self.draw_actor(cc, a, t, shot, faces, cam))
        self._bolts(c, cam, t, shot, set_)
        fx.grade(c, W, H, STORM, 0.14 if shot.place != "lake" else 0.08)
        fx.flash(c, W, H, self._flash(t, shot))

    def _strikes(self, shot: Shot):
        """(time, target actor or None for the set's strike point) of the lightning in this shot."""
        out = []
        if shot.strike is not None and shot.acts.get(shot.subject, ("",))[0] != "swing":
            target = self.cast.get((shot.scene, shot.subject))
            runs = target is not None and target.act(shot.strike)[0] == "run"
            out.append((shot.strike, None if runs else target))
        return out

    def _far_bolts(self, shot: Shot) -> list:
        """Lightning seen far off: the line says "lightning" and nobody is hit in this shot."""
        if self._strikes(shot):
            return []
        return [w["start"] for w in self.words if _norm(w["text"]) == "lightning" and shot.start <= w["start"] < shot.end]

    def _flash(self, t: float, shot: Shot) -> float:
        near = sum(anim.pulse(t, s - 0.04, 0.03, 0.12) + 0.6 * anim.pulse(t, s + 0.08, 0.03, 0.2)
                   for s, _ in self._strikes(shot))
        return near + sum(0.35 * anim.pulse(t, s, 0.03, 0.15) for s in self._far_bolts(shot))

    def _bolts(self, c, cam, t: float, shot: Shot, set_: sets.Set) -> None:
        for s, target in self._strikes(shot):
            for start, seed in ((s - 0.04, 11), (s + 0.08, 12)):
                if not start <= t < start + 0.08:
                    continue
                if target is None:
                    hit = set_.strike_point
                else:
                    action, _, began = target.act(s)
                    target.stand(set_)
                    got = pose(target, action, s - began, s, self._ctx(target, shot, action, began))
                    head = target.rig.matrices(got["root"], got["pose"])["head"].mapXY(0, rangers.HEAD_TOP)
                    hit = (head.x(), head.y())
                    if "truck" in shot.props and shot.place == "road":
                        hit = (self.truck_state(target, s, shot)[0] - 150 * target.s, target.y - 280 * target.s)
                origin = (set_.bolt_from[0] if set_.bolt_from[0] is not None else hit[0] + 220, set_.bolt_from[1])
                depth = target.depth if target is not None else 0.78

                def bolt(cc, origin=origin, hit=hit, seed=seed):
                    fx.glow(cc, hit[0], hit[1], 240, rgb("CFEAFF", 0.8))
                    fx.bolt(cc, origin, hit, seed)
                cam.layer(c, depth, bolt, sharp=True)


class Camera:
    """The multiplane camera: a layer at depth d is zoomed by zoom ** d about its share d of the camera's travel, so
    far planes barely move and the foreground sweeps past; out of focus (by |d - focus| and the shot's sharpness)
    it is drawn small and scaled up."""

    def __init__(self, z: float, center: tuple, focus: float, sharp: float, shake=(0.0, 0.0)):
        self.z, self.center, self.focus, self.sharp, self.shake = z, center, focus, sharp, shake

    def zoom(self, d: float) -> float:
        return self.z ** d

    def _apply(self, c, d: float) -> None:
        cx = O[0] + (self.center[0] - O[0]) * d
        cy = O[1] + (self.center[1] - O[1]) * d
        c.translate(O[0] + self.shake[0] * d, O[1] + self.shake[1] * d)
        c.scale(self.zoom(d), self.zoom(d))
        c.translate(-cx, -cy)

    def __call__(self, x: float, y: float, d: float = 1.0) -> tuple:
        """Where the world point (x, y) on plane d lands on screen."""
        cx = O[0] + (self.center[0] - O[0]) * d
        cy = O[1] + (self.center[1] - O[1]) * d
        z = self.zoom(d)
        return O[0] + self.shake[0] * d + z * (x - cx), O[1] + self.shake[1] * d + z * (y - cy)

    def shrink(self, d: float) -> int:
        gap = d - self.focus
        blur = self.sharp * (-gap if gap < 0 else 1.6 * gap)
        return 1 + round(min(7.0, max(0.0, blur)))

    def layer(self, c, d: float, draw, sharp: bool = False) -> None:
        shrink = 1 if sharp else self.shrink(d)
        if shrink == 1:
            c.save()
            self._apply(c, d)
            draw(c)
            c.restore()
            return
        small = skia.Surface(W // shrink, H // shrink)
        sc = small.getCanvas()
        sc.scale(1 / shrink, 1 / shrink)
        self._apply(sc, d)
        draw(sc)
        c.drawImageRect(small.makeImageSnapshot(), skia.Rect.MakeWH(W, H),
                        skia.SamplingOptions(skia.FilterMode.kLinear))


# ------------------------------------------------------------------ the critic

def critic(film: Film, luma: list, diffs: list, faces: dict, words: list[dict]) -> dict:
    """What a picture editor would bounce: flashes and frame pops outside a cut or a strike, the same shot twice,
    and a face under the caption line while a caption shows."""
    from .. import quality
    cuts = {round(sh.start * FPS) for sh in film.shots}
    strikes = [s for sh in film.shots for s, _ in film._strikes(sh)]
    expected = lambda f: (any(abs(f - c_) <= 1 for c_ in cuts)  # noqa: E731
                          or any(-2 <= f - s * FPS <= 12 for s in strikes))
    flashes = [t for t in quality.flashes(luma, FPS) if not expected(round(t * FPS))]
    typical = sorted(diffs)[len(diffs) // 2] if diffs else 0.0
    pops = [round(f / FPS, 2) for f, d in enumerate(diffs) if d > max(18.0, 4 * typical) and not expected(f)]
    seen, repeats = {}, []
    for sh in film.shots:
        sign = (sh.place, sh.subject, sh.acts[sh.subject][0], sh.size, sh.camera)
        if sign in seen:
            repeats.append(f"{sh.start:.1f}s repeats {seen[sign]:.1f}s: {sign}")
        seen.setdefault(sign, sh.start)
    band = (H * CAPTION_LINE - 80, H * CAPTION_LINE + 80)
    showing = lambda t: any(w["start"] <= t <= w["end"] + 0.35 for w in words)  # noqa: E731
    over = []
    for f, rows in faces.items():
        t = f / FPS
        if not showing(t):
            continue
        for who, (x, y), r in rows:
            if 0 <= x <= W and y - r < band[1] and y + r * 0.2 > band[0]:
                over.append(f"{t:.2f}s {who}")
    return {"flashes": flashes, "pops": pops[:40], "repeats": repeats, "caption_over_face": over[:40],
            "caption_over_face_frames": len(over)}


# ------------------------------------------------------------------ render

def render(script: dict, out: Path, stills: list | None = None, estimate: bool = False) -> dict:
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    clock = time.time()
    plan = _voice(script, out, estimate)
    words = [{"text": w.text, "start": w.start, "end": w.end} for ws in plan["line_words"] for w in ws]
    beats = timeline(script, plan["spans"], words, plan["duration"])
    film = Film(script, beats, words, plan["duration"])
    surface = skia.Surface(W, H)
    c = surface.getCanvas()
    if stills:
        for t in stills:
            c.clear(skia.ColorWHITE)
            film.draw(c, t)
            surface.makeImageSnapshot().save(str(out / f"still_{t:.2f}.png"))
        return {"shots": [(round(s.start, 2), s.place, s.subject, s.acts[s.subject][0], s.size, s.camera)
                          for s in film.shots]}
    n = round(plan["duration"] * FPS)
    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{H}",
                            "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-crf", "15", "-pix_fmt", "yuv420p",
                            str(out / "scene.mp4")], stdin=subprocess.PIPE,
                           **background_subprocess_kwargs(low_priority=True))
    cpu, drawn = time.process_time(), time.time()
    luma, diffs, faces, last = [], [], {}, None
    for i in range(n):
        c.clear(skia.ColorWHITE)
        rows: list = []
        film.draw(c, i / FPS, rows)
        frame = surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)
        enc.stdin.write(frame.tobytes())
        small = frame[::8, ::8, :3].astype("float32")
        luma.append(float((small * (0.299, 0.587, 0.114)).sum(axis=2).mean()))
        diffs.append(float(abs(small - last).mean()) if last is not None else 0.0)
        last = small
        faces[i] = rows
    enc.stdin.close()
    if enc.wait():
        raise RuntimeError("ffmpeg could not encode the picture")
    draw_cpu, draw_wall = time.process_time() - cpu, time.time() - drawn
    mix = _sound(film, plan, out)
    keys = _keys(script, plan)
    from .. import lightning_mix
    cap = [[w["text"], w["start"], w["end"]] for w in words]
    lightning_mix.burn(out / "scene.mp4", mix, lightning_mix.caption_ass(cap, keys, CAPTION_LINE), out / "short.mp4")
    spoken = sum(ws[-1].end - ws[0].start for ws in plan["line_words"] if ws)
    report = {"frames": n, "seconds": round(n / FPS, 2), "draw_cpu_s": round(draw_cpu, 1),
              "draw_wall_s": round(draw_wall, 1), "cpu_s_per_video_s": round(draw_cpu / (n / FPS), 2),
              "total_wall_s": round(time.time() - clock, 1), "voice": plan["voice"], "aligned": plan["anchored"],
              "words_per_s": round(len(words) / spoken, 2), "music": plan["music"],
              "shots": [{"t": round(s.start, 2), "place": s.place, "subject": s.subject,
                         "action": s.acts[s.subject][0], "size": s.size, "camera": s.camera,
                         "strike": s.strike} for s in film.shots],
              "critic": critic(film, luma, diffs, faces, words)}
    (out / "render.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


def _voice(script: dict, out: Path, estimate: bool) -> dict:
    """pipeline.voice_plan (the narration, its timeline, word times, the music arc), or for a design review the
    words spread by length at the narrator's pace."""
    from .. import audio, pipeline
    if not estimate:
        import os
        os.environ.setdefault("MOTION_CACHE", str(out / "cache"))
        return pipeline.voice_plan(script, "story3d", script.get("title", ""), "en", "funny", "", pipeline._cache(),
                                   out)
    lines = [s["say"] for s in script["scenes"]]
    durs = [len(line.split()) / 2.86 for line in lines]
    hold = frozenset(i for i, s in enumerate(script["scenes"]) if s.get("kind") == "reveal")
    spans = pipeline.timeline(durs, hold)
    words = [audio.estimate(line.split(), v, d) for line, (_, v, _), d in zip(lines, spans, durs)]
    return {"line_words": words, "spans": spans, "duration": spans[-1][2], "voice": "estimate", "anchored": [],
            "music": {}}


def _keys(script: dict, plan: dict) -> set:
    """The start times of each line's key words (the plan's "keys", by text): red and larger in the captions."""
    out = set()
    for scene, ws in zip(script["scenes"], plan["line_words"]):
        wanted = {_norm(k) for k in scene.get("keys", [])}
        out |= {w.start for w in ws if _norm(w.text) in wanted}
    return out


def _sound(film: Film, plan: dict, out: Path) -> Path:
    """The pipeline's mix (voice, the music arc, the twist's riser and hit, the foley) with a thunder crack on every
    strike and the fire while a head burns, levelled to -14 LUFS."""
    import numpy as np

    from .. import audio, film3d, pipeline
    cache = Path(__import__("os").environ["MOTION_CACHE"])
    fps = FPS
    beats = [{"place": sets.SETS[b.place].place, "start": round(b.start * fps), "end": round(b.end * fps),
              "actors": [{"clips": [[a, (sh.start - b.start) / max(b.end - b.start, 0.01)]
                                    for sh in b.shots for w, (a, _) in sh.acts.items() if w == who and a in
                                    ("fall", "shock", "swing")]}
                         for who in b.order]} for b in film.beats]
    words = [w for ws in plan["line_words"] for w in ws]
    fol = audio.foley({"fps": fps, "beats": beats}, [], words, plan["duration"], cache, plan["seed"])
    rng = np.random.default_rng(5)
    thunders = [w.start for w in words if re.match(r"(lightning|struck|thunder|storm)", w.text.lower())]
    for sh in film.shots:
        for s, _ in film._strikes(sh):
            if all(abs(s - w) > 1.5 for w in thunders):
                clip = audio._foley_sound("3113", cache)
                if clip is not None:
                    audio._lay(fol, clip[:int(audio.RATE * 3)] * np.linspace(1, 0, int(audio.RATE * 3))[:, None]
                               ** 0.5, s - 0.02, 0.45)
        if sh.strike is not None and sh.acts[sh.subject][0] == "swing":
            whack = audio._foley_sound(audio.FOLEY["actions"]["fall"], cache)  # the stick landing on the bear
            if whack is not None:
                takes = audio.hits(whack, 0.5)
                audio._lay(fol, takes[0] if takes else whack[:audio.RATE // 2], sh.strike, 0.3)
    burning = [b for b in film.beats if any(a.burning for (i, _), a in film.cast.items() if i == b.i)]
    fire = audio._foley_sound("2857", cache) if burning else None
    for b in burning:
        if fire is not None:
            part = fire[:int(audio.RATE * (b.end - b.start))]
            audio._lay(fol, audio._reverb(part, 0.0, rng), b.start, 0.08)
    plan["cues"] = film3d.cues(plan["reveal"])
    plan["foley"] = fol
    return pipeline.soundtrack(plan, out)


def frame_sheet(video: Path, out: Path, duration: float, tiles: int = 48) -> None:
    """Every so often a frame, 8 a row, small: the critic's and the reviewer's view of the whole Short."""
    step = duration / tiles
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-vf",
                    f"fps={1 / step:.4f},scale=180:320,tile=8x{-(-tiles // 8)}", "-frames:v", "1", "-q:v", "3",
                    str(out)], check=True, stdin=subprocess.DEVNULL, **background_subprocess_kwargs(low_priority=True))


if __name__ == "__main__":
    if sys.argv[1] == "plan":
        from .. import story
        lines = [x.strip() for x in Path(sys.argv[2]).read_text(encoding="utf-8").splitlines() if x.strip()]
        got = story.direct(lines, sys.argv[3], CATALOG)
        if got is None:
            raise SystemExit("the planner gave no usable plan")
        Path(sys.argv[4]).write_text(json.dumps(got, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(got["plan_report"], indent=1))
    else:
        script = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
        out = Path(sys.argv[3])
        stills = ([float(x) for x in sys.argv[sys.argv.index("--stills") + 1].split(",")]
                  if "--stills" in sys.argv else None)
        report = render(script, out, stills, "--estimate" in sys.argv)
        if not stills:
            frame_sheet(out / "short.mp4", out / "frame_sheet.jpg", report["seconds"])
        print(json.dumps(report, indent=1))
