"""The lakeshore set: layered vector scenery, each layer with a depth (0 sky .. 1 the character's ground) that sets
how much of the camera's push-in and shake it takes (parallax). Screen units: 1080x1920 at zoom 1."""
from __future__ import annotations

import math
import random

import skia

from . import anim
from .paint import fill, oval, rgb, rrect, shape, smooth, stroke, tone

W, H = 1080, 1920
HORIZON = 1010  # where the far shore meets the lake
SHORE = 1390  # where the grass bank meets the lake

P = {"sky_top": rgb("6CC3EE"), "sky_low": rgb("D6F0FA"), "storm": rgb("4C5566"), "cloud": rgb("FFFFFF"),
     "far_mtn": rgb("97BCD0"), "hill": rgb("6FA88C"), "pine_far": rgb("2E6E5B"), "pine": rgb("2F7A4E"),
     "trunk": rgb("6B4429"), "lake_top": rgb("57B6E0"), "lake_low": rgb("2C8CC7"), "glint": rgb("E9F8FF"),
     "rock": rgb("A3A6A3"), "grass": rgb("7CC45A"), "grass_dark": rgb("5DA343"), "flower": rgb("FFE066")}


def _gradient(c, rect, top, bottom, y0, y1):
    """``rect`` filled with ``top`` at height y0 fading to ``bottom`` at y1 (held beyond both)."""
    paint = skia.Paint(AntiAlias=True)
    paint.setShader(skia.GradientShader.MakeLinear([skia.Point(0, y0), skia.Point(0, y1)], [top, bottom]))
    c.drawRect(rect, paint)


def _cloud(c, x, y, s, color, shade=0.88):
    puffs = [(-60, 10, 46), (-18, -18, 58), (34, -10, 50), (74, 14, 38), (0, 22, 52)]
    path = skia.Path()
    for dx, dy, r in puffs:
        path.addOval(skia.Rect.MakeLTRB(x + (dx - r) * s, y + (dy - r) * s, x + (dx + r) * s, y + (dy + r) * s))
    path = skia.Op(path, oval(x, y + 30 * s, 110 * s, 34 * s), skia.PathOp.kUnion_PathOp) or path
    shape(c, path, color, shade=shade, line=0, soft=6)


def sky(c, t, s):
    """The sky, fair-weather clouds drifting, and the storm cloud rolling in and darkening as s["storm"] goes 0..1."""
    _gradient(c, skia.Rect.MakeLTRB(-400, -600, W + 400, H + 400), P["sky_top"], P["sky_low"], -400, HORIZON)  # past every edge: parallax never shows the canvas
    for x, y, size in ((820, 330, 1.25), (180, 560, 0.85), (960, 720, 0.7)):
        _cloud(c, x + 6 * t, y, size, P["cloud"])
    darkness = anim.ease_in_out(s["storm"])
    dark = tone(P["storm"], 1.0, alpha=0.55 + 0.45 * darkness)
    for k, (x, y, size) in enumerate(((150, 140, 2.4), (420, 90, 2.0), (-40, 260, 1.9), (640, 170, 1.6))):
        _cloud(c, x - 140 + 120 * darkness + 4 * t + k * 2, y - 120 + 100 * darkness, size, dark, shade=0.8)


def mountains(c, t, s):
    far = smooth([(-200, HORIZON + 10), (-200, 860), (40, 760), (200, 840), (380, 720), (560, 820), (760, 700),
                  (940, 800), (1280, 760), (1280, HORIZON + 10)], tension=0.9)
    shape(c, far, P["far_mtn"], shade=0.92, line=0)
    hills = smooth([(-200, HORIZON + 10), (-200, 930), (120, 890), (330, 940), (560, 900), (800, 950), (1000, 910),
                    (1280, 930), (1280, HORIZON + 10)], tension=0.9)
    shape(c, hills, P["hill"], shade=0.9, line=0)


def pine(c, x, base, h, color, line=0.0):
    """A stylised pine: a trunk and three stacked rounded tiers."""
    fill(c, rrect(x - h * 0.04, base - h * 0.18, x + h * 0.04, base, 2), P["trunk"])
    for k in range(3):
        top = base - h * (0.38 + 0.26 * k) - h * 0.24
        bottom = base - h * (0.12 + 0.26 * k)
        w = h * (0.34 - 0.08 * k)
        tier = smooth([(x, top), (x + w * 0.5, (top + bottom) / 2), (x + w, bottom), (x, bottom + h * 0.03),
                       (x - w, bottom), (x - w * 0.5, (top + bottom) / 2)], tension=0.5)
        shape(c, tier, color, shade=0.85, line=line, soft=4)


def far_trees(c, t, s):
    r = random.Random(4)
    x = -120
    while x < W + 120:
        h = 70 + r.random() * 50
        pine(c, x, HORIZON + 6, h, P["pine_far"])
        x += 26 + r.random() * 22


def lake(c, t, s):
    """The lake, its shimmer (short glints sliding and blinking) and rings where something touched it:
    s["ripples"] = [(x, y, age_seconds)]."""
    _gradient(c, skia.Rect.MakeLTRB(-400, HORIZON, W + 400, H + 400), P["lake_top"], P["lake_low"], HORIZON, SHORE)
    r = random.Random(9)
    for k in range(46):
        y = HORIZON + 20 + (SHORE - HORIZON - 30) * (k / 46) ** 1.3
        x = (r.random() * (W + 200) - 100 + t * (8 + 14 * r.random()) * (1 if k % 2 else -1)) % (W + 200) - 100
        a = 0.35 + 0.35 * math.sin(t * 2.2 + k * 1.3)
        ln = 20 + 50 * (y - HORIZON) / (SHORE - HORIZON)
        p = skia.Path()
        p.moveTo(x, y)
        p.lineTo(x + ln, y)
        stroke(c, p, tone(P["glint"], 1.0, alpha=max(0.0, a)), 3 + 3 * (y - HORIZON) / (SHORE - HORIZON))
    for x, y, age in s["ripples"]:
        for k in range(3):
            g = age - k * 0.18
            if 0 < g < 1.2:
                rr = 14 + g * 90
                ring = oval(x, y, rr, rr * 0.28)
                stroke(c, ring, tone(P["glint"], 1.0, alpha=0.8 * (1 - g / 1.2)), 4)


def shore(c, t, s):
    """Rocks along the waterline and two pines framing the left edge."""
    for x, y, s in ((60, SHORE + 8, 1.1), (150, SHORE + 18, 0.7), (1000, SHORE + 12, 0.9)):
        rock = smooth([(x - 60 * s, y), (x - 44 * s, y - 34 * s), (x, y - 50 * s), (x + 46 * s, y - 30 * s),
                       (x + 62 * s, y)], tension=0.8)
        shape(c, rock, P["rock"], shade=0.8, line=0)
    pine(c, -40, SHORE + 40, 620, P["pine"])
    pine(c, 90, SHORE + 30, 460, tone(P["pine"], 0.92))


def bank(c, t, s):
    """The grass bank in front of the lake: tufts and a few flowers."""
    top = smooth([(-200, H + 300), (-200, SHORE + 20), (200, SHORE - 6), (520, SHORE + 14), (820, SHORE - 2),
                  (1280, SHORE + 24), (1280, H + 300)], tension=0.8)
    shape(c, top, P["grass"], shade=0.9, line=0)
    r = random.Random(5)
    for _ in range(70):
        x, y = r.random() * (W + 160) - 80, SHORE + 40 + r.random() * (H - SHORE)
        sway = 3 * anim.noise(t, int(x), 1.3)
        tuft = skia.Path()
        for dx in (-8, 0, 8):
            tuft.moveTo(x + dx, y)
            tuft.lineTo(x + dx * 1.6 + sway, y - 18 - r.random() * 10)
        stroke(c, tuft, P["grass_dark"], 4)
    for _ in range(10):
        x, y = r.random() * W, SHORE + 120 + r.random() * (H - SHORE - 200)
        for k in range(5):
            a = k * 2 * math.pi / 5
            fill(c, oval(x + math.cos(a) * 8, y + math.sin(a) * 8, 6, 6), P["flower"])
        fill(c, oval(x, y, 5, 5), rgb("F08A24"))


# depth per layer: how much of the camera's motion it takes; every layer draws (canvas, t, state)
LAYERS = [(sky, 0.0), (mountains, 0.15), (far_trees, 0.45), (lake, 0.6), (shore, 0.85), (bank, 1.0)]
