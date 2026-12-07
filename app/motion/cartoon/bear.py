"""The black bear: a cartoon bear standing on its hind legs, as a bone rig with the ranger's bone names (so the same
pose code moves it): a pear-shaped body with a lighter belly, a round head with ears and a muzzle, thick arms with
clawed paws, short legs. Its face reads the ranger's Look (brows, lids, pupils, gaze, mouth).

Character units: about 950 tall standing, feet at (0, 0), up is -y.
"""
from __future__ import annotations

import math

import skia

from . import paint
from .paint import fill, oval, rgb, shape, smooth, stroke, tone
from .rig import Bone, Part, Rig

C = {"fur": rgb("5A3A22"), "fur_dark": rgb("40291A"), "muzzle": rgb("C9A27A"), "nose": rgb("21140C"),
     "white": rgb("FFFFFF"), "pupil": rgb("1C120C"), "claw": rgb("EFE6D6"), "mouth": rgb("6E2328")}

BONES = [
    Bone("root", None, 0, 0),
    Bone("hips", "root", 0, -220),
    Bone("torso", "hips", 0, 0),
    Bone("neck", "torso", 0, -330),
    Bone("head", "neck", 0, -10),
    Bone("arm_r", "torso", -150, -270, 0, 120), Bone("fore_r", "arm_r", 0, 120, 0, 110), Bone("hand_r", "fore_r", 0, 110),
    Bone("arm_l", "torso", 150, -270, 0, 120), Bone("fore_l", "arm_l", 0, 120, 0, 110), Bone("hand_l", "fore_l", 0, 110),
    Bone("leg_r", "hips", -78, 0, 0, 115), Bone("shin_r", "leg_r", 0, 115, 0, 95), Bone("foot_r", "shin_r", 0, 95),
    Bone("leg_l", "hips", 78, 0, 0, 115), Bone("shin_l", "leg_l", 0, 115, 0, 95), Bone("foot_l", "shin_l", 0, 95),
]
ANKLES = {"r": (-78.0, -10.0), "l": (78.0, -10.0)}
HEAD_TOP = -300


def _body(c, look):
    T = look.turn
    body = smooth([(x + T * 14 * (1 + y / 330), y) for x, y in (
        (-120, -340), (-175, -280), (-205, -170), (-195, -60), (-140, 18), (0, 34), (140, 18), (195, -60),
        (205, -170), (175, -280), (120, -340), (0, -356))])
    shape(c, body, C["fur"])
    if paint.XRAY:
        return
    shape(c, oval(T * 40, -120, 118, 130), C["muzzle"], shade=0.86, line=0)  # the belly
    for k in range(5):  # tufts of fur along the flanks
        y = -300 + k * 60
        for sx in (-1, 1):
            tuft = skia.Path()
            tuft.moveTo(sx * (178 + 10 * math.sin(k)), y)
            tuft.lineTo(sx * 196, y + 18)
            stroke(c, tuft, C["fur_dark"], 5)


def _limb(length: float, width: float):
    def draw(c, look):
        shape(c, smooth([(-width, -16), (width, -16), (width * 1.05, length * 0.5), (width * 0.9, length + 10),
                         (-width * 0.9, length + 10), (-width * 1.05, length * 0.5)]), C["fur"])
    return draw


def _paw(c, look):
    shape(c, oval(0, 26, 46, 38), C["fur"], shade=0.85)
    if not paint.XRAY:
        for x in (-24, -8, 8, 24):  # claws
            claw = skia.Path()
            claw.moveTo(x, 54)
            claw.quadTo(x + 3, 70, x - 2, 80)
            stroke(c, claw, C["claw"], 6)


def _foot(c, look):
    shape(c, smooth([(-46, -20), (46, -20), (60, 14), (0, 26), (-60, 14)], tension=0.8), C["fur_dark"], shade=0.9)


def _head(c, look):
    T = look.turn
    for sx in (-1, 1):  # ears
        ex = sx * 112 + T * 30
        shape(c, oval(ex, -258, 50, 48), C["fur"])
        if not paint.XRAY:
            fill(c, oval(ex, -254, 26, 24), C["muzzle"])
    head = smooth([(x + T * 20 * (1 + y / 280), y) for x, y in (
        (0, -2), (-90, -24), (-150, -90), (-160, -170), (-130, -250), (-60, -292), (0, -298), (60, -292),
        (130, -250), (160, -170), (150, -90), (90, -24))])
    shape(c, head, C["fur"])
    if paint.XRAY:
        return
    mx = T * 56
    shape(c, oval(mx, -84, 84, 62), C["muzzle"], shade=0.86, line=4.0)
    shape(c, oval(mx, -116, 34, 24), C["nose"], shade=0.7, line=0)
    fill(c, oval(mx - 10, -124, 10, 6), rgb("FFFFFF", 0.5))
    h = 40 * look.mouth_open
    if h > 3:
        fill(c, oval(mx, -58 + h / 2, 36, h / 2 + 4), C["mouth"])
        for x in (-20, 20):  # fangs
            fang = skia.Path()
            fang.moveTo(mx + x - 7, -60)
            fang.lineTo(mx + x, -42)
            fang.lineTo(mx + x + 7, -60)
            fill(c, fang, C["claw"])
    else:
        grin = skia.Path()
        grin.moveTo(mx - 34, -60 - 8 * look.smile)
        grin.quadTo(mx, -48 + 10 * look.smile, mx + 34, -60 - 8 * look.smile)
        stroke(c, grin, C["nose"], 5)
    for sx in (-1, 1):
        k = 1 - 0.3 * max(0.0, sx * T)
        cx, cy, r = sx * 58 + T * 40, -176, 22 + 10 * (1 - look.pupil)  # wide eyes when scared
        fill(c, oval(cx, cy, r * k, r), C["white"])
        fill(c, oval(cx + look.gaze[0] * 6, cy + 3, 11 * k, 12), C["pupil"])
        stroke(c, oval(cx, cy, r * k, r), tone(C["fur"], 0.5), 3.5)
        brow = skia.Path()  # a heavy brow: + tilt lifts the inner end (worried), - lowers it (greedy, cross)
        brow.moveTo(cx - sx * 26, cy - 34 - look.brow_raise - look.brow_tilt * 0.6)  # the inner end
        brow.lineTo(cx + sx * 24, cy - 34 - look.brow_raise + look.brow_tilt * 0.4)
        stroke(c, brow, C["fur_dark"], 11)


def bear() -> tuple[Rig, list[Part]]:
    parts = [
        Part("leg_r", 10, _limb(115, 46)), Part("leg_l", 10, _limb(115, 46)),
        Part("shin_r", 11, _limb(95, 42)), Part("shin_l", 11, _limb(95, 42)),
        Part("foot_r", 12, _foot), Part("foot_l", 12, _foot),
        Part("torso", 30, _body),
        Part("arm_r", 35, _limb(120, 40)), Part("arm_l", 35, _limb(120, 40)),
        Part("fore_r", 40, _limb(110, 36)), Part("fore_l", 40, _limb(110, 36)),
        Part("hand_r", 42, _paw), Part("hand_l", 42, _paw),
        Part("head", 50, _head),
    ]
    return Rig(BONES), parts
