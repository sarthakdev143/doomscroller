"""The lakeshore set: layered vector scenery, each layer with a depth (0 sky .. 1 the character's ground, above 1 the
foreground in front of him) that sets how much of the camera's push-in and shake it takes (parallax). Every layer
draws (canvas, t, state); state["storm"] (0..1) rolls the storm in. Screen units: 1080x1920 at zoom 1."""
from __future__ import annotations

import math
import random

import skia

from . import anim
from .paint import fill, oval, rgb, rrect, shape, smooth, stroke, tone

W, H = 1080, 1920
HORIZON = 1010  # where the far shore meets the lake
SHORE = 1390  # where the grass bank meets the lake

P = {"sky_top": rgb("5DB8EA"), "sky_low": rgb("DDF2FA"), "sun": rgb("FFF4C9"), "storm": rgb("3F4859"),
     "storm_rim": rgb("8C96A8"), "cloud": rgb("FFFFFF"), "haze": rgb("FFFFFF"), "far_mtn": rgb("8FB6CD"),
     "far_mtn_low": rgb("C4DCE7"), "hill_far": rgb("7DB592"), "hill_far_low": rgb("A9CDB0"), "hill": rgb("5E9E62"),
     "hill_low": rgb("86BC74"), "pine_far": rgb("2F6E5B"), "pine": rgb("2F7A4E"), "leaf": rgb("4E9A45"),
     "leaf_dark": rgb("3A7E3A"), "trunk": rgb("6B4429"), "lake_top": rgb("5BB8E0"), "lake_low": rgb("2A86C2"),
     "reflect": rgb("3E8F8A"), "glint": rgb("E9F8FF"), "rock": rgb("A3A6A3"), "reed": rgb("6E8F3A"),
     "grass": rgb("79C257"), "grass_low": rgb("5EA845"), "grass_dark": rgb("4C9138"), "flower": rgb("FFE066"),
     "bush": rgb("5BA74A")}


def _gradient(c, path_or_rect, top, bottom, y0, y1):
    """A shape (path or rect) filled with ``top`` at height y0 fading to ``bottom`` at y1 (held beyond both)."""
    paint = skia.Paint(AntiAlias=True)
    paint.setShader(skia.GradientShader.MakeLinear([skia.Point(0, y0), skia.Point(0, y1)], [top, bottom]))
    if isinstance(path_or_rect, skia.Rect):
        c.drawRect(path_or_rect, paint)
    else:
        c.drawPath(path_or_rect, paint)


def _cloud_path(x, y, s, puffs=((-60, 10, 46), (-18, -18, 58), (34, -10, 50), (74, 14, 38), (0, 22, 52))):
    path = oval(x, y + 30 * s, 110 * s, 34 * s)
    for dx, dy, r in puffs:
        path = skia.Op(path, oval(x + dx * s, y + dy * s, r * s, r * s), skia.PathOp.kUnion_PathOp) or path
    return path


def _crest(c, path, color, offset=(0, 14), blur=6):
    """A lighter band along the top of a soft shape (sunlit crests of hills and clouds): painterly depth."""
    lower = skia.Path(path)
    lower.offset(*offset)
    crest = skia.Op(path, lower, skia.PathOp.kDifference_PathOp)
    if crest is not None:
        c.save()
        c.clipPath(path, doAntiAlias=True)
        fill(c, crest, color, blur)
        c.restore()


def sky(c, t, s):
    """The sky: a sun glow behind fair clouds and high haze, then the storm rolling in from the upper left (dark
    masses with grey-lit crests), growing as s["storm"] goes 0..1."""
    storm = anim.ease_in_out(s["storm"])
    _gradient(c, skia.Rect.MakeLTRB(-400, -600, W + 400, H + 400), P["sky_top"], P["sky_low"], -200, HORIZON)
    glow = skia.Paint(AntiAlias=True)
    glow.setShader(skia.GradientShader.MakeRadial(skia.Point(880, 300), 520, [tone(P["sun"], 1.0, alpha=0.7 * (1 - storm)),
                                                                             tone(P["sun"], 1.0, alpha=0.0)]))
    c.drawCircle(880, 300, 520, glow)
    if storm < 0.95:  # god rays fanning down from the sun, fading as the storm takes the light
        rays = skia.Paint(AntiAlias=True, BlendMode=skia.BlendMode.kScreen)
        rays.setShader(skia.GradientShader.MakeRadial(skia.Point(880, 300), 1500, [
            tone(P["sun"], 1.0, alpha=0.1 * (1 - storm)), tone(P["sun"], 1.0, alpha=0.0)]))
        for k in range(7):  # each ray three nested wedges: soft edges without a (slow) blur
            a = math.radians(108 + k * 14 + 3 * math.sin(t * 0.4 + k))
            for spread in (1.0, 2.0, 3.2):
                s = math.radians(spread * (1 + (k % 3) * 0.6))
                ray = skia.Path()
                ray.moveTo(880, 300)
                ray.lineTo(880 + math.cos(a - s) * 1800, 300 + math.sin(a - s) * 1800)
                ray.lineTo(880 + math.cos(a + s) * 1800, 300 + math.sin(a + s) * 1800)
                ray.close()
                c.drawPath(ray, rays)
    for k, (y, x0, ln) in enumerate(((240, -100, 700), (420, 400, 800), (620, -200, 600), (760, 500, 700))):
        x = x0 + 10 * t * (1 + k % 2)
        fill(c, oval(x + ln / 2, y, ln / 2, 14), tone(P["haze"], 1.0, alpha=0.35), 10)
    for x, y, size in ((830, 360, 1.3), (230, 600, 0.85), (980, 740, 0.75), (600, 820, 0.5)):
        cloud = _cloud_path(x + 6 * t, y, size)
        shape(c, cloud, P["cloud"], shade=0.9, line=0, soft=8)
    dark = tone(P["storm"], 1.0, alpha=0.6 + 0.4 * storm)
    for k, (x, y, size) in enumerate(((60, 120, 2.6), (380, 40, 2.3), (-120, 300, 2.2), (700, 110, 1.8),
                                      (240, 260, 1.7))):
        cloud = _cloud_path(x - 260 + 300 * storm + 5 * t + k * 3, y - 200 + 180 * storm, size)
        fill(c, cloud, dark)
        _crest(c, cloud, tone(P["storm_rim"], 1.0, alpha=0.55 + 0.3 * storm), (6, 26), 10)


def mountains(c, t, s):
    far = smooth([(-300, HORIZON + 10), (-300, 840), (-60, 770), (60, 700), (150, 745), (230, 690), (330, 610),
                  (430, 700), (520, 760), (640, 730), (740, 640), (800, 600), (880, 680), (1000, 740), (1120, 700),
                  (1380, 760), (1380, HORIZON + 10)], tension=0.8)
    _gradient(c, far, P["far_mtn"], P["far_mtn_low"], 650, HORIZON)
    _crest(c, far, tone(P["far_mtn_low"], 1.15, alpha=0.6), (8, 22), 8)
    for pts, top, low in (
            ([(-300, HORIZON + 10), (-300, 900), (60, 850), (300, 905), (520, 860), (760, 915), (980, 870),
              (1380, 900), (1380, HORIZON + 10)], P["hill_far"], P["hill_far_low"]),
            ([(-300, HORIZON + 10), (-300, 960), (180, 920), (420, 965), (700, 930), (960, 975), (1380, 945),
              (1380, HORIZON + 10)], P["hill"], P["hill_low"])):
        hill = smooth(pts, tension=0.9)
        _gradient(c, hill, top, low, min(y for _, y in pts), HORIZON)
        _crest(c, hill, tone(low, 1.2, alpha=0.7), (10, 16), 6)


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


def round_tree(c, x, base, h, color, line=0.0):
    """A broadleaf tree: a trunk and a lumpy round crown with a sunlit crest."""
    fill(c, rrect(x - h * 0.05, base - h * 0.45, x + h * 0.05, base, 3), P["trunk"])
    crown = _cloud_path(x, base - h * 0.68, h / 230, puffs=((-60, 0, 58), (-10, -40, 66), (50, -6, 56), (8, 26, 60)))
    shape(c, crown, color, shade=0.82, line=line, soft=5)
    _crest(c, crown, tone(color, 1.25, alpha=0.6), (8, 18), 5)


def far_trees(c, t, s):
    r = random.Random(4)
    x = -160
    while x < W + 160:
        h = 70 + r.random() * 60
        if r.random() < 0.3:
            round_tree(c, x, HORIZON + 6, h * 0.9, tone(P["leaf_dark"], 0.85 + 0.2 * r.random()))
        else:
            pine(c, x, HORIZON + 6, h, tone(P["pine_far"], 0.9 + 0.2 * r.random()))
        x += 24 + r.random() * 26


def lake(c, t, s):
    """The lake: the far shore's reflection, the shimmer (short glints sliding and blinking) and rings where something
    touched it, s["ripples"] = [(x, y, age_seconds)]."""
    _gradient(c, skia.Rect.MakeLTRB(-400, HORIZON, W + 400, H + 400), P["lake_top"], P["lake_low"], HORIZON, SHORE)
    fill(c, rrect(-400, HORIZON, W + 400, HORIZON + 26, 0), tone(P["reflect"], 1.0, alpha=0.45), 6)
    r = random.Random(9)
    for k in range(52):
        y = HORIZON + 30 + (SHORE - HORIZON - 30) * (k / 52) ** 1.3
        x = (r.random() * (W + 400) - 200 + t * (8 + 14 * r.random()) * (1 if k % 2 else -1)) % (W + 400) - 200
        a = 0.35 + 0.35 * math.sin(t * 2.2 + k * 1.3)
        depth = (y - HORIZON) / (SHORE - HORIZON)
        p = skia.Path()
        p.moveTo(x, y)
        p.lineTo(x + 20 + 50 * depth, y)
        stroke(c, p, tone(P["glint"], 1.0, alpha=max(0.0, a)), 3 + 3 * depth)
    for x, y, age in s["ripples"]:
        for k in range(3):
            g = age - k * 0.18
            if 0 < g < 1.2:
                rr = 14 + g * 90
                stroke(c, oval(x, y, rr, rr * 0.28), tone(P["glint"], 1.0, alpha=0.8 * (1 - g / 1.2)), 4)


def shore(c, t, s):
    """Rocks, reeds and bushes along the waterline, and trees framing the left edge."""
    for x, y, sc in ((70, SHORE + 8, 1.1), (170, SHORE + 18, 0.7), (1010, SHORE + 12, 0.9)):
        rock = smooth([(x - 60 * sc, y), (x - 44 * sc, y - 34 * sc), (x, y - 50 * sc), (x + 46 * sc, y - 30 * sc),
                       (x + 62 * sc, y)], tension=0.8)
        shape(c, rock, P["rock"], shade=0.78, line=0)
        _crest(c, rock, tone(P["rock"], 1.25, alpha=0.7), (6, 10), 3)
    for k in range(9):  # reeds at the waterline, swaying
        x = 230 + k * 14 + (k % 3) * 6
        reed = skia.Path()
        reed.moveTo(x, SHORE + 10)
        reed.quadTo(x + 4, SHORE - 40, x + 8 * anim.noise(t, k, 1.4) + 6, SHORE - 70 - (k % 3) * 18)
        stroke(c, reed, P["reed"], 6)
    for x, y, sc in ((830, SHORE + 2, 0.8), (930, SHORE - 6, 1.0)):
        bush = _cloud_path(x, y - 30 * sc, 0.6 * sc)
        shape(c, bush, P["bush"], shade=0.8, line=0)
        _crest(c, bush, tone(P["bush"], 1.25, alpha=0.6), (6, 12), 4)
    round_tree(c, 40, SHORE + 30, 520, P["leaf"])
    pine(c, -90, SHORE + 50, 700, P["pine"])


def bank(c, t, s):
    """The grass bank in front of the lake, lighter at its crest, with tufts and a few flowers."""
    top = smooth([(-300, H + 400), (-300, SHORE + 20), (200, SHORE - 6), (520, SHORE + 14), (820, SHORE - 2),
                  (1380, SHORE + 24), (1380, H + 400)], tension=0.8)
    _gradient(c, top, P["grass"], P["grass_low"], SHORE, H)
    _crest(c, top, tone(P["grass"], 1.2, alpha=0.7), (0, 18), 6)
    r = random.Random(5)
    for _ in range(80):
        x, y = r.random() * (W + 300) - 150, SHORE + 40 + r.random() * (H - SHORE + 100)
        _tuft(c, x, y, 0.6 + (y - SHORE) / (H - SHORE) * 0.6, t, int(x))
    for _ in range(12):
        x, y = r.random() * W, SHORE + 120 + r.random() * (H - SHORE - 200)
        _flower(c, x, y, 1.0)


def _tuft(c, x, y, size, t, seed):
    sway = 4 * anim.noise(t, seed, 1.3) * size
    tuft = skia.Path()
    for dx, h in ((-9, 22), (-3, 32), (4, 28), (10, 20)):
        tuft.moveTo(x + dx * size, y)
        tuft.quadTo(x + dx * size * 1.2, y - h * size * 0.6, x + dx * size * 1.8 + sway, y - h * size)
    stroke(c, tuft, P["grass_dark"], 4.5 * size)


def _flower(c, x, y, size):
    for k in range(5):
        a = k * 2 * math.pi / 5
        fill(c, oval(x + math.cos(a) * 8 * size, y + math.sin(a) * 8 * size, 6 * size, 6 * size), P["flower"])
    fill(c, oval(x, y, 5 * size, 5 * size), rgb("F08A24"))


def foreground(c, t, s):
    """Big grass clumps and a bush across the bottom corners, in front of him: depth for the framing."""
    for x, y, size, seed in ((-30, H - 30, 3.2, 1), (110, H + 10, 2.4, 2), (980, H - 10, 3.0, 3), (870, H + 30, 2.2, 4)):
        for k in range(5):
            _tuft(c, x + (k - 2) * 26 * size / 3, y + (k % 2) * 10, size * (0.8 + 0.1 * k), t, seed * 7 + k)
    bush = _cloud_path(1060, H - 40, 1.1)
    shape(c, bush, P["bush"], shade=0.78, line=0)
    _crest(c, bush, tone(P["bush"], 1.25, alpha=0.6), (8, 16), 5)
    _flower(c, 140, H - 70, 1.6)
    _flower(c, 930, H - 110, 1.4)


# depth per layer, the multiplane: how much of the camera's push, orbit and shake it takes, and how far it sits from
# the focus on him at 1 (blur, haze); the foreground, above 1, is drawn in front of him and passes close to the lens
LAYERS = [(sky, 0.03), (mountains, 0.12), (far_trees, 0.35), (lake, 0.55), (shore, 0.8), (bank, 1.0)]
FRONT = [(foreground, 1.6)]
