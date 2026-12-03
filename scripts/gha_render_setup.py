"""Set up (or bring up to date) the GitHub repos that render doomscroller jobs on Actions. Run by the owner, with
`gh` signed in as the RENDER account (not the account that hosts the doomscroller repo). docs/saas/gha-render.md.

    .venv-saas/Scripts/python.exe scripts/gha_render_setup.py render-acct/render-1 render-acct/render-2 --visibility public
    .venv-saas/Scripts/python.exe scripts/gha_render_setup.py            # the targets in SAAS_GHA_TARGETS
    .venv-saas/Scripts/python.exe scripts/gha_render_setup.py --dry-run  # say what would change, change nothing

For each target, idempotently:
1. creates the repo if it is missing (`--visibility` decides; see below), with a README so it has a branch;
2. writes .github/workflows/render.yml (from render/gha/render.yml) and README.md, only when they differ;
3. sets the secrets: RENDER_TICKET_KEY (derived from SAAS_SECRET_KEY for this repo) and every AI/STT/stock key named
   in render.yml that `.env.saas` has. Values are read here and piped to `gh secret set` on stdin: never printed,
   never on a command line;
4. sets the variables RENDER_CODE_REPO (the doomscroller repo to check out) and RENDER_ENV (the clipper's non-secret
   settings from `.env.saas`: CLIP_* and the like, never SAAS_*, paths or anything that looks like a secret);
5. dispatches a selftest run (ticket opens, ffmpeg, fonts, clipper imports, optionally a ping to the app) and waits
   for it.

Public or private: a public repo's Actions minutes are free and unlimited on GitHub-hosted runners, but its run logs
are public (the runner prints only stage names, percentages and sizes, and the ticket in its inputs is sealed). A
private repo's logs are private, but a free account has 2,000 minutes a month (a 10-minute render is 10 minutes).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parent.parent
os.environ["DOOMSCROLLER_ENV_FILE"] = ""
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

KIT = ROOT / "render" / "gha"
WORKFLOW_PATH = ".github/workflows/render.yml"
# Keep in step with the Render step's env in render/gha/render.yml.
SECRET_NAMES = ("ANTHROPIC_API_KEY", "CLIP_AI_API_KEY", "CLIP_STT_API_KEY", "DEEPGRAM_API_KEY", "SARVAM_API_KEY",
                "PIXABAY_API_KEY", "PEXELS_API_KEY", "GIPHY_API_KEY", "FREESOUND_API_KEY", "OPENAI_API_KEY",
                "GEMINI_API_KEY", "CLOUDFLARE_AI_API_KEY", "OPENROUTER_API_KEY", "CEREBRAS_API_KEY",
                "OPENCODE_API_KEY")
# A secret's name ends in the word (DEEPGRAM_API_KEY, BOT_TOKEN); CLIP_AI_API_MAX_TOKENS is a number, not a secret.
_SECRETISH = re.compile(r"(?:KEYS?|TOKEN|SECRETS?|PASSWORD|PASSWD)$|COOKIE|CREDENTIAL", re.I)
_LOCAL_ONLY = re.compile(r"(_DIR|_PATH|_FILE|_BIN)$")
_NOT_FOR_RUNNERS = ("SAAS_", "GROWTH_", "YOUTUBE_", "TELEGRAM_", "NTFY_", "REVIEW_", "DOOMSCROLLER_", "CLOUDFLARE_")

Runner = Callable[..., subprocess.CompletedProcess]


def env_file_path() -> Optional[Path]:
    name = os.environ.get("SAAS_ENV_FILE", ".env.saas")
    if not name:
        return None
    p = Path(name).expanduser()
    return p if p.is_absolute() else ROOT / p


def read_env_file(path: Optional[Path]) -> dict:
    if path is None or not path.is_file():
        return {}
    if path.resolve() == (ROOT / ".env").resolve():
        raise SystemExit("refusing to read the owner's .env; point SAAS_ENV_FILE at .env.saas")
    from dotenv import dotenv_values

    return {k: v for k, v in dotenv_values(path).items() if v is not None}


def split_env(values: dict) -> tuple[dict, str, list[str]]:
    """(secrets to set, RENDER_ENV text, secret-looking names that are not sent)."""
    secret_values = {k: values[k] for k in SECRET_NAMES if values.get(k)}
    lines, skipped = [], []
    for key, value in sorted(values.items()):
        if key in SECRET_NAMES or key.startswith(_NOT_FOR_RUNNERS) or _LOCAL_ONLY.search(key):
            continue
        if _SECRETISH.search(key):
            skipped.append(key)
            continue
        if "\n" in value or "\r" in value:
            continue
        lines.append(f"{key}={value}")
    return secret_values, "\n".join(lines) + ("\n" if lines else ""), skipped


class Gh:
    def __init__(self, runner: Runner = subprocess.run, *, dry_run: bool = False, say=print):
        self.runner = runner
        self.dry_run = dry_run
        self.say = say

    def run(self, args: list[str], *, stdin: Optional[str] = None, write: bool = False,
            check: bool = True) -> subprocess.CompletedProcess:
        if write and self.dry_run:
            self.say(f"  (dry run) gh {' '.join(a if len(a) < 80 else a[:40] + '...' for a in args)}")
            return subprocess.CompletedProcess(["gh", *args], 0, "", "")
        proc = self.runner(["gh", *args], input=stdin, capture_output=True, text=True, encoding="utf-8")
        if check and proc.returncode != 0:
            # gh's stderr names the failing call; it never contains a value we piped in.
            raise SystemExit(f"gh {args[0]} {args[1] if len(args) > 1 else ''} failed: {(proc.stderr or '').strip()[:400]}")
        return proc

    def api(self, path: str, *, method: str = "GET", fields: Optional[dict] = None, write: bool = False,
            check: bool = True) -> tuple[int, object]:
        args = ["api", "-X", method, path]
        for k, v in (fields or {}).items():
            args += ["-f", f"{k}={v}"]
        proc = self.run(args, write=write, check=False)
        if write and self.dry_run:
            return 200, {}
        try:
            body = json.loads(proc.stdout or "null")
        except ValueError:
            body = None
        if proc.returncode != 0:
            status = 404 if "404" in (proc.stderr or "") or "Not Found" in (proc.stderr or "") else 1
            if check and status != 404:
                raise SystemExit(f"gh api {path} failed: {(proc.stderr or '').strip()[:400]}")
            return status, body
        return 200, body


def ensure_repo(gh: Gh, target: str, visibility: Optional[str]) -> str:
    status, body = gh.api(f"repos/{target}", check=False)
    if status == 200 and isinstance(body, dict):
        gh.say(f"  repo exists ({'private' if body.get('private') else 'public'})")
        return str(body.get("default_branch") or "main")
    if visibility not in ("public", "private"):
        raise SystemExit(f"{target} does not exist: pass --visibility public or --visibility private to create it "
                         "(public: free unlimited minutes, public logs; private: private logs, 2,000 min/month free)")
    gh.say(f"  creating {visibility} repo")
    gh.run(["repo", "create", target, f"--{visibility}", "--add-readme",
            "--description", "doomscroller render runner (workflow only)"], write=True)
    if gh.dry_run:
        return "main"
    for _ in range(10):
        status, body = gh.api(f"repos/{target}", check=False)
        if status == 200 and isinstance(body, dict):
            return str(body.get("default_branch") or "main")
        time.sleep(2)
    raise SystemExit(f"{target} was created but cannot be read back yet; run the script again")


def put_file(gh: Gh, target: str, branch: str, path: str, content: bytes, message: str) -> bool:
    status, body = gh.api(f"repos/{target}/contents/{path}?ref={branch}", check=False)
    fields = {"message": message, "branch": branch, "content": base64.b64encode(content).decode("ascii")}
    if status == 200 and isinstance(body, dict):
        current = base64.b64decode(str(body.get("content") or "").replace("\n", "")) if body.get("content") else b""
        if current == content:
            gh.say(f"  {path}: up to date")
            return False
        fields["sha"] = str(body.get("sha") or "")
    gh.say(f"  {path}: {'updating' if 'sha' in fields else 'adding'}")
    gh.api(f"repos/{target}/contents/{path}", method="PUT", fields=fields, write=True)
    return True


def set_secret(gh: Gh, target: str, name: str, value: str) -> None:
    gh.run(["secret", "set", name, "--repo", target], stdin=value, write=True)
    gh.say(f"  secret {name}: set")


def set_variable(gh: Gh, target: str, name: str, value: str) -> None:
    gh.run(["variable", "set", name, "--repo", target], stdin=value, write=True)
    gh.say(f"  variable {name}: set")


def git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def default_code_repo() -> str:
    url = git("remote", "get-url", "origin")
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", url)
    return m.group(1) if m else ""


def pushed_head() -> str:
    head = git("rev-parse", "HEAD")
    return head if head and git("branch", "-r", "--contains", head) else ""


def selftest(gh: Gh, target: str, branch: str, code_ref: str, ticket: str, *, timeout_s: int = 1200) -> bool:
    corr = f"selftest-{secrets.token_hex(6)}"
    gh.say(f"  selftest dispatch {corr}")
    gh.run(["workflow", "run", "render.yml", "--repo", target, "--ref", branch, "-f", f"corr={corr}", "-f", f"job={corr}",
            "-f", f"ticket={ticket}", "-f", f"code_ref={code_ref}", "-f", "mode=selftest"], write=True)
    if gh.dry_run:
        return True
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        time.sleep(10)
        proc = gh.run(["run", "list", "--repo", target, "--workflow", "render.yml", "--limit", "30",
                       "--json", "databaseId,displayTitle,status,conclusion,url"], check=False)
        try:
            runs = json.loads(proc.stdout or "[]")
        except ValueError:
            runs = []
        run = next((r for r in runs if corr in str(r.get("displayTitle") or "")), None)
        if run and run.get("status") == "completed":
            ok = run.get("conclusion") == "success"
            gh.say(f"  selftest {'passed' if ok else 'FAILED (' + str(run.get('conclusion')) + ')'}: {run.get('url')}")
            return ok
    gh.say("  selftest did not finish in time; look at the repo's Actions tab")
    return False


def main(argv: Optional[list[str]] = None, *, runner: Runner = subprocess.run, say=print) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("targets", nargs="*", help="owner/repo (default: SAAS_GHA_TARGETS)")
    ap.add_argument("--visibility", choices=["public", "private"], help="for repos that must be created")
    ap.add_argument("--code-repo", help="the doomscroller repo runners check out (default: SAAS_GHA_CODE_REPO, then origin)")
    ap.add_argument("--code-ref", help="commit/tag for the selftest (default: SAAS_GHA_CODE_REF, then a pushed HEAD)")
    ap.add_argument("--dry-run", action="store_true", help="read and compare, change nothing")
    ap.add_argument("--no-secrets", action="store_true", help="skip secrets and variables")
    ap.add_argument("--no-verify", action="store_true", help="skip the selftest dispatch")
    ap.add_argument("--ping", action="store_true", help="the selftest also calls the app's /_render/v1/ping")
    args = ap.parse_args(argv)

    env_path = env_file_path()
    if env_path is not None:
        os.environ["SAAS_ENV_FILE"] = str(env_path)
    values = read_env_file(env_path)
    from saas.render.config import parse_list

    targets = parse_list(" ".join(args.targets)) if args.targets else parse_list(
        os.environ.get("SAAS_GHA_TARGETS") or values.get("SAAS_GHA_TARGETS", ""))
    if not targets:
        raise SystemExit("no targets: pass owner/repo names or set SAAS_GHA_TARGETS in .env.saas")
    if shutil.which("gh") is None and runner is subprocess.run:
        raise SystemExit("the GitHub CLI (gh) is not installed: https://cli.github.com, then `gh auth login` as the "
                         "render account and `gh auth refresh -s workflow`")
    gh = Gh(runner, dry_run=args.dry_run, say=say)
    auth = gh.run(["auth", "status"], check=False)
    if auth.returncode != 0:
        raise SystemExit("gh is not signed in: `gh auth login` as the render account, then `gh auth refresh -s workflow`")

    from saas.config import settings as saas_settings
    from saas.render import tokens

    # Every ticket key derives from it: an ephemeral dev key would make every RENDER_TICKET_KEY wrong after a restart.
    if len(saas_settings.secret_key or "") < 32:
        raise SystemExit("SAAS_SECRET_KEY (32+ characters) must be set in the SaaS env file: "
                         "scripts/saas_manage.py init-prod")

    code_repo = args.code_repo or os.environ.get("SAAS_GHA_CODE_REPO") or values.get("SAAS_GHA_CODE_REPO") \
        or default_code_repo()
    code_ref = args.code_ref or os.environ.get("SAAS_GHA_CODE_REF") or values.get("SAAS_GHA_CODE_REF") or pushed_head()
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", code_repo or ""):
        raise SystemExit("cannot tell which doomscroller repo runners should check out: pass --code-repo owner/repo")
    secret_values, render_env, skipped = split_env(values)
    workflow = (KIT / "render.yml").read_bytes()
    readme = (KIT / "README.md").read_bytes()
    app_url = (os.environ.get("SAAS_RENDER_APP_URL") or values.get("SAAS_RENDER_APP_URL") or
               os.environ.get("SAAS_PUBLIC_URL") or values.get("SAAS_PUBLIC_URL") or "").rstrip("/")

    say(f"code: {code_repo}@{code_ref or '(no pushed commit: set SAAS_GHA_CODE_REF)'}")
    say(f"secrets from {env_path.name if env_path else 'nowhere'}: "
        f"{', '.join(sorted(secret_values)) or 'none'} (+ RENDER_TICKET_KEY)")
    say(f"RENDER_ENV: {', '.join(line.split('=', 1)[0] for line in render_env.splitlines()) or 'empty'}")
    if skipped:
        say(f"not sent (look like secrets, not in render.yml): {', '.join(skipped)}")
    failed = []
    for target in targets:
        say(f"{target}:")
        branch = ensure_repo(gh, target, args.visibility)
        put_file(gh, target, branch, WORKFLOW_PATH, workflow, "doomscroller render workflow")
        put_file(gh, target, branch, "README.md", readme, "doomscroller render runner")
        if not args.no_secrets:
            set_secret(gh, target, "RENDER_TICKET_KEY", tokens.ticket_key_secret(target))
            for name, value in sorted(secret_values.items()):
                set_secret(gh, target, name, value)
            set_variable(gh, target, "RENDER_CODE_REPO", code_repo)
            set_variable(gh, target, "RENDER_ENV", render_env or "# none\n")
        if args.no_verify:
            continue
        if not code_ref:
            say("  selftest skipped: no pushed commit to run (set SAAS_GHA_CODE_REF)")
            continue
        payload = {"v": 1, "m": "selftest", "n": secrets.token_hex(6)}
        if args.ping and app_url:
            payload.update({"u": app_url, "t": tokens.mint_selftest_token(3600)})
        if not selftest(gh, target, branch, code_ref, tokens.seal_ticket(target, payload)):
            failed.append(target)
        if branch != (os.environ.get("SAAS_GHA_REF") or values.get("SAAS_GHA_REF") or "main"):
            say(f"  note: the default branch is {branch}: set SAAS_GHA_REF={branch}")

    say("")
    say("In .env.saas (then restart scripts/saas_serve.py):")
    say("  SAAS_RENDER_BACKEND=gha")
    say(f"  SAAS_GHA_TARGETS={','.join(targets)}")
    say("  SAAS_GHA_TOKEN=<a token of the render account: fine-grained, these repos only, Actions read+write>")
    say(f"  SAAS_GHA_CODE_REPO={code_repo}")
    say(f"  SAAS_GHA_CODE_REF={code_ref or '<a commit of the code the app runs, pushed to GitHub>'}")
    if failed:
        say(f"selftest failed on: {', '.join(failed)}")
        return 1
    return 0



if __name__ == "__main__":
    raise SystemExit(main())
