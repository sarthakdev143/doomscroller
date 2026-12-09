"""Render story3d Shorts on the cheapest adequate GPU (docs/saas/motion-blender.md, "Compute").

    python scripts/story3d_render.py whale,steps                 # non-urgent: Kaggle's free T4 first
    python scripts/story3d_render.py whale --urgent              # skip Kaggle's queue: Colab T4, then L4
    python scripts/story3d_render.py whale --samples 24 --out DIR

Members of the render-gpu pools, cheapest per finished Short first (measured, docs/saas/motion-blender.md): Kaggle
T4 (free weekly quota, often an hour's queue), Colab L4 (2.73 units/h but ~3x a T4's speed: ~1.0 unit a Short),
Colab T4 (~1.3 units/h, ~1.5 units a Short; the fallback when the L4 is capped or unavailable). The shared balancer (app/balance.py) keeps a
daily soft cap of GPU minutes per member (DEFAULT_CAPS "render-gpu:*"); every job records the minutes it took, so a
burst spills over to the next member instead of draining the Colab reserve. Set BALANCE_STATE_FILE so the minutes
persist between runs. One machine at a time: colab_job.py refuses while any Colab machine is assigned, and a Kaggle
kernel already queued or running is waited for, never doubled.

The job (scripts/colab/story3d_job.py) runs the whole pipeline on the GPU machine for each sample in
app/motion/blender/samples and brings back <name>/<name>.mp4, report.json and sheet.jpg.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from app import balance  # noqa: E402

# (member, compute units per hour), cheapest per Short first: an L4 Short took 22 min, a T4 one ~70. Never G4.
MEMBERS = [("kaggle-t4", 0.0), ("colab-l4", 2.73), ("colab-t4", 1.3)]
COLAB = os.environ.get("COLAB_CLI", r"C:\Users\umesh\AppData\Local\Temp\opencode\colabvenv\Scripts\colab.exe")
KERNEL, DATASET = "doomscrollerofficial/doomscroller-story3d", "doomscrollerofficial/doomscroller-story3d-src"
ASSETS = "doomscrollerofficial/doomscroller-story3d-assets"  # filled by the job's smoke mode


def choose(urgent: bool) -> str | None:
    """The first member, cheapest first, whose daily GPU-minute cap is not reached; Kaggle only when not urgent."""
    for member, _ in MEMBERS:
        if urgent and member.startswith("kaggle"):
            continue
        if balance.pick(f"render-gpu:{member}", [member]):
            return member
    return None


def src_tar(dest: Path) -> Path:
    subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar.gz", "-o", str(dest), "HEAD", "app",
                    "requirements.txt", "requirements-local-stt.txt"], check=True, stdin=subprocess.DEVNULL)
    return dest


def downloads(names: list[str]) -> list[str]:
    return [f"out/{n}/{f}" for n in names for f in (f"{n}.mp4", "report.json", "sheet.jpg", "audio.json", "critic.json",
                                                     "strips.jpg")]


def ai_env() -> list[str]:
    """The AI chain's settings (for the job's vision critic), copied from the checkout's env files into this process
    so colab_job.py can pass them by name; a value is never printed."""
    from dotenv import dotenv_values
    from kaggle_ci import git
    main = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")).parent
    names = set()
    for path in (main / ".env", main / ".env.saas"):
        for k, v in (dotenv_values(path) if path.is_file() else {}).items():
            if v and re.match(r"^(CLIP_AI_|GEMINI_|OPENROUTER_|CLOUDFARE_|CLOUDFLARE_|GROQ_)", k):
                os.environ.setdefault(k, v)
                names.add(k)
    return sorted(names)


def run_colab(gpu: str, args: list[str], names: list[str], out: Path, work: Path) -> int:
    # The time limit: ~45-55 min a Short with the critic, after the machine's setup.
    cmd = [sys.executable, str(ROOT / "scripts" / "colab_job.py"), str(ROOT / "scripts" / "colab" / "story3d_job.py"),
           *args, "--gpu", gpu, "--upload", str(src_tar(work / "src.tar.gz")), "--out", str(out),
           "--max-minutes", str(30 + 55 * len(names)), "--colab", COLAB, "--env", "KAGGLE_API_TOKEN"]
    for name in ai_env():
        cmd += ["--env", name]
    for rel in downloads(names):
        cmd += ["--download", rel]
    return subprocess.run(cmd, stdin=subprocess.DEVNULL).returncode


def run_kaggle(args: list[str], names: list[str], out: Path, work: Path) -> int:
    from kaggle_ci import kaggle, token_env

    env = token_env()
    state = lambda: (kaggle(env, "kernels", "status", KERNEL, check=False).stdout or "").lower()  # noqa: E731
    while any(s in state() for s in ("running", "queued")):  # one Kaggle session at a time
        time.sleep(150)
    data = work / "ds"
    data.mkdir()
    src_tar(data / "src.bin")  # .bin: Kaggle tries to unpack anything that looks like an archive
    (data / "dataset-metadata.json").write_text(json.dumps({"title": "doomscroller-story3d-src", "id": DATASET,
                                                            "licenses": [{"name": "other"}]}), encoding="utf-8")
    kaggle(env, "datasets", "version", "-p", str(data), "-m", "story3d", "--dir-mode", "skip")
    time.sleep(90)
    kdir = work / "kernel"
    kdir.mkdir()
    code = (ROOT / "scripts" / "colab" / "story3d_job.py").read_text(encoding="utf-8")
    pre = ("import os, sys\nos.environ.setdefault('JOB_ROOT', '/kaggle/working')\nos.environ.setdefault('SRC_TAR', "
           "[os.path.join(r, f) for r, _, fs in os.walk('/kaggle/input') for f in fs if f == 'src.bin'][0])\n"
           f"sys.argv = [sys.argv[0], *{args!r}]\n")
    (kdir / "story3d.py").write_text(pre + code, encoding="utf-8")
    (kdir / "kernel-metadata.json").write_text(json.dumps({
        "id": KERNEL, "title": "doomscroller-story3d", "code_file": "story3d.py", "language": "python",
        "kernel_type": "script", "is_private": True, "enable_gpu": True, "enable_internet": True,
        "dataset_sources": [DATASET, ASSETS], "competition_sources": [], "kernel_sources": []}), encoding="utf-8")
    kaggle(env, "kernels", "push", "-p", str(kdir), "--accelerator", "NvidiaTeslaT4")
    time.sleep(60)
    while any(s in (st := state()) for s in ("running", "queued")):
        print(st.strip(), flush=True)
        time.sleep(150)
    kaggle(env, "kernels", "output", KERNEL, "-p", str(out), "-o", check=False)
    return 0 if all((out / rel).is_file() for rel in downloads(names)[::4]) else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", help="comma-separated samples: whale, steps")
    ap.add_argument("--samples", type=int, default=16)
    ap.add_argument("--urgent", action="store_true", help="skip Kaggle (its free T4 queue can take an hour)")
    ap.add_argument("--out", type=Path, default=Path(tempfile.gettempdir()) / "story3d")
    a = ap.parse_args()
    names = a.names.split(",")
    member = choose(a.urgent)
    if member is None:
        sys.exit("every render-gpu member is at its daily cap; try tomorrow or raise BALANCE_CAPS")
    rate = dict(MEMBERS)[member]
    args = ["render", a.names, str(a.samples)]
    from kaggle_ci import token_env
    os.environ["KAGGLE_API_TOKEN"] = token_env()["KAGGLE_API_TOKEN"]  # the job pulls the asset cache with it
    print(f"rendering {a.names} on {member} ({rate} units/h)", flush=True)
    started = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        rc = (run_kaggle(args, names, a.out, Path(tmp)) if member.startswith("kaggle") else
              run_colab(member.split("-")[1].upper(), args, names, a.out, Path(tmp)))
    minutes = (time.time() - started) / 60
    balance.record(f"render-gpu:{member}", member, units=minutes)
    print(json.dumps({"member": member, "rc": rc, "gpu_minutes": round(minutes, 1),
                      "units": round(minutes / 60 * rate, 2), "per_short_units": round(minutes / 60 * rate / len(names), 2)}))
    return rc


if __name__ == "__main__":
    sys.exit(main())
