"""The story Shorts' props and cartoon gags, as drawing functions (where and when is short.py's): a fishing rod, a
trout, a water can, a stick, a laundry basket, a coffee mug, a pocketknife, a wall of tally marks; speed lines, dust
clouds, an impact frame, a ping sparkle, pop-up icons, burning eyebrow tufts, a blasted boot sole and its toenail, a
falling pebble, sweat, dizzy stars, a water splash. World units unless a function says screen.
"""
from __future__ import annotations

import math
import random

import skia

from . import anim
from .paint import fill, oval, rgb, rrect, shape, smooth, stroke, tone

# ------------------------------------------------------------------ props


def rod(c, hand, t: float, line_to=None, angle: float = -48.0) -> None:
    a = math.radians(angle + 3 * math.sin(t * 1.3))
    tip = (hand[0] + math.cos(a) * 520, hand[1] + math.sin(a) * 520)
    p = skia.Path()
    p.moveTo(hand[0] - math.cos(a) * 90, hand[1] - math.sin(a) * 90)
    p.quadTo(hand[0] + math.cos(a) * 300, hand[1] + math.sin(a) * 300 + 20, *tip)
    stroke(c, p, rgb("4A2B17"), 11)
    stroke(c, p, rgb("8A5A33"), 5)
    if line_to:
        line = skia.Path()
        line.moveTo(*tip)
        line.quadTo((tip[0] + line_to[0]) / 2, max(tip[1], line_to[1]) + 40, *line_to)
        stroke(c, line, rgb("FFFFFF", 0.8), 2.5)
        shape(c, oval(line_to[0], line_to[1] - 6, 11, 11), rgb("E8423A"), shade=0.8, line=3)


def trout(c, x: float, y: float, s: float, angle: float = 0.0, flap: float = 0.0) -> None:
    c.save()
    c.translate(x, y)
    c.rotate(angle)
    c.scale(s, s)
    body = smooth([(-70, 0), (-30, -24), (30, -22), (70, -4), (70, 6), (30, 22), (-30, 22)], tension=0.9)
    tail = smooth([(60, 0), (100, -30 + flap), (92, 0), (100, 30 + flap)], tension=0.4)
    shape(c, tail, rgb("7E9B6E"), shade=0.85, line=3)
    shape(c, body, rgb("A8C28E"), shade=0.85, line=3.5)
    fill(c, smooth([(-60, 4), (60, 4), (40, 14), (-40, 14)], tension=0.8), rgb("E59A9A", 0.8))  # the pink stripe
    for k in range(6):
        fill(c, oval(-30 + k * 16, -8 + (k % 2) * 6, 3, 3), rgb("3E4A30"))
    fill(c, oval(-50, -4, 6, 6), rgb("FFFFFF"))
    fill(c, oval(-51, -4, 3, 3), rgb("1A1A1A"))
    c.restore()


def can(c, x: float, y: float, s: float, tilt: float = 0.0) -> None:
    """A plain galvanised water can (a big blue water drop on it, so it never reads as fuel) with a top handle and a
    screw cap, standing on (x, y), tipped by ``tilt`` degrees."""
    c.save()
    c.translate(x, y)
    c.rotate(tilt)
    c.scale(s, s)
    stroke(c, smooth([(-44, -152), (0, -214), (44, -152)], closed=False), rgb("6E7A84"), 11)  # the handle
    shape(c, rrect(-26, -170, 26, -148, 5), rgb("8E99A2"), shade=0.8)  # the screw cap
    shape(c, rrect(-64, -150, 64, 0, 16), rgb("AEB8C0"), shade=0.82)
    for y in (-110, -40):  # the ribs of the can
        stroke(c, smooth([(-62, y), (62, y)], closed=False), rgb("8E99A2"), 4)
    drop = smooth([(0, -122), (24, -78), (14, -60), (0, -56), (-14, -60), (-24, -78)], tension=0.8)
    fill(c, drop, rgb("2E86C1"))
    fill(c, oval(-6, -80, 5, 8), rgb("FFFFFF", 0.7))
    c.restore()


def stick(c, hand, angle: float, s: float = 1.0) -> None:
    a = math.radians(angle)
    tip = (hand[0] + math.cos(a) * 330 * s, hand[1] + math.sin(a) * 330 * s)
    p = skia.Path()
    p.moveTo(hand[0] - math.cos(a) * 40 * s, hand[1] - math.sin(a) * 40 * s)
    p.lineTo(*tip)
    stroke(c, p, rgb("4A2E1A"), 22 * s)
    stroke(c, p, rgb("7A5232"), 12 * s)
    twig = skia.Path()
    mid = (hand[0] + math.cos(a) * 200 * s, hand[1] + math.sin(a) * 200 * s)
    twig.moveTo(*mid)
    twig.lineTo(mid[0] + math.cos(a - 0.7) * 70 * s, mid[1] + math.sin(a - 0.7) * 70 * s)
    stroke(c, twig, rgb("5E3E22"), 9 * s)


def basket(c, a, b) -> None:
    cx, cy = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2 + 30
    body = smooth([(cx - 120, cy - 40), (cx + 120, cy - 40), (cx + 95, cy + 70), (cx - 95, cy + 70)], tension=0.3)
    fill(c, oval(cx, cy - 46, 110, 34), rgb("FFFFFF"))  # the folded laundry in it
    shape(c, body, rgb("C49A5A"), shade=0.82)
    for k in range(5):
        stroke(c, smooth([(cx - 110 + k * 55, cy - 36), (cx - 88 + k * 44, cy + 66)], closed=False), rgb("9C7440"), 4)


def sheet(c, a, b, drop: float, t: float, singed: bool) -> None:
    """A bedsheet held up by its two top corners at ``a`` and ``b``, rippling; scorched and smoking once struck."""
    sway = 10 * math.sin(t * 3)
    p = smooth([a, b, (b[0] + sway, b[1] + drop), ((a[0] + b[0]) / 2 + sway, max(a[1], b[1]) + drop + 14),
                (a[0] + sway, a[1] + drop)], tension=0.4)
    shape(c, p, rgb("4A3A30") if singed else rgb("FBFAF6"), shade=0.9, line=4)
    if singed:
        fill(c, oval((a[0] + b[0]) / 2, max(a[1], b[1]) + drop * 0.5, abs(b[0] - a[0]) * 0.2, drop * 0.15),
             rgb("15100C"))


def mug(c, x: float, y: float, s: float, t: float) -> None:
    """A white enamel coffee mug held at (x, y), steam curling off it."""
    c.save()
    c.translate(x, y)
    c.scale(s, s)
    stroke(c, oval(46, -40, 22, 26), rgb("E8E8E8"), 10)  # the handle
    shape(c, rrect(-40, -90, 40, 10, 12), rgb("F6F6F2"), shade=0.86)
    fill(c, rrect(-40, -86, 40, -74, 3), rgb("2E6DA4"))  # its blue rim stripe
    for k in range(2):  # steam
        y0 = -100 - ((t * 60 + k * 40) % 80)
        p = skia.Path()
        p.moveTo(-10 + k * 20, y0)
        p.quadTo(-25 + k * 20, y0 - 25, -5 + k * 20, y0 - 50)
        stroke(c, p, rgb("FFFFFF", 0.6 * (1 - ((t * 60 + k * 40) % 80) / 80)), 6)
    c.restore()


def knife(c, hand, angle: float, size: float = 1.0) -> None:
    """A pocketknife in a fist at `hand`: a wooden grip and a bright blade, `size` times its natural size."""
    a = math.radians(angle)
    tip = (hand[0] + math.cos(a) * 90 * size, hand[1] + math.sin(a) * 90 * size)
    stroke(c, smooth([(hand[0] - math.cos(a) * 40 * size, hand[1] - math.sin(a) * 40 * size), hand], closed=False),
           rgb("6B4226"), 18 * size)
    blade = skia.Path()
    blade.moveTo(*hand)
    blade.lineTo(*tip)
    stroke(c, blade, rgb("5E6366"), 13 * size)
    stroke(c, blade, rgb("E9EDF0"), 8 * size)


def tally_wall(c, x: float, top: float, w: float, h: float, count: int, carving: float, s: float) -> tuple:
    """A weathered plank with ``count`` tally marks in fives, each five under a little carved bear head; the last one
    carved ``carving`` of the way (0..1). -> where the knife is (the last mark's tip)."""
    shape(c, rrect(x, top, x + w, top + h, 10 * s), rgb("9C6B3E"), shade=0.86)
    for k in range(1, 4):  # the grain
        stroke(c, smooth([(x + 12 * s, top + h * k / 4), (x + w / 2, top + h * k / 4 + 6 * s),
                          (x + w - 12 * s, top + h * k / 4)], closed=False), rgb("7E5430"), 3 * s)
    cols, gap = 4, w / 4.4
    mark = rgb("3B2412")
    tip = (x + w / 2, top + h / 2)
    for k in range(count):
        group, n = divmod(k, 5)
        gx = x + 22 * s + (group % cols) * gap
        gy = top + 60 * s + (group // cols) * (h - 80 * s) / math.ceil(count / 5 / cols)
        cell = (h - 80 * s) / math.ceil(count / 5 / cols)
        u = carving if k == count - 1 else 1.0
        if n == 0:  # a little bear head over each five
            fill(c, oval(gx + 30 * s, gy - 4 * s, 9 * s, 8 * s), mark)
            fill(c, oval(gx + 24 * s, gy - 11 * s, 3.5 * s, 3.5 * s), mark)
            fill(c, oval(gx + 36 * s, gy - 11 * s, 3.5 * s, 3.5 * s), mark)
        if n < 4:
            a, b = (gx + n * 15 * s, gy + 10 * s), (gx + n * 15 * s, gy + 10 * s + cell * 0.6 * u)
        else:  # the fifth crosses the four
            a = (gx - 6 * s, gy + 12 * s)
            b = (a[0] + (60 * s) * u, a[1] + cell * 0.55 * u)
        p = skia.Path()
        p.moveTo(*a)
        p.lineTo(*b)
        stroke(c, p, rgb("F2D6A8") if k == count - 1 else mark, 5 * s)
        if k == count - 1:
            tip = b
    return tip


# ------------------------------------------------------------------ effects

def speed_lines(c, w: int, h: int, t: float, y: float | None = None, seed: int = 0, alpha: float = 0.8) -> None:
    """Screen space: horizontal streaks across the frame at height ``y`` (a sprint), or with ``y`` None the radial
    focus lines of a cartoon impact, crowding in from the frame's edges."""
    r = random.Random(seed * 997 + int(t * 24))
    if y is not None:
        for _ in range(16):
            yy = y + (r.random() - 0.5) * 520
            x0 = r.random() * w
            p = skia.Path()
            p.moveTo(x0, yy)
            p.lineTo(x0 + 200 + r.random() * 400, yy)
            stroke(c, p, rgb("FFFFFF", alpha * (0.4 + 0.6 * r.random())), 3 + 5 * r.random())
        return
    cx, cy = w / 2, h * 0.6
    for _ in range(46):
        a = r.random() * 2 * math.pi
        inner = 0.62 + 0.25 * r.random()
        p = skia.Path()
        reach = math.hypot(w, h)
        p.moveTo(cx + math.cos(a) * reach * inner * 0.6, cy + math.sin(a) * reach * inner * 0.6)
        p.lineTo(cx + math.cos(a) * reach, cy + math.sin(a) * reach)
        stroke(c, p, rgb("FFFFFF", alpha * 0.9), 4 + 10 * r.random(), round_caps=False)


def dust(c, x: float, y: float, age: float, s: float, seed: int = 0) -> None:
    """A dust cloud kicked up at (x, y), billowing out and thinning over 1.4 s."""
    if not 0 <= age < 1.4:
        return
    r = random.Random(seed)
    u = age / 1.4
    for _ in range(9):
        dx, dy = (r.random() - 0.5) * 2, -r.random()
        rad = s * (60 + 70 * r.random()) * (0.4 + anim.ease_out(u))
        px, py = x + dx * 260 * s * anim.ease_out(u), y + dy * 140 * s * anim.ease_out(u)
        shape(c, oval(px, py, rad, rad * 0.8), rgb("D8C3A0", 0.9 * (1 - u)), shade=0.85, line=0, soft=4)


def impact(c, w: int, h: int) -> None:
    """Screen space: an impact frame, the whole picture inverted for a frame or two."""
    c.drawPaint(skia.Paint(Color=skia.ColorWHITE, BlendMode=skia.BlendMode.kDifference))


def ping(c, x: float, y: float, age: float, s: float) -> None:
    """A four-pointed sparkle that pops and fades at (x, y): the "ping" of something small landing."""
    if not 0 <= age < 0.5:
        return
    k = anim.back_out(age / 0.15) * (1 - anim.ease_in((age - 0.15) / 0.35))
    star = smooth([(0, -60), (12, -12), (60, 0), (12, 12), (0, 60), (-12, 12), (-60, 0), (-12, -12)], tension=0.2)
    c.save()
    c.translate(x, y)
    c.scale(s * k, s * k)
    fill(c, star, rgb("FFF6B0"))
    stroke(c, star, rgb("F2B705"), 4)
    c.restore()


def burst(c, x: float, y: float, age: float, s: float) -> None:
    """The comic "WHACK" burst where a blow lands: a jagged yellow star with a red heart, popping and fading."""
    if not 0 <= age < 0.45:
        return
    k = anim.back_out(age / 0.1) * (1 - anim.ease_in((age - 0.2) / 0.25))
    pts = [(math.cos(math.radians(a)) * (90 if n % 2 else 46), math.sin(math.radians(a)) * (90 if n % 2 else 46))
           for n, a in enumerate(range(0, 360, 30))]
    star = smooth(pts, tension=0.1)
    c.save()
    c.translate(x, y)
    c.rotate(15 * age)
    c.scale(s * k, s * k)
    fill(c, star, rgb("FFE066"))
    stroke(c, star, rgb("D9480F"), 6)
    fill(c, smooth([(p[0] * 0.5, p[1] * 0.5) for p in pts], tension=0.1), rgb("FA5252"))
    c.restore()


def bolt_icon(c, x: float, y: float, size: float, color: int) -> None:
    p = smooth([(-12, -40), (14, -40), (2, -8), (18, -8), (-14, 42), (-4, 4), (-20, 4)], tension=0.1)
    c.save()
    c.translate(x, y)
    c.scale(size / 80, size / 80)
    fill(c, oval(0, 0, 52, 52), rgb("1F2A44", 0.85))
    fill(c, p, color)
    stroke(c, p, tone(color, 0.6), 4)
    c.restore()


def icons(c, cx: float, cy: float, width: float, n: int, age: float) -> None:
    """Screen space: ``n`` lightning-bolt icons popping up one by one in a row centred on (cx, cy) across ``width``,
    the last one red and bigger: a scoreboard."""
    step = min(150.0, width / max(n, 1))
    for k in range(n):
        born = 0.11 * k
        if age < born:
            break
        pop = anim.back_out((age - born) / 0.18)
        last = k == n - 1
        bolt_icon(c, cx + (k - (n - 1) / 2) * step, cy, (150 if last else 120) * pop,
                  rgb("E74C3C") if last else rgb("FFD43B"))


def tufts(c, brows: list, age: float, s: float, t: float) -> None:
    """His eyebrows burnt into two smoking tufts, drifting up and away."""
    if not 0 <= age < 1.6:
        return
    for k, (x, y) in enumerate(brows):
        u = anim.ease_out(age / 1.6)
        px, py = x + (k - 0.5) * 260 * s * u + 30 * s * math.sin(t * 6 + k), y - 520 * s * u
        tuft = smooth([(-32, 0), (-10, -16), (14, -12), (34, 2), (10, 12), (-14, 10)], tension=0.9)
        c.save()
        c.translate(px, py)
        c.rotate(25 * math.sin(t * 5 + k))
        c.scale(s * 2.4, s * 2.4)  # big enough to read: a tuft the size of the brow it was
        fill(c, oval(0, -6, 30, 16), rgb("FF8A2A", 0.7 * (1 - u)), 4)  # still smouldering
        fill(c, tuft, rgb("3A2414", 1 - 0.5 * u))
        stroke(c, tuft, rgb("1E120A", 1 - 0.5 * u), 3)
        c.restore()
        for j in range(3):  # its smoke trail
            fill(c, oval(px - (k - 0.5) * 40 * s * j, py + 60 * s * (j + 1), 24 * s * (j + 1), 20 * s * (j + 1)),
                 rgb("9A9A9E", 0.5 * (1 - u) / (j + 1)), 4)


def sole(c, x: float, y: float, age: float, s: float) -> None:
    """The boot's sole blasted off the foot at (x, y), flying out and down, spinning."""
    if not 0 <= age < 1.0:
        return
    px, py = x - 500 * age * s, y - 200 * age * s + 1400 * age * age * s
    c.save()
    c.translate(px, py)
    c.rotate(-720 * age)
    c.scale(s, s)
    shape(c, rrect(-60, -12, 60, 12, 8), rgb("3D2213"), shade=0.9, line=4)
    c.restore()


NAIL_UP, NAIL_SIDE, NAIL_G = 700.0, -110.0, 2800.0  # a short high pop, over the open grass: it lands in frame


def toenail_lands(y: float, ground: float, s: float) -> float:
    """How long after launch from height ``y`` the toenail comes down on ``ground`` (its arc in ``toenail``)."""
    a, b, c_ = NAIL_G / 2 * s, -NAIL_UP * s, y - ground
    return (-b + math.sqrt(max(0.0, b * b - 4 * a * c_))) / (2 * a)


def toenail(c, x: float, y: float, age: float, s: float, ground: float) -> tuple:
    """The toenail launched from (x, y): up in a high spinning arc, landing on ``ground``. -> (where it is, landed)."""
    px = x + NAIL_SIDE * age * s
    py = y - NAIL_UP * age * s + NAIL_G / 2 * age * age * s
    landed = py >= ground and age > 0.2
    if landed:
        py = ground
    c.save()
    c.translate(px, py)
    c.rotate(0 if landed else 900 * age)
    c.scale(s, s)
    shape(c, oval(0, 0, 40, 28), rgb("FFF4E2"), shade=0.88, line=6)
    fill(c, oval(-9, -6, 13, 8), rgb("FFFFFF"))
    c.restore()
    return (px, py), landed


def pebble(c, x: float, y: float, age: float, s: float) -> None:
    """A pebble tipping off a ledge at (x, y) and tumbling down, small against the drop."""
    if age < 0:
        return
    px, py = x + 60 * age * s, y + 30 * s * anim.ease_in(min(age, 0.5) / 0.5) + max(0.0, age - 0.5) ** 2 * 900 * s
    c.save()
    c.translate(px, py)
    c.rotate(240 * age)
    c.scale(s, s)
    shape(c, smooth([(-18, -6), (-4, -18), (16, -10), (18, 8), (0, 16), (-16, 10)], tension=0.8), rgb("8C8378"),
          shade=0.82, line=3)
    c.restore()


def sweat(c, head: tuple, t: float, s: float) -> None:
    """Drops of sweat springing off both sides of a head."""
    for k in range(4):
        u = ((t * 1.8) + k * 0.25) % 1.0
        side = -1 if k % 2 else 1
        x = head[0] + side * (130 + 140 * u) * s
        y = head[1] + (60 - 160 * u + 260 * u * u) * s
        drop = smooth([(0, -22), (12, 2), (0, 14), (-12, 2)], tension=0.9)
        c.save()
        c.translate(x, y)
        c.scale(s * (1 - 0.4 * u), s * (1 - 0.4 * u))
        fill(c, drop, rgb("9BD7FF", 0.9 * (1 - u)))
        stroke(c, drop, rgb("3F8FC4", 0.9 * (1 - u)), 3)
        c.restore()


def stars(c, head: tuple, t: float, s: float) -> None:
    """Dizzy stars circling a head."""
    star = smooth([(0, -20), (6, -6), (20, -4), (9, 6), (12, 20), (0, 12), (-12, 20), (-9, 6), (-20, -4), (-6, -6)],
                  tension=0.1)
    for k in range(4):
        a = t * 5 + k * math.pi / 2
        c.save()
        c.translate(head[0] + math.cos(a) * 170 * s, head[1] + math.sin(a) * 50 * s)
        c.scale(s * 1.6, s * 1.6)
        fill(c, star, rgb("FFE066"))
        stroke(c, star, rgb("C99A06"), 3)
        c.restore()


def splash(c, x: float, y: float, age: float, s: float, seed: int = 4) -> None:
    """Water dumped over a head at (x, y): a gush, droplets bursting out and falling, then steam rising off it."""
    if age >= 0.3:  # the steam: white puffs climbing off the doused hair
        for k in range(4):
            u = ((age - 0.3) * 0.8 + k * 0.25) % 1.0
            fill(c, oval(x + (k - 1.5) * 50 * s, y - 120 * s - 380 * s * u, (40 + 50 * u) * s, (36 + 44 * u) * s),
                 rgb("F4F7FA", 0.75 * (1 - u)), 6)
    if not 0 <= age < 1.1:
        return
    r = random.Random(seed)
    if age < 0.35:
        fill(c, smooth([(x - 50 * s, y - 220 * s), (x + 50 * s, y - 220 * s), (x + 120 * s, y + 60 * s),
                        (x - 120 * s, y + 60 * s)], tension=0.6), rgb("7EC8F2", 0.8))
    for _ in range(22):
        a = math.radians(-170 + 160 * r.random())
        v = 500 + 600 * r.random()
        px = x + math.cos(a) * v * age * s
        py = y + math.sin(a) * v * age * s + 1600 * age * age * s
        fill(c, oval(px, py, 11 * s, 14 * s), rgb("9BD7FF", 0.9 * (1 - age / 1.1)))
