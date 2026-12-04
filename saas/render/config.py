"""Settings for remote rendering. Kept here rather than in saas/config.py (integrator-owned): same SAAS_ prefix and
the same env file, so they sit in `.env.saas` beside the rest (docs/saas/gha-render.md)."""
from __future__ import annotations

import json
import os
import re

from pydantic_settings import BaseSettings, SettingsConfigDict

_TARGET = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
_REF = re.compile(r"^[0-9a-f]{40}$|^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")


class RenderSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SAAS_",
        env_file=os.environ.get("SAAS_ENV_FILE", ".env.saas") or None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # local: every job renders on this machine (as before). gha: jobs are fetched here and rendered on GitHub
    # Actions runners, falling back to this machine whenever a hand-off fails.
    render_backend: str = "local"
    # Where the runner calls back: the app's public origin (the Cloudflare edge). Empty = SAAS_PUBLIC_URL.
    render_app_url: str = ""
    # Runner uploads: each request stays under Cloudflare's 100 MB request cap.
    render_part_mb: int = 90
    render_max_file_mb: int = 4096
    render_max_job_mb: int = 16384
    render_max_files: int = 2000

    gha_targets: str = ""  # owner/repo list: JSON (["a/r1","b/r2"]) or comma-separated
    gha_token: str = ""  # one or more tokens (comma-separated); later ones are failovers
    gha_workflow: str = "render.yml"
    gha_ref: str = "main"  # the render repos' branch holding the workflow
    # The (public) doomscroller repo the runner checks out, and the commit or tag. The setup script stores the repo in
    # each render repo's RENDER_CODE_REPO variable; the ref travels with every dispatch and must be on GitHub.
    gha_code_repo: str = ""
    gha_code_ref: str = ""
    gha_account_cap: int = 15  # concurrent runs per GitHub account (free accounts get 20)
    gha_pickup_minutes: int = 15  # a run nobody started in this long is cancelled and rendered here
    gha_run_timeout_minutes: int = 150  # keep equal to render.yml's timeout-minutes
    gha_overflow: str = "wait"  # every target at its cap: wait (jobs stay queued) | local (render here)
    gha_poll_s: int = 30  # how often the monitor asks GitHub about runs
    gha_failures_to_disable: int = 3  # consecutive infrastructure failures before a target rests
    gha_disable_minutes: int = 30
    gha_api_base: str = "https://api.github.com"
    gha_timeout_s: float = 20.0

    @property
    def gha_enabled(self) -> bool:
        return self.render_backend.strip().lower() == "gha"

    def target_list(self) -> list[str]:
        return parse_list(self.gha_targets)

    def code_ref_ok(self) -> bool:
        return bool(_REF.match(self.gha_code_ref.strip()))


def parse_list(raw: str) -> list[str]:
    """JSON list or comma/whitespace-separated, like the clipper's list settings; invalid names dropped, order kept."""
    text = (raw or "").strip()
    items: list = []
    if text.startswith("["):
        try:
            items = [str(x) for x in json.loads(text) if isinstance(x, str)]
        except ValueError:
            items = []
    else:
        items = [p for p in re.split(r"[\s,;]+", text) if p]
    out: list[str] = []
    for item in items:
        name = item.strip().strip("/")
        if _TARGET.match(name) and name.lower() not in {o.lower() for o in out}:
            out.append(name)
    return out


def valid_target(name: str) -> bool:
    return bool(_TARGET.match(name or ""))


def running_commit() -> str:
    """The commit this app runs from, or "" when it cannot be read. The runners then render with the very code that
    queued the job; update-live only fast-forwards to commits already on GitHub, so the ref is always there."""
    import subprocess
    from pathlib import Path

    from app.winproc import background_subprocess_kwargs

    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parents[2], timeout=5,
                             capture_output=True, text=True, stdin=subprocess.DEVNULL,
                             **background_subprocess_kwargs(low_priority=False))
    except (OSError, subprocess.SubprocessError):
        return ""
    sha = out.stdout.strip()
    return sha if out.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", sha) else ""


render_settings = RenderSettings()
# SAAS_GHA_CODE_REF unset (it was a by-hand step that went stale on every update): pin the running commit instead.
PINNED_RUNNING_COMMIT = ""
if not render_settings.gha_code_ref.strip():
    render_settings.gha_code_ref = PINNED_RUNNING_COMMIT = running_commit()


def request_cap(path: str) -> int:
    """The security middleware's body cap for /_render/*: a file part plus slack, 1 MB for everything else."""
    if path.endswith("/files"):
        return (max(1, render_settings.render_part_mb) + 2) * 1024 * 1024
    return 1024 * 1024
