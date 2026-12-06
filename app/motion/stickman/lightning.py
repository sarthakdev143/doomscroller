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
FIG_W = 460  # a stickman sprite 460 x 767 units: as big as the ground below the caption band allows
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


def hand(pose, cx, w=FIG_W, side="rh"):
    """Where a stickman's hand is in the frame, from its drawn pose (sprite 600 x 1000 units)."""
    x, y = draw.POSES[pose][side]
    return cx - w / 2 + x * w / 600, GROUND - w * 1000 / 600 + y * w / 600


def held(id_, sprite, src_w, w, grip, at_hand, angles, *, reason, h=None):
    """A prop held by its grip point (source pixels) in a hand, turning through ``angles`` [(t, radians)]: the runtime
    turns a layer about its top-left corner, so each key moves the layer to keep the grip in the hand."""
    s = w / src_w
    keys = []
    for t, a in angles:
        gx, gy = grip[0] * s, grip[1] * s
        rx, ry = gx * math.cos(a) - gy * math.sin(a), gx * math.sin(a) + gy * math.cos(a)
        keys.append({"t": t, "x": at_hand[0] - rx, "y": at_hand[1] - ry, "angle": a})
    return img(id_, f"art/{sprite}.png", keys[0]["x"], keys[0]["y"], w, h=h, role="prop", reason=reason, keys=keys)


def rod(id_, cx, length, reason, angles, pose="fish"):
    """The fishing rod held by its butt in the right hand, the line hanging from its tip."""
    return held(id_, "rod", 700, 340, (40, 400), hand(pose, cx),
                [(0, angles[0]), (length / 2, angles[1]), (length, angles[2])], reason=reason)


def line_end(cx, angle=0.0, pose="fish"):
    """Where the rod's line ends (its source point 690, 520), for the hooked trout."""
    hx, hy = hand(pose, cx)
    s = 340 / 700
    gx, gy = (690 - 40) * s, (520 - 400) * s
    return hx + gx * math.cos(angle) - gy * math.sin(angle), hy + gx * math.sin(angle) + gy * math.cos(angle)


def bg(name, length, zoom=1.0, fx=0.5, fy=0.5, drift=30.0):
    """The painted set: a square painting covering the tall frame at ``zoom``, centred on (fx, fy) of the painting
    (a different framing of the same place reads as a new shot), drifting a little sideways (a slow camera)."""
    w = H * zoom
    x0 = min(0.0, max(W - w, W / 2 - w * fx))
    y0 = min(0.0, max(H - w, H / 2 - w * fy))
    a, b = min(0.0, max(W - w, x0 - drift / 2)), min(0.0, max(W - w, x0 + drift / 2))
    return {"type": "image", "id": "bg", "path": f"art/{name}", "x": round(a, 1), "y": round(y0, 1), "w": round(w, 1),
            "h": round(w, 1), "keys": [{"t": 0, "x": round(a, 1)}, {"t": round(length, 3), "x": round(b, 1)}]}


def spark(id_, x, y, at):
    """The flash where a bolt lands: a yellow burst that pops up and fades with the strike."""
    sizes = [(max(0.0, at - 0.1), 0, 120), (at + 0.05, 1, 180), (at + 0.5, 0.8, 160), (at + 0.9, 0, 140)]
    return img(id_, "art/spark.png", x - 60, y - 60, 120, role="prop", reason="the strike lands right here",
               keys=[{"t": t, "alpha": al, "w": w, "x": x - w / 2,
                      "y": min(max(y - w / 2, GROUND_TOP + 4), SAFE_BOTTOM - w - 4)}
                     for t, al, w in sizes])


def heading(id_, text, at=0.0, x=110):
    return {"type": "text", "id": id_, "text": text, "x": x, "y": 300, "size": 100,
            "keys": [{"t": round(at, 3), "alpha": 0, "y": 320}, {"t": round(at + 0.35, 3), "alpha": 1, "y": 300}]}


def bolt(id_, cx, bottom, at, sprite="bolt"):
    """A strike at shot time ``at``: it falls out of the sky band and down behind the caption to ``bottom``, grows
    in 0.2 s, holds and fades; two pieces, because the caption band between them stays clear of artwork."""
    sky_h = SKY_BOTTOM - SAFE_TOP - 20
    low_h = bottom - GROUND_TOP - 6
    keys = [{"t": max(0.0, at - 0.2), "alpha": 0}, {"t": at, "alpha": 1}, {"t": at + 0.45, "alpha": 1},
            {"t": at + 0.85, "alpha": 0}]
    sky_x = max(W * 0.06 + 4, min(cx - sky_h / 6 + 60, W * 0.88 - sky_h / 3 - 4))  # inside the safe width
    return [img(f"{id_}-sky", f"art/{sprite}.png", sky_x, SAFE_TOP + 10, sky_h / 3, h=sky_h, role="prop",
                reason="the bolt comes down out of the storm", keys=keys),
            img(f"{id_}-low", f"art/{sprite}.png", max(W * 0.06 + 4, min(cx - low_h / 6, W * 0.88 - low_h / 3 - 4)),
                GROUND_TOP + 6, low_h / 3, h=low_h, role="prop",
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

    def add(id_, start, end, make, intent, key=None):  # key: when the shot's main event happens (shot time)
        shots.append({**shot(id_, start, end, make(end - start), intent), "_say": s.say, "_key": key})

    ht = head_top()
    s = sc[0]  # The ranger was fishing when lightning hit him, and set his hair on fire.
    cut = s.at("when")
    add("hook-fishing", s.start, cut, lambda L: [
        bg("bg_lake.jpg", L, 1.0, 0.5, 0.5),
        rod("rod", 470, L, "the fishing rod's tip bobs over the water", (0, -0.05, 0.02)),
        figure("roy", "roy_fish_neutral", 470, L, reason="the ranger fishing, calm, breathing")],
        "A wide calm moment: the ranger fishes on the bank while the storm gathers above.")
    hit, fire = s.at("hit") - cut, s.at("fire") - cut
    add("hook-strike", cut, s.end, lambda L: [
        bg("bg_lake.jpg", L, 1.35, 0.42, 0.62, -30),
        held("rod", "rod", 700, 340, (40, 400), hand("fish", 640, 380),
             [(0, 0.0), (max(0.01, hit), 0.0), (hit + 0.5, 0.5), (max(hit + 0.6, L), 0.55)],
             reason="the rod drops from his hands as the bolt hits"),
        *swap("roy", "roy_fish_shock", "roy_struck_shock_frizz", 640, hit, L, w=380,
              reason="the ranger jolts from fishing into the stiff struck pose as the bolt lands"),
        *bolt("strike", 640, head_top(380), hit),
        spark("hit", 640, head_top(380) + 20, hit),
        img("hat", "art/hat.png", 575, head_top(380) - 10, 130, role="prop", reason="the strike knocks his hat off",
            keys=[{"t": 0, "y": head_top(380) - 10, "x": 575, "angle": 0},
                  {"t": max(0.01, hit), "y": head_top(380) - 10, "x": 575, "angle": 0},
                  {"t": hit + 0.6, "y": GROUND_TOP + 10, "x": 760, "angle": 0.8},
                  {"t": max(hit + 1.4, L), "y": GROUND - 120, "x": 820, "angle": 1.6}]),
        img("flame", "art/flame.png", 590, max(head_top(380) - 90, GROUND_TOP + 4), 100, role="prop",
            reason="his hair catches fire on 'fire'",
            keys=[{"t": max(0.0, fire - 0.2), "alpha": 0, "w": 50}, {"t": fire, "alpha": 1, "w": 100},
                  {"t": fire + 0.4, "alpha": 1, "w": 112}, {"t": max(fire + 0.6, L), "alpha": 1, "w": 100}])],
        "Closer on the ranger as the bolt hits him and his hair catches fire.", key=hit)

    s = sc[1]  # It was the seventh time for Roy Sullivan, and he survived every one.
    cut = s.at("survived")
    add("seventh", s.start, cut, lambda L: [
        bg("bg_lake.jpg", L, 1.2, 0.62, 0.55, 20),
        heading("count", "STRIKE No. 7", 0.15, x=430),
        img("smoke", "art/smoke_dark.png", 590, ht - 20, 260, role="prop", reason="dark smoke rises off his singed hat",
            keys=[{"t": 0, "y": ht - 20, "alpha": 1}, {"t": L, "y": GROUND_TOP + 6, "alpha": 0.6}]),
        figure("roy", "roy_stand_dazed_singed", 700, L, reason="Roy stands dazed and singed after the strike")],
        "Roy stands singed and dazed, smoke rising off his hat, while the count of strikes is written above him.")
    add("survived", cut, s.end, lambda L: [
        bg("bg_lake.jpg", L, 1.5, 0.33, 0.6, -20),
        heading("alive", "STILL ALIVE", 0.1),
        *swap("roy", "roy_stand_smug", "roy_shrug_smug", 520, 0.5, L,
              reason="Roy, smug, throws up a shrug: he survived every one")],
        "Roy, with a smug little smile, throws up a shrug: he survived every strike.", key=0.5)

    s = sc[2]  # The first time, in nineteen forty-two, it blew the nail off his big toe.
    cut = s.at("nail")
    hit = s.at("forty-two") - s.start
    small = 300
    add("tower-1942", s.start, cut, lambda L: [
        bg("bg_tower.jpg", L, 1.0, 0.5, 0.5),
        heading("year", "1942", 0.1),
        *swap("roy", "roy_walk_neutral", "roy_struck_shock", 860, hit, L,
              reason="young Roy beside the lookout tower jolts as the bolt hits him", w=small),
        *bolt("strike", 900, GROUND - 10, hit, sprite="bolt2"),
        spark("hit", 890, GROUND - 30, hit)],
        "The 1942 lookout tower in the storm; the bolt finds Roy standing beside it.", key=hit)
    add("toe", cut, s.end, lambda L: [
        bg("paper.png", L, 1.0, 0.5, 0.5, 0),
        heading("toe-note", "BIG TOE: NAIL GONE", 0.6),
        img("foot", "art/foot_bare.png", 330, 1100, 760 * 400 / 720, h=760, role="actor",
            reason="his bare foot flinches, the big toe now bare",
            keys=[{"t": 0, "y": 1100}, {"t": 0.2, "y": 1092}, {"t": 0.5, "y": 1100}, {"t": L, "y": 1100}]),
        img("nail", "art/toenail.png", 375, 1190, 100, role="prop", reason="the toenail pops off the big toe and flies",
            keys=[{"t": 0, "x": 375, "y": 1190, "angle": 0}, {"t": 0.15, "x": 375, "y": 1190, "angle": 0},
                  {"t": min(1.2, L * 0.6), "x": 820, "y": 1200, "angle": 6}, {"t": L, "x": 960, "y": 1700, "angle": 9}])],
        "A person-free close-up: a big bare foot whose big-toe nail pops off and tumbles away.", key=0.2)

    s = sc[3]  # Then it burned off his eyebrows while he drove his truck through the mountains.
    cut = s.at("eyebrows")

    def coming(t_w, cx):  # the front-view truck and the driver's head behind its windshield, at truck width t_w
        th = t_w * 760 / 900
        tx, ty = cx - t_w / 2, GROUND - th + 20
        head_w = t_w * 0.36
        return (tx, ty, t_w), (tx + t_w * 0.5 - head_w / 2, ty + t_w * 0.02, head_w)
    (t0, h0), (t1, h1) = coming(420, 600), coming(620, 640)
    add("driving", s.start, cut, lambda L: [
        bg("bg_road.jpg", L, 1.0, 0.5, 0.5, 20),
        img("driver", "art/roy_head_brows.png", h0[0], h0[1], h0[2], role="actor",
            reason="Roy at the wheel, seen through the windshield as the truck comes closer",
            keys=[{"t": 0, "x": h0[0], "y": h0[1], "w": h0[2]}, {"t": L, "x": h1[0], "y": h1[1], "w": h1[2]}]),
        img("truck", "art/truck_front.png", t0[0], t0[1], t0[2], role="prop",
            reason="his pickup drives down the mountain road towards us",
            keys=[{"t": 0, "x": t0[0], "y": t0[1], "w": t0[2]}, {"t": L, "x": t1[0], "y": t1[1], "w": t1[2]}])],
        "Roy's old pickup comes down the mountain road towards us, Roy at the wheel behind the windshield.")
    hit = 0.3
    fw = 520  # his face inside the windshield of the cab frame below
    fx, fy = 640 - fw / 2, 1150
    cw = 850
    cy = GROUND_TOP + 3
    add("eyebrows", cut, s.end, lambda L: [
        bg("bg_road.jpg", L, 1.45, 0.5, 0.72, -20),
        heading("brows", "EYEBROWS: GONE", 0.5),
        img("head-a", "art/roy_head_brows.png", fx, fy, fw, role="actor", reason="Roy's face close up, eyebrows on",
            keys=[{"t": 0, "alpha": 1, "y": fy}, {"t": hit + 0.05, "alpha": 1, "y": fy},
                  {"t": hit + 0.21, "alpha": 0, "y": fy - 8}]),
        img("head-b", "art/roy_head_nobrows.png", fx, fy, fw, role="actor",
            reason="after the strike: shocked and sooty, his eyebrows burnt clean off",
            keys=[{"t": hit + 0.05, "alpha": 0, "y": fy - 8}, {"t": hit + 0.21, "alpha": 1, "y": fy - 8},
                  {"t": max(hit + 0.5, L), "alpha": 1, "y": fy}]),
        img("cab", "art/cab_frame.png", 640 - cw / 2, cy, cw, role="prop",
            reason="his truck's windshield and wheel framing his face, jolted by the strike",
            keys=[{"t": 0, "y": cy}, {"t": hit + 0.15, "y": cy + 6}, {"t": max(hit + 0.5, L), "y": cy}]),
        *bolt("strike", 640, fy + 60, hit),
        spark("hit", 640, fy + 110, hit),
        img("smoke", "art/smoke_dark.png", 520, fy + 150, 240, role="prop", reason="smoke drifts up off his brow",
            keys=[{"t": hit + 0.2, "alpha": 0, "y": fy + 150}, {"t": max(hit + 0.6, L), "alpha": 0.85, "y": fy + 40}])],
        "Close on Roy's face: the bolt strikes and his eyebrows are burnt clean off.", key=hit)

    s = sc[4]  # So he kept a can of water in his truck, in case his hair caught fire.
    cut = s.at("hair")
    can_at = s.at("can") - s.start
    px, py = hand("point", 330)
    add("can", s.start, cut, lambda L: [
        bg("bg_road.jpg", L, 1.15, 0.72, 0.62, 20),
        img("truck", "art/truck.png", 460, 1490, 660, role="prop", reason="the pickup parked at the roadside",
            keys=[{"t": 0, "y": 1490}, {"t": L, "y": 1494}]),
        figure("roy", "roy_point_smug", 330, L, reason="Roy holds up his solution, proud"),
        img("can", "art/can.png", 560, 1560, 110, role="prop",
            reason="on 'can' he lifts the water can out of the truck bed into his hand",
            keys=[{"t": 0, "x": 560, "y": 1560}, {"t": max(0.1, can_at - 0.3), "x": 560, "y": 1560},
                  {"t": can_at + 0.3, "x": px - 55, "y": py - 4}, {"t": max(can_at + 0.5, L), "x": px - 55,
                                                                    "y": py - 8}])],
        "Roy lifts the can of water he keeps in the truck bed and holds it up, proud.", key=can_at)
    hx2, hy2 = hand("pour", 640, 400)
    ht2 = head_top(400)
    add("douse", cut, s.end, lambda L: [
        bg("bg_road.jpg", L, 1.45, 0.62, 0.72, -20),
        heading("case", "JUST IN CASE", 0.1),
        img("flame", "art/flame.png", 595, max(ht2 - 90, GROUND_TOP + 4), 90, role="prop",
            reason="the flame on his hair goes out under the water",
            keys=[{"t": 0, "alpha": 1, "w": 100}, {"t": 0.9, "alpha": 0, "w": 50}]),
        figure("roy", "roy_pour_annoyed", 640, L, reason="Roy tips the can over his own burning head", w=400),
        held("can", "can", 240, 90, (200, 280), (hx2, hy2), [(0, 0), (0.45, 1.1), (L, 1.15)],
             reason="the can, in his raised hands, tips over his head"),
        img("water", "art/splash.png", hx2 - 170, ht2 - 10, 220, role="prop", reason="water pours down over his head",
            keys=[{"t": 0.35, "alpha": 0, "y": ht2 - 10}, {"t": 0.6, "alpha": 1, "y": ht2 + 20},
                  {"t": max(0.9, L), "alpha": 0.7, "y": ht2 + 180}])],
        "Roy pours the water from the can over his own head, annoyed, putting the flame out.")

    s = sc[5]  # Eventually, coworkers refused to stand near him, and even his wife got struck hanging laundry.
    cut = s.at("wife")
    add("coworkers", s.start, cut, lambda L: [
        bg("bg_station.jpg", L, 1.0, 0.5, 0.5, 20),
        figure("left", "cowork_lean_away_worried", 0, L, reason="a coworker edges away from him", w=380,
               keys=[{"t": 0, "x": 300}, {"t": L, "x": 85}]),
        figure("right", "cowork2_lean_away_shock", 0, L, reason="another coworker backs off the other way", w=380,
               keys=[{"t": 0, "x": 560}, {"t": L, "x": 740}]),
        figure("roy", "roy_stand_worried", 640, L, reason="Roy stands alone in front of the ranger station")],
        "At the ranger station his coworkers edge away from Roy on both sides.")
    hit = s.at("struck") - cut
    wx = 600
    lh = hand("hang", wx, 400, side="lh")
    add("wife", cut, s.end, lambda L: [
        bg("bg_yard.jpg", L, 1.15, 0.5, 0.62, -20),
        img("laundry", "art/laundry.png", 160, lh[1] - 30 * 640 / 900, 640, role="prop",
            reason="she pegs laundry on the line at her hands",
            keys=[{"t": 0, "angle": 0}, {"t": hit + 0.2, "angle": 0.03}, {"t": max(hit + 0.5, L), "angle": -0.01}]),
        *swap("wife", "wife_hang_neutral", "wife_struck_shock", wx, hit, L, w=400,
              reason="his wife hanging laundry jolts as the bolt strikes her"),
        *bolt("strike", wx, head_top(400), hit),
        spark("hit", wx, head_top(400) + 20, hit)],
        "In the yard his wife pegs laundry on the line; a bolt strikes her too.", key=hit)

    s = sc[6]  # Roy put out his hair, kept fishing... then a bear tried to steal his trout.
    cut = s.at("bear")
    ex, ey = line_end(380)
    add("fishing-again", s.start, cut, lambda L: [
        bg("bg_lake.jpg", L, 1.1, 0.3, 0.7, 30),
        img("smoke", "art/smoke.png", 330, ht - 50, 120, role="prop", reason="the last smoke leaves his put-out hair",
            keys=[{"t": 0, "alpha": 0.9, "y": ht - 50}, {"t": L, "alpha": 0.15, "y": GROUND_TOP + 10}]),
        rod("rod", 380, L, "his rod bends as a trout takes the line", (0, -0.04, -0.06)),
        img("trout", "art/trout.png", ex + 35, ey - 5, 200, role="prop",
            reason="a hooked trout dangles head down from the line, wriggling",
            keys=[{"t": 0, "angle": 1.45}, {"t": L / 2, "angle": 1.7}, {"t": L, "angle": 1.5}]),
        figure("roy", "roy_fish_smug", 380, L, reason="Roy keeps fishing, unbothered")],
        "Back at the lake Roy keeps fishing as if nothing happened; a trout bites on his line.")
    grab = s.at("steal") - cut
    ex2, ey2 = line_end(330)
    add("bear", cut, s.end, lambda L: [
        bg("bg_lake.jpg", L, 1.25, 0.66, 0.7, -30),
        rod("rod", 330, L, "Roy holds his rod with the trout still on it", (0, 0.02, 0)),
        figure("roy", "roy_fish_shock", 330, L, reason="Roy turns, shocked, as a bear comes for his catch"),
        img("trout", "art/trout.png", ex2 + 33, ey2 - 5, 190, role="prop",
            reason="the trout dangling from his line, the bear's target",
            keys=[{"t": 0, "angle": 1.45}, {"t": L, "angle": 1.65}]),
        img("bear-walk", "art/bear_walk.png", 726, 1520, 400, h=356, role="actor",
            reason="a bear walks up towards the trout",
            keys=[{"t": 0, "x": 726, "alpha": 0}, {"t": 0.3, "x": 700, "alpha": 1},
                  {"t": max(0.4, grab - 0.08), "x": 560, "alpha": 1}, {"t": grab + 0.08, "x": 560, "alpha": 0}]),
        img("bear-stand", "art/bear_stand.png", ex2 - 128, GROUND - 569 * 760 / 800, 640, h=569, role="actor",
            reason="the bear rears up and grabs at the trout",
            keys=[{"t": max(0.0, grab - 0.08), "alpha": 0}, {"t": grab + 0.08, "alpha": 1},
                  {"t": max(grab + 0.3, L), "alpha": 1}])],
        "A bear walks up to Roy's fishing spot and rears up to grab the trout on his line.", key=grab)

    s = sc[7]  # So the man lightning couldn't kill hit the bear with a stick.
    hit = s.at("hit") - s.start
    sx, sy = hand("swing", 320)
    add("stick", s.start, s.end, lambda L: [
        bg("bg_lake.jpg", L, 1.4, 0.5, 0.56, 20),
        heading("score", "STRIKES 7, BEARS 0", 0.2),
        figure("roy", "roy_swing_smug", 320, L, reason="Roy swings a stick at the bear"),
        held("stick", "stick", 600, 320, (20, 120), (sx, sy),
             [(0, 0.05), (max(0.1, hit - 0.12), 0.0), (hit + 0.12, 1.0), (max(hit + 0.4, L), 0.95)],
             reason="the stick in his hand swings down on 'hit'"),
        img("bear-stand", "art/bear_stand.png", 430, 1435, 480, h=427, role="actor", reason="the bear holds its ground",
            keys=[{"t": 0, "alpha": 1}, {"t": hit + 0.05, "alpha": 1}, {"t": hit + 0.2, "alpha": 0}]),
        img("bear-run", "art/bear_run.png", 470, 1435, 480, role="actor",
            reason="hit, the bear runs off into the distance",
            keys=[{"t": hit + 0.05, "alpha": 0, "x": 470, "y": 1435, "w": 480},
                  {"t": hit + 0.2, "alpha": 1, "x": 500, "y": 1440, "w": 470},
                  {"t": max(hit + 1.0, L - 0.3), "alpha": 1, "x": 820, "y": 1560, "w": 300},
                  {"t": max(hit + 1.3, L), "alpha": 0, "x": 840, "y": 1580, "w": 280}])],
        "Roy swings his stick and the bear runs off: the punchline.", key=hit)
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


def _frames(start: float, end: float, key) -> list[float]:
    """The three moments the critic looks at: just before the main event, just after it, and the shot's end."""
    if key is None:
        return [round(start + (end - start) * u, 3) for u in (0.15, 0.5, 0.85)]
    t = start + key
    return [round(max(start + 0.05, t - 0.15), 3), round(min(end - 0.05, t + 0.25), 3), round(end - 0.1, 3)]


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
                                                  "say": x.pop("_say"), "intent": x["portrait"]["intent"],
                                                  "frames": _frames(x["start"], x["end"], x.pop("_key"))}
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
