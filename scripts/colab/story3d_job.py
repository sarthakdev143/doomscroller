"""The story3d job on a rented Colab GPU, started by scripts/colab_job.py (docs/saas/motion-blender.md).

    python scripts/colab_job.py scripts/colab/story3d_job.py probe --gpu T4 --upload src.tar.gz \
        --download out/probe.json --download out/sheet_eevee_720.jpg ...
    ... story3d_job.py render whale,steps eevee 32 --gpu T4 --upload src.tar.gz --download out/whale/whale.mp4 ...

src.tar.gz is `git archive HEAD app requirements.txt requirements-local-stt.txt`. Blender 4.2 LTS comes from
download.blender.org (~30 s on Colab), HDRIs from Poly Haven into the motion cache. ``probe`` times Eevee and Cycles
on three frames of every shot of both samples (Cycles at 1080x1920 on the first two beats only) and writes
out/probe.json plus a contact sheet per setting. ``render`` runs the whole pipeline (voice, Blender, Remotion
captions, soundtrack, quality gate) for each named sample into out/<name>/.
"""
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

CONTENT, SRC, OUT, CACHE = Path("/content"), Path("/content/src"), Path("/content/out"), Path("/content/cache")
started = time.time()


def sh(cmd, **kw):
    print("$", cmd if isinstance(cmd, str) else " ".join(map(str, cmd)), flush=True)
    return subprocess.run(cmd, shell=isinstance(cmd, str), check=True, stdin=subprocess.DEVNULL, **kw)


def blender() -> str:
    page = urllib.request.urlopen("https://download.blender.org/release/Blender4.2/").read().decode()
    latest = max(re.findall(r"blender-4\.2\.(\d+)-linux-x64\.tar\.xz", page), key=int)
    name = f"blender-4.2.{latest}-linux-x64"
    if not (CONTENT / name).is_dir():
        sh(f"curl -fsSL https://download.blender.org/release/Blender4.2/{name}.tar.xz | tar -xJ -C /content")
        sh("apt-get install -y -qq libxi6 libxkbcommon0 libsm6 libxxf86vm1 libgl1 libegl1 > /dev/null || true")
    return str(CONTENT / name / "blender")


def unpack():
    SRC.mkdir(exist_ok=True)
    with tarfile.open(CONTENT / "src.tar.gz") as t:
        t.extractall(SRC)
    sys.path.insert(0, str(SRC))


def sheet(frames, path, cols=6):
    """A contact sheet of the given PNGs (ffmpeg tile, 270 px wide cells)."""
    lst = path.with_suffix(".txt")
    lst.write_text("".join(f"file '{f}'\n" for f in frames))
    rows = (len(frames) + cols - 1) // cols
    sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-vf",
        f"scale=270:480,tile={cols}x{rows}", "-frames:v", "1", "-q:v", "4", str(path)])


def probe(bin_):
    from app.motion import film3d

    runs = {}
    for name in ("whale", "steps"):
        script = json.loads((SRC / f"app/motion/blender/samples/story3d_{name}_en.json").read_text())
        n = len(script["scenes"])
        spans = [(i * 4.5, i * 4.5 + 0.1, (i + 1) * 4.5) for i in range(n)]
        film = film3d.plan(script, spans, [], 30, duration=n * 4.5)
        hdri = film3d._hdris(CACHE, {b["place"] for b in film["beats"]})
        for engine, size, beats in (("eevee", (720, 1280), None), ("eevee", (1080, 1920), 2),
                                    ("cycles", (1080, 1920), 2), ("cycles", (720, 1280), 2)):
            key = f"{engine}_{size[0]}"
            frames = OUT / f"{key}_{name}"
            job = json.loads(json.dumps(film))
            job["beats"] = job["beats"][:beats] if beats else job["beats"]
            for beat in job["beats"]:
                for shot in beat["shots"]:
                    shot["end"] = min(shot["end"], shot["start"] + 3)
            job.update(engine=engine, samples=32 if engine == "eevee" else 24, size=list(size),
                       budget_sec_per_frame=99, frames=str(frames), hdri=hdri,
                       model_dirs=[str(d) for d in film3d.MODEL_DIRS])
            path = OUT / f"{key}_{name}.json"
            path.write_text(json.dumps(job))
            t = time.time()
            proc = subprocess.run([bin_, "-b", "--factory-startup", "-noaudio", "-P",
                                   str(SRC / "app/motion/blender/scene.py"), "--", str(path)],
                                  capture_output=True, text=True, stdin=subprocess.DEVNULL)
            log = proc.stdout + proc.stderr
            (OUT / f"{key}_{name}.log").write_text(log)
            print("\n".join(l for l in log.splitlines() if l.startswith("@@") or "Error" in l)[-3000:], flush=True)
            report = json.loads((frames / "render.json").read_text()) if (frames / "render.json").is_file() else {}
            spf = [s["sec_per_frame"] for s in report.get("shots", [])]
            runs[f"{key}_{name}"] = {"rc": proc.returncode, "wall": round(time.time() - t, 1),
                                     "device": report.get("device"), "frames": sum(s["frames"] for s in report.get("shots", [])),
                                     "median_sec_per_frame": sorted(spf)[len(spf) // 2] if spf else None,
                                     "first_shot": spf[0] if spf else None}
            pngs = sorted(frames.glob("*.png"))
            if pngs:
                sheet(pngs[1::3], OUT / f"sheet_{key}_{name}.jpg")
            (OUT / "probe.json").write_text(json.dumps(runs, indent=1))


def render(bin_, names, engine, samples):
    sh(f"{sys.executable} -m pip install -q -r {SRC}/requirements.txt kokoro-onnx==0.6.1 soundfile==0.14.0 "
       f"-r {SRC}/requirements-local-stt.txt")
    sh("cd /content/src/app/motion/remotion && npm ci --no-audit --no-fund --loglevel=error "
       "&& npx --yes remotion browser ensure")
    env = {**os.environ, "BLENDER_BIN": bin_, "BLENDER_ENGINE": engine, "BLENDER_SAMPLES": str(samples),
           "MOTION_CACHE": str(CACHE), "PYTHONPATH": str(SRC)}
    for name in names:
        out = OUT / name
        out.mkdir(parents=True, exist_ok=True)
        (out / "script.json").write_text((SRC / f"app/motion/blender/samples/story3d_{name}_en.json").read_text())
        t = time.time()
        sh([sys.executable, "-c", "import json, sys; from pathlib import Path; from app.motion import pipeline; "
            "o = Path(sys.argv[1]); s = json.loads((o / 'script.json').read_text()); "
            "pipeline.render_script(s, 'en', 'curious', o)", str(out)], cwd=SRC, env=env)
        print(f"@@done {name} {time.time() - t:.0f} s", flush=True)
        report = json.loads((out / "report.json").read_text())
        film = json.loads((out / "render3d.json").read_text())
        film.pop("film", None)
        report["render3d"] = film
        report["wall_seconds"] = round(time.time() - t, 1)
        (out / "report.json").write_text(json.dumps(report, indent=1))
        sh(["ffmpeg", "-y", "-v", "error", "-i", str(out / f"{name}.mp4"), "-vf",
            "fps=1,scale=216:384,tile=8x5", "-frames:v", "1", "-q:v", "4", str(out / "sheet.jpg")])


OUT.mkdir(exist_ok=True)
sh("nvidia-smi --query-gpu=name,memory.total --format=csv,noheader")
unpack()
bin_ = blender()
print(f"@@setup {time.time() - started:.0f} s", flush=True)
if sys.argv[1] == "probe":
    probe(bin_)
else:
    render(bin_, sys.argv[2].split(","), sys.argv[3], int(sys.argv[4]))
print(f"@@total {time.time() - started:.0f} s", flush=True)
