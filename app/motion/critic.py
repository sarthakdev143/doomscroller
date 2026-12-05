"""The story3d critic: every rendered shot is judged before anyone sees the Short (docs/saas/motion-blender.md).

Blender measures each shot while it renders (app/motion/blender/scene.py): the subject's face projected into the
camera (in frame, not cropped, not turned away, not hidden by the set; it tries other angles before rendering),
the bodies' pose pops, root jumps and foot sliding, and the frames' exposure and flashes (re-rendered, corrected,
on the spot). Here a vision model looks at three frames of every shot against the line it illustrates. ``verdicts``
turns all of it into a pass or a fix per shot; film3d.render re-renders only the failing shots, at most twice.
"""
from __future__ import annotations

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
