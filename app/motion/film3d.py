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
import re
import shutil
import subprocess
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.winproc import background_subprocess_kwargs

from . import critic

ROOT = Path(__file__).resolve().parent
MODEL_DIRS = [ROOT / "remotion" / "models"]  # the committed CC0 glTF animals, vehicles and props
MANIFEST = json.loads((ROOT / "blender" / "assets.json").read_text(encoding="utf-8"))
PLACES = ("ocean", "street", "room", "bedroom", "office", "hospital", "kitchen", "park", "prehistoric", "cabin", "sky",
          "snow")
ACTIONS = ("idle", "walk", "run", "swim", "talk", "wave", "gesture", "shock", "fall", "pickup", "sit", "lie", "yawn",
           "drink", "type", "cry")
SPEED = {"walk": 1.3, "run": 3.6, "swim": 0.7}  # metres a second for a 1.7 m person; scaled by the actor's size
FALL_SPEED = 14.0  # metres a second down through the sky place, the camera falling along
FPS = 24  # rendered frame rate: 20% fewer frames than the 30 fps composition, which plays it as is
# A cut is a story beat (docs/saas/motion-reference.md): no shot shorter than this, a little shorter at the twist.
MIN_SHOT, MIN_SHOT_REVEAL, MAX_SHOT = 1.6, 1.0, 5.0
SETUP = "setup"  # the shot subject that frames the setup on the table (the "setup" story style), not a cast member
_UA = {"User-Agent": "doomscroller-story3d/1.0"}


def _norm(word: str) -> str:
    return re.sub(r"[^a-z0-9]", "", word.lower())


def _cut_times(scene: dict, s: float, e: float, words: list[dict]) -> list[tuple[float, dict]]:
    """(start time, shot) for the shots that keep: each after the first starts on its ``cut_on`` word as spoken,
    at least MIN_SHOT after the previous cut and before the line ends; a shot whose word is never said, or which
    would be too short, is dropped (its line stays on the previous shot)."""
    least = MIN_SHOT_REVEAL if scene["kind"] == "reveal" else MIN_SHOT
    said = [w for w in words if s - 0.05 <= w["start"] < e]
    out = [(s, scene["shots"][0])]
    for shot in scene["shots"][1:]:
        key = _norm(shot.get("cut_on", "").split()[0]) if shot.get("cut_on") else ""
        at = next((w["start"] for w in said if key and _norm(w["text"]) == key and w["start"] >= out[-1][0] + least),
                  None)
        if at is not None and e - at >= least:
            out.append((at, shot))
    split = []
    for k, (at, shot) in enumerate(out):  # a hold past MAX_SHOT gets a match cut: same subject, one size closer
        end = out[k + 1][0] if k + 1 < len(out) else e
        split.append((at, shot))
        if end - at > MAX_SHOT:
            mid = min((w["start"] for w in said if at + least <= w["start"] <= end - least),
                      key=lambda t: abs(t - (at + end) / 2), default=None)
            if mid is not None:
                closer = {"wide": "medium", "medium": "close", "close": "medium", "ecu": "close"}[shot["size"]]
                split.append((mid, {**shot, "size": closer, "camera": "push_in" if closer != "medium" else "orbit"}))
    return split


def _layout(who: str, k: int, lead: str, cast: dict, first: str, seconds: float, place: str) -> dict:
    """Where an actor stands and goes in a beat: the lead at the origin (a walker or runner along +x at its speed,
    everyone down through the sky), the others beside the lead facing it, a big animal behind."""
    c = cast[who]
    if who == lead:
        at, face = [0.0, 0.0, 0.0], 0.0
    elif c["dim"] == "l":
        at, face = [-c["size"] * 0.3, c["size"] * 0.45 + 2.0, 0.0], 0.0
    else:
        at = [1.1 * (k + 1) * (1 if k % 2 == 0 else -1), 1.0, 0.0]
        face = math.degrees(math.atan2(-at[1], -at[0]))
    size = c["size"] if c["dim"] == "h" else c["size"] * 0.35
    step = SPEED.get(first, 0) * max(size / 1.7, 0.5) * seconds
    to = [at[0] + math.cos(math.radians(face)) * step, at[1] + math.sin(math.radians(face)) * step, at[2]]
    if place == "sky":
        to[2] -= FALL_SPEED * seconds
    return {"who": who, "cast": who, "from": at, "to": to, "face": face, "stop": 1.0, "count": 1}


def plan(script: dict, spans: list, words: list[dict], fps: int, *, duration: float) -> dict:
    """The film for scene.py from the script's shot plan (story.py): per line a beat in its place, its actors with
    the clip, expression and props each shot gives them (an action change on a cut is an action cut), and its shots
    with their camera moves, each starting on the word that motivates it. No filler: a cut only where the plan has
    one. -> {"fps", "cast", "beats", "words"} with frames."""
    cast = script["cast"]
    beats, seen, built = [], set(), set()
    for i, (scene, (s, _, e)) in enumerate(zip(script["scenes"], spans)):
        e = duration if i == len(spans) - 1 else e
        cuts = _cut_times(scene, s, e, words)
        order = list(dict.fromkeys(w for _, sh in cuts for w in (sh["subject"], *(o["who"] for o in sh["others"]))
                                   if w != SETUP))
        lead = next((sh["subject"] for _, sh in cuts if sh["subject"] != SETUP), order[0] if order else "")
        setup = []  # the setup on the table: [item, when it appears (share of the beat)]; new items of a build appear
        for at, sh in cuts:  # one by one, 0.7 s apart, from the start of the shot that builds them
            if sh["subject"] != SETUP:
                continue
            new = [p for p in sh.get("props", []) if p not in {x for x, _ in setup}]
            for n, p in enumerate(new):
                when = (max(at - s, 0.4) + 0.7 * n) / (e - s) if sh.get("build") and p not in built else 0.0
                setup.append([p, round(min(when, 0.9), 4)])
                built.add(p)
        if not setup and beats and beats[-1]["place"] == scene["place"]:  # a built setup stays on its table
            setup = [[p, 0.0] for p, _ in beats[-1]["setup"]]
        actors = []
        for k, who in enumerate(order):
            clips, faces, props = [], [], []
            for at, sh in cuts:
                mine = sh if sh["subject"] == who else next((o for o in sh["others"] if o["who"] == who), None)
                if mine is None:
                    continue
                frac = 0.0 if not clips else (at - s) / (e - s)
                if not clips or clips[-1][0] != mine["action"]:
                    clips.append([mine["action"], frac])
                if not faces or faces[-1][0] != mine["expression"]:
                    faces.append([mine["expression"], frac])
                props += [p for p in sh.get("props", []) if sh["subject"] == who and p not in props]
            stance = lambda a: a if a in ("sit", "lie") else "stand"  # noqa: E731
            # A body keeps the stance it opens the beat with: sitting or lying is set up on a seat or bed at the start.
            clips = [c for c in clips if stance(c[0]) == stance(clips[0][0])]
            actor = _layout(who, order.index(who) - 1, lead, cast, clips[0][0], e - s, scene["place"])
            actors.append({**actor, "clips": clips, "expressions": faces, "props": props})
        big = next((a["who"] for a in actors if cast[a["who"]]["dim"] == "l" and a["who"] != lead), "")
        shots = []
        for k, (at, sh) in enumerate(cuts):
            end = cuts[k + 1][0] if k + 1 < len(cuts) else e
            move = sh["camera"] if sh["camera"] != "reveal" or big else "pull_out"
            shot = {"start": round(at * fps), "end": round(end * fps), "size": sh["size"], "move": move,
                    "focus": "@setup" if sh["subject"] == SETUP else sh["subject"],
                    "behind": big if move == "reveal" else "",
                    "azimuth": {"wide": 50, "ecu": 10}.get(sh["size"], 28) * (1 if (i + k) % 2 == 0 else -1),
                    "angle": "low" if scene["kind"] in ("hook", "reveal") and k == 0 else "eye",
                    "shows": sh.get("shows", "")}
            doing = critic.doing(shot, {"actors": actors, "start": round(s * fps), "end": round(e * fps), "setup": setup})[0]
            for step in range(4):  # never the same set, framing and action twice: change the size, side, angle
                sign = (scene["place"], shot["focus"], doing, shot["size"], shot["angle"], shot["azimuth"] > 0)
                if sign not in seen:
                    break
                shot["size"] = {"wide": "medium", "medium": "close", "close": "wide", "ecu": "medium"}[shot["size"]]
                shot["azimuth"] = -shot["azimuth"] if step % 2 == 0 else shot["azimuth"]
                shot["angle"] = ("high", "low", "eye", "high")[step]
            seen.add(sign)
            shots.append(shot)
        beats.append({"place": scene["place"], "start": round(s * fps), "end": round(e * fps), "actors": actors,
                      "shots": shots, "kind": scene["kind"], "say": scene["say"], "setup": setup})
    return {"fps": fps, "cast": cast, "beats": beats,
            "words": [{"text": w["text"], "start": w["start"], "end": w["end"]} for w in words]}


def check(script: dict) -> None:
    """A story3d script's shape before it renders; raises ValueError naming the first problem."""
    cast = script.get("cast") or {}
    for who, c in cast.items():
        if c.get("dim") not in ("h", "l") or not c.get("model") or not c.get("size"):
            raise ValueError(f"cast {who}: needs model, size and dim h|l")
    if not script.get("scenes"):
        raise ValueError("no scenes")
    for i, s in enumerate(script["scenes"]):
        if s.get("place") not in PLACES or not s.get("say") or not s.get("shots"):
            raise ValueError(f"scene {i}: needs say, a place in {PLACES} and shots")
        for sh in s["shots"]:
            people = [sh.get("subject"), *(o.get("who") for o in sh.get("others", []))]
            if any(p not in cast and p != SETUP for p in people) or sh.get("action") not in ACTIONS:
                raise ValueError(f"scene {i}: a shot names someone not cast or an unknown action")
            unknown = set(sh.get("props", [])) - set(MANIFEST["props"])
            if unknown:
                raise ValueError(f"scene {i}: no asset for props {sorted(unknown)}")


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
            "hdri": {p: got[("hdri", n)] for p, n in m["hdri"].items() if got.get(("hdri", n))},
            "props": {k: v for k, v in m["props"].items() if not k.startswith("_")}}


def people_cache(cache: Path) -> Path:
    """Where built people are kept: keyed by the builder and the clips, so a change to either builds them again."""
    key = hashlib.sha1((ROOT / "blender" / "people.py").read_bytes() + json.dumps(MANIFEST["mocap"]).encode())
    return cache / "story3d_people" / key.hexdigest()[:10]


def render(film: dict, out: Path, cache: Path, *, samples: int = 16, internal: tuple[int, int] = (720, 1280),
           budget: float = 4.0, rounds: int = 1, strips: Path | None = None, most: int = 6) -> dict:
    """Blender (Cycles) draws the film's frames at ``internal`` size; the critic (app/motion/critic.py) judges every
    shot and up to ``rounds`` times Blender re-renders only the failing ones (the ``most`` worst) with its changes;
    ffmpeg upscales the
    frames to 1080x1920 (Lanczos, a light sharpen) into ``out``; ``strips`` gets every shot's last judged frames.
    -> Blender's render report (its critic entries and footsteps) plus the wall seconds and the critic's log."""
    frames = cache / "frames3d" / out.stem  # not under Remotion's public dir, which its bundler copies whole
    shutil.rmtree(frames, ignore_errors=True)  # a failed earlier render's frames would fill gaps in this one
    job = {**film, "samples": samples, "size": list(internal), "budget_sec_per_frame": budget,
           "frames": str(frames), "model_dirs": [str(d) for d in MODEL_DIRS], "assets": fetch_assets(cache),
           "people_cache": str(people_cache(cache))}
    job_path = out.parent / "film3d.json"
    t = time.time()
    report = _blender(job, job_path)
    log = {"repeats": critic.repeats(film), "shots": {}}
    todo = [(e["beat"], e["shot"]) for e in report["critic"]]
    changes: dict = {}
    for round_ in range(rounds + 1):  # judge, then re-render only the failing shots with the critic's changes
        entries = {(e["beat"], e["shot"]): e for e in report["critic"]}
        fixes: dict = {}
        wanted: list = []
        for b, k in todo:
            e, beat = entries[(b, k)], film["beats"][b]
            shot = {**beat["shots"][k], "size": e["size"], "azimuth": e.get("azimuth")}
            seen = critic.look(shot, beat, beat.get("say", ""),
                               critic.strip(frames, e["start"], e["end"], frames / f"strip_{b}_{k}.jpg"))
            problems, change = critic.judge(e, seen)
            log["shots"].setdefault(f"{b}:{k}", []).append({"problems": problems, "change": change, "vision": seen,
                                                           "framing": e["framing"], "exposure": e["exposure"]})
            if problems and change and round_ < rounds:
                wanted.append((int(seen.get("score") or 10), b, k, change))
        for _, b, k, change in sorted(wanted)[:most]:  # the worst shots first: a round re-renders at most `most`
            changes[(b, k)] = {**changes.get((b, k), {}), **change}
            fixes.setdefault(str(b), {})[str(k)] = changes[(b, k)]
        if not fixes:
            break
        again = _blender({**job, "only": fixes, "report": f"render_fix{round_}.json"}, job_path)
        redone = {(e["beat"], e["shot"]) for e in again["critic"]}
        spans = [(e["start"] / film["fps"], (e["end"] + 1) / film["fps"]) for e in again["critic"]]
        report["critic"] = [e for e in report["critic"] if (e["beat"], e["shot"]) not in redone] + again["critic"]
        report["steps"] = [s for s in report["steps"] if not any(a <= s[0] < z for a, z in spans)] + again["steps"]
        todo = sorted(redone)
    last = {key: rounds_[-1] for key, rounds_ in log["shots"].items()}
    log["failing"] = {key: r["problems"] for key, r in last.items() if r["problems"]}
    log["passed"] = not log["failing"] and not log["repeats"]
    log["rerendered"] = {f"{b}:{k}": c for (b, k), c in changes.items()}
    blend = time.time() - t
    total = film["beats"][-1]["end"]
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-framerate", str(film["fps"]), "-start_number", "0", "-i",
                    str(frames / "%05d.png"), "-frames:v", str(total), "-vf",
                    "scale=1080:1920:flags=lanczos,unsharp=5:5:0.6,format=yuv420p", "-c:v", "libx264", "-crf", "16",
                    "-preset", "veryfast", str(out)], check=True, stdin=subprocess.DEVNULL,
                   **background_subprocess_kwargs(low_priority=True))
    shots = sorted(frames.glob("strip_*.jpg"), key=lambda p: [int(x) for x in p.stem.split("_")[1:]])
    if strips and shots:  # what the critic saw, one shot a row, for the people who review the critic
        listing = frames / "strips.txt"
        listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in shots), encoding="utf-8")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-vf",
                        f"scale=540:320,tile=2x{(len(shots) + 1) // 2}", "-frames:v", "1", "-q:v", "4", str(strips)],
                       check=True, stdin=subprocess.DEVNULL, **background_subprocess_kwargs(low_priority=True))
    shutil.rmtree(frames, ignore_errors=True)
    return {**report, "blender_seconds": round(blend, 1), "frames": total,
            "critic_log": log}


def _blender(job: dict, job_path: Path) -> dict:
    """One Blender run on ``job`` (all beats, or the critic's ``only`` shots); -> its render report."""
    job_path.write_text(json.dumps(job, indent=1), encoding="utf-8")
    subprocess.run([os.environ.get("BLENDER_BIN", "blender"), "-b", "--factory-startup", "-noaudio", "-P",
                    str(ROOT / "blender" / "scene.py"), "--", str(job_path)], check=True, stdin=subprocess.DEVNULL,
                   **background_subprocess_kwargs(low_priority=True))
    return json.loads((Path(job["frames"]) / job.get("report", "render.json")).read_text(encoding="utf-8"))


def cues(reveal: float | None) -> list:
    """The synthesised accents: a riser into the twist and a hit on it. Everything the picture itself sounds like
    (ambience, footsteps, falls, whooshes into a new place, what the narrator names) is audio.foley's."""
    from app.clipper import sfx

    if reveal is None:
        return []
    return [sfx.Cue(max(0.0, reveal - sfx.RISER_SEC), sfx.RISER), sfx.Cue(reveal, sfx.IMPACT)]