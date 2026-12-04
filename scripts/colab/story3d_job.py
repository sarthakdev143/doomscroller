"""The story3d job on a rented Colab GPU, started by scripts/colab_job.py (docs/saas/motion-blender.md).

    python scripts/colab_job.py scripts/colab/story3d_job.py probe --gpu T4 --upload src.tar.gz \
        --download out/probe.json --download out/sheet_eevee_720.jpg ...
    ... story3d_job.py render whale,steps eevee 32 --gpu T4 --upload src.tar.gz --download out/whale/whale.mp4 ...

src.tar.gz is `git archive HEAD app requirements.txt requirements-local-stt.txt` (on Kaggle: src.bin from a dataset,
JOB_ROOT=/kaggle/working). Blender 4.2 LTS comes from download.blender.org into /tmp (~30 s on Colab), HDRIs from
Poly Haven into the motion cache. ``probe [720]`` times Cycles at 720x1280/16 samples and 1080x1920/32 samples on the
first beat of each place (two shots, two frames each) and writes out/probe.json plus a contact sheet per setting.
``bench`` times one street and one room beat with motion blur, depth of field and HDRI toggled. ``smoke`` renders
every shot once at 180x320 (a free Kaggle CPU kernel catches scene-building bugs). ``render`` runs the whole pipeline
(voice, Blender, Remotion captions, soundtrack, quality gate) for each named sample into out/<name>/.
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


def sheet(frames, path, cols=6):
    """A contact sheet of the given PNGs (ffmpeg tile, 270 px wide cells)."""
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
            if line.startswith("@@") or "rror" in line or "GPU" in line or "EGL" in line:
                print(line.rstrip()[:300], flush=True)
        timer.cancel()
        return p.wait()


def probe(bin_, configs):
    from app.motion import film3d

    runs = {}
    for name in ("whale", "steps"):
        script = json.loads((SRC / f"app/motion/blender/samples/story3d_{name}_en.json").read_text())
        n = len(script["scenes"])
        spans = [(i * 4.5, i * 4.5 + 0.1, (i + 1) * 4.5) for i in range(n)]
        film = film3d.plan(script, spans, [], 30, duration=n * 4.5)
        hdri = film3d._hdris(CACHE, {b["place"] for b in film["beats"]})
        for engine, size, samples, every in configs:
            key = f"{engine}_{size[0]}"
            frames = OUT / f"{key}_{name}"
            job = json.loads(json.dumps(film))
            if not every:  # the first beat in each place, its first two shots, two frames each
                job["beats"] = [b for i, b in enumerate(job["beats"])
                                if b["place"] not in {x["place"] for x in job["beats"][:i]}]
                for beat in job["beats"]:
                    beat["shots"] = beat["shots"][:2]
            for beat in job["beats"]:
                for shot in beat["shots"]:
                    shot["end"] = min(shot["end"], shot["start"] + 2)
            job.update(engine=engine, samples=samples, size=list(size),
                       budget_sec_per_frame=99, frames=str(frames), hdri=hdri,
                       model_dirs=[str(d) for d in film3d.MODEL_DIRS])
            path = OUT / f"{key}_{name}.json"
            path.write_text(json.dumps(job))
            t = time.time()
            rc = blend(bin_, path, OUT / f"{key}_{name}.log", 600)
            report = json.loads((frames / "render.json").read_text()) if (frames / "render.json").is_file() else {}
            spf = [s["sec_per_frame"] for s in report.get("shots", [])]
            runs[f"{key}_{name}"] = {"rc": rc, "wall": round(time.time() - t, 1),
                                     "device": report.get("device"), "frames": sum(s["frames"] for s in report.get("shots", [])),
                                     "median_sec_per_frame": sorted(spf)[len(spf) // 2] if spf else None,
                                     "first_shot": spf[0] if spf else None}
            pngs = sorted(frames.glob("*.png"))
            if pngs:
                sheet(pngs[::2], OUT / f"sheet_{key}_{name}.jpg")
            (OUT / "probe.json").write_text(json.dumps(runs, indent=1))


def render(bin_, names, engine, samples):
    # The app's own pins in a clean 3.12 venv (uv: ~1 min), so the image's packages neither clash nor get upgraded.
    venv = Path("/tmp/story3d_venv")
    sh(f"{sys.executable} -m pip install -q uv && uv venv -q --python 3.12 {venv} && uv pip install -q --python "
       f"{venv}/bin/python -r {SRC}/requirements.txt kokoro-onnx==0.6.1 soundfile==0.14.0 "
       f"-r {SRC}/requirements-local-stt.txt")
    path = os.environ["PATH"]
    if subprocess.run("node -e 'process.exit(+process.versions.node.split(`.`)[0] < 20)'", shell=True).returncode:
        sh("curl -fsSL https://nodejs.org/dist/v22.12.0/node-v22.12.0-linux-x64.tar.xz | tar -xJ -C /tmp")
        path = f"/tmp/node-v22.12.0-linux-x64/bin:{path}"
    sh(f"cd {SRC}/app/motion/remotion && npm ci --no-audit --no-fund --loglevel=error "
       "&& npx --yes remotion browser ensure", env={**os.environ, "PATH": path})
    env = {**os.environ, "BLENDER_BIN": bin_, "BLENDER_ENGINE": engine, "BLENDER_SAMPLES": str(samples),
           "MOTION_CACHE": str(CACHE), "PYTHONPATH": str(SRC), "PATH": f"{venv}/bin:{path}",
           "DOOMSCROLLER_ENV_FILE": "", "VIRTUAL_ENV": str(venv)}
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
            "fps=1,scale=216:384,tile=8x5", "-frames:v", "1", "-q:v", "4", str(out / "sheet.jpg")])


OUT.mkdir(exist_ok=True)
subprocess.run("nvidia-smi --query-gpu=name,memory.total --format=csv,noheader", shell=True)
unpack()
bin_ = blender()
print(f"@@setup {time.time() - started:.0f} s", flush=True)
if sys.argv[1] == "probe":
    try:  # which OpenGL Eevee would get headless: the NVIDIA driver's EGL, or a software fallback
        gl = subprocess.run([bin_, "-b", "--factory-startup", "--python-expr", "import gpu; print('@@GL', gpu.platform.vendor_get(), "
                             "gpu.platform.renderer_get(), gpu.platform.backend_type_get())"],
                            capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
        print("\n".join(l for l in (gl.stdout + gl.stderr).splitlines() if "@@GL" in l or "rror" in l)[-800:])
    except subprocess.TimeoutExpired:
        print("@@GL timed out")
    # Eevee is left out: headless on Colab it gets no GPU EGL surface and falls back to ~290 s a frame.
    probe(bin_, (("cycles", (720, 1280), 16, False), ("cycles", (1080, 1920), 32, False))[:1 if "720" in sys.argv else 2])
elif sys.argv[1] == "bench":  # what a Cycles frame's time goes on: one street and one room beat, toggled
    from app.motion import film3d

    script = json.loads((SRC / "app/motion/blender/samples/story3d_steps_en.json").read_text())
    film = film3d.plan(script, [(i * 4.5, i * 4.5 + 0.1, (i + 1) * 4.5) for i in range(8)], [], 30, duration=36)
    film["beats"] = [film["beats"][0], film["beats"][1]]
    for beat in film["beats"]:
        beat["shots"] = beat["shots"][:2]
        for shot in beat["shots"]:
            shot["end"] = shot["start"] + 2
    hdri = film3d._hdris(CACHE, {"street", "room"})
    res = {}
    for key, extra in (("base", {}), ("no_mb", {"motion_blur": False}), ("no_dof", {"dof": False}),
                       ("no_hdri", {"hdri": {}}), ("bare", {"motion_blur": False, "dof": False, "hdri": {}}),
                       ("bare_s4", {"motion_blur": False, "dof": False, "hdri": {}, "samples": 4})):
        frames = OUT / f"bench_{key}"
        job = {**film, "engine": "cycles", "samples": 8, "size": [540, 960], "budget_sec_per_frame": 99,
               "frames": str(frames), "hdri": hdri, "model_dirs": [str(d) for d in film3d.MODEL_DIRS], **extra}
        path = OUT / f"bench_{key}.json"
        path.write_text(json.dumps(job))
        rc = blend(bin_, path, OUT / f"bench_{key}.log", 300)
        rep = json.loads((frames / "render.json").read_text()) if (frames / "render.json").is_file() else {}
        res[key] = {"rc": rc, "sec_per_frame": [s["sec_per_frame"] for s in rep.get("shots", [])]}
        print("@@bench", key, res[key], flush=True)
        (OUT / "bench.json").write_text(json.dumps(res, indent=1))
    sheet(sorted((OUT / "bench_base").glob("*.png")), OUT / "sheet_bench.jpg", cols=8)
elif sys.argv[1] == "smoke":  # every place and shot once, tiny, on whatever device there is (a free CPU kernel)
    probe(bin_, (("cycles", (180, 320), 8, True),))
else:
    render(bin_, sys.argv[2].split(","), sys.argv[3], int(sys.argv[4]))
print(f"@@total {time.time() - started:.0f} s", flush=True)
