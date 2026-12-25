"""A small GitHub REST client for dispatching render runs, with token failover and rate-limit backoff.

Tokens (`SAAS_GHA_TOKEN`, comma-separated) are tried in order, like app/apikeys.py:
* 401 marks a token refused everywhere for 30 minutes and the next one is tried.
* 403 and 404 can mean "this token cannot see that repo" (a token of another account, a fine-grained token not
  granted the repo), so they mark the token refused for that target only and the next one is tried. Only when every
  token is refused does the target get the error.
* A rate limit (429, or 403 with `x-ratelimit-remaining: 0`, `Retry-After`, or GitHub's "secondary rate limit"
  wording) never counts as a blocked account. That token rests until GitHub's reset or Retry-After, the call
  raises `rate_limited`, and nothing is retried in a loop, because hammering after a secondary limit is what gets
  an account flagged.
* 422 is a workflow problem (no workflow_dispatch trigger, unknown ref, workflow disabled), the same for any token.

Nothing here logs or returns a token: `GitHubError.message` holds the status and GitHub's own message only.
"""
from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Optional

import httpx

log = logging.getLogger("saas.render.github")

_SPLIT = re.compile(r"[\s,;|]+")
REFUSED_S = 30 * 60
ACTIVE_STATUSES = ("queued", "in_progress", "waiting", "requested", "pending")


class GitHubError(Exception):
    """kind: auth | forbidden | not_found | invalid | rate_limited | server | network | config"""

    def __init__(self, kind: str, message: str, *, status: Optional[int] = None, retry_after: Optional[float] = None):
        super().__init__(message)
        self.kind = kind
        self.message = message[:300]
        self.status = status
        self.retry_after = retry_after

    @property
    def blocks_target(self) -> bool:
        """The target cannot take work until someone fixes it (as opposed to a passing outage or a rate limit)."""
        return self.kind in ("auth", "forbidden", "not_found", "invalid", "config")


def parse_tokens(raw: object) -> list[str]:
    text = str(raw or "").strip().strip("\"'")
    out: list[str] = []
    for part in _SPLIT.split(text):
        part = part.strip().strip("\"'")
        if part and part not in out:
            out.append(part)
    return out


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


class _TokenState:
    """Process-wide memory of refused and resting tokens (by digest, never the token itself)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.refused: dict[str, float] = {}  # digest -> until (refused for every target)
        self.refused_for: dict[tuple[str, str], float] = {}  # (digest, target) -> until
        self.resting: dict[str, float] = {}  # digest -> until (rate limited)

    def reset(self) -> None:
        with self.lock:
            self.refused.clear()
            self.refused_for.clear()
            self.resting.clear()


STATE = _TokenState()


def reset_state() -> None:
    STATE.reset()


def _retry_after(resp: httpx.Response, now: float) -> float:
    ra = resp.headers.get("retry-after")
    if ra:
        try:
            return max(5.0, min(3600.0, float(ra)))
        except ValueError:
            pass
    reset = resp.headers.get("x-ratelimit-reset")
    if reset and resp.headers.get("x-ratelimit-remaining") == "0":
        try:
            return max(5.0, min(3600.0, float(reset) - now + 1))
        except ValueError:
            pass
    return 60.0


def _message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        text = str(body.get("message") or "") if isinstance(body, dict) else ""
    except ValueError:
        text = ""
    return f"HTTP {resp.status_code}" + (f": {text[:200]}" if text else "")


def is_rate_limited(resp: httpx.Response) -> bool:
    if resp.status_code == 429:
        return True
    if resp.status_code != 403:
        return False
    if resp.headers.get("x-ratelimit-remaining") == "0" or resp.headers.get("retry-after"):
        return True
    return any(w in _message(resp).lower() for w in ("rate limit", "abuse detection"))


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class GitHub:
    def __init__(self, tokens: object, api_base: str = "https://api.github.com", *, timeout: float = 20.0,
                 transport: Optional[httpx.BaseTransport] = None, clock=time.time):
        self.tokens = parse_tokens(tokens)
        self.api_base = api_base.rstrip("/")
        self.clock = clock
        self.http = httpx.Client(timeout=timeout, transport=transport, follow_redirects=False,
                                 headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                                          "User-Agent": "doomscroller-render"})

    def close(self) -> None:
        self.http.close()

    # ---- token choice -----------------------------------------------------------------------------

    def _candidates(self, target: str) -> tuple[list[str], float]:
        """Tokens to try for this target, freshest first, and the soonest a resting token wakes (0 if none rest)."""
        now = self.clock()
        fresh, refused, wake = [], [], 0.0
        with STATE.lock:
            for t in self.tokens:
                d = _digest(t)
                rest = STATE.resting.get(d, 0.0)
                if rest > now:
                    wake = rest if not wake else min(wake, rest)
                    continue
                if STATE.refused.get(d, 0.0) > now or STATE.refused_for.get((d, target.lower()), 0.0) > now:
                    refused.append(t)
                else:
                    fresh.append(t)
        return fresh + refused, wake

    def resting_until(self) -> float:
        """When the first token can be used again, if every token is resting; 0 otherwise."""
        now = self.clock()
        with STATE.lock:
            rests = [STATE.resting.get(_digest(t), 0.0) for t in self.tokens]
        return min(rests) if rests and all(r > now for r in rests) else 0.0

    def request(self, method: str, target: str, path: str, *, json: Optional[dict] = None,
                params: Optional[dict] = None) -> httpx.Response:
        if not self.tokens:
            raise GitHubError("config", "no GitHub token configured (SAAS_GHA_TOKEN)")
        tokens, wake = self._candidates(target)
        if not tokens:
            raise GitHubError("rate_limited", "every GitHub token is resting after a rate limit",
                              retry_after=max(5.0, wake - self.clock()))
        last: Optional[GitHubError] = None
        for n, token in enumerate(tokens, 1):
            try:
                resp = self.http.request(method, f"{self.api_base}{path}", json=json, params=params,
                                         headers={"Authorization": f"Bearer {token}"})
            except httpx.HTTPError as exc:
                raise GitHubError("network", f"GitHub unreachable: {type(exc).__name__}") from None
            now = self.clock()
            d = _digest(token)
            if resp.status_code < 400:
                with STATE.lock:
                    STATE.refused.pop(d, None)
                    STATE.refused_for.pop((d, target.lower()), None)
                return resp
            if is_rate_limited(resp):
                wait = _retry_after(resp, now)
                with STATE.lock:
                    STATE.resting[d] = now + wait
                log.warning("GitHub rate limit on token %d of %d for %s; resting %.0fs", n, len(self.tokens), target, wait)
                raise GitHubError("rate_limited", _message(resp), status=resp.status_code, retry_after=wait)
            if resp.status_code == 401:
                with STATE.lock:
                    STATE.refused[d] = now + REFUSED_S
                last = GitHubError("auth", f"token rejected ({_message(resp)})", status=401)
                continue
            if resp.status_code in (403, 404):
                with STATE.lock:
                    STATE.refused_for[(d, target.lower())] = now + REFUSED_S
                kind = "forbidden" if resp.status_code == 403 else "not_found"
                last = GitHubError(kind, _message(resp), status=resp.status_code)
                continue
            if resp.status_code == 422:
                raise GitHubError("invalid", _message(resp), status=422)
            if resp.status_code == 409:
                raise GitHubError("conflict", _message(resp), status=409)
            raise GitHubError("server", _message(resp), status=resp.status_code)
        assert last is not None
        raise last

    # ---- endpoints --------------------------------------------------------------------------------

    def dispatch(self, target: str, workflow: str, ref: str, inputs: dict) -> None:
        # B-S12 (2026-12-25 audit): workflow/ref come from operator env; quote them so a value
        # like "../other" can never walk the path into a different GitHub API endpoint.
        from urllib.parse import quote

        if "/" in workflow or "\\" in workflow or ".." in workflow.split("/"):
            raise GitHubError("invalid", f"workflow name must be a bare .yml/.yaml file name, got {workflow!r}")
        self.request("POST", target, f"/repos/{target}/actions/workflows/{quote(workflow, safe='')}/dispatches",
                     json={"ref": ref, "inputs": inputs})

    def count_active(self, target: str) -> int:
        """Queued plus in-progress runs of the repo (GET /repos/{o}/{r}/actions/runs?status=...)."""
        total = 0
        for status in ("queued", "in_progress"):
            resp = self.request("GET", target, f"/repos/{target}/actions/runs", params={"status": status, "per_page": 1})
            try:
                total += int(resp.json().get("total_count") or 0)
            except (ValueError, AttributeError, TypeError):
                pass
        return total

    def list_runs(self, target: str, workflow: str, since: datetime, *, pages: int = 3) -> list[dict]:
        """This workflow's runs created since `since` (newest first), enough fields to match and judge them."""
        out: list[dict] = []
        for page in range(1, pages + 1):
            resp = self.request("GET", target, f"/repos/{target}/actions/workflows/{workflow}/runs",
                                params={"event": "workflow_dispatch", "per_page": 100, "page": page,
                                        "created": f">={iso(since)}"})
            try:
                runs = resp.json().get("workflow_runs") or []
            except (ValueError, AttributeError):
                runs = []
            for r in runs:
                if isinstance(r, dict):
                    out.append({k: r.get(k) for k in ("id", "status", "conclusion", "display_title", "html_url",
                                                      "created_at", "run_started_at", "updated_at")})
            if len(runs) < 100:
                break
        return out

    def cancel_run(self, target: str, run_id: int) -> bool:
        try:
            self.request("POST", target, f"/repos/{target}/actions/runs/{int(run_id)}/cancel")
            return True
        except GitHubError as exc:
            if exc.kind == "conflict":  # already finished
                return True
            raise

    def commit_exists(self, repo: str, ref: str) -> bool:
        """Whether the (public) code repo has this commit. Asked without a token, so the answer does not depend on
        what the dispatch tokens may see; anything but a clear 404/422 counts as yes."""
        try:
            resp = self.http.get(f"{self.api_base}/repos/{repo}/commits/{ref}")
        except httpx.HTTPError:
            return True
        return resp.status_code not in (404, 422)


def correlation_of(run: dict) -> Optional[str]:
    """The dispatch id in a run's display title (`run-name: render <dispatch id>`)."""
    title = str(run.get("display_title") or "")
    for word in title.split():
        if word.startswith("rd_") and len(word) <= 40:
            return word
    return None
