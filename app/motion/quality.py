"""The motion quality gate: no text overlaps, nothing flashes, frame 0 works as a thumbnail, the sound sits at -14
LUFS, plus a contact sheet.

    python -m app.motion.quality OUT_DIR/report.json   # exit 1 when the render failed a gate

Overlap: every frame, the Remotion page reports the box of each visible text element (class "txt"; render.mjs
collects them into boxes.json). A caption must stay inside the caption band; any other text must stay inside the
platform-safe area and out of the band; no two text boxes may touch. Flash: a jump of FLASH_STEP luma levels or more
that comes back within a third of a second (a strobe, never a cut). Stdlib and ffmpeg only.
"""
from __future__ import annotations

import json
import math
import re
import subprocess
import sys
from pathlib import Path

from app.winproc import background_subprocess_kwargs

LAYOUT = json.loads((Path(__file__).resolve().parent / "remotion" / "src" / "layout.json").read_text(encoding="utf-8"))
FLASH_STEP = 40      # of 255: a full-frame luma jump this big, out and back, reads as a flash
SLACK = 2            # px: anti-aliasing and rounding
LUFS, LUFS_SLACK = -14.0, 1.0  # the platforms' loudness target, and how far the AAC mux may drift from it


def _rect(b: dict) -> tuple[float, float, float, float]:
    return b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"]


def _touch(a, b) -> bool:
    return a[0] < b[2] - SLACK and a[2] > b[0] + SLACK and a[1] < b[3] - SLACK and a[3] > b[1] + SLACK


def text_problems(boxes: list[dict], layout: dict = LAYOUT) -> list[str]:
    """What is wrong with one frame's text boxes; empty when the frame is clean."""
    s, band = layout["safe"], layout["band"]
    band_r = (0, band["y0"], layout["W"], band["y1"])
    out = []
    for b in boxes:
        r, name = _rect(b), f'{b.get("id") or "text"} "{b.get("text", "")}"'
        if b.get("id") == "caption":
            if r[1] < band["y0"] - SLACK or r[3] > band["y1"] + SLACK or r[0] < s["x0"] - SLACK or r[2] > s["x1"] + SLACK:
                out.append(f"{name} leaves the caption band")
            continue
        if r[0] < s["x0"] - SLACK or r[2] > s["x1"] + SLACK or r[1] < s["y0"] - SLACK or r[3] > s["y1"] + SLACK:
            out.append(f"{name} is outside the platform-safe area")
        if _touch(r, band_r):
            out.append(f"{name} enters the caption band")
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            if _touch(_rect(a), _rect(b)):
                out.append(f'{a.get("id")} "{a.get("text", "")}" overlaps {b.get("id")} "{b.get("text", "")}"')
    return out


def overlap_report(frames: dict, fps: int, limit: int = 40) -> list[dict]:
    """Every distinct problem with the first time it happens (frames: {frame: boxes} from render.mjs)."""
    seen, out = set(), []
    for f in sorted(frames, key=int):
        for p in text_problems(frames[f]):
            if p not in seen:
                seen.add(p)
                out.append({"t": round(int(f) / fps, 2), "problem": p})
    return out[:limit]


def flashes(luma: list[float], fps: int) -> list[float]:
    """Times (s) where the picture jumps by FLASH_STEP or more and jumps back within a third of a second."""
    window, out, i = max(1, round(fps / 3)), [], 1
    while i < len(luma):
        d = luma[i] - luma[i - 1]
        if abs(d) >= FLASH_STEP:
            back = next((j for j in range(i + 1, min(len(luma), i + 1 + window))
                         if (luma[j] - luma[j - 1]) * d < 0 and abs(luma[j] - luma[i - 1]) < abs(d) / 2), None)
            if back is not None:
                out.append(round(i / fps, 2))
                i = back
        i += 1
    return out


def _ffmpeg(args: list[str]) -> str:
    done = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", *args], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, **background_subprocess_kwargs(low_priority=True))
    if done.returncode:
        raise RuntimeError(done.stderr[-500:])
    return done.stdout + done.stderr


def _stats(video: Path) -> list[dict]:
    text = _ffmpeg(["-i", str(video), "-an", "-vf", "scale=108:192,signalstats,metadata=mode=print:file=-",
                    "-f", "null", "-"])
    rows, cur = [], {}
    for key, value in re.findall(r"lavfi\.signalstats\.(YAVG|YMIN|YMAX)=([\d.]+)", text):
        cur[key] = float(value)
        if len(cur) == 3:
            rows.append(cur)
            cur = {}
    return rows


def first_frame_ok(stats: dict) -> bool:
    """Frame 0 is the thumbnail: not black, and with real contrast in it."""
    return stats["YAVG"] >= 20 and stats["YMAX"] - stats["YMIN"] >= 80


def contact_sheet(video: Path, png: Path, duration: float, tiles: int = 18) -> None:
    rows = math.ceil(tiles / 6)
    _ffmpeg(["-y", "-i", str(video), "-an", "-vf", f"fps={tiles / max(duration, 1):.4f},scale=216:384,tile=6x{rows}",
             "-frames:v", "1", str(png)])


def loudness(video: Path) -> float:
    """The soundtrack's integrated loudness in LUFS (EBU R128), -inf when silent or unmeasurable."""
    found = re.findall(r"I:\s+(-?[\d.]+|-inf) LUFS", _ffmpeg(["-i", str(video), "-vn", "-af", "ebur128", "-f", "null", "-"]))
    return float(found[-1]) if found else -math.inf


def check(video: Path, boxes_path: Path, out_dir: Path, fps: int) -> dict:
    frames = json.loads(Path(boxes_path).read_text(encoding="utf-8")) if Path(boxes_path).is_file() else {}
    lufs = loudness(video)
    loud_ok = abs(lufs - LUFS) <= LUFS_SLACK
    stats = _stats(video)
    luma = [s["YAVG"] for s in stats]
    duration = len(luma) / fps
    contact_sheet(video, out_dir / "contact.png", duration)
    _ffmpeg(["-y", "-i", str(video), "-frames:v", "1", str(out_dir / "thumbnail.jpg")])
    overlaps = overlap_report(frames, fps)
    flash = flashes(luma, fps)
    first = bool(stats) and first_frame_ok(stats[0])
    missing = sum(1 for f in range(len(luma)) if str(f) not in frames)
    return {"ok": not overlaps and not flash and first and missing == 0 and loud_ok, "overlaps": overlaps,
            "flashes": flash, "first_frame": {"ok": first, **(stats[0] if stats else {})},
            "loudness": {"ok": loud_ok, "lufs": lufs if math.isfinite(lufs) else None},
            "frames_checked": len(frames), "frames_unchecked": missing}


if __name__ == "__main__":
    report = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    q = report.get("quality") or {}
    print(json.dumps(q, indent=2, ensure_ascii=False))
    sys.exit(0 if q.get("ok") else 1)
