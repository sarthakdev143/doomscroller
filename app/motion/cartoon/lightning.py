"""The lightning scene in 2D: Roy the ranger casts, lightning strikes him on "lightning", his hat flies off, his hair
catches fire on "hair on fire", he slaps it out and ends deadpan. One continuous take, every action keyed to the
narration's words; the sound and the captions are lightning_mix's (the same as the other versions of this scene).

    python -m app.motion.cartoon.lightning WORDS.json VOICE.wav OUT_DIR [--stills 0.4,2.4,5.0]

Writes OUT_DIR/scene.mp4 (1080x1920, 24 fps), OUT_DIR/lightning_2d.mp4 (with sound and captions) and
OUT_DIR/render.json (CPU seconds); with --stills only OUT_DIR/still_<t>.png at those times (design review).
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import time
from pathlib import Path

import skia

from .. import lightning_mix
from . import anim, fx, lake
from .anim import Track
from .paint import fill, oval, rgb, shape, smooth, stroke
from .ranger import CHIN, EXPRESSIONS, HEAD_TOP, Look, draw_hat, express, ranger
from .rig import Pose

FPS, W, H = 24, lake.W, lake.H
FEET, SCALE = (450.0, 1498.0), 1.3  # where he stands on screen, and his size (character units to pixels)
GROUND = 1590.0  # where loose props come to rest on the bank
LEAD, TAIL = 0.5, 1.45  # the voice starts 0.5 s in; the reaction runs 1.45 s past the last word
ROD = 640.0  # rod length, character units
BOBBER_AT = (905.0, 1262.0)  # where the cast lands on the lake
HAT_MID = 80.0  # the hat's middle above its brim, character units


def beats(words: list) -> dict:
    t = lightning_mix.plan(words, LEAD, TAIL)
    t["strike"] = t["lightning"] + 0.04  # the bolt lands just as "lightning" begins
    t["out"] = t["fire_end"] + 0.5  # the last slap puts the fire out
    return t


def _root(sx: float = 1.0, sy: float = 1.0, dy: float = 0.0) -> skia.Matrix:
    m = skia.Matrix()
    m.preTranslate(FEET[0], FEET[1] + dy)
    m.preScale(SCALE * sx, SCALE * sy)
    return m


def _to_screen(p) -> tuple:
    return FEET[0] + p[0] * SCALE, FEET[1] + p[1] * SCALE


class Scene:
    """Everything that moves, as functions of time keyed to the beats; ``look(t)``, ``pose(t)`` and the props are
    pure, the props' flights are simulated once (deterministic) when the scene is made."""

    def __init__(self, t: dict):
        self.t = t
        S, Hr, out, end = t["strike"], t["hair"], t["out"], t["end"]
        self.S, self.Hr, self.out, self.end = S, Hr, out, end
        self.rig, self.parts = ranger()
        # the cast: rod angle (deg, screen, 0 = pointing right, -90 = up) and the lower grip (character units)
        self.rod_angle = Track((0, -58), (0.25, -60), (0.62, -112, "inout"), (0.8, -20, "in"), (1.1, -38, "back"))
        self.grip = Track((0, (52, -338)), (0.25, (52, -338)), (0.62, (30, -420)), (0.8, (70, -352), "in"),
                          (1.1, (56, -340), "back"))
        self.rod_flex = anim.spring(lambda x: self._rod_angle_calm(x), end, FPS, stiffness=260, damping=11)
        self.squash = Track((0, (1.0, 1.0)), (S, (1.0, 1.0)), (S + 0.05, (1.16, 0.82), "out"),
                            (S + 0.15, (0.88, 1.2), "out"), (S + 0.3, (1.05, 0.96)), (S + 0.46, (1.0, 1.0)))
        self.zoom = Track((0, 1.0), (S - 0.3, 1.06), (S + 0.6, 1.1), (Hr, 1.14), (end, 1.22))
        self.storm = Track((0, 0.0), (S, 1.0), (end, 0.8))
        self.fire = Track((0, 0.0), (Hr, 0.0), (Hr + 0.25, 1.0, "back"), (Hr + 0.9, 0.9), (out - 0.45, 0.55),
                          (out, 0.0, "in"))
        self.slaps = (Hr + 0.35, out)
        # up out of the frame, then down onto the bank at his left, in shot (it lands during the slaps)
        self.hat_flight = self._fly(self._hat_start(), (-120, -2800), -560, bounce=0.3)
        self.rod_flight = self._fly(_to_screen(self.grip(S)), (520, -950), 560, bounce=0.25)
        self.puffs = ([(out + k * 0.07, 0, 0, 34 + 8 * k, (-1) ** k * 0.4) for k in range(4)]
                      + [(out + 0.5 + k * 0.45, 0, 0, 20, 0.25) for k in range(4)]
                      + [(S + 0.35 + k * 0.3, 0, 0, 18, (-1) ** k * 0.3) for k in range(3)])

    # ---------------------------------------------------------------- the body

    def _rod_angle_calm(self, x: float) -> float:
        return self.rod_angle(x) + 2.5 * anim.noise(x, 5, 1.2)

    def look(self, t: float) -> Look:
        S, Hr, out = self.S, self.Hr, self.out
        if t < S:
            face = dict(EXPRESSIONS["calm"])
            gaze = (0.7, 0.35) if 0.7 < t < 1.7 else (0.1, 0.0)
        elif t < S + 0.6:
            face, gaze = dict(EXPRESSIONS["shock"]), (0.0, 0.0)
        elif t < Hr + 0.15:
            face = express("shock", "deadpan", anim.ease_in_out((t - S - 0.6) / 0.5) * 0.45)
            gaze = (0.0, 0.0)
        elif t < Hr + 0.3:
            face, gaze = express("shock", "panic", (t - Hr - 0.15) / 0.15), (0.0, -1.0)
        elif t < out + 0.1:
            face = dict(EXPRESSIONS["panic"])
            gaze = (0.3 * math.sin(t * 23), -0.8)
        else:
            face = express("panic", "deadpan", anim.ease_out((t - out - 0.1) / 0.3))
            gaze = (0.0, 0.0)
        lids = face.pop("lids")
        for blink in (1.75, S + 0.95, S + 1.55, self.end - 0.55):  # slow blinks: shut over 0.08 s, open over 0.12 s
            lids = max(lids, anim.pulse(t, blink, 0.08, 0.12))
        electric = S <= t < S + 0.5
        return Look(**face, lids=lids, gaze=gaze, hat_on=t < S + 0.03,
                    hair="neat" if t < S + 0.03 else "frazzled",
                    hair_burnt=anim.clamp((t - Hr) / (out - Hr)) if t > Hr else 0.0,
                    tint=(1.0 if int((t - S) * 16) % 2 == 0 else 0.3) * (1 - (t - S) / 0.5) if electric else 0.0,
                    sway=12 * anim.noise(t, 2, 2.0),
                    hand_r="grip" if t < S else "open", hand_l="grip" if t < S else "open",
                    hands_front=self.slaps[0] <= t < out + 0.2)

    def pose(self, t: float) -> tuple[Pose, skia.Matrix]:
        S, out = self.S, self.out
        p = Pose()
        breathe = math.sin(2 * math.pi * t / 3.0)
        p.scale["torso"] = (1.0, 1.0 + 0.012 * breathe)
        p.rot["head"] = 2.5 * anim.noise(t, 1, 0.8)
        bounce = 0.0
        if t < S:  # the cast: lean back with the swing, forward on the whip
            p.rot["torso"] = Track((0, 0), (0.25, 0), (0.62, -5), (0.8, 4, "in"), (1.2, 0, "back"))(t)
        elif t < S + 0.6:
            p.rot["torso"] = 4 * anim.noise(t * 6, 4, 3.0) * (1 - (t - S) / 0.6)
            p.shift["neck"] = (0.0, -12 * anim.pulse(t, S, 0.05, 0.3))
        elif self.slaps[0] <= t < self.slaps[1]:
            bounce = -18 * abs(math.sin((t - self.slaps[0]) * math.pi * 5.5))
            p.rot["head"] += 7 * math.sin(t * 30)
        elif t >= out + 0.1:
            p.rot["head"] += Track((out + 0.1, 0), (out + 0.5, 4))(t)
        p.shift["hips"] = (0.0, bounce)
        sx, sy = self.squash(t)
        root = _root(sx, sy)
        self._arms(t, p, root)
        return p, root

    def _arms(self, t: float, p: Pose, root: skia.Matrix) -> None:
        S, out = self.S, self.out
        if t < S:  # both hands on the rod
            gx, gy = self.grip(t)
            a = math.radians(self._rod_angle_calm(t))
            upper = (gx + math.cos(a) * 105, gy + math.sin(a) * 105)
            self.rig.ik("arm_r", "fore_r", _to_screen((gx, gy)), root, p, bend=-1)
            self.rig.ik("arm_l", "fore_l", _to_screen(upper), root, p, bend=1)
            return
        shock = {"arm_r": 150, "fore_r": 35, "arm_l": -150, "fore_l": -35}
        down = {"arm_r": 14, "fore_r": 8, "arm_l": -14, "fore_l": -8}
        tremble = 6 * anim.noise(t * 9, 6, 3.0)
        if t < S + 0.5:
            u = anim.back_out((t - S) / 0.12)
            for b, v in shock.items():
                p.rot[b] = v * u + tremble
        elif t < self.slaps[0]:  # dazed: the arms sink, still trembling
            u = anim.ease_in_out((t - S - 0.5) / 0.9)
            for b in shock:
                p.rot[b] = shock[b] + (down[b] - shock[b]) * u + tremble * (1 - u)
        elif t < out:  # slapping at the flames, the hands out of phase
            self._slap(t, p, root)
        else:  # deadpan: the arms drop from the last slap to his sides
            last = Pose(shift=dict(p.shift))
            self._slap(out, last, root)
            u = anim.ease_out((t - out) / 0.35)
            for b in down:
                p.rot[b] = last.rot[b] + (down[b] - last.rot[b]) * u

    def _slap(self, t: float, p: Pose, root: skia.Matrix) -> None:
        for side, phase in (("r", 0.0), ("l", math.pi)):
            hit = 0.5 + 0.5 * math.sin((t - self.slaps[0]) * 2 * math.pi * 2.75 + phase)
            x = (-1 if side == "r" else 1) * (50 + 40 * (1 - hit))
            target = _to_screen((x, -790 - 70 * (1 - hit) + p.shift.get("hips", (0, 0))[1]))
            self.rig.ik(f"arm_{side}", f"fore_{side}", target, root, p, bend=1 if side == "r" else -1)

    # ---------------------------------------------------------------- props

    def _hat_start(self) -> tuple:
        pose, root = Pose(), _root()
        mats = self.rig.matrices(root, pose)
        return tuple(mats["head"].mapXY(0, HEAD_TOP + 52))

    def _fly(self, start, velocity, spin, bounce):
        """A thrown prop from the strike on: (x, y, angle, flex) per frame, falling under gravity, bouncing once on
        the bank and settling (flex: the squash of its landing)."""
        x, y = start
        vx, vy = velocity
        ang, w, flex, out, landed = 0.0, spin, 0.0, [], 0
        dt = 1 / FPS
        for _ in range(int((self.end - self.S) * FPS) + 2):
            out.append((x, y, ang, flex))
            for _ in range(4):
                vy += 3200 * dt / 4
                x, y, ang = x + vx * dt / 4, y + vy * dt / 4, ang + w * dt / 4
                if y > GROUND and vy > 0:
                    y, vy, vx, w = GROUND, -vy * bounce, vx * 0.45, w * 0.3
                    flex = 1.0
                    landed += 1
            flex *= 0.55
            if landed >= 2 or (landed and abs(vy) < 80):
                vx *= 0.6
                w *= 0.5
                ang += (round(ang / 360) * 360 - ang) * 0.35  # settles flat, right way up
        return out

    def _flight(self, flight, t):
        k = min(len(flight) - 1, max(0, int((t - self.S) * FPS)))
        return flight[k]

    def rod(self, t: float):
        """The rod's butt and tip on screen and the tip's lag (flex)."""
        if t < self.S:
            gx, gy = self.grip(t)
            a = math.radians(self._rod_angle_calm(t))
            k = min(len(self.rod_flex) - 1, int(t * FPS))
            lag = math.radians(self.rod_flex[k]) - a
            butt = _to_screen((gx - math.cos(a) * 60, gy - math.sin(a) * 60))
            return butt, a, lag
        x, y, ang, _ = self._flight(self.rod_flight, t)
        a = math.radians(-40 + ang)
        return (x - math.cos(a) * 60 * SCALE, y - math.sin(a) * 60 * SCALE), a, 0.0

    def draw_rod(self, c, t: float) -> tuple:
        (bx, by), a, lag = self.rod(t)
        ln = ROD * SCALE
        tip = (bx + math.cos(a + lag * 0.5) * ln, by + math.sin(a + lag * 0.5) * ln)
        mid = (bx + math.cos(a) * ln * 0.55 - math.sin(a) * lag * ln * 0.35,
               by + math.sin(a) * ln * 0.55 + math.cos(a) * lag * ln * 0.35)
        p = skia.Path()
        p.moveTo(bx, by)
        p.quadTo(*mid, *tip)
        stroke(c, p, rgb("4A2B17"), 14)
        stroke(c, p, rgb("8A5A33"), 8)
        handle = skia.Path()
        handle.moveTo(bx, by)
        handle.lineTo(bx + math.cos(a) * 150 * SCALE, by + math.sin(a) * 150 * SCALE)
        stroke(c, handle, rgb("3A2414"), 20)
        stroke(c, handle, rgb("C99A5B"), 13)
        reel = (bx + math.cos(a) * 48 * SCALE, by + math.sin(a) * 48 * SCALE)
        shape(c, oval(reel[0] + 10, reel[1] + 14, 18, 18), rgb("B8BEC4"), shade=0.8, line=4)
        return tip

    def bobber(self, t: float, tip) -> tuple:
        if t < 0.8:
            return tip
        u = anim.clamp((t - 0.8) / 0.5)
        if u < 1:
            x = tip[0] + (BOBBER_AT[0] - tip[0]) * u
            y = tip[1] + (BOBBER_AT[1] - tip[1]) * u - 260 * math.sin(math.pi * u)
            return x, y
        return BOBBER_AT[0], BOBBER_AT[1] + 4 * math.sin(t * 3.1)

    def draw_line(self, c, t: float, tip) -> None:
        bx, by = self.bobber(t, tip)
        slack = 70 if t > 1.3 else 20
        p = skia.Path()
        p.moveTo(*tip)
        p.quadTo((tip[0] + bx) / 2, max(tip[1], by) + slack, bx, by)
        stroke(c, p, rgb("FFFFFF", 0.85), 2.5)
        if t >= 1.3:
            fill(c, oval(bx, by + 6, 20, 6), rgb("1E6E9E", 0.5))
        shape(c, oval(bx, by - 6, 13, 13), rgb("E8423A"), shade=0.8, line=3.5)
        fill(c, smooth([(bx - 13, by - 6), (bx + 13, by - 6), (bx + 9, by - 16), (bx - 9, by - 16)], tension=0.5),
             rgb("FFFFFF"))

    def draw_hat_loose(self, c, t: float) -> None:
        x, y, ang, flex = self._flight(self.hat_flight, t)
        c.save()
        c.translate(x, y - HAT_MID * SCALE)  # it tumbles about its own middle, not the brim
        c.rotate(ang)
        c.scale(SCALE, SCALE)
        c.translate(0, HAT_MID)
        draw_hat(c, flex)
        c.restore()

    # ---------------------------------------------------------------- one frame

    def draw(self, c, t: float) -> None:
        S = self.S
        st = {"storm": self.storm(t), "ripples": [(BOBBER_AT[0], BOBBER_AT[1] + 6, t - 1.3)] if t > 1.3 else []}
        chin = _to_screen(CHIN)
        cam = fx.Camera(self.zoom(t), chin, fx.shake(t, S))
        for layer, depth in lake.LAYERS:
            c.save()
            cam.apply(c, depth)
            layer(c, t, st)
            c.restore()
        c.save()
        cam.apply(c, 1.0)
        fill(c, oval(FEET[0], FEET[1] + 6, 170, 30), rgb("2F5A22", 0.28), blur=6)  # his shadow
        look = self.look(t)
        pose, root = self.pose(t)
        mats = self.rig.matrices(root, pose)
        held = t < S
        if not held:
            self.draw_line(c, t, self.draw_rod(c, t))
        depth = {id(p): p.z(look) if callable(p.z) else p.z for p in self.parts}
        self.rig.draw(c, [p for p in self.parts if depth[id(p)] < 41], mats, look)  # the held rod goes between the
        if held:  # forearms and the hands that grip it
            self.draw_line(c, t, self.draw_rod(c, t))
        self.rig.draw(c, [p for p in self.parts if depth[id(p)] >= 41], mats, look)
        top = mats["head"].mapXY(0, HEAD_TOP - 20)
        fx.flames(c, top.x(), top.y() + 30, 150, t, self.fire(t), seed=3)
        if t >= S + 0.03:
            self.draw_hat_loose(c, t)
        if S <= t < S + 0.5:
            mid = mats["torso"].mapXY(0, -120)
            fx.crackle(c, mid.x(), mid.y(), 300, t, 1)
        smoke = [(born, top.x(), top.y(), size, drift) for born, _, _, size, drift in self.puffs]
        fx.smoke(c, smoke, t)
        hat_top = self.hat_flight[0][:2]
        for start, seed in ((S - 0.04, 11), (S + 0.08, 12)):  # two strokes of the bolt, the second reshaped
            if start <= t < start + 0.08:
                fx.glow(c, hat_top[0], hat_top[1], 260, rgb("CFEAFF", 0.8))
                fx.bolt(c, (hat_top[0] + 210, -600), hat_top, seed)
        c.restore()
        fx.flash(c, W, H, anim.pulse(t, S - 0.04, 0.03, 0.12) + 0.6 * anim.pulse(t, S + 0.08, 0.03, 0.2))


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
                            str(out / "scene.mp4")], stdin=subprocess.PIPE)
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


if __name__ == "__main__":
    words = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = Path(sys.argv[3])
    if "--stills" in sys.argv:
        render(words, out, [float(x) for x in sys.argv[sys.argv.index("--stills") + 1].split(",")])
    else:
        print(json.dumps(render(words, out)))
        t = beats(words)
        print(lightning_mix.finish(out, Path(sys.argv[2]), words, out / "lightning_2d.mp4", out / "cache", t))
