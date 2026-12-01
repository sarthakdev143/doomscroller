"""Re-render the two acceptance clips the framing and hook fixes are about, with no AI, so a before/after is exact.

Release-acceptance run 46354031232 cut main clip 1 from source 105.6-137.2s and main clip 2 from 214.77-223.7 and
227.23-243.8s of the NASA Ames talk (public domain), at the edit speed 1.12, in 9:16 and 1:1 with the framed layout.
An AI run may cut differently and never reach the stretch that went wrong, so this renders exactly those cuts with
whatever code is checked out (the workflow runs it on the base commit and on the branch) and writes each render, a
grab every 0.6s and a contact sheet per render.

    python scripts/acceptance/rerender.py <talk.mp4> <out_dir> [<base_out_dir>/forced.json]

Where the framing changes depends on the edit's word timings (rhythm_points), which an AI-free cut does not have, so
the stretch that went wrong may never be sampled. Two more pieces of evidence make it exact:
- a sweep: the face picked in every frame pair 0.1s apart over clip 2's footage, with the y it would centre on
  (faces.speaker_box_in_pair, the per-look pick the framing is made of); a pick below the frame's middle frames a
  torso.
- a forced stretch: on the base commit, the first look the sweep found centred on a torso is written to forced.json;
  both commits then render clip 2 with a framing change placed so that stretch's middle look is exactly that frame.

It uses only render_moment and plain inputs, so the same file runs on older commits.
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
from app.clipper import faces, render  # noqa: E402
from app.clipper.media import probe  # noqa: E402
from app.clipper.moments import Moment  # noqa: E402
from app.clipper.render import render_moment  # noqa: E402
from app.clipper.signals import analyse  # noqa: E402
from app.clipper.timeline import output_time  # noqa: E402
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
SPEED = 1.12
SWEEP_STEP = 0.1
# A forced stretch is this long in the finished clip, as the edit's own framing changes are (1.0-2.4s).
FORCED_SEC = 1.2


def _grabs(clip: Path, out: Path, duration: float, every: float = GRAB_EVERY, start: float = 0.3,
           end: float = 0.0) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    at = start
    while at < min(end or duration, duration):
        path = out / f"{at:05.2f}.jpg"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{at:.2f}", "-i", str(clip),
                        "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "4", str(path)], check=True,
                       stdin=subprocess.DEVNULL)
        paths.append(path)
        at += every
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


def _sweep(source: Path, info, segments) -> list[dict]:
    """The pick in every frame pair SWEEP_STEP apart over the clip's footage."""
    height = faces._detect_height(info)
    picks = []
    for begin, finish in segments:
        at = begin
        while at < finish:
            error = ""
            try:
                found = faces.speaker_box_in_pair(*faces._frames_at(str(source), at, height))
            except Exception as exc:  # noqa: BLE001 - recorded, the sweep goes on
                found, error = None, type(exc).__name__
            picks.append({"t": round(at, 2), "x": round(found[0], 3) if found else None,
                          "y": round(found[1], 3) if found else None, **({"error": error} if error else {})})
            at += SWEEP_STEP
    return picks


def _render(source: Path, info, signals, name: str, spec: dict, aspect: str, clip: Path, summary: dict,
            points=None):
    settings.clip_aspect = aspect
    segments = list(spec["segments"])
    plan = edits.EditPlan(words=[], segments=segments, speed=SPEED)
    moment = Moment(segments[0][0], segments[-1][1], title=name, hook=spec["hook"], kind="speech")
    original = render.rhythm_points
    if points is not None:
        render.rhythm_points = lambda *a, **k: list(points)
    try:
        rendered = render_moment(str(source), info, signals, moment, [], str(clip), edit=plan, captions=False,
                                 brand="", summary=False)
    finally:
        render.rhythm_points = original
    summary[clip.stem] = {"duration": round(rendered.duration, 3), "focus_x": rendered.focus_x_expr,
                          "focus_y": rendered.focus_y_expr, "zoom": rendered.zoom_expr[:80],
                          **({"rhythm_points": [round(p, 3) for p in points]} if points is not None else {})}
    print(clip.stem, json.dumps(summary[clip.stem]), flush=True)
    return rendered


def main() -> int:
    source, out_dir = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    forced_from = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else None
    out_dir.mkdir(parents=True, exist_ok=True)
    info = probe(str(source))
    signals = analyse(str(source), info)
    settings.clip_layout = "framed"
    summary: dict = {}
    for name, spec in CLIPS.items():
        for aspect in ASPECTS:
            clip = out_dir / f"{name}_{aspect.replace(':', 'x')}.mp4"
            rendered = _render(source, info, signals, name, spec, aspect, clip, summary)
            grabs = _grabs(clip, out_dir / clip.stem, rendered.duration)
            _sheet(grabs, out_dir / f"{clip.stem}_sheet.jpg")

    segments = list(CLIPS["main_02"]["segments"])
    picks = _sweep(source, info, segments)
    torso = [p for p in picks if p["y"] is not None and p["y"] > 0.5]
    summary["sweep_main_02"] = {"looks": len(picks), "with_a_face": sum(1 for p in picks if p["y"] is not None),
                                "torso_picks": len(torso), "torso_at": [p["t"] for p in torso]}
    (out_dir / "sweep_main_02.json").write_text(json.dumps(picks, indent=0), encoding="utf-8")
    print("sweep", json.dumps(summary["sweep_main_02"]), flush=True)

    if forced_from is not None and forced_from.is_file():
        forced = json.loads(forced_from.read_text(encoding="utf-8"))
    elif torso:
        forced = {"t": torso[0]["t"]}
    else:
        forced = None
    if forced:
        (out_dir / "forced.json").write_text(json.dumps(forced), encoding="utf-8")
        # The stretch's middle look (looks sit at 1/4, 2/4 and 3/4 of it) lands on that frame.
        middle = output_time(segments, float(forced["t"])) / SPEED
        start = max(1.0, middle - FORCED_SEC / 2)
        points = [0.0, start, start + FORCED_SEC]
        for aspect in ASPECTS:
            clip = out_dir / f"main_02_forced_{aspect.replace(':', 'x')}.mp4"
            rendered = _render(source, info, signals, "main_02", CLIPS["main_02"], aspect, clip, summary, points)
            grabs = _grabs(clip, out_dir / clip.stem, rendered.duration, every=0.2, start=max(0.1, start - 0.6),
                           end=start + FORCED_SEC + 0.8)
            _sheet(grabs, out_dir / f"{clip.stem}_sheet.jpg")
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
