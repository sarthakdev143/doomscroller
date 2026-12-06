"""The lightning scene drawn and animated by open-weights models (scripts/colab/ai_motion_job.py runs them on a Colab
L4) as ONE continuous wide take, on the same words and timing as the Blender scene (app.motion.lightning_mix plans the
beats and finishes the sound and captions):

    python -m app.motion.ai_scene keyframes PLAN.json                  first frames: FLUX.1-schnell, a few seeds
    python -m app.motion.ai_scene cast PLAN.json KEY.png               the first link: he casts, then calm
    python -m app.motion.ai_scene chain PLAN.json START.png USED       the next links, each from the exact last frame
                                                                       of the one before: the strike, then the fire
                                                                       and the deadpan (START is the cast's frame at
                                                                       "lightning", USED the cast frames kept)
    python -m app.motion.ai_scene assemble LINKS.json OUT_DIR VOICE.wav WORDS.json

Each link starts on the previous link's last frame, so nothing jumps: no cuts between generations. assemble drops
each link's first frame (a repeat of the frame before), matches its colour to the frame before (the correction fades
out over a second), and moves the camera in by a smooth digital push-in (crop) instead of cutting closer. LINKS.json
is {"links": [{"clip", "from": first frame kept, "frames": how many, "speed": played this many times as fast
(optional: a calm stretch sped up so the voice can start with the scene)}, ...] adding up to the scene, "lead",
"tail", "strike"} (assemble). Writes OUT_DIR/joins.json: the frame-to-frame difference at every join against the
differences inside the links.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from app.winproc import background_subprocess_kwargs

from . import lightning_mix

FPS = 24
SIZE = (704, 1280)  # Wan 2.2 TI2V-5B's portrait 720p
OUT_SIZE = (1080, 1920)
STYLE = ("stylized 3D cartoon animation render, Pixar-like CGI, appealing exaggerated proportions, big expressive "
         "eyes, expressive face, smooth clean shapes, bright saturated colors, soft warm daylight, crisp detail, "
         "vertical 9:16 frame")
BARE = ("a friendly middle-aged 1940s American park ranger with a big round nose, rosy cheeks and a bushy brown "
        "mustache, short brown hair, wearing a tan khaki ranger uniform shirt with two chest pockets and a dark "
        "green tie, olive trousers, brown leather belt and boots")  # after the strike: the hat is gone
RANGER = f"{BARE}, and a tan campaign hat with a wide flat brim and a pinched peak"
PLACE = ("on a grassy lake shore, a sunny blue lake with gentle ripples, pine trees and green hills behind, a big "
         "dark storm cloud rolling in over the hills")
KEY = (f"{STYLE}. Full-body shot of {RANGER}, standing {PLACE}, calmly holding a fishing rod with both hands, "
       "the line in the water, relaxed content smile. He stands in the lower middle of the frame, sky above him.")
SAME = "Continuous shot: the same character, the same place, the same static wide camera, continuing the motion."
ACTIONS = {  # only the next action, for Wan
    "cast": (f"{STYLE}. {RANGER} stands {PLACE}. He swings the fishing rod back and casts the line forward, the line "
             "arcs over the lake and the red bobber lands on the water with a small splash, then he relaxes and "
             "smiles contentedly. The camera slowly pushes in."),
    # Wan spends a calm first half unless told the strike comes at once (v7's takes did)
    "strike": (f"{STYLE}. {SAME} Right away a huge bright jagged lightning bolt slams down from the dark storm cloud "
               f"onto the hat of {RANGER}; he jolts stiffly, crackling with electricity, eyes wide in cartoon shock, "
               "and the blast knocks his campaign hat off his head: the hat flies high up into the air and out of the "
               "top of the frame. He drops the fishing rod. Comedic."),
    "fire": (f"{STYLE}. {SAME} {BARE}, bare head with no hat, his hair standing up and smoking. Small orange flames "
             "catch on top of his hair; he panics and frantically slaps at the flames on his head with both hands, "
             "then the fire goes out with a little puff of grey smoke and he lowers his hands and stares at the "
             "camera with a deadpan, unimpressed face. Comedic."),
}
NO_HAT = ", hat, cap, headwear"  # Wan put the hat back on in v7
SEEDS = [37, 5]  # two takes of every link: the continuity check picks one, or asks for new seeds


def _wan(frames: int) -> int:
    """Wan's frame count (4k+1) of at least ``frames``."""
    return (max(frames, 1) - 1 + 3) // 4 * 4 + 1


def keyframes(t: dict, seeds=(1, 2, 3, 4)) -> list:
    return [{"kind": "image", "name": f"key{s}", "prompt": KEY, "seed": s, "size": [1088, 1920]} for s in seeds]


def cast(t: dict, key: str, seed: int = 11) -> list:
    return [{"kind": "video", "name": f"cast_s{seed}", "image": Path(key).name, "prompt": ACTIONS["cast"],
             "frames": _wan(round(t["lightning"] * FPS) + 4), "seed": seed, "steps": 40}]


def chain(t: dict, start: str, used: str, seeds=SEEDS) -> list:
    """The strike from ``start`` (the cast's frame at "lightning", after ``used`` cast frames) until "hair", and the
    fire and deadpan from each strike take's own last frame to the end: every take of a link is continued, so any
    pair can be chosen. A link's first frame repeats the frame before and is dropped."""
    total, used = round(t["end"] * FPS), int(used)
    strike = _wan(round(t["hair"] * FPS) - used + 1)
    fire = _wan(total - used - (strike - 1) + 1)
    links = [{"kind": "video", "name": f"strike_s{s}", "image": Path(start).name, "prompt": ACTIONS["strike"],
              "frames": strike, "seed": s, "steps": 30} for s in seeds]
    return links + [{"kind": "video", "name": f"fire_s{s}_after_s{k}", "image": f"strike_s{k}_last.png",
                     "prompt": ACTIONS["fire"], "frames": fire, "seed": s, "steps": 30, "avoid": NO_HAT}
                    for k in seeds for s in seeds[:1]]


def _smooth(u: float) -> float:
    u = min(1.0, max(0.0, u))
    return u * u * (3 - 2 * u)


# the camera: (seconds, zoom, centre x, centre y) in the source frame, eased between; wide on the cast and the strike
# (the hat flies out of the top, he doubles over), then in on his burning head once he straightens up. Only to 1.14x
# and framed low: his chin (~45% down the source frame) stays above the fixed caption line (lightning_mix.CAPTION_Y)
# and the flames above his head (~8%) stay in.
PUSH = [(0.0, 1.0, 0.5, 0.5), (1.5, 1.0, 0.5, 0.5), (2.4, 1.05, 0.5, 0.526), (4.0, 1.05, 0.5, 0.526),
        (5.0, 1.12, 0.5, 0.516), (6.7, 1.14, 0.5, 0.51)]


def camera(t: float, keys=PUSH) -> tuple[float, float, float]:
    """The crop at ``t``: (zoom, left, top) in source fractions, the window kept inside the frame."""
    for (t0, z0, x0, y0), (t1, z1, x1, y1) in zip(keys, keys[1:]):
        if t <= t1:
            u = _smooth((t - t0) / (t1 - t0))
            z, cx, cy = z0 + (z1 - z0) * u, x0 + (x1 - x0) * u, y0 + (y1 - y0) * u
            break
    else:
        _, z, cx, cy = keys[-1]
    w = 1 / z
    return z, min(max(cx - w / 2, 0.0), 1 - w), min(max(cy - w / 2, 0.0), 1 - w)


def _read(clip: str, first: int, n: int, speed: float = 1.0):
    """``n`` frames of ``clip`` from frame ``first``, played ``speed`` times as fast (the nearest source frame)."""
    import numpy as np
    from app.clipper.media import read_ffmpeg
    w, h = SIZE
    span = round((n - 1) * speed) + 1
    raw = read_ffmpeg(["-i", clip, "-vf", f"select=between(n\\,{first}\\,{first + span - 1}),scale={w}:{h}",
                       "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
    frames = np.frombuffer(raw, dtype=np.uint8).reshape(-1, h, w, 3)
    if len(frames) != span:
        raise ValueError(f"{clip} from frame {first} gave {len(frames)} frames, needs {span}")
    return frames[[round(i * speed) for i in range(n)]]


def match_colour(frames, before):
    """``frames`` with each channel's mean and spread moved to the frame ``before`` the join at the first frame, the
    correction fading out over a second, so a join shows no colour or brightness step."""
    import numpy as np
    a = frames[0].reshape(-1, 3).astype(np.float32)
    b = before.reshape(-1, 3).astype(np.float32)
    scale, shift = b.std(0) / np.maximum(a.std(0), 1e-3), b.mean(0) - a.mean(0) * (b.std(0) / np.maximum(a.std(0), 1e-3))
    out = np.empty_like(frames)
    for i, f in enumerate(frames):
        k = 1 - _smooth(i / FPS)
        g = f.astype(np.float32) * (1 + (scale - 1) * k) + shift * k
        out[i] = np.clip(g, 0, 255).astype(np.uint8)
    return out


def diffs(frames) -> list[float]:
    """Mean absolute grey-level change (0..255) between consecutive frames, at a quarter of the size."""
    import numpy as np
    g = frames[:, ::4, ::4].astype(np.float32).mean(axis=3)
    return [round(float(np.abs(g[i + 1] - g[i]).mean()), 2) for i in range(len(g) - 1)]


def assemble(cut: dict, out: Path, voice: Path, words: list) -> Path:
    """``cut``: {"links": [...], "lead", "tail": the voice's start and the reaction after it (lightning_mix.plan),
    "strike": when the bolt lands on screen (s)}; Wan decides when its bolt lands, so the voice is placed to it."""
    import numpy as np
    from PIL import Image
    links = cut["links"]
    t = lightning_mix.plan(words, cut.get("lead", lightning_mix.LEAD), cut.get("tail", 2.2))
    t["strike"] = cut.get("strike", t["strike"])
    total = round(t["end"] * FPS)
    if sum(p["frames"] for p in links) != total:
        raise ValueError(f"the links have {sum(p['frames'] for p in links)} frames, the scene {total}")
    out.mkdir(parents=True, exist_ok=True)
    parts, joins = [], []
    for k, link in enumerate(links):
        frames = _read(link["clip"], link.get("from", 0), link["frames"], link.get("speed", 1.0))
        if parts:
            joins.append(sum(len(p) for p in parts))
            frames = match_colour(frames, parts[-1][-1])
        parts.append(frames)
    src = np.concatenate(parts)
    w, h = SIZE
    final = np.empty((len(src), OUT_SIZE[1] // 4, OUT_SIZE[0] // 4, 3), dtype=np.uint8)
    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s",
                            f"{OUT_SIZE[0]}x{OUT_SIZE[1]}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-crf", "14",
                            "-pix_fmt", "yuv420p", str(out / "scene.mp4")], stdin=subprocess.PIPE,
                           **background_subprocess_kwargs(low_priority=True))
    for i, f in enumerate(src):
        z, left, top = camera(i / FPS)
        box = (left * w, top * h, (left + 1 / z) * w, (top + 1 / z) * h)
        frame = Image.fromarray(f).resize(OUT_SIZE, Image.LANCZOS, box=box)
        enc.stdin.write(frame.tobytes())
        final[i] = np.asarray(frame)[::4, ::4]
    enc.stdin.close()
    if enc.wait():
        raise RuntimeError("ffmpeg could not encode the scene")
    d = diffs(final)
    inside = sorted(v for i, v in enumerate(d) if i + 1 not in joins)
    report = {"joins": {str(j): d[j - 1] for j in joins}, "inside_median": inside[len(inside) // 2],
              "inside_p95": inside[int(len(inside) * 0.95)], "inside_max": inside[-1], "diffs": d}
    (out / "joins.json").write_text(json.dumps(report, indent=1))
    return lightning_mix.finish(out, voice, words, out / "lightning_scene.mp4", out / "cache", t)


if __name__ == "__main__":
    cmd, target = sys.argv[1], Path(sys.argv[2])
    if cmd == "assemble":
        print(assemble(json.loads(target.read_text(encoding="utf-8")), Path(sys.argv[3]), Path(sys.argv[4]),
                       json.loads(Path(sys.argv[5]).read_text(encoding="utf-8"))))
    else:
        t = lightning_mix.plan(json.loads((target.parent / "words.json").read_text(encoding="utf-8")))  # beside the plan
        tasks = {"keyframes": keyframes, "cast": cast, "chain": chain}[cmd](t, *sys.argv[3:])
        target.write_text(json.dumps(tasks, indent=1))
        print(f"{len(tasks)} tasks -> {target}")
