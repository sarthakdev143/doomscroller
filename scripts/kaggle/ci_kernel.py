"""The doomscroller-ci kernel: runs on Kaggle (CPU, internet on), pushed by scripts/kaggle_ci.py. docs/kaggle.md.

Unpacks the repo from the doomscroller-src dataset, checks it is the expected commit, installs ffmpeg, Node and
requirements-saas.txt (which includes requirements.txt) into a venv, runs the regression gate and writes
/kaggle/working/summary.json. Always exits 0 so the summary and logs are saved even when a step fails.
"""
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

EXPECTED = "__COMMIT__"  # filled in by scripts/kaggle_ci.py
NODE_URL = "https://nodejs.org/dist/v22.12.0/node-v22.12.0-linux-x64.tar.xz"
INPUT, OUT, SRC, VENV = Path("/kaggle/input"), Path("/kaggle/working"), Path("/tmp/src"), Path("/tmp/venv")
NODE_CHECK = (
    "import pathlib, re, subprocess, tempfile; from app.review_ui import PAGE; "
    "blocks = re.findall(r'<script[^>]*>([\\s\\S]*?)</script>', PAGE); assert blocks, 'no inline <script>'; "
    "d = pathlib.Path(tempfile.mkdtemp()); "
    "[((p := d / f'panel_{i}.js').write_text(b, encoding='utf-8'), subprocess.run(['node', '--check', str(p)], "
    "check=True)) for i, b in enumerate(blocks)]"
)

started = time.time()
steps = []


def run(name, cmd, cwd=None, env=None, shell=False):
    t = time.time()
    log = OUT / f"{name}.log"
    with log.open("w", encoding="utf-8") as fh:
        rc = subprocess.run(cmd, cwd=cwd, env=env, shell=shell, stdout=fh, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL).returncode
    tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
    steps.append({"name": name, "rc": rc, "seconds": round(time.time() - t, 1), "tail": tail})
    print(f"[{name}] rc={rc} {steps[-1]['seconds']}s", flush=True)
    return rc


def unpack():
    """src.bin is a git bundle of a depth-1 clone (scripts/kaggle_ci.py); .git/shallow lets git accept it."""
    bundle = next(INPUT.rglob("src.bin"))
    subprocess.run(["git", "init", "-q", str(SRC)], check=True)
    (SRC / ".git" / "shallow").write_text(EXPECTED + "\n")
    subprocess.run(["git", "-C", str(SRC), "fetch", "-q", str(bundle), "ci:refs/heads/ci"], check=True)
    subprocess.run(["git", "-C", str(SRC), "checkout", "-q", "ci"], check=True)
    return subprocess.check_output(["git", "-C", str(SRC), "rev-parse", "HEAD"], text=True).strip()


def pytest_counts():
    junit = OUT / "junit.xml"
    if not junit.exists():
        return None
    root = ET.parse(junit).getroot()
    suite = root if root.tag == "testsuite" else root.find("testsuite")
    counts = {k: int(suite.get(k, 0)) for k in ("tests", "failures", "errors", "skipped")}
    counts["passed"] = counts["tests"] - counts["failures"] - counts["errors"] - counts["skipped"]
    counts["failed_tests"] = [f"{c.get('classname')}::{c.get('name')}" for c in suite.iter("testcase")
                              if c.find("failure") is not None or c.find("error") is not None][:100]
    return counts


summary = {"expected_commit": EXPECTED, "python": platform.python_version()}
try:
    summary["commit"] = unpack()
    if summary["commit"] != EXPECTED:
        raise SystemExit(f"dataset has {summary['commit']}, expected {EXPECTED}: the new version is not attached yet")
    if not shutil.which("ffmpeg"):
        run("apt_ffmpeg", "apt-get update -qq && apt-get install -y -qq --no-install-recommends ffmpeg", shell=True)
    if not shutil.which("node"):
        run("node_install", f"curl -fsSL {NODE_URL} | tar -xJ -C /tmp && ln -sfn /tmp/node-v22.12.0-linux-x64 /tmp/node",
            shell=True)
        os.environ["PATH"] = "/tmp/node/bin:" + os.environ["PATH"]
    # Kaggle's own python (3.13) has no working ensurepip and a sitecustomize on PYTHONPATH, so uv builds a clean
    # 3.12 venv (the version the SaaS CI job uses).
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update(DOOMSCROLLER_ENV_FILE="", USE_MOCK="true", VIRTUAL_ENV=str(VENV), PATH=f"{VENV}/bin:" + env["PATH"])
    if run("venv", f"{sys.executable} -m pip install -q uv && uv venv -q --python 3.12 {VENV}", shell=True, env=env) \
            or run("pip", ["uv", "pip", "install", "--python", f"{VENV}/bin/python", "-r", "requirements-saas.txt",
                           "pytest"], cwd=SRC, env=env):
        raise SystemExit("could not build the venv; see venv.log and pip.log")
    py = str(VENV / "bin" / "python")
    run("node_check", [py, "-c", NODE_CHECK], cwd=SRC, env=env)
    run("doctor", [py, "scripts/doctor.py", "--fix"], cwd=SRC, env=env)  # a fresh checkout has no .env or DB yet
    run("final_audit", [py, "scripts/final_audit.py", "--offline"], cwd=SRC, env=env)
    run("pytest", [py, "-m", "pytest", "-q", "-m", "not slow", "-p", "no:cacheprovider",
                   f"--junitxml={OUT / 'junit.xml'}"], cwd=SRC, env=env)
except BaseException as exc:  # noqa: BLE001 - the summary must still be written
    summary["error"] = f"{type(exc).__name__}: {exc}"

summary["steps"] = steps
summary["pytest"] = pytest_counts()
summary["ok"] = "error" not in summary and bool(steps) and all(s["rc"] == 0 for s in steps)
summary["seconds"] = round(time.time() - started, 1)
(OUT / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
print(json.dumps({k: v for k, v in summary.items() if k != "steps"}, indent=2))
