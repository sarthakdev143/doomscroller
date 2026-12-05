"""The narration of a story script on a rented Colab GPU, nothing else (docs/saas/motion-stickman.md):

    python scripts/colab_job.py scripts/colab/narration_job.py lightning --gpu T4 --upload src.tar.gz \
        --download out/narration.tar --out DIR

Runs app.motion.worker's ``tts`` step (Orpheus "dan" on the GPU, Whisper word times on the CPU) over the lines of
app/motion/blender/samples/story3d_<name>_en.json and packs voice/lineNN.wav plus the worker's report into
out/narration.tar. The lines are joined into one continuous track on the laptop (app.motion.stickman.narration).
"""
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

CONTENT = Path(os.environ.get("JOB_ROOT", "/content"))
SRC, OUT, VENV = Path("/tmp/narr_src"), CONTENT / "out", Path("/tmp/narr_venv")


def sh(cmd):
    print("$", cmd, flush=True)
    subprocess.run(cmd, shell=True, check=True, stdin=subprocess.DEVNULL)


OUT.mkdir(exist_ok=True)
SRC.mkdir(exist_ok=True)
with tarfile.open(CONTENT / "src.tar.gz") as t:
    t.extractall(SRC, filter="data")
sh(f"{sys.executable} -m pip install -q uv && uv venv -q --python 3.12 {VENV} && uv pip install -q --python "
   f"{VENV}/bin/python soundfile==0.14.0 numpy torch==2.6.0 'transformers>=4.48,<4.57' accelerate==1.2.1 "
   f"snac==1.2.1 -r {SRC}/requirements-local-stt.txt")
script = json.loads((SRC / f"app/motion/blender/samples/story3d_{sys.argv[1]}_en.json").read_text(encoding="utf-8"))
voice = OUT / "voice"
job = {"cache": "/tmp/narr_cache", "voice": "orpheus_dan", "lines": [s["say"] for s in script["scenes"]],
       "out_dir": str(voice)}
(OUT / "tts_job.json").write_text(json.dumps(job), encoding="utf-8")
subprocess.run([f"{VENV}/bin/python", "-m", "app.motion.worker", "tts", str(OUT / "tts_job.json")], check=True,
               cwd=SRC, env={**os.environ, "PYTHONPATH": str(SRC)}, stdin=subprocess.DEVNULL)
said = json.loads((OUT / "tts_job.out.json").read_text(encoding="utf-8"))
assert said["voice"] == "orpheus_dan", f"the GPU voice did not run: {said['voice']}"
with tarfile.open(OUT / "narration.tar", "w") as t:
    t.add(voice, arcname="voice")
    t.add(OUT / "tts_job.out.json", arcname="tts_job.out.json")
print("@@done", json.dumps({k: said[k] for k in ("durations", "voice", "align_seconds")}), flush=True)
