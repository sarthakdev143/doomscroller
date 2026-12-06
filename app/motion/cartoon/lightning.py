"""The lightning scene in 2D: Roy the ranger casts, lightning strikes him on "lightning" (an x-ray flash, his hat
blown off, soot), his hair catches fire on "hair on fire", he slaps at it and ends deadpan. One continuous take,
every action keyed to the narration's words; the sound and the captions are lightning_mix's.

    python -m app.motion.cartoon.lightning OUT_DIR [--words WORDS.json --voice VOICE.wav] [--stills 0.4,2.4]

The narration is made here, on the CPU: LINE in the default narrator (worker.DEFAULT_VOICE, Kokoro am_michael), its
words timed by Whisper (worker.tts) and mapped onto the script (audio.align); --words/--voice reuse a made one (a
design review on a machine without the voice stack). Writes OUT_DIR/scene.mp4 (1080x1920, 24 fps),
OUT_DIR/lightning_25d.mp4 (with sound and captions), OUT_DIR/words.json and OUT_DIR/render.json (CPU seconds, the
narration's pace); with --stills only OUT_DIR/still_<t>.png at those times.

2.5D: the set is a multiplane (lake.LAYERS), each layer pushed, orbited and shaken by its depth, blurred and hazed by
its distance from the focus on him; he casts a soft sun shadow, then a hard one away from each flash.

The framing: full body for the cast, a push to knees-up, a punch-in to waist-up on the strike. Every push is anchored
just above his hat, so he grows downwards and his face never reaches the fixed caption line (CAPTION_LINE) above it.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import time
from pathlib import Path

import skia

from app.winproc import background_subprocess_kwargs

from .. import lightning_mix
from . import anim, fx, lake, paint
from .anim import Track
from .paint import fill, oval, rgb, shape, smooth, stroke
from .ranger import ANKLES, C, EXPRESSIONS, HEAD_TOP, Look, draw_hat, draw_skeleton, express, ranger
from .rig import Pose

FPS, W, H = 24, lake.W, lake.H
LINE = "The ranger was fishing when lightning hit him, and set his hair on fire."
FEET, SCALE = (430.0, 1880.0), 1.0  # where he stands on screen, and his size (character units to pixels)
CAPTION_LINE = 0.41  # the captions' fixed line here: in the sky, just over his hat (lightning_mix.finish)
ANCHOR = (430.0, 860.0)  # the push-in's fixed point: just above his hat, under the caption line
GROUND = 1500.0  # where loose props come to rest, on the bank just behind him (in shot through the push-in)
LEAD, TAIL = 0.5, 1.45  # the voice starts 0.5 s in; the reaction runs 1.45 s past the last word
ROD = 660.0  # rod length, character units
BOBBER_AT = (880.0, 1300.0)  # where the cast lands on the lake
HAT_MID = 80.0  # the hat's middle above its brim, character units
SHOULDER_L = (104.0, -478.0)  # the rod arm's shoulder at rest, character units
STORM = rgb("3C4660")  # the storm's light, multiplied over the whole frame


def beats(words: list) -> dict:
    t = lightning_mix.plan(words, LEAD, TAIL)
    t["strike"] = t["lightning"] + 0.04  # the bolt lands just as "lightning" begins
    t["out"] = t["fire_end"] + 0.5  # the last slap puts the fire out
    return t


def _root(sx: float = 1.0, sy: float = 1.0) -> skia.Matrix:
    m = skia.Matrix()
    m.preTranslate(*FEET)
    m.preScale(SCALE * sx, SCALE * sy)
    return m


def _to_screen(p) -> tuple:
    return FEET[0] + p[0] * SCALE, FEET[1] + p[1] * SCALE


class Scene:
    """Everything that moves, as functions of time keyed to the beats; the props' flights are simulated once
    (deterministic) when the scene is made."""

    def __init__(self, t: dict):
        self.t = t
        S, Hr, out, end = t["strike"], t["hair"], t["out"], t["end"]
        self.S, self.Hr, self.out, self.end = S, Hr, out, end
        self.rig, self.parts = ranger()
        # the cast, one-handed: the grip swings in an arc about the shoulder (angle deg, reach), the rod pitches
        # (deg, 0 = pointing right, -90 = up); a held anticipation, a fast whip, an overshoot that settles
        self.grip_angle = Track((0, 62), (0.2, 62), (0.55, -118, "inout"), (0.68, -118), (0.82, 12, "in"),
                                (1.15, 44, "back"))
        self.grip_reach = Track((0, 182), (0.55, 168), (0.82, 214, "in"), (1.15, 188, "back"))
        self.rod_angle = Track((0, -55), (0.2, -55), (0.55, -128, "inout"), (0.68, -130), (0.82, -14, "in"),
                               (1.15, -38, "back"))
        self.rod_flex = anim.spring(lambda x: self.rod_angle(x), end, FPS, stiffness=260, damping=11)
        self.free_arm = anim.spring(Track((0, 14), (0.2, 14), (0.55, 40), (0.82, -26, "in"), (1.15, 12, "back"),
                                          (S, 12)), end, FPS, stiffness=150, damping=10)
        self.hips = Track((0, (0.0, 0.0)), (0.2, (0.0, 0.0)), (0.55, (-16.0, 20.0)), (0.68, (-18.0, 22.0)),
                          (0.82, (18.0, -4.0), "in"), (1.15, (6.0, 6.0), "back"), (1.8, (0.0, 8.0)),
                          (S - 0.02, (0.0, 8.0)), (S + 0.05, (0.0, 34.0), "out"), (S + 0.16, (0.0, -14.0), "out"),
                          (S + 0.4, (0.0, 10.0)), (S + 0.7, (0.0, 4.0)))
        self.squash = Track((0, (1.0, 1.0)), (S, (1.0, 1.0)), (S + 0.05, (1.15, 0.84), "out"),
                            (S + 0.16, (0.9, 1.16), "out"), (S + 0.3, (1.04, 0.97)), (S + 0.46, (1.0, 1.0)))
        self.turn = Track((0, 0.55), (1.5, 0.55), (1.9, 0.3, "inout"), (S - 0.02, 0.3), (S + 0.06, 0.0, "out"),
                          (out + 0.2, 0.0), (out + 0.5, -0.12))
        # full body for the cast, a slow push to knees-up, punched in to waist-up by the strike, then a creep
        self.zoom = Track((0, 1.0), (1.2, 1.03), (S - 0.05, 1.28, "inout"), (S + 0.08, 1.46, "out"), (end, 1.52))
        self.pan = Track((0, 70.0), (end, -70.0))  # the slow orbit: the set slides past him
        # the push's fixed height: over his hat, then (the hat blown off) low enough that his hair, not the hat's
        # empty air, sits just under the caption line
        self.anchor_y = Track((0, ANCHOR[1]), (S, ANCHOR[1]), (S + 0.08, 1340.0, "out"))
        self.grade = Track((0, 0.0), (0.4, 0.04), (S - 0.05, 0.42, "in"), (S + 0.6, 0.3), (end, 0.06))
        self.storm = Track((0, 0.1), (S, 1.0), (end, 0.75))
        self.fire = Track((0, 0.0), (Hr, 0.0), (Hr + 0.22, 1.0, "back"), (Hr + 0.8, 0.9), (out - 0.5, 0.55),
                          (out, 0.0, "in"))
        self.slaps = (Hr + 0.4, out)
        self.hat_flight = self._fly(self._hat_start(S), (-110, -2900), flips=-1)
        self.rod_flight = self._fly(_to_screen(self._grip(S)), (420, -900), flips=1)
        self.puffs = ([(out + k * 0.07, 0, 0, 30 + 7 * k, (-1) ** k * 0.4) for k in range(4)]
                      + [(out + 0.5 + k * 0.45, 0, 0, 18, 0.25) for k in range(4)]
                      + [(S + 0.3 + k * 0.28, 0, 0, 16, (-1) ** k * 0.3) for k in range(5)])

    def _grip(self, t: float) -> tuple:
        a, r = math.radians(self.grip_angle(t)), self.grip_reach(t)
        hx, hy = self.hips(t) if t < self.S else (0.0, 0.0)
        return SHOULDER_L[0] + hx + math.cos(a) * r, SHOULDER_L[1] + hy + math.sin(a) * r

    def _frame(self, track, t):
        return track[min(len(track) - 1, max(0, int(t * FPS)))]

    # ---------------------------------------------------------------- the face

    def look(self, t: float) -> Look:
        S, Hr, out = self.S, self.Hr, self.out
        if t < S:
            face = dict(EXPRESSIONS["calm"])
            gaze = (0.8, 0.3) if 0.75 < t < 1.6 else (0.1, 0.0)
        elif t < S + 0.6:
            face, gaze = dict(EXPRESSIONS["shock"]), (0.0, 0.0)
        elif t < Hr + 0.12:
            face = express("shock", "deadpan", anim.ease_in_out((t - S - 0.6) / 0.5) * 0.45)
            gaze = (0.0, 0.0)
        elif t < Hr + 0.3:
            face, gaze = express("shock", "panic", (t - Hr - 0.12) / 0.18), (0.0, -1.0)
        elif t < out + 0.1:
            face = dict(EXPRESSIONS["panic"])
            gaze = (0.35 * math.sin(t * 23), -0.6)
        else:
            face = express("panic", "deadpan", anim.ease_out((t - out - 0.1) / 0.3))
            gaze = (0.0, 0.0)
        lids = face.pop("lids")
        for blink in (1.7, S + 0.95, S + 1.55, self.end - 0.55):  # slow blinks: shut over 0.08 s, open over 0.12 s
            lids = max(lids, anim.pulse(t, blink, 0.08, 0.12))
        electric = S <= t < S + 0.5
        return Look(**face, lids=lids, gaze=gaze, turn=self.turn(t), hat_on=t < S + 0.03,
                    hair="neat" if t < S + 0.03 else "frazzled",
                    hair_burnt=anim.clamp((t - Hr) / (out - Hr)) if t > Hr else 0.0,
                    soot=anim.ease_out((t - S - 0.04) / 0.25) if t > S else 0.0,
                    tint=(1.0 if int((t - S) * 16) % 2 == 0 else 0.3) * (1 - (t - S) / 0.5) if electric else 0.0,
                    sway=12 * anim.noise(t, 2, 2.0),
                    hand_r="open", hand_l="grip" if t < S else "open",
                    hands_front=self.slaps[0] <= t < out + 0.15)

    def xray(self, t: float) -> bool:
        """The cartoon x-ray flicker on the thunder crack: skeleton two frames, him two frames, three times over."""
        k = int((t - self.S) * FPS)
        return 0 <= t - self.S and k < 10 and (k // 2) % 2 == 0

    # ---------------------------------------------------------------- the body

    def pose(self, t: float) -> tuple[Pose, skia.Matrix]:
        S, out = self.S, self.out
        p = Pose()
        breathe = math.sin(2 * math.pi * t / 3.0)
        p.scale["torso"] = (1.0, 1.0 + 0.012 * breathe)
        p.rot["head"] = 2.5 * anim.noise(t, 1, 0.8)
        hx, hy = self.hips(t)
        hx += 4 * anim.noise(t, 9, 0.6)  # idle weight shift
        if t < S:  # leaning into the cast with the hips
            p.rot["torso"] = Track((0, 2), (0.2, 2), (0.55, -7), (0.82, 7, "in"), (1.2, 2, "back"))(t)
        elif t < S + 0.6:
            p.rot["torso"] = 4 * anim.noise(t * 6, 4, 3.0) * (1 - (t - S) / 0.6)
            p.shift["neck"] = (0.0, -14 * anim.pulse(t, S, 0.05, 0.3))
        elif self.slaps[0] <= t < out:
            hy += 22 * abs(math.sin((t - self.slaps[0]) * math.pi * 5.5))  # knees pumping
            p.rot["head"] += 6 * math.sin(t * 31)
            p.rot["torso"] = 3 * math.sin(t * 15)
        elif t >= out + 0.1:
            p.rot["head"] += Track((out + 0.1, 0), (out + 0.5, 4))(t)
            hy += Track((out, 0), (out + 0.4, 10, "back"))(t)  # a deflated sag
        T = self.turn(t)
        p.shift["hips"] = (hx, hy)
        p.shift["arm_l"] = (-T * 20, 0.0)  # the far shoulder tucks in as he turns
        p.shift["arm_r"] = (-T * 8, 0.0)
        sx, sy = self.squash(t)
        root = _root(sx, sy)
        self._legs(p, root)
        self._arms(t, p, root)
        return p, root

    def _legs(self, p: Pose, root: skia.Matrix) -> None:
        """The feet stay planted wherever the hips go: seen from the front the knees bend towards the camera, so the
        legs aim at the boots and foreshorten (never bowing out); the boots stay flat and full size."""
        reach = self.rig.bones["leg_r"].length + self.rig.bones["shin_r"].length
        for side in "rl":
            leg = f"leg_{side}"
            p.rot[leg] = p.rot[f"shin_{side}"] = 0.0
            p.scale.pop(leg, None)
            inv = skia.Matrix()
            self.rig.matrices(root, p)[leg].invert(inv)
            dx, dy = inv.mapXY(*_to_screen(ANKLES[side]))
            k = min(1.0, math.hypot(dx, dy) / reach)
            p.rot[leg] = math.degrees(math.atan2(dy, dx)) - 90
            p.scale[leg] = (1.0, k)
            p.rot[f"foot_{side}"] = -p.rot[leg]
            p.scale[f"foot_{side}"] = (1.0, 1 / k)

    def _arms(self, t: float, p: Pose, root: skia.Matrix) -> None:
        S, out = self.S, self.out
        if t < S:  # the rod hand on its arc; the free arm counter-swings, a beat behind
            self.rig.ik("arm_l", "fore_l", _to_screen(self._grip(t)), root, p, bend=-1)
            p.rot["arm_r"] = self._frame(self.free_arm, t)
            p.rot["fore_r"] = 10 + 0.4 * self._frame(self.free_arm, t)
            return
        shock = {"arm_r": 148, "fore_r": 32, "arm_l": -148, "fore_l": -32}
        down = {"arm_r": 14, "fore_r": 8, "arm_l": -14, "fore_l": -8}
        tremble = 6 * anim.noise(t * 9, 6, 3.0)
        if t < S + 0.5:  # flung up stiff: the shock pose, overshooting, held, trembling
            u = anim.back_out((t - S) / 0.12)
            for b, v in shock.items():
                p.rot[b] = v * u + tremble
        elif t < self.slaps[0]:  # dazed: the arms sink, still trembling
            u = anim.ease_in_out((t - S - 0.5) / 0.9)
            for b in shock:
                p.rot[b] = shock[b] + (down[b] - shock[b]) * u + tremble * (1 - u)
        elif t < out:
            self._slap(t, p, root)
        else:  # deadpan: the arms drop from the last slap to his sides, the left a beat after the right
            last = Pose(shift=dict(p.shift))
            self._slap(out, last, root)
            for b in down:
                lag = 0.08 if b.endswith("_l") else 0.0
                u = anim.ease_out((t - out - lag) / 0.3)
                p.rot[b] = last.rot[b] + (down[b] - last.rot[b]) * u

    def _slap(self, t: float, p: Pose, root: skia.Matrix) -> None:
        """Slapping at the flames: each hand snaps down onto his hair for a few frames and flies back out and up,
        the two out of step, so his panicked face stays in view."""
        hy = p.shift.get("hips", (0, 0))[1]
        for side, phase in (("r", 0.0), ("l", 0.5)):
            u = ((t - self.slaps[0]) * 2.6 + phase) % 1.0
            hit = anim.pulse(u, 0.0, 0.12, 0.25)  # down fast, back out
            sx = -1 if side == "r" else 1
            out_pt, on_hair = (sx * 230, -930 + hy), (sx * 50, -830 + hy)
            target = (out_pt[0] + (on_hair[0] - out_pt[0]) * hit, out_pt[1] + (on_hair[1] - out_pt[1]) * hit)
            self.rig.ik(f"arm_{side}", f"fore_{side}", _to_screen(target), root, p, bend=-sx)

    # ---------------------------------------------------------------- props

    def _hat_start(self, t: float) -> tuple:
        """Where the hat sits at ``t``: on the head as it really is then (stretched by the jolt), not at rest."""
        pose, root = self.pose(t)
        return tuple(self.rig.matrices(root, pose)["head"].mapXY(0, HEAD_TOP + 52))

    def _fly(self, start, velocity, flips: int):
        """A thrown prop from the strike on: (x, y, angle, flex) per frame. It flies under gravity, turns ``flips``
        whole turns by the time it lands, lands flat on the bank and stays there (flex: the squash of landing)."""
        x, y = start
        vx, vy = velocity
        pts, dt = [], 1 / FPS
        for _ in range(int((self.end - self.S) * FPS) + 2):
            pts.append((x, y))
            if y < GROUND or vy < 0:
                vy += 3000 * dt
                x, y = x + vx * dt, min(GROUND, y + vy * dt)
                if y >= GROUND:
                    vx = vy = 0.0
        land = next((k for k, (_, y) in enumerate(pts) if y >= GROUND), len(pts) - 1)
        out = []
        for k, (x, y) in enumerate(pts):
            u = min(1.0, k / max(land, 1))
            flex = anim.pulse(k / FPS, land / FPS, 0.04, 0.25) if k >= land else 0.0
            out.append((x, y, 360 * flips * anim.ease_out(u), flex))
        return out

    def rod(self, t: float):
        """The rod's butt on screen, its pitch (radians) and the tip's lag (flex)."""
        if t < self.S:
            gx, gy = self._grip(t)
            a = math.radians(self.rod_angle(t))
            lag = math.radians(self._frame(self.rod_flex, t)) - a
            return _to_screen((gx - math.cos(a) * 70, gy - math.sin(a) * 70)), a, lag
        x, y, ang, _ = self._frame(self.rod_flight, t - self.S)
        a = math.radians(-40 + ang * 0.25)
        return (x - math.cos(a) * 70 * SCALE, y - math.sin(a) * 70 * SCALE), a, 0.0

    def draw_rod(self, c, t: float) -> tuple:
        (bx, by), a, lag = self.rod(t)
        ln = ROD * SCALE
        tip = (bx + math.cos(a + lag * 0.5) * ln, by + math.sin(a + lag * 0.5) * ln)
        mid = (bx + math.cos(a) * ln * 0.55 - math.sin(a) * lag * ln * 0.35,
               by + math.sin(a) * ln * 0.55 + math.cos(a) * lag * ln * 0.35)
        p = skia.Path()
        p.moveTo(bx, by)
        p.quadTo(*mid, *tip)
        stroke(c, p, rgb("4A2B17"), 12)
        stroke(c, p, rgb("8A5A33"), 6)
        handle = skia.Path()
        handle.moveTo(bx, by)
        handle.lineTo(bx + math.cos(a) * 150 * SCALE, by + math.sin(a) * 150 * SCALE)
        stroke(c, handle, rgb("3A2414"), 18)
        stroke(c, handle, rgb("C99A5B"), 11)
        reel = (bx + math.cos(a) * 50 * SCALE, by + math.sin(a) * 50 * SCALE)
        shape(c, oval(reel[0] + 8, reel[1] + 12, 15, 15), rgb("B8BEC4"), shade=0.8, line=4)
        return tip

    def bobber(self, t: float, tip) -> tuple:
        if t < 0.82:
            return tip
        u = anim.clamp((t - 0.82) / 0.5)
        if u < 1:
            return (tip[0] + (BOBBER_AT[0] - tip[0]) * u,
                    tip[1] + (BOBBER_AT[1] - tip[1]) * u - 240 * math.sin(math.pi * u))
        return BOBBER_AT[0], BOBBER_AT[1] + 4 * math.sin(t * 3.1)

    def draw_line(self, c, t: float, tip) -> None:
        bx, by = self.bobber(t, tip)
        p = skia.Path()
        p.moveTo(*tip)
        p.quadTo((tip[0] + bx) / 2, max(tip[1], by) + (60 if t > 1.32 else 16), bx, by)
        stroke(c, p, rgb("FFFFFF", 0.85), 2.5)
        if t >= 1.32:
            fill(c, oval(bx, by + 6, 18, 5), rgb("1E6E9E", 0.5))
        shape(c, oval(bx, by - 6, 12, 12), rgb("E8423A"), shade=0.8, line=3.5)
        fill(c, smooth([(bx - 12, by - 6), (bx + 12, by - 6), (bx + 8, by - 15), (bx - 8, by - 15)], tension=0.5),
             rgb("FFFFFF"))

    def draw_hat_loose(self, c, t: float) -> None:
        x, y, ang, flex = self._frame(self.hat_flight, t - self.S)
        c.save()
        c.translate(x, y - HAT_MID * SCALE)  # it tumbles about its own middle, not the brim
        c.rotate(ang)
        c.scale(SCALE, SCALE)
        c.translate(0, HAT_MID)
        draw_hat(c, flex)
        c.restore()

    # ---------------------------------------------------------------- one frame

    @staticmethod
    def _layer(c, cam, layer, depth: float, t: float, st: dict) -> None:
        """One plane of the multiplane: placed by its depth, out of focus by its distance from him (a little for the
        far set, a lot for the foreground right at the lens) and hazed by distance (the air between). Out of focus
        is drawn small and scaled up smoothly: the blur for a sixteenth of a full-frame blur's cost."""
        shrink = round(1 + 4 * max(0.0, 0.8 - depth) + 12 * max(0.0, depth - 1.2))  # 1 = in focus
        haze = 0.5 * max(0.0, 0.7 - depth)
        if shrink == 1:
            c.save()
            cam.apply(c, depth)
            layer(c, t, st)
            c.restore()
            return
        small = skia.Surface(W // shrink, H // shrink)
        sc = small.getCanvas()
        sc.scale(1 / shrink, 1 / shrink)
        cam.apply(sc, depth)
        layer(sc, t, st)
        if haze:
            sc.drawPaint(skia.Paint(Color=paint.tone(lake.P["sky_low"], 1.0, alpha=haze),
                                    BlendMode=skia.BlendMode.kSrcATop))
        c.drawImageRect(small.makeImageSnapshot(), skia.Rect.MakeWH(W, H),
                        skia.SamplingOptions(skia.FilterMode.kLinear))

    def _cast_shadow(self, c, cam, mats, look, alpha: float, skew: float, length: float) -> None:
        """His silhouette laid down from his feet across the bank behind him, away from the light (front right; in
        front of him it would fall out of the frame): drawn small and scaled up, which softens its edge."""
        if alpha < 0.02:
            return
        small = skia.Surface(W // 3, H // 3)
        sc = small.getCanvas()
        sc.scale(1 / 3, 1 / 3)
        cam.apply(sc, 1.0)
        sc.concat(skia.Matrix.MakeAll(1, skew, -skew * FEET[1], 0, length, FEET[1] * (1 - length), 0, 0, 1))
        paint.XRAY = (rgb("1F3A1A"), rgb("1F3A1A"))
        self.rig.draw(sc, self.parts, mats, look)
        paint.XRAY = None
        c.save()
        c.resetMatrix()
        c.drawImageRect(small.makeImageSnapshot(), skia.Rect.MakeWH(W, H), skia.SamplingOptions(skia.FilterMode.kLinear),
                        skia.Paint(Alphaf=alpha))
        c.restore()

    def draw(self, c, t: float) -> None:
        S = self.S
        st = {"storm": self.storm(t),
              "ripples": [(BOBBER_AT[0], BOBBER_AT[1] + 6, t - 1.32)] if t > 1.32 else []}
        cam = fx.Camera(self.zoom(t), (ANCHOR[0], self.anchor_y(t)), fx.shake(t, S, 34.0), (self.pan(t), 0.0))
        for layer, depth in lake.LAYERS:
            self._layer(c, cam, layer, depth, t, st)
        c.save()
        cam.apply(c, 1.0)
        look = self.look(t)
        pose, root = self.pose(t)
        mats = self.rig.matrices(root, pose)
        flash = self._flash(t)
        if flash > 0.05:  # each flash throws a hard, long shadow away from the bolt
            self._cast_shadow(c, cam, mats, look, 0.5 * min(1.0, flash), 0.9, 0.4)
        else:  # the low sun's soft shadow, gone as the storm takes the light
            self._cast_shadow(c, cam, mats, look, 0.3 * (1 - anim.clamp(st["storm"])), 0.6, 0.28)
        fill(c, oval(FEET[0], FEET[1] + 4, 150, 24), rgb("1F3A1A", 0.3), blur=8)  # the soft pool under him
        for side in "rl":  # contact shadows where the boots meet the grass
            sole = mats[f"foot_{side}"].mapXY(0, 24)
            fill(c, oval(sole.x(), sole.y() + 2, 54, 11), rgb("1F3A1A", 0.45), blur=3)
        hat_x, hat_y, _, _ = self._frame(self.hat_flight, t - S)
        _, before_y, _, _ = self._frame(self.hat_flight, t - S - 1 / FPS)
        behind = t >= S + 0.03 and hat_y >= before_y  # coming down (or landed): it falls behind him, not across him
        if t >= S + 0.03:  # the hat's contact shadow, gathering as it comes down
            near = anim.clamp(1 - (GROUND - hat_y) / 500)
            fill(c, oval(hat_x, GROUND + 6, 150 * (0.6 + 0.4 * near), 18), rgb("1F3A1A", 0.4 * near), blur=5)
        if behind:
            self.draw_hat_loose(c, t)
        held = t < S
        if not held:
            self.draw_line(c, t, self.draw_rod(c, t))
        xray = self.xray(t)
        paint.XRAY = (C["xray"], C["xray_line"]) if xray else None
        depth = {id(p): p.z(look) if callable(p.z) else p.z for p in self.parts}
        self.rig.draw(c, [p for p in self.parts if depth[id(p)] < 41], mats, look)  # the held rod goes between the
        if held:  # forearms and the hand that grips it
            self.draw_line(c, t, self.draw_rod(c, t))
        self.rig.draw(c, [p for p in self.parts if depth[id(p)] >= 41], mats, look)
        paint.XRAY = None
        if xray:
            draw_skeleton(c, mats, look)
        top = mats["head"].mapXY(0, HEAD_TOP - 20)
        fx.flames(c, top.x(), top.y() + 30, 150 * SCALE, t, self.fire(t), seed=3)
        if t >= S + 0.03 and not behind:  # rising off his head, in front
            self.draw_hat_loose(c, t)
        if S <= t < S + 0.5 and not xray:
            mid = mats["torso"].mapXY(0, -120)
            fx.crackle(c, mid.x(), mid.y(), 280 * SCALE, t, 1)
        fx.smoke(c, [(born, top.x(), top.y(), size, drift) for born, _, _, size, drift in self.puffs], t)
        hat_top = self.hat_flight[0][:2]
        for start, seed in ((S - 0.04, 11), (S + 0.08, 12)):  # two strokes of the bolt, the second reshaped
            if start <= t < start + 0.08:
                fx.glow(c, hat_top[0], hat_top[1], 240, rgb("CFEAFF", 0.8))
                fx.bolt(c, (hat_top[0] + 200, -700), hat_top, seed)
        c.restore()
        for layer, depth in lake.FRONT:
            self._layer(c, cam, layer, depth, t, st)
        fx.grade(c, W, H, STORM, self.grade(t))
        fx.flash(c, W, H, flash)

    def _flash(self, t: float) -> float:
        """The two strokes of the bolt lighting the frame."""
        return anim.pulse(t, self.S - 0.04, 0.03, 0.12) + 0.6 * anim.pulse(t, self.S + 0.08, 0.03, 0.2)


def render(words: list, out: Path, stills: list | None = None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    scene = Scene(beats(words))
    surface = skia.Surface(W, H)
    c = surface.getCanvas()

    def frame(t):
        c.clear(skia.ColorWHITE)
        scene.draw(c, t)
        return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)

    if stills:
        for t in stills:
            skia.Image.fromarray(frame(t), colorType=skia.kRGBA_8888_ColorType).save(str(out / f"still_{t:.2f}.png"))
        return {}
    n = round(scene.end * FPS)
    started, cpu = time.time(), time.process_time()
    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{H}",
                            "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p",
                            str(out / "scene.mp4")], stdin=subprocess.PIPE, **background_subprocess_kwargs(low_priority=True))
    for i in range(n):
        enc.stdin.write(frame(i / FPS).tobytes())
    enc.stdin.close()
    if enc.wait():
        raise RuntimeError("ffmpeg could not encode the scene")
    report = {"frames": n, "seconds": round(n / FPS, 3), "draw_cpu_s": round(time.process_time() - cpu, 1),
              "wall_s": round(time.time() - started, 1)}
    report["cpu_s_per_video_s"] = round(report["draw_cpu_s"] / report["seconds"], 2)
    (out / "render.json").write_text(json.dumps(report, indent=1))
    return report


def narrate(out: Path) -> tuple[Path, list, dict]:
    """LINE spoken by the default narrator on the CPU and timed by Whisper: -> the wav, the script's words with
    their times, and the pace."""
    import os

    from .. import audio, pipeline, worker
    os.environ.setdefault("MOTION_CACHE", str(out / "cache"))  # the voice model, beside the music and foley
    said = worker.tts({"cache": str(pipeline._cache()), "voice": worker.DEFAULT_VOICE["en"], "lines": [LINE],
                       "out_dir": str(out / "voice")})
    timed, anchored = audio.align(LINE, (said["heard"] or [None])[0], said["durations"][0])
    words = [[w.text, w.start, w.end] for w in timed]
    (out / "words.json").write_text(json.dumps(words))
    spoken = words[-1][2] - words[0][1]
    return out / "voice" / "line00.wav", words, {"voice": said["voice"], "anchored": round(anchored, 2),
                                                 "spoken_s": round(spoken, 2),
                                                 "words_per_s": round(len(words) / spoken, 2)}


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    if "--words" in sys.argv:
        words = json.loads(Path(sys.argv[sys.argv.index("--words") + 1]).read_text(encoding="utf-8"))
        voice, pace = Path(sys.argv[sys.argv.index("--voice") + 1]) if "--voice" in sys.argv else None, {}
    else:
        voice, words, pace = narrate(out)
    if "--stills" in sys.argv:
        render(words, out, [float(x) for x in sys.argv[sys.argv.index("--stills") + 1].split(",")])
    else:
        report = {**render(words, out), "narration": pace}
        (out / "render.json").write_text(json.dumps(report, indent=1))
        print(json.dumps(report))
        print(lightning_mix.finish(out, voice, words, out / "lightning_25d.mp4", out / "cache", beats(words),
                                   CAPTION_LINE))
