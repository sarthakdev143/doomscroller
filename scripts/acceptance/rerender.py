"""Re-render the two acceptance clips the framing and hook fixes are about, with no AI, so a before/after is exact.

Release-acceptance run 46354031232 cut main clip 1 from source 105.6-137.2s and main clip 2 from 214.77-223.7 and
227.23-243.8s of the NASA Ames talk (public domain), at the edit speed 1.12, in 9:16 and 1:1 with the framed layout.
An AI run may cut differently and never reach the stretch that went wrong, so this renders exactly those cuts with
whatever code is checked out (the workflow runs it on the base commit and on the branch) and writes each render, a
grab every 0.6s and a contact sheet per render.

    python scripts/acceptance/rerender.py <talk.mp4> <out_dir>

It uses only render_moment and its plain inputs, so the same file runs on older commits.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DOOMSCROLLER_ENV_FILE", "")

from app.clipper import edit as edits  # noqa: E402
from app.clipper.media import probe  # noqa: E402
from app.clipper.moments import Moment  # noqa: E402
from app.clipper.render import render_moment  # noqa: E402
from app.clipper.signals import analyse  # noqa: E402
from app.config import settings  # noqa: E402

CLIPS = {
    # The run's own hook for clip 1, as the AI most likely wrote it: the shipped "Why UV never reaches" was this with
    # its last word popped. The hook is fixed here so both commits draw the same text.
    "main_01": dict(segments=[(105.6, 111.13), (111.8, 115.63), (122.67, 125.23), (125.53, 137.2)],
                    hook="Why UV never reaches us"),
    "main_02": dict(segments=[(214.77, 223.7), (227.23, 243.8)], hook="Sun's heat trapped up high"),
}
ASPECTS = ("9:16", "1:1")
GRAB_EVERY = 0.6


def _grabs(clip: Path, out: Path, duration: float) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    at = 0.3
    while at < duration:
        path = out / f"{at:05.1f}.jpg"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{at:.2f}", "-i", str(clip),
                        "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "4", str(path)], check=True,
                       stdin=subprocess.DEVNULL)
        paths.append(path)
        at += GRAB_EVERY
    return paths


def _sheet(grabs: list[Path], path: Path) -> None:
    from PIL import Image, ImageDraw

    tiles = [Image.open(g).convert("RGB") for g in grabs]
    if not tiles:
        return
    w, h = tiles[0].size
    columns = 8
    rows = (len(tiles) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * w, rows * (h + 22)), (0, 0, 0))
    draw = ImageDraw.Draw(sheet)
    for index, (tile, grab) in enumerate(zip(tiles, grabs)):
        x, y = (index % columns) * w, (index // columns) * (h + 22)
        sheet.paste(tile, (x, y + 22))
        draw.text((x + 6, y + 4), f"{grab.stem}s", fill=(255, 255, 0))
    sheet.save(path, quality=85)


def main() -> int:
    source, out_dir = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    info = probe(str(source))
    signals = analyse(str(source), info)
    settings.clip_layout = "framed"
    summary = {}
    for name, spec in CLIPS.items():
        segments = list(spec["segments"])
        for aspect in ASPECTS:
            settings.clip_aspect = aspect
            plan = edits.EditPlan(words=[], segments=segments, speed=1.12)
            moment = Moment(segments[0][0], segments[-1][1], title=name, hook=spec["hook"], kind="speech")
            clip = out_dir / f"{name}_{aspect.replace(':', 'x')}.mp4"
            rendered = render_moment(str(source), info, signals, moment, [], str(clip), edit=plan, captions=False,
                                     brand="", summary=False)
            grabs = _grabs(clip, out_dir / clip.stem, rendered.duration)
            _sheet(grabs, out_dir / f"{clip.stem}_sheet.jpg")
            summary[clip.stem] = {"duration": round(rendered.duration, 3), "focus_x": rendered.focus_x_expr,
                                  "focus_y": rendered.focus_y_expr, "zoom": rendered.zoom_expr[:80]}
            print(clip.stem, json.dumps(summary[clip.stem]), flush=True)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
