"""The park ranger: a 1940s US park ranger in the Infographics Show manner (big round head, small body, flat colours,
one soft shade, warm darker outlines), as a bone rig of vector parts, with a face rig (lids and blinks, pupils, brows,
a parametric mouth for expressions and lip sync), four hand poses, a campaign hat and swappable hair.

Character units: 1000 tall with the hat, feet at (0, 0), up is -y. ``Look`` is everything about one frame that is
not bone rotation: the face, the hand poses, hat and hair, the flash tint.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import skia

from . import anim
from .paint import fill, oval, rgb, rrect, shape, smooth, stroke, tone
from .rig import Bone, Part, Rig

C = {"skin": rgb("F5C6A0"), "blush": rgb("F2918F", 0.55), "nose": rgb("EFA88C"), "shirt": rgb("D8BC8E"),
     "shirt_dark": rgb("C2A170"), "tie": rgb("4A6A32"), "trousers": rgb("707B3E"), "belt": rgb("6A4022"),
     "buckle": rgb("E2B33C"), "boot": rgb("6E3A1F"), "sole": rgb("3D2213"), "hair": rgb("6B3F1F"),
     "burnt": rgb("2E2622"), "hat": rgb("B98140"), "band": rgb("4F5C35"), "white": rgb("FFFFFF"),
     "pupil": rgb("2A1B12"), "mouth": rgb("7A2630"), "tongue": rgb("E07A7E"), "teeth": rgb("FFF8EE"),
     "brow": rgb("5A3418"), "patch": rgb("C7473A")}

BONES = [
    Bone("root", None, 0, 0),
    Bone("hips", "root", 0, -300),
    Bone("torso", "hips", 0, 0),
    Bone("neck", "torso", 0, -205),
    Bone("head", "neck", 0, -10),
    Bone("arm_r", "torso", -104, -186, 0, 120), Bone("fore_r", "arm_r", 0, 120, 0, 112), Bone("hand_r", "fore_r", 0, 112),
    Bone("arm_l", "torso", 104, -186, 0, 120), Bone("fore_l", "arm_l", 0, 120, 0, 112), Bone("hand_l", "fore_l", 0, 112),
    Bone("leg_r", "hips", -46, 0, 0, 150), Bone("shin_r", "leg_r", 0, 150),
    Bone("leg_l", "hips", 46, 0, 0, 150), Bone("shin_l", "leg_l", 0, 150),
]
HEAD_TOP = -282  # the crown of the head in head space; the hat sits here
CHIN = (0.0, -515.0)  # the chin in character space at rest


@dataclass
class Look:
    """One frame's face and props. Expression values blend (see ``express``)."""
    brow_raise: float = 0.0  # up, units
    brow_tilt: float = 0.0  # degrees, + = inner ends up (worried)
    lids: float = 0.12  # upper lids, 0 open .. 1 shut
    pupil: float = 1.0  # pupil size
    gaze: tuple = (0.0, 0.0)  # pupils' offset, -1..1
    mouth_open: float = 0.0  # 0..1
    mouth_wide: float = 1.0
    mouth_round: float = 0.0  # 0..1, an "o"
    smile: float = 0.5  # -1 frown .. 1 smile
    hand_r: str = "grip"  # open, fist, point, grip
    hand_l: str = "grip"
    hat_on: bool = True
    hair: str = "neat"  # neat, frazzled
    hair_burnt: float = 0.0  # 0..1 towards charred
    tint: float = 0.0  # the electric flash on the body, 0..1
    sway: float = 0.0  # secondary motion of hair tufts, degrees
    hands_front: bool = False  # the forearms and hands in front of the head (slapping at it)


EXPRESSIONS = {  # the face's settings per expression (anything not set keeps the Look default)
    "calm": dict(brow_raise=0, brow_tilt=0, lids=0.04, pupil=1.0, mouth_open=0, mouth_wide=1.0, mouth_round=0,
                 smile=0.55),
    "shock": dict(brow_raise=26, brow_tilt=-6, lids=0.0, pupil=0.62, mouth_open=0.85, mouth_wide=0.85, mouth_round=0.8,
                  smile=0.0),
    "panic": dict(brow_raise=20, brow_tilt=18, lids=0.0, pupil=0.7, mouth_open=1.0, mouth_wide=1.25, mouth_round=0.15,
                  smile=-0.7),
    "deadpan": dict(brow_raise=-6, brow_tilt=-2, lids=0.52, pupil=1.0, mouth_open=0, mouth_wide=0.8, mouth_round=0,
                    smile=-0.05),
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


# ------------------------------------------------------------------ body parts (each in its bone's space)

def _torso(c, look):
    body = smooth([(-58, -210), (-112, -196), (-120, -150), (-104, -80), (-100, -6), (0, 6), (100, -6), (104, -80),
                   (120, -150), (112, -196), (58, -210), (0, -200)])
    shape(c, body, _tinted(C["shirt"], look))
    for sx in (-1, 1):  # pockets with flaps and a button
        pocket = rrect(sx * 52 - 24, -158, sx * 52 + 24, -116, 9)
        shape(c, pocket, _tinted(C["shirt"], look), shade=0.9, line=3.5)
        flap = smooth([(sx * 52 - 27, -162), (sx * 52 + 27, -162), (sx * 52 + 24, -146), (sx * 52, -140),
                       (sx * 52 - 24, -146)])
        shape(c, flap, _tinted(C["shirt_dark"], look), shade=1, line=3.5)
        fill(c, oval(sx * 52, -147, 4, 4), tone(C["shirt"], 0.6))
    tie = smooth([(-11, -192), (11, -192), (16, -150), (12, -78), (0, -62), (-12, -78), (-16, -150)], tension=0.6)
    shape(c, tie, C["tie"], shade=0.85, line=3.5)
    shape(c, smooth([(-13, -205), (13, -205), (10, -186), (-10, -186)], tension=0.5), C["tie"], shade=0.9, line=3.5)
    for sx in (-1, 1):  # collar points
        collar = skia.Path()
        collar.moveTo(0, -204)
        collar.lineTo(sx * 46, -214)
        collar.lineTo(sx * 30, -172)
        collar.close()
        shape(c, collar, _tinted(C["shirt"], look), shade=0.92, line=3.5)
    belt = rrect(-104, -16, 104, 16, 7)
    shape(c, belt, C["belt"], shade=0.85, line=3.5)
    shape(c, rrect(-19, -14, 19, 14, 4), C["buckle"], shade=0.8, line=3.0)
    fill(c, rrect(-9, -6, 9, 6, 2), tone(C["belt"], 0.8))


def _upper_arm(side):
    def draw(c, look):
        sleeve = smooth([(-27, -18), (27, -18), (30, 40), (24, 118), (-24, 118), (-30, 40)])
        shape(c, sleeve, _tinted(C["shirt"], look))
        if side == "r":
            patch = smooth([(-14, 6), (14, 6), (14, 30), (0, 40), (-14, 30)], tension=0.4)  # the shoulder patch
            shape(c, patch, C["patch"], shade=0.85, line=3.0)
    return draw


def _forearm(c, look):
    sleeve = smooth([(-24, -6), (24, -6), (23, 60), (21, 100), (-21, 100), (-23, 60)])
    shape(c, sleeve, _tinted(C["shirt"], look))
    shape(c, rrect(-24, 90, 24, 112, 6), _tinted(C["shirt_dark"], look), shade=1, line=3.5)  # the cuff


def hand_path(pose: str) -> list[tuple[skia.Path, float]]:
    """A hand (wrist at the origin, fingers towards +y) as paths to draw in order: open, fist, point or grip."""
    out = []
    if pose == "open":
        for ang, ln in ((-38, 40), (-12, 48), (12, 46), (36, 38)):  # four fingers fanned
            a = math.radians(ang)
            x0, y0 = math.sin(a) * 20, 30 + math.cos(a) * 10
            x1, y1 = x0 + math.sin(a) * ln, y0 + math.cos(a) * ln
            p = skia.Path()
            p.moveTo(x0, y0)
            p.lineTo(x1, y1)
            out.append((p, 15.0))
        out.append((smooth([(-24, 4), (24, 4), (27, 34), (16, 50), (-16, 50), (-27, 34)]), 0))
        thumb = skia.Path()
        thumb.moveTo(-22, 22)
        thumb.lineTo(-46, 40)
        out.append((thumb, 15.0))
    else:
        palm = smooth([(-25, 2), (25, 2), (30, 30), (24, 54), (-24, 54), (-30, 30)])
        out.append((palm, 0))
        if pose == "point":
            finger = skia.Path()
            finger.moveTo(8, 44)
            finger.lineTo(14, 96)
            out.append((finger, 15.0))
        thumb = skia.Path()
        thumb.moveTo(-24, 20)
        thumb.lineTo(-8, 40)
        out.append((thumb, 14.0))
    return out


def _hand(side):
    def draw(c, look):
        pose = look.hand_r if side == "r" else look.hand_l
        c.save()
        if side == "l":
            c.scale(-1, 1)
        line = tone(C["skin"], 0.55)
        for path, width in hand_path(pose):
            if width:  # a finger: an outlined round-capped stroke filled with skin
                stroke(c, path, line, width + 10)
                stroke(c, path, C["skin"], width)
            else:
                shape(c, path, C["skin"], shade=0.88)
        if pose in ("fist", "grip", "point"):  # knuckle creases
            for x in (-10, 4, 18):
                crease = skia.Path()
                crease.moveTo(x, 44)
                crease.lineTo(x + 2, 54)
                stroke(c, crease, line, 3.0)
        c.restore()
    return draw


def _thigh(c, look):
    leg = smooth([(-36, -12), (36, -12), (38, 70), (34, 152), (-34, 152), (-38, 70)])
    shape(c, leg, C["trousers"])


def _shin(side):
    def draw(c, look):
        shape(c, smooth([(-34, -4), (34, -4), (33, 60), (31, 104), (-31, 104), (-33, 60)]), C["trousers"])
        sx = -1 if side == "r" else 1  # the toes point a little outwards
        boot = smooth([(-32, 86), (32, 86), (36 + 8 * sx, 128), (40 + 14 * sx, 150), (8 * sx, 160),
                       (-40 + 14 * sx, 150), (-36 + 8 * sx, 128)])
        shape(c, boot, C["boot"])
        shape(c, rrect(-42 + 10 * sx, 146, 42 + 12 * sx, 160, 6), C["sole"], shade=1, line=3.0)
        for y in (98, 110, 122):  # laces
            lace = skia.Path()
            lace.moveTo(-10, y)
            lace.lineTo(10, y + 4)
            stroke(c, lace, tone(C["boot"], 1.5), 3.0)
    return draw


def _neck(c, look):
    shape(c, rrect(-30, -24, 30, 14, 12), C["skin"], shade=0.8)


# ------------------------------------------------------------------ the head and face (head space: chin at 0, up -y)

FACE = [(0, 0), (-68, -10), (-110, -58), (-126, -120), (-120, -186), (-96, -240), (-50, -270), (0, -278), (50, -270),
        (96, -240), (120, -186), (126, -120), (110, -58), (68, -10)]


def _hair_path(style: str, sway: float) -> skia.Path:
    if style == "frazzled":  # standing up in spikes after the strike
        pts = []
        for k in range(13):
            a = math.radians(-170 + k * (160 / 12))
            r_in, r_out = 128, 175 + (22 if k % 2 else 0) + 14 * math.sin(k * 1.7 + sway * 0.1)
            r = r_out if k % 2 == 0 else r_in + 20
            pts.append((math.cos(a) * r * 1.0, -150 + math.sin(a) * r * 0.95))
        return smooth([(-124, -128)] + pts + [(124, -128), (100, -210), (0, -238), (-100, -210)], tension=0.55)
    tuft = 10 * math.sin(math.radians(sway))
    return smooth([(-126, -125), (-128, -190), (-104, -248), (-50, -290), (10 + tuft, -300), (68, -286),
                   (112, -246), (128, -190), (126, -125), (108, -170), (60, -222), (0, -232), (-58, -224),
                   (-106, -176)])


def _head(c, look):
    for sx in (-1, 1):  # ears behind the face
        shape(c, oval(sx * 124, -124, 23, 33), C["skin"], shade=0.85)
        fill(c, oval(sx * 126, -124, 10, 18), tone(C["skin"], 0.8))
    if not look.hat_on or look.hair == "frazzled":
        hair = C["hair"] if look.hair_burnt <= 0 else _mix(C["hair"], C["burnt"], look.hair_burnt)
        shape(c, _hair_path(look.hair, look.sway), hair, shade=0.8)
    shape(c, smooth(FACE), C["skin"], shade=0.86)
    if look.hat_on and look.hair == "neat":  # sideburns under the hat
        for sx in (-1, 1):
            shape(c, smooth([(sx * 108, -168), (sx * 124, -172), (sx * 122, -128), (sx * 112, -132)], tension=0.5),
                  C["hair"], shade=1, line=3.0)
    if look.hair == "frazzled" or not look.hat_on:  # the hairline over the forehead
        hair = _mix(C["hair"], C["burnt"], max(0.0, look.hair_burnt))
        fringe = smooth([(-112, -186), (-80, -236), (-20, -256), (40, -250), (96, -228), (116, -186), (84, -214),
                         (30, -226), (-30, -224), (-84, -212)], tension=0.8)
        shape(c, fringe, hair, shade=0.85, line=4.0)
    for sx in (-1, 1):
        fill(c, oval(sx * 80, -84, 24, 15), C["blush"])
    _eyes(c, look)
    _brows(c, look)
    _mouth(c, look)
    mus = smooth([(0, -82), (-34, -92), (-70, -84), (-98, -62), (-104, -46), (-86, -50), (-60, -58), (-30, -56),
                  (-10, -64), (0, -60), (10, -64), (30, -56), (60, -58), (86, -50), (104, -46), (98, -62),
                  (70, -84), (34, -92)], tension=0.9)
    shape(c, mus, C["hair"], shade=0.78, line=4.0)
    shape(c, oval(0, -104, 30, 25), C["nose"], shade=0.85, line=4.0)
    fill(c, oval(-9, -113, 9, 6), rgb("FFFFFF", 0.55))


def _eyes(c, look):
    for sx in (-1, 1):
        cx, cy, rx, ry = sx * 46, -152, 35, 43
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
        px, py = cx + look.gaze[0] * 13, cy + 4 + look.gaze[1] * 13
        r = 18 * look.pupil
        fill(c, oval(px, py, r, r * 1.08), C["pupil"])
        fill(c, oval(px - r * 0.35, py - r * 0.4, r * 0.32, r * 0.32), C["white"])
        lid_y = cy - ry + 2 * ry * min(1.0, look.lids)  # the upper lid's lower edge
        lid = skia.Path()
        lid.addRect(skia.Rect.MakeLTRB(cx - rx - 4, cy - ry - 4, cx + rx + 4, lid_y))
        if look.lids > 0.02:
            fill(c, lid, tone(C["skin"], 0.93))
            edge = skia.Path()
            edge.moveTo(cx - rx, lid_y)
            edge.quadTo(cx, lid_y + 5, cx + rx, lid_y)
            stroke(c, edge, tone(C["skin"], 0.5), 4.0)
        c.restore()
        stroke(c, eye, tone(C["skin"], 0.45), 4.5)


def _brows(c, look):
    for sx in (-1, 1):
        c.save()
        c.translate(sx * 48, -203 - look.brow_raise)
        c.rotate(sx * look.brow_tilt)  # + lifts the inner ends: worried
        brow = rrect(-30, -9, 30, 9, 9)
        shape(c, brow, C["brow"], shade=1, line=0)
        c.restore()


def _mouth(c, look):
    w = 34 * look.mouth_wide * (1 - 0.35 * look.mouth_round)
    h = 46 * look.mouth_open
    y0 = -46
    line = tone(C["skin"], 0.45)
    if h < 3:  # closed: a curve, smiling or not
        p = skia.Path()
        p.moveTo(-w, y0 - 6 * look.smile)
        p.quadTo(0, y0 + 10 * look.smile, w, y0 - 6 * look.smile)
        stroke(c, p, line, 5.0)
        return
    corner = -10 * look.smile
    m = smooth([(-w, y0 + corner), (-w * 0.6, y0 - 2), (0, y0 - 4), (w * 0.6, y0 - 2), (w, y0 + corner),
                (w * 0.75, y0 + h * 0.75), (0, y0 + h), (-w * 0.75, y0 + h * 0.75)], tension=0.9)
    fill(c, m, C["mouth"])
    c.save()
    c.clipPath(m, doAntiAlias=True)
    fill(c, oval(0, y0 + h + 6, w * 0.7, h * 0.45), C["tongue"])
    if look.mouth_round < 0.5:  # the upper teeth on a wide mouth
        fill(c, rrect(-w * 0.7, y0 - 8, w * 0.7, y0 + h * 0.18, 4), C["teeth"])
    c.restore()
    stroke(c, m, line, 4.5)


def _mix(a: int, b: int, u: float) -> int:
    u = anim.clamp(u)
    return skia.Color(*(int(f(a) + (f(b) - f(a)) * u) for f in (skia.ColorGetR, skia.ColorGetG, skia.ColorGetB)))


def _tinted(color: int, look) -> int:
    """The electric flash: clothes blink towards a pale blue while the current runs through him."""
    return _mix(color, rgb("BFE6FF"), look.tint * 0.8) if look.tint else color


# ------------------------------------------------------------------ the hat (drawn in head space, or loose)

def hat_path() -> list:
    brim = smooth([(-200, -10), (-120, -34), (0, -42), (120, -34), (200, -10), (190, 8), (100, 0), (0, -2),
                   (-100, 0), (-190, 8)], tension=0.8)
    crown = smooth([(-92, -20), (-84, -96), (-46, -150), (-14, -178), (0, -186), (14, -178), (46, -150), (84, -96),
                    (92, -20)], tension=0.8)
    return [brim, crown]


def draw_hat(c, flex: float = 0.0) -> None:
    """The campaign hat, its band at the brim; ``flex`` bends the brim (secondary motion as it flies or lands)."""
    brim, crown = hat_path()
    c.save()
    c.scale(1.0, 1.0 + 0.12 * flex)
    shape(c, crown, C["hat"], shade=0.82)
    pinch = skia.Path()  # the crown's front pinch
    pinch.moveTo(-26, -150)
    pinch.quadTo(0, -120, 26, -150)
    stroke(c, pinch, tone(C["hat"], 0.6), 4.0)
    shape(c, smooth([(-90, -26), (-88, -56), (0, -62), (88, -56), (90, -26), (0, -22)], tension=0.5), C["band"],
          shade=0.85, line=3.5)
    shape(c, oval(0, -42, 15, 15), tone(C["hat"], 0.85), shade=0.8, line=3.0)
    shape(c, brim, C["hat"], shade=0.8)
    c.restore()


def _hat_on_head(c, look):
    if look.hat_on:
        c.save()
        c.translate(0, HEAD_TOP + 52)
        draw_hat(c)
        c.restore()


def _front(z: float):
    """A depth that jumps in front of the head (and hat) when the hands reach over it."""
    return lambda look: z + 30 if look.hands_front else z


def ranger() -> tuple[Rig, list[Part]]:
    """The rig and its parts; the far arm and leg first, the head and hat last. Each part's depth may depend on the
    frame (the hands come in front of the body when they cross it)."""
    parts = [
        Part("leg_r", 10, _thigh), Part("leg_l", 10, _thigh),
        Part("shin_r", 11, _shin("r")), Part("shin_l", 11, _shin("l")),
        Part("arm_r", 20, _upper_arm("r")), Part("arm_l", 20, _upper_arm("l")),
        Part("torso", 30, _torso),
        Part("fore_r", _front(40), _forearm), Part("fore_l", _front(40), _forearm),
        Part("hand_r", _front(42), _hand("r")), Part("hand_l", _front(42), _hand("l")),
        Part("neck", 44, _neck),
        Part("head", 50, _head), Part("head", 60, _hat_on_head),
    ]
    return Rig(BONES), parts
