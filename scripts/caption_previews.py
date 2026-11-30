"""Render every caption style, in English and in Hindi, through the real libass. Run on GitHub Actions
(.github/workflows/caption-previews.yml), never on the owner's laptop.

Writes, under the output folder:

- ``frames/<style>-<lang>.png``: a whole 1080x1920 frame in the framed layout at the moment the second word is said,
  with a credit under the captions, for review;
- ``sheet-<lang>.png``: every style's caption band stacked on one sheet;
- ``web/<style>-<lang>.webp`` (animated) and ``web/<style>-<lang>-still.webp``: the caption band alone with a real
  alpha channel, half size, for the new-job style picker. The alpha is exact, not keyed: each frame is drawn over black
  and over white, and alpha = 1 - (white - black) / 255, colour = black / alpha.

    python scripts/caption_previews.py out/ [--font PATH] [--devanagari-font PATH]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DOOMSCROLLER_ENV_FILE", "")

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from app.clipper import caption_styles, captions  # noqa: E402
from app.clipper.transcribe import Word  # noqa: E402

SAMPLES = {
    "en": ("We built this in 30 days", "Sample Creator"),
    # A conjunct (सिर्फ़'s reph, प्र), an i-matra, a Latin word and a number, so every hard case is on screen.
    "hi": ("हमने सिर्फ़ 30 दिनों में यह iPhone ऐप बनाया", "सैंपल क्रिएटर"),
}
PICTURE = 608  # a 16:9 source in the framed layout
FPS = 15
BAND = 260  # caption band height, centred on the layout's caption_y
# The loop starts on the first word and ends while the last one is still held, so no frame of it is empty: the picker
# shows the look the moment it is chosen, and the loop never blinks out.
STEP, LENGTH, LEAD = 0.38, 0.3, 0.0


def _words(text: str) -> list[Word]:
    return [Word(t, LEAD + i * STEP, LEAD + i * STEP + LENGTH, 0.98) for i, t in enumerate(text.split())]


def _ffmpeg(args: list[str], cwd: Path) -> bytes:
    return subprocess.run(["ffmpeg", "-v", "error", *args], cwd=cwd, stdin=subprocess.DEVNULL,
                          capture_output=True, check=True).stdout


def _prepare(work: Path, ass: str, font: str) -> None:
    fonts = work / "fonts"
    if fonts.exists():
        shutil.rmtree(fonts)
    fonts.mkdir(parents=True)
    shutil.copy(font, fonts)
    (work / "c.ass").write_text(ass, encoding="utf-8")


def _band_frames(work: Path, duration: float, y: int, background: str) -> np.ndarray:
    raw = _ffmpeg(["-f", "lavfi", "-i", f"color=c={background}:s=1080x1920:r={FPS}:d={duration:.2f}",
                   "-vf", f"ass=c.ass:fontsdir=fonts,crop=1080:{BAND}:0:{y - BAND // 2}",
                   "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], work)
    return np.frombuffer(raw, np.uint8).reshape(-1, BAND, 1080, 3).astype(np.float64)


def _matte(black: np.ndarray, white: np.ndarray) -> list[Image.Image]:
    alpha = np.clip(1.0 - (white - black).mean(axis=3, keepdims=True) / 255.0, 0.0, 1.0)
    colour = np.where(alpha > 1e-3, black / np.maximum(alpha, 1e-3), 0.0)
    rgba = np.concatenate([np.clip(colour, 0, 255), alpha * 255.0], axis=3).round().astype(np.uint8)
    return [Image.fromarray(frame, "RGBA").resize((540, BAND // 2), Image.LANCZOS) for frame in rgba]


def _review_frame(work: Path, when: float, out: Path) -> None:
    """The whole frame: a dark canvas, a 16:9 picture (a soft gradient stands in for footage), the captions."""
    top = (1920 - PICTURE) // 2
    graph = (f"[0:v][1:v]overlay=0:{top}[bg];[bg]ass=c.ass:fontsdir=fonts")
    _ffmpeg(["-f", "lavfi", "-i", "color=c=0x101317:s=1080x1920:r=30:d=6",
             "-f", "lavfi", "-i", f"gradients=s=1080x{PICTURE}:c0=0x23324a:c1=0x9a6a4f:x0=0:y0=0:x1=1080:y1={PICTURE}"
                                 ":r=30:d=6",
             "-filter_complex", graph, "-ss", f"{when:.2f}", "-frames:v", "1", "-y", str(out)], work)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--font", default="")
    parser.add_argument("--devanagari-font", default="")
    args = parser.parse_args()
    from app.transformers.fonts import devanagari_font, resolve_font

    fonts = {"en": args.font or resolve_font(), "hi": args.devanagari_font or devanagari_font()}
    out = args.out.resolve()
    for sub in ("frames", "web"):
        (out / sub).mkdir(parents=True, exist_ok=True)
    layout = captions.framed_layout(PICTURE)
    index = {"styles": caption_styles.catalogue(), "files": {}}
    with tempfile.TemporaryDirectory(prefix="caption-previews-") as tmp:
        work = Path(tmp)
        for lang, (text, creator) in SAMPLES.items():
            font = fonts[lang]
            if not font or not os.path.isfile(font):
                print(f"no font for {lang}; skipped", file=sys.stderr)
                continue
            family = captions.font_family(font)
            words = _words(text)
            duration = words[-1].end + 0.3
            bands = []
            for style in caption_styles.STYLES.values():
                plain = captions.build_ass(words, "", duration, family, font, layout=layout, caption_style=style.name)
                framed = captions.build_ass(words, "", duration, family, font, creator=creator, layout=layout,
                                            caption_style=style.name)
                when = words[1].start + 0.2  # the second word, settled
                _prepare(work, framed, font)
                _review_frame(work, when, out / "frames" / f"{style.name}-{lang}.png")
                _prepare(work, plain, font)
                black = _band_frames(work, duration, layout.caption_y, "black")
                white = _band_frames(work, duration, layout.caption_y, "white")
                frames = _matte(black, white)
                still = frames[min(len(frames) - 1, int(round(when * FPS)))]
                anim = out / "web" / f"{style.name}-{lang}.webp"
                frames[0].save(anim, save_all=True, append_images=frames[1:], duration=int(1000 / FPS), loop=0,
                               quality=82, method=6)
                still.save(out / "web" / f"{style.name}-{lang}-still.webp", quality=88, method=6)
                bands.append(Image.fromarray(black[int(round(when * FPS))].astype(np.uint8), "RGB"))
                index["files"][f"{style.name}-{lang}"] = {"animated": anim.name, "still": f"{style.name}-{lang}-still.webp",
                                                          "font": os.path.basename(font)}
                print(f"{style.name}-{lang}: {len(frames)} frames, {anim.stat().st_size // 1024} KB")
            sheet = Image.new("RGB", (1080, BAND * len(bands)), (0, 0, 0))
            for row, band in enumerate(bands):
                sheet.paste(band, (0, row * BAND))
            sheet.save(out / f"sheet-{lang}.png")
    (out / "index.json").write_text(json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
