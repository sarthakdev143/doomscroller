"""Effects and the camera: a crisp branching lightning bolt with a glow, the strike's screen flash (never a white
frame), electric crackle, cartoon flames, smoke puffs, and a camera (a push-in about an anchor, a decaying shake)."""
from __future__ import annotations

import math
import random

import skia

from . import anim
from .paint import fill, oval, rgb, shape, smooth, stroke, tone

FLASH_MAX = 0.32  # the most the strike whitens the frame: lit, never blown out


def bolt_points(start, end, seed: int, rough: float = 0.22, depth: int = 6) -> list:
    """A jagged path from ``start`` to ``end`` by midpoint displacement (sideways, shrinking each level)."""
    r = random.Random(seed)
    pts = [start, end]
    for d in range(depth):
        out = [pts[0]]
        for a, b in zip(pts, pts[1:]):
            dx, dy = b[0] - a[0], b[1] - a[1]
            ln = math.hypot(dx, dy)
            off = (r.random() - 0.5) * ln * rough * 2
            mid = ((a[0] + b[0]) / 2 - dy / ln * off, (a[1] + b[1]) / 2 + dx / ln * off)
            out += [mid, b]
        pts = out
    return pts


def bolt(c, start, end, seed: int, alpha: float = 1.0) -> None:
    """The bolt: a main channel and a few forks, each drawn as a wide blurred glow, a narrower glow and a white
    core."""
    main = bolt_points(start, end, seed)
    r = random.Random(seed + 1)
    channels = [(main, 1.0)]
    for _ in range(4):
        i = r.randrange(len(main) // 6, len(main) * 2 // 3)
        a = main[i]
        ln = math.hypot(end[0] - start[0], end[1] - start[1]) * (0.18 + r.random() * 0.2)
        ang = math.atan2(end[1] - start[1], end[0] - start[0]) + (r.random() - 0.5) * 1.6
        channels.append((bolt_points(a, (a[0] + math.cos(ang) * ln, a[1] + math.sin(ang) * ln), r.randrange(999),
                                     depth=4), 0.45))
    for width, color, blur in ((70, rgb("8FD0FF", 0.4 * alpha), 28), (26, rgb("CDEBFF", 0.8 * alpha), 8),
                               (9, rgb("FFFFFF", alpha), 0)):
        for pts, k in channels:
            p = skia.Path()
            p.moveTo(*pts[0])
            for q in pts[1:]:
                p.lineTo(*q)
            paint = skia.Paint(AntiAlias=True, Color=color, Style=skia.Paint.kStroke_Style, StrokeWidth=width * k,
                               StrokeJoin=skia.Paint.kRound_Join, StrokeCap=skia.Paint.kRound_Cap)
            if blur:
                paint.setMaskFilter(skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, blur * k))
            c.drawPath(p, paint)


def flash(c, w: int, h: int, level: float) -> None:
    """The strike lighting the whole frame: a cool white wash up to FLASH_MAX."""
    if level > 0:
        c.drawRect(skia.Rect.MakeWH(w, h), skia.Paint(Color=rgb("EAF6FF", FLASH_MAX * anim.clamp(level))))


def grade(c, w: int, h: int, color: int, amount: float) -> None:
    """The scene's light: ``color`` multiplied over the whole frame by ``amount`` (0 none .. 1 full), so a storm
    darkens and cools everything, the character included."""
    if amount <= 0:
        return
    k = anim.clamp(amount)
    tint = skia.Color(*(int(255 + (f(color) - 255) * k) for f in (skia.ColorGetR, skia.ColorGetG, skia.ColorGetB)))
    c.drawRect(skia.Rect.MakeWH(w, h), skia.Paint(Color=tint, BlendMode=skia.BlendMode.kMultiply))


def glow(c, x: float, y: float, radius: float, color: int) -> None:
    paint = skia.Paint(AntiAlias=True)
    paint.setShader(skia.GradientShader.MakeRadial(skia.Point(x, y), radius, [color, tone(color, 1.0, alpha=0.0)]))
    c.drawCircle(x, y, radius, paint)


def crackle(c, cx: float, cy: float, size: float, t: float, seed: int) -> None:
    """Little electric arcs jumping around a body (a new set every two frames)."""
    r = random.Random(seed * 1000 + int(t * 12))
    for _ in range(5):
        a = r.random() * 2 * math.pi
        x0, y0 = cx + math.cos(a) * size * (0.5 + r.random() * 0.5), cy + math.sin(a) * size * (0.6 + r.random() * 0.6)
        x1, y1 = x0 + (r.random() - 0.5) * size * 0.5, y0 + (r.random() - 0.5) * size * 0.5
        pts = bolt_points((x0, y0), (x1, y1), r.randrange(999), rough=0.35, depth=3)
        p = skia.Path()
        p.moveTo(*pts[0])
        for q in pts[1:]:
            p.lineTo(*q)
        stroke(c, p, rgb("BFE8FF", 0.85), 5)
        stroke(c, p, rgb("FFFFFF"), 2)


def flames(c, x: float, y: float, size: float, t: float, amount: float, seed: int = 0) -> None:
    """Cartoon fire standing on (x, y): uneven tongues on one rounded base, in orange (outlined), yellow and a pale
    core, the tips licking and swaying, all scaled by ``amount`` (0 out .. 1 full)."""
    if amount <= 0.01:
        return
    tongues = [(-0.62, 0.45, 0.2), (-0.36, 0.82, 0.26), (-0.04, 1.15, 0.3), (0.26, 0.7, 0.24), (0.5, 0.95, 0.24),
               (0.7, 0.42, 0.18)]
    for color, k, line in ((rgb("F2672A"), 1.0, True), (rgb("FFB224"), 0.7, False), (rgb("FFF1A8"), 0.4, False)):
        fire = oval(x, y - size * 0.05 * k, size * 0.78 * k * amount, size * 0.24 * k * amount)
        for i, (dx, hgt, wid) in enumerate(tongues):
            h = size * hgt * k * amount * (0.8 + 0.3 * anim.noise(t * 3, seed + i * 7, 2.2))
            w = size * wid * k * amount
            sway = size * 0.18 * anim.noise(t * 2.5, seed + i * 13, 1.7) * amount
            bx = x + dx * size * amount * (0.6 + 0.4 * k)
            tongue = smooth([(bx - w, y), (bx - w * 0.8, y - h * 0.45), (bx + sway, y - h), (bx + w * 0.8, y - h * 0.45),
                             (bx + w, y), (bx, y + w * 0.4)], tension=0.9)
            fire = skia.Op(fire, tongue, skia.PathOp.kUnion_PathOp) or fire
        fill(c, fire, color)
        if line:
            stroke(c, fire, tone(color, 0.7), 4.0)


def smoke(c, puffs, t: float) -> None:
    """Smoke puffs: (born, x, y, size, drift); each rises, grows and fades over 1.6 s."""
    for born, x, y, size, drift in puffs:
        age = t - born
        if not 0 <= age < 1.6:
            continue
        u = age / 1.6
        r = size * (0.5 + 1.1 * anim.ease_out(u))
        px, py = x + drift * age * 60, y - 140 * anim.ease_out(u)
        a = 0.85 * (1 - anim.ease_in(u))
        shape(c, oval(px, py, r, r * 0.9), rgb("9A9A9E", a), shade=0.85, line=0, soft=4)
        fill(c, oval(px - r * 0.3, py - r * 0.3, r * 0.35, r * 0.3), rgb("C8C8CC", a * 0.8))


class Camera:
    """Screen = zoom about ``anchor`` plus shake and an orbit; a layer of depth d takes the part 1 + (zoom - 1) * d of
    the zoom and d of the shake, so near layers move more than far ones (parallax), and slides by (d - 1) of the orbit
    ``pan``: round the subject at depth 1, the far layers drift one way and the foreground the other."""

    def __init__(self, zoom: float, anchor, shake=(0.0, 0.0), pan=(0.0, 0.0)):
        self.zoom, self.anchor, self.shake, self.pan = zoom, anchor, shake, pan

    def apply(self, c, depth: float = 1.0) -> None:
        z = 1 + (self.zoom - 1) * depth
        ax, ay = self.anchor
        c.translate(ax + self.shake[0] * depth + self.pan[0] * (depth - 1),
                    ay + self.shake[1] * depth + self.pan[1] * (depth - 1))
        c.scale(z, z)
        c.translate(-ax, -ay)


def shake(t: float, start: float, amount: float = 22.0, length: float = 0.45) -> tuple:
    """A sharp camera shake from ``start`` dying away over ``length`` s."""
    age = t - start
    if not 0 <= age < length:
        return (0.0, 0.0)
    k = amount * (1 - age / length) ** 2
    return (k * anim.noise(age * 40, 3, 1.0), k * anim.noise(age * 40, 8, 1.3))
