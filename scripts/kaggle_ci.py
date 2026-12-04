"""Run the regression gate on Kaggle's free CPU instead of GitHub Actions or the laptop. docs/kaggle.md.

    python scripts/kaggle_ci.py                 # HEAD
    python scripts/kaggle_ci.py --commit team/x # any commit-ish

Needs the kaggle CLI (pip install kaggle, 2.x reads KAGGLE_API_TOKEN) and KAGGLE_API_TOKEN in the environment or in
.env.saas (this checkout's, else the main checkout's when run from a worktree). The token is passed to the CLI through
its environment, never printed or put on a command line.

1. A git bundle of the commit (depth 1) becomes a new version of the private dataset <user>/doomscroller-src, with a
   COMMIT file; waits until Kaggle serves it.
2. Pushes the private kernel <user>/doomscroller-ci (scripts/kaggle/ci_kernel.py with the commit filled in), which
   starts a run; refuses if a run of it is already queued or running.
3. Polls every 150 s, downloads the output and prints summary.json. Exit code 0 only when every step passed.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
USER = os.environ.get("KAGGLE_USERNAME", "doomscrollerofficial")
DATASET, KERNEL = f"{USER}/doomscroller-src", f"{USER}/doomscroller-ci"
POLL_SECONDS = 150


def git(*args: str) -> str:
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()


def token_env() -> dict:
    env = dict(os.environ)
    if not env.get("KAGGLE_API_TOKEN"):
        main = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")).parent
        for path in (ROOT / ".env.saas", main / ".env.saas"):
            if path.is_file() and dotenv_values(path).get("KAGGLE_API_TOKEN"):
                env["KAGGLE_API_TOKEN"] = dotenv_values(path)["KAGGLE_API_TOKEN"]
                break
        else:
            sys.exit("KAGGLE_API_TOKEN is not set and no .env.saas has it")
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def kaggle(env: dict, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run([sys.executable, "-m", "kaggle", *args], env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    if check and proc.returncode:
        sys.exit(f"kaggle {' '.join(args)} failed:\n{proc.stdout}{proc.stderr}")
    return proc


def kernel_state(env: dict) -> str:
    out = kaggle(env, "kernels", "status", KERNEL, check=False)
    text = (out.stdout + out.stderr).lower()
    for state in ("complete", "error", "cancel", "running", "queued"):
        if state in text:
            return state
    return "unknown"


def upload_source(env: dict, sha: str, work: Path) -> None:
    data = work / "dataset"
    data.mkdir()
    # A bundle of a depth-1 clone, not `git archive`: some tests read `git rev-parse HEAD`. Named .bin because Kaggle
    # tries to unpack anything that looks like an archive and then never finishes creating the dataset.
    shallow = work / "shallow"
    for args in (["init", "-q", str(shallow)], ["-C", str(shallow), "fetch", "-q", "--depth", "1", str(ROOT), sha],
                 ["-C", str(shallow), "update-ref", "refs/heads/ci", sha],
                 ["-C", str(shallow), "bundle", "create", "-q", str(data / "src.bin"), "ci"]):
        subprocess.run(["git", *args], check=True, stdin=subprocess.DEVNULL)
    (data / "COMMIT").write_text(sha, encoding="utf-8")
    (data / "dataset-metadata.json").write_text(json.dumps(
        {"title": "doomscroller-src", "id": DATASET, "licenses": [{"name": "other"}]}), encoding="utf-8")
    exists = kaggle(env, "datasets", "status", DATASET, check=False).returncode == 0
    if exists:
        kaggle(env, "datasets", "version", "-p", str(data), "-m", sha, "--dir-mode", "skip")
    else:
        kaggle(env, "datasets", "create", "-p", str(data), "--dir-mode", "skip")  # private unless --public
    probe = work / "probe"
    for _ in range(40):  # "ready" can still mean the previous version, so wait for this commit's COMMIT file
        time.sleep(15)
        kaggle(env, "datasets", "download", DATASET, "-f", "COMMIT", "-p", str(probe), "-o", check=False)
        if (probe / "COMMIT").is_file() and (probe / "COMMIT").read_text(encoding="utf-8").strip() == sha:
            return
    sys.exit(f"{DATASET} is still processing after 10 minutes")


def push_kernel(env: dict, sha: str, work: Path) -> None:
    kdir = work / "kernel"
    kdir.mkdir()
    code = (ROOT / "scripts" / "kaggle" / "ci_kernel.py").read_text(encoding="utf-8")
    (kdir / "ci_kernel.py").write_text(code.replace("__COMMIT__", sha, 1), encoding="utf-8")
    (kdir / "kernel-metadata.json").write_text(json.dumps({
        "id": KERNEL, "title": "doomscroller-ci", "code_file": "ci_kernel.py", "language": "python",
        "kernel_type": "script", "is_private": True, "enable_gpu": False, "enable_internet": True,
        "dataset_sources": [DATASET], "competition_sources": [], "kernel_sources": []}), encoding="utf-8")
    kaggle(env, "kernels", "push", "-p", str(kdir))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--commit", default="HEAD")
    ap.add_argument("--out", type=Path, help="where to save the kernel output (default: a temp folder)")
    args = ap.parse_args()
    sha = git("rev-parse", args.commit)
    env = token_env()
    if kernel_state(env) in ("running", "queued"):
        sys.exit(f"{KERNEL} is already running; one Kaggle session at a time")
    started = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        print(f"uploading {sha[:12]} to {DATASET}", flush=True)
        upload_source(env, sha, Path(tmp))
        print(f"pushing {KERNEL}", flush=True)
        push_kernel(env, sha, Path(tmp))
    time.sleep(30)
    while (state := kernel_state(env)) in ("running", "queued", "unknown"):
        print(f"{state} after {int(time.time() - started)} s", flush=True)
        time.sleep(POLL_SECONDS)
    out = args.out or Path(tempfile.gettempdir()) / f"kaggle-ci-{sha[:12]}"
    out.mkdir(parents=True, exist_ok=True)
    kaggle(env, "kernels", "output", KERNEL, "-p", str(out), "-o")
    summary_path = out / "summary.json"
    if not summary_path.is_file():
        print(f"kernel ended {state} without summary.json; logs in {out}")
        return 1
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    for step in summary.get("steps", []):
        print(f"{'ok  ' if step['rc'] == 0 else 'FAIL'} {step['name']:<12} {step['seconds']:>7}s")
    print(json.dumps({k: summary.get(k) for k in ("commit", "ok", "error", "pytest", "seconds")}, indent=2))
    print(f"wall time {int(time.time() - started)} s; output in {out}")
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
