"""Characters that move (docs/saas/motion-ai.md, after lemomo-ai/lemo-animi): each character is drawn ONCE as a 2x2
action sheet (at rest, moving, gesturing, reacting), cut into four transparent puppets, and animated in code over
the background plates: walk and swim cycles, a breathing idle, a gesture's pop, a shock's shake, a fall, a float,
with a contact shadow and the plate's colour cast.

Coordinates are the plate's (1080x1920). Everything is a pure function of time, so a render is repeatable.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

W, H = 1080, 1920
REST, MOVE, GESTURE, REACT = range(4)


def sheet_prompt(look: str) -> str:
    """The one picture a character costs: four poses of the same character on a plain background, ready to cut."""
    return (f"Character action sheet for a 3D animated film, a 2x2 grid of four full-body poses of the same character: "
            f"{look}. Top left: at rest, three-quarter view. Top right: moving, mid-stride (or mid-stroke for a swimmer). "
            f"Bottom left: gesturing, arms raised (or tail raised for an animal). Bottom right: reacting with surprise. Each pose whole and centred in "
            f"its cell with empty space around it, nothing overlapping the cell edges, plain flat light grey "
            f"background, no floor, no shadows, semi-realistic Unreal Engine style render, soft studio light, "
            f"fully clothed, family-friendly, no text, no labels")


def cut_cells(sheet_path: Path) -> list[Optional[np.ndarray]]:
    """The sheet's four cells as tight RGBA puppets (BGR + alpha, uint8); None for a cell with no clear single figure.
    The background comes off with rembg's IS-Net where it is installed (the runners: it also drops the floor and the
    soft shadows the image model draws despite the prompt), else by keying out the cell's border colour."""
    import cv2

    img = cv2.imread(str(sheet_path), cv2.IMREAD_COLOR)
    h, w = img.shape[:2]
    out = []
    for cy in range(2):
        for cx in range(2):
            cell = img[cy * h // 2:(cy + 1) * h // 2, cx * w // 2:(cx + 1) * w // 2]
            out.append(_cutout(cell, _matte(cell)))
    return out


_session = []


def _matte(cell: np.ndarray) -> Optional[np.ndarray]:
    """rembg's alpha for a cell (0..1), or None without rembg."""
    try:
        from rembg import new_session, remove
    except ImportError:
        return None
    from PIL import Image

    if not _session:
        _session.append(new_session("isnet-general-use"))
    rgba = np.asarray(remove(Image.fromarray(cell[..., ::-1].copy()), session=_session[0]))
    return rgba[..., 3].astype(np.float32) / 255


def _cutout(cell: np.ndarray, matte: Optional[np.ndarray] = None) -> Optional[np.ndarray]:
    import cv2

    if matte is not None:
        return _figure(cell, (matte > 0.5).astype(np.uint8), matte)
    lab = cv2.cvtColor(cell, cv2.COLOR_BGR2LAB).astype(np.float32)
    border = np.concatenate([lab[:6].reshape(-1, 3), lab[-6:].reshape(-1, 3), lab[:, :6].reshape(-1, 3),
                             lab[:, -6:].reshape(-1, 3)])
    bg = np.median(border, axis=0)
    dist = np.linalg.norm(lab - bg, axis=2)
    mask = (dist > max(14.0, float(np.percentile(np.linalg.norm(border - bg, axis=1), 98)) * 1.6)).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    return _figure(cell, mask, None)


def _figure(cell: np.ndarray, mask: np.ndarray, matte: Optional[np.ndarray]) -> Optional[np.ndarray]:
    """The largest blob of ``mask`` as a tight RGBA puppet, or None when it is nothing, the whole cell, or cut by the
    cell's edge. ``matte`` (a soft alpha) is kept inside the blob when given."""
    import cv2

    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if count < 2:
        return None
    big = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    area = stats[big, cv2.CC_STAT_AREA] / mask.size
    x, y, bw, bh = stats[big, :4]
    touches = x <= 1 or y <= 1 or x + bw >= cell.shape[1] - 1 or y + bh >= cell.shape[0] - 1
    if not 0.03 <= area <= 0.7 or touches:  # nothing there, the whole cell, or a figure cut by the cell edge
        return None
    keep = (labels == big).astype(np.uint8)
    if matte is not None:
        alpha = matte * cv2.dilate(keep, np.ones((5, 5), np.uint8))
    else:
        keep = cv2.morphologyEx(keep, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))  # holes inside the figure
        alpha = cv2.GaussianBlur(keep.astype(np.float32), (0, 0), 1.2)
    rgba = np.dstack([cell, (np.clip(alpha, 0, 1) * 255).astype(np.uint8)])
    return rgba[y:y + bh, x:x + bw].copy()


def usable_cells(cells: list[Optional[np.ndarray]]) -> list[np.ndarray]:
    """Every pose slot filled: a missing cell borrows the nearest usable one. Raises ValueError when no cell is usable (the sheet must be drawn again)."""
    if not any(c is not None for c in cells):
        raise ValueError("no usable figure on the action sheet")
    fallback = {REST: (MOVE, GESTURE, REACT), MOVE: (REST, GESTURE, REACT), GESTURE: (REACT, REST, MOVE),
                REACT: (GESTURE, REST, MOVE)}
    return [c if c is not None else next(cells[j] for j in fallback[i] if cells[j] is not None)
            for i, c in enumerate(cells)]


@dataclass
class Pose:
    cell: int
    x: float          # where the feet (or the body's centre, for floaters) are, plate pixels
    y: float
    height: float     # the puppet's height, plate pixels
    angle: float = 0.0
    flip: bool = False
    squash: float = 1.0
    shadow: bool = True


def pose(action: str, t: float, dur: float, seed: int = 0) -> Pose:
    """Where and how the puppet is ``t`` seconds into a scene of ``dur`` seconds."""
    r = np.random.default_rng(seed)
    side = 1 if r.random() < 0.5 else -1  # which way this scene's movement goes
    u = min(1.0, max(0.0, t / max(dur, 0.1)))
    base_h = H * 0.5
    x0, y0 = W / 2, H * 0.84
    breathe = 1 + 0.012 * math.sin(t * 2 * math.pi / 3.2)
    if action in ("walk", "run"):
        period = 0.16 if action == "run" else 0.26
        phase = int(t / period) % 2
        travel = (0.30 if action == "run" else 0.18) * W
        bob = abs(math.sin(math.pi * t / period)) * base_h * 0.018
        return Pose(MOVE if phase == 0 else REST, x0 + side * travel * (u - 0.5), y0 - bob, base_h,
                    flip=side < 0, squash=1 - 0.02 * (1 - bob / (base_h * 0.018 + 1e-6)))
    if action == "swim":
        period = 0.45
        phase = int(t / period) % 2
        wave = math.sin(2 * math.pi * t / (period * 2))
        return Pose(MOVE if phase == 0 else REST, x0 + side * W * 0.22 * (u - 0.5), H * 0.62 + wave * 14,
                    base_h, angle=wave * 3, flip=side < 0, shadow=False)
    if action == "float":
        return Pose(REST, x0 + math.sin(t * 0.7) * 30, H * 0.58 + math.sin(t * 1.1) * 26, base_h,
                    angle=math.sin(t * 0.5) * 9, shadow=False)
    if action == "fall":
        g = min(1.0, (t / max(dur, 0.1)) ** 2)
        return Pose(REACT, x0 + side * 60 * u, H * 0.45 + g * H * 0.45, base_h, angle=side * 80 * g, shadow=False)
    if action == "gesture":
        pop = 1 + 0.08 * math.exp(-t * 7) * math.cos(t * 18)
        return Pose(GESTURE, x0, y0, base_h * pop * breathe)
    if action == "shock":
        shake = math.exp(-t * 5) * math.sin(t * 60) * 14
        return Pose(REACT, x0 + shake, y0, base_h * (1 + 0.05 * math.exp(-t * 6)), angle=shake * 0.2)
    return Pose(REST, x0 + math.sin(t * 0.9) * 6, y0, base_h * breathe, angle=math.sin(t * 0.6) * 1.2)


def composite(plate: np.ndarray, depth: np.ndarray, puppet: np.ndarray, p: Pose) -> tuple[np.ndarray, np.ndarray,
                                                                                           tuple[float, float, float]]:
    """``plate`` (BGR) with the puppet drawn at pose ``p``, and the depth map with the puppet near the camera.
    -> (frame, depth, (body centre x, body centre y, head y)) for the camera to aim at."""
    import cv2

    sprite = puppet
    if sprite.shape[1] > 1.3 * sprite.shape[0]:  # a wide figure (a whale, a shark) swims in the water: no ground
        p = Pose(p.cell, p.x, H * 0.6 if p.shadow else p.y, p.height, p.angle, p.flip, p.squash, shadow=False)
    # A wide figure is sized by its width instead, so it stays inside the frame.
    scale = min(p.height / sprite.shape[0], 0.9 * W / sprite.shape[1])
    sw, sh = max(2, int(sprite.shape[1] * scale)), max(2, int(sprite.shape[0] * scale * p.squash))
    sprite = cv2.resize(sprite, (sw, sh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    if p.flip:
        sprite = sprite[:, ::-1]
    if abs(p.angle) > 0.2:
        m = cv2.getRotationMatrix2D((sw / 2, sh / 2), p.angle, 1.0)
        cos, sin = abs(m[0, 0]), abs(m[0, 1])
        nw, nh = int(sh * sin + sw * cos), int(sh * cos + sw * sin)
        m[0, 2] += nw / 2 - sw / 2
        m[1, 2] += nh / 2 - sh / 2
        sprite = cv2.warpAffine(sprite, m, (nw, nh), flags=cv2.INTER_LINEAR, borderValue=(0, 0, 0, 0))
        sw, sh = nw, nh
    left = int(p.x - sw / 2)
    top = int(p.y - sh) if p.shadow else int(p.y - sh / 2)
    out, d = plate.copy(), depth.copy()
    if p.shadow:  # a soft contact shadow under the feet
        shadow = np.zeros(plate.shape[:2], np.float32)
        cv2.ellipse(shadow, (int(p.x), int(p.y)), (max(4, sw // 3), max(3, sw // 14)), 0, 0, 360, 1.0, -1)
        shadow = cv2.GaussianBlur(shadow, (0, 0), max(3, sw // 18))
        out = (out * (1 - 0.45 * shadow[..., None])).astype(np.uint8)
    x0, y0, x1, y1 = max(0, left), max(0, top), min(W, left + sw), min(H, top + sh)
    if x1 <= x0 or y1 <= y0:
        return out, d, (p.x, p.y, p.y)
    s = sprite[y0 - top:y1 - top, x0 - left:x1 - left].astype(np.float32)
    a = s[..., 3:] / 255.0
    region = out[y0:y1, x0:x1].astype(np.float32)
    rgb = s[..., :3]
    # The plate's light on the puppet: a share of the difference between their mean colours.
    cast = (region.reshape(-1, 3).mean(0) - rgb[a[..., 0] > 0.5].mean(0)) * 0.15 if (a > 0.5).any() else 0.0
    out[y0:y1, x0:x1] = np.clip(region * (1 - a) + np.clip(rgb + cast, 0, 255) * a, 0, 255).astype(np.uint8)
    d[y0:y1, x0:x1] = np.maximum(d[y0:y1, x0:x1], 0.9 * a[..., 0])
    return out, d, (left + sw / 2, top + sh / 2, top + sh * 0.18)
