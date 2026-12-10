"""A full story Short in the 2.5D cartoon style, drawn from its storyboard (story.storyboard: a gag per phrase).

    python -m app.motion.cartoon.short plan LINES.txt TOPIC OUT.json     # the AI planner directs approved lines
    python -m app.motion.cartoon.short board PLAN.json OUT.json          # ... then storyboards every phrase
    python -m app.motion.cartoon.short render BOARD.json OUT_DIR [--stills 1.0,4.2 [--estimate]]
    python -m app.motion.cartoon.short critic OUT_DIR                   # the vision critic on a render

render: the narration in the default narrator with the music arc (pipeline.voice_plan, tight gaps), each phrase's
shots cut on their words, every frame drawn on the CPU with skia, the foley and the -14 LUFS mix
(pipeline.soundtrack), and the story captions (lightning_mix.caption_ass). Writes OUT_DIR/short.mp4,
OUT_DIR/render.json (CPU seconds, pace, every shot with its storyboard, the frame critic's findings) and
OUT_DIR/frame_sheet.jpg. --stills draws only OUT_DIR/still_<t>.png; with --estimate the words are spread by length.

The picture: every set a multiplane (sets.SETS): a layer at depth d takes the camera's zoom as zoom ** d and its
travel in proportion to d; out-of-focus planes are drawn small and scaled up (deep focus for a wide, shallow for a
close-up, a rack focus on a reveal). A shot frames its subject's body with the head under the fixed caption line, or
(its "focus") a face, a foot, the hands or a thing in the set big in an extreme close-up. Its "gags" (gags.py) land
on its "strike" word (lightning, or a stick's blow on a "swing") or early in the shot. "slowmo" slows the picture
(not the voice) through the gag.
"""
from __future__ import annotations

import json
import math
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

import skia

from app.winproc import background_subprocess_kwargs

from . import anim, bear as bears, fx, gags, paint, ranger as rangers, sets
from .paint import fill, oval, rgb, tone
from .rig import Pose

# What this renderer can draw: the catalog the planner directs from (story.direct, story.storyboard).
CATALOG = {
    "people": {"ranger": "a park ranger in a tan uniform and campaign hat (the lead; drawn older with the year)",
               "ranger_chief": "an older chief ranger, grey moustache, darker uniform",
               "worker": "a young park worker in a blue work shirt, no hat",
               "woman": "a woman in a 1970s house dress, hair in a bun"},
    "animals": {"bear": ("l", 1.0)},
    "places": tuple(sets.SETS),
    "actions": ("idle", "fish", "slap_fire", "shock", "run", "sprint_off", "hop", "flinch", "touch_face", "point",
                "sip", "carve", "recoil", "double_take", "head_in_hands", "talk", "fall", "sit_hurt", "drive",
                "place", "pat", "pour", "walk", "hurry_off", "wave", "hang_laundry", "hold_basket", "swing", "steal",
                "flee"),
    "props": {"rod": {"words": ["fishing rod", "pole", "line"]}, "trout": {"words": ["fish", "trout"]},
              "water_can": {"words": ["can", "water", "bucket", "bottle"]}, "stick": {"words": ["branch", "club"]},
              "laundry": {"words": ["clothes", "sheets", "clothesline", "washing"]},
              "truck": {"words": ["car", "pickup", "vehicle"]}, "mug": {"words": ["coffee", "cup", "tea"]},
              "knife": {"words": ["pocketknife", "blade"]}, "tally_wall": {"words": ["tally", "marks", "wall", "board"]}},
    "expressions": ("neutral", "smile", "shock", "fear", "sad", "tired", "pain", "deadpan"),
    "moves": ("push_in", "pull_out", "dolly", "follow", "static", "reveal", "orbit", "crash_zoom"),
    "sizes": ("wide", "medium", "close", "ecu"),
    # what a close or ecu shot frames: the subject's body or face, a part of it, or a thing in the set
    "focus": ("body", "face", "foot", "hands", "wheel", "wall", "can", "trout", "mug"),
    "gags": ("speed_lines", "impact_frame", "dust_cloud", "slowmo", "ping", "icons", "brows_burn", "sole_blast",
             "hat_hang", "pebble_fall", "singe", "sweat", "stars", "smoke", "fire", "splash", "flinch_insert",
             "bolt_behind", "stick_edge"),
}

FPS, W, H = 24, sets.W, sets.H
O = (W / 2, H / 2)  # the screen point the camera's focus maps to
CAPTION_LINE = 0.41  # the captions' fixed line (fraction of the height)
HEAD_LINE = 0.47  # the focus actor's head top on screen: just under the caption line
SCREEN = {"medium": 0.78, "close": 1.15, "ecu": 1.7}  # a whole body's height on screen per size (of the frame)
SHARP = {"wide": 2.5, "medium": 6.0, "close": 9.0, "ecu": 9.0}  # how fast focus falls off with depth
# An insert on a thing: its size in the actor's units, and how much of the frame's height it fills per shot size
EXTENT = {"face": 330, "foot": 150, "hands": 170, "can": 260, "mug": 170, "trout": 220, "wheel": 230, "wall": 720}
FILL = {"ecu": 0.5, "close": 0.38, "medium": 0.26, "wide": 0.18}
INSERT_Y = 0.66  # where a thing in an insert sits on screen: under the caption line
INSERT_ZOOM = 12.0  # the most an insert zooms: past it a tiny actor's set dissolves into blur
GAP, TAIL = 0.1, 0.7  # a tight story: a breath between lines, a short tail
BEAT = 0.45  # ... and a beat more after a one- or two-word punchline, or a slow-motion gag, to land
SLOW = 0.32  # slow motion's rate
MOVERS = ("run", "walk", "flee")  # the camera tracks these; someone hurrying or sprinting off leaves the frame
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


# ------------------------------------------------------------------ the storyboard in time

@dataclass
class Shot:
    start: float
    end: float
    scene: int
    k: int
    place: str
    subject: str
    focus: str
    camera: str
    size: str
    acts: dict  # who -> (action, expression) in this shot
    props: list
    gags: list
    strike: float | None
    count: int | None
    phrase: str
    sees: str
    payoff: str
    shows: str = ""  # this shot's own part of the phrase's gag (the storyboard's, else made from the shot)


@dataclass
class Beat:
    """One line: its place, its cast (who stands where), its shots, and the year it happens."""
    i: int
    start: float
    end: float
    place: str
    year: int
    say: str
    shots: list = field(default_factory=list)
    order: list = field(default_factory=list)  # who, in order of first appearance (their spot)


def script_of(board: dict) -> dict:
    """The storyboard as the narration pipeline reads a script (one scene per line)."""
    return {"template": "story3d", "title": board.get("title", ""), "cast": board["cast"],
            "scenes": [{"say": ln["say"], "kind": ln["kind"], "place": ln["place"], "keys": ln.get("keys", []),
                        **({"year": ln["year"]} if ln.get("year") else {})} for ln in board["lines"]]}


def timeline(board: dict, spans: list, line_words: list, duration: float) -> list[Beat]:
    """Every phrase's shots on the narration's clock: a phrase opens on its first word (a line's first, on the line's
    first frame), each later shot on its "cut_on" word, at least MIN_SHOT after the one before."""
    beats, year = [], 1977
    for i, (line, (s, _, e), words) in enumerate(zip(board["lines"], spans, line_words)):
        e = duration if i == len(spans) - 1 else e
        year = line.get("year") or year
        beat = Beat(i, s, e, line["place"], year, line["say"])
        at = 0  # the phrase's first word, as an index into the line's words
        for n, ph in enumerate(line["phrases"]):
            size = len(ph["phrase"].split())
            mine = words[at:at + size]
            at += size
            for k, sh in enumerate(ph["shots"]):
                start = s if n == 0 and k == 0 else mine[0].start if k == 0 else next(
                    (w.start for w in mine if _norm(w.text) == sh["cut_on"]), None)
                if start is None or (beat.shots and start < beat.shots[-1].start + MIN_SHOT):
                    continue
                strike = next((w.start for w in mine if sh.get("strike") and _norm(w.text) == sh["strike"]), None)
                acts = {w: tuple(a) for w, a in sh["acts"].items()}
                for who in acts:
                    if who not in beat.order:
                        beat.order.append(who)
                beat.shots.append(Shot(start, e, i, len(beat.shots), sh["place"], sh["subject"], sh["focus"],
                                       sh["camera"], sh["size"], acts, list(sh["props"]), list(sh["gags"]), strike,
                                       sh.get("count"), ph["phrase"], ph.get("sees", ""), ph.get("payoff", ""),
                                       sh.get("shows", "")))
        for a, b in zip(beat.shots, beat.shots[1:]):
            a.end = b.start
        beats.append(beat)
    return beats


MIN_SHOT = 0.5  # seconds: a cut inside a phrase that would come sooner is dropped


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

def _planted(actor: Actor, p: Pose, root: skia.Matrix, sides: str = "rl") -> None:
    """The feet stay where they stand: the legs aim at them and foreshorten (the knees bend towards the camera)."""
    rig = actor.rig
    reach = rig.bones["leg_r"].length + rig.bones["shin_r"].length
    for side in sides:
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


def _reach(actor: Actor, p: Pose, root: skia.Matrix, side: str, x: float, y: float) -> None:
    """The ``side`` hand to (x, y) in the actor's own units."""
    sx = -1 if side == "r" else 1
    actor.rig.ik(f"arm_{side}", f"fore_{side}", tuple(root.mapXY(x, y)), root, p, bend=-sx)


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
ZIP = 0.35  # a sprint-off's wind-up before he is gone


def pose(actor: Actor, action: str, u: float, t: float, ctx: dict) -> dict:
    """The actor's body at ``u`` seconds into its action: -> {"pose", "root", "dx", "turn", "props", "face"}, the root
    already moved (walking, sprinting, hopping) and the legs set. Every action keeps the body moving."""
    p = Pose()
    out = {"dx": 0.0, "dy": 0.0, "tilt": 0.0, "turn": 0.15, "props": {}, "face": {}}
    breathe = math.sin(2 * math.pi * t / 3.2 + actor.x)
    p.scale["torso"] = (1.0, 1.0 + 0.015 * breathe)
    p.rot["head"] = 3 * anim.noise(t, 1 + len(actor.who), 0.9)
    hx, hy = 6 * anim.noise(t, 9 + len(actor.who), 0.7), 0.0
    planted = True
    for b, v in DOWN.items():
        p.rot[b] = v + 3 * anim.noise(t, hash(b) % 7, 0.8)
    arms = []  # IK requests (side, x, y), done once the root is known
    face_dir = 1 if actor.x < W / 2 else -1  # turned in towards the middle of the frame
    impact = ctx.get("impact")  # a swing's blow (s, from the action's start)
    if action == "fish":
        arms.append(("l", 175, -360 + 10 * math.sin(t * 2)))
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
    elif action in ("shock", "flinch", "recoil"):
        if action == "recoil" and impact is not None and u < impact:  # waits for the blow
            p.rot["torso"] = 6
        elif action == "shock":
            k = anim.back_out(u / 0.12)
            sink = anim.ease_in_out((u - 0.7) / 0.8)
            for b in SHOCK:
                p.rot[b] = SHOCK[b] * k + (DOWN[b] - SHOCK[b]) * sink + 6 * anim.noise(t * 9, 6, 3.0) * (1 - sink)
            hy += 30 * anim.pulse(u, 0.0, 0.05, 0.3)
        else:
            k = anim.back_out((u - (impact or 0.0)) / 0.12)
            lean = (-14 if action == "recoil" else 4) * k
            p.rot["torso"] = lean + 2 * math.sin(t * 20)
            p.rot["head"] += (8 if action == "flinch" else -10) * k
            for side, sx in (("r", -1), ("l", 1)):  # hands up between him and it
                arms.append((side, sx * (90 if action == "flinch" else 140), -720 - 20 * math.sin(t * 18)))
            hy += (40 if action == "flinch" else 10) * k
            out["face"] = ({"lids": 0.35, "brow_tilt": 24, "mouth_open": 0.6, "mouth_wide": 1.4, "smile": -1.0}
                           if action == "flinch" else {"pupil": 0.45})  # a wince, eyes squeezed, teeth bared
        out["turn"] = 0.0
    elif action == "run":  # away from what is behind him: a forward lean, arms and legs pumping
        planted = False
        rate, amp, speed = 2.6, 1.0, 500
        go = 1 if actor.x < W * 0.55 else -1
        moving = max(0.0, u)
        hy += _stride(p, moving * rate * 2 * math.pi, amp * anim.clamp(moving / 0.2), 16 * go * amp)
        out["dx"] = go * speed * moving
        out["turn"] = 0.62 * go * anim.ease_out(u / 0.3)
    elif action in ("walk", "hurry_off", "sprint_off"):
        planted = False
        rate, amp, speed = {"walk": (1.9, 0.8, 220), "hurry_off": (2.2, 0.8, 560),
                            "sprint_off": (6.0, 1.3, 15000)}[action]
        go = 1 if actor.x < W * 0.55 else -1
        start = ZIP if action == "sprint_off" else 0.35 if action == "hurry_off" else 0.0
        moving = max(0.0, u - start)
        if action == "sprint_off" and u < ZIP:  # the wind-up: a crouch, leaning back, arms cocked
            k = anim.ease_out(u / ZIP)
            hy += 60 * k
            p.rot["torso"] = -12 * go * k
            for side, sx in (("r", -1), ("l", 1)):
                p.rot[f"arm_{side}"] = sx * -40 * k
        else:
            hy += _stride(p, moving * rate * 2 * math.pi, amp * anim.clamp(moving / 0.2), 7 * go * amp)
        out["dx"] = go * speed * moving
        out["turn"] = 0.62 * go * anim.ease_out(u / 0.3)
    elif action == "hop":  # on one foot, clutching the other
        planted = False
        hop = abs(math.sin(u * math.pi * 3.2))
        out["dy"] = -70 * hop * actor.s
        p.rot["leg_r"], p.rot["shin_r"] = 55, -95
        p.rot["foot_r"] = 40
        p.rot["leg_l"], p.rot["shin_l"] = -4, 4
        out["clutch"] = True  # both hands on the raised foot, wherever the hop puts it
        p.rot["torso"] = 8 * math.sin(u * 7)
        out["turn"] = -0.15
    elif action == "touch_face":  # a tired hand up to the sooty cheek, wiping it
        wipe = math.sin(u * 6.0)
        arms.append(("l", 120 + 12 * wipe, -515 + 20 * wipe))  # within the arm's reach, at the sooty cheek
        p.rot["head"] -= 5 + 2 * wipe
        out["turn"], out["face"] = -0.1, {"hands_front": True, "lids": 0.45}
    elif action == "point":  # an arm thrust up at something far off, shaking
        jab = anim.back_out(u / 0.18)
        arms.append(("l", 120 + 220 * jab + 8 * math.sin(t * 30), -760 - 140 * jab))
        out["turn"] = 0.35
    elif action == "sip":  # the mug up to his lips, a slow sip, down again
        cycle = (u % 2.2) / 2.2
        up = anim.ease_in_out(min(1.0, cycle / 0.3)) * (1 - anim.ease_in_out((cycle - 0.7) / 0.3))
        arms.append(("r", -80 + 30 * up, -420 - 155 * up))  # the mug's rim at his lips, not over his eyes
        p.rot["head"] -= 6 * up
        out["props"]["mug"], out["turn"] = True, 0.2 * face_dir
        out["face"] = {"lids": 0.55 if up > 0.6 else 0.35}
    elif action == "carve":  # a knife scratching a mark into the board beside him
        stroke_ = (u * 1.6) % 1.0
        arms.append(("l", 420 + 10 * math.sin(u * 30), -700 + 200 * stroke_))  # on the board, not beside it
        out["props"]["knife"], out["turn"] = True, 0.45
    elif action == "double_take":  # a glance away, then the head snaps back, twice, the eyes popping
        turn = 0.5 if (u % 0.9) < 0.25 else -0.15 if (u % 0.9) < 0.5 else 0.45
        p.rot["head"] += 12 * math.sin(u * 22) * anim.clamp(1 - u)
        out["turn"], out["face"] = turn * face_dir, {"pupil": 0.35 if u > 0.35 else 1.0, "brow_raise": 26}
    elif action == "head_in_hands":
        for side, sx in (("r", -1), ("l", 1)):
            arms.append((side, sx * 90, -820 + 8 * math.sin(u * 3)))
        p.rot["head"] += 10
        p.rot["torso"] = 6
        out["face"] = {"lids": 0.7}
    elif action == "talk":
        arms.append(("l", 200 + 60 * math.sin(u * 5), -560 - 60 * abs(math.sin(u * 4))))
        out["face"] = {"mouth_open": 0.35 + 0.35 * abs(math.sin(u * 14)), "mouth_round": 0.2}
        out["turn"] = 0.3 * face_dir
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
        rub = 10 * math.sin(u * 14)
        arms += [("r", -210 + rub, -70), ("l", -150 + rub, -60)]
        out["turn"] = -0.2
    elif action in ("drive", "place", "pat", "pour"):
        wheel = ctx.get("wheel")
        hy += 4 * math.sin(t * 9)
        out["turn"] = 0.3
        if action == "drive" and wheel:
            for side, dx in (("r", -165), ("l", 165)):
                arms.append((side, *ctx["to_actor"](wheel[0] + dx + 8 * math.sin(t * 2), wheel[1] - 10)))
        elif action == "place":  # the can held at his chest, set down on the seat, then patted
            reach = anim.ease_in_out((u - 0.85) / 0.65)
            pat = 20 * abs(math.sin((u - 1.5) * 9)) if u > 1.5 else 0.0
            arms.append(("r", -140 - 160 * reach, -520 + 51 * reach - pat))
            out["props"]["can"] = u < 1.5  # held until it reaches the seat, then left there
            out["face"] = {"smile": 1.0, "lids": 0.35, "brow_raise": 10} if u >= 1.5 else {"lids": 0.45}
            p.rot["head"] += 4 * math.sin(u * 4)  # a satisfied nod as he pats it
        elif action == "pat":
            arms.append(("r", -290, -200 - 25 * abs(math.sin(u * 9))))
        else:  # pour: the can lifted over his head and tipped
            lift = anim.ease_in_out((u - 0.15) / 0.45)
            arms.append(("r", -120 + 80 * lift, -300 - 760 * lift))
            out["props"]["pour"] = lift
        if wheel and action != "drive":
            arms.append(("l", *ctx["to_actor"](wheel[0] + 165, wheel[1] - 10)))
    elif action == "wave":
        arms.append(("l", 200 + 50 * math.sin(u * 16), -720))
    elif action == "hang_laundry":
        reach = 18 * math.sin(u * 3)  # both hands up at the line off to one side, so the sheet hangs beside her face
        arms += [("r", 70 + reach, -700 + 12 * math.sin(u * 5)), ("l", 320 + reach, -690)]
        out["turn"], out["props"]["sheet"] = 0.3, True
    elif action == "hold_basket":
        arms += [("r", -95, -300 + 8 * math.sin(u * 4)), ("l", 95, -300 + 8 * math.sin(u * 4))]
        out["props"]["basket"] = True
        out["turn"] = 0.25 * face_dir
    elif action == "swing":
        hit = impact if impact is not None else 0.8
        if impact is None:  # no blow lands in this shot: swing again and again, so the stick is never just held up
            u = 0.35 + (u % 0.9)
        if u < hit - 0.4:
            grip = (40, -760)
        elif u < hit - 0.08:  # the wind-up: up and back, a held anticipation
            e = anim.ease_out((u - hit + 0.4) / 0.32)
            grip = (40 - 120 * e, -760 - 70 * e)
        else:  # the blow: a fast arc across, then the follow-through
            e = anim.ease_in((u - hit + 0.08) / 0.08) if u < hit else 1.0
            follow = anim.ease_out((u - hit) / 0.35) if u >= hit else 0.0
            grip = (-80 + 520 * e - 40 * follow, -830 + 230 * e + 90 * follow)  # high and far: across at the bear's head
        arms.append(("l", *grip))
        p.rot["torso"] = -6 + 14 * anim.clamp((u - hit + 0.1) / 0.15)
        out["turn"], out["props"]["stick"] = 0.5, True
    elif action == "steal":  # a sneaky lean, the trout in its jaws, tiptoeing off with a greedy grin
        p.rot["torso"] = 9 + 6 * math.sin(u * 6)
        hy -= 26 * abs(math.sin(u * 6))
        out["dx"] = 70 * u
        arms += [("r", -40, -600 + 20 * math.sin(u * 4)), ("l", 150, -420)]
        out["turn"], out["props"]["trout"] = -0.35, True
        out["face"] = {"gaze": (-0.8, 0.0), "brow_tilt": 6, "brow_raise": 10, "smile": 1.0}
    elif action == "flee":
        planted = False
        hy += _stride(p, u * 3.0 * 2 * math.pi, 1.0, 10)
        out["dx"] = 950 * u
        out["turn"] = 0.75
        out["face"] = {"pupil": 0.3, "mouth_open": 0.6, "brow_tilt": 20}
        out["props"]["dropped"] = u
    else:  # idle: weight shifting, a hand on the hip now and then; holding a stick, it rests on his shoulder
        if ctx.get("stick"):
            arms.append(("l", 200, -530))
            out["props"]["shoulder"] = True
        elif actor.kind != "bear" and math.sin(actor.x) > 0.3:
            arms.append(("r", -150, -300))
        out["turn"] = 0.2 * face_dir + 0.1 * math.sin(t * 0.8)
    struck = actor.struck_at
    if struck is not None and 0 <= t - struck < 1.2 and action in ("idle", "fish", "drive", "hang_laundry", "shock"):
        k = anim.back_out((t - struck) / 0.12)
        sink = anim.ease_in_out((t - struck - 0.6) / 0.6)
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
    elif action == "hop":
        _planted(actor, p, root, "l")
    if out.pop("clutch", False):
        inv = skia.Matrix()
        root.invert(inv)
        foot = inv.mapXY(*actor.rig.matrices(root, p)["foot_r"].mapXY(0, 0))
        arms += [("r", foot.x() - 30, foot.y() - 20), ("l", foot.x() + 40, foot.y() - 30)]
    for side, x, y in arms:
        _reach(actor, p, root, side, x, y)
    out["pose"], out["root"] = p, root
    return out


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
    """The whole Short as a function of time: the beats, their casts, the camera, the gags."""

    def __init__(self, board: dict, beats: list[Beat], words: list[dict], duration: float):
        self.board, self.beats, self.words, self.duration = board, beats, words, duration
        self.cast = {}
        for beat in beats:
            for n, who in enumerate(beat.order):
                actor = Actor(who, board["cast"][who]["model"].removeprefix("mpfb:"), beat, n)
                if actor.kind == "ranger":
                    self._state(actor, beat)
                self.cast[(beat.i, who)] = actor
        self.shots = [sh for b in beats for sh in b.shots]
        for sh in self.shots:
            for s, target in self._strikes(sh):
                if target is not None and target.struck_at is None:
                    target.struck_at = s
        self.seen = {}  # this frame's drawn actors: who -> (mats, pose result, look)
        self._heads = {}  # head_top is fixed per (actor, shot): sampled once, not every frame
        self._targets = {}  # ... and so is an insert's target

    def _state(self, actor: Actor, beat: Beat) -> None:
        """What the line says about him at the start: already struck (hair on fire, "still burning")."""
        words = {_norm(w) for w in beat.say.split()}
        acts = [a for sh in beat.shots for w, (a, _) in sh.acts.items() if w == actor.who]
        on_fire = "hair" in words and bool({"fire", "burning"} & words)  # his hair, not a burning tower
        actor.burning = actor.pre_struck = on_fire and ("slap_fire" in acts or "burning" in words)

    # ---------------------------------------------------------------- per frame

    def shot_at(self, t: float) -> Shot:
        return next((sh for sh in reversed(self.shots) if sh.start <= t), self.shots[0])

    def slow(self, t: float, shot: Shot) -> float:
        """The picture's clock in this shot: in slow motion from its gag (the strike, or just in) onwards."""
        if "slowmo" not in shot.gags:
            return t
        at = shot.strike + 0.3 if shot.strike is not None else shot.start + 0.2  # the bolt at speed, then slow
        return t if t <= at else at + (t - at) * SLOW

    def _gag_time(self, shot: Shot) -> float:
        """When this shot's gag lands: on its strike word, else just after the cut."""
        return shot.strike if shot.strike is not None else shot.start + 0.2

    def _look(self, actor: Actor, expression: str, t: float, extra: dict, shot: Shot) -> rangers.Look:
        face = dict(rangers.EXPRESSIONS[FACES.get(expression, "calm")])
        struck = actor.struck_at is not None and t >= actor.struck_at
        if struck and t - actor.struck_at < 0.7:
            face = dict(rangers.EXPRESSIONS["shock"])
        lids = face.pop("lids")
        lids = max(lids, anim.pulse((t + actor.x * 0.37) % 3.7, 3.2, 0.08, 0.12))  # blinks, out of step
        look = rangers.Look(**face, lids=lids, **{k: v for k, v in actor.switches.items()})
        after = struck or actor.pre_struck or ("fire" in shot.gags and actor.who == shot.subject)
        if after and not actor.is_bear:
            look.hat_on = False
            look.hair = "frazzled"
            look.soot = 1.0 if not struck else anim.ease_out((t - actor.struck_at - 0.04) / 0.25)
            look.hair_burnt = 0.5
        burnt = [sh for sh in actor.beat.shots if "brows_burn" in sh.gags and sh.subject == actor.who]
        if burnt and t >= self._gag_time(burnt[0]):
            look.brows = False  # they are gone the moment the tufts lift
            look.mouth_open, look.smile, look.brow_tilt = max(look.mouth_open, 0.6), -1.0, 24  # a wince, not a blank stare
        blasted = [sh for sh in actor.beat.shots if "sole_blast" in sh.gags and sh.subject == actor.who]
        if blasted and t >= self._gag_time(blasted[0]):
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
        """What an action needs from the shot: a swing's moment of impact, the cab's wheel, a stick to hold."""
        ctx = {"impact": None, "wheel": None}
        if shot.strike is not None and shot.acts.get(shot.subject, ("",))[0] == "swing":
            ctx["impact"] = shot.strike - began
        if shot.place == "cab":
            ctx["wheel"] = sets.WHEEL
        ctx["stick"] = "stick" in shot.props and actor.who == shot.subject
        inv = skia.Matrix()
        root = skia.Matrix()
        root.preTranslate(actor.x, actor.y)
        root.preScale(actor.s, actor.s)
        root.invert(inv)
        ctx["to_actor"] = lambda x, y: (inv.mapXY(x, y).x(), inv.mapXY(x, y).y())
        return ctx

    def _posed(self, actor: Actor, shot: Shot, t: float):
        """(pose result, matrices, action, expression) of the actor at picture time ``t`` in this shot's set."""
        actor.stand(sets.SETS[shot.place])
        action, expression, began = actor.act(t)
        got = pose(actor, action, t - began, t, self._ctx(actor, shot, action, began))
        return got, actor.rig.matrices(got["root"], got["pose"]), action, expression

    def head_top(self, actor: Actor, shot: Shot) -> tuple:
        """Where the top of his head (or hat) is in this shot: the highest it gets, held steady, so the framing never
        jitters with a jolt and a face thrown up early in the shot never rises into the captions; a mover's x is
        tracked separately."""
        key = (id(actor), shot.start)
        if key not in self._heads:
            best = None
            for u in (0.02, 0.3, 0.6, 0.9):
                t = shot.start + (shot.end - shot.start) * u
                got, mats, _, expression = self._posed(actor, shot, t)
                if actor.is_bear:
                    p = mats["head"].mapXY(0, bears.HEAD_TOP - 30)
                else:
                    hat = self._look(actor, expression, t, {}, shot).hat_on
                    p = mats["head"].mapXY(0, rangers.HEAD_TOP - (150 if hat else 70))
                point = p.x() - got["dx"] * actor.s, p.y()
                if best is None:
                    best = point  # his x where the shot finds him (a mover is tracked from there), his highest head
                elif point[1] < best[1]:
                    best = best[0], point[1]
            self._heads[key] = best
        return self._heads[key]

    def target(self, shot: Shot) -> tuple | None:
        """The world point an insert frames (its "focus"): a part of the subject, or a thing in the set."""
        actor = self.cast.get((shot.scene, shot.subject))
        if actor is None or shot.focus in ("body", "face"):
            return None
        key = (id(actor), shot.start)
        if key not in self._targets:
            self._targets[key] = self._target(actor, shot)
        return self._targets[key]

    def _target(self, actor: Actor, shot: Shot) -> tuple:
        t = min(shot.start + 0.3, shot.end)
        got, mats, _, _ = self._posed(actor, shot, t)
        s = actor.s
        if shot.focus == "foot":
            p = mats["foot_r"].mapXY(0, -10)
        elif shot.focus in ("hands", "mug"):
            p = mats["hand_r"].mapXY(0, 30)
        elif shot.focus == "trout":
            p = mats["head"].mapXY(0, -40)
        elif shot.focus == "can":
            return actor.x - 300 * s, 1560.0
        elif shot.focus == "wheel":
            x = self.truck_state(actor, shot.end, shot)[0]
            return x + 300 * s, actor.y - 60 * s
        else:  # the wall of tally marks beside him
            return actor.x + 270 * s, actor.y - 630 * s
        return p.x(), p.y()

    def draw_actor(self, c, actor: Actor, t: float, shot: Shot, faces: list | None = None, cam=None) -> None:
        got, mats, action, expression = self._posed(actor, shot, t)
        look = self._look(actor, expression, t, got["face"], shot)
        look.turn = got["turn"]
        if action == "point":
            look.hand_l = "point"  # a pointing finger, not a fist
        if action == "sprint_off" and t - actor.act(t)[2] > ZIP and actor.switches.get("hat_on", True):
            look.hat_on = False  # his hat stays behind, hanging in the air (the hat_hang gag draws it)
        if "truck" in shot.props and shot.place == "road" and actor.who == shot.subject:
            self._truck(c, actor, t, shot, look, got["pose"])
            return
        self.seen[actor.who] = (mats, got, look)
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
        xray = self.xray(actor, t) and shot.focus in ("body", "face")  # an insert shows its own gag instead
        if "tally_wall" in shot.props and actor.who == shot.subject:  # the board behind his carving hand
            carving = anim.clamp((t - shot.start - 0.25) / 0.9)
            tip = gags.tally_wall(c, actor.x + 230 * actor.s, actor.y - 980 * actor.s, 520 * actor.s, 700 * actor.s,
                                  shot.count or 67, carving, actor.s)
            if 0 < carving < 1:
                fill(c, oval(tip[0] + 14 * actor.s, tip[1], 8 * actor.s, 6 * actor.s), rgb("E8C9A0"))  # a chip
        with rangers.dressed(actor.palette):
            if xray:
                paint.XRAY = (rangers.C["xray"], rangers.C["xray_line"])
            actor.rig.draw(c, parts, mats, look)
            paint.XRAY = None
            if xray:
                rangers.draw_skeleton(c, mats, look)
        self._props(c, actor, mats, got, t, shot)
        head = self._head(mats, actor)
        pour = got["props"].get("pour", 0.0)
        douse = max(0.0, 1.0 - pour / 0.95) if "fire" in shot.gags and actor.who == shot.subject else 0.0
        burning = actor.burning or douse > 0.0
        if burning:  # the water puts the fire out over its pour, never in one frame
            fx.flames(c, head[0], head[1] + 40 * actor.s, 150 * actor.s, t, 1.0 if actor.burning else douse, seed=3)
            fx.smoke(c, [(t - k * 0.35 - (t % 0.35), head[0], head[1], 15 * actor.s, 0.4) for k in range(4)], t)
        elif actor.struck_at is not None and t > actor.struck_at + 0.3 or actor.pre_struck or (
                "smoke" in shot.gags and actor.who == shot.subject):
            fx.smoke(c, [(math.floor(t / 0.5) * 0.5 - k * 0.5, head[0], head[1], 11 * actor.s, 0.4)
                         for k in range(3)], t)
        if actor.struck_at is not None and 0 <= t - actor.struck_at < 1.2 and not actor.is_bear \
                and shot.start <= actor.struck_at < shot.end:  # only the shot the strike lands in, never hanging over the next
            if actor.switches.get("hat_on", True) and shot.focus != "foot":
                _hat_flight(c, (head[0], head[1] + 40 * actor.s), t - actor.struck_at, actor.s)
            if 0 <= t - actor.struck_at < 0.5 and not xray:
                mid = mats["torso"].mapXY(0, -120)
                fx.crackle(c, mid.x(), mid.y(), 280 * actor.s, t, 1)

    def _props(self, c, actor: Actor, mats, got: dict, t: float, shot: Shot) -> None:
        props, s = got["props"], actor.s
        hand_l = mats["hand_l"].mapXY(0, 40)
        hand_r = mats["hand_r"].mapXY(0, 40)

        def at(x, y, draw):
            c.save()
            c.translate(x, y)
            c.scale(s, s)
            draw()
            c.restore()

        if props.get("rod") or ("rod" in shot.props and actor.who == shot.subject and actor.kind == "ranger"):
            struck = actor.struck_at
            if struck is not None and t >= struck and shot.start <= struck < shot.end:  # flung from his hands by the strike
                age = t - struck
                if age < 1.2:
                    c.save()
                    c.translate(hand_l.x() + 500 * age * s, hand_l.y() - 1200 * age * s + 1900 * age * age * s)
                    c.rotate(500 * age)
                    c.scale(s, s)
                    gags.rod(c, (0, 0), t)
                    c.restore()
            elif props.get("rod"):
                at(hand_l.x(), hand_l.y(), lambda: gags.rod(c, (0, 0), t, line_to=((880 - hand_l.x()) / s,
                                                                                  (1300 - hand_l.y()) / s)))
        if props.get("stick") or ("stick" in shot.props and actor.who == shot.subject and not actor.is_bear):
            fore = mats["fore_l"].mapXY(0, 0)
            ang = math.degrees(math.atan2(hand_l.y() - fore.y(), hand_l.x() - fore.x()))
            at(hand_l.x(), hand_l.y(), lambda: gags.stick(c, (0, 0), -52 if props.get("shoulder") else ang - 20))
        if props.get("trout"):
            mouth = mats["head"].mapXY(got["turn"] * 56, -50)
            gags.trout(c, mouth.x() + 20 * s, mouth.y() + 30 * s, s * 1.2, -70 + 8 * math.sin(t * 6),
                       12 * math.sin(t * 14))
        if "dropped" in props:
            age = props["dropped"]
            y = min(actor.y - 20 * s, actor.y - 700 * s + 1800 * age * age * s)
            gags.trout(c, actor.x - 120 * age * s, y, s * 1.2, -70 + 400 * min(age, 0.4), 20 * math.sin(t * 20))
        if props.get("can"):
            gags.can(c, hand_r.x(), hand_r.y() + 100 * s, s * 1.25)  # held at the seat's own height, so it never jumps
        elif "pour" in props:
            lift = props["pour"]
            gags.can(c, hand_r.x(), hand_r.y() + 140 * s * (1 - lift), s * 0.9, -150 * anim.clamp((lift - 0.8) / 0.2))
        elif "water_can" in shot.props and actor.who == shot.subject:
            gags.can(c, actor.x - 300 * s, 1600, s * 1.25)  # standing on the seat beside him
        if props.get("basket"):
            gags.basket(c, (hand_r.x(), hand_r.y()), (hand_l.x(), hand_l.y()))
        if props.get("sheet"):  # the sheet she is pinning up, hanging from her hands
            gags.sheet(c, (hand_r.x(), hand_r.y()), (hand_l.x(), hand_l.y()), 260 * s, t,
                       actor.struck_at is not None and t >= actor.struck_at)
        if props.get("mug"):
            gags.mug(c, hand_r.x() + 10 * s, hand_r.y() + 60 * s, s, t)
        if props.get("knife"):
            at(hand_l.x(), hand_l.y(), lambda: gags.knife(c, (0, 0), -30, 2.0))

    def truck_state(self, actor: Actor, t: float, shot: Shot) -> tuple[float, float, float]:
        """(x, speed, tilt) of his truck over the line: driving, or (the line ends at a cliff) rolling from its first
        road shot to a stop with its front wheel half over the edge (just after an insert of that wheel opens),
        teetering."""
        road = [sh for sh in actor.beat.shots if sh.place == "road" and "truck" in sh.props]
        t0 = road[0].start if road else shot.start
        if "cliff" in {_norm(w) for w in actor.beat.say.split()}:
            wheel = next((sh for sh in road if sh.focus == "wheel"), None)
            stop_at = (wheel.start + 0.3) if wheel else t0 + 1.8
            stop = sets.CLIFF_X - 300 * actor.s + 70  # the front wheel half over the edge
            roll = anim.clamp((t - t0) / max(stop_at - t0, 0.3))
            after = max(0.0, t - stop_at)
            nose = 5 * (1 - math.exp(-after * 3)) + 5 * math.sin(after * 9) * math.exp(-after * 1.5)
            return stop - 450 * (1 - roll) ** 2, 500 * (1 - roll), nose if t > stop_at else 0.0
        return actor.x + 900 * (t - t0), 900.0, 0.0

    def _truck(self, c, actor: Actor, t: float, shot: Shot, look, p: Pose) -> None:
        """The lead in his truck on the road, seen through its window."""
        x, speed, tilt = self.truck_state(actor, t, shot)
        s = actor.s

        def driver(c2, bob):  # seated at the wheel, his head in the window
            root = skia.Matrix()
            root.preTranslate(-150, -12 + bob)
            root.preScale(0.3, 0.3)
            seated = Pose(rot={"arm_r": 40, "fore_r": -60, "arm_l": -40, "fore_l": 60,
                               "head": p.rot.get("head", 0.0)})
            mats = actor.rig.matrices(root, seated)
            parts = [q for q in actor.parts if not q.bone.startswith(("leg", "shin", "foot"))]
            with rangers.dressed(actor.palette):
                actor.rig.draw(c2, parts, mats, look)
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
        moving = action in MOVERS
        thing = self.target(shot)
        if thing is not None and shot.size not in ("close", "ecu"):  # a medium on a thing: him and it, a two-shot
            fx_, thing = (fx_ + thing[0]) / 2, None
        if truck and thing is None:
            fx_, fy = self.truck_state(focus, t, shot)[0] + 60 * focus.s, focus.y - 330 * focus.s
        elif moving:  # the camera tracks a mover
            got = pose(focus, action, t - began, t, self._ctx(focus, shot, action, began))
            fx_ += got["dx"] * focus.s
        center = None
        if thing is not None:  # an insert: the thing big, under the caption line
            z = min(INSERT_ZOOM, max(1.0, FILL[shot.size] * H / (EXTENT[shot.focus] * focus.s)))
            center = [thing[0] - (W / 2 - O[0]) / z, thing[1] - (H * INSERT_Y - O[1]) / z]
        elif shot.size == "wide":  # a set piece still reads: the subject at least a third of the frame, the set above him
            cast = [self.cast[(shot.scene, w)] for w in shot.acts if (shot.scene, w) in self.cast]
            body = max(1.0, focus.y - fy)  # head to feet, in world units
            z = max(1.0, min((0.35 * H / body) ** (1 / focus.depth), 1.75))  # 1.75: past it the set piece itself goes
            cx = fx_ if truck or moving or not cast else sum(a.x for a in cast) / len(cast)
            # a wide holds its framing while the cast moves; the tower is tall, so its subject sits low and the burning
            # cab and the roof above him stay in the frame
            line = H * (0.64 if shot.place == "tower" else HEAD_LINE + 0.025)
            lift = (fy - O[1] - (line - O[1]) / z ** focus.depth) / focus.depth  # his head on the line, the set above it
            if not truck:
                for a in cast:
                    a.stand(sets.SETS[shot.place])
                    head = self.head_top(a, shot)[1]
                    lift = min(lift, (head - O[1] - (line - O[1]) / z ** a.depth) / a.depth)
            center = [cx, max(H / 2 - 300, O[1] + lift)]
        else:
            size = "ecu" if shot.focus == "face" and shot.size == "ecu" else shot.size
            z = max(1.0, SCREEN[size] * H / (focus.height * focus.s))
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
        elif move == "crash_zoom":  # a hard cut lands already close, then an even push in: no per-frame slam to pop
            z *= 0.86 + 0.14 * (t - shot.start) / max(shot.end - shot.start, 0.01)
        z = max(1.0, z)
        if center is None:  # the focus's head top on the head line
            center = [fx_ - (W / 2 - O[0]) / z, fy - (H * HEAD_LINE - O[1]) / z]
        travel = {"dolly": 230, "orbit": 200, "static": 30, "push_in": 50, "pull_out": 50, "reveal": 40}.get(move, 0)
        center[0] += travel * (1 - 2 * u) / z ** 0.5 * (1.0 if shot.size == "wide" else 0.4)  # a medium drifts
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
        hits = [s for s, _ in self._strikes(shot)] + ([shot.strike] if shot.strike is not None else [])
        for s_ in hits:  # lightning or a blow shakes the frame
            sx, sy = fx.shake(t, s_, 34.0 if self._strikes(shot) else 18.0)
            shake = (shake[0] + sx, shake[1] + sy)
        whole = {"sit_hurt": 700, "hop": 1200, "run": 1100}.get(action)  # feet in frame, even in a closer shot
        if whole and shot.size != "wide" and thing is None:
            z = max(1.0, min(z, (0.95 - HEAD_LINE) * H / (whole * focus.s)))
            center = [fx_ - (W / 2 - O[0]) / z, fy - (H * HEAD_LINE - O[1]) / z]
        if thing is None and shot.size != "wide":  # every face in the shot under the captions, not just his
            cam = Camera(z, tuple(center), focus_depth, sharp, shake)
            line = H * CAPTION_LINE + 100  # the caption band, with a margin
            for w in shot.acts:
                other = self.cast.get((shot.scene, w))
                if other is not None and other is not focus:
                    other.stand(sets.SETS[shot.place])
                    oy = cam(*self.head_top(other, shot), other.depth)[1]
                    if oy < line:  # lower the frame by what that face needs, at its plane's share
                        center[1] -= (line - oy) / cam.zoom(other.depth) / other.depth
        return Camera(z, tuple(center), focus_depth, sharp, shake)

    # ---------------------------------------------------------------- one frame

    def draw(self, c, t: float, faces: list | None = None) -> None:
        shot = self.shot_at(t)
        if "flinch_insert" in shot.gags and shot.end - t < 4 / FPS:  # the last four frames: his face, not the boot
            shot = replace(shot, focus="face", size="close", camera="static", props=[], gags=["smoke"],
                           acts={shot.subject: ("flinch", "pain")})
        set_ = sets.SETS[shot.place]
        beat = self.beats[shot.scene]
        pt = self.slow(t, shot)  # the picture's clock (slow motion through a gag)
        cam = self.camera(pt, shot)
        self.seen = {}
        struck = None
        for a in self.cast.values():
            if a.beat.i == beat.i and a.struck_at is not None and pt >= a.struck_at:
                struck = pt - a.struck_at
        burn = 1.0 if shot.place == "tower" and "burning" in {_norm(w) for w in beat.say.split()} else 0.0
        st = {"storm": 1.0 if shot.place != "lake" else 0.9, "t": pt - beat.start, "burn": burn, "struck": struck,
              "speed": 900.0 if shot.place == "cab" else 0.0, "ripples": []}
        insert = shot.focus not in ("body", "face")  # an insert: nothing passes in front of the thing it shows
        layers = [(d, 0, n, ("set", fn)) for n, (fn, d) in enumerate(set_.layers) if not (insert and d > 1.05)]
        for s in self._far_bolts(shot):  # lightning far off, in the sky over the mountains
            if s - 0.02 <= pt < s + 0.1 or s + 0.2 <= pt < s + 0.28:
                layers.append((0.13, 0, -1, ("set", lambda cc, *_: fx.bolt(cc, (230, 60), (330, 1010), 21))))
        actors = [a for (i, w), a in self.cast.items() if i == beat.i and w in shot.acts]  # only who the shot casts
        layers += [(a.depth, 1, n, ("actor", a)) for n, a in enumerate(actors)]
        layers.sort(key=lambda x: x[:3])
        for depth, _, _, (kind, what) in layers:
            if kind == "set":
                cam.layer(c, depth, lambda cc, fn=what: fn(cc, st["t"], st))
            else:
                cam.layer(c, depth, lambda cc, a=what: self.draw_actor(cc, a, pt, shot, faces, cam))
        cam.layer(c, 1.0, lambda cc: self._gags(cc, pt, shot), sharp=True)
        self._bolts(c, cam, pt, shot, set_)
        fx.grade(c, W, H, STORM, 0.14 if shot.place != "lake" else 0.08)
        fx.flash(c, W, H, self._flash(pt, shot))
        self._screen_gags(c, cam, t, pt, shot)

    def _gags(self, c, t: float, shot: Shot) -> None:
        """The shot's gags in the world, on the subject (and on whoever a blow lands on)."""
        if "pebble_fall" in shot.gags and shot.focus == "wheel":  # before the seen check: the truck path has no mats
            actor = self.cast.get((shot.scene, shot.subject))
            if actor is not None:
                gags.pebble(c, sets.CLIFF_X + 110, actor.y - 10, t - shot.start - 0.05, actor.s * 1.5)
        if "bolt_behind" in shot.gags:  # the bolt that chased him, still at his heels
            actor = self.cast.get((shot.scene, shot.subject))
            if actor is not None:
                s = actor.s
                x, y = actor.x + self._posed(actor, shot, t)[0]["dx"] * s - 150 * s, actor.y  # it keeps up with him
                fx.glow(c, x, y - 500 * s, 260, rgb("CFEAFF", 0.55))
                fx.bolt(c, (x - 140 * s, y - 1200 * s), (x, y - 100 * s), 7, 0.75 + 0.25 * abs(math.sin(t * 18)))
        seen = self.seen.get(shot.subject)
        actor = self.cast.get((shot.scene, shot.subject))
        if seen is None or actor is None:
            return
        mats, got, _ = seen
        s, g, at = actor.s, shot.gags, self._gag_time(shot)
        head = self._head(mats, actor)
        if "brows_burn" in g:
            brows = [mats["head"].mapXY(sx * 48, -203) for sx in (-1, 1)]
            gags.tufts(c, [(p.x(), p.y()) for p in brows], t - at - 0.1, s, t)
        if "sole_blast" in g and t >= at:
            foot = mats["foot_r"].mapXY(0, 20)
            gags.sole(c, foot.x(), foot.y(), t - at, s)
            spot, landed = gags.toenail(c, foot.x(), foot.y() - 20 * s, max(0.0, t - at), s, actor.y + 4 * s)
            if landed and "ping" in g:
                land = at + gags.toenail_lands(foot.y() - 20 * s, actor.y + 4 * s, s)
                gags.ping(c, spot[0], spot[1] - 20 * s, t - land, s * 1.4)
        elif "ping" in g:
            tip = (actor.x + 490 * s, actor.y - 630 * s) if "tally_wall" in shot.props else head
            gags.ping(c, tip[0], tip[1], t - shot.start - 1.15, s * 1.4)
        if "dust_cloud" in g:
            action, _, began = actor.act(t)
            go = ZIP if action == "sprint_off" else 0.0
            x = actor.x if action == "sprint_off" else actor.x + got["dx"] * s  # the kick-off stays put, a runner's dust follows
            gags.dust(c, x, actor.y, t - max(began, shot.start) - go, s * 1.2, seed=shot.k)
        if "hat_hang" in g:
            action, _, began = actor.act(t)
            if action == "sprint_off" and t - began > ZIP:
                hang = t - began - ZIP
                top = mats["head"].mapXY(0, rangers.HEAD_TOP + 52)
                hx = actor.x + (top.x() - (actor.x + got["dx"] * s))  # where his head was, before he went
                hy = top.y() + max(0.0, hang - 0.6) ** 2 * 3000 * s
                c.save()
                c.translate(hx, min(hy, actor.y - 40 * s))
                c.scale(s, s)
                with rangers.dressed(actor.palette):
                    rangers.draw_hat(c)
                c.restore()
        if shot.strike is not None and shot.acts[shot.subject][0] == "swing":  # the stick lands: a comic burst
            victim = next((w for w, (a, _) in shot.acts.items() if w != shot.subject and w in self.seen), None)
            if victim is not None:
                top = self.seen[victim][0]["head"].mapXY(0, -160)
                gags.burst(c, top.x(), top.y(), t - shot.strike, s * 1.6)
        if "sweat" in g:
            gags.sweat(c, (head[0], head[1] + 120 * s), t, s)
        if "splash" in g and "pour" in got["props"] and got["props"]["pour"] > 0.8:
            pour_at = shot.start + 0.15 + 0.45 * 0.8
            gags.splash(c, head[0], head[1] + 40 * s, t - pour_at, s)
        if "stars" in g:
            hit = shot.strike if shot.strike is not None else shot.start
            victim = next((self.seen[w] for w, (a, _) in shot.acts.items() if a in ("recoil", "flee")
                           and w in self.seen), None)
            if t >= hit:
                if victim is not None:
                    vm = victim[0]
                    vh = vm["head"].mapXY(0, bears.HEAD_TOP if "bear" in shot.acts else rangers.HEAD_TOP)
                    gags.stars(c, (vh.x(), vh.y()), t, s)
                else:
                    gags.stars(c, head, t, s)

    def _screen_gags(self, c, cam, t: float, pt: float, shot: Shot) -> None:
        """Gags drawn over the finished frame at screen size: pop-up icons, speed lines, the impact frame."""
        if "icons" in shot.gags and "tally_wall" not in shot.props:  # a scoreboard row along the bottom
            gags.icons(c, W / 2, H * 0.87, W - 140, shot.count or 7, pt - shot.start - 0.25)
        if "speed_lines" in shot.gags:
            actor = self.cast.get((shot.scene, shot.subject))
            action = actor.act(pt)[0] if actor else "idle"
            if action in ("run", "sprint_off", "flee", "walk", "hurry_off", "drive"):
                y = cam(actor.x, actor.y - 500 * actor.s, actor.depth)[1] if actor else H / 2
                if action != "sprint_off" or pt - actor.act(pt)[2] > ZIP:
                    gags.speed_lines(c, W, H, t, y, seed=shot.k)
            elif t - shot.start < 0.4 or (shot.strike is not None and 0 <= t - shot.strike < 0.35):
                gags.speed_lines(c, W, H, t, None, seed=shot.k)
        if "stick_edge" in shot.gags:  # the follow-through sweeps in from off-frame, a clear silhouette
            sweep = anim.clamp((t - shot.start) / max(shot.end - shot.start, 0.01))
            gags.stick(c, (-120 + 160 * sweep, H * 0.52), -22 - 10 * sweep, 2.4)
        if "impact_frame" in shot.gags:
            at = shot.strike if shot.strike is not None else shot.start + 0.15
            if 0 <= t - at < 2 / FPS:
                gags.impact(c, W, H)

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
        near = sum(anim.pulse(t, s - 0.04, 0.03, 0.12) + 0.6 * anim.pulse(t, s + 0.08, 0.03, 0.12)
                   + 0.4 * anim.pulse(t, s + 0.2, 0.03, 0.2) for s, _ in self._strikes(shot))
        return near + sum(0.35 * anim.pulse(t, s, 0.03, 0.15) for s in self._far_bolts(shot))

    def _bolts(self, c, cam, t: float, shot: Shot, set_: sets.Set) -> None:
        for s, target in self._strikes(shot):
            for start, seed in ((s - 0.04, 11), (s + 0.08, 12), (s + 0.2, 13)):  # three strokes, a flicker
                if not start <= t < start + 0.08:
                    continue
                runner = self.cast.get((shot.scene, shot.subject))
                if target is None and runner is not None:  # it chases him: it lands on the ground just behind him
                    got, _, _, _ = self._posed(runner, shot, s)
                    hit = (runner.x + got["dx"] * runner.s - 260 * runner.s, runner.y)
                elif target is None:
                    hit = set_.strike_point
                else:
                    got, mats, _, _ = self._posed(target, shot, s)
                    point = mats["foot_r"].mapXY(0, 0) if shot.focus == "foot" else \
                        mats["head"].mapXY(0, rangers.HEAD_TOP)
                    hit = (point.x(), point.y())
                    if "truck" in shot.props and shot.place == "road":
                        hit = (self.truck_state(target, s, shot)[0] - 150 * target.s, target.y - 280 * target.s)
                origin = (set_.bolt_from[0] if set_.bolt_from[0] is not None else hit[0] + 220, set_.bolt_from[1])
                if shot.focus == "foot" and target is not None:  # in an insert the bolt comes in from above frame
                    origin = (hit[0] + 160 * target.s, hit[1] - 1400 * target.s)
                depth = target.depth if target is not None else 0.78

                def bolt(cc, origin=origin, hit=hit, seed=seed):
                    fx.glow(cc, hit[0], hit[1], 240, rgb("CFEAFF", 0.8))
                    fx.bolt(cc, origin, hit, seed)
                cam.layer(c, depth, bolt, sharp=True)


class Camera:
    """The multiplane camera: a layer at depth d is zoomed by zoom ** d about its share d of the camera's travel, so
    far planes barely move and the foreground sweeps past; out of focus (by |d - focus| and the shot's sharpness)
    it is drawn small and scaled up."""

    # Offscreen blurred layers, reused by size across frames. A render draws on one thread, so a surface can outlive
    # the camera that made it; clear() and a save/restore keep each layer's output exactly what a fresh surface gave.
    _surfaces: dict = {}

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
        key = (W // shrink, H // shrink)
        small = self._surfaces.get(key)
        if small is None:
            small = self._surfaces[key] = skia.Surface(*key)
        sc = small.getCanvas()
        sc.clear(skia.ColorTRANSPARENT)  # reused from another layer: start it empty
        sc.save()
        sc.scale(1 / shrink, 1 / shrink)
        self._apply(sc, d)
        draw(sc)
        sc.restore()
        c.drawImageRect(small.makeImageSnapshot(), skia.Rect.MakeWH(W, H),
                        skia.SamplingOptions(skia.FilterMode.kLinear))


# ------------------------------------------------------------------ the critics

def critic(film: Film, luma: list, diffs: list, faces: dict, words: list[dict]) -> dict:
    """What a picture editor would bounce: flashes and frame pops outside a cut, a strike or a gag, the same shot
    twice, and a face under the caption line while a caption shows."""
    from .. import quality
    cuts = {round(sh.start * FPS) for sh in film.shots}
    cuts |= {round((sh.end - 4 / FPS) * FPS) for sh in film.shots if "flinch_insert" in sh.gags}  # the face insert
    hits = [(sh.strike if sh.strike is not None else sh.start, 36 if "slowmo" in sh.gags else 12)
            for sh in film.shots if sh.strike is not None or "impact_frame" in sh.gags]  # slow motion stretches it
    expected = lambda f: (any(abs(f - c_) <= 1 for c_ in cuts)  # noqa: E731
                          or any(-2 <= f - s * FPS <= span for s, span in hits))
    flashes = [t for t in quality.flashes(luma, FPS) if not expected(round(t * FPS))]
    typical = sorted(diffs)[len(diffs) // 2] if diffs else 0.0
    pops = [round(f / FPS, 2) for f, d in enumerate(diffs) if d > max(18.0, 4 * typical) and not expected(f)]
    seen, repeats = {}, []
    for sh in film.shots:
        sign = (sh.place, sh.subject, sh.acts[sh.subject][0], sh.size, sh.focus, sh.camera)
        if sign in seen:
            repeats.append(f"{sh.start:.1f}s repeats {seen[sign]:.1f}s: {sign}")
        seen.setdefault(sign, sh.start)
    band = (H * CAPTION_LINE - 80, H * CAPTION_LINE + 80)
    showing = lambda t: any(w["start"] <= t <= w["end"] + 0.35 for w in words)  # noqa: E731
    over = []
    for f, rows in faces.items():
        t = f / FPS
        sh = film.shot_at(t)
        if not showing(t) or sh.focus == "face" or sh.size == "ecu":  # a face filling an insert is the point
            continue
        for who, (x, y), r in rows:
            if 0 <= x <= W and y - r < band[1] and y + r * 0.2 > band[0]:
                over.append(f"{t:.2f}s {who}")
    return {"flashes": flashes, "pops": pops[:40], "repeats": repeats, "caption_over_face": over[:40],
            "caption_over_face_frames": len(over)}


_JUDGE = """You are the picture editor of a 2D-animated YouTube Short. These are three frames (in order) of ONE shot.
The narrator says: {phrase!r}
The storyboard for the whole phrase (it may take several shots): {sees}
THIS shot is shot {k} of {n} of the phrase, and its part is: {shows}
Judge this shot only on its own part, from what you see in the frames. Does it show it clearly? Would a viewer with
the sound off get it? Reply JSON only: {{"score": 1-10, "missing": "what the frames do not show of this shot's part,
5-25 words, or none"}}"""
PASS = 8  # a shot under this is fixed and re-rendered
VISION_POOL = "vision"
ACTIONS = {"slap_fire": "slapping at the flames on his head", "steal": "sneaking off with a trout in its jaws",
           "double_take": "doing a double take", "shock": "jolted by lightning, arms flung up",
           "touch_face": "touching their own face", "run": "running away", "flinch": "flinching",
           "hop": "hopping on one foot, clutching the other", "drive": "driving", "recoil": "recoiling",
           "place": "setting a water can down on the seat", "pour": "dumping a can of water over his head",
           "walk": "walking", "point": "pointing at something far off", "talk": "talking",
           "sprint_off": "sprinting out of frame", "hang_laundry": "pinning laundry on a line",
           "hold_basket": "holding a laundry basket", "sip": "sipping coffee from a mug", "swing": "swinging a stick",
           "flee": "running away", "wave": "waving", "carve": "carving a mark with a knife", "pat": "patting it",
           "head_in_hands": "with his head in his hands", "fish": "fishing", "sit_hurt": "sitting hurt",
           "fall": "falling", "hurry_off": "hurrying off", "idle": "standing"}
GAGS = {"speed_lines": "speed lines", "impact_frame": "a flash-inverted impact frame", "dust_cloud": "a dust cloud",
        "slowmo": "slow motion", "ping": "a sparkle where something small lands",
        "icons": "a row of {count} lightning-bolt icons popping up, the last one red",
        "brows_burn": "his eyebrows burning off into smoking tufts that float away",
        "sole_blast": "the boot sole blasting off and the toenail spinning through the air",
        "hat_hang": "a hat left hanging in mid-air", "pebble_fall": "a pebble falling off the cliff edge",
        "singe": "singed, smoking laundry", "sweat": "sweat drops flying", "stars": "dizzy stars",
        "smoke": "smoke", "fire": "his hair on fire", "splash": "a splash of water",
        "flinch_insert": "a flash of his pained face", "bolt_behind": "the bolt close behind him",
        "stick_edge": "his stick sweeping in from off-frame"}
PLACES = {"lake": "on a lakeshore", "tower": "by a fire lookout tower", "road": "on a mountain road",
          "cab": "inside his truck's cab", "station": "at a log ranger station", "backyard": "in a backyard"}
FOCI = {"face": "a close-up of {who}'s face", "foot": "an extreme close-up of {who}'s boot",
        "hands": "a close-up of {who}'s hands", "wheel": "an extreme close-up of the truck's front wheel at a cliff edge",
        "wall": "a close-up of a board of tally marks", "can": "the water can on the truck seat",
        "trout": "a close-up of the trout", "mug": "a close-up of the coffee mug"}


def shows(shot: Shot) -> str:
    """What one shot is for, in words a vision model can check: its framing, who does what, its gags."""
    frame = FOCI.get(shot.focus, "a {size} shot").format(who=shot.subject, size=shot.size)
    doing = "; ".join(f"{who} {ACTIONS.get(a, a)} ({e})" for who, (a, e) in shot.acts.items())
    extra = [GAGS[g].format(count=shot.count or 7) for g in shot.gags if g in GAGS and g not in ("slowmo", "smoke")
             and not (g == "icons" and "tally_wall" in shot.props)]
    hit = (" Lightning strikes." if shot.strike is not None and shot.acts[shot.subject][0] != "swing" else
           " The stick hits." if shot.strike is not None else "")
    return f"{frame}, {PLACES.get(shot.place, shot.place)}: {doing}.{hit}" + (f" With {', '.join(extra)}." if extra else "")


def vision(out: Path) -> dict:
    """The vision critic on a finished render (OUT/short.mp4 and its render.json): for every shot three frames
    against its storyboard, scored 1-10 by the vision model, the calls spaced through app.balance's "vision" pool.
    A per-call timeout and a thirteen-minute budget for the whole pass: a slow or resting provider leaves shots unjudged
    (logged, the round goes on) instead of holding it. Writes OUT/critic_log.json; -> {"shots": [...], "failed": [...]}."""
    from app import balance
    from app.clipper import ai
    from app.config import settings
    report = json.loads((out / "render.json").read_text(encoding="utf-8"))  # every shot with its storyboard
    strips = out / "critic"
    strips.mkdir(exist_ok=True)
    rows, member = [], ["vision"]
    deadline = time.time() + 780  # the whole pass, not one shot: 29 shots at the provider's current pace
    for n, sh in enumerate(report["shots"]):
        strip = strips / f"shot{n:02d}.jpg"
        start, end = sh["t"], sh["end"]
        if sh.get("gag_at") is not None and start <= sh["gag_at"] < end:  # one frame on the gag, one after it
            gag = sh["gag_at"]
            picks = [start + 0.12 * (gag - start), min(gag + 0.11, end - 0.05), gag + 0.65 * (end - gag)]  # in a bolt stroke, past the impact frame
        else:
            picks = [start + (end - start) * u for u in (0.2, 0.55, 0.9)]
        if "flinch_insert" in sh["gags"]:  # the shot ends on four frames of his face: judge them, not the boot
            picks[2] = end - 0.06
        if "impact_frame" in sh["gags"] and sh.get("gag_at") is not None:  # two frames long: land on it, not past it
            picks[1] = sh["gag_at"] + 0.02
        args = []
        for p in picks:
            args += ["-ss", f"{p:.3f}", "-i", str(out / "short.mp4")]
        subprocess.run(["ffmpeg", "-y", "-v", "error", *args, "-filter_complex",
                        "[0:v]scale=360:640[a];[1:v]scale=360:640[b];[2:v]scale=360:640[c];[a][b][c]hstack=3",
                        "-frames:v", "1", "-q:v", "3", str(strip)], check=True, stdin=subprocess.DEVNULL,
                       **background_subprocess_kwargs(low_priority=True))
        verdict: dict = {"skipped": "no vision model configured"} if not ai.can_see() else {}
        for _ in range(5):  # patient: a refusal or an empty reply backs the pool off before the next try
            if verdict.get("skipped"):
                break
            left = deadline - time.time()
            if left <= 0:
                verdict = {"error": "vision budget spent"}
                break
            wait = balance.wait(VISION_POOL, member)
            if 0 < wait <= 90 and wait < left:  # a short per-minute rest: wait it out, the pass has the budget
                time.sleep(wait + 0.5)
                continue
            if wait > 0:  # a long rest: leave this shot unjudged, the round goes on
                verdict = {"error": f"vision pool resting {wait:.0f}s"}
                break
            old = settings.clip_ai_timeout_sec
            settings.clip_ai_timeout_sec = min(old, max(5.0, left))  # a call never outlives the pass's budget
            try:
                got = ai.ask_json(_JUDGE.format(phrase=sh["phrase"], sees=sh["sees"], k=sh["k"] + 1, n=sh["of"],
                                                shows=sh["shows"]), files=[str(strip)])
            except ai.AIBusy as exc:
                balance.penalize(VISION_POOL, member[0], 429)
                verdict = {"error": str(exc)[:80]}
                continue
            finally:
                settings.clip_ai_timeout_sec = old
            if isinstance(got, dict) and isinstance(got.get("score"), (int, float)):
                balance.record(VISION_POOL, member[0])
                verdict = got
                break
            balance.penalize(VISION_POOL, member[0], 429)
            verdict = {"error": "no usable reply"}
        score = int(verdict.get("score") or 0)
        rows.append({"shot": n, "t": sh["t"], "line": sh["line"], "phrase": sh["phrase"], "shows": sh["shows"],
                     "score": score if score else None, "missing": verdict.get("missing"),
                     "judged": bool(score), "pass": score >= PASS, "strip": strip.name,
                     **({"why_unjudged": verdict.get("skipped") or verdict.get("error") or "no usable reply"}
                        if not score else {})})
    log = {"pass_mark": PASS, "shots": rows, "failed": [r["shot"] for r in rows if not r["pass"]]}
    (out / "critic_log.json").write_text(json.dumps(log, indent=1, ensure_ascii=False), encoding="utf-8")
    return log


# ------------------------------------------------------------------ render

def render(board: dict, out: Path, stills: list | None = None, estimate: bool = False, voice: str = "") -> dict:
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    clock = time.time()
    plan = _voice(board, out, estimate, voice)
    words = [{"text": w.text, "start": w.start, "end": w.end} for ws in plan["line_words"] for w in ws]
    beats = timeline(board, plan["spans"], plan["line_words"], plan["duration"])
    film = Film(board, beats, words, plan["duration"])
    surface = skia.Surface(W, H)
    c = surface.getCanvas()
    if stills:
        for t in stills:
            c.clear(skia.ColorWHITE)
            film.draw(c, t)
            surface.makeImageSnapshot().save(str(out / f"still_{t:.2f}.png"))
        return {"shots": _shots(film)}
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
    from .. import lightning_mix
    cap = [[w["text"], w["start"], w["end"]] for w in words]
    lightning_mix.burn(out / "scene.mp4", mix, lightning_mix.caption_ass(cap, _keys(board, plan), CAPTION_LINE),
                       out / "short.mp4")
    spoken = sum(ws[-1].end - ws[0].start for ws in plan["line_words"] if ws)
    report = {"frames": n, "seconds": round(n / FPS, 2), "draw_cpu_s": round(draw_cpu, 1),
              "draw_wall_s": round(draw_wall, 1), "cpu_s_per_video_s": round(draw_cpu / (n / FPS), 2),
              "total_wall_s": round(time.time() - clock, 1), "voice": plan["voice"], "aligned": plan["anchored"],
              "words_per_s": round(len(words) / spoken, 2), "music": plan["music"], "shots": _shots(film),
              "critic": critic(film, luma, diffs, faces, words)}
    (out / "render.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    return report


def _shots(film: Film) -> list:
    """Every shot with its storyboard, for the vision critic: its phrase, its own part, when its gag lands."""
    out = []
    for s in film.shots:
        mine = [x for x in film.shots if x.scene == s.scene and x.phrase == s.phrase]
        out.append({"t": round(s.start, 2), "end": round(s.end, 2), "line": s.scene, "phrase": s.phrase,
                    "sees": s.sees, "payoff": s.payoff, "k": mine.index(s), "of": len(mine),
                    "shows": s.shows or shows(s),
                    "gag_at": round(film._gag_time(s), 2) if s.gags or s.strike is not None else None,
                    "place": s.place, "subject": s.subject, "focus": s.focus, "size": s.size, "camera": s.camera,
                    "acts": {w: list(a) for w, a in s.acts.items()}, "gags": s.gags, "strike": s.strike})
    return out


def _voice(board: dict, out: Path, estimate: bool, voice: str = "") -> dict:
    """pipeline.voice_plan (the narration, its tight timeline, word times, the music arc), or for a design review the
    words spread by length at the narrator's pace."""
    from .. import audio, pipeline
    script = script_of(board)
    gaps = [GAP + (BEAT if len(ln["phrases"][-1]["phrase"].split()) <= 2 else 0.0)
            + (BEAT if any("slowmo" in sh["gags"] for sh in ln["phrases"][-1]["shots"]) else 0.0)
            for ln in board["lines"]]
    if not estimate:
        import os
        os.environ.setdefault("MOTION_CACHE", str(out / "cache"))
        return pipeline.voice_plan(script, "story3d", script["title"], "en", "funny", voice, pipeline._cache(), out,
                                   gap=gaps, tail=TAIL)
    lines = [s["say"] for s in script["scenes"]]
    durs = [len(line.split()) / 3.2 for line in lines]
    hold = frozenset(i for i, s in enumerate(script["scenes"]) if s.get("kind") == "reveal")
    spans = pipeline.timeline(durs, hold, gaps, TAIL)
    words = [audio.estimate(line.split(), v, d) for line, (_, v, _), d in zip(lines, spans, durs)]
    return {"line_words": words, "spans": spans, "duration": spans[-1][2], "voice": "estimate", "anchored": [],
            "music": {}}


def _keys(board: dict, plan: dict) -> set:
    """The start times of each line's key words (the storyboard's "keys", by text): red and larger in the captions."""
    out = set()
    for line, ws in zip(board["lines"], plan["line_words"]):
        wanted = {_norm(k) for k in line.get("keys", [])}
        out |= {w.start for w in ws if _norm(w.text) in wanted}
    return out


def _sound(film: Film, plan: dict, out: Path) -> Path:
    """The pipeline's mix (voice, the music arc, the twist's riser and hit, the foley) with a thunder crack on every
    strike, a whack on a blow, a whoosh on a sprint-off, a ping, the fire while a head burns, levelled to -14 LUFS."""
    import numpy as np

    from .. import audio, film3d, pipeline
    cache = Path(__import__("os").environ["MOTION_CACHE"])
    beats = [{"place": sets.SETS[b.place].place, "start": round(b.start * FPS), "end": round(b.end * FPS),
              "actors": [{"clips": [[a, (sh.start - b.start) / max(b.end - b.start, 0.01)]
                                    for sh in b.shots for w, (a, _) in sh.acts.items() if w == who and a in
                                    ("fall", "shock", "swing")]}
                         for who in b.order]} for b in film.beats]
    words = [w for ws in plan["line_words"] for w in ws]
    fol = audio.foley({"fps": FPS, "beats": beats}, [], words, plan["duration"], cache, plan["seed"])
    rng = np.random.default_rng(5)

    def lay(key, at, peak, length=3.0):
        clip = audio._foley_sound(key, cache)
        if clip is not None:
            clip = clip[:int(audio.RATE * length)]
            audio._lay(fol, clip * np.linspace(1, 0, len(clip))[:, None] ** 0.5, at, peak)

    thunders = [w.start for w in words if re.match(r"(lightning|struck|thunder|storm)", w.text.lower())]
    for sh in film.shots:
        for s, _ in film._strikes(sh):
            if all(abs(s - w) > 1.5 for w in thunders):
                lay("3113", s - 0.02, 0.45)
        if sh.strike is not None and sh.acts[sh.subject][0] == "swing":
            whack = audio._foley_sound(audio.FOLEY["actions"]["fall"], cache)  # the stick landing on the bear
            if whack is not None:
                takes = audio.hits(whack, 0.5)
                audio._lay(fol, takes[0] if takes else whack[:audio.RATE // 2], sh.strike, 0.3)
        if any(a == "sprint_off" for a, _ in sh.acts.values()):
            lay(audio.FOLEY["whoosh"][0], sh.start + ZIP, 0.3, 1.0)
        if "ping" in sh.gags:  # a bright little bell for something small landing
            tt = np.arange(int(audio.RATE * 0.5)) / audio.RATE
            bell = (np.sin(2 * np.pi * 2093 * tt) * np.exp(-tt * 9)).astype(np.float32)
            audio._lay(fol, np.stack([bell, bell], axis=1), film._gag_time(sh) + 0.9, 0.12)
        if "splash" in sh.gags:
            lay("1290", sh.start + 0.5, 0.25, 1.5)
    burning = [b for b in film.beats if any(a.burning for (i, _), a in film.cast.items() if i == b.i)]
    fire = audio._foley_sound("2857", cache) if burning else None
    for b in burning:
        if fire is not None:
            audio._lay(fol, audio._reverb(fire[:int(audio.RATE * (b.end - b.start))], 0.0, rng), b.start, 0.08)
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
    from .. import story
    if sys.argv[1] == "plan":
        lines = [x.strip() for x in Path(sys.argv[2]).read_text(encoding="utf-8").splitlines() if x.strip()]
        got = story.direct(lines, sys.argv[3], CATALOG)
        if got is None:
            raise SystemExit("the planner gave no usable plan")
        Path(sys.argv[4]).write_text(json.dumps(got, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(got["plan_report"], indent=1))
    elif sys.argv[1] == "board":
        got = story.storyboard(json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")), CATALOG)
        if got is None:
            raise SystemExit("the planner gave no usable storyboard")
        Path(sys.argv[3]).write_text(json.dumps(got, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({"review": got["review"], "substitutions": got["plan_report"]}, indent=1))
    elif sys.argv[1] == "critic":
        log = vision(Path(sys.argv[2]))
        print(json.dumps([(r["shot"], r["score"], r["phrase"][:30], r["missing"]) for r in log["shots"]], indent=0))
    else:
        board = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
        out = Path(sys.argv[3])
        stills = ([float(x) for x in sys.argv[sys.argv.index("--stills") + 1].split(",")]
                  if "--stills" in sys.argv else None)
        report = render(board, out, stills, "--estimate" in sys.argv)
        if not stills:
            frame_sheet(out / "short.mp4", out / "frame_sheet.jpg", report["seconds"])
        print(json.dumps({k: report[k] for k in report if k != "shots"}, indent=1))
