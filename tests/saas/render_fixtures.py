"""Shared pieces for the remote-render tests: a fake GitHub (httpx.MockTransport), the `gha` fixture that turns the
backend on against it, and job helpers. Nothing here reaches the network."""
from __future__ import annotations

import itertools
import json
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

URL = "https://www.youtube.com/watch?v=abc123"
TARGETS = ["acct-a/render-1", "acct-a/render-2", "acct-b/render-3"]
CODE_REF = "a" * 40


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeGitHub:
    """Enough of the Actions REST API for the dispatcher and the monitor, with failure injection."""

    def __init__(self):
        self.runs: dict[str, list[dict]] = {}
        self.dispatches: list[dict] = []
        self.calls: list[tuple[str, str, str]] = []  # (method, path, token)
        self.dispatch_fail: dict[str, tuple[int, dict, dict]] = {}  # target -> (status, body, headers)
        self.list_fail: dict[str, tuple[int, dict, dict]] = {}
        self.bad_tokens: set[str] = set()  # 401 everywhere
        self.blind: dict[str, set[str]] = {}  # token -> targets it gets 404 on
        self.active_extra: dict[str, int] = {}  # target -> queued runs of other workflows
        self.ids = itertools.count(1000)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    @staticmethod
    def _json(status: int, body: object = None, headers: dict | None = None) -> httpx.Response:
        return httpx.Response(status, json=body if body is not None else {}, headers=headers or {})

    def handle(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        path = urlsplit(str(request.url)).path
        query = {k: v[0] for k, v in parse_qs(urlsplit(str(request.url)).query).items()}
        self.calls.append((request.method, path, token))
        if token in self.bad_tokens:
            return self._json(401, {"message": "Bad credentials"})
        parts = path.strip("/").split("/")
        if parts[0] != "repos" or len(parts) < 3:
            return self._json(404, {"message": "Not Found"})
        target = f"{parts[1]}/{parts[2]}"
        if target in self.blind.get(token, set()):
            return self._json(404, {"message": "Not Found"})
        rest = parts[3:]
        if rest[:1] == ["commits"]:
            return self._json(200, {"sha": rest[1]})
        if rest[:3] == ["actions", "workflows", "render.yml"] and rest[3:] == ["dispatches"]:
            if target in self.dispatch_fail:
                status, body, headers = self.dispatch_fail[target]
                return self._json(status, body, headers)
            body = json.loads(request.content or b"{}")
            self.dispatches.append({"target": target, **body})
            run = {"id": next(self.ids), "status": "queued", "conclusion": None,
                   "display_title": f"render {body['inputs']['corr']}",
                   "html_url": f"https://github.com/{target}/actions/runs/x", "created_at": _now(), "updated_at": _now(),
                   "run_started_at": None}
            self.runs.setdefault(target, []).append(run)
            return httpx.Response(204)
        if rest[:3] == ["actions", "workflows", "render.yml"] and rest[3:] == ["runs"]:
            if target in self.list_fail:
                status, body, headers = self.list_fail[target]
                return self._json(status, body, headers)
            runs = list(reversed(self.runs.get(target, [])))
            return self._json(200, {"total_count": len(runs), "workflow_runs": runs})
        if rest[:2] == ["actions", "runs"] and len(rest) == 2:
            status = query.get("status")
            n = sum(1 for r in self.runs.get(target, []) if r["status"] == status)
            if status == "queued":
                n += self.active_extra.get(target, 0)
            return self._json(200, {"total_count": n, "workflow_runs": []})
        if rest[:2] == ["actions", "runs"] and rest[3:] == ["cancel"]:
            for r in self.runs.get(target, []):
                if str(r["id"]) == rest[2]:
                    if r["status"] == "completed":
                        return self._json(409, {"message": "Cannot cancel a workflow run that is completed."})
                    r.update(status="completed", conclusion="cancelled", updated_at=_now())
                    return self._json(202, {})
            return self._json(404, {"message": "Not Found"})
        return self._json(404, {"message": "Not Found"})

    # ---- helpers for tests --------------------------------------------------------------------
    def run_for(self, corr: str) -> dict:
        for runs in self.runs.values():
            for r in runs:
                if r["display_title"].endswith(corr):
                    return r
        raise KeyError(corr)


@pytest.fixture()
def sources(monkeypatch, core):
    """Public DNS and a stubbed yt-dlp for job creation (as in test_jobs_lifecycle)."""
    from saas.jobs import probe, ssrf

    monkeypatch.setattr(ssrf, "resolve_host", lambda host, port: ["142.250.190.78"])
    meta = {"title": "Talk", "duration_s": 300.0, "thumbnail": None, "webpage_url": URL, "extractor": "Youtube",
            "uploader": "x"}
    monkeypatch.setattr(probe, "ytdlp_metadata", lambda url: (ssrf.validate_url(url), dict(meta))[1])
    monkeypatch.setattr(core, "job_heartbeat_s", 3600)
    return meta


@pytest.fixture()
def gha(monkeypatch, core):
    """The gha backend on, against a FakeGitHub."""
    from saas.render import dispatcher, github
    from saas.render.config import render_settings

    fake = FakeGitHub()
    for name, value in {"render_backend": "gha", "gha_targets": ",".join(TARGETS), "gha_token": "tok1,tok2",
                        "gha_code_ref": CODE_REF, "gha_code_repo": "owner/doomscroller",
                        "render_app_url": "https://app.example", "gha_account_cap": 15, "gha_overflow": "wait",
                        "gha_pickup_minutes": 15, "gha_run_timeout_minutes": 150, "render_part_mb": 90}.items():
        monkeypatch.setattr(render_settings, name, value)
    github.reset_state()
    dispatcher._code_check.clear()
    client = github.GitHub(render_settings.gha_token, "https://api.github.test", transport=fake.transport())
    monkeypatch.setattr(dispatcher, "client_factory", lambda: client)
    yield fake
    github.reset_state()


def worker(engine=None):
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker

    return Worker(engine=engine or MockEngine())


def create_job(client, h, **opts) -> dict:
    r = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 2, **opts}}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def dispatch_of(db, job_id: str):
    from saas.models.render import RenderDispatch

    db.expire_all()
    return (db.query(RenderDispatch).filter(RenderDispatch.job_id == job_id)
            .order_by(RenderDispatch.created_at.desc()).first())


def bearer_for(db, job_id: str) -> dict:
    """The job token the runner would find inside its sealed ticket."""
    from saas.render import tokens

    d = dispatch_of(db, job_id)
    return {"Authorization": f"Bearer {tokens.mint_job_token(d.id, job_id, d.token_exp)}"}
