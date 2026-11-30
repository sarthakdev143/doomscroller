"""Give the off-site backups their token (saas/jobs/offsite.py): the website's BACKUP_TOKEN secret and the app's
SAAS_OFFSITE_BACKUP_TOKEN, the same value in both. Never prints it.

    .venv-saas\\Scripts\\python.exe scripts\\offsite_backup_setup.py [--env-file <path to .env.saas>] [--new]

Reuses the token already in the env file (so running it again changes nothing), or makes one (64 hex characters;
--new replaces it). Sets the Pages secret first, piped to `wrangler pages secret put` on stdin, and writes the env
file only once Cloudflare took it. A Pages secret applies from the site's next deploy (scripts/deploy_site.ps1), and
the app reads the env file when it starts. Needs edge/node_modules (cd edge; npm ci) and `npx wrangler login`.
"""
from __future__ import annotations

import argparse
import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "SAAS_OFFSITE_BACKUP_TOKEN"
PROJECT = "doomscroller-studio"


def current(env: Path) -> str:
    if not env.is_file():
        return ""
    for line in env.read_bytes().decode("utf-8-sig").splitlines():
        m = re.match(rf"\s*(?:export\s+)?{NAME}\s*=\s*(\S*)\s*$", line)
        if m:
            return m.group(1).strip("'\"")
    return ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--env-file", default=str(ROOT / ".env.saas"))
    ap.add_argument("--new", action="store_true", help="make a new token even if the env file has one")
    args = ap.parse_args(argv)
    env = Path(args.env_file).resolve()
    if env.name == ".env":
        raise SystemExit("refusing the owner's .env; give the app's .env.saas")
    if not env.is_file():
        raise SystemExit(f"no env file at {env}")
    token = "" if args.new else current(env)
    reused = len(token) >= 32
    if not reused:
        token = secrets.token_hex(32)
    wrangler = ROOT / "edge" / "node_modules" / "wrangler" / "bin" / "wrangler.js"
    node = shutil.which("node")
    if not wrangler.is_file() or not node:
        raise SystemExit("needs node and edge/node_modules (cd edge; npm ci)")
    print(f"[1/2] Setting the website's BACKUP_TOKEN secret ({'the token already in' if reused else 'a new token for'} "
          f"{env.name})", flush=True)
    # The value goes in on stdin, never on the command line (which other processes can read).
    r = subprocess.run([node, str(wrangler), "pages", "secret", "put", "BACKUP_TOKEN", "--project-name", PROJECT],
                       cwd=str(ROOT / "edge"), input=token + "\n", capture_output=True, timeout=180,
                       encoding="utf-8", errors="replace")  # wrangler prints emoji; a cp1252 decode would lose it all
    out = ((r.stdout or "") + (r.stderr or "")).replace(token, "[hidden]")
    if r.returncode != 0:
        print(out[-2000:], file=sys.stderr)
        raise SystemExit(f"wrangler failed (exit {r.returncode}); the env file was not changed")
    print("      done" if "Success" in out or "Uploaded" in out else "      wrangler accepted it", flush=True)
    if reused:
        print(f"[2/2] {env.name} already has this token", flush=True)
    else:
        print(f"[2/2] Writing {NAME} into {env.name}", flush=True)
        raw = env.read_bytes().decode("utf-8-sig")
        nl = "\r\n" if "\r\n" in raw else "\n"
        lines = [ln for ln in raw.splitlines() if not re.match(rf"\s*(?:export\s+)?{NAME}\s*=", ln)]
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ["# Off-site database backups: the website's BACKUP_TOKEN (scripts/offsite_backup_setup.py).",
                  f"{NAME}={token}"]
        tmp = env.with_name(f"{env.name}.{os.getpid()}.tmp")
        tmp.write_bytes((nl.join(lines) + nl).encode("utf-8"))
        os.replace(tmp, env)
    print("Next: deploy the site (scripts/deploy_site.ps1) so the secret applies, then restart the app.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
