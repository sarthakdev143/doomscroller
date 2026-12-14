"""The story Shorts' 2.5D set library: each set a multiplane stack of layers (draw(canvas, t, state), a depth: 0 the
sky .. 1 where the cast stands, above 1 in front of them, passing the lens) plus where the cast stands in it. World
units are the 1080x1920 frame at zoom 1. A ground the camera travels far along (a road under a moving truck) tiles,
so a follow never runs off its edge. ``state``: "storm" 0..1, "t" seconds into the shot, "burn" (a set on fire, 0..1),
"struck" (seconds since a strike in this shot, or None), "speed" (how fast the world scrolls past a vehicle's cab).
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from functools import wraps

import skia

from . import anim, fx, lake
from .lake import P, _cloud_path, _crest, _flower, _gradient, _tuft, pine, round_tree
from .paint import fill, oval, rgb, rrect, shape, smooth, stroke, tone

W, H = lake.W, lake.H
WOOD, WOOD_DARK, WOOD_LIGHT = rgb("8A5A34"), rgb("5E3B20"), rgb("B07A48")
GLASS = rgb("A9D6EE")


@dataclass
class Set:
    layers: list  # [(draw, depth)], drawn far to near; the cast stands at depth 1
    floor: float  # the cast's feet (world y)
    scale: float  # the cast's size here (world units per character unit)
    spots: list  # where the lead and the others stand: [(x, y, depth, size)], y/size None for floor/scale
    place: str  # the sound's place (audio.FOLEY["places"])
    bolt_from: tuple = (None, -900)  # where a bolt comes from (x None: above whoever it hits)
    strike_point: tuple | None = None  # what a bolt hits when the one it aims at runs from it (a tower's roof)
    extra: dict = field(default_factory=dict)


def _tiled(draw_one, period: float, lo: float = -2600, hi: float = 5200):
    """Draw ``draw_one(c, x0)`` every ``period`` world units across [lo, hi]: a ground that never ends."""
    def draw(c, *args):
        k = math.floor(lo / period)
        while k * period < hi:
            draw_one(c, k * period, *args)
            k += 1
    return draw


# ------------------------------------------------------------------ shared pieces

# A static layer drawn once: (layer, args, kwargs, canvas w, h) -> skia.Picture. No lock: under CPython a dict
# write is atomic and playing a Picture is thread-safe, so a concurrent render at worst records a layer twice.
_PICTURES: dict = {}
_BOUNDS = skia.Rect.MakeLTRB(-5000, -3000, 9000, 5000)  # covers every set, so a replay is never culled


def _static(draw):
    """A set layer that ignores the clock: its paths are built once into a Picture and replayed under the camera's
    transform every frame (keyed by the layer, its arguments and the canvas size)."""
    @wraps(draw)
    def layer(c, t, s, *args, **kwargs):
        size = c.getBaseLayerSize()
        key = (draw, args, tuple(kwargs.items()), size.width(), size.height())
        pic = _PICTURES.get(key)
        if pic is None:
            recorder = skia.PictureRecorder()
            draw(recorder.beginRecording(_BOUNDS), *args, **kwargs)
            pic = _PICTURES[key] = recorder.finishRecordingAsPicture()
        c.drawPicture(pic)
    return layer


def stormy_sky(c, t, s):
    lake.sky(c, t, {**s, "storm": max(s.get("storm", 1.0), 0.75)})


@_static
def far_ridge(c, y=1040, color=None, seed=7):
    """A forested ridge on the horizon, tiled: dark pines on a hazy hill."""
    r = random.Random(seed)
    color = color or P["pine_far"]
    hill = smooth([(-2700, H + 300), (-2700, y + 40)] + [(x, y - 30 * math.sin(x / 260) - 20 * math.sin(x / 97))
                                                           for x in range(-2600, 5300, 160)]
                  + [(5400, y + 40), (5400, H + 300)], tension=0.8)
    _gradient(c, hill, P["hill_far"], P["hill_far_low"], y - 60, y + 400)
    x = -2600
    while x < 5200:
        h = 60 + r.random() * 50
        pine(c, x, y + 8 - 30 * math.sin(x / 260) - 20 * math.sin(x / 97), h, tone(color, 0.9 + 0.2 * r.random()))
        x += 22 + r.random() * 30


def grass_ground(c, y0: float, seed: int, t: float, tufts: int = 120, lo: float = -2600, hi: float = 5200):
    top = smooth([(lo, H + 600), (lo, y0)] + [(x, y0 + 12 * math.sin(x / 300)) for x in range(int(lo), int(hi), 300)]
                 + [(hi, y0), (hi, H + 600)], tension=0.8)
    _gradient(c, top, P["grass"], P["grass_low"], y0, H)
    _crest(c, top, tone(P["grass"], 1.2, alpha=0.7), (0, 18), 6)
    r = random.Random(seed)
    for _ in range(tufts):
        x, y = lo + r.random() * (hi - lo), y0 + 30 + r.random() * (H - y0 + 200)
        _tuft(c, x, y, 0.6 + (y - y0) / (H - y0) * 0.7, t, int(x))


def branch(c, t, s, x=1180, y=-60, flip=1, length=700):
    """A pine bough hanging into the top corner, close to the lens (the strongest parallax and blur), clear of the
    faces below the caption line: a drooping limb with layered fans of needles."""
    sway = 3 * anim.noise(t, 3, 0.5)
    c.save()
    c.translate(x, y)
    c.scale(flip, 1)
    c.rotate(150 + sway)
    stroke(c, smooth([(0, 0), (length * 0.5, 60), (length, 150)], closed=False), P["trunk"], 30)
    for k in range(7):
        u = 0.2 + 0.12 * k
        bx, by = length * u, 60 * u + 90 * u * u
        size = 1.25 - 0.1 * k
        for layer, shade in ((0, 0.6), (1, 0.8)):
            fan = smooth([(bx - 90 * size, by + 10 + layer * 18), (bx, by - 70 * size + layer * 18),
                          (bx + 90 * size, by + 10 + layer * 18), (bx, by + 120 * size + layer * 10)], tension=0.9)
            fill(c, fan, tone(P["pine"], shade))
    c.restore()


@_static
def bushes(c, xs=((-40, H - 60, 1.3), (1100, H - 30, 1.2))):
    for x, y, size in xs:
        bush = _cloud_path(x, y, size)
        shape(c, bush, P["bush"], shade=0.78, line=0)
        _crest(c, bush, tone(P["bush"], 1.25, alpha=0.6), (8, 16), 5)


def reeds_front(c, t, s):
    for k in range(10):  # reeds right at the lens in the bottom corner, sliding past on any camera move
        x = -140 + k * 22 + (k % 3) * 9
        tip = (x + 22 * anim.noise(t, k, 1.1) + 14, H - 250 - (k % 4) * 45)
        reed = skia.Path()
        reed.moveTo(x, H + 60)
        reed.quadTo(x + 8, H - 120, *tip)
        stroke(c, reed, tone(P["reed"], 0.75 + 0.06 * (k % 3)), 14)
        fill(c, oval(tip[0], tip[1] - 30, 10, 34), rgb("6B4A2A"))


# ------------------------------------------------------------------ the fire lookout tower (1942)

@_static
def tower_hill(c):
    hill = smooth([(-500, H + 400), (-500, 1520), (100, 1430), (560, 1395), (1000, 1430), (1600, 1520),
                   (1600, H + 400)], tension=0.8)
    _gradient(c, hill, P["hill"], P["hill_low"], 1390, H)
    _crest(c, hill, tone(P["hill_low"], 1.2, alpha=0.7), (0, 16), 6)
    for x, h in ((-80, 300), (40, 380), (1010, 340), (1120, 420)):
        pine(c, x, 1480, h, P["pine"])


TOWER = (560.0, 1420.0)  # the tower's foot (world)


def tower(c, t, s):
    """The 1942 fire lookout: splayed wooden legs braced in X, zigzag stairs, a glazed cab and a pyramid roof; on fire
    by s["burn"]."""
    x0, y0 = TOWER
    top = y0 - 760
    for sx in (-1, 1):
        stroke(c, smooth([(x0 + sx * 170, y0), (x0 + sx * 95, top)], closed=False), WOOD_DARK, 18)
    for k in range(4):  # X braces between the legs
        ya, yb = y0 - k * 190, y0 - (k + 1) * 190
        wa, wb = 170 - 75 * k / 4, 170 - 75 * (k + 1) / 4
        for a, b in (((x0 - wa, ya), (x0 + wb, yb)), ((x0 + wa, ya), (x0 - wb, yb))):
            line = skia.Path()
            line.moveTo(*a)
            line.lineTo(*b)
            stroke(c, line, WOOD, 9)
        rail = skia.Path()
        rail.moveTo(x0 - wb, yb)
        rail.lineTo(x0 + wb, yb)
        stroke(c, rail, WOOD, 10)
    stairs = skia.Path()  # zigzag flights up the right side
    for k in range(4):
        ya, yb = y0 - k * 190, y0 - (k + 1) * 190
        xa, xb = (x0 + 40, x0 + 150 - 18 * k) if k % 2 == 0 else (x0 + 150 - 18 * k, x0 + 40)
        stairs.moveTo(xa, ya)
        stairs.lineTo(xb, yb)
    stroke(c, stairs, WOOD_LIGHT, 8)
    cab = rrect(x0 - 150, top - 190, x0 + 150, top, 6)
    shape(c, cab, WOOD, shade=0.85)
    for k in range(3):  # the windows all round
        shape(c, rrect(x0 - 132 + k * 92, top - 172, x0 - 56 + k * 92, top - 70, 4), GLASS, shade=0.9, line=4)
    shape(c, rrect(x0 - 180, top - 12, x0 + 180, top + 8, 3), WOOD_DARK, shade=1, line=4)  # the catwalk
    roof = smooth([(x0 - 190, top - 182), (x0 + 190, top - 182), (x0, top - 300)], tension=0.2)
    shape(c, roof, rgb("6E3A2A"), shade=0.82)
    if s.get("burn", 0) > 0.01:
        fx.flames(c, x0 - 60, top - 150, 190, t, s["burn"], seed=5)
        fx.flames(c, x0 + 80, top - 40, 160, t + 0.4, s["burn"] * 0.8, seed=9)
        fx.smoke(c, [(t - k * 0.4, x0, top - 300, 50, 0.5) for k in range(4)], t)


def tower_ground(c, t, s):
    grass_ground(c, 1690, 11, t, tufts=60, lo=-900, hi=2000)
    for x, y, sc in ((140, 1760, 1.4), (930, 1740, 1.1), (760, 1880, 1.8)):
        rock = smooth([(x - 60 * sc, y), (x - 44 * sc, y - 34 * sc), (x, y - 50 * sc), (x + 46 * sc, y - 30 * sc),
                       (x + 62 * sc, y)], tension=0.8)
        shape(c, rock, P["rock"], shade=0.78, line=0)
        _crest(c, rock, tone(P["rock"], 1.25, alpha=0.7), (6, 10), 3)


# ------------------------------------------------------------------ the mountain road, its cliff, the truck

CLIFF_X = 2350.0  # where the road falls away (world x)
ROAD = (1600.0, 1780.0)  # the road's far and near edges (world y)


@_static
def valley(c):
    r = random.Random(3)
    for y, color, low in ((1150, P["hill_far"], P["hill_far_low"]), (1300, P["hill"], P["hill_low"])):
        hill = smooth([(-2700, H + 600)] + [(x, y + 40 * math.sin(x / 330 + y)) for x in range(-2700, 5400, 240)]
                      + [(5400, H + 600)], tension=0.9)
        _gradient(c, hill, color, low, y - 40, H)
    for _ in range(70):
        x = -2600 + r.random() * 7800
        pine(c, x, 1330 + r.random() * 80, 50 + r.random() * 40, tone(P["pine_far"], 0.9 + 0.2 * r.random()))


def _road_piece(c, x0):
    if x0 >= CLIFF_X:
        return
    far, near = ROAD
    end = min(x0 + 400, CLIFF_X)
    fill(c, rrect(x0 - 2, far - 70, end + 2, far, 0), P["grass_low"])  # the verge
    fill(c, rrect(x0 - 2, far, end + 2, near, 0), rgb("5B5E63"))  # the asphalt
    fill(c, rrect(x0 - 2, near, end + 2, H + 600, 0), rgb("7A6A54"))  # the dirt shoulder and the slope below
    dash = rrect(x0 + 60, (far + near) / 2 - 7, min(x0 + 220, end), (far + near) / 2 + 7, 4)
    fill(c, dash, rgb("F2C94C"))
    post = rrect(x0 + 300, far - 120, x0 + 318, far - 20, 3)  # the guardrail
    if x0 + 318 < CLIFF_X:
        shape(c, post, rgb("D9D9D9"), shade=0.85, line=3)
    fill(c, rrect(x0 - 2, far - 110, end + 2, far - 94, 4), rgb("C9CCCF"))
    for k in range(6):  # pebbles on the shoulder
        fill(c, oval(x0 + 40 + k * 63, near + 30 + (k % 3) * 22, 9, 5), rgb("5E5242"))


@_static
def road_ground(c):
    """The road, and where it ends: a sheer rock face falling away past CLIFF_X into the hazy valley far below."""
    _tiled(_road_piece, 400)(c)
    void = skia.Path()  # the drop: nothing under the road's end but air, down to a hazy valley floor far below
    void.addRect(skia.Rect.MakeLTRB(CLIFF_X, ROAD[0] - 72, CLIFF_X + 3000, H + 900))
    _gradient(c, void, rgb("B9D3E0"), rgb("4E6A7C"), ROAD[0] - 72, H + 400)
    r = random.Random(17)
    for _ in range(14):  # treetops tiny with distance, far down
        pine(c, CLIFF_X + 80 + r.random() * 1600, ROAD[1] + 380 + r.random() * 260, 26 + r.random() * 18,
             rgb("4F6E66"))
    lip = smooth([(CLIFF_X - 60, ROAD[0] - 72), (CLIFF_X + 6, ROAD[0] - 60), (CLIFF_X + 14, ROAD[0] + 20),
                  (CLIFF_X - 4, ROAD[1] - 30), (CLIFF_X + 8, ROAD[1] + 40), (CLIFF_X - 50, ROAD[1] + 260),
                  (CLIFF_X - 140, H + 900), (CLIFF_X - 220, H + 900)], tension=0.6)
    _gradient(c, lip, rgb("8C7A62"), rgb("3E3428"), ROAD[0], H + 300)  # the rock face, falling away under the road
    for k in range(5):  # cracks down it
        y = ROAD[0] + 40 + k * 110
        stroke(c, smooth([(CLIFF_X - 10 - k * 14, y), (CLIFF_X - 30 - k * 14, y + 50), (CLIFF_X - 20 - k * 14, y + 90)],
                         closed=False), rgb("2E261C"), 5)


def _roadside_front(c, x0):
    if x0 < CLIFF_X:  # low roadside scrub and a marker post along the bottom: it sweeps past, never over a face
        bush = _cloud_path(x0, H + 40, 1.6)
        shape(c, bush, tone(P["bush"], 0.85), shade=0.8, line=0)
        shape(c, rrect(x0 + 260, H - 260, x0 + 290, H + 200, 6), rgb("F2F2F2"), shade=0.85, line=4)
        fill(c, rrect(x0 + 260, H - 240, x0 + 290, H - 210, 0), rgb("C0392B"))


@_static
def road_front(c):
    _tiled(_roadside_front, 1300)(c)


def truck(c, x: float, y: float, scale: float, t: float, speed: float, tilt: float = 0.0, look_in=None) -> None:
    """The ranger's 1960s pickup, side on, facing right: its feet (the tyres' contact) at (x, y). ``look_in(c)`` draws
    the driver in the cab before the door goes on, so he shows through the window. ``tilt`` (degrees) tips it nose
    down over an edge."""
    green, dark = rgb("4E6B3A"), rgb("33472A")
    c.save()
    c.translate(x, y)
    c.rotate(tilt)
    c.scale(scale, scale)
    bob = 3 * math.sin(t * 17) if speed else 0.0
    fill(c, rrect(-330, -330 + bob, 40, -190 + bob, 20), rgb("2A2F33"))  # the cab's dark inside
    if look_in:
        look_in(c, bob)
    body = skia.Path()
    body.addRRect(skia.RRect.MakeRectXY(skia.Rect.MakeLTRB(-470, -230 + bob, 470, -70 + bob), 26, 26))
    cab = skia.Path()
    cab.addRRect(skia.RRect.MakeRectXY(skia.Rect.MakeLTRB(-350, -360 + bob, 60, -200 + bob), 34, 34))
    window = skia.Path()
    window.addRRect(skia.RRect.MakeRectXY(skia.Rect.MakeLTRB(-320, -335 + bob, 30, -215 + bob), 18, 18))
    shell = skia.Op(skia.Op(body, cab, skia.PathOp.kUnion_PathOp), window, skia.PathOp.kDifference_PathOp)
    shape(c, shell, green, shade=0.82)
    fill(c, rrect(80, -215 + bob, 450, -205 + bob, 4), dark)  # the bed's rim
    shape(c, rrect(-150, -160 + bob, -100, -150 + bob, 4), rgb("C9CCCF"), shade=0.9, line=2)  # door handle
    stroke(c, smooth([(60, -220 + bob), (60, -80 + bob)], closed=False), dark, 5)  # the door's back edge
    shape(c, oval(462, -150 + bob, 18, 26), rgb("FFE9A8"), shade=0.9, line=3)  # headlight
    shape(c, rrect(440, -100 + bob, 490, -72 + bob, 8), rgb("C9CCCF"), shade=0.85, line=3)  # bumper
    for wx in (-300, 300):
        shape(c, oval(wx, -60, 78, 78), rgb("1E1E1E"), shade=0.8, line=4)
        shape(c, oval(wx, -60, 40, 40), rgb("BFC3C7"), shade=0.85, line=3)
        spin = math.radians(-t * speed * 0.7)
        for k in range(3):  # spokes, so the wheels visibly turn
            a = spin + k * 2 * math.pi / 3
            spoke = skia.Path()
            spoke.moveTo(wx, -60)
            spoke.lineTo(wx + math.cos(a) * 34, -60 + math.sin(a) * 34)
            stroke(c, spoke, rgb("7C8186"), 6)
    fill(c, oval(0, 4, 520, 22), rgb("1E2A18", 0.25), 8)  # its shadow on the road
    c.restore()


# ------------------------------------------------------------------ the truck's cab, from the passenger seat

def _scrolling(draw, depth: float):
    """A view through a moving vehicle's window: ``draw`` slid left by how far the truck has gone (``state`` speed x
    time), farther things slower; tiled twice so it never runs out."""
    def layer(c, t, s):
        shift = (s.get("speed", 0) * t * depth) % 1680
        for k in (0, 1):
            c.save()
            c.translate(-shift + k * 1680, 0)
            draw(c, t, s)
            c.restore()
    return layer


@_static
def cab_trees(c):
    r = random.Random(12)
    for k in range(9):
        x = k * 190 + r.random() * 60
        (round_tree if k % 3 == 0 else pine)(c, x, 1300, 380 + r.random() * 160, tone(P["pine"], 0.85 + 0.2 * r.random()))


WINDOW = (150.0, 560.0, 1000.0, 1180.0)  # the driver's door window, through which the world goes by (world)


@_static
def cab_inside(c):
    """The cab around him: the driver's door with its window open on the world, the back wall, the bench seat."""
    l, top, r, bottom = WINDOW
    inside = skia.Path()
    inside.addRect(skia.Rect.MakeLTRB(-600, -800, W + 600, H + 800))
    hole = skia.Path()
    hole.addRRect(skia.RRect.MakeRectXY(skia.Rect.MakeLTRB(l, top, r, bottom), 60, 60))
    wall = skia.Op(inside, hole, skia.PathOp.kDifference_PathOp)
    _gradient(c, wall, rgb("56704A"), rgb("2F3F2A"), top - 400, H)
    stroke(c, hole, rgb("23301F"), 26)  # the window's rubber seal
    stroke(c, hole, rgb("8FA382", 0.6), 6)
    fill(c, rrect(l + 120, bottom + 90, r - 120, bottom + 150, 20), rgb("2A3825"))  # the door pull
    seat = smooth([(-600, 1460), (W + 600, 1460), (W + 600, H + 800), (-600, H + 800)], tension=0.1)
    _gradient(c, seat, rgb("A8352E"), rgb("6E1E1A"), 1460, H)  # a red vinyl bench seat, tuck-and-roll
    for y in range(1500, H + 200, 70):
        stroke(c, smooth([(-600, y), (W + 600, y)], closed=False), rgb("5A1612"), 6)
        stroke(c, smooth([(-600, y + 10), (W + 600, y + 10)], closed=False), rgb("D9675E", 0.5), 3)


WHEEL = (560.0, 1480.0)  # the steering wheel's hub (world): his hands go to its rim


@_static
def cab_wheel(c):
    """The steering wheel in front of him, at his chest."""
    wx, wy = WHEEL
    stroke(c, oval(wx, wy, 230, 70), rgb("1F1F1F"), 30)
    stroke(c, smooth([(wx, wy), (wx, wy + 220)], closed=False), rgb("2A2A2A"), 34)


def cab_dash(c, t, s):
    dash = smooth([(-600, 1640), (W + 600, 1600), (W + 600, H + 800), (-600, H + 800)], tension=0.1)
    _gradient(c, dash, rgb("3E5536"), rgb("1E2A1A"), 1600, H)
    for k, x in enumerate((240, 420)):  # dials
        shape(c, oval(x, 1730, 56, 56), rgb("E9E2CF"), shade=0.9, line=5)
        needle = skia.Path()
        needle.moveTo(x, 1730)
        a = math.radians(-140 + 70 * k + 20 * math.sin(t * 2))
        needle.lineTo(x + math.cos(a) * 44, 1730 + math.sin(a) * 44)
        stroke(c, needle, rgb("C0392B"), 5)


@_static
def pillar(c):
    fill(c, smooth([(1000, -800), (1500, -800), (1500, H + 800), (1060, H + 800)], tension=0.1), rgb("1C2618"))


# ------------------------------------------------------------------ the ranger station

@_static
def station_trees(c):
    r = random.Random(21)
    x = -600
    while x < 1700:
        pine(c, x, 1420, 420 + r.random() * 260, tone(P["pine"], 0.82 + 0.18 * r.random()))
        x += 90 + r.random() * 70


def station(c, t, s):
    """A log ranger station with a porch, a door, windows, a carved sign and a flag on its pole."""
    l, r, base = 250.0, 1010.0, 1520.0
    top = base - 330
    logs = rrect(l, top, r, base, 8)
    shape(c, logs, WOOD, shade=0.85)
    for k in range(8):  # the log courses
        y = top + 20 + k * 40
        stroke(c, smooth([(l + 6, y), (r - 6, y)], closed=False), WOOD_DARK, 5)
        for x in (l - 10, r + 10):
            shape(c, oval(x, y, 16, 16), WOOD_LIGHT, shade=0.85, line=3)
    roof = smooth([(l - 90, top + 20), (r + 90, top + 20), (r - 60, top - 210), (l + 60, top - 210)], tension=0.1)
    shape(c, roof, rgb("5A4636"), shade=0.8)
    shape(c, rrect(560, base - 230, 680, base, 6), WOOD_DARK, shade=0.85)  # the door
    for x in (340, 800):
        shape(c, rrect(x, top + 90, x + 140, top + 210, 6), GLASS, shade=0.9, line=5)
        stroke(c, smooth([(x + 70, top + 90), (x + 70, top + 210)], closed=False), WOOD_DARK, 5)
    shape(c, rrect(470, top - 120, 770, top - 50, 10), rgb("E8D9B0"), shade=0.9, line=5)  # the sign
    fill(c, rrect(500, top - 96, 740, top - 84, 4), rgb("6B4A2A"))
    fill(c, rrect(530, top - 76, 710, top - 68, 3), rgb("6B4A2A"))
    shape(c, rrect(l - 30, base - 20, r + 30, base + 22, 6), WOOD_LIGHT, shade=0.85)  # the porch boards
    stroke(c, smooth([(160, base + 20), (160, top - 380)], closed=False), rgb("BFC3C7"), 12)  # the flagpole
    wave = 14 * math.sin(t * 5)
    flag = smooth([(166, top - 370), (300, top - 360 + wave), (300, top - 290 + wave), (166, top - 300)], tension=0.5)
    shape(c, flag, rgb("C0392B"), shade=0.85, line=3)


def station_ground(c, t, s):
    grass_ground(c, 1540, 31, t, tufts=50, lo=-900, hi=2000)
    path = smooth([(560, 1545), (680, 1545), (900, H + 300), (300, H + 300)], tension=0.2)
    fill(c, path, rgb("C2A57A"))


# ------------------------------------------------------------------ the backyard

@_static
def yard_trees(c):
    for x, h, kind in ((-80, 520, 0), (140, 420, 1), (900, 560, 0), (1120, 480, 1), (1300, 520, 0)):
        (round_tree if kind else pine)(c, x, 1260, h, P["leaf"] if kind else P["pine"])


@_static
def house(c):
    """The back of the house: white clapboard siding, a window with curtains, the back door and its steps."""
    wall = rrect(-500, 820, 760, 1420, 0)
    fill(c, wall, rgb("EDE7DA"))
    for y in range(840, 1420, 34):
        stroke(c, smooth([(-500, y), (760, y)], closed=False), rgb("CFC6B4"), 4)
    shape(c, rrect(60, 950, 330, 1170, 6), GLASS, shade=0.9, line=8)
    for x in (60, 270):  # curtains
        fill(c, rrect(x, 950, x + 60, 1170, 10), rgb("E7A0A0"))
    shape(c, rrect(480, 1060, 640, 1400, 6), rgb("7A9BB0"), shade=0.85)  # the back door
    shape(c, rrect(450, 1400, 670, 1440, 4), rgb("BDB3A2"), shade=0.85, line=4)
    roof = smooth([(-560, 830), (820, 830), (820, 760), (-560, 760)], tension=0.1)
    shape(c, roof, rgb("6A4A3A"), shade=0.8)


@_static
def fence(c):
    for x in range(-500, 1700, 70):
        picket = smooth([(x, 1520), (x, 1330), (x + 22, 1300), (x + 44, 1330), (x + 44, 1520)], tension=0.2)
        shape(c, picket, rgb("F4F1EA"), shade=0.88, line=4)
    fill(c, rrect(-500, 1360, 1700, 1380, 3), rgb("D8D2C6"))
    fill(c, rrect(-500, 1460, 1700, 1480, 3), rgb("D8D2C6"))


LINE_Y = 1330.0  # the clothesline's height (world): where she reaches up to
LAUNDRY = [(150, 150, 210, rgb("FFFFFF")), (360, 110, 150, rgb("9EC5E8")), (530, 150, 230, rgb("F4D06F")),
           (760, 120, 160, rgb("E8A0A8"))]  # (x, width, drop, colour) of each piece on the line


def clothesline(c, t, s):
    """Two T-poles and the line, with sheets and shirts swaying; after a strike (s["struck"]) they hang singed black
    and smoking, a hole burnt through each."""
    for x in (-40, 1040):
        stroke(c, smooth([(x, 1640), (x, LINE_Y - 30)], closed=False), WOOD_DARK, 16)
        stroke(c, smooth([(x - 50, LINE_Y - 30), (x + 50, LINE_Y - 30)], closed=False), WOOD_DARK, 12)
    sag = smooth([(-40, LINE_Y - 30), (500, LINE_Y + 20), (1040, LINE_Y - 30)], closed=False)
    stroke(c, sag, rgb("DDDDDD"), 4)
    burnt = s.get("struck") is not None and s["struck"] >= 0
    for k, (x, w, drop, color) in enumerate(LAUNDRY):
        y = LINE_Y + 20 - 40 * abs(x - 500) / 540
        sway = 10 * anim.noise(t, k, 1.2)
        piece = smooth([(x - w / 2, y), (x + w / 2, y), (x + w / 2 + sway, y + drop), (x + sway * 0.5, y + drop + 12),
                        (x - w / 2 + sway, y + drop)], tension=0.4)
        shape(c, piece, rgb("241C16") if burnt else color, shade=0.88, line=4)
        if burnt:
            fill(c, oval(x + sway * 0.4, y + drop * 0.55, w * 0.28, drop * 0.2), rgb("0B0806"))  # the burnt hole
            fx.smoke(c, [(t - k * 0.3 - j * 0.45, x, y + drop * 0.3, 26, 0.3) for j in range(4)], t)
        for px in (x - w / 2 + 14, x + w / 2 - 14):  # the pegs
            fill(c, rrect(px - 5, y - 12, px + 5, y + 14, 3), rgb("B07A48"))


def yard_ground(c, t, s):
    grass_ground(c, 1540, 41, t, tufts=60, lo=-900, hi=2000)
    for x, y in ((120, 1720), (880, 1800), (980, 1640)):
        _flower(c, x, y, 1.3)


# ------------------------------------------------------------------ the library

SETS = {
    "lake": Set(layers=[*lake.LAYERS, (reeds_front, 1.8), (lake.foreground, 1.6)], floor=1880.0, scale=1.0,
                spots=[(430, None, 1.0, 1.0), (820, 1700, 0.86, 0.95), (180, 1740, 0.93, 1.0)], place="park"),
    "tower": Set(layers=[(stormy_sky, 0.03), (lake.mountains, 0.12), (far_ridge, 0.3), (tower_hill, 0.62),
                         (tower, 0.78), (tower_ground, 1.0), (branch, 1.75)],
                 floor=1820.0, scale=0.42, spots=[(380, None, 1.0, 1.0), (760, None, 1.0, 1.0)], place="park",
                 strike_point=(TOWER[0], TOWER[1] - 1060)),
    "road": Set(layers=[(stormy_sky, 0.03), (lake.mountains, 0.1), (far_ridge, 0.25), (valley, 0.5),
                        (road_ground, 1.0), (road_front, 1.8)],
                floor=1720.0, scale=0.8, spots=[(540, None, 1.0, 1.0), (300, None, 1.0, 1.0), (780, None, 1.0, 1.0)],
                place="park"),
    "cab": Set(layers=[(stormy_sky, 0.03), (_scrolling(lake.mountains, 0.25), 0.1),
                       (_scrolling(cab_trees, 1.0), 0.3), (cab_inside, 0.97), (cab_wheel, 1.06), (cab_dash, 1.12),
                       (pillar, 1.6)],
               floor=2080.0, scale=1.3, spots=[(500, None, 1.0, 1.0)], place="cabin", bolt_from=(300, 640)),
    "station": Set(layers=[(stormy_sky, 0.03), (lake.mountains, 0.12), (station_trees, 0.45), (station, 0.75),
                           (station_ground, 1.0), (branch, 1.75), (bushes, 1.6)],
                   floor=1800.0, scale=0.62, spots=[(430, None, 1.0, 1.0), (720, None, 1.0, 0.92)], place="park"),
    "backyard": Set(layers=[(stormy_sky, 0.03), (yard_trees, 0.35), (house, 0.62), (fence, 0.8),
                            (yard_ground, 1.0), (clothesline, 1.0), (bushes, 1.6)],
                    floor=1820.0, scale=0.7, spots=[(520, None, 1.0, 1.0), (800, None, 1.0, 1.0)], place="park"),
}
