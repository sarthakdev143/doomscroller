"""The park ranger: a 1940s US park ranger in the Infographics Show manner (big round head, small body, flat colours,
a soft shade and a rim of light, warm darker outlines), as a bone rig of vector parts. A face rig (lids and blinks,
pupils, brows, a parametric mouth for expressions and lip sync), a 3/4 turn (``Look.turn``: the torso and face
outlines morph into their 3/4 drawings, the features and clothes' details slide towards where he faces, the far eye
narrows, only the near ear shows), cloth folds and seams, a badge, hair clumps, cartoon four-finger hands in four
poses, a stitched campaign hat, swappable hair, soot, and a cartoon x-ray (silhouette and skeleton).

Character units: 1000 tall with the hat, feet at (0, 0), up is -y.
"""
from __future__ import annotations

import math
from contextlib import contextmanager
from dataclasses import dataclass

import skia

from . import anim, paint
from .paint import fill, oval, rgb, rrect, shape, smooth, stroke, tone
from .rig import Bone, Part, Rig

C = {"skin": rgb("F5C6A0"), "blush": rgb("F2918F", 0.55), "nose": rgb("EFA88C"), "shirt": rgb("D8BC8E"),
     "shirt_dark": rgb("C2A170"), "tie": rgb("4A6A32"), "trousers": rgb("707B3E"), "belt": rgb("6A4022"),
     "buckle": rgb("E2B33C"), "boot": rgb("6E3A1F"), "sole": rgb("3D2213"), "hair": rgb("6B3F1F"),
     "burnt": rgb("2E2622"), "hat": rgb("B98140"), "band": rgb("4F5C35"), "white": rgb("FFFFFF"),
     "pupil": rgb("2A1B12"), "mouth": rgb("7A2630"), "tongue": rgb("E07A7E"), "teeth": rgb("FFF8EE"),
     "brow": rgb("5A3418"), "patch": rgb("C7473A"), "soot": rgb("2B2522"), "bone": rgb("F3F7FF"),
     "xray": rgb("1B2B4D"), "xray_line": rgb("8FD3FF")}
DETAIL = 4.0  # inner lines (pockets, creases); the outline weight is paint.LINE

BONES = [
    Bone("root", None, 0, 0),
    Bone("hips", "root", 0, -292),
    Bone("torso", "hips", 0, 0),
    Bone("neck", "torso", 0, -205),
    Bone("head", "neck", 0, -10),
    Bone("arm_r", "torso", -104, -186, 0, 120), Bone("fore_r", "arm_r", 0, 120, 0, 112), Bone("hand_r", "fore_r", 0, 112),
    Bone("arm_l", "torso", 104, -186, 0, 120), Bone("fore_l", "arm_l", 0, 120, 0, 112), Bone("hand_l", "fore_l", 0, 112),
    Bone("leg_r", "hips", -44, 0, 0, 148), Bone("shin_r", "leg_r", 0, 148, 0, 140), Bone("foot_r", "shin_r", 0, 140),
    Bone("leg_l", "hips", 44, 0, 0, 148), Bone("shin_l", "leg_l", 0, 148, 0, 140), Bone("foot_l", "shin_l", 0, 140),
]
HEAD_TOP = -282  # the crown of the head in head space; the hat sits here
ANKLES = {"r": (-44.0, -6.0), "l": (44.0, -6.0)}  # the planted feet (character space): legs nearly straight at rest


@dataclass
class Look:
    """One frame's face, props and drawing state. Expression values blend (see ``express``)."""
    brow_raise: float = 0.0  # up, units
    brow_tilt: float = 0.0  # degrees, + = inner ends up (worried)
    lids: float = 0.04  # upper lids, 0 open .. 1 shut
    pupil: float = 1.0  # pupil size
    gaze: tuple = (0.0, 0.0)  # pupils' offset, -1..1
    mouth_open: float = 0.0  # 0..1
    mouth_wide: float = 1.0
    mouth_round: float = 0.0  # 0..1, an "o"
    smile: float = 0.5  # -1 frown .. 1 smile
    turn: float = 0.0  # -1 facing screen left .. 0 the camera .. 1 screen right (a 3/4 view at about 0.6)
    hand_r: str = "grip"  # open, fist, point, grip
    hand_l: str = "grip"
    hat_on: bool = True
    hair: str = "neat"  # neat, frazzled
    hair_burnt: float = 0.0  # 0..1 towards charred
    soot: float = 0.0  # 0..1, smudges on his face and shirt after the strike
    tint: float = 0.0  # the electric flash on his clothes, 0..1
    sway: float = 0.0  # secondary motion of hair, degrees
    hands_front: bool = False  # the forearms and hands in front of the head (slapping at it)
    # who he or she is (one rig for the whole cast): these switches and a palette (``dressed``)
    mustache: bool = True
    brows: bool = True  # False: burned off
    badge: bool = True
    tie: bool = True
    skirt: bool = False
    lashes: bool = False
    paunch: float = 0.0  # 0 trim .. 1 a belly
    bare_foot: bool = False  # his right boot blown off


@contextmanager
def dressed(palette: dict):
    """Draw with ``palette``'s colours in place of C's (another character on the same rig, or him older)."""
    saved = dict(C)
    C.update(palette)
    try:
        yield
    finally:
        C.clear()
        C.update(saved)


EXPRESSIONS = {  # the face's settings per expression
    "calm": dict(brow_raise=0, brow_tilt=0, lids=0.04, pupil=1.0, mouth_open=0, mouth_wide=1.0, mouth_round=0,
                 smile=0.6),
    "shock": dict(brow_raise=28, brow_tilt=-6, lids=0.0, pupil=0.6, mouth_open=0.9, mouth_wide=0.85, mouth_round=0.85,
                  smile=0.0),
    "panic": dict(brow_raise=22, brow_tilt=20, lids=0.0, pupil=0.66, mouth_open=1.0, mouth_wide=1.3, mouth_round=0.1,
                  smile=-0.8),
    "deadpan": dict(brow_raise=-6, brow_tilt=-3, lids=0.5, pupil=1.0, mouth_open=0, mouth_wide=0.75, mouth_round=0,
                    smile=-0.08),
    "smile": dict(brow_raise=6, brow_tilt=0, lids=0.12, pupil=1.0, mouth_open=0.25, mouth_wide=1.1, mouth_round=0,
                  smile=1.0),
    "sad": dict(brow_raise=4, brow_tilt=16, lids=0.25, pupil=1.0, mouth_open=0, mouth_wide=0.8, mouth_round=0,
                smile=-0.6),
    "pain": dict(brow_raise=8, brow_tilt=26, lids=0.22, pupil=0.75, mouth_open=0.7, mouth_wide=1.45, mouth_round=0,
                 smile=-1.0),  # an open-mouthed grimace, eyes wide: hurt, never sleepy
}


def express(a: str, b: str, u: float) -> dict:
    """The face between expressions ``a`` and ``b`` (u from 0 to 1)."""
    ea, eb = EXPRESSIONS[a], EXPRESSIONS[b]
    return {k: ea[k] + (eb[k] - ea[k]) * u for k in ea}


VOWELS = {"a": (1.0, 1.15, 0.0), "e": (0.55, 1.25, 0.0), "i": (0.45, 1.2, 0.0), "o": (0.8, 0.8, 0.9),
          "u": (0.5, 0.7, 1.0)}
CLOSED = set("mbp")


def lipsync(level: float, letter: str) -> dict:
    """The mouth for one frame of speech: how loud the voice is (0..1) and the letter being said (from the words'
    timings): lips together on m, b, p; the vowel's shape scaled by loudness otherwise."""
    if letter in CLOSED or level < 0.05:
        return dict(mouth_open=0.0, mouth_wide=0.9, mouth_round=0.0)
    o, w, r = VOWELS.get(letter, (0.6, 1.0, 0.2))
    return dict(mouth_open=min(1.0, o * (0.4 + level)), mouth_wide=w, mouth_round=r)


# ------------------------------------------------------------------ helpers

def capsule(x0: float, y0: float, x1: float, y1: float, w: float) -> skia.Path:
    """A round-ended bar from (x0, y0) to (x1, y1), ``w`` wide (fingers, bones)."""
    ln = math.hypot(x1 - x0, y1 - y0)
    p = rrect(-w / 2, -w / 2, w / 2, ln + w / 2, w / 2)
    m = skia.Matrix()
    m.preTranslate(x0, y0)
    m.preRotate(math.degrees(math.atan2(y1 - y0, x1 - x0)) - 90)
    p.transform(m)
    return p


def union(*paths) -> skia.Path:
    out = paths[0]
    for p in paths[1:]:
        out = skia.Op(out, p, skia.PathOp.kUnion_PathOp) or out
    return out


def _mix(a: int, b: int, u: float) -> int:
    u = anim.clamp(u)
    return skia.Color(*(int(f(a) + (f(b) - f(a)) * u) for f in (skia.ColorGetR, skia.ColorGetG, skia.ColorGetB)))


def _tinted(color: int, look) -> int:
    """The electric flash: clothes blink towards a pale blue while the current runs through him."""
    return _mix(color, rgb("BFE6FF"), look.tint * 0.8) if look.tint else color


def turned(front: list, three_quarter: list, turn: float) -> list:
    """An outline between its front view and its 3/4 view (drawn facing screen right, point for point), by how far
    he has turned; mirrored when he turns to the left."""
    u = anim.clamp(abs(turn) / 0.6)
    sx = 1 if turn >= 0 else -1  # the front views are symmetric, so the left 3/4 is the right one mirrored
    return [(sx * (a[0] + (b[0] - a[0]) * u), a[1] + (b[1] - a[1]) * u) for a, b in zip(front, three_quarter)]


def _detail(c, points, color, width: float = 3.5, closed: bool = False) -> None:
    """A fold, seam or strand: a soft curve in a darker tone of the cloth or hair."""
    stroke(c, smooth(points, closed=closed), tone(color, 0.72, alpha=0.75), width)


def _soot(c, body: skia.Path, look, spots) -> None:
    """Smudges of soot inside ``body``: (x, y, rx, ry) each, darker as ``look.soot`` grows."""
    if look.soot <= 0 or paint.XRAY:
        return
    c.save()
    c.clipPath(body, doAntiAlias=True)
    for x, y, rx, ry in spots:
        fill(c, oval(x, y, rx, ry), tone(C["soot"], 1.0, alpha=0.5 * look.soot), 7)
    c.restore()


# ------------------------------------------------------------------ the body (each in its bone's space)

TORSO = [(-58, -210), (-112, -196), (-120, -150), (-104, -80), (-100, -6), (0, 6), (100, -6), (104, -80), (120, -150),
         (112, -196), (58, -210), (0, -200)]
TORSO_34 = [(-50, -210), (-98, -198), (-104, -150), (-94, -80), (-90, -6), (8, 6), (98, -6), (110, -84), (126, -148),
            (110, -196), (62, -212), (10, -202)]  # the chest rounds out towards where he faces, the back flattens


def _torso(c, look):
    T = look.turn
    w = 1 - 0.1 * abs(T)
    belly = look.paunch * 0.2  # the belly rounds out over the belt, most at its middle
    body = smooth([(x * (1 + belly * max(0.0, 1 - abs(y + 55) / 75)), y) for x, y in turned(TORSO, TORSO_34, T)])
    shape(c, body, _tinted(C["shirt"], look))
    if paint.XRAY:
        return
    d = T * 28
    shirt = _tinted(C["shirt"], look)
    if abs(T) > 0.15:  # the side seam comes round into view on the back side
        _detail(c, turned([(-112, -190), (-104, -100), (-100, -14)], [(-72, -192), (-68, -100), (-64, -14)], T), shirt,
                closed=False)
    for pts in ([(-84, -176), (-66, -132), (-62, -86)], [(84, -176), (70, -128), (68, -84)],  # folds from the armpits
                [(-70, -24), (-42, -34), (-14, -26)], [(18, -28), (46, -36), (74, -24)]):  # cloth bunched at the belt
        _detail(c, [(x * w + d, y) for x, y in pts], shirt, closed=False)
    for sx in (-1, 1) if not look.skirt else ():  # pockets with flaps and a button; the far one narrower
        k = 1 - 0.25 * max(0.0, sx * T)
        px = sx * 52 * w + T * 22
        shape(c, rrect(px - 24 * k, -158, px + 24 * k, -116, 9), _tinted(C["shirt"], look), shade=0.9, line=DETAIL)
        flap = smooth([(px - 27 * k, -162), (px + 27 * k, -162), (px + 24 * k, -146), (px, -140), (px - 24 * k, -146)])
        shape(c, flap, _tinted(C["shirt_dark"], look), shade=1, line=DETAIL)
        fill(c, oval(px, -147, 4, 4), tone(C["shirt"], 0.6))
    if look.badge:
        _badge(c, 52 * w + T * 22, 1 - 0.25 * max(0.0, T))
    if look.tie:
        _tie(c, d)
    for sx in (-1, 1):  # collar points
        collar = skia.Path()
        collar.moveTo(d, -204)
        collar.lineTo(d + sx * 46 * (1 - 0.3 * max(0.0, sx * T)), -214)
        collar.lineTo(d + sx * 30, -172)
        collar.close()
        shape(c, collar, _tinted(C["shirt"], look), shade=0.92, line=DETAIL)
    _soot(c, body, look, [(-50 + d, -120, 30, 22), (60 + d, -60, 26, 18), (10 + d, -190, 34, 14)])
    shape(c, rrect(-104 * w + T * 6, -16, 104 * w + T * 6, 16, 7), C["belt"], shade=0.85, line=DETAIL)
    bx = T * 30
    shape(c, rrect(bx - 19, -14, bx + 19, 14, 4), C["buckle"], shade=0.8, line=3.0)
    fill(c, rrect(bx - 9, -6, bx + 9, 6, 2), tone(C["belt"], 0.8))


def _badge(c, bx: float, k: float) -> None:
    """The ranger's badge on his left pocket: a gold shield with a star."""
    shape(c, smooth([(bx - 17 * k, -137), (bx + 17 * k, -137), (bx + 16 * k, -118), (bx, -100), (bx - 16 * k, -118)],
                    tension=0.5), C["buckle"], shade=0.8, line=3.0)
    star = skia.Path()
    for i in range(10):
        r, a = (8 if i % 2 == 0 else 3.4), math.radians(-90 + 36 * i)
        (star.moveTo if i == 0 else star.lineTo)(bx + math.cos(a) * r * k, -121 + math.sin(a) * r)
    star.close()
    fill(c, star, tone(C["buckle"], 0.62))


def _tie(c, d: float) -> None:
    tie = smooth([(d - 11, -192), (d + 11, -192), (d + 16, -150), (d + 12, -78), (d, -62), (d - 12, -78),
                  (d - 16, -150)], tension=0.6)
    shape(c, tie, C["tie"], shade=0.85, line=DETAIL)
    shape(c, smooth([(d - 13, -205), (d + 13, -205), (d + 10, -186), (d - 10, -186)], tension=0.5), C["tie"],
          shade=0.9, line=DETAIL)


def _skirt(c, look):
    """A dress's skirt from the waist, flaring to just below the knee, over the thighs."""
    if not look.skirt:
        return
    shape(c, smooth([(-100, -14), (100, -14), (118, 90), (140, 205), (0, 222), (-140, 205), (-118, 90)], tension=0.8),
          _tinted(C["shirt"], look))
    if not paint.XRAY:
        for x in (-60, 0, 60):  # the pleats
            _detail(c, [(x * 0.8, 20), (x * 1.05, 120), (x * 1.2, 205)], C["shirt"], closed=False)


def _upper_arm(side):
    def draw(c, look):
        sleeve = smooth([(-27, -18), (27, -18), (30, 40), (24, 118), (-24, 118), (-30, 40)])
        shape(c, sleeve, _tinted(C["shirt"], look))
        if paint.XRAY:
            return
        _detail(c, [(-16, 92), (0, 104), (18, 96)], C["shirt"], closed=False)  # the fold at the elbow
        if side == "r" and look.badge:
            patch = smooth([(-14, 6), (14, 6), (14, 30), (0, 40), (-14, 30)], tension=0.4)  # the shoulder patch
            shape(c, patch, C["patch"], shade=0.85, line=3.0)
    return draw


def _forearm(c, look):
    sleeve = smooth([(-24, -6), (24, -6), (23, 60), (21, 100), (-21, 100), (-23, 60)])
    shape(c, sleeve, _tinted(C["shirt"], look))
    if not paint.XRAY:
        _detail(c, [(-17, 26), (-2, 38), (12, 34)], C["shirt"], closed=False)
        shape(c, rrect(-24, 90, 24, 112, 6), _tinted(C["shirt_dark"], look), shade=1, line=DETAIL)  # the cuff


def hand_path(pose: str) -> tuple[skia.Path, list]:
    """A cartoon four-finger hand (wrist at the origin, fingers towards +y) as one silhouette plus its inner lines,
    for the poses open, fist, point and grip."""
    if pose == "open":
        palm = rrect(-25, 0, 25, 48, 18)
        fingers = [capsule(x0, 40, x1, 40 + ln, 17) for x0, x1, ln in ((-15, -24, 36), (0, 0, 42), (15, 24, 36))]
        thumb = capsule(-20, 20, -46, 36, 17)
        lines = [((-8, 44), (-9, 58)), ((8, 44), (9, 58))]
        return union(palm, *fingers, thumb), lines
    fist = rrect(-28, 0, 28, 54, 22)
    parts = [fist]
    if pose == "point":
        parts.append(capsule(10, 44, 14, 98, 16))
    thumb = capsule(-22, 20, 4, 34, 16)
    return union(*parts, thumb), [((-12, 42), (-12, 52)), ((2, 44), (2, 54)), ((16, 42), (16, 50))]


def _hand(side):
    def draw(c, look):
        pose = look.hand_r if side == "r" else look.hand_l
        c.save()
        if side == "l":
            c.scale(-1, 1)
        path, lines = hand_path(pose)
        shape(c, path, C["skin"], shade=0.86)
        if not paint.XRAY:
            for a, b in lines:
                crease = skia.Path()
                crease.moveTo(*a)
                crease.lineTo(*b)
                stroke(c, crease, tone(C["skin"], 0.55), 3.5)
        c.restore()
    return draw


def _thigh(c, look):
    shape(c, smooth([(-36, -14), (36, -14), (38, 70), (33, 150), (-33, 150), (-38, 70)]), C["trousers"])
    if not paint.XRAY:
        _detail(c, [(2, 4), (4, 76), (2, 146)], C["trousers"], 3.0, closed=False)  # the pressed crease
        _detail(c, [(-22, 128), (-4, 140), (16, 134)], C["trousers"], closed=False)  # bunched above the knee


def _shin(c, look):
    shape(c, smooth([(-34, -6), (34, -6), (33, 60), (30, 122), (-30, 122), (-33, 60)]), C["trousers"])
    if not paint.XRAY:
        _detail(c, [(2, 10), (3, 70), (2, 112)], C["trousers"], 3.0, closed=False)
        _detail(c, [(-24, 100), (-6, 110), (18, 104)], C["trousers"], closed=False)  # break over the boot


def _foot(side):
    def draw(c, look):
        toe = 10 * look.turn + (-6 if side == "r" else 6)  # the toes point a little outwards and where he faces
        if side == "r" and look.bare_foot:  # the boot blown off: a bare, singed foot with its big toe bare
            shape(c, smooth([(-26, -34), (26, -34), (32, 0), (36 + toe, 16), (toe * 0.6, 22), (-34 + toe, 14),
                             (-30, 0)]), C["skin"], shade=0.86)
            if not paint.XRAY:
                for k, x in enumerate((-22, -8, 6, 18)):  # toes; the big one (outermost) red where the nail was
                    fill(c, oval(x + toe, 16, 7 if k else 9, 7 if k else 9), C["patch"] if k == 0 else
                         tone(C["skin"], 0.85))
                _soot(c, rrect(-30, -34, 36, 22, 8), look, [(0, -10, 24, 14)])
            return
        boot = smooth([(-30, -38), (30, -38), (34 + toe * 0.5, -6), (40 + toe, 12), (toe * 0.6, 22), (-40 + toe, 12),
                       (-34 + toe * 0.5, -6)])
        shape(c, boot, C["boot"])
        if not paint.XRAY:
            shape(c, rrect(-42 + toe, 10, 42 + toe, 24, 6), C["sole"], shade=1, line=3.0)
            for y in (-28, -16, -4):  # laces
                lace = skia.Path()
                lace.moveTo(-9 + toe * 0.3, y)
                lace.lineTo(9 + toe * 0.3, y + 4)
                stroke(c, lace, tone(C["boot"], 1.5), 3.0)
    return draw


def _neck(c, look):
    shape(c, rrect(-30, -24, 30, 14, 12), C["skin"], shade=0.8)


# ------------------------------------------------------------------ the head and face (head space: chin at 0, up -y)

FACE = [(0, 0), (-68, -10), (-110, -58), (-126, -120), (-120, -186), (-96, -240), (-50, -270), (0, -278), (50, -270),
        (96, -240), (120, -186), (126, -120), (110, -58), (68, -10)]
FACE_34 = [(18, 0), (-52, -8), (-104, -50), (-130, -118), (-126, -188), (-100, -244), (-46, -274), (6, -280), (56, -270),
           (98, -236), (118, -180), (124, -118), (120, -64), (84, -14)]  # the chin and cheek lead, the skull trails


def _hair_path(style: str, sway: float, T: float) -> skia.Path:
    if style == "bun":  # pulled back over the crown into a round bun on top
        cap = smooth([(-128, -120), (-130, -196), (-100, -254), (-40, -286), (30, -288), (96, -258), (128, -198),
                      (128, -120), (108, -176), (50, -230), (-20, -238), (-90, -210), (-110, -170)])
        return skia.Op(cap, oval(T * 30, -300, 62, 54), skia.PathOp.kUnion_PathOp) or cap
    if style == "frazzled":  # standing up in spikes after the strike
        pts = []
        for k in range(13):
            a = math.radians(-170 + k * (160 / 12))
            r = 182 + 16 * math.sin(k * 1.7 + sway * 0.1) if k % 2 == 0 else 150
            pts.append((math.cos(a) * r - T * 10, -150 + math.sin(a) * r * 0.95))
        return smooth([(-124, -128)] + pts + [(124, -128), (100, -210), (0, -238), (-100, -210)], tension=0.55)
    tuft = 10 * math.sin(math.radians(sway))
    return smooth([(-126, -125), (-128, -190), (-104, -248), (-50, -290), (10 + tuft, -300), (68, -286),
                   (112, -246), (128, -190), (126, -125), (108, -170), (60 + T * 10, -222), (T * 10, -232),
                   (-58 + T * 10, -224), (-106, -176)])


def _head(c, look):
    T = look.turn
    for sx in (-1, 1):  # only the near ear shows once he turns
        if sx * T > 0.25:
            continue
        ex = sx * 124 + T * 26
        shape(c, oval(ex, -124, 23, 33), C["skin"], shade=0.85)
        if not paint.XRAY:
            fill(c, oval(ex + sx * 2, -124, 10, 18), tone(C["skin"], 0.8))
    hair = _mix(C["hair"], C["burnt"], look.hair_burnt)
    if not look.hat_on or look.hair == "frazzled":
        shape(c, _hair_path(look.hair, look.sway, T), hair, shade=0.8)
        if not paint.XRAY:  # clumps: a few strands from the crown out towards the spikes
            for k in range(1, 12, 2):
                a = math.radians(-170 + k * (160 / 12))
                _detail(c, [(math.cos(a) * 70 - T * 10, -150 + math.sin(a) * 66),
                            (math.cos(a) * 150 - T * 10, -150 + math.sin(a) * 140)], hair, 4.0, closed=False)
    face = smooth(turned(FACE, FACE_34, T))
    shape(c, face, C["skin"], shade=0.86)
    if paint.XRAY:
        return
    if look.hat_on:  # the brim's shadow across his brow
        c.save()
        c.clipPath(face, doAntiAlias=True)
        fill(c, oval(T * 20, -282, 150, 46), tone(C["skin"], 0.72, alpha=0.6), 12)
        c.restore()
    if look.hat_on and look.hair == "neat":  # sideburns under the hat
        for sx in (-1, 1):
            if sx * T <= 0.25:
                shape(c, smooth([(sx * 108, -168), (sx * 124, -172), (sx * 122, -128), (sx * 112, -132)], tension=0.5),
                      C["hair"], shade=1, line=DETAIL)
    if look.hair == "frazzled" or (not look.hat_on and look.hair != "bun"):  # the hairline over the forehead
        fringe = smooth([(-112, -186), (-80, -236), (-20, -256), (40, -250), (96, -228), (116, -186), (84, -214),
                         (30 + T * 14, -226), (-30 + T * 14, -224), (-84, -212)], tension=0.8)
        shape(c, fringe, hair, shade=0.85, line=DETAIL)
    for sx in (-1, 1):
        k = 1 - 0.3 * max(0.0, sx * T)
        fill(c, oval(sx * 80 + T * 26, -84, 24 * k, 15), C["blush"])
    _soot(c, face, look, [(-60 + T * 20, -210, 34, 20), (70 + T * 20, -100, 26, 16), (-80 + T * 20, -60, 20, 14)])
    _eyes(c, look)
    if look.brows:
        _brows(c, look)
    _mouth(c, look)
    mx = T * 30
    mus = smooth([(x * (1 - 0.18 * max(0.0, (1 if x > 0 else -1) * T)) + mx, y) for x, y in (
        (0, -82), (-34, -92), (-70, -84), (-98, -62), (-104, -46), (-86, -50), (-60, -58), (-30, -56), (-10, -64),
        (0, -60), (10, -64), (30, -56), (60, -58), (86, -50), (104, -46), (98, -62), (70, -84), (34, -92))],
        tension=0.9)
    if look.mustache:
        shape(c, mus, C["hair"], shade=0.78, line=DETAIL)
    nx = T * 46
    fill(c, oval(nx + 12, -88, 30, 12), tone(C["skin"], 0.78, alpha=0.7), 5)  # the nose's shadow on his lip
    shape(c, oval(nx, -104, 30 + 4 * abs(T), 25), C["nose"], shade=0.85, line=DETAIL)
    fill(c, oval(nx - 9, -113, 9, 6), rgb("FFFFFF", 0.55))


def _eyes(c, look):
    T = look.turn
    for sx in (-1, 1):
        k = 1 - 0.3 * max(0.0, sx * T)  # the far eye narrows
        cx, cy, rx, ry = sx * 46 * (1 - 0.15 * abs(T)) + T * 24, -152, 35 * k, 43
        eye = oval(cx, cy, rx, ry)
        if look.lids >= 0.9:  # shut: a closed lid's curve, not a covered eyeball
            lash = skia.Path()
            lash.moveTo(cx - rx, cy + 2)
            lash.quadTo(cx, cy + 18, cx + rx, cy + 2)
            stroke(c, lash, tone(C["skin"], 0.45), 5.0)
            continue
        fill(c, eye, C["white"])
        c.save()
        c.clipPath(eye, doAntiAlias=True)
        px, py = cx + (look.gaze[0] + T * 0.5) * 13, cy + 4 + look.gaze[1] * 13
        r = 18 * look.pupil
        fill(c, oval(px, py, r * k, r * 1.08), C["pupil"])
        fill(c, oval(px - r * 0.35, py - r * 0.4, r * 0.32, r * 0.32), C["white"])
        lid_y = cy - ry + 2 * ry * min(1.0, look.lids)  # the upper lid's lower edge
        if look.lids > 0.02:
            lid = skia.Path()
            lid.addRect(skia.Rect.MakeLTRB(cx - rx - 4, cy - ry - 4, cx + rx + 4, lid_y))
            fill(c, lid, tone(C["skin"], 0.93))
            edge = skia.Path()
            edge.moveTo(cx - rx, lid_y)
            edge.quadTo(cx, lid_y + 5, cx + rx, lid_y)
            stroke(c, edge, tone(C["skin"], 0.5), 4.0)
        c.restore()
        stroke(c, eye, tone(C["skin"], 0.45), 4.5)
        if look.lashes:  # three lashes flicking out at the outer corner
            for k in range(3):
                a = math.radians(-150 + 30 * k) if sx < 0 else math.radians(-30 - 30 * k)
                lash = skia.Path()
                lash.moveTo(cx + math.cos(a) * rx, cy + math.sin(a) * ry)
                lash.lineTo(cx + math.cos(a) * (rx + 14), cy + math.sin(a) * (ry + 14))
                stroke(c, lash, C["pupil"], 4.0)


def _brows(c, look):
    T = look.turn
    for sx in (-1, 1):
        k = 1 - 0.3 * max(0.0, sx * T)
        c.save()
        c.translate(sx * 48 * (1 - 0.15 * abs(T)) + T * 24, -203 - look.brow_raise)
        c.rotate(sx * look.brow_tilt)  # + lifts the inner ends: worried
        shape(c, rrect(-30 * k, -9, 30 * k, 9, 9), C["brow"], shade=1, line=0)
        c.restore()


def _mouth(c, look):
    w = 34 * look.mouth_wide * (1 - 0.35 * look.mouth_round)
    h = 46 * look.mouth_open
    x, y0 = look.turn * 30, -46
    line = tone(C["skin"], 0.45)
    if h < 3:  # closed: a curve, smiling or not
        p = skia.Path()
        p.moveTo(x - w, y0 - 6 * look.smile)
        p.quadTo(x, y0 + 10 * look.smile, x + w, y0 - 6 * look.smile)
        stroke(c, p, line, 5.0)
        return
    corner = -10 * look.smile
    m = smooth([(x - w, y0 + corner), (x - w * 0.6, y0 - 2), (x, y0 - 4), (x + w * 0.6, y0 - 2), (x + w, y0 + corner),
                (x + w * 0.75, y0 + h * 0.75), (x, y0 + h), (x - w * 0.75, y0 + h * 0.75)], tension=0.9)
    fill(c, m, C["mouth"])
    c.save()
    c.clipPath(m, doAntiAlias=True)
    fill(c, oval(x, y0 + h + 6, w * 0.7, h * 0.45), C["tongue"])
    if look.mouth_round < 0.5:  # the upper teeth on a wide mouth
        fill(c, rrect(x - w * 0.7, y0 - 8, x + w * 0.7, y0 + h * 0.18, 4), C["teeth"])
    c.restore()
    stroke(c, m, line, 4.5)


# ------------------------------------------------------------------ the hat (drawn in head space, or loose)

def draw_hat(c, flex: float = 0.0, turn: float = 0.0) -> None:
    """The campaign hat, its band and badge at the brim; ``flex`` squashes it (landing), ``turn`` slides the crown's
    pinch and the badge round towards where it faces."""
    brim = smooth([(-200, -10), (-120, -34), (0, -42), (120, -34), (200, -10), (190, 8), (100, 0), (0, -2),
                   (-100, 0), (-190, 8)], tension=0.8)
    crown = smooth([(-92, -20), (-84, -96), (-46, -150), (-14, -178), (turn * 12, -186), (14, -178), (46, -150),
                    (84, -96), (92, -20)], tension=0.8)
    c.save()
    c.scale(1.0 + 0.1 * flex, 1.0 - 0.18 * flex)
    shape(c, crown, C["hat"], shade=0.82)
    if not paint.XRAY:
        pinch = skia.Path()
        pinch.moveTo(-26 + turn * 16, -150)
        pinch.quadTo(turn * 16, -120, 26 + turn * 16, -150)
        stroke(c, pinch, tone(C["hat"], 0.6), DETAIL)
        shape(c, smooth([(-90, -26), (-88, -56), (0, -62), (88, -56), (90, -26), (0, -22)], tension=0.5), C["band"],
              shade=0.85, line=DETAIL)
        shape(c, oval(turn * 40, -42, 15, 15), C["buckle"], shade=0.8, line=3.0)
        _stitch(c, [(-84, -70), (0, -76), (84, -70)], C["hat"])
    shape(c, brim, C["hat"], shade=0.8)
    if not paint.XRAY:
        _stitch(c, [(-176, -8), (-100, -22), (0, -28), (100, -22), (176, -8)], C["hat"])
    c.restore()


def _stitch(c, points, color) -> None:
    """A row of stitches along a curve (the hat's seams)."""
    p = skia.Paint(AntiAlias=True, Color=tone(color, 0.62, alpha=0.8), Style=skia.Paint.kStroke_Style, StrokeWidth=3.0,
                   StrokeCap=skia.Paint.kRound_Cap, PathEffect=skia.DashPathEffect.Make([9.0, 9.0], 0.0))
    c.drawPath(smooth(points, closed=False), p)


def _hat_on_head(c, look):
    if look.hat_on:
        c.save()
        c.translate(look.turn * 8, HEAD_TOP + 52)
        draw_hat(c, turn=look.turn)
        c.restore()


# ------------------------------------------------------------------ the cartoon x-ray

def draw_skeleton(c, mats: dict, look) -> None:
    """The skeleton seen through him in the x-ray frame: skull, spine, ribs, pelvis and limb bones, in white."""
    def bone(name, length, width=20):
        c.save()
        c.concat(mats[name])
        b = capsule(0, 6, 0, length - 6, width)
        for y in (6, length - 6):
            b = union(b, oval(-width * 0.45, y, width * 0.55, width * 0.55), oval(width * 0.45, y, width * 0.55,
                                                                                    width * 0.55))
        fill(c, b, C["bone"])
        stroke(c, b, C["xray_line"], 3)
        c.restore()
    for side in "rl":
        bone(f"leg_{side}", 148)
        bone(f"shin_{side}", 140)
        bone(f"arm_{side}", 120, 18)
        bone(f"fore_{side}", 112, 16)
    c.save()
    c.concat(mats["torso"])
    spine = capsule(0, -10, 0, -200, 16)
    pelvis = smooth([(-70, -20), (0, -40), (70, -20), (50, 20), (0, 6), (-50, 20)], tension=0.7)
    ribs = [smooth([(-80, y + 18), (-60, y), (0, y - 8), (60, y), (80, y + 18)], closed=False) for y in (-170, -140, -110)]
    fill(c, union(spine, pelvis), C["bone"])
    for r in ribs:
        stroke(c, r, C["bone"], 12)
    c.restore()
    c.save()
    c.concat(mats["head"])
    skull = smooth([(-110, -120), (-112, -200), (-70, -262), (0, -280), (70, -262), (112, -200), (110, -120),
                    (80, -70), (40, -40), (-40, -40), (-80, -70)])
    jaw = smooth([(-60, -50), (60, -50), (50, -4), (0, 4), (-50, -4)])
    fill(c, union(skull, jaw), C["bone"])
    for sx in (-1, 1):
        fill(c, oval(sx * 44, -150, 30, 34), C["xray"])
    fill(c, smooth([(0, -122), (14, -96), (-14, -96)], tension=0.4), C["xray"])
    for x in range(-36, 40, 12):
        tooth = skia.Path()
        tooth.moveTo(x, -50)
        tooth.lineTo(x, -34)
        stroke(c, tooth, C["xray"], 3)
    c.restore()


def _front(z: float):
    """A depth that jumps in front of the head (and hat) when the hands reach over it."""
    return lambda look: z + 30 if look.hands_front else z


def ranger() -> tuple[Rig, list[Part]]:
    """The rig and its parts; the far arm and leg first, the head and hat last. Some depths depend on the frame (the
    hands come in front of the head when they reach over it)."""
    parts = [
        Part("leg_r", 10, _thigh), Part("leg_l", 10, _thigh),
        Part("shin_r", 11, _shin), Part("shin_l", 11, _shin),
        Part("foot_r", 12, _foot("r")), Part("foot_l", 12, _foot("l")),
        Part("arm_r", 20, _upper_arm("r")), Part("arm_l", 20, _upper_arm("l")),
        Part("hips", 25, _skirt), Part("torso", 30, _torso),
        Part("fore_r", _front(40), _forearm), Part("fore_l", _front(40), _forearm),
        Part("hand_r", _front(42), _hand("r")), Part("hand_l", _front(42), _hand("l")),
        Part("neck", 44, _neck),
        Part("head", 50, _head), Part("head", 60, _hat_on_head),
    ]
    return Rig(BONES), parts
