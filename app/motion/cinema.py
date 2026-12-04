"""The "story" template's picture (docs/saas/motion-ai.md): a shot list of generated stills turned into a cut-every-1-2-s
film with 2.5D camera moves.

    plan_cuts   the script's shots laid over the voice timeline: a cut every 1-2 s, snapped to word starts, extra cuts
                inside a long line become punch-ins on the shot before
    stills      one generated still per shot (app/motion/images.py), all from the provider that answered first
    depth_maps  Depth Anything V2 Small on the CPU, one relative depth map per still
    render      per frame: a depth-weighted push, pull, pan, tilt, orbit or handheld move (near pixels travel further
                than far ones, which reads as a real camera), a punch-in's snap, whip pans with motion blur between
                scenes, a slow light leak into the reveal, grade, vignette and grain; piped to x264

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

from . import images

W, H = images.W, images.H
SHOT, MIN_SHOT = 1.35, 0.8  # seconds: the cut rhythm aimed for, and the shortest shot
# After the shot in the prompt: SDXL reads 77 tokens, so the shot comes first. No "volumetric light": it drew a glowing
# orb in the middle of most stills.
STYLE = ("3D animated film still, semi-realistic Pixar-like characters, Unreal Engine 5 render, soft global "
         "illumination, natural bright colours, sharp focus on the subject, shallow depth of field, vertical frame")
NO_TEXT = "fully clothed, family-friendly, no text, no letters, no words, no captions, no watermark"
WHIP = 4  # frames each side of a scene change
DEPTH_MODEL = "depth-anything/Depth-Anything-V2-Small-hf"  # Apache-2.0 (the Base and Large models are not)


def prompt_for(shot: dict, characters: list[dict]) -> str:
    """The image prompt: the house style, the shot, every [id] replaced by its fixed look (so it is drawn the same)."""
    text = shot["prompt"]
    for c in characters:
        # The writer names a character as [id] or by name ("Aryan's eye"). Every mention becomes its look, never the id
        # word: an astronaut called "diver" was drawn underwater.
        # The first mention carries the whole look, later ones its first words (prompts stay inside SDXL's 77 tokens).
        look, short = c["look"].rstrip(". "), " ".join(c["look"].split()[:5]).rstrip(",. ")
        seen = []
        text = _mention(c["id"]).sub(lambda m: short if seen.append(1) or len(seen) > 1 else look, text)
    return f"3D animated film still. {text}. {STYLE}, {NO_TEXT}"


def _mention(cid: str) -> "re.Pattern":
    return re.compile(r"\[?\b" + re.escape(cid.replace("_", " ")) + r"\b\]?", re.IGNORECASE)


def seed_for(shot: dict, characters: list[dict], title: str) -> int:
    """One seed per character (the first one the shot names), so its shots share a starting point; else the title's."""
    who = next((c["id"] for c in characters if _mention(c["id"]).search(shot["prompt"])), title)
    return int(hashlib.sha1(who.encode("utf-8")).hexdigest()[:8], 16) % 2_000_000_000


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
              beat_times: list[float] = ()) -> tuple[list, list]:
    """-> (cuts, shots to draw). A cut: {"start", "end", "still": index into the shots, "camera", "punch", "scene",
    "whip"}. Each scene gets round(length / SHOT) cuts (at least one, none shorter than MIN_SHOT), each moved onto the
    music's nearest beat (within 0.2 s), else the nearest word start (0.3 s); its first shots are drawn, and cuts
    beyond its shots punch in on the cut before."""
    cuts, drawn = [], []
    for i, ((start, _, end), scene) in enumerate(zip(spans, script["scenes"])):
        length = end - start
        n = max(1, min(round(length / SHOT), int(length / MIN_SHOT)))
        inner = [start + length * j / n for j in range(1, n)]
        bounds = [start] + [b if (b := _snap(t, beat_times, 0.2)) != t else _snap(t, word_starts) for t in inner] + [end]
        first = len(drawn)
        drawn += [{**s, "key": f"s{i:02d}_{j}"} for j, s in enumerate(scene["shots"][:n])]
        for j in range(n):
            if bounds[j + 1] - bounds[j] < 0.4:  # a snap that squeezed a cut to nothing
                continue
            own = j < len(scene["shots"])
            still = first + j if own else cuts[-1]["still"]
            cuts.append({"start": round(bounds[j], 3), "end": round(bounds[j + 1], 3), "still": still,
                         "camera": scene["shots"][j]["camera"] if own else "shake", "punch": not own,
                         "scene": i, "whip": j == 0 and i > 0})
    for a, b in zip(cuts, cuts[1:]):  # no gaps from skipped cuts
        a["end"] = b["start"]
    return cuts, drawn


def cues(cuts: list[dict], reveal: Optional[float]) -> list[sfx.Cue]:
    """Sound on the picture: a whoosh into every whip, a soft pop on each cut, an impact on each punch-in, a riser into
    the reveal."""
    out = []
    for c in cuts[1:]:
        out.append(sfx.Cue(max(0.0, c["start"] - 0.12), sfx.WHOOSH) if c["whip"] else
                   sfx.Cue(c["start"], sfx.IMPACT, gain=0.5) if c["punch"] else sfx.Cue(c["start"], sfx.POP, gain=0.6))
    if reveal is not None and reveal > sfx.RISER_SEC:
        out += [sfx.Cue(reveal - sfx.RISER_SEC, sfx.RISER), sfx.Cue(reveal, sfx.IMPACT)]
    return out


def stills(shots: list[dict], script: dict, out_dir: Path, on_shot=None) -> tuple[list[Path], list[str]]:
    """One still per shot, in order, from one provider while it answers (the style stays put). -> (paths, provider
    per still). Raises RuntimeError when a shot gets no usable still from any provider."""
    out_dir.mkdir(parents=True, exist_ok=True)
    order = images.available()
    if not order:
        raise RuntimeError("no image provider is configured")
    paths, used = [], []
    for k, shot in enumerate(shots):
        path = out_dir / f"{shot['key']}.jpg"
        if not path.is_file():
            got = images.generate(prompt_for(shot, script.get("characters") or []),
                                  seed_for(shot, script.get("characters") or [], script.get("title", "")), path, order)
            if not got:
                raise RuntimeError(f"no usable still for shot {k}")
            order = [got, *[p for p in order if p != got]]
            used.append(got)
        else:
            used.append("cached")
        paths.append(path)
        if on_shot:
            on_shot(k + 1, len(shots))
    return paths, used


def depth_maps(paths: list[Path]) -> list[np.ndarray]:
    """Relative depth per still at the video's size, 0 far .. 1 near, smoothed so moves don't tear edges."""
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
    """Where a punch-in aims: the centroid of the nearest fifth of the picture (the subject, nearly always)."""
    near = depth >= np.percentile(depth, 80)
    ys, xs = np.nonzero(near[::8, ::8])
    if not len(xs):
        return W / 2, H / 2
    return float(np.clip(xs.mean() * 8, W * .3, W * .7)), float(np.clip(ys.mean() * 8, H * .3, H * .7))


_GX, _GY = np.meshgrid(np.arange(W, dtype=np.float32), np.arange(H, dtype=np.float32))


def warp_maps(depth: np.ndarray, camera: str, u: float, t: float, seed: int, punch: Optional[tuple] = None,
              snap: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """Source coordinates for each output pixel at progress ``u`` (0..1) of a shot. Every move keeps >= 6% headroom so
    no edge is ever shown."""
    e = _ease(u)
    zoom = (1.42 if punch else 1.12) * snap
    cx, cy = punch or (W / 2, H / 2)
    mx_, my_ = W / (2 * zoom) + 24, H / (2 * zoom) + 24  # keep the punched-in window inside the still
    cx, cy = min(max(cx, mx_), W - mx_), min(max(cy, my_), H - my_)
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
    sx, sy = _shake(t, seed, 7.0 if camera == "shake" or punch else 2.5)
    scale = zoom * (1 + k * near)
    # Near pixels travel further than far ones on a pan or tilt (parallax); an orbit moves them in opposite directions.
    par_x = tx * (0.35 + 1.3 * depth) if camera != "orbit" else tx * near * 2.6
    par_y = ty * (0.35 + 1.3 * depth)
    mx = cx + (_GX - W / 2) / scale - par_x / zoom + sx
    my = cy + (_GY - H / 2) / scale - par_y / zoom + sy
    return mx, my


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


def render(cuts: list[dict], paths: list[Path], depths: list[np.ndarray], duration: float, out: Path, fps: int,
           reveal: Optional[float] = None) -> dict:
    """The picture, silent, at ``out`` (H.264, 1080x1920, ``fps``). -> {"frames", "cuts"}."""
    import cv2

    frames_total = max(1, round(duration * fps))
    pics = [cv2.imread(str(p), cv2.IMREAD_COLOR) for p in paths]
    aims = [focus(d) for d in depths]
    look = Look()
    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}",
                            "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
                            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
                           stdin=subprocess.PIPE, **background_subprocess_kwargs(low_priority=True))
    starts = [round(c["start"] * fps) for c in cuts]
    prev = None
    try:
        for f in range(frames_total):
            t = f / fps
            ci = max(0, np.searchsorted(starts, f, side="right") - 1)
            c = cuts[ci]
            c0, c1 = starts[ci], (starts[ci + 1] if ci + 1 < len(cuts) else frames_total)
            u = (f - c0) / max(1, c1 - c0 - 1)
            s = c["still"]
            # A punch-in lands with a short overshoot: the frame snaps in, then settles.
            snap = 1.0 + (0.07 * math.exp(-(f - c0) / 2.2) if c["punch"] else 0.0)
            mx, my = warp_maps(depths[s], c["camera"], min(1.0, u), t, seed=s + 11,
                               punch=aims[s] if c["punch"] else None, snap=snap)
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
            frame = cv2.remap(pics[s], mx, my, cv2.INTER_LINEAR,
                              borderMode=cv2.BORDER_REPLICATE if blur else cv2.BORDER_REFLECT)
            if blur:
                kernel = np.zeros((1, blur), np.float32)
                kernel[0, :] = 1.0 / blur
                frame = cv2.filter2D(frame, -1, kernel)
            leak = 0.0
            if reveal is not None and abs(t - reveal) < 0.5:
                leak = 0.55 * (1 - abs(t - reveal) / 0.5)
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
    """The stills as one numbered contact sheet (the shot review and the docs)."""
    from PIL import Image, ImageDraw

    tiles = []
    for k, p in enumerate(paths):
        img = Image.open(p).convert("RGB").resize((216, 384))
        ImageDraw.Draw(img).text((8, 6), str(k), fill=(255, 255, 0))
        tiles.append(img)
    rows = max(1, math.ceil(len(tiles) / cols))
    canvas = Image.new("RGB", (cols * 216, rows * 384))
    for k, img in enumerate(tiles):
        canvas.paste(img, ((k % cols) * 216, (k // cols) * 384))
    canvas.save(out, quality=85)


_REVIEW = """You are the strict image reviewer of a 3D-animated short film titled {title!r}. The contact sheet shows
its {n} stills, numbered 0-{last} in yellow (left to right, top to bottom). What each should show:
{wanted}
List every still that is unusable: any nudity or gore; the wrong setting (e.g. underwater when it should be in space);
the wrong character (a woman where a man is wanted, a different species); garbled or melted anatomy (extra limbs,
broken faces, fused hands); visible text or letters; an unreadable mess or an empty picture. Ignore small flaws.
Reply with JSON only: {{"bad": [{{"shot": 0, "why": "..."}}]}}"""


def review_stills(paths: list[Path], shots: list[dict], script: dict, out_dir: Path) -> list[dict]:
    """One vision call over the contact sheet; each still it rejects is drawn once more with a new seed (kept only if
    the new one passes images.usable). -> the rejected shots and why. No reviewer answering means no redraws."""
    from app.clipper import ai

    sheet(paths, out_dir / "review.jpg")
    cast = script.get("characters") or []
    wanted = "\n".join(f"{k}: {prompt_for(s, cast).split(STYLE)[0][:220]}" for k, s in enumerate(shots))
    try:
        reply = ai.ask_json(_REVIEW.format(title=script.get("title", ""), n=len(paths), last=len(paths) - 1, wanted=wanted),
                            files=[str(out_dir / "review.jpg")]) or {}
    except ai.AIBusy:
        reply = {}
    bad = [b for b in reply.get("bad") or [] if isinstance(b, dict) and isinstance(b.get("shot"), int)
           and 0 <= b["shot"] < len(paths)][:3]
    order = images.available()
    for b in bad:
        k, shot = b["shot"], shots[b["shot"]]
        fresh = paths[k].with_name(f"{paths[k].stem}b.jpg")
        seed = seed_for(shot, script.get("characters") or [], script.get("title", "")) + 104729
        if images.generate(prompt_for(shot, script.get("characters") or []), seed, fresh, order):
            fresh.replace(paths[k])
            b["redrawn"] = True
    return bad


def write_plan(out_dir: Path, cuts: list, shots: list, used: list, redrawn: list, beat_times: list) -> None:
    (out_dir / "shots.json").write_text(json.dumps({"cuts": cuts, "shots": shots, "providers": used,
                                                    "redrawn": redrawn, "beats": beat_times}, indent=1, ensure_ascii=False),
                                        encoding="utf-8")


def draw(script_path: Path, out_dir: Path, part: int, parts: int) -> list[str]:
    """Part ``part`` of ``parts`` of a story's stills, named as stills() names them, so parallel jobs can draw a video's
    stills ahead of its render (each shot of every scene: the render uses the ones its cuts need). -> files drawn."""
    script = json.loads(script_path.read_text(encoding="utf-8"))
    out_dir.mkdir(parents=True, exist_ok=True)
    cast, done = script.get("characters") or [], []
    shots = [{**s, "key": f"s{i:02d}_{j}"} for i, sc in enumerate(script["scenes"]) for j, s in enumerate(sc["shots"])]
    for k, shot in enumerate(shots):
        path = out_dir / f"{shot['key']}.jpg"
        if k % parts != part or path.is_file():
            continue
        if not images.generate(prompt_for(shot, cast), seed_for(shot, cast, script.get("title", "")), path,
                               images.available()):
            raise SystemExit(f"no usable still for {shot['key']}")
        done.append(path.name)
        print(path.name, flush=True)
    return done


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description="Draw part of a story's stills: python -m app.motion.cinema SCRIPT OUT K/N")
    p.add_argument("script")
    p.add_argument("out")
    p.add_argument("part", help="K/N: this job's share, K counted from 0")
    a = p.parse_args()
    k, n = (int(x) for x in a.part.split("/"))
    draw(Path(a.script), Path(a.out), k, n)
