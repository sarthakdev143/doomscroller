"""The story3d critic: every rendered shot is judged before anyone sees the Short (docs/saas/motion-blender.md).

Blender measures each shot while it renders (app/motion/blender/scene.py): the subject's face projected into the
camera (in frame, not cropped, not turned away, not hidden by the set; it tries other angles before rendering),
the bodies' pose pops, root jumps and foot sliding, and the frames' exposure and flashes (re-rendered, corrected,
on the spot). Here a vision model looks at three frames of every shot against the line it illustrates. ``verdicts``
turns all of it into a pass or a fix per shot; film3d.render re-renders only the failing shots, at most twice.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from app.winproc import background_subprocess_kwargs

WIDER = {"ecu": "close", "close": "medium", "medium": "wide", "wide": "wide"}
CLOSER = {"wide": "medium", "medium": "close", "close": "ecu", "ecu": "ecu"}
_LOOK = """You are the picture editor of a 3D-animated YouTube Short. Three frames (start, middle, end) of ONE shot.
The narrator says: {say!r}
The shot must show: {shows} ({who} doing "{action}" with a {face} face, {size} shot, in a {place}).
Judge only what you see. Reply JSON only:
{{"subject_visible": true/false, "action_matches": true/false, "broken": ["each visible defect, 3-8 words: body
through furniture or floor, floating, limbs twisted, face cut off or hidden, back of the head in a close shot, hand
covering the face, blown-out white or black frame, empty frame, giant or tiny object"], "score": 1-10 (how good and
clear this shot is for its line), "fix": "ok|wider|closer|other_side|brighter|darker"}}"""


def strip(frames: Path, start: int, end: int, out: Path) -> Path:
    """Three frames of the shot side by side (15%, 50%, 85% through), small: what the vision model sees."""
    picks = [start + round((end - start) * u) for u in (0.15, 0.5, 0.85)]
    args = []
    for f in picks:
        args += ["-i", str(frames / f"{f:05d}.png")]
    subprocess.run(["ffmpeg", "-y", "-v", "error", *args, "-filter_complex",
                    "[0][1][2]hstack=3,scale=810:480", "-frames:v", "1", "-q:v", "3", str(out)], check=True,
                   stdin=subprocess.DEVNULL, **background_subprocess_kwargs(low_priority=True))
    return out


def doing(shot: dict, beat: dict) -> tuple[str, str]:
    """(action clip, expression) of the shot's subject when the shot starts; the setup "builds" or "stands"."""
    if shot["focus"] == "@setup":
        at = (shot["start"] - beat["start"]) / max(beat["end"] - beat["start"], 1)
        return ("builds" if any(at - 0.01 <= f < at + 0.5 for _, f in beat.get("setup", [])) else "stands"), "neutral"
    actor = next((a for a in beat["actors"] if a["who"] == shot["focus"]), None)
    if actor is None:
        return "idle", "neutral"
    at = (shot["start"] - beat["start"]) / max(beat["end"] - beat["start"], 1)
    action = next((c for c, f in reversed(actor["clips"]) if f <= at + 1e-6), actor["clips"][0][0])
    face = next((x for x, f in reversed(actor.get("expressions") or [["neutral", 0]]) if f <= at + 1e-6), "neutral")
    return action, face


def look(shot: dict, beat: dict, say: str, image: Path) -> dict:
    """The vision model's verdict on one shot, or {"skipped": reason} when no model can see."""
    from app.clipper import ai
    if not ai.can_see():
        return {"skipped": "no vision model configured"}
    action, face = doing(shot, beat)
    try:
        got = ai.ask_json(_LOOK.format(say=say, shows=shot.get("shows") or "the line", who=shot["focus"],
                                       action=action, face=face, size=shot["size"], place=beat["place"]),
                          files=[str(image)])
    except ai.AIBusy as exc:
        return {"skipped": f"vision busy: {exc}"}
    return got if isinstance(got, dict) else {"skipped": "no usable reply"}


def judge(entry: dict, seen: dict) -> tuple[list[str], dict]:
    """(problems, the change that should fix them) for one shot from Blender's measures and the vision verdict."""
    problems, change = [], {}
    framing, light = entry.get("framing") or {}, entry.get("exposure") or {}
    if framing.get("bad_after", 0) > 0.3:
        problems.append("framing: " + ", ".join(framing.get("why_after") or []))
        change.update(size=WIDER[entry["size"]], azimuth=-(entry.get("azimuth") or 28))
    if light.get("problem"):
        problems.append(f"exposure: {light['problem']} after {light.get('renders')} renders")
    for m in entry.get("motion") or []:
        if m["pops"] or m["jumps"]:
            problems.append(f"motion: {m['who']} pops at {m['pops'][:3]} jumps at {m['jumps'][:3]}")
            change["blend"] = 24
        if m["slide"] > 0.35:
            problems.append(f"motion: {m['who']} feet slide {m['slide']:.0%} of planted frames")
    if seen.get("skipped"):  # unjudged is not passed; there is nothing to change for it
        problems.append(f"vision: not judged ({seen['skipped'][:60]})")
    else:
        broken = [b for b in seen.get("broken") or [] if isinstance(b, str)]
        if not seen.get("subject_visible", True) or int(seen.get("score") or 0) < 6 or broken:
            problems.append(f"vision {seen.get('score')}/10: " + "; ".join(broken or ["subject or action unclear"]))
            fix = seen.get("fix")
            if fix == "wider":
                change.setdefault("size", WIDER[entry["size"]])
            elif fix == "closer":
                change.setdefault("size", CLOSER[entry["size"]])
            elif fix == "other_side":
                change.setdefault("azimuth", -(entry.get("azimuth") or 28))
            elif fix in ("brighter", "darker"):
                change["exposure"] = (light.get("lift") or 0) + (0.7 if fix == "brighter" else -0.7)
    return problems, change


_LOOK_2D = """You are the picture editor of an animated YouTube Short: stickman characters acting over painted
backgrounds. Three frames of ONE shot, left to right in time (usually just before its main event, just after it,
and its end). The narrator says: {say!r}
The shot must show: {intent}
The caption shows only the phrase being spoken at that moment, so it is never "cut off"; it sits slightly above
the middle of the frame by design, over the background art. Judge only the picture. Reply JSON only:
{{"shows_the_line": true/false (a viewer who hears the line sees it happen), "broken": ["each visible defect, 3-8
words, in the characters and props, not the background painting's own framing or weather: limb detached or through
a prop, figure floating off the ground, a character or prop cut off by the frame, text clipped or
overlapping, prop in the wrong place, empty or unreadable frame, two copies of a figure"], "score": 1-10 (how
clearly and well this shot shows its line)}}"""
VISION_WAIT_S = 900  # how long one shot's review may wait for a free vision route before it counts as unjudged


def look_shot(image: Path, say: str, intent: str) -> dict:
    """The vision model's verdict on one 2D shot. A busy chain is waited for (AIBusy carries the balancer's time
    until the first route frees) instead of skipped; still busy after VISION_WAIT_S, it is {"skipped": ...}."""
    import time

    from app.clipper import ai
    if not ai.can_see():
        return {"skipped": "no vision model configured"}
    waited = 0.0
    while True:
        try:
            got = ai.ask_json(_LOOK_2D.format(say=say, intent=intent), files=[str(image)])
            return got if isinstance(got, dict) else {"skipped": "no usable reply"}
        except ai.AIBusy as exc:
            if waited + exc.retry_after_s > VISION_WAIT_S:
                return {"skipped": f"vision busy for {waited:.0f} s: {exc}"}
            time.sleep(exc.retry_after_s)
            waited += exc.retry_after_s


def _gray_frames(video: Path, fps: int):
    """Every frame of the video as 108x192 grey, float32 (numpy)."""
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-an", "-vf", f"fps={fps},scale=108:192,format=gray",
                          "-f", "rawvideo", "-"], check=True, capture_output=True, stdin=subprocess.DEVNULL,
                         **background_subprocess_kwargs(low_priority=True)).stdout
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, 192, 108).astype(np.float32)


def pops(frames, cuts: list[int], fps: int) -> list[float]:
    """Times where the picture jumps between two frames far more than around them, inside a shot (a cut is meant to
    change the picture): a pose snapping, an object appearing in one frame."""
    import numpy as np
    diff = np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2))
    out = []
    for i, d in enumerate(diff, start=1):
        if any(abs(i - c) <= 1 for c in cuts):
            continue
        around = np.median(diff[max(0, i - 13):i + 12])
        if d > max(6.0, 5 * around):
            out.append(round(i / fps, 2))
    return out


def same_shots(frames, shots: list[dict], fps: int, bits: int = 20) -> list[str]:
    """Shots whose middle frames look the same (a 16x16 difference hash within ``bits`` of 256): a repeated shot."""
    import numpy as np

    def dhash(f):
        rows = np.array_split(f, 16, axis=0)
        grid = np.array([[c.mean() for c in np.array_split(r, 17, axis=1)] for r in rows])
        return (grid[:, 1:] > grid[:, :-1]).flatten()
    hashes = [dhash(frames[min(len(frames) - 1, int((s["start"] + s["end"]) / 2 * fps))]) for s in shots]
    out = []
    for i in range(len(shots)):
        for j in range(i + 1, len(shots)):
            if int((hashes[i] != hashes[j]).sum()) <= bits:
                out.append(f"{shots[j]['id']} repeats {shots[i]['id']}")
    return out


def review_video(video: Path, shots: list[dict], out: Path, fps: int = 30) -> dict:
    """The critic for a finished 2D Short (the stickman route): flashes, pops and repeated shots measured on the
    decoded video, and a vision verdict per shot against its line (``shots``: id, start, end, say, intent). Unjudged
    shots fail. -> the log, also written to ``out/critic.json`` with each shot's strip under ``out/strips``."""
    from . import quality
    frames = _gray_frames(video, fps)
    luma = [float(f.mean()) for f in frames]
    cuts = [round(s["start"] * fps) for s in shots[1:]]
    log = {"flashes": quality.flashes(luma, fps), "pops": pops(frames, cuts, fps),
           "repeats": same_shots(frames, shots, fps), "shots": {}}
    (out / "strips").mkdir(parents=True, exist_ok=True)
    for s in shots:
        strip_path = out / "strips" / f"{s['id']}.jpg"
        # the shot's own moments (before and after its event) when given, else 15%, 50% and 85% through
        picks = s.get("frames") or [s["start"] + (s["end"] - s["start"]) * u for u in (0.15, 0.5, 0.85)]
        args = []
        for t in picks:
            args += ["-ss", f"{t:.3f}", "-i", str(video)]
        subprocess.run(["ffmpeg", "-y", "-v", "error", *args, "-filter_complex",
                        "[0:v]trim=end_frame=1[a];[1:v]trim=end_frame=1[b];[2:v]trim=end_frame=1[c];"
                        "[a][b][c]hstack=3,scale=810:480", "-frames:v", "1", "-q:v", "3", str(strip_path)],
                       check=True, stdin=subprocess.DEVNULL, **background_subprocess_kwargs(low_priority=True))
        seen = look_shot(strip_path, s["say"], s["intent"])
        problems = [f"vision: not judged ({seen['skipped'][:80]})"] if seen.get("skipped") else []
        if not seen.get("skipped"):
            broken = [b for b in seen.get("broken") or [] if isinstance(b, str)]
            if not seen.get("shows_the_line") or int(seen.get("score") or 0) < 7 or broken:
                problems.append(f"vision {seen.get('score')}/10: " + "; ".join(broken or ["does not show its line"]))
        problems += [f"pop at {t} s" for t in log["pops"] if s["start"] <= t < s["end"]]
        problems += [f"flash at {t} s" for t in log["flashes"] if s["start"] <= t < s["end"]]
        log["shots"][s["id"]] = {"start": s["start"], "end": s["end"], "say": s["say"], "vision": seen,
                                 "problems": problems}
    log["failing"] = {k: v["problems"] for k, v in log["shots"].items() if v["problems"]}
    log["passed"] = not log["failing"] and not log["repeats"] and not log["flashes"] and not log["pops"]
    (out / "critic.json").write_text(json.dumps(log, indent=1), encoding="utf-8")
    return log


def repeats(film: dict) -> list[str]:
    """Shots that repeat an earlier one's set, subject, action, size, angle and side (film3d.plan leaves none)."""
    seen, out = {}, []
    for i, beat in enumerate(film["beats"]):
        for k, s in enumerate(beat["shots"]):
            sign = (beat["place"], s["focus"], doing(s, beat)[0], s["size"], s["angle"], s["azimuth"] > 0)
            if sign in seen:
                out.append(f"beat {i} shot {k} repeats beat {seen[sign][0]} shot {seen[sign][1]}")
            seen.setdefault(sign, (i, k))
    return out
