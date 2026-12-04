"""Motion lab on the render repos (docs/saas/motion-ai.md, "Where it runs"): one Short per GitHub Actions run, inside
hard limits, because those repos also render customers' jobs.

    python scripts/motion_lab.py install                    # write .github/workflows/motion-lab.yml to each repo
    python scripts/motion_lab.py dispatch NAME [--mode probe|story --topic T --lang en --voice V] [--wait]
                                         [--on REPO --reuse RUN_ID]  # re-render from that run's pictures
    python scripts/motion_lab.py status                     # motion-lab runs per repo
    python scripts/motion_lab.py fetch NAME DIR             # the newest finished run's artifact for NAME
    python scripts/motion_lab.py run ...                    # on the runner (motion-lab.yml calls it)

Limits, enforced here before every dispatch (and one run per repo by the workflow's own concurrency group):
at most RUNNING_MAX motion-lab runs at once across the repos, PER_HOUR dispatches an hour, SPACING_S between two
dispatches, never a repo that already has one queued or running; the repo is the least used one in the shared
balancer's "motion-lab" pool. `--wait` checks again every 5 minutes (no faster). The render account's classic token
(GITHUB_PAT_CLASSIC in the dev .env) is read with python-dotenv and handed to gh as GH_TOKEN, never printed.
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

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

REPOS = ("doomscroller-ops/render-1", "doomscroller-ops/render-2", "doomscroller-ops/render-3")
WORKFLOW = "motion-lab.yml"
TEMPLATE = ROOT / "render" / "gha" / "motion-lab.yml"
RUNNING_MAX, PER_HOUR, SPACING_S, POLL_S = 2, 6, 120, 300
# Story runs a UTC day that draw pictures: each spends at most 14 Cloudflare pictures (~1,400 of the account's 10,000
# free Neurons, which the customers' text routes share), so three a day stay under ~42% of the free tier. A re-render
# that reuses a run's pictures (--reuse) is not counted: it draws only what the review rejects again (at most 3).
STORY_PER_DAY = 3
STATE = Path.home() / ".doomscroller" / "motion-lab.json"  # dispatch times (the balancer's file sits beside it)
_ACTIVE = ("queued", "in_progress", "waiting", "requested", "pending")


def _dev_env() -> Path:
    """The dev checkout's .env (the worktrees share one git dir; the .env lives beside it)."""
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=str(ROOT),
                            capture_output=True, text=True).stdout.strip()
    return Path(os.environ.get("MOTION_LAB_ENV_FILE") or (Path(common).parent / ".env" if common else ROOT / ".env"))


def _gh():
    from dotenv import dotenv_values

    token = str(dotenv_values(_dev_env()).get("GITHUB_PAT_CLASSIC") or "")
    if not token:
        raise SystemExit("GITHUB_PAT_CLASSIC is not set in the dev .env")
    env = {**os.environ, "GH_TOKEN": token}

    def runner(args, **kw):
        return subprocess.run(args, env=env, **kw)

    from scripts.gha_render_setup import Gh
    return Gh(runner)


def _runs(gh, repo: str) -> list[dict]:
    proc = gh.run(["run", "list", "--repo", repo, "--workflow", WORKFLOW, "--limit", "20",
                   "--json", "databaseId,displayTitle,status,conclusion,createdAt,url"], check=False)
    try:
        return json.loads(proc.stdout or "[]")
    except ValueError:
        return []


def _log() -> list[list]:
    """[[time, mode], ...] of the dispatches of the last day."""
    try:
        return [[float(t), str(m)] for t, m in json.loads(STATE.read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        return []


def blocked(log: list[list], running: dict[str, int], now: float, mode: str = "probe") -> str:
    """Why a dispatch must wait now, or "" when it may go."""
    times = [t for t, _ in log]
    recent = [t for t in times if now - t < 3600]
    today = time.strftime("%Y-%m-%d", time.gmtime(now))
    stories = sum(1 for t, m in log if m == "story" and time.strftime("%Y-%m-%d", time.gmtime(t)) == today)
    if mode == "story" and stories >= STORY_PER_DAY:
        return f"{stories} story runs today (at most {STORY_PER_DAY} a UTC day)"
    if sum(running.values()) >= RUNNING_MAX:
        return f"{sum(running.values())} motion-lab runs are active (at most {RUNNING_MAX})"
    if len(recent) >= PER_HOUR:
        return f"{len(recent)} dispatches in the last hour (at most {PER_HOUR})"
    if recent and now - max(recent) < SPACING_S:
        return f"the last dispatch was {int(now - max(recent))} s ago (at least {SPACING_S} s apart)"
    if all(running.get(r, 0) for r in REPOS):
        return "every repo has a motion-lab run"
    return ""


def dispatch(a) -> int:
    gh = _gh()
    STATE.parent.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("BALANCE_STATE_FILE", str(STATE.with_name("motion-lab-balance.json")))
    from app import balance

    while True:
        running = {r: sum(1 for x in _runs(gh, r) if x.get("status") in _ACTIVE) for r in REPOS}
        why = blocked(_log(), running, time.time(), "rerender" if a.reuse else a.mode)
        if not why:
            break
        if not a.wait:
            print(f"not dispatched: {why}")
            return 2
        print(f"waiting: {why}", flush=True)
        time.sleep(POLL_S)
    if a.on and running.get(a.on):
        print(f"not dispatched: {a.on} has a motion-lab run")
        return 2
    repo = a.on or balance.pick("motion-lab", [r for r in REPOS if not running[r]])
    branch = json.loads(gh.run(["api", f"repos/{repo}"]).stdout).get("default_branch") or "main"
    gh.run(["workflow", "run", WORKFLOW, "--repo", repo, "--ref", branch, "-f", f"code_ref={a.code_ref}",
            "-f", f"mode={a.mode}", "-f", f"name={a.name}", "-f", f"topic={a.topic}", "-f", f"lang={a.lang}",
            "-f", f"voice={a.voice}", "-f", f"reuse_run={a.reuse}"])
    balance.record("motion-lab", repo)
    STATE.write_text(json.dumps([e for e in _log() if time.time() - e[0] < 86400] + [[time.time(), "rerender" if a.reuse else a.mode]]),
                     encoding="utf-8")
    print(f"dispatched {a.name} ({a.mode}) to {repo}")
    return 0


def status(_a) -> int:
    gh = _gh()
    for repo in REPOS:
        for r in _runs(gh, repo)[:5]:
            print(f"{repo} {r['databaseId']} {r['displayTitle']} {r['status']} {r.get('conclusion') or ''} {r['createdAt']}")
    return 0


def fetch(a) -> int:
    gh = _gh()
    done = [(r["createdAt"], repo, r) for repo in REPOS for r in _runs(gh, repo)
            if r.get("status") == "completed" and r.get("displayTitle", "").endswith(f" {a.name}")]
    if not done:
        print(f"no finished run for {a.name}")
        return 2
    _, repo, run = max(done, key=lambda x: x[0])
    out = Path(a.dir)
    shutil.rmtree(out, ignore_errors=True)
    gh.run(["run", "download", str(run["databaseId"]), "--repo", repo, "-n", f"motion-lab-{a.name}", "-D", str(out)])
    print(f"{run['conclusion']}: {run['url']} -> {out}")
    return 0


def install(_a) -> int:
    from scripts.gha_render_setup import put_file

    gh = _gh()
    content = TEMPLATE.read_bytes()
    for repo in REPOS:
        branch = json.loads(gh.run(["api", f"repos/{repo}"]).stdout).get("default_branch") or "main"
        print(repo)
        put_file(gh, repo, branch, f".github/workflows/{WORKFLOW}", content, "motion-lab workflow (doomscroller)")
    return 0


def run(a) -> int:
    """On the runner: the repo's settings into the environment (as run_job does for render.yml), then the probe or
    one story Short into a.out."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("run_job", ROOT / "render" / "gha" / "run_job.py")
    rj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rj)
    rj.drop_empty(os.environ)
    rj.apply_env(os.environ.pop("RENDER_ENV", ""), os.environ)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    if a.mode == "probe":
        from app.motion import images
        print(json.dumps(images.probe(out / "probe"), indent=1))
        return 0
    from app.motion import pipeline

    sample = ROOT / "app" / "motion" / "samples" / f"story_{a.name}.json"
    target = out / a.name
    target.mkdir(parents=True, exist_ok=True)
    if sample.is_file() and not (target / "script.json").is_file():
        shutil.copy(sample, target / "script.json")
    video = pipeline.render("story", a.topic, a.lang, "dramatic", target, a.voice)
    subprocess.run([sys.executable, str(ROOT / "scripts" / "motion_compare.py"), str(target / "row.jpg"),
                    f"OURS|{a.name}={video}"], check=False, stdin=subprocess.DEVNULL)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("install")
    sub.add_parser("status")
    f = sub.add_parser("fetch")
    f.add_argument("name")
    f.add_argument("dir")
    for name in ("dispatch", "run"):
        s = sub.add_parser(name)
        if name == "dispatch":
            s.add_argument("name")
            s.add_argument("--code-ref", default="team/motion-ai")
            s.add_argument("--wait", action="store_true")
            s.add_argument("--reuse", default="", help="a run id whose script and pictures to reuse (needs --on)")
            s.add_argument("--on", default="", choices=("", *REPOS), help="the repo (the reused run's)")
        else:
            s.add_argument("--name", required=True)
            s.add_argument("--out", required=True)
        s.add_argument("--mode", choices=("probe", "story"), default="probe")
        s.add_argument("--topic", default="")
        s.add_argument("--lang", default="en")
        s.add_argument("--voice", default="am_fenrir")
    a = p.parse_args(argv)
    return {"install": install, "dispatch": dispatch, "status": status, "fetch": fetch, "run": run}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
