"""The home page's trailer: landing D's scroll film as a plain video (static/media/e/trailer-{desk,phone}.{mp4,jpg}).

    python scripts/landing_film/trailer.py [--out saas/web/static/media/e]

Reads what ships in saas/web/static/media/d/: the film's frame packs (film.json) and the hero Short (shorts.json, the
first). It plays the film through D's beats, slowing on each rest under D's line for it, hands off to the hero Short
with its sound ("Every word, captioned.") and ends on "Ready to post.". One H.264/AAC MP4 per camera, 1280x720 (desk)
and 720x1280 (phone), with faststart, and a JPEG poster of the first rest. No brand or price is drawn into the
picture, so neither can go stale in it.
"""
from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
MEDIA_D = ROOT / "saas" / "web" / "static" / "media" / "d"
FONT = ROOT / "saas" / "web" / "static" / "fonts" / "inter-latin-wght-normal.woff2"
FPS = 24
BG = (7, 7, 10)
INK = (237, 230, 217)
SLOW = 3  # a rest plays at a third of the film's speed, so its line can be read
SHORT_S = 7.0
END_S = 2.5
FADE = 8  # frames a line takes to appear or go


def plan(beats: dict) -> list[tuple[str, float, float, int, str]]:
    """The trailer as segments: (kind, from, to, frames, line). Film positions are film frames (1-based)."""
    (i0, i1), (r1a, r1b), (r2a, r2b), (r3a, r3b) = beats["intro"], beats["s1"], beats["s2"], beats["s3"]
    return [("film", i0, i1, i1 - i0, ""),
            ("film", r1a, r1b, (r1b - r1a) * SLOW, "Long video in."),
            ("film", r1b, r2a, r2a - r1b, ""),
            ("film", r2a, r2b, (r2b - r2a) * SLOW, "We find the moments worth posting."),
            ("film", r2b, r3a, r3a - r2b, ""),
            ("film", r3a, r3b, (r3b - r3a) * SLOW, "Cut on the sentence."),
            ("short", 0, 0, round(SHORT_S * FPS), "Every word, captioned."),
            ("card", 0, 0, round(END_S * FPS), "Ready to post.")]


def wrap(draw: ImageDraw.ImageDraw, text: str, font, width: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        nxt = f"{cur} {word}".strip()
        if cur and draw.textlength(nxt, font=font) > width:
            lines.append(cur)
            cur = word
        else:
            cur = nxt
    return lines + [cur]


@lru_cache(maxsize=16)
def caption(text: str, w: int, h: int, at: str) -> Image.Image:
    """A line as an RGBA layer: bottom-left on the desk film, near the top on the phone's, centred on the end card."""
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    size = 56 if w > h else 60
    font = ImageFont.truetype(str(FONT), size)
    font.set_variation_by_axes([700])
    margin = 72 if w > h else 56
    rows = wrap(draw, text, font, (w // 2 if w > h else w) - margin)
    step = round(size * 1.12)
    block = step * len(rows)
    if at == "centre":
        y = (h - block) // 2
    elif w > h:
        y = h - margin - block
    else:
        y = round(h * 0.12)
    for row in rows:
        x = (w - draw.textlength(row, font=font)) // 2 if at == "centre" else margin
        draw.text((x, y), row, font=font, fill=INK + (255,))
        y += step
    return layer


def over(frame: Image.Image, text: str, k: int, n: int, at: str = "side") -> Image.Image:
    if not text:
        return frame
    a = min(1.0, (k + 1) / FADE, (n - k) / FADE)
    layer = caption(text, frame.width, frame.height, at)
    if a < 1:
        layer = layer.copy()
        layer.putalpha(layer.getchannel("A").point(lambda v: round(v * a)))
    out = frame.convert("RGBA")
    out.alpha_composite(layer)
    return out.convert("RGB")


def short_frames(path: Path, start: float, w: int, h: int):
    """The hero Short from its hand-off second, at the trailer's rate, scaled to the frame's height."""
    sh = h
    sw = round(540 / 960 * sh) // 2 * 2
    proc = subprocess.Popen(["ffmpeg", "-v", "error", "-ss", f"{start}", "-t", f"{SHORT_S}", "-i", str(path),
                             "-vf", f"fps={FPS},scale={sw}:{sh}:flags=lanczos", "-f", "rawvideo", "-pix_fmt", "rgb24",
                             "-"], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
    size = sw * sh * 3
    x = w - 72 - sw if w > h else (w - sw) // 2
    last = None
    while True:
        buf = proc.stdout.read(size)
        if len(buf) < size:
            break
        canvas = Image.new("RGB", (w, h), BG)
        canvas.paste(Image.frombytes("RGB", (sw, sh), buf), (x, 0))
        last = canvas
        yield canvas
    proc.wait()
    while last is not None:  # a Short shorter than the segment holds its last frame
        yield last


def render(cam: str, film: dict, short: dict, out: Path) -> None:
    c = film["cams"][cam]
    w, h = c["w"], c["h"]
    packs = [(MEDIA_D / p["file"]).read_bytes() for p in c["packs"]]

    @lru_cache(maxsize=4)
    def frame(f: int) -> Image.Image:
        p, off, length = c["frames"][max(1, min(f, len(c["frames"]))) - 1]
        return Image.open(io.BytesIO(packs[p][off:off + length])).convert("RGB")

    def at(x: float) -> Image.Image:
        lo = int(x)
        t = x - lo
        return frame(lo) if t < 1e-6 else Image.blend(frame(lo), frame(lo + 1), t)

    segments = plan(film["beats"])
    start = sum(s[3] for s in segments if s[0] == "film")  # the frame the Short (and its sound) starts on
    mp4 = out / f"trailer-{cam}.mp4"
    enc = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(FPS),
         "-i", "-", "-ss", f"{short['handoff_s']}", "-t", f"{SHORT_S}", "-i", str(MEDIA_D / short["file"]),
         "-filter_complex",
         f"[1:a]afade=t=in:d=0.3,afade=t=out:st={SHORT_S - 0.6}:d=0.6,adelay={round(start / FPS * 1000)}:all=1,"
         f"apad[a]", "-map", "0:v", "-map", "[a]", "-shortest",
         "-c:v", "libx264", "-profile:v", "high", "-preset", "slow", "-crf", "26", "-pix_fmt", "yuv420p", "-g", "48",
         "-c:a", "aac", "-b:a", "96k", "-ac", "2", "-movflags", "+faststart", str(mp4)],
        stdin=subprocess.PIPE)
    last = None
    for kind, a, b, n, text in segments:
        source = short_frames(MEDIA_D / short["file"], short["handoff_s"], w, h) if kind == "short" else None
        for k in range(n):
            if kind == "film":
                img = at(a + (b - a) * k / n)
            elif kind == "short":
                img = next(source)
                if k < FADE * 2:  # cross-fade from the film's last frame
                    img = Image.blend(last, img, (k + 1) / (FADE * 2))
            else:
                img = Image.new("RGB", (w, h), BG)
            img = over(img, text, k, n, "centre" if kind == "card" else "side")
            if kind == "film" and text and k == n // 2 and a == film["beats"]["s1"][0]:
                img.save(out / f"trailer-{cam}.jpg", quality=80, optimize=True, progressive=True)
            if kind != "short":
                last = img
            enc.stdin.write(img.tobytes())
        if source is not None:
            source.close()
            last = img
    enc.stdin.close()
    if enc.wait():
        raise SystemExit(f"ffmpeg failed for {cam}")
    print(f"{mp4.name}: {mp4.stat().st_size / 1e6:.2f} MB, {sum(s[3] for s in segments) / FPS:.1f} s", flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--out", default=str(ROOT / "saas" / "web" / "static" / "media" / "e"))
    args = ap.parse_args(argv)
    film = json.loads((MEDIA_D / "film.json").read_text(encoding="utf-8"))
    short = json.loads((MEDIA_D / "shorts.json").read_text(encoding="utf-8"))["shorts"][0]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for cam in ("desk", "phone"):
        render(cam, film, short, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
