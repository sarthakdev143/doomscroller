"""Side-by-side contact sheet: our samples against the reference Shorts, one row per video, the same moments in every
row (docs/saas/motion-ai.md). Runs on a runner (.github/workflows/motion-ai.yml, job "compare").

    python scripts/motion_compare.py OUT.jpg LABEL=VIDEO.mp4 [LABEL=VIDEO.mp4 ...]

A LABEL=ROW.jpg argument (a row this script wrote before, e.g. on a runner) is pasted as it is, so a sheet can be
put together from rows without decoding any video.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

TIMES = (0.3, 1.0, 2.0, 3.5, 5.0, 7.0, 9.0, 12.0, 15.0, 20.0)
TW, TH, LABEL_W = 162, 288, 170


def frame(video: Path, t: float) -> Image.Image:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1", "-vf",
                          f"scale={TW}:{TH}:force_original_aspect_ratio=increase,crop={TW}:{TH}", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], stdin=subprocess.DEVNULL, capture_output=True).stdout
    return Image.frombytes("RGB", (TW, TH), raw) if len(raw) == TW * TH * 3 else Image.new("RGB", (TW, TH))


def sheet(rows: list[tuple[str, Path]], out: Path) -> None:
    canvas = Image.new("RGB", (LABEL_W + TW * len(TIMES), 24 + TH * len(rows)), (16, 16, 16))
    draw = ImageDraw.Draw(canvas)
    for c, t in enumerate(TIMES):
        draw.text((LABEL_W + c * TW + 6, 6), f"{t:g} s", fill=(255, 255, 0))
    for r, (label, video) in enumerate(rows):
        y = 24 + r * TH
        for line, text in enumerate(label.split("|")):
            draw.text((8, y + 8 + line * 16), text, fill=(255, 255, 255))
        if video.suffix.lower() in (".jpg", ".png"):
            row = Image.open(video).convert("RGB")
            canvas.paste(row.crop((row.width - TW * len(TIMES), row.height - TH, row.width, row.height)), (LABEL_W, y))
            continue
        for c, t in enumerate(TIMES):
            canvas.paste(frame(video, t), (LABEL_W + c * TW, y))
    canvas.save(out, quality=88)


if __name__ == "__main__":
    pairs = [a.split("=", 1) for a in sys.argv[2:]]
    sheet([(label, Path(video)) for label, video in pairs if Path(video).is_file()], Path(sys.argv[1]))
