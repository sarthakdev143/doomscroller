"""The story3d template's film: a scene script (app/motion/samples/story3d_*.json) and the voice's timing in, a
code-built 3D film out, drawn by Blender (app/motion/blender/scene.py) on a GPU machine. docs/saas/motion-blender.md.

plan() turns each narrated line into a beat (a place, actors with a clip and a path) cut into shots of ~1.1 s on word
starts (docs/saas/motion-reference.md: a new picture every 0.8-1.5 s), each with one camera move from the
shot-director vocabulary. render() runs Blender, then upscales its frames to 1080x1920. Stdlib only at import.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

from app.winproc import background_subprocess_kwargs

ROOT = Path(__file__).resolve().parent
MODEL_DIRS = [ROOT / "blender" / "models", ROOT / "remotion" / "models"]
# Poly Haven HDRIs (CC0), 2k, per place; fetched once into the cache.
HDRI = {"street": "kloofendal_48d_partly_cloudy_puresky", "room": "kloofendal_48d_partly_cloudy_puresky",
        "park": "sunflowers_puresky", "prehistoric": "sunflowers_puresky"}
PLACES = ("ocean", "street", "room", "park", "prehistoric")
ACTIONS = ("idle", "walk", "run", "swim", "wave", "gesture", "shock", "fall", "pickup", "jump")
MOVES = ("dolly_in", "dolly_out", "push_close", "orbit", "crane_up", "crane_down", "whip", "truck", "handheld")
SIZES = ("wide", "medium", "close", "ecu", "scale")
SPEED = {"walk": 1.3, "run": 3.6, "swim": 0.7}  # metres a second for a 1.7 m person; scaled by the actor's size
CUT_SEC, MIN_SHOT, SNAP = 1.1, 0.6, 0.3
REVEAL_HOLD = 2.4  # the reveal's first shot is held: one long beat per film (motion-reference.md)
# After a beat's first shot, its shots cycle these (size, move, azimuth from the subject's facing, angle).
CYCLE = [("close", "push_close", 30, "eye"), ("medium", "orbit", 70, "low"), ("ecu", "dolly_in", 15, "eye"),
         ("wide", "crane_up", -35, "high"), ("medium", "truck", 95, "eye"), ("close", "handheld", -25, "low")]


def _cuts(t0: float, t1: float, words: list[float], first: float) -> list[float]:
    """Cut times inside (t0, t1): about every CUT_SEC (the first after ``first`` s), each moved to the nearest word
    start within SNAP s, no shot shorter than MIN_SHOT."""
    out, t = [], t0 + first
    while t1 - t > MIN_SHOT + 0.2:
        near = [w for w in words if abs(w - t) <= SNAP and w - (out[-1] if out else t0) >= MIN_SHOT
                and t1 - w >= MIN_SHOT]
        cut = min(near, key=lambda w: abs(w - t)) if near else t
        out.append(cut)
        t = cut + CUT_SEC
    return out


def _actor(spec: dict, cast: dict, seconds: float) -> dict:
    who, do = spec["who"], spec.get("do", "idle")
    size = cast[who]["size"] if cast[who]["dim"] == "h" else cast[who]["size"] * 0.35
    at = [*spec.get("at", [0, 0]), 0][:3]  # [x, y] or [x, y, z], metres
    face = math.radians(spec.get("face", 0))
    stop = 0.55 if spec.get("then") and not SPEED.get(spec["then"]) else 1.0  # moving, then standing still
    step = SPEED.get(do, 0) * max(size / 1.7, 0.5) * seconds * stop
    to = [*spec["to"], at[2]][:3] if spec.get("to") else [at[0] + math.cos(face) * step,
                                                          at[1] + math.sin(face) * step, at[2]]
    clips = [[do, 0.0]] + ([[spec["then"], 0.55]] if spec.get("then") else [])
    return {"who": who, "cast": who, "clips": clips, "from": at, "to": to,
            "stop": stop, "face": spec.get("face", 0), "count": spec.get("count", 1)}


def plan(script: dict, spans: list, words: list[float], fps: int, *, duration: float) -> dict:
    """The film for scene.py: per scene a beat with its actors and shots (frames). Scenes changing place start on a
    whip; a scene of kind "reveal" opens on a held scale shot of its biggest actor."""
    cast = script["cast"]
    beats, prev_place = [], None
    for i, (scene, (s, _, e)) in enumerate(zip(script["scenes"], spans)):
        e = duration if i == len(spans) - 1 else e
        actors = [_actor(a, cast, e - s) for a in scene["actors"]]
        focus = scene.get("focus") or actors[0]["who"]
        biggest = max(actors, key=lambda a: cast[a["who"]]["size"])["who"]
        reveal = scene.get("kind") == "reveal"
        times = [s, *_cuts(s, e, words, REVEAL_HOLD if reveal else CUT_SEC), e]
        shots = []
        for k, (a, b) in enumerate(zip(times, times[1:])):
            if k == 0:
                size, move, az, angle = ("scale", "crane_up", 85, "eye") if reveal else (
                    scene.get("size", "medium"), scene.get("camera", "dolly_in"), 35, scene.get("angle", "eye"))
                if scene["place"] != prev_place and i and not reveal:
                    move = "whip"
            else:
                size, move, az, angle = CYCLE[(k - 1 + i) % len(CYCLE)]
            shots.append({"start": round(a * fps), "end": round(b * fps), "size": size, "move": move,
                          "azimuth": az, "angle": angle,
                          "focus": biggest if size in ("wide", "scale") else focus})
        beats.append({"place": scene["place"], "start": round(s * fps), "end": round(e * fps), "actors": actors,
                      "shots": shots, "kind": scene.get("kind", "beat")})
        prev_place = scene["place"]
    return {"fps": fps, "cast": cast, "beats": beats}


def check(script: dict) -> None:
    """A story3d script's shape; raises ValueError naming the first problem (scripts are hand-written for now)."""
    cast = script.get("cast") or {}
    for who, c in cast.items():
        if c.get("dim") not in ("h", "l") or not c.get("model") or not c.get("size"):
            raise ValueError(f"cast {who}: needs model, size and dim h|l")
    for i, s in enumerate(script.get("scenes") or []):
        if s.get("place") not in PLACES or not s.get("say") or not s.get("actors"):
            raise ValueError(f"scene {i}: needs say, a place in {PLACES} and actors")
        for a in s["actors"]:
            if a.get("who") not in cast or a.get("do", "idle") not in ACTIONS or a.get("then", "idle") not in ACTIONS:
                raise ValueError(f"scene {i}: actor {a.get('who')} unknown or does an unknown action")
        if s.get("camera", "dolly_in") not in MOVES or s.get("size", "medium") not in SIZES:
            raise ValueError(f"scene {i}: unknown camera move or size")
    if not script.get("scenes"):
        raise ValueError("no scenes")


def _hdris(cache: Path, places: set) -> dict:
    out = {}
    for place in places & set(HDRI):
        path = cache / "hdri" / f"{HDRI[place]}_2k.hdr"
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(
                f"https://dl.polyhaven.org/file/ph-assets/HDRIs/hdr/2k/{HDRI[place]}_2k.hdr", path.with_suffix(".part"))
            path.with_suffix(".part").replace(path)
        out[place] = str(path)
    return out


def render(film: dict, out: Path, cache: Path, *, engine: str = "eevee", samples: int = 32,
           internal: tuple[int, int] = (720, 1280), budget: float = 4.0) -> dict:
    """Blender draws the film's frames at ``internal`` size, ffmpeg upscales them to 1080x1920 (Lanczos, a light
    sharpen) into ``out``. -> Blender's render report plus the wall seconds."""
    frames = cache / "frames3d" / out.stem  # not under Remotion's public dir, which its bundler copies whole
    shutil.rmtree(frames, ignore_errors=True)  # a failed earlier render's frames would fill gaps in this one
    job = {**film, "engine": engine, "samples": samples, "size": list(internal), "budget_sec_per_frame": budget,
           "frames": str(frames), "model_dirs": [str(d) for d in MODEL_DIRS],
           "hdri": _hdris(cache, {b["place"] for b in film["beats"]})}
    job_path = out.parent / "film3d.json"
    job_path.write_text(json.dumps(job, indent=1), encoding="utf-8")
    t = time.time()
    subprocess.run([os.environ.get("BLENDER_BIN", "blender"), "-b", "--factory-startup", "-noaudio", "-P",
                    str(ROOT / "blender" / "scene.py"), "--", str(job_path)], check=True, stdin=subprocess.DEVNULL,
                   **background_subprocess_kwargs(low_priority=True))
    blend = time.time() - t
    total = film["beats"][-1]["end"]
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-framerate", str(film["fps"]), "-start_number", "0", "-i",
                    str(frames / "%05d.png"), "-frames:v", str(total), "-vf",
                    "scale=1080:1920:flags=lanczos,unsharp=5:5:0.6,format=yuv420p", "-c:v", "libx264", "-crf", "16",
                    "-preset", "veryfast", str(out)], check=True, stdin=subprocess.DEVNULL,
                   **background_subprocess_kwargs(low_priority=True))
    report = json.loads((frames / "render.json").read_text(encoding="utf-8"))
    shutil.rmtree(frames, ignore_errors=True)
    return {**report, "blender_seconds": round(blend, 1), "frames": total}


def cues(film: dict, fps: int, reveal: float | None) -> list:
    """Sound for the picture: a whoosh into every whip and beat change, a hit when someone falls, the riser and
    impact on the reveal."""
    from app.clipper import sfx

    out = []
    for i, beat in enumerate(film["beats"]):
        if i:
            out.append(sfx.Cue(max(0.0, beat["start"] / fps - 0.1), sfx.WHOOSH))
        for shot in beat["shots"][1:]:
            if shot["move"] in ("whip", "push_close"):
                out.append(sfx.Cue(shot["start"] / fps, sfx.WHOOSH))
        for a in beat["actors"]:
            for action, at in a["clips"]:
                if action in ("fall", "shock", "jump"):
                    t = (beat["start"] + (beat["end"] - beat["start"]) * at) / fps
                    out.append(sfx.Cue(t + (0.6 if action == "fall" else 0.05), sfx.IMPACT))
    if reveal is not None:
        out += [sfx.Cue(max(0.0, reveal - sfx.RISER_SEC), sfx.RISER), sfx.Cue(reveal, sfx.IMPACT)]
    return out
