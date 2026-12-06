"""The lightning Short as a B2 (Colorful Hand-Drawn) Code Engine project (docs/saas/motion-stickman.md):

    python -m app.motion.stickman.lightning SOUND_DIR ART_DIR PROJECT_DIR

SOUND_DIR is app.motion.stickman.sound's output (audio/mix.wav, timing.json); ART_DIR holds the painted
backgrounds (bg_*.jpg) and the sprites app.motion.stickman.draw wrote. Writes PROJECT_DIR/project.json for the
skill's runtime (directing-stickman-videos, scripts/autopilot.mjs) with the media copied beside it. Every shot starts
on the word that motivates it and shows that line literally; pose changes are short cross-fades, never hard swaps.

The frame (1280-wide design plane): a sky band above the caption for the handwritten fact and the top of each bolt,
the caption slightly above centre (the owner's placement), and the ground below it where the stickmen act.
"""
from __future__ import annotations

import json
import math
import re
import shutil
import sys
from pathlib import Path

from . import draw

W, H = 1280, 1280 * 1920 / 1080
CAPTION_CENTER = 0.44  # the owner's caption band, slightly above centre (a user override of B2's bottom label)
CAPTION_CHARS = 24  # one 72-unit line of Noto Sans fits about this many characters in the safe width
SAFE_TOP, SAFE_BOTTOM = H * 0.08, H * (1 - 0.18)
SKY_BOTTOM = H * CAPTION_CENTER - 54 - 24  # the caption label is 108 units tall; 24 units clear on each side
GROUND_TOP = H * CAPTION_CENTER + 54 + 24
GROUND = 1840  # the feet line
FIG_W = 450  # a stickman sprite 450 x 750 units
FIG_H = FIG_W * 1000 / 600


def _norm(w: str) -> str:
    return re.sub(r"[^a-z0-9]", "", w.lower())


def head_top(w=FIG_W, top=None):
    """The y of a stickman's head top (sprite head centre 170/1000 down, radius 78)."""
    top = GROUND - w * 1000 / 600 if top is None else top
    return top + (170 - 78) * w / 600


class Scene:
    """One narrated line: its span and its words' times, so a shot can start on a spoken word."""

    def __init__(self, span, words):
        self.start, self.voice, self.end = span
        self.words = words
        self.say = " ".join(w[0] for w in words)

    def at(self, word: str, nth: int = 0) -> float:
        hits = [w[1] for w in self.words if _norm(w[0]) == _norm(word)]
        if len(hits) <= nth:
            raise ValueError(f"{word!r} is not said in this line")
        return hits[nth]


def captions(timing: dict) -> list[dict]:
    """One-line semantic captions: words grouped up to a phrase break (a comma or full stop) or CAPTION_CHARS."""
    out = []
    for words in timing["words"]:
        group = []
        for k, (text, start, end) in enumerate(words):
            group.append((text, start, end))
            line = " ".join(g[0] for g in group)
            nxt = words[k + 1][0] if k + 1 < len(words) else None
            if nxt is None or re.search(r"[,.;:?!…]$", text) or len(line + " " + nxt) > CAPTION_CHARS:
                out.append({"start": round(group[0][1], 3), "end": round(group[-1][2], 3), "text": line})
                group = []
    for a, b in zip(out, out[1:]):  # hold each cue until the next unless there is a real pause
        if 0 <= b["start"] - a["end"] < 0.4:
            a["end"] = b["start"]
    return out


def img(id_, path, x, y, w, *, h=None, role="actor", reason="", keys=None):
    layer = {"type": "image", "id": id_, "path": path, "x": round(x, 1), "y": round(y, 1), "w": round(w, 1)}
    if h:
        layer["h"] = round(h, 1)
    if keys:
        layer["keys"] = [{k: round(v, 3) for k, v in key.items()} for key in keys]
        layer["motion"] = {"role": role, "reason": reason}
    return layer


def figure(id_, sprite, cx, length, *, reason, w=FIG_W, top=None, keys=None):
    """A stickman on the ground line centred at ``cx``, breathing slightly (a 0.9 s rise and fall)."""
    h = w * 1000 / 600
    top = GROUND - h if top is None else top
    if keys is None:
        keys = [{"t": t * 0.9, "y": top - (6 if t % 2 else 0)} for t in range(int(length / 0.9) + 2)]
    return img(id_, f"art/{sprite}.png", cx - w / 2, top, w, h=h, reason=reason, keys=keys)


def swap(id_, sprite_a, sprite_b, cx, at, length, *, reason, w=FIG_W, top=None):
    """Pose A becoming pose B at shot time ``at`` through a 0.16 s cross-fade with a small jolt (no hard pop)."""
    h = w * 1000 / 600
    top = GROUND - h if top is None else top
    a = img(f"{id_}-a", f"art/{sprite_a}.png", cx - w / 2, top, w, h=h, reason=reason,
            keys=[{"t": 0, "alpha": 1, "y": top}, {"t": max(0.01, at - 0.08), "alpha": 1, "y": top},
                  {"t": at + 0.08, "alpha": 0, "y": top - 10}])
    b = img(f"{id_}-b", f"art/{sprite_b}.png", cx - w / 2, top, w, h=h, reason=reason,
            keys=[{"t": max(0.0, at - 0.08), "alpha": 0, "y": top}, {"t": at + 0.08, "alpha": 1, "y": top - 10},
                  {"t": max(at + 0.3, length), "alpha": 1, "y": top}])
    return [a, b]


def rod(id_, cx, length, reason, angles):
    """The fishing rod held in the fishing pose's right hand (its butt at the hand), the line hanging to the water."""
    w = 280
    hand_x, hand_y = draw.POSES["fish"]["rh"]
    top = GROUND - FIG_H
    x = cx - FIG_W / 2 + hand_x * FIG_W / 600 - 60 * w / 700
    y = top + hand_y * FIG_W / 600 - 840 * w / 700
    keys = [{"t": t, "angle": a} for t, a in zip((0, length / 2, length), angles)]
    return img(id_, "art/rod.png", x, max(y, GROUND_TOP + 4), w, role="prop", reason=reason, keys=keys)


def bg(name, drift, length):
    """The painted set: a square painting covering the tall frame, drifting a little sideways (a slow camera)."""
    x0 = (W - H) / 2
    return {"type": "image", "id": "bg", "path": f"art/{name}", "x": round(x0, 1), "y": 0, "w": round(H, 1),
            "h": round(H, 1), "keys": [{"t": 0, "x": round(x0 - drift / 2, 1)},
                                         {"t": round(length, 3), "x": round(x0 + drift / 2, 1)}]}


def heading(id_, text, at=0.0):
    return {"type": "text", "id": id_, "text": text, "x": 110, "y": 300, "size": 100,
            "keys": [{"t": round(at, 3), "alpha": 0, "y": 320}, {"t": round(at + 0.35, 3), "alpha": 1, "y": 300}]}


def bolt(id_, cx, bottom, at, sprite="bolt"):
    """A strike at shot time ``at``: it falls out of the sky band and down behind the caption to ``bottom``, grows
    in 0.2 s, holds and fades; two pieces, because the caption band between them stays clear of artwork."""
    sky_h = SKY_BOTTOM - SAFE_TOP - 20
    low_h = bottom - GROUND_TOP - 6
    keys = [{"t": max(0.0, at - 0.2), "alpha": 0}, {"t": at, "alpha": 1}, {"t": at + 0.45, "alpha": 1},
            {"t": at + 0.85, "alpha": 0}]
    return [img(f"{id_}-sky", f"art/{sprite}.png", cx - sky_h / 6 + 60, SAFE_TOP + 10, sky_h / 3, h=sky_h, role="prop",
                reason="the bolt comes down out of the storm", keys=keys),
            img(f"{id_}-low", f"art/{sprite}.png", cx - low_h / 6, GROUND_TOP + 6, low_h / 3, h=low_h, role="prop",
                reason="the bolt lands on its target", keys=keys)]


def _region(id_, role, layers, y0, y1, intent):
    return {"id": id_, "role": role, "layer_ids": layers,
            "region": {"x": math.ceil(W * 0.06), "y": math.ceil(y0), "w": math.floor(W * 0.82) - 1,
                       "h": math.floor(y1) - math.ceil(y0)},
            "intent": intent}


def shot(id_, start, end, layers, intent):
    back = f"{id_}-bg"
    for layer in layers:  # layer ids are unique across the whole project
        layer["id"] = f"{id_}-{layer['id']}"
    sky = [l["id"] for l in layers if l["id"] != back and l["y"] < SKY_BOTTOM]
    ground = [l["id"] for l in layers if l["id"] != back and l["y"] >= SKY_BOTTOM]
    regions = [_region(f"{id_}-ground", "actor", ground, GROUND_TOP, SAFE_BOTTOM,
                       "The stickmen and their props act out the line on the ground, below the caption band.")]
    if sky:
        regions.append(_region(f"{id_}-sky", "information", sky, SAFE_TOP, SKY_BOTTOM,
                               "The handwritten fact and the top of the bolt sit in the sky above the caption."))
    return {"id": id_, "start": round(start, 3), "end": round(end, 3), "layers": layers,
            "portrait": {"intent": intent, "background_ids": [back], "regions": regions}}


def plan(timing: dict) -> list[dict]:
    sc = [Scene(span, words) for span, words in zip(timing["spans"], timing["words"])]
    shots = []

    def add(id_, start, end, make, intent):
        shots.append({**shot(id_, start, end, make(end - start), intent), "_say": s.say})

    ht = head_top()
    s = sc[0]  # The ranger was fishing when lightning hit him, and set his hair on fire.
    cut = s.at("lightning")
    add("hook-fishing", s.start, cut, lambda L: [
        bg("bg_lake.jpg", 30, L),
        rod("rod", 470, L, "the fishing rod's tip bobs over the water", (0, -0.05, 0.02)),
        figure("roy", "roy_fish_neutral", 470, L, reason="the ranger fishing, calm, breathing")],
        "A wide calm moment: the ranger fishes on the bank while the storm gathers above.")
    hit, fire = s.at("hit") - cut, s.at("fire") - cut
    add("hook-strike", cut, s.end, lambda L: [
        bg("bg_lake.jpg", -30, L),
        *swap("roy", "roy_fish_shock", "roy_struck_shock_frizz", 640, hit, L,
              reason="the ranger jolts from fishing into the stiff struck pose as the bolt lands"),
        *bolt("strike", 640, ht, hit),
        img("flame", "art/flame.png", 590, max(ht - 90, GROUND_TOP + 4), 100, role="prop", reason="his hair catches fire on 'fire'",
            keys=[{"t": max(0.0, fire - 0.2), "alpha": 0, "w": 50}, {"t": fire, "alpha": 1, "w": 100},
                  {"t": fire + 0.4, "alpha": 1, "w": 112}, {"t": max(fire + 0.6, L), "alpha": 1, "w": 100}])],
        "Closer on the ranger as the bolt hits him and his hair catches fire.")

    s = sc[1]  # It was the seventh time for Roy Sullivan, and he survived every one.
    cut = s.at("survived")
    add("seventh", s.start, cut, lambda L: [
        bg("bg_lake.jpg", 20, L),
        heading("count", "STRIKE No. 7", 0.15),
        img("smoke", "art/smoke.png", 570, ht - 60, 140, role="prop", reason="smoke rises off his singed hat",
            keys=[{"t": 0, "y": ht - 60, "alpha": 0.9}, {"t": L, "y": GROUND_TOP + 10, "alpha": 0.2}]),
        figure("roy", "roy_stand_dazed_singed", 640, L, reason="Roy stands dazed and singed after the strike")],
        "Roy stands singed and dazed while the count of strikes is written above him.")
    add("survived", cut, s.end, lambda L: [
        bg("bg_lake.jpg", -20, L),
        heading("alive", "STILL ALIVE", 0.1),
        figure("roy", "roy_shrug_smug", 640, L, reason="Roy shrugs, smug: he survived every one")],
        "Roy shrugs with a smug little smile: he survived every strike.")

    s = sc[2]  # The first time, in nineteen forty-two, it blew the nail off his big toe.
    cut = s.at("nail")
    hit = s.at("forty-two") - s.start
    small = 260
    add("tower-1942", s.start, cut, lambda L: [
        bg("bg_tower.jpg", 30, L),
        heading("year", "1942", 0.1),
        *swap("roy", "roy_walk_neutral", "roy_struck_shock", 820, hit, L,
              reason="young Roy at the lookout tower jolts as the bolt hits him", w=small),
        *bolt("strike", 820, head_top(small), hit, sprite="bolt2")],
        "The 1942 lookout tower in the storm; the bolt finds Roy at its foot.")
    add("toe", cut, s.end, lambda L: [
        bg("paper.png", 0, L),
        heading("toe-note", "BIG TOE: NAIL GONE", 0.2),
        img("foot", "art/foot_bare.png", 300, 1090, 600, h=771, role="actor",
            reason="his bare foot flinches, the big toe now bare",
            keys=[{"t": 0, "angle": 0}, {"t": 0.25, "angle": 0.05}, {"t": L, "angle": 0.0}]),
        img("nail", "art/toenail.png", 470, 1290, 80, role="prop", reason="the toenail flies off the big toe",
            keys=[{"t": 0, "x": 470, "y": 1290, "angle": 0}, {"t": min(1.2, L * 0.6), "x": 900, "y": 1160, "angle": 6},
                  {"t": L, "x": 980, "y": 1700, "angle": 9}])],
        "A person-free close-up: the big toe's nail pops off and tumbles away.")

    s = sc[3]  # Then it burned off his eyebrows while he drove his truck through the mountains.
    cut = s.at("eyebrows")
    # Roy sits behind the truck; his head shows through its open side window (window centre: 54.8% across, 30% down).
    add("driving", s.start, cut, lambda L: [
        bg("bg_road.jpg", 40, L),
        figure("roy", "roy_sit_drive_neutral", 0, L, reason="Roy drives, seen through the open side window", w=230,
               keys=[{"t": 0, "x": 90 + 700 * 0.548 - 115, "y": 1400 + 700 / 1100 * 187 - 65},
                     {"t": L, "x": 330 + 700 * 0.548 - 115, "y": 1400 + 700 / 1100 * 187 - 65}]),
        img("truck", "art/truck.png", 90, 1400, 700, role="prop", reason="his pickup drives along the mountain road",
            keys=[{"t": 0, "x": 90}, {"t": L, "x": 330}])],
        "Roy's old pickup rolls along the mountain road under the storm.")
    hit = 0.35
    tx, tw = 170, 880
    wx, wy = tx + tw * 0.548, 1360 + tw / 1100 * 187
    add("eyebrows", cut, s.end, lambda L: [
        bg("bg_road.jpg", -30, L),
        heading("brows", "EYEBROWS: GONE", 0.4),
        *swap("roy", "roy_sit_drive_neutral", "roy_sit_drive_dazed", wx, hit + 0.15, L, w=260,
              top=wy - 170 * 260 / 600, reason="Roy in the cab goes from calm to dazed, his eyebrows burnt away"),
        img("truck", "art/truck.png", tx, 1360, tw, role="prop", reason="the truck rocks as the strike hits it",
            keys=[{"t": 0, "angle": 0}, {"t": hit + 0.2, "angle": 0.03}, {"t": hit + 0.5, "angle": -0.02},
                  {"t": L, "angle": 0}]),
        *bolt("strike", wx, wy - 60, hit),
        img("smoke", "art/smoke.png", wx - 70, wy - 40, 140, role="prop", reason="smoke drifts out of the cab window",
            keys=[{"t": hit + 0.3, "alpha": 0, "y": wy - 40}, {"t": max(hit + 0.6, L), "alpha": 0.8, "y": wy - 130}])],
        "Closer on the truck: the bolt hits the cab and Roy's eyebrows are gone.")

    s = sc[4]  # So he kept a can of water in his truck, in case his hair caught fire.
    cut = s.at("hair")
    can_at = s.at("can") - s.start
    add("can", s.start, cut, lambda L: [
        bg("bg_road.jpg", 20, L),
        img("truck", "art/truck.png", 480, 1480, 640, role="prop", reason="the pickup parked at the roadside",
            keys=[{"t": 0, "y": 1480}, {"t": L, "y": 1484}]),
        figure("roy", "roy_point_smug", 310, L, reason="Roy points proudly at his solution"),
        img("can", "art/can.png", 620, 1500, 130, role="prop", reason="the water can appears in the truck bed on 'can'",
            keys=[{"t": max(0.0, can_at - 0.25), "alpha": 0, "y": 1430}, {"t": can_at, "alpha": 1, "y": 1500},
                  {"t": max(can_at + 0.3, L), "alpha": 1, "y": 1500}])],
        "Roy proudly points to the can of water he keeps in the truck.")
    add("douse", cut, s.end, lambda L: [
        bg("bg_road.jpg", -20, L),
        heading("case", "JUST IN CASE", 0.1),
        img("flame", "art/flame.png", 595, max(ht - 90, GROUND_TOP + 4), 90, role="prop", reason="the flame on his hair goes out",
            keys=[{"t": 0, "alpha": 1, "w": 90}, {"t": 0.9, "alpha": 0, "w": 50}]),
        figure("roy", "roy_pour_annoyed", 640, L, reason="Roy tips the can over his own burning head"),
        img("can", "art/can.png", 730, ht + 40, 110, role="prop", reason="the can tips over his head",
            keys=[{"t": 0, "angle": 0}, {"t": 0.4, "angle": 2.2}, {"t": L, "angle": 2.3}]),
        img("water", "art/splash.png", 560, ht - 60, 160, role="prop", reason="water pours down over his head",
            keys=[{"t": 0.3, "alpha": 0, "y": ht - 60}, {"t": 0.6, "alpha": 1, "y": ht - 20},
                  {"t": max(0.9, L), "alpha": 0.6, "y": ht + 120}])],
        "Roy pours the water over his own head, annoyed, putting the flame out.")

    s = sc[5]  # Eventually, coworkers refused to stand near him, and even his wife got struck hanging laundry.
    cut = s.at("wife")
    add("coworkers", s.start, cut, lambda L: [
        bg("bg_station.jpg", 20, L),
        figure("left", "cowork_lean_away_worried", 0, L, reason="a coworker edges away from him", w=380,
               keys=[{"t": 0, "x": 300}, {"t": L, "x": 85}]),
        figure("right", "cowork2_lean_away_shock", 0, L, reason="another coworker backs off the other way", w=380,
               keys=[{"t": 0, "x": 560}, {"t": L, "x": 740}]),
        figure("roy", "roy_stand_worried", 640, L, reason="Roy stands alone in front of the ranger station")],
        "At the ranger station his coworkers edge away from Roy on both sides.")
    hit = s.at("struck") - cut
    add("wife", cut, s.end, lambda L: [
        bg("bg_yard.jpg", -20, L),
        img("laundry", "art/laundry.png", 110, 1300, 700, role="prop", reason="laundry swings on the line",
            keys=[{"t": 0, "angle": 0}, {"t": hit + 0.2, "angle": 0.04}, {"t": max(hit + 0.5, L), "angle": -0.02}]),
        *swap("wife", "wife_hang_neutral", "wife_struck_shock", 830, hit, L,
              reason="his wife hanging laundry jolts as the bolt strikes her"),
        *bolt("strike", 830, ht, hit)],
        "In the yard his wife hangs laundry; a bolt strikes her too.")

    s = sc[6]  # Roy put out his hair, kept fishing... then a bear tried to steal his trout.
    cut = s.at("bear")
    add("fishing-again", s.start, cut, lambda L: [
        bg("bg_lake.jpg", 30, L),
        img("smoke", "art/smoke.png", 330, ht - 50, 120, role="prop", reason="the last smoke leaves his put-out hair",
            keys=[{"t": 0, "alpha": 0.9, "y": ht - 50}, {"t": L, "alpha": 0, "y": GROUND_TOP + 10}]),
        rod("rod", 380, L, "his rod bends with a trout on the line", (0, -0.03, -0.06)),
        img("trout", "art/trout.png", 760, 1560, 220, role="prop", reason="the trout wriggles on the line",
            keys=[{"t": 0, "angle": 0.2}, {"t": L / 2, "angle": -0.2}, {"t": L, "angle": 0.15}]),
        figure("roy", "roy_fish_smug", 380, L, reason="Roy keeps fishing, unbothered")],
        "Back at the lake Roy keeps fishing as if nothing happened; a trout bites.")
    grab = s.at("steal") - cut
    add("bear", cut, s.end, lambda L: [
        bg("bg_lake.jpg", -30, L),
        figure("roy", "roy_fish_shock", 302, L, reason="Roy turns, shocked, as a bear comes for his catch"),
        img("trout", "art/trout.png", 640, 1500, 200, role="prop", reason="the trout dangling where the bear grabs",
            keys=[{"t": 0, "angle": 0.2}, {"t": L, "angle": -0.2}]),
        img("bear-walk", "art/bear_walk.png", 640, 1430, 480, h=427, role="actor",
            reason="a bear walks in towards the trout",
            keys=[{"t": 0, "x": 640, "alpha": 0}, {"t": 0.3, "x": 625, "alpha": 1},
                  {"t": max(0.4, grab - 0.08), "x": 590, "alpha": 1}, {"t": grab + 0.08, "x": 590, "alpha": 0}]),
        img("bear-stand", "art/bear_stand.png", 590, 1420, 480, h=427, role="actor",
            reason="the bear rears up and grabs the trout",
            keys=[{"t": max(0.0, grab - 0.08), "alpha": 0}, {"t": grab + 0.08, "alpha": 1},
                  {"t": max(grab + 0.3, L), "alpha": 1}])],
        "A bear walks up to the fishing spot and rears up to grab Roy's trout.")

    s = sc[7]  # So the man lightning couldn't kill hit the bear with a stick.
    hit = s.at("hit") - s.start
    add("stick", s.start, s.end, lambda L: [
        bg("bg_lake.jpg", 20, L),
        heading("score", "STRIKES 7, BEARS 0", 0.2),
        figure("roy", "roy_swing_smug", 330, L, reason="Roy swings a stick at the bear"),
        img("stick", "art/stick.png", 420, 1400, 340, role="prop", reason="the stick swings down on 'hit'",
            keys=[{"t": 0, "angle": -0.8}, {"t": max(0.1, hit - 0.1), "angle": -0.9}, {"t": hit + 0.15, "angle": 0.3},
                  {"t": max(hit + 0.3, L), "angle": 0.25}]),
        img("bear-stand", "art/bear_stand.png", 640, 1420, 480, h=427, role="actor", reason="the bear holds its ground",
            keys=[{"t": 0, "alpha": 1}, {"t": hit + 0.05, "alpha": 1}, {"t": hit + 0.2, "alpha": 0}]),
        img("bear-run", "art/bear_run.png", 600, 1430, 480, h=427, role="actor", reason="hit, the bear runs away",
            keys=[{"t": hit + 0.05, "alpha": 0, "x": 600}, {"t": hit + 0.2, "alpha": 1, "x": 610},
                  {"t": max(hit + 0.4, L), "alpha": 1, "x": 640}])],
        "Roy swings his stick and the bear runs off: the punchline.")
    for a, b in zip(shots, shots[1:]):  # shots butt-join: no gap, no overlap
        b["start"] = a["end"]
    shots[0]["start"] = 0.0
    shots[-1]["end"] = round(timing["duration"], 3)
    for x in shots:  # the runtime wants strictly increasing key times inside the shot
        length = math.floor((x["end"] - x["start"]) * 1000) / 1000  # never past the shot by rounding
        for layer in x["layers"]:
            if "keys" in layer:
                keys = []
                for k in sorted(layer["keys"], key=lambda k: k["t"]):
                    k = {**k, "t": round(min(max(k["t"], 0.0), length), 3)}
                    if not keys or k["t"] > keys[-1]["t"]:
                        keys.append(k)
                # a fade from or to nothing is a visibility window: the runtime checks visible layers for ink
                if keys[0].get("alpha") == 0 and keys[0]["t"] > 0:
                    layer["from"], keys[0]["alpha"] = keys[0]["t"], 0.05
                if keys[-1].get("alpha") == 0:
                    layer["to"], keys[-1]["alpha"] = keys[-1]["t"], 0.05
                layer["keys"] = keys
    return shots


def project(sound: Path, art: Path, out: Path) -> dict:
    timing = json.loads((sound / "timing.json").read_text(encoding="utf-8"))
    (out / "art").mkdir(parents=True, exist_ok=True)
    for f in art.iterdir():
        if f.suffix in (".png", ".jpg"):
            shutil.copy2(f, out / "art" / f.name)
    shutil.copy2(sound / timing["mix"], out / "mix.wav")
    shots = plan(timing)
    # what the critic judges each shot against (app.motion.stickman.review); the runtime takes no extra fields
    (out / "shots.json").write_text(json.dumps([{"id": x["id"], "start": x["start"], "end": x["end"],
                                                  "say": x.pop("_say"), "intent": x["portrait"]["intent"]}
                                                 for x in shots], indent=1), encoding="utf-8")
    p = {"version": 1, "style": "B2", "width": 1080, "height": 1920, "fps": 30,
         "voice": {"path": "mix.wav", "lead": 0, "tail": 0, "contains_sfx": True},
         "portrait": {"safe_area": {"left": 0.06, "right": 0.12, "top": 0.08, "bottom": 0.18},
                      "caption_center": CAPTION_CENTER},
         "captions": captions(timing), "shots": shots,
         "reference_review": {"author_id": "doomscroller-agent", "capability": {
             "mode": "limited", "environment": "OpenCode agent; CPU render on GitHub Actions",
             "limitations": ["no independent human reviewer: the critic is automatic (app/motion/critic.py)",
                             "backgrounds painted by FLUX.1 schnell, not hand-authored"]}},
         "metadata": {"working_note": "Narration Orpheus 'dan' (Colab T4); music arc and foley premixed by "
                                      "app.motion.stickman.sound; captions slightly above centre by the owner's "
                                      "request (patched placement, docs/saas/motion-stickman.md)."}}
    (out / "project.json").write_text(json.dumps(p, indent=1), encoding="utf-8")
    return p


if __name__ == "__main__":
    got = project(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
    print(len(got["shots"]), "shots,", len(got["captions"]), "captions")
