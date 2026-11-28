"""Regenerate the icon set in saas/web/static/icons from the logo, direction "Fall" (design/logo/3-fall).

    .venv-saas/Scripts/python.exe -m saas.web.icons

The mark is the landing film's own frame in two strokes: the long strip lies at the camera's angle and the blade
falls plumb through it. Because the cut is vertical and the strip is not, the gap only ever reads as a cut. Ink and
near-black carry the form; the recording red is only the blade.

Everything here is straight edges, so the geometry is computed in plain Python and rasterised with Pillow (8x
supersampled), with the same parameters as the hand-built SVGs in design/logo/3-fall. The name never appears in
these files: the brand comes from config (tests/saas/test_web_pages.py).
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "static" / "icons"
BG, INK, RED = "#07070a", "#ede6d9", "#e8352c"   # the landing's tokens (redesign-d.css)

# One drawing in a 100-unit box, tuned per size like type: the mark, the header mark (a wider kerf and blade so the
# cut survives at 20 px), and the 16 px favicon (a thicker strip; the kerf and blade are one whole pixel at 16).
MARK = dict(angle=21.0, length=88.0, thick=25.0, kx=58.5, kerf=6.5, red=3.0, top=6.0, bot=94.0)
HEADER = dict(MARK, kerf=8.0, red=5.0)
FAVICON = dict(MARK, angle=24.0, length=96.0, thick=32.0, kx=65.625, kerf=6.25, red=6.25, top=0.0, bot=100.0)

Point = tuple[float, float]


def _clip(poly: list[Point], keep) -> list[Point]:
    """Sutherland-Hodgman: the part of a convex polygon where keep(p) >= 0."""
    out: list[Point] = []
    for i, a in enumerate(poly):
        b = poly[(i + 1) % len(poly)]
        fa, fb = keep(a), keep(b)
        if fa >= 0:
            out.append(a)
        if (fa >= 0) != (fb >= 0):
            t = fa / (fa - fb)
            out.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
    return out


def fall(p: dict = MARK) -> tuple[list[list[Point]], list[Point]]:
    """(the two pieces of the strip, the blade) in the 100-unit box."""
    a = math.radians(p["angle"])
    ux, uy = math.cos(a), -math.sin(a)
    h = p["length"] / 2
    nx, ny = -uy * p["thick"] / 2, ux * p["thick"] / 2
    c0, c1 = (50 - ux * h, 50 - uy * h), (50 + ux * h, 50 + uy * h)
    bar = [(c0[0] + nx, c0[1] + ny), (c1[0] + nx, c1[1] + ny), (c1[0] - nx, c1[1] - ny), (c0[0] - nx, c0[1] - ny)]
    k0, k1 = p["kx"] - p["kerf"] / 2, p["kx"] + p["kerf"] / 2
    pieces = [_clip(bar, lambda q: k0 - q[0]), _clip(bar, lambda q: q[0] - k1)]
    r0, r1 = p["kx"] - p["red"] / 2, p["kx"] + p["red"] / 2
    blade = [(r0, p["top"]), (r1, p["top"]), (r1, p["bot"]), (r0, p["bot"])]
    return pieces, blade


def path_d(poly: list[Point], scale: float = 1.0, dx: float = 0.0, dy: float = 0.0) -> str:
    def n(v: float) -> str:
        return f"{v:.2f}".rstrip("0").rstrip(".")
    pts = [f"{n(dx + x * scale)} {n(dy + y * scale)}" for x, y in poly]
    return "M" + " L".join(pts) + "Z"


def mark_svg_paths(p: dict = HEADER, ink: str = "currentColor") -> str:
    """The mark's paths for an inline <svg viewBox="0 0 100 100">: ink pieces in `ink`, the blade in red."""
    pieces, blade = fall(p)
    ink_d = "".join(path_d(q) for q in pieces)
    return f'<path fill="{ink}" d="{ink_d}"/><path fill="{RED}" d="{path_d(blade)}"/>'


def favicon_svg() -> str:
    """Transparent, follows the browser theme: near-black strip on light tabs, ink on dark tabs; the blade is red."""
    pieces, blade = fall(FAVICON)
    s = 16 / 100
    ink_d = "".join(path_d(q, s) for q in pieces)
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16">\n'
            f'<style>.i{{fill:{BG}}}@media (prefers-color-scheme:dark){{.i{{fill:{INK}}}}}</style>\n'
            f'<path class="i" d="{ink_d}"/>\n<path fill="{RED}" d="{path_d(blade, s)}"/>\n</svg>\n')


def draw(size: int, p: dict = MARK, *, box: float = 0.74, ground: str | None = BG, ink: str = INK,
         canvas: Image.Image | None = None, at: tuple[int, int] = (0, 0)) -> Image.Image:
    """The mark at `size` px, fitted into the middle `box` of the square, on `ground` (None: transparent).
    With `canvas`, draws onto it at `at` instead (the share card)."""
    ss = 8
    big = size * ss
    img = Image.new("RGBA", (big, big), ground or (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    unit = big * box / 100
    off = big * (1 - box) / 2
    pieces, blade = fall(p)
    for poly in pieces:
        d.polygon([(off + x * unit, off + y * unit) for x, y in poly], fill=ink)
    # The blade last, half-open: Pillow fills both edges of a shape, which would bleed red into the next pixel.
    (x0, y0), (x1, y1) = blade[0], blade[2]
    d.rectangle((round(off + x0 * unit), round(off + y0 * unit), round(off + x1 * unit) - 1, round(off + y1 * unit) - 1),
                fill=RED)
    small = img.resize((size, size), Image.BOX)   # exact area coverage: no ringing beside the 1 px blade
    if canvas is not None:
        canvas.alpha_composite(small, at)
        return canvas
    return small


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "icon.svg").write_text(favicon_svg(), encoding="utf-8", newline="\n")
    # Bitmap favicons are a near-black tile: one file that reads on light and dark tabs alike.
    fav = {s: draw(s, FAVICON, box=1.0) for s in (16, 32, 48)}
    fav[48].save(OUT / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)], append_images=[fav[16], fav[32]])
    fav[16].save(OUT / "favicon-16.png", optimize=True)
    fav[32].save(OUT / "favicon-32.png", optimize=True)
    draw(180).convert("RGB").save(OUT / "apple-touch-icon.png", optimize=True)
    draw(192).save(OUT / "icon-192.png", optimize=True)
    draw(512).save(OUT / "icon-512.png", optimize=True)
    # Maskable icons are cropped to a circle by some launchers: keep the whole mark inside the middle 80%.
    draw(512, box=0.58).convert("RGB").save(OUT / "icon-maskable-512.png", optimize=True)
    print(f"wrote icons to {OUT}")


if __name__ == "__main__":
    main()
