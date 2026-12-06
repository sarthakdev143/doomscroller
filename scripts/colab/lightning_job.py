"""The hand-animated lightning scene on a rented Colab GPU (app/motion/blender/lightning_scene.py):

    python scripts/colab_job.py scripts/colab/lightning_job.py 720x1280 64 --gpu L4 --upload src.tar.gz \
        --upload scripts/colab/story3d_job.py --upload scene_times.json --env KAGGLE_API_TOKEN \
        --download out/scene.mp4 --download out/scene.json --download out/sheet.jpg ...

Arguments: the size and the Cycles samples; an optional third "A-B" renders only those frames. Below 720 wide it is a
preview (trees decimated to fit a T4's 12 GB RAM); the final (720x1280 or more) keeps every tree whole: run it on an
L4 (~53 GB RAM).
scene_times.json is app.motion.lightning_mix's plan. Writes out/scene.mp4 (silent, 24 fps), out/scene.json (the
head's place on screen per frame) and out/sheet.jpg (every 4th frame).
"""
import json
import shutil
import sys
import time

import story3d_job as base

base.OUT.mkdir(exist_ok=True)
base.unpack()
bin_ = base.blender()
base.pull_assets()
from app.motion import film3d  # noqa: E402 - unpacked above

assets = film3d.fetch_assets(base.CACHE)
sky = film3d._get("https://dl.polyhaven.org/file/ph-assets/HDRIs/hdr/2k/kloofendal_overcast_puresky_2k.hdr",
                  base.CACHE / "story3d_assets" / "hdri" / "kloofendal_overcast_puresky_2k.hdr")
print(f"@@setup {time.time() - base.started:.0f} s", flush=True)
w, h = map(int, sys.argv[1].split("x"))
frames = base.OUT / "frames"
job = {"times": json.loads((base.CONTENT / "scene_times.json").read_text()), "size": [w, h],
       "samples": int(sys.argv[2]), "assets": assets, "people_cache": str(film3d.people_cache(base.CACHE)),
       "sky": str(sky), "frames": str(frames), "preview": w < 720}
if len(sys.argv) > 3:
    job["only_frames"] = list(map(int, sys.argv[3].split("-")))
(base.OUT / "job.json").write_text(json.dumps(job))
with open(base.OUT / "blender.log", "w") as fh:
    p = base.subprocess.Popen([bin_, "-b", "--factory-startup", "-noaudio", "-P",
                               str(base.SRC / "app/motion/blender/lightning_scene.py"), "--", str(base.OUT / "job.json")],
                              stdout=base.subprocess.PIPE, stderr=base.subprocess.STDOUT, text=True,
                              stdin=base.subprocess.DEVNULL)
    for line in p.stdout:
        fh.write(line)
        if line.startswith("@@") or "rror" in line or "Traceback" in line or line.startswith("  File"):
            print(line.rstrip()[:400], flush=True)
    code = p.wait()
print(f"@@blender exit {code} after {time.time() - base.started:.0f} s", flush=True)
shutil.copy(frames / "scene.json", base.OUT / "scene.json")
pngs = sorted(frames.glob("*.png"))
first = int(pngs[0].stem)
base.sh(["ffmpeg", "-y", "-v", "error", "-framerate", "24", "-start_number", str(first), "-i", str(frames / "%05d.png"),
         "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", str(base.OUT / "scene.mp4")])
base.sheet(pngs[::4], base.OUT / "sheet.jpg", cols=8)
print(f"@@total {time.time() - base.started:.0f} s", flush=True)
