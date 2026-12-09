"""Run one Python script on a rented Colab GPU and bring its outputs back, never leaving a machine running.
docs/kaggle.md ("Colab GPU jobs").

    python scripts/colab_job.py job.py --gpu L4 --upload shots.json --upload a.jpg --env HF_TOKEN \
        --download out/results.json --download out/clip.mp4 --out C:/tmp/job --max-minutes 90

Needs the Colab CLI (`google-colab-cli`), signed in; `--colab` or $COLAB_CLI points at colab.exe when it is not on PATH.
`--env NAME=VALUE` sets a variable for the job; `--env NAME` copies it from this environment, so a secret never sits
on a command line. One machine at a time: it refuses to start while the account has any Colab assignment.

1. `colab new` (L4 by default: 2.7 units/h; T4 ~1.3; G4 96 GB ~9.6, only for jobs that need > 24 GB).
2. Uploads the script and every --upload file to /content/<name>.
3. Starts the script detached on the VM (`python -u`, log in /content/job.log, exit code in /content/job.rc), so a
   dropped connection does not kill the job; polls every 150 s with short execs and prints the log tail.
4. Downloads every --download path (relative to /content) into --out.
5. Always: `colab stop`, releases every remaining assignment, prints `colab usage`. Exit code = the job's.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

POLL_SECONDS = 150
SESSION = "job"


def colab_cli(explicit: str | None) -> Path:
    found = explicit or os.environ.get("COLAB_CLI") or shutil.which("colab")
    if not found or not Path(found).is_file():
        sys.exit("colab CLI not found: pip install google-colab-cli, or pass --colab PATH")
    return Path(found)


def job_env(items: list[str]) -> dict:
    env = {}
    for item in items:
        name, sep, value = item.partition("=")
        if not sep:
            if name not in os.environ:
                sys.exit(f"--env {name}: not set in this environment")
            value = os.environ[name]
        env[name] = value
    return env


def start_code(script: str, args: list[str], env: dict) -> str:
    # job.pid guards against a retried exec starting the job twice; job.rc appears when the script ends.
    return f"""
import json, os, subprocess
if not os.path.exists('/content/job.pid'):
    p = subprocess.Popen(['sh', '-c', 'python -u "$0" "$@"; echo $? > /content/job.rc', '/content/{script}',
                          *json.loads({json.dumps(args)!r})], cwd='/content', stdout=open('/content/job.log', 'w'),
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         env={{**os.environ, **json.loads({json.dumps(env)!r})}}, start_new_session=True)
    open('/content/job.pid', 'w').write(str(p.pid))
"""


POLL_CODE = """
import os
log = open('/content/job.log', errors='replace').read().splitlines() if os.path.exists('/content/job.log') else []
print('\\n'.join(log[-8:]))
print('@@RC', open('/content/job.rc').read().strip() if os.path.exists('/content/job.rc') else 'running')
"""


class Colab:
    def __init__(self, exe: Path):
        self.exe = exe
        self.python = exe.with_name("python.exe" if exe.suffix == ".exe" else "python")
        self.env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}  # its progress bars crash cp1252

    def run(self, *args: str, code: str | None = None, timeout: float = 900) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([str(self.exe), *args], input=code, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", env=self.env, timeout=timeout,
                                  stdin=None if code is not None else subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(args, 1, "", "timed out")

    def remote(self, code: str, tries: int = 4) -> str:
        """Run a short snippet on the VM; a fresh VM sometimes drops the first exec, so retry."""
        for _ in range(tries):
            out = self.run("exec", "-s", SESSION, "--timeout", "120", code=code + "\nprint('@@OK')",
                           timeout=240)  # a VM that is gone must not hang a poll for 15 minutes
            if "@@OK" in out.stdout:
                return out.stdout
            time.sleep(20)
        raise RuntimeError(f"exec kept failing: {out.stdout[-300:]}{out.stderr[-300:]}")

    def assignments(self) -> int:
        out = subprocess.run([str(self.python), "-c", "from colab_cli.common import state; "
                              "print(len(state.client.list_assignments()))"], capture_output=True, text=True,
                             env=self.env, stdin=subprocess.DEVNULL)
        return int(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip().isdigit() else -1

    def teardown(self) -> None:
        self.run("stop", "-s", SESSION, timeout=300)
        subprocess.run([str(self.python), "-c", "from colab_cli.common import state; c = state.client; "
                        "[c.unassign(a.endpoint) for a in c.list_assignments()]"], env=self.env,
                       stdin=subprocess.DEVNULL)
        print(self.run("usage", timeout=120).stdout.strip())


def rc_of(poll_output: str) -> int | None:
    for line in poll_output.splitlines():
        if line.startswith("@@RC "):
            value = line.split(None, 1)[1]
            return int(value) if value.lstrip("-").isdigit() else None
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("script", type=Path)
    ap.add_argument("args", nargs="*", help="passed to the script")
    ap.add_argument("--gpu", default="L4", help="CPU, T4, L4, G4, A100 or H100 (default L4)")
    ap.add_argument("--upload", action="append", default=[], type=Path)
    ap.add_argument("--download", action="append", default=[], help="path relative to /content")
    ap.add_argument("--env", action="append", default=[], help="NAME=VALUE, or NAME to copy it from here")
    ap.add_argument("--out", type=Path, default=Path("colab-out"))
    ap.add_argument("--max-minutes", type=float, default=60)
    ap.add_argument("--colab", help="path to the colab CLI")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(errors="replace")  # a VM log line a Windows console cannot encode must not end the job
    for path in [a.script, *a.upload]:
        if not path.is_file():
            sys.exit(f"not a file: {path}")
    env = job_env(a.env)
    cli = Colab(colab_cli(a.colab))
    if cli.assignments() != 0:
        sys.exit("a Colab machine is already assigned (or the CLI is not signed in): one machine at a time")
    started, rc = time.time(), 1
    try:
        accel = [] if a.gpu.upper() == "CPU" else ["--gpu", a.gpu]  # CPU: the cheap runtime for builds and checks
        if cli.run("new", "-s", SESSION, *accel, timeout=900).returncode:
            raise RuntimeError(f"could not get a {a.gpu}")
        for path in [a.script, *a.upload]:
            cli.run("upload", "-s", SESSION, str(path), f"/content/{path.name}")
        names = [p.name for p in [a.script, *a.upload]]
        if "@@MISSING []" not in cli.remote(f"import os; print('@@MISSING', [n for n in {names!r} "
                                            f"if not os.path.exists('/content/' + n)])"):
            raise RuntimeError("upload failed")
        cli.remote(start_code(a.script.name, a.args, env))
        while True:
            time.sleep(POLL_SECONDS)
            poll = cli.remote(POLL_CODE)
            minutes = (time.time() - started) / 60
            print(f"--- {minutes:.0f} min\n" + "\n".join(l for l in poll.splitlines() if not l.startswith("@@")),
                  flush=True)
            done = rc_of(poll)
            if done is not None:
                rc = done
                break
            if minutes > a.max_minutes:
                print(f"stopping: over --max-minutes {a.max_minutes}")
                break
        a.out.mkdir(parents=True, exist_ok=True)
        cli.run("download", "-s", SESSION, "/content/job.log", str(a.out / "job.log"))
        for rel in a.download:
            local = a.out / rel
            local.parent.mkdir(parents=True, exist_ok=True)
            for _ in range(3):
                cli.run("download", "-s", SESSION, f"/content/{rel}", str(local))
                if local.is_file():
                    break
                time.sleep(10)
            else:
                print(f"could not download {rel}")
    except (RuntimeError, KeyboardInterrupt) as exc:
        print(f"error: {exc}")
    finally:
        cli.teardown()
        print(f"total {time.time() - started:.0f} s; outputs in {a.out}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
