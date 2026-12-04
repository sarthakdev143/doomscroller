"""The "story" template's picture (docs/saas/motion-ai.md): few generated pictures, a lot of motion in code.

    pictures    what to draw: one action sheet per character (app/motion/puppet.py cuts it into four puppets), one
                empty plate per place, and the scenes' inserts (close-ups, drawn with the character's sheet as their
                reference). All from one provider while it answers (app/motion/images.py)
    plan_cuts   a cut every ~1.1 s laid over the voice (the reference's 0.8-1.5 s), each on the music's nearest beat,
                else a word start; each scene cycles medium / close / wide framings on its character, with its insert
                second, and opens with a whip
    render      per frame: the scene's plate with its puppet animated on it (walk cycle, swim, gesture, shock, fall,
                float, breathing idle), then a depth-weighted camera move and the cut's framing, which follows the
                puppet; whip pans with motion blur and a short dissolve, a light leak into the reveal, grade,
                vignette, grain; piped to x264

The captions go on top in Remotion (the "story" composition), like every other template.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from pathlib import Path
from typing import Optional

import numpy as np

from app.clipper import sfx
from app.winproc import background_subprocess_kwargs

from . import images, puppet

W, H = images.W, images.H
SHOT, MIN_SHOT = 1.1, 0.7  # seconds: the cut rhythm aimed for (reference: 0.8-1.5 s), and the shortest cut
STYLE = ("semi-realistic 3D animated film still, Unreal Engine 5 cinematic render, soft global illumination, natural "
         "bright colours, sharp detail, shallow depth of field")
NO_TEXT = "fully clothed, family-friendly, no text, no letters, no words, no captions, no watermark"
WHIP = 4  # frames each side of a scene change
DEPTH_MODEL = "depth-anything/Depth-Anything-V2-Small-hf"  # Apache-2.0 (the Base and Large models are not)
FRAMING = {"wide": 1.12, "medium": 1.55, "close": 2.3}


def _seed(text: str) -> int:
    return int(hashlib.sha1(text.encode("utf-8")).hexdigest()[:8], 16) % 2_000_000_000


def _mention(cid: str) -> "re.Pattern":
    return re.compile(r"\[?\b" + re.escape(cid.replace("_", " ")) + r"\b\]?", re.IGNORECASE)


def with_looks(text: str, characters: list[dict]) -> tuple[str, Optional[str]]:
    """``text`` with each character's first mention replaced by its look (never the id word: an astronaut called
    "diver" was drawn underwater). -> (text, the first character named)."""
    first = None
    for c in characters:
        if _mention(c["id"]).search(text):
            first = first or c["id"]
            seen = []
            short = " ".join(c["look"].split()[:5]).rstrip(",. ")
            text = _mention(c["id"]).sub(lambda m: short if seen.append(1) or len(seen) > 1 else c["look"].rstrip(". "),
                                         text)
    return text, first


def pictures(script: dict) -> list[dict]:
    """Every picture the film needs, sheets and plates first (inserts use them as references): {"key", "kind",
    "prompt", "size", "seed", "ref" ([sheet key, plate key] for an insert that shows a character, else None),
    "wanted" (for the review)}."""
    cast = script.get("characters") or []
    jobs = [{"key": f"char_{c['id']}.png", "kind": "sheet", "prompt": puppet.sheet_prompt(c["look"]),
             "size": images.SHEET, "seed": _seed(c["id"]), "ref": None, "wanted": f"4 poses of {c['look']}"}
            for c in cast if any(s["who"] == c["id"] for s in script["scenes"])]
    for p in script["places"]:
        jobs.append({"key": f"place_{p['id']}.jpg", "kind": "place", "seed": _seed(p["id"]), "ref": None,
                     "prompt": f"{p['prompt']}. Empty scene, no people, no animals. {STYLE}, {NO_TEXT}",
                     "size": images.FRAME, "wanted": f"an empty place: {p['prompt']}"})
    place = {p["id"]: p["prompt"] for p in script["places"]}
    for i, s in enumerate(script["scenes"]):
        if s["insert"]:
            text, who = with_looks(s["insert"], cast)
            jobs.append({"key": f"ins_{i:02d}.jpg", "kind": "insert", "seed": _seed(f"{script.get('title')}{i}"),
                         "prompt": f"Close-up. {text}. Setting: {place[s['place']]}. {STYLE}, {NO_TEXT}",
                         "size": images.FRAME, "wanted": text,
                         "ref": [f"char_{who}.png", f"place_{s['place']}.jpg"] if who else None})
    return jobs


def reference(job: dict, out_dir: Path) -> Optional[bytes]:
    """An insert's reference picture: the character's resting puppet standing in the scene's plate (the sheet alone
    made the model copy its grey studio background). None when there is none."""
    if not job["ref"] or not all((out_dir / k).is_file() for k in job["ref"]):
        return None
    import cv2

    sheet_key, plate_key = job["ref"]
    cells = [c for c in puppet.cut_cells(out_dir / sheet_key) if c is not None]
    plate = cv2.imread(str(out_dir / plate_key), cv2.IMREAD_COLOR)
    if not cells:
        return None
    frame, _, _ = puppet.composite(plate, np.zeros(plate.shape[:2], np.float32), cells[0],
                                   puppet.Pose(puppet.REST, W / 2, H * 0.84, H * 0.5))
    return cv2.imencode(".png", frame)[1].tobytes()


def draw(jobs: list[dict], out_dir: Path, on_picture=None) -> list[str]:
    """Each job's picture into ``out_dir`` (kept if already there), from the provider that answered first while it
    answers. An action sheet with no figure that cuts cleanly is drawn again once. -> provider per job. Raises
    RuntimeError when a picture gets nothing usable from any provider."""
    out_dir.mkdir(parents=True, exist_ok=True)
    order = images.available()
    if not order:
        raise RuntimeError("no image provider is configured")
    used = []
    dropped = _dropped(out_dir)
    for k, job in enumerate(jobs):
        path = out_dir / job["key"]
        got = "cached"
        if job["key"] in dropped:  # the review dropped this insert in an earlier run of the same script
            used.append("dropped")
            continue
        for attempt in range(2 if job["kind"] == "sheet" else 1):
            if path.is_file():
                break
            ref = reference(job, out_dir)
            got = images.generate(job["prompt"], job["seed"] + attempt * 104729, path, order, size=job["size"], ref=ref)
            if not got:
                raise RuntimeError(f"no usable picture for {job['key']}")
            order = [got, *[p for p in order if p != got]]
            if job["kind"] == "sheet" and not any(c is not None for c in puppet.cut_cells(path)):
                path.unlink()  # nothing cuts out cleanly: one more drawing
        if not path.is_file():
            raise RuntimeError(f"no action sheet that cuts cleanly for {job['key']}")
        used.append(got)
        if on_picture:
            on_picture(k + 1, len(jobs))
    return used


def _snap(t: float, starts: list[float], reach: float = 0.3) -> float:
    near = min(starts, key=lambda s: abs(s - t), default=t)
    return near if abs(near - t) <= reach else t


def beats(track: Optional[Path], offset: float, duration: float) -> list[float]:
    """The music bed's beats in video time (librosa's beat tracker on the stretch the mix plays); [] without a track
    or without librosa."""
    if not track:
        return []
    try:
        import librosa
    except ImportError:
        return []
    y, sr = librosa.load(str(track), sr=22050, offset=offset, duration=duration + 1)
    _, frames = librosa.beat.beat_track(y=y, sr=sr)
    return [round(float(t), 3) for t in librosa.frames_to_time(frames, sr=sr) if t <= duration]


def plan_cuts(script: dict, spans: list[tuple[float, float, float]], word_starts: list[float],
              beat_times: list[float] = ()) -> list[dict]:
    """The cuts: {"start", "end", "scene", "frame" (wide | medium | close | insert), "camera", "punch" (tighter than
    the cut before: it snaps in), "whip"}. Each scene gets round(length / SHOT) cuts (none shorter than MIN_SHOT),
    each moved onto the music's nearest beat (0.2 s), else the nearest word start (0.3 s)."""
    cuts = []
    for i, ((start, _, end), scene) in enumerate(zip(spans, script["scenes"])):
        length = end - start
        n = max(1, min(round(length / SHOT), int(length / MIN_SHOT)))
        inner = [start + length * j / n for j in range(1, n)]
        bounds = [start] + [b if (b := _snap(t, beat_times, 0.2)) != t else _snap(t, word_starts) for t in inner] + [end]
        cycle = ["medium", "close", "wide"] if scene["who"] else ["wide", "medium"]
        cycle = cycle[i % len(cycle):] + cycle[:i % len(cycle)]
        if scene["insert"]:
            cycle.insert(1, "insert")
        for j in range(n):
            if bounds[j + 1] - bounds[j] < 0.4:  # a snap that squeezed a cut to nothing
                continue
            frame = cycle[j % len(cycle)]
            before = cuts[-1]["frame"] if cuts and cuts[-1]["scene"] == i else None
            cuts.append({"start": round(bounds[j], 3), "end": round(bounds[j + 1], 3), "scene": i, "frame": frame,
                         "camera": scene["camera"] if j == 0 else ("shake" if frame == "close" else "push_in"),
                         "punch": bool(before) and FRAMING.get(frame, 0) > FRAMING.get(before, 9), "whip": j == 0 and i > 0})
    for a, b in zip(cuts, cuts[1:]):  # no gaps from skipped cuts
        a["end"] = b["start"]
    return cuts


_STEP = {"walk": 0.26, "run": 0.16}


def cues(cuts: list[dict], script: dict, spans: list, reveal: Optional[float]) -> list[sfx.Cue]:
    """Sound on the picture (the reference runs ~1 picture-driven event a second over its voice): a whoosh into every
    whip, a pop on each cut, an impact on each punch-in, footsteps on every stride, a whoosh per swim stroke, the
    fall's whoosh and landing, a gesture's pop, a shock's hit, a riser into the reveal."""
    out = []
    for c in cuts[1:]:
        out.append(sfx.Cue(max(0.0, c["start"] - 0.12), sfx.WHOOSH) if c["whip"] else
                   sfx.Cue(c["start"], sfx.IMPACT) if c["punch"] else sfx.Cue(c["start"], sfx.POP))
    for (start, _, end), scene in zip(spans, script["scenes"]):
        act = scene["action"] if scene["who"] else ""
        if act in _STEP:
            out += [sfx.Cue(t, sfx.TICK) for t in np.arange(start + _STEP[act], end, _STEP[act])]
        elif act == "swim":
            out += [sfx.Cue(t, sfx.WHOOSH) for t in np.arange(start + 0.2, end, 0.9)]
        elif act == "fall":
            out += [sfx.Cue(start, sfx.WHOOSH), sfx.Cue(max(start, end - 0.15), sfx.IMPACT)]
        elif act == "gesture":
            out.append(sfx.Cue(start + 0.05, sfx.POP))
        elif act == "shock":
            out.append(sfx.Cue(start + 0.02, sfx.IMPACT))
    if reveal is not None and reveal > sfx.RISER_SEC:
        out += [sfx.Cue(reveal - sfx.RISER_SEC, sfx.RISER), sfx.Cue(reveal, sfx.IMPACT)]
    return sorted(out, key=lambda c: c.at)


def depth_maps(paths: list[Path]) -> list[np.ndarray]:
    """Relative depth per picture at the video's size, 0 far .. 1 near, smoothed so moves don't tear edges."""
    import cv2
    from PIL import Image
    from transformers import pipeline

    estimate = pipeline("depth-estimation", model=DEPTH_MODEL, device="cpu")
    out = []
    for p in paths:
        d = np.asarray(estimate(Image.open(p).convert("RGB"))["predicted_depth"].squeeze(), dtype=np.float32)
        lo, hi = np.percentile(d, 2), np.percentile(d, 98)
        d = np.clip((d - lo) / max(hi - lo, 1e-6), 0, 1)
        d = cv2.resize(d, (W, H), interpolation=cv2.INTER_CUBIC)
        out.append(cv2.GaussianBlur(d, (0, 0), 9))
    return out


def _ease(u: float) -> float:
    return u * u * (3 - 2 * u)


def _shake(t: float, seed: int, amp: float) -> tuple[float, float]:
    """Handheld drift: three incommensurate sines per axis."""
    r = np.random.default_rng(seed)
    ph = r.uniform(0, 2 * math.pi, 6)
    x = math.sin(t * 2.1 + ph[0]) + .5 * math.sin(t * 5.3 + ph[1]) + .25 * math.sin(t * 11.7 + ph[2])
    y = math.sin(t * 1.7 + ph[3]) + .5 * math.sin(t * 4.9 + ph[4]) + .25 * math.sin(t * 12.9 + ph[5])
    return amp * x / 1.75, amp * y / 1.75


def focus(depth: np.ndarray) -> tuple[float, float]:
    """Where a framing aims without a character: the centroid of the nearest fifth of the picture."""
    near = depth >= np.percentile(depth, 80)
    ys, xs = np.nonzero(near[::8, ::8])
    if not len(xs):
        return W / 2, H / 2
    return float(np.clip(xs.mean() * 8, W * .3, W * .7)), float(np.clip(ys.mean() * 8, H * .3, H * .7))


_GX, _GY = np.meshgrid(np.arange(W, dtype=np.float32), np.arange(H, dtype=np.float32))


def warp_maps(depth: np.ndarray, camera: str, u: float, t: float, seed: int, center: Optional[tuple] = None,
              zoom: float = 1.12) -> tuple[np.ndarray, np.ndarray]:
    """Source coordinates for each output pixel at progress ``u`` (0..1) of a cut, framed at ``zoom`` on ``center``.
    The window always stays inside the picture, so no edge is ever shown."""
    e = _ease(u)
    cx, cy = center or (W / 2, H / 2)
    near = depth - 0.5
    tx = ty = 0.0
    k = 0.0  # depth-dependent extra scale
    if camera == "push_in":
        zoom *= 1 + 0.10 * e
        k = 0.05 * e
    elif camera == "pull_out":
        zoom *= 1.10 - 0.10 * e
        k = 0.05 * (1 - e)
    elif camera in ("pan_left", "pan_right"):
        tx = (1 if camera == "pan_left" else -1) * (e - .5) * 60
    elif camera in ("tilt_up", "tilt_down"):
        ty = (1 if camera == "tilt_up" else -1) * (e - .5) * 110
    elif camera == "orbit":
        tx = (e - .5) * 60
        zoom *= 1 + 0.04 * e
    else:  # shake: handheld with a slow creep in
        zoom *= 1 + 0.05 * e
    mx_, my_ = W / (2 * zoom) + 40, H / (2 * zoom) + 60  # room for the parallax and the shake
    cx, cy = min(max(cx, mx_), W - mx_), min(max(cy, my_), H - my_)
    sx, sy = _shake(t, seed, 7.0 if camera == "shake" or zoom > 2 else 2.5)
    scale = zoom * (1 + k * near)
    # Near pixels travel further than far ones on a pan or tilt (parallax); an orbit moves them in opposite directions.
    par_x = tx * (0.35 + 1.3 * depth) if camera != "orbit" else tx * near * 2.6
    par_y = ty * (0.35 + 1.3 * depth)
    return cx + (_GX - W / 2) / scale - par_x / zoom + sx, cy + (_GY - H / 2) / scale - par_y / zoom + sy


class Look:
    """Grade, vignette and film grain, prepared once."""

    def __init__(self, seed: int = 7):
        r = np.random.default_rng(seed)
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        d = np.sqrt(((xx - W / 2) / (W * .62)) ** 2 + ((yy - H / 2) / (H * .62)) ** 2)
        self.vignette = np.clip(1.06 - 0.32 * d ** 2.2, 0.62, 1.0)[..., None].astype(np.float32)
        self.grain = [r.normal(0, 4.2, (H // 2, W // 2)).astype(np.float32) for _ in range(6)]
        s = 1 / (1 + np.exp(-(np.linspace(0, 1, 256) - .5) * 6.5))  # a gentle S-curve, 28% of the way to a sigmoid
        s = (s - s[0]) / (s[-1] - s[0])
        self.lut = np.clip(255 * (0.72 * np.linspace(0, 1, 256) + 0.28 * s), 0, 255).astype(np.uint8)
        self._xx, self._yy = xx, yy

    def apply(self, frame: np.ndarray, i: int, leak: float = 0.0, leak_x: float = 0.5) -> np.ndarray:
        import cv2
        f = cv2.LUT(frame, self.lut).astype(np.float32)
        if leak > 0:  # a warm light leak sweeping across: additive, ramped over frames (never a flash)
            g = np.exp(-(((self._xx - leak_x * W) / (W * .45)) ** 2 + ((self._yy - H * .3) / (H * .5)) ** 2))
            f += (leak * g)[..., None] * np.array([40, 120, 255], np.float32) * 0.55  # BGR: orange
        f *= self.vignette
        f += cv2.resize(self.grain[i % len(self.grain)], (W, H), interpolation=cv2.INTER_NEAREST)[..., None]
        return np.clip(f, 0, 255).astype(np.uint8)


def render(script: dict, cuts: list[dict], spans: list, out_dir: Path, duration: float, out: Path, fps: int,
           reveal: Optional[float] = None) -> dict:
    """The picture, silent, at ``out`` (H.264, 1080x1920, ``fps``), from the pictures in ``out_dir``.
    -> {"frames", "cuts"}."""
    import cv2

    places = {p["id"]: out_dir / f"place_{p['id']}.jpg" for p in script["places"]}
    inserts = {i: out_dir / f"ins_{i:02d}.jpg" for i, s in enumerate(script["scenes"])
               if s["insert"] and (out_dir / f"ins_{i:02d}.jpg").is_file()}
    flat = [*places.values(), *inserts.values()]
    depth_of = dict(zip(flat, depth_maps(flat)))
    pic_of = {p: cv2.imread(str(p), cv2.IMREAD_COLOR) for p in flat}
    puppets = {c["id"]: puppet.usable_cells(puppet.cut_cells(out_dir / f"char_{c['id']}.png"))
               for c in script.get("characters") or [] if (out_dir / f"char_{c['id']}.png").is_file()}
    look = Look()
    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}",
                            "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
                            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
                           stdin=subprocess.PIPE, **background_subprocess_kwargs(low_priority=True))
    frames_total = max(1, round(duration * fps))
    starts = [round(c["start"] * fps) for c in cuts]
    prev = None
    try:
        for f in range(frames_total):
            t = f / fps
            ci = max(0, int(np.searchsorted(starts, f, side="right")) - 1)
            c = cuts[ci]
            si = c["scene"]
            scene = script["scenes"][si]
            c0, c1 = starts[ci], (starts[ci + 1] if ci + 1 < len(cuts) else frames_total)
            u = min(1.0, (f - c0) / max(1, c1 - c0 - 1))
            if c["frame"] == "insert" and si in inserts:
                src, depth = pic_of[inserts[si]], depth_of[inserts[si]]
                center, zoom = None, FRAMING["wide"]
            else:
                plate = places[scene["place"]]
                src, depth = pic_of[plate], depth_of[plate]
                aim = focus(depth)
                if scene["who"] in puppets:
                    p = puppet.pose(scene["action"], t - spans[si][0], spans[si][2] - spans[si][0], seed=si)
                    src, depth, (bx, by, hy) = puppet.composite(src, depth, puppets[scene["who"]][p.cell], p)
                    aim = (bx, hy + H * 0.06) if c["frame"] == "close" else (bx, by)
                frame_name = c["frame"] if c["frame"] in FRAMING else "medium"
                center, zoom = (None if frame_name == "wide" else aim), FRAMING[frame_name]
            # A punch-in lands with a short overshoot: the frame snaps in, then settles.
            zoom *= 1.0 + (0.07 * math.exp(-(f - c0) / 2.2) if c["punch"] else 0.0)
            mx, my = warp_maps(depth, c["camera"], u, t, seed=si + 11, center=center, zoom=zoom)
            # Whip: the last WHIP frames of a scene race out sideways, the next scene's first WHIP race in.
            blur = 0
            nxt = cuts[ci + 1] if ci + 1 < len(cuts) else None
            if nxt and nxt["whip"] and c1 - f <= WHIP:
                k = (WHIP - (c1 - f) + 1) / WHIP
                mx = mx + 260 * k * k
                blur = int(20 + 90 * k)
            elif c["whip"] and f - c0 < WHIP:
                k = 1 - (f - c0) / WHIP
                mx = mx - 260 * k * k
                blur = int(20 + 90 * k)
            frame = cv2.remap(src, mx, my, cv2.INTER_LINEAR,
                              borderMode=cv2.BORDER_REPLICATE if blur else cv2.BORDER_REFLECT)
            if blur:
                frame = cv2.filter2D(frame, -1, np.full((1, blur), 1.0 / blur, np.float32))
            leak = 0.55 * (1 - abs(t - reveal) / 0.5) if reveal is not None and abs(t - reveal) < 0.5 else 0.0
            out_frame = look.apply(frame, f, leak, leak_x=0.25 + 0.5 * ((t - reveal + .5) if reveal else 0))
            if c["whip"] and f - c0 < 3 and prev is not None:
                # A three-frame dissolve under the whip: a dark scene whipping into a bright one jumped 54 luma levels
                # and settled back, which the flash gate (rightly) failed.
                out_frame = cv2.addWeighted(prev, 0.75 - 0.25 * (f - c0), out_frame, 0.25 + 0.25 * (f - c0), 0)
            prev = out_frame
            enc.stdin.write(out_frame.tobytes())
    finally:
        enc.stdin.close()
        enc.wait()
    if enc.returncode:
        raise RuntimeError("ffmpeg could not encode the story's frames")
    return {"frames": frames_total, "cuts": len(cuts)}


def sheet(paths: list[Path], out: Path, cols: int = 6) -> None:
    """The pictures as one numbered contact sheet (the review and the docs)."""
    from PIL import Image, ImageDraw

    tiles = []
    for k, p in enumerate(paths):
        img = Image.open(p).convert("RGB")
        img.thumbnail((216, 384))
        tile = Image.new("RGB", (216, 384), (40, 40, 40))
        tile.paste(img, ((216 - img.width) // 2, (384 - img.height) // 2))
        ImageDraw.Draw(tile).text((8, 6), str(k), fill=(255, 255, 0))
        tiles.append(tile)
    rows = max(1, math.ceil(len(tiles) / cols))
    canvas = Image.new("RGB", (cols * 216, rows * 384))
    for k, img in enumerate(tiles):
        canvas.paste(img, ((k % cols) * 216, (k // cols) * 384))
    canvas.save(out, quality=85)


_REVIEW = """You are the strict image reviewer of a 3D-animated short film titled {title!r}. The contact sheet shows
its {n} pictures, numbered 0-{last} in yellow (left to right, top to bottom). What each should show:
{wanted}
List every picture that is unusable: any nudity, underwear, a bare chest, back, belly or legs (even a man's), or gore; the wrong setting (e.g. underwater when it should
be in space); the wrong character (a woman where a man is wanted, a different species); a place that should be empty
but has people or animals in it; garbled or melted anatomy (extra limbs, broken faces, fused hands); visible text or
letters; an unreadable mess or an empty picture. Ignore small flaws.
Reply with JSON only: {{"bad": [{{"picture": 0, "why": "..."}}]}}"""


def _dropped(out_dir: Path) -> set[str]:
    try:
        return set(json.loads((out_dir / "dropped.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return set()


def review(jobs: list[dict], out_dir: Path, title: str) -> list[dict]:
    """One vision call over the contact sheet. A rejected insert is dropped (it is optional, and a redraw of the same
    prompt was rejected again: a "skin bubbling" close-up came back as a bare chest twice); up to 3 rejected sheets or
    plates are drawn once more with a new seed. -> the rejected pictures and what was done. No reviewer answering: no
    change."""
    from app.clipper import ai

    jobs = [j for j in jobs if (out_dir / j["key"]).is_file()]
    paths = [out_dir / j["key"] for j in jobs]
    sheet(paths, out_dir / "review.jpg")
    wanted = "\n".join(f"{k}: {j['wanted'][:200]}" for k, j in enumerate(jobs))
    try:
        reply = ai.ask_json(_REVIEW.format(title=title, n=len(paths), last=len(paths) - 1, wanted=wanted),
                            files=[str(out_dir / "review.jpg")]) or {}
    except ai.AIBusy:
        reply = {}
    bad = [b for b in reply.get("bad") or [] if isinstance(b, dict) and isinstance(b.get("picture"), int)
           and 0 <= b["picture"] < len(paths)][:3]
    order = images.available()
    for b in bad:
        job = jobs[b["picture"]]
        if job["kind"] == "insert":
            paths[b["picture"]].unlink(missing_ok=True)
            b["dropped"] = True
            (out_dir / "dropped.json").write_text(json.dumps(sorted(_dropped(out_dir) | {job["key"]})), encoding="utf-8")
            continue
        fresh = paths[b["picture"]].with_name(f"redraw_{job['key']}")
        ref = reference(job, out_dir)
        if images.generate(job["prompt"], job["seed"] + 7, fresh, order, size=job["size"], ref=ref) and (
                job["kind"] != "sheet" or any(c is not None for c in puppet.cut_cells(fresh))):
            fresh.replace(paths[b["picture"]])
            b["redrawn"] = True
    return bad


def write_plan(out_dir: Path, cuts: list, jobs: list, used: list, redrawn: list, beat_times: list) -> None:
    (out_dir / "shots.json").write_text(json.dumps({"cuts": cuts, "pictures": jobs, "providers": used,
                                                    "redrawn": redrawn, "beats": beat_times}, indent=1,
                                                   ensure_ascii=False), encoding="utf-8")
