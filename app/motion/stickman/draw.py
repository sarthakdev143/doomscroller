"""The stickman cast and props of a B2 (Colorful Hand-Drawn) Short, drawn in code as transparent PNG sprites
(docs/saas/motion-stickman.md). Ordinary round-headed stickmen in fine dark ink: dot eyes, a short mouth, brows that
carry the expression; identity comes from one prop (Roy's ranger hat, the wife's hair). Every pose is a whole drawn
contact pose, so a cut or a cross-fade never bends a limb through a prop.

    python -m app.motion.stickman.draw OUT_DIR      # writes every sprite the lightning Short uses
"""
from __future__ import annotations

import math
import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

INK, PAPER = (52, 40, 32, 255), (255, 252, 244, 255)
S = 1.0  # sprites are drawn on a 1000-unit tall figure box
W_LINE = 11

# Joint positions per pose, figure box 600 wide x 1000 tall, feet on y=980. Arms: shoulder at the neck end.
_STAND = {"head": (300, 170), "neck": (300, 255), "hip": (300, 600), "le": (230, 420), "lh": (205, 580),
          "re": (370, 420), "rh": (395, 580), "lk": (255, 790), "lf": (230, 975), "rk": (345, 790), "rf": (370, 975)}
POSES = {
    "stand": _STAND,
    "fish": {**_STAND, "re": (400, 360), "rh": (470, 300), "le": (360, 400), "lh": (450, 330)},
    "struck": {**_STAND, "head": (300, 175), "le": (200, 290), "lh": (150, 130), "re": (400, 290), "rh": (450, 130),
               "lk": (240, 790), "lf": (200, 975), "rk": (360, 790), "rf": (400, 975)},
    "shrug": {**_STAND, "le": (200, 380), "lh": (140, 300), "re": (400, 380), "rh": (460, 300)},
    "point": {**_STAND, "re": (420, 330), "rh": (560, 300)},
    "pour": {**_STAND, "re": (380, 260), "rh": (360, 90), "le": (240, 300), "lh": (300, 110)},
    "swing": {**_STAND, "head": (285, 175), "neck": (290, 258), "re": (420, 250), "rh": (540, 140), "le": (380, 300),
              "lh": (500, 180), "lk": (230, 790), "lf": (170, 975), "rk": (370, 780), "rf": (430, 975)},
    "hang": {**_STAND, "le": (210, 300), "lh": (190, 150), "re": (390, 300), "rh": (420, 150)},
    "lean_away": {**_STAND, "head": (230, 180), "neck": (245, 262), "hip": (300, 600), "le": (180, 420),
                  "lh": (150, 560), "re": (330, 400), "rh": (390, 330), "lk": (250, 790), "lf": (220, 975),
                  "rk": (350, 790), "rf": (400, 975)},
    "walk": {**_STAND, "le": (250, 420), "lh": (260, 580), "re": (350, 420), "rh": (330, 580), "lk": (230, 780),
             "lf": (170, 965), "rk": (360, 790), "rf": (420, 975)},
    "sit_drive": {"head": (300, 170), "neck": (300, 255), "hip": (300, 600), "le": (380, 400), "lh": (470, 430),
                  "re": (390, 440), "rh": (480, 470), "lk": (450, 610), "lf": (450, 800), "rk": (460, 620),
                  "rf": (460, 800)},
}
FACES = ("neutral", "shock", "dazed", "annoyed", "smug", "worried")


def _wobble(points, rng, amount=2.5):
    """A hand-drawn line: the polyline with a little irregularity, so the ink never looks ruled."""
    out = []
    for a, b in zip(points, points[1:]):
        for k in range(6):
            u = k / 6
            out.append((a[0] + (b[0] - a[0]) * u + rng.uniform(-amount, amount),
                        a[1] + (b[1] - a[1]) * u + rng.uniform(-amount, amount)))
    out.append(points[-1])
    return out


def _line(d, pts, rng, width=W_LINE, fill=INK):
    d.line(_wobble(pts, rng), fill=fill, width=width, joint="curve")
    for p in (pts[0], pts[-1]):
        d.ellipse((p[0] - width / 2, p[1] - width / 2, p[0] + width / 2, p[1] + width / 2), fill=fill)


def _face(d, c, r, face, rng):
    x, y = c
    eye = 7 if face != "shock" else 11
    for dx in (-r * 0.35, r * 0.35):
        if face == "dazed":  # little crosses: seeing stars
            d.line((x + dx - 9, y - 9, x + dx + 9, y + 9), fill=INK, width=5)
            d.line((x + dx - 9, y + 9, x + dx + 9, y - 9), fill=INK, width=5)
        else:
            d.ellipse((x + dx - eye, y - 8 - eye, x + dx + eye, y - 8 + eye), fill=INK)
    brows = {"shock": -26, "worried": -18, "annoyed": -6, "smug": -14}.get(face)
    if brows is not None:
        tilt = {"annoyed": 8, "worried": -8, "smug": 4}.get(face, 0)
        for side in (-1, 1):
            bx = x + side * r * 0.35
            d.line((bx - 16, y + brows - 18 + side * tilt * (-1 if face == "annoyed" else 1),
                    bx + 16, y + brows - 18 - side * tilt * (-1 if face == "annoyed" else 1)), fill=INK, width=5)
    my = y + r * 0.42
    if face == "shock":
        d.ellipse((x - 14, my - 16, x + 14, my + 18), outline=INK, width=5)
    elif face == "smug":
        d.arc((x - 26, my - 22, x + 26, my + 10), 20, 160, fill=INK, width=5)
    elif face == "worried":
        d.arc((x - 22, my - 2, x + 22, my + 24), 200, 340, fill=INK, width=5)
    elif face == "dazed":
        d.line(_wobble([(x - 22, my), (x - 7, my + 6), (x + 8, my - 4), (x + 22, my + 4)], rng, 1), fill=INK, width=5)
    else:
        d.line((x - 16, my + 2, x + 16, my + 2), fill=INK, width=5)


def figure(pose: str, face: str = "neutral", hat: bool = False, hair: str = "", seed: int = 1,
           singed: bool = False, scale: float = 1.0) -> Image.Image:
    """One stickman in a whole pose, transparent, 600x1000 units (x ``scale``)."""
    rng = random.Random(seed)
    j = POSES[pose]
    img = Image.new("RGBA", (600, 1000), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r = 78
    if hair in ("long", "long_frizz"):  # the wife: long hair falling behind the head
        hx, hy = j["head"]
        d.polygon([(hx - r - 6, hy - 20), (hx + r + 6, hy - 20), (hx + r + 14, hy + 120), (hx - r - 14, hy + 120)],
                  fill=(120, 72, 40, 255))
    _line(d, [j["neck"], j["hip"]], rng)
    for a, b, c in (("neck", "le", "lh"), ("neck", "re", "rh"), ("hip", "lk", "lf"), ("hip", "rk", "rf")):
        _line(d, [j[a], j[b], j[c]], rng)
    hx, hy = j["head"]
    d.ellipse((hx - r, hy - r, hx + r, hy + r), fill=PAPER, outline=INK, width=W_LINE - 2)
    if hair in ("long", "long_frizz"):
        d.chord((hx - r - 4, hy - r - 6, hx + r + 4, hy - r * 0.25), 180, 360, fill=(120, 72, 40, 255), outline=INK,
                width=4)
    if hair in ("frizz", "long_frizz"):  # struck by lightning: every hair standing up
        for k in range(11):
            a = math.pi * (1.1 + 0.8 * k / 10)
            d.line((hx + math.cos(a) * r, hy + math.sin(a) * r, hx + math.cos(a) * (r + 46), hy + math.sin(a) * (r + 46)),
                   fill=(120, 72, 40, 255), width=7)
    _face(d, (hx, hy), r, face, rng)
    if hat:  # Roy's ranger hat: a wide flat brim and a pinched olive crown
        brim = (hx - r - 46, hy - r * 0.55, hx + r + 46, hy - r * 0.55 + 22)
        d.ellipse(brim, fill=(110, 92, 52, 255), outline=INK, width=5)
        d.polygon([(hx - r * 0.7, hy - r * 0.5), (hx - r * 0.55, hy - r * 1.35), (hx, hy - r * 1.2),
                   (hx + r * 0.55, hy - r * 1.35), (hx + r * 0.7, hy - r * 0.5)], fill=(128, 110, 64, 255),
                  outline=INK)
        if singed:
            for k in range(4):
                sx = hx - 40 + k * 26
                d.ellipse((sx - 9, hy - r * 1.1 - 9, sx + 9, hy - r * 1.1 + 9), fill=(40, 34, 30, 255))
    return img.resize((int(600 * scale), int(1000 * scale)), Image.LANCZOS) if scale != 1 else img


def _canvas(w, h):
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img)


def bolt(seed=3):
    img, d = _canvas(300, 900)
    rng = random.Random(seed)
    pts, x = [(150, 0)], 150
    for y in range(90, 901, 90):
        x = max(40, min(260, x + rng.choice((-70, -50, 50, 70))))
        pts.append((x, y))
    d.line(pts, fill=INK, width=44, joint="curve")
    d.line(pts, fill=(255, 214, 60, 255), width=32, joint="curve")
    d.line(pts, fill=(255, 250, 215, 255), width=14, joint="curve")
    return img


def flame():
    img, d = _canvas(220, 260)
    d.polygon([(110, 0), (170, 90), (200, 180), (150, 255), (70, 255), (20, 180), (50, 90)], fill=(238, 120, 40, 255),
              outline=INK)
    d.polygon([(110, 70), (145, 140), (140, 230), (80, 230), (75, 140)], fill=(255, 210, 90, 255))
    return img


def smoke(dark=False):
    img, d = _canvas(260, 220)
    fill = (88, 80, 74, 235) if dark else (170, 165, 160, 210)  # dark reads against a pale sky
    for x, y, r in ((70, 150, 55), (140, 110, 65), (200, 150, 45), (130, 60, 45)):
        d.ellipse((x - r, y - r, x + r, y + r), fill=fill, outline=(60, 52, 48, 255), width=4)
    return img


def rod():
    """A fishing rod held low and pointing out over the water (butt at 40, 400), its line hanging from the tip."""
    img, d = _canvas(700, 700)
    d.line((40, 400, 680, 90), fill=(92, 60, 36, 255), width=12)
    d.line((680, 90, 690, 520), fill=(70, 70, 70, 220), width=3)  # a short line: the fish is lifted, dangling
    return img


def trout(seed=1):
    img, d = _canvas(300, 140)
    d.ellipse((30, 25, 240, 115), fill=(150, 160, 120, 255), outline=INK, width=6)
    d.polygon([(235, 70), (295, 20), (295, 120)], fill=(150, 160, 120, 255), outline=INK)
    for k in range(5):
        d.ellipse((80 + k * 30, 55, 88 + k * 30, 63), fill=(190, 90, 70, 255))
    d.ellipse((60, 55, 72, 67), fill=INK)
    return img


def bear(pose="walk"):
    """A brown cartoon bear in fine ink: walking on all fours, standing to grab, or running away."""
    img, d = _canvas(900, 800)
    brown, dark = (122, 82, 50, 255), (90, 58, 34, 255)
    if pose == "stand":
        d.ellipse((300, 220, 620, 700), fill=brown, outline=INK, width=8)
        d.ellipse((350, 60, 570, 270), fill=brown, outline=INK, width=8)
        for ex in (370, 550):
            d.ellipse((ex - 38, 50, ex + 38, 126), fill=brown, outline=INK, width=7)
        d.ellipse((410, 170, 510, 250), fill=(176, 140, 100, 255), outline=INK, width=6)
        d.ellipse((445, 170, 475, 196), fill=INK)
        for ex in (420, 500):
            d.ellipse((ex - 9, 130, ex + 9, 148), fill=INK)
        d.line((320, 330, 180, 240), fill=INK, width=60)
        d.line((320, 330, 180, 240), fill=brown, width=44)
        for fx in (360, 560):
            d.ellipse((fx - 60, 660, fx + 60, 760), fill=dark, outline=INK, width=7)
    else:
        lean = 40 if pose == "run" else 0
        d.ellipse((150, 300, 700, 600), fill=brown, outline=INK, width=8)
        hx = 140 if pose == "run" else 700
        d.ellipse((hx - 120, 230 - lean, hx + 120, 450 - lean), fill=brown, outline=INK, width=8)
        for ex in (hx - 80, hx + 80):
            d.ellipse((ex - 34, 210 - lean, ex + 34, 278 - lean), fill=brown, outline=INK, width=7)
        snout = hx - 110 if pose == "run" else hx + 100
        d.ellipse((snout - 50, 320 - lean, snout + 50, 400 - lean), fill=(176, 140, 100, 255), outline=INK, width=6)
        d.ellipse((snout - 14, 330 - lean, snout + 14, 352 - lean), fill=INK)
        for ex in (hx - 40, hx + 40):
            d.ellipse((ex - 9, 290 - lean, ex + 9, 308 - lean), fill=INK)
        for fx in (220, 330, 520, 630):
            d.rounded_rectangle((fx - 40, 540, fx + 40, 760), radius=30, fill=dark, outline=INK, width=7)
    return img


def truck():
    img, d = _canvas(1100, 620)
    body, rust = (96, 120, 92, 255), (150, 84, 52, 255)
    d.rounded_rectangle((60, 260, 1060, 470), radius=40, fill=body, outline=INK, width=9)
    d.polygon([(560, 270), (620, 90), (860, 90), (900, 270)], fill=body, outline=INK)
    # the side window is left open: the driver is drawn behind the truck and shows through it
    d.polygon([(640, 120), (840, 120), (870, 255), (600, 255)], fill=(0, 0, 0, 0), outline=INK)
    d.rectangle((90, 300, 520, 330), fill=rust)
    for wx in (250, 860):
        d.ellipse((wx - 105, 380, wx + 105, 590), fill=(40, 36, 34, 255), outline=INK, width=8)
        d.ellipse((wx - 45, 440, wx + 45, 530), fill=(160, 160, 150, 255), outline=INK, width=6)
    return img


def truck_front():
    """An old pickup seen from the front, for the road that comes towards the camera; its windshield is open so the
    driver drawn behind shows through."""
    img, d = _canvas(900, 760)
    body = (96, 120, 92, 255)
    d.rounded_rectangle((150, 60, 750, 360), radius=50, fill=body, outline=INK, width=10)
    d.polygon([(215, 110), (685, 110), (720, 320), (180, 320)], fill=(0, 0, 0, 0), outline=INK)
    d.rounded_rectangle((60, 330, 840, 620), radius=40, fill=body, outline=INK, width=10)
    d.rounded_rectangle((300, 420, 600, 560), radius=18, fill=(70, 72, 66, 255), outline=INK, width=8)
    for k in range(5):
        d.line((320, 446 + k * 24, 580, 446 + k * 24), fill=(150, 150, 140, 255), width=6)
    for hx in (180, 720):
        d.ellipse((hx - 70, 410, hx + 70, 550), fill=(250, 236, 190, 255), outline=INK, width=9)
    d.rounded_rectangle((40, 600, 860, 660), radius=20, fill=(160, 160, 150, 255), outline=INK, width=8)
    for wx in (150, 750):
        d.rounded_rectangle((wx - 70, 640, wx + 70, 755), radius=24, fill=(40, 36, 34, 255), outline=INK, width=8)
    return img


def bust(pose, face, **kw):
    """The upper body of a stickman (head to hips), for a closer shot that still fits under the caption band."""
    return figure(pose, face, **kw).crop((0, 0, 600, 620))


def head_close(brows=True, soot=False, face="neutral"):
    """Roy's head filling the frame: ranger hat, dot eyes, and eyebrows that the eyebrows strike burns away."""
    img, d = _canvas(700, 760)
    rng = random.Random(9)
    cx, cy, r = 350, 470, 250
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=PAPER, outline=INK, width=12)
    for dx in (-90, 90):
        d.ellipse((cx + dx - 18, cy - 40 - 18, cx + dx + 18, cy - 40 + 18), fill=INK)
        if brows:
            d.line(_wobble([(cx + dx - 55, cy - 115), (cx + dx + 55, cy - 125)], rng, 1.5), fill=INK, width=16)
    if face == "shock":
        d.ellipse((cx - 38, cy + 80, cx + 38, cy + 170), outline=INK, width=12)
    else:
        d.line((cx - 50, cy + 120, cx + 50, cy + 120), fill=INK, width=12)
    if soot:
        for _ in range(14):
            x, y = cx + rng.uniform(-180, 180), cy + rng.uniform(-170, -80)
            d.ellipse((x - 10, y - 6, x + 10, y + 6), fill=(60, 52, 48, 220))
    d.ellipse((cx - r - 110, cy - r * 0.92, cx + r + 110, cy - r * 0.92 + 56), fill=(110, 92, 52, 255), outline=INK,
              width=10)
    d.polygon([(cx - r * 0.7, cy - r * 0.86), (cx - r * 0.55, cy - r * 1.55), (cx, cy - r * 1.42),
               (cx + r * 0.55, cy - r * 1.55), (cx + r * 0.7, cy - r * 0.86)], fill=(128, 110, 64, 255), outline=INK)
    return img


def cab_frame():
    """The truck's windshield seen from outside, close: a thick green frame and the steering wheel's rim, drawn in
    front of the driver's face so the close-up still reads as "in his truck"."""
    img, d = _canvas(900, 820)
    body = (96, 120, 92, 255)
    d.rectangle((0, 0, 900, 820), fill=body)
    d.rounded_rectangle((70, 60, 830, 700), radius=60, fill=(0, 0, 0, 0), outline=INK, width=12)
    d.arc((210, 560, 690, 1000), 200, 340, fill=(40, 36, 34, 255), width=34)
    d.rectangle((0, 700, 900, 820), fill=body, outline=INK, width=10)
    return img


def hat():
    """Roy's ranger hat on its own, for the strike that knocks it off his head."""
    img, d = _canvas(300, 200)
    d.ellipse((10, 120, 290, 170), fill=(110, 92, 52, 255), outline=INK, width=6)
    d.polygon([(70, 140), (90, 30), (150, 50), (210, 30), (230, 140)], fill=(128, 110, 64, 255), outline=INK)
    return img


def spark():
    """The strike's flash at the point of contact: a jagged yellow burst in ink."""
    img, d = _canvas(400, 400)
    pts = []
    for k in range(24):
        a = math.pi * 2 * k / 24
        rad = 190 if k % 2 == 0 else 80
        pts.append((200 + math.cos(a) * rad, 200 + math.sin(a) * rad))
    d.polygon(pts, fill=(255, 220, 70, 255), outline=INK)
    d.ellipse((140, 140, 260, 260), fill=(255, 250, 220, 255))
    return img


def can():
    img, d = _canvas(240, 300)
    d.rounded_rectangle((30, 60, 210, 290), radius=18, fill=(150, 160, 170, 255), outline=INK, width=8)
    d.ellipse((30, 30, 210, 90), fill=(185, 195, 205, 255), outline=INK, width=7)
    d.arc((60, 0, 180, 110), 200, 340, fill=INK, width=8)
    return img


def splash(seed=5):
    img, d = _canvas(360, 420)
    rng = random.Random(seed)
    for _ in range(22):
        x, y, r = rng.uniform(40, 320), rng.uniform(20, 400), rng.uniform(10, 22)
        d.ellipse((x - r * 0.7, y - r, x + r * 0.7, y + r), fill=(120, 170, 210, 230), outline=(60, 100, 140, 255),
                  width=3)
    return img


def stick():
    img, d = _canvas(600, 160)
    d.line((20, 120, 580, 40), fill=(110, 76, 44, 255), width=26)
    d.line((300, 80, 360, 10), fill=(110, 76, 44, 255), width=14)
    return img


def laundry():
    """Four shirts pegged on their own short rope (along y=30), so they hang from the line her hands are on."""
    img, d = _canvas(900, 360)
    d.line((0, 30, 900, 34), fill=(90, 80, 70, 255), width=5)
    colors = [(200, 110, 90, 255), (120, 150, 190, 255), (230, 220, 190, 255), (150, 170, 120, 255)]
    for k, c in enumerate(colors):
        x = 40 + k * 215
        d.polygon([(x, 40), (x + 170, 40), (x + 190, 110), (x + 150, 110), (x + 150, 320), (x + 20, 320), (x + 20, 110),
                   (x - 20, 110)], fill=c, outline=INK)
        d.rectangle((x + 70, 25, x + 100, 55), fill=(170, 140, 100, 255), outline=INK)
    return img


def foot(nail=True):
    """A big bare foot seen from above, for the 1942 toenail."""
    img, d = _canvas(700, 900)
    skin = (244, 214, 180, 255)
    d.rounded_rectangle((170, 300, 530, 880), radius=170, fill=skin, outline=INK, width=10)
    for k, (x, y, r) in enumerate(((235, 270, 58), (330, 235, 50), (410, 245, 44), (475, 280, 38), (520, 330, 32))):
        d.ellipse((x - r, y - r, x + r, y + r), fill=skin, outline=INK, width=8)
        if k == 0 and nail:
            d.rounded_rectangle((x - 30, y - 42, x + 30, y + 6), radius=14, fill=(255, 238, 228, 255), outline=INK, width=5)
    return img


def paper():
    """A plain warm paper card for person-free close-ups (the 1942 toe)."""
    img = Image.new("RGBA", (1024, 1024), (241, 232, 214, 255))
    d = ImageDraw.Draw(img)
    rng = random.Random(4)
    for _ in range(900):  # paper fibre speckle
        x, y = rng.uniform(0, 1024), rng.uniform(0, 1024)
        d.point((x, y), fill=(222, 210, 188, 255))
    return img


def toenail():
    img, d = _canvas(120, 110)
    d.rounded_rectangle((20, 20, 100, 90), radius=18, fill=(255, 238, 228, 255), outline=INK, width=6)
    return img


SPRITES = {
    **{f"roy_{p}_{f}": (lambda p=p, f=f: figure(p, f, hat=True, seed=sum(map(ord, p + f))))
       for p in ("stand", "fish", "struck", "shrug", "point", "pour", "swing", "sit_drive", "walk")
       for f in ("neutral", "shock", "dazed", "annoyed", "smug", "worried")},
    "roy_struck_shock_frizz": lambda: figure("struck", "shock", hat=False, hair="frizz", seed=11),
    "roy_stand_dazed_singed": lambda: figure("stand", "dazed", hat=True, singed=True, seed=12),
    "wife_hang_neutral": lambda: figure("hang", "neutral", hair="long", seed=21),
    "wife_struck_shock": lambda: figure("struck", "shock", hair="long_frizz", seed=22),
    "cowork_lean_away_worried": lambda: figure("lean_away", "worried", seed=31),
    "cowork2_lean_away_shock": lambda: figure("lean_away", "shock", seed=32),
    "cowork_stand_neutral": lambda: figure("stand", "neutral", seed=33),
    "bolt": bolt, "bolt2": lambda: bolt(9), "flame": flame, "smoke": smoke, "smoke_dark": lambda: smoke(True), "rod": rod, "trout": trout,
    "bear_walk": lambda: bear("walk"), "bear_stand": lambda: bear("stand"), "bear_run": lambda: ImageOps.mirror(bear("run")),  # fleeing to the right
    "truck": truck, "can": can, "splash": splash, "stick": stick, "laundry": laundry, "foot": foot,
    "foot_bare": lambda: foot(False).crop((150, 170, 550, 890)), "toenail": toenail, "paper": paper,
    "truck_front": truck_front, "spark": spark, "cab_frame": cab_frame, "hat": hat,
    "roy_bust_struck_shock_frizz": lambda: bust("struck", "shock", hair="frizz", seed=11),
    "roy_bust_fish_shock": lambda: bust("fish", "shock", hat=True, seed=13),
    "roy_bust_stand_dazed_singed": lambda: bust("stand", "dazed", hat=True, singed=True, seed=12),
    "roy_bust_pour_annoyed": lambda: bust("pour", "annoyed", hat=True, seed=14),
    "roy_head_brows": lambda: head_close(True), "roy_head_nobrows": lambda: head_close(False, True, "shock"),
}


def main(out: str, names: list[str]) -> None:
    folder = Path(out)
    folder.mkdir(parents=True, exist_ok=True)
    for name in names or SPRITES:
        img = SPRITES[name]()
        img.save(folder / f"{name}.png")
        assert img.getbbox(), f"{name} drew nothing"  # every sprite has ink


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
