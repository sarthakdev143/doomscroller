"""The story3d job on a rented Colab machine, started by scripts/colab_job.py (docs/saas/motion-blender.md).

    python scripts/colab_job.py scripts/colab/story3d_job.py smoke --gpu CPU --upload src.tar.gz \
        --env KAGGLE_API_TOKEN --download out/sheet_smoke_whale.jpg ...
    ... story3d_job.py probe --gpu L4 ...       ... story3d_job.py render whale,steps 16 --gpu L4 ...

src.tar.gz is `git archive HEAD app requirements.txt requirements-local-stt.txt`. Blender 4.2 LTS comes from
download.blender.org into /tmp (~30 s). The film's assets (MPFB and its packs, CMU takes, Poly Haven props and skies,
ambientCG materials) and the built people come from the private Kaggle dataset doomscroller-story3d-assets when
KAGGLE_API_TOKEN is passed (one ~1.5 GB file), else from their sources; ``smoke`` uploads them there afterwards.
``smoke`` (a CPU runtime) builds the people and every place once and renders one frame of the first two shots of
each beat at 180x320; ``probe`` renders two frames of the first two shots of each place's first beat at 720x1280 on
the GPU and writes out/probe.json; ``render`` runs the whole pipeline (voice, Blender, Remotion captions,
soundtrack, quality gate) for each named sample into out/<name>/. Every mode writes contact sheets.
"""
import json
import os
import re
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
from pathlib import Path

CONTENT = Path(os.environ.get("JOB_ROOT", "/content"))  # /kaggle/working on Kaggle
SRC, OUT, CACHE = Path("/tmp/story3d_src"), CONTENT / "out", Path("/tmp/story3d_cache")
DATASET = "doomscrollerofficial/doomscroller-story3d-assets"
started = time.time()


def sh(cmd, **kw):
    print("$", cmd if isinstance(cmd, str) else " ".join(map(str, cmd)), flush=True)
    return subprocess.run(cmd, shell=isinstance(cmd, str), check=True, stdin=subprocess.DEVNULL, **kw)


def blender() -> str:
    page = urllib.request.urlopen("https://download.blender.org/release/Blender4.2/").read().decode()
    latest = max(re.findall(r"blender-4\.2\.(\d+)-linux-x64\.tar\.xz", page), key=int)
    name = f"blender-4.2.{latest}-linux-x64"
    if not Path(f"/tmp/{name}").is_dir():
        sh(f"curl -fsSL https://download.blender.org/release/Blender4.2/{name}.tar.xz | tar -xJ -C /tmp")
    return f"/tmp/{name}/blender"


def unpack():
    SRC.mkdir(exist_ok=True)
    with tarfile.open(os.environ.get("SRC_TAR", CONTENT / "src.tar.gz")) as t:
        t.extractall(SRC, filter="data")
    sys.path.insert(0, str(SRC))


def kaggle(*args, check=True):
    return subprocess.run(["kaggle", *args], check=check, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True)


def pull_assets():
    """The cached assets and people: attached as a Kaggle input, else downloaded from the Kaggle dataset when a
    token was passed and the dataset exists."""
    attached = next(Path("/kaggle/input").rglob("assets.bin"), None) if Path("/kaggle/input").is_dir() else None
    if attached:
        CACHE.mkdir(parents=True, exist_ok=True)
        sh(f"tar -xf {attached} -C {CACHE}")
        return
    if not os.environ.get("KAGGLE_API_TOKEN"):
        return
    sh(f"{sys.executable} -m pip install -q kaggle")
    got = kaggle("datasets", "download", DATASET, "-p", "/tmp/kc", "--unzip", check=False)
    if (Path("/tmp/kc") / "assets.bin").is_file():
        CACHE.mkdir(parents=True, exist_ok=True)
        sh(f"tar -xf /tmp/kc/assets.bin -C {CACHE} && rm -rf /tmp/kc")
        print(f"@@assets from Kaggle in {time.time() - started:.0f} s", flush=True)
    else:
        print("@@no Kaggle asset cache yet:", (got.stdout + got.stderr)[-300:], flush=True)


def push_assets():
    """The assets and built people as one file (.bin: Kaggle would try to unpack an archive) in the dataset."""
    if not os.environ.get("KAGGLE_API_TOKEN"):
        return
    up = Path("/tmp/kcu")
    up.mkdir(exist_ok=True)
    sh(f"tar -cf {up}/assets.bin -C {CACHE} story3d_assets story3d_people")
    (up / "dataset-metadata.json").write_text(json.dumps({"title": "doomscroller-story3d-assets", "id": DATASET,
                                                          "licenses": [{"name": "other"}]}))
    exists = kaggle("datasets", "status", DATASET, check=False).returncode == 0
    r = kaggle("datasets", *(("version", "-m", "story3d assets") if exists else ("create",)), "-p", str(up),
               "--dir-mode", "skip", check=False)
    print("@@kaggle push", r.returncode, (r.stdout + r.stderr)[-300:], flush=True)


def sheet(frames, path, cols=6):
    """A contact sheet of the given PNGs (ffmpeg tile, 270 px wide cells)."""
    frames = frames[:48]
    lst = path.with_suffix(".txt")
    lst.write_text("".join(f"file '{f}'\n" for f in frames))
    cols = min(cols, len(frames))
    rows = (len(frames) + cols - 1) // cols
    sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-vf",
        f"scale=270:480,tile={cols}x{rows}", "-frames:v", "1", "-q:v", "4", str(path)])


def blend(bin_, job, log, limit):
    """Blender on one film job, its log to ``log``, its shot lines and errors live in the job log; killed after
    ``limit`` s. -> the exit code (-9 when killed)."""
    with open(log, "w") as fh:
        p = subprocess.Popen([bin_, "-b", "--factory-startup", "-noaudio", "-P", str(SRC / "app/motion/blender/scene.py"),
                              "--", str(job)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             stdin=subprocess.DEVNULL)
        timer = threading.Timer(limit, p.kill)
        timer.start()
        for line in p.stdout:
            fh.write(line)
            if line.startswith("@@") or "rror" in line or "Traceback" in line:
                print(line.rstrip()[:300], flush=True)
        timer.cancel()
        return p.wait()


def frames_only(bin_, key, size, samples, per_shot, shots, first_per_place, limit):
    """Both samples' films with fake timing (4.5 s a line), cut down to ``shots`` shots a beat of ``per_shot``
    frames (only each place's first beat when ``first_per_place``), rendered straight to PNGs. -> per-sample stats."""
    from app.motion import film3d

    assets = film3d.fetch_assets(CACHE)
    print(f"@@assets ready in {time.time() - started:.0f} s: {len(assets['polyhaven'])} props, "
          f"{len(assets['ambientcg'])} materials, {len(assets['mocap'])} clips", flush=True)
    runs = {}
    every = sorted(p.stem.split("_")[1] for p in (SRC / "app/motion/blender/samples").glob("story3d_*_en.json"))
    for name in sys.argv[2].split(",") if len(sys.argv) > 2 else every:  # smoke [names]: only these samples
        script = json.loads((SRC / f"app/motion/blender/samples/story3d_{name}_en.json").read_text())
        n = len(script["scenes"])
        spans = [(i * 4.5, i * 4.5 + 0.1, (i + 1) * 4.5) for i in range(n)]
        words = [{"text": w, "start": i * 4.5 + 0.2 + j * 0.35, "end": i * 4.5 + 0.5 + j * 0.35}
                 for i, s in enumerate(script["scenes"]) for j, w in enumerate(s["say"].split()[:12])]
        job = film3d.plan(script, spans, words, film3d.FPS, duration=n * 4.5)
        if first_per_place:
            job["beats"] = [b for i, b in enumerate(job["beats"])
                            if b["place"] not in {x["place"] for x in job["beats"][:i]}]
        for beat in job["beats"]:
            beat["shots"] = beat["shots"][:shots]
            for shot in beat["shots"]:
                shot["end"] = min(shot["end"], shot["start"] + per_shot)
        frames = OUT / f"{key}_{name}"
        job.update(samples=samples, size=list(size), budget_sec_per_frame=99, frames=str(frames), assets=assets,
                   model_dirs=[str(d) for d in film3d.MODEL_DIRS], people_cache=str(film3d.people_cache(CACHE)))
        path = OUT / f"{key}_{name}.json"
        path.write_text(json.dumps(job))
        t = time.time()
        rc = blend(bin_, path, OUT / f"{key}_{name}.log", limit)
        report = json.loads((frames / "render.json").read_text()) if (frames / "render.json").is_file() else {}
        spf = sorted(s["sec_per_frame"] for s in report.get("shots", []))
        runs[name] = {"rc": rc, "wall": round(time.time() - t, 1), "people_seconds": report.get("people_seconds"),
                      "frames": sum(s["frames"] for s in report.get("shots", [])),
                      "median_sec_per_frame": spf[len(spf) // 2] if spf else None}
        pngs = sorted(frames.glob("*.png"))
        if pngs:
            sheet(pngs[::per_shot], OUT / f"sheet_{key}_{name}.jpg")
        (OUT / f"{key}.json").write_text(json.dumps(runs, indent=1))
    return runs


def render(bin_, names, samples):
    # The app's own pins in a clean 3.12 venv (uv: ~2 min), so the image's packages neither clash nor get upgraded;
    # torch, transformers and snac for the GPU narrator (worker.py, Orpheus).
    venv = Path("/tmp/story3d_venv")
    sh(f"{sys.executable} -m pip install -q uv && uv venv -q --python 3.12 {venv} && uv pip install -q --python "
       f"{venv}/bin/python -r {SRC}/requirements.txt kokoro-onnx==0.6.1 soundfile==0.14.0 "
       f"-r {SRC}/requirements-local-stt.txt torch==2.6.0 'transformers>=4.48,<4.57' accelerate==1.2.1 snac==1.2.1")
    path = os.environ["PATH"]
    if subprocess.run("node -e 'process.exit(+process.versions.node.split(`.`)[0] < 20)'", shell=True).returncode:
        sh("curl -fsSL https://nodejs.org/dist/v22.12.0/node-v22.12.0-linux-x64.tar.xz | tar -xJ -C /tmp")
        path = f"/tmp/node-v22.12.0-linux-x64/bin:{path}"
    sh(f"cd {SRC}/app/motion/remotion && npm ci --no-audit --no-fund --loglevel=error "
       "&& npx --yes remotion browser ensure", env={**os.environ, "PATH": path})
    env = {**os.environ, "BLENDER_BIN": bin_, "BLENDER_SAMPLES": str(samples), "MOTION_CACHE": str(CACHE),
           "PYTHONPATH": str(SRC), "PATH": f"{venv}/bin:{path}", "DOOMSCROLLER_ENV_FILE": "",
           "VIRTUAL_ENV": str(venv)}
    py = f"{venv}/bin/python"
    for name in names:
        out = OUT / name
        out.mkdir(parents=True, exist_ok=True)
        (out / "script.json").write_text((SRC / f"app/motion/blender/samples/story3d_{name}_en.json").read_text())
        t = time.time()
        sh([py, "-c", "import json, sys; from pathlib import Path; from app.motion import pipeline; "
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
            "fps=1,scale=216:384,tile=8x6", "-frames:v", "1", "-q:v", "4", str(out / "sheet.jpg")])


if __name__ == "__main__":  # lightning_job.py imports the helpers above
    OUT.mkdir(exist_ok=True)
    subprocess.run("nvidia-smi --query-gpu=name,memory.total --format=csv,noheader", shell=True)
    unpack()
    bin_ = blender()
    pull_assets()
    print(f"@@setup {time.time() - started:.0f} s", flush=True)
    if sys.argv[1] == "smoke":  # a CPU runtime: Cycles falls back to the CPU
        frames_only(bin_, "smoke", (180, 320), 4, 1, 2, False, 3600)
        push_assets()
    elif sys.argv[1] == "probe":
        frames_only(bin_, "probe", (720, 1280), 16, 2, 2, True, 1500)
    else:
        render(bin_, sys.argv[2].split(","), int(sys.argv[3]))
    print(f"@@total {time.time() - started:.0f} s", flush=True)
