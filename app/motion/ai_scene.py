"""The lightning scene drawn and animated by open-weights models (scripts/colab/ai_motion_job.py runs them on a Colab
L4), on the same words and timing as the Blender scene (app.motion.lightning_mix plans and finishes both):

    python -m app.motion.ai_scene keyframes PLAN.json                       first frames: FLUX.1-schnell, a few seeds
    python -m app.motion.ai_scene first_shots PLAN.json KEY.png x0,y0,x1,y1 the cast (wide) and the strike (medium,
                                                                            a re-detailed crop of the same frame)
    python -m app.motion.ai_scene close_shot PLAN.json LAST.png x0,y0,x1,y1 the flames (close, from the strike's last
                                                                            frame, so the hat is already gone)
    python -m app.motion.ai_scene assemble PICKS.json OUT_DIR VOICE.wav WORDS.json

Three shots cut on the words: the wide until "lightning", the medium until just before "hair", the close-up to the
end. Each shot starts from a frame of the one character, so his face and clothes stay his. PICKS.json lists the
chosen clip per shot: {"clip": path, "from": seconds to skip, "head": [bottom, top] of his head on screen (0 at the
bottom)} for the captions, which keep off his face.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from . import lightning_mix

FPS = 24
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
SHOTS = {  # what happens in each shot, for Wan
    "cast": (f"{STYLE}. {RANGER} stands {PLACE}. He swings the fishing rod back and casts the line forward, the line "
             "arcs over the lake and the red bobber lands on the water with a small splash, then he relaxes and "
             "smiles contentedly. The camera slowly pushes in."),
    # Wan spends a calm first half unless told the strike comes at once (two takes did); the hat leaves only with it
    "strike": (f"{STYLE}. In the very first moment, a huge bright jagged lightning bolt slams down from the dark storm "
               f"cloud straight onto the top of the hat of {RANGER}, with a blue-white flash; at that instant he jolts "
               "stiffly, his whole body crackling with electricity, eyes wide in cartoon shock, and the impact knocks "
               "his campaign hat off his head, it spins up and away out of the frame, he drops the fishing rod. "
               "Static camera. Comedic."),
    "fire": (f"{STYLE}. Close-up of {BARE}, no hat, his short brown hair standing up. Small orange flames "
             "flicker on top of his hair; he panics and frantically slaps at the flames on his head with both "
             "hands, the fire goes out with a little puff of grey smoke, then he looks at the camera with a "
             "deadpan, unimpressed face, a few singed hairs smoking. Comedic."),
}
SEEDS = [11, 23]  # two takes a shot: the glitch check picks one, or asks for new seeds


def _frames(seconds: float) -> int:
    """Wan's 4k+1 frame count covering ``seconds`` at 24 fps, with a few frames spare for trimming."""
    n = int(seconds * FPS) + 4
    return (n - 1) // 4 * 4 + 5


def keyframes(t: dict, seeds=(1, 2, 3, 4)) -> list:
    return [{"kind": "image", "name": f"key{s}", "prompt": KEY, "seed": s, "size": [1088, 1920]} for s in seeds]


def _box(crop: str) -> list:
    box = [int(v) for v in crop.split(",")]
    assert len(box) == 4 and box[2] > box[0] and box[3] > box[1], crop
    return box


def first_shots(t: dict, key: str, crop: str, seeds=SEEDS) -> list:
    # the key frame is drawn at 1088x1920, so a medium crop is already Wan's 704x1280: no re-detailing needed
    medium = {"kind": "refine", "name": "medium", "src": Path(key).name, "crop": _box(crop), "seed": 5,
              "strength": 0, "size": [704, 1280], "prompt": ""}
    return [medium] + [
        {"kind": "video", "name": f"{shot}_s{s}", "image": img, "prompt": SHOTS[shot], "frames": _frames(span),
         "seed": s, "steps": 40}
        for shot, img, span, takes in (("cast", Path(key).name, t["lightning"], seeds[:1]),  # calm: one take is enough
                                       ("strike", "medium.png", t["cut2"] - t["lightning"], seeds))
        for s in takes]


def close_shot(t: dict, src: str, crop: str, seeds=SEEDS[:1], strength=0.65) -> list:
    """The close-up's first frame: his head cropped from ``src`` and redrawn bare-headed (the hat flew off in the
    strike), strong enough to lose the hat, weak enough to keep his face."""
    close = {"kind": "refine", "name": "close", "src": Path(src).name, "crop": _box(crop), "seed": 7,
             "strength": strength, "size": [1088, 1920],
             "prompt": f"{STYLE}. Close-up of {BARE}, NO hat, bare head, short "
                       f"messy brown hair sticking straight up, singed, stunned wide eyes, {PLACE}."}
    return [close] + [{"kind": "video", "name": f"fire_s{s}", "image": "close.png", "prompt": SHOTS["fire"],
                       "frames": _frames(t["end"] - t["cut2"]), "seed": s, "steps": 30} for s in seeds]


def assemble(picks: list, out: Path, voice: Path, words: list) -> Path:
    """The chosen clips cut on the words into out/scene.mp4 (704x1280, 24 fps) with the head's place per frame
    (out/scene.json), then the voice, sound, captions and 1080x1920 finish (lightning_mix.finish)."""
    t = lightning_mix.plan(words)
    bounds = [0.0, t["lightning"], t["cut2"], t["end"]]
    out.mkdir(parents=True, exist_ok=True)
    heads, parts = {}, []
    with tempfile.TemporaryDirectory() as tmp:
        for k, pick in enumerate(picks):
            a, b = round(bounds[k] * FPS), round(bounds[k + 1] * FPS)
            part = Path(tmp) / f"{k}.mp4"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{pick.get('from', 0.0):.3f}", "-i", pick["clip"],
                            "-frames:v", str(b - a), "-vf", "fps=24,scale=704:1280,setsar=1", "-an", "-c:v", "libx264",
                            "-crf", "12", str(part)], check=True, stdin=subprocess.DEVNULL)
            got = int(subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
                                      "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(part)],
                                     capture_output=True, text=True, check=True).stdout.strip())
            if got < b - a:
                raise ValueError(f"shot {k}: {pick['clip']} from {pick.get('from', 0)} s has {got} frames, needs {b - a}")
            parts.append(part)
            heads.update({str(f): pick["head"] for f in range(a, b)})
        lst = Path(tmp) / "list.txt"
        lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts))
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy",
                        str(out / "scene.mp4")], check=True, stdin=subprocess.DEVNULL)
    (out / "scene.json").write_text(json.dumps({"head": heads}))
    return lightning_mix.finish(out, voice, words, out / "lightning_scene.mp4", out / "cache")


if __name__ == "__main__":
    cmd, target = sys.argv[1], Path(sys.argv[2])
    if cmd == "assemble":
        print(assemble(json.loads(target.read_text(encoding="utf-8")), Path(sys.argv[3]), Path(sys.argv[4]),
                       json.loads(Path(sys.argv[5]).read_text(encoding="utf-8"))))
    else:
        t = lightning_mix.plan(json.loads((target.parent / "words.json").read_text(encoding="utf-8")))  # beside the plan
        tasks = {"keyframes": keyframes, "first_shots": first_shots, "close_shot": close_shot}[cmd](t, *sys.argv[3:])
        target.write_text(json.dumps(tasks, indent=1))
        print(f"{len(tasks)} tasks -> {target}")
