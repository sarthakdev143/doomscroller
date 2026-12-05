"""The story3d template's film: a scene script (app/motion/blender/samples/story3d_*.json) and the voice's timing in,
a code-built 3D film out, drawn by Blender (app/motion/blender/scene.py) on a GPU machine. docs/saas/motion-blender.md.

plan() turns each narrated line into a beat (a place, actors with a clip and a path) cut into shots of ~1.1 s on word
starts (docs/saas/motion-reference.md: a new picture every 0.8-1.5 s), each with one camera move from the
shot-director vocabulary. fetch_assets() downloads the characters' kit, the motion capture, props, materials and skies
once into the cache. render() runs Blender, then upscales its frames to 1080x1920. Stdlib only at import.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.winproc import background_subprocess_kwargs

ROOT = Path(__file__).resolve().parent
MODEL_DIRS = [ROOT / "remotion" / "models"]  # the committed CC0 glTF animals, vehicles and props
MANIFEST = json.loads((ROOT / "blender" / "assets.json").read_text(encoding="utf-8"))
PLACES = ("ocean", "street", "room", "office", "hospital", "kitchen", "park", "prehistoric")
ACTIONS = ("idle", "walk", "run", "swim", "talk", "wave", "gesture", "shock", "fall", "pickup", "jump")
MOVES = ("dolly_in", "dolly_out", "push_close", "orbit", "crane_up", "crane_down", "whip", "truck", "handheld")
SIZES = ("wide", "medium", "close", "ecu", "scale")
SPEED = {"walk": 1.3, "run": 3.6, "swim": 0.7}  # metres a second for a 1.7 m person; scaled by the actor's size
FPS = 24  # rendered frame rate: 20% fewer frames than the 30 fps composition, which plays it as is
CUT_SEC, MIN_SHOT, SNAP = 1.1, 0.6, 0.3
REVEAL_HOLD = 2.4  # the reveal's first shot is held: one long beat per film (motion-reference.md)
# After a beat's first shot, its shots cycle these (size, move, azimuth from the subject's facing, angle).
CYCLE = [("close", "push_close", 30, "eye"), ("medium", "orbit", 70, "low"), ("ecu", "dolly_in", 15, "eye"),
         ("wide", "crane_up", -35, "high"), ("medium", "truck", 95, "eye"), ("close", "handheld", -25, "low")]
_UA = {"User-Agent": "doomscroller-story3d/1.0"}


def _cuts(t0: float, t1: float, starts: list[float], first: float) -> list[float]:
    """Cut times inside (t0, t1): about every CUT_SEC (the first after ``first`` s), each moved to the nearest word
    start within SNAP s, no shot shorter than MIN_SHOT."""
    out, t = [], t0 + first
    while t1 - t > MIN_SHOT + 0.2:
        near = [w for w in starts if abs(w - t) <= SNAP and w - (out[-1] if out else t0) >= MIN_SHOT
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


def plan(script: dict, spans: list, words: list[dict], fps: int, *, duration: float) -> dict:
    """The film for scene.py: per scene a beat with its actors and shots (frames), plus the words (seconds) a
    talking character's mouth follows. Scenes changing place start on a whip. A scene of kind "reveal" opens on a
    held pull-back from its ``near`` actor's face that reveals the biggest actor behind it, then a side-on scale
    shot of the biggest actor (or that scale shot alone without ``near``)."""
    cast = script["cast"]
    starts = [w["start"] for w in words]
    beats, prev_place = [], None
    for i, (scene, (s, _, e)) in enumerate(zip(script["scenes"], spans)):
        e = duration if i == len(spans) - 1 else e
        actors = [_actor(a, cast, e - s) for a in scene["actors"]]
        focus = scene.get("focus") or actors[0]["who"]
        biggest = max(actors, key=lambda a: cast[a["who"]]["size"])["who"]
        reveal, near = scene.get("kind") == "reveal", scene.get("near")
        times = [s, *_cuts(s, e, starts, REVEAL_HOLD if reveal else CUT_SEC), e]
        shots = []
        for k, (a, b) in enumerate(zip(times, times[1:])):
            if reveal and near and k < 2:
                size, move, az, angle, who = (("ecu", "pull_reveal", 0, "eye", near) if k == 0 else
                                              ("scale", "dolly_out", 85, "eye", biggest))
            elif k == 0:
                size, move, az, angle = ("scale", "crane_up", 85, "eye") if reveal else (
                    scene.get("size", "medium"), scene.get("camera", "dolly_in"), 35, scene.get("angle", "eye"))
                if scene["place"] != prev_place and i and not reveal:
                    move = "whip"
                who = biggest if size in ("wide", "scale") else focus
            else:
                size, move, az, angle = CYCLE[(k - 1 + i) % len(CYCLE)]
                who = biggest if size in ("wide", "scale") else focus
            shots.append({"start": round(a * fps), "end": round(b * fps), "size": size, "move": move,
                          "azimuth": az, "angle": angle, "focus": who, "behind": biggest if move == "pull_reveal" else ""})
        beats.append({"place": scene["place"], "start": round(s * fps), "end": round(e * fps), "actors": actors,
                      "shots": shots, "kind": scene.get("kind", "beat")})
        prev_place = scene["place"]
    return {"fps": fps, "cast": cast, "beats": beats,
            "words": [{"text": w["text"], "start": w["start"], "end": w["end"]} for w in words]}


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
        if s.get("near") and s["near"] not in {a["who"] for a in s["actors"]}:
            raise ValueError(f"scene {i}: near names no actor of the scene")
    if not script.get("scenes"):
        raise ValueError("no scenes")


def _get(url: str, path: Path) -> Path:
    """``url`` into ``path`` once (a .part file until complete)."""
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + ".part")
        with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=120) as r, open(part, "wb") as f:
            shutil.copyfileobj(r, f)
        part.replace(path)
    return path


def _polyhaven(key: str, root: Path) -> str:
    """A Poly Haven model's 1k glTF with its buffers and textures; -> the .gltf path."""
    folder = root / "polyhaven" / key
    done = folder / f"{key}.gltf"
    if not done.is_file():
        req = urllib.request.Request(f"https://api.polyhaven.com/files/{key}", headers=_UA)
        files = json.load(urllib.request.urlopen(req, timeout=60))["gltf"]["1k"]["gltf"]
        for rel, item in files.get("include", {}).items():
            _get(item["url"], folder / rel)
        _get(files["url"], done)  # last: its presence means the model is complete
    return str(done)


def _ambientcg(key: str, root: Path) -> str:
    """An ambientCG material's 1k JPG maps, unzipped; -> the folder."""
    folder = root / "ambientcg" / key
    if not any(folder.glob("*_Color.jpg")):
        z = _get(f"https://ambientcg.com/get?file={key}_1K-JPG.zip", root / "ambientcg" / f"{key}.zip")
        with zipfile.ZipFile(z) as zf:
            zf.extractall(folder)
        z.unlink()
    return str(folder)


def fetch_assets(cache: Path) -> dict:
    """Everything in blender/assets.json, downloaded once into ``cache/story3d_assets`` (8 at a time); -> the local
    paths scene.py reads. A source that fails leaves its entry out: the scene builds without that prop."""
    root = cache / "story3d_assets"
    m = MANIFEST

    def safe(item):
        (kind, key), fetch = item
        try:
            return str(fetch())
        except Exception as exc:  # noqa: BLE001 - one missing prop must not stop the film
            print(f"story3d asset failed: {kind} {key}: {type(exc).__name__}: {exc}", flush=True)
            return None

    jobs = {("mpfb", "addon"): lambda: _get(m["mpfb"], root / "mpfb" / "mpfb.zip")}
    jobs.update({("pack", k): lambda u=u, k=k: _get(u, root / "mpfb" / f"{k}.zip") for k, u in m["mpfb_packs"].items()})
    for take in {c["take"] for c in m["mocap"].values()}:
        url = ("https://raw.githubusercontent.com/una-dinosauria/cmu-mocap/master/data/"
               f"{take.split('_')[0].zfill(3)}/{take}.bvh")
        jobs[("bvh", take)] = lambda u=url, t=take: _get(u, root / "bvh" / f"{t}.bvh")
    jobs.update({("ph", k): lambda k=k: _polyhaven(k, root) for k in m["polyhaven"]})
    jobs.update({("acg", k): lambda k=k: _ambientcg(k, root) for k in m["ambientcg"]})
    for name in set(m["hdri"].values()):
        url = f"https://dl.polyhaven.org/file/ph-assets/HDRIs/hdr/2k/{name}_2k.hdr"
        jobs[("hdri", name)] = lambda u=url, n=name: _get(u, root / "hdri" / f"{n}_2k.hdr")
    with ThreadPoolExecutor(8) as pool:
        got = dict(zip(jobs, pool.map(safe, jobs.items())))
    bvh = {k[1]: v for k, v in got.items() if k[0] == "bvh" and v}
    return {"mpfb": got[("mpfb", "addon")], "mpfb_packs": [v for k, v in got.items() if k[0] == "pack" and v],
            "mocap": {a: {**c, "bvh": bvh[c["take"]]} for a, c in m["mocap"].items() if c["take"] in bvh},
            "polyhaven": {k[1]: v for k, v in got.items() if k[0] == "ph" and v},
            "ambientcg": {k[1]: v for k, v in got.items() if k[0] == "acg" and v},
            "hdri": {p: got[("hdri", n)] for p, n in m["hdri"].items() if got.get(("hdri", n))}}


def people_cache(cache: Path) -> Path:
    """Where built people are kept: keyed by the builder and the clips, so a change to either builds them again."""
    key = hashlib.sha1((ROOT / "blender" / "people.py").read_bytes() + json.dumps(MANIFEST["mocap"]).encode())
    return cache / "story3d_people" / key.hexdigest()[:10]


def render(film: dict, out: Path, cache: Path, *, samples: int = 16, internal: tuple[int, int] = (720, 1280),
           budget: float = 4.0) -> dict:
    """Blender (Cycles) draws the film's frames at ``internal`` size, ffmpeg upscales them to 1080x1920 (Lanczos, a
    light sharpen) into ``out``. -> Blender's render report plus the wall seconds."""
    frames = cache / "frames3d" / out.stem  # not under Remotion's public dir, which its bundler copies whole
    shutil.rmtree(frames, ignore_errors=True)  # a failed earlier render's frames would fill gaps in this one
    job = {**film, "samples": samples, "size": list(internal), "budget_sec_per_frame": budget,
           "frames": str(frames), "model_dirs": [str(d) for d in MODEL_DIRS], "assets": fetch_assets(cache),
           "people_cache": str(people_cache(cache))}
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


def cues(film: dict, reveal: float | None) -> list:
    """Sound for the picture: a whoosh into every whip and beat change, a hit when someone falls, the riser and
    impact on the reveal."""
    from app.clipper import sfx

    fps, out = film["fps"], []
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
