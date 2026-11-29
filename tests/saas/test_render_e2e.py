"""End to end: a job claimed by the worker is handed off, then render/gha/run_job.py (the runner's own code, with a
stubbed clipper) opens the sealed ticket, downloads the source and brand assets, renders, uploads in parts and
posts the result through the real app (TestClient). Also: a job failure, an infrastructure failure that falls back
to a local render, a capability mismatch, a cancel mid-render, a stale runner after a fallback, and the selftest."""
from __future__ import annotations

import importlib.util
import io
import os
from contextlib import nullcontext
from pathlib import Path

import pytest

from core_fixtures import core, csrf, login, make_user  # noqa: F401
from render_fixtures import create_job, dispatch_of, gha, sources, worker  # noqa: F401

RUN_JOB = Path(__file__).resolve().parents[2] / "render" / "gha" / "run_job.py"
CAPS = {"ai": True, "vision": True, "deepgram": True, "whisper": False, "sarvam": False, "stock": False, "giphy": False}


@pytest.fixture(scope="module")
def rj():
    spec = importlib.util.spec_from_file_location("render_run_job", RUN_JOB)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ClipError(Exception):  # what app.clipper.standalone raises, by name and shape
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def stub_clipper(calls: list, *, fail=None, big: int = 0, on_rendering=None):
    from saas.jobs import engine

    def clip(source, out_dir, **kw):
        calls.append({"source": source, "bytes": Path(source).read_bytes(), **kw})
        for stage, p in (("fetching", 0.02), ("transcribing", 0.15), ("selecting", 0.3), ("rendering", 0.4)):
            kw["on_stage"](stage, p)
        if on_rendering:
            on_rendering()
            kw["on_stage"]("rendering", 0.6)
        if fail is not None:
            raise fail
        out = Path(out_dir)
        clips = []
        for i in range(kw["count"]):
            video = out / f"clip_{i + 1:02d}_{i * 60}_{i * 60 + 30}.mp4"
            video.write_bytes(engine._MOCK_MP4 + (os.urandom(big) if i == 0 else b"") + bytes([i]))
            thumb = video.with_suffix(".jpg")
            thumb.write_bytes(engine._MOCK_JPG)
            manifest, excerpt = engine._mock_bundle(video, 30.0, options={"memes": True},
                                                    watermark_text=kw["watermark_text"], logo_path=kw["logo_path"])
            clips.append({"path": str(video), "thumbnail_path": str(thumb), "duration_s": 30.0, "start_s": i * 60.0,
                          "end_s": i * 60.0 + 30, "title": f"Runner clip {i + 1}", "description": "made remotely",
                          "hashtags": ["#shorts"], "score": 0.8, "language": "en", "memes_used": [f"m{i}"],
                          "manifest_path": str(manifest), "source_excerpt_path": str(excerpt)})
        kw["on_stage"]("done", 1.0)
        return {"source": {"title": kw["prepared"].get("title"), "duration_s": 300.0, "author": ""}, "clips": clips,
                "warnings": [], "meter": {"wall_seconds": 2.0, "render": {"calls": 2.0}, "download": {}}}

    return clip


def _handed(client, saas_db, email, **opts):
    make_user(saas_db, email, plan="studio", credits=50)
    h = login(client, email)
    job = create_job(client, h, **opts)
    worker().run_one()
    return job, h


def _ticket(gha, job_id):
    from saas.render import tokens

    sent = next(d for d in gha.dispatches if d["inputs"]["job"] == job_id)
    return sent["inputs"]["ticket"], sent["target"], tokens.ticket_key_secret(sent["target"])


def _run(rj, client, gha, job_id, tmp_path, *, clipper, caps=None):
    ticket, target, key = _ticket(gha, job_id)
    out = io.StringIO()
    rc = rj.run(ticket=ticket, key=key, repo=target, environ={}, http_factory=lambda url: nullcontext(client),
                clipper=clipper, capabilities=lambda: dict(caps or CAPS), workspace_root=tmp_path,
                say=rj.Say(out), sleep=lambda s: None)
    return rc, out.getvalue()


def test_runner_renders_uploads_and_the_job_settles(rj, client, core, saas_db, sources, gha, tmp_path, monkeypatch):
    from saas.billing import ledger
    from saas.jobs import storage
    from saas.models.core import User
    from saas.models.jobs import Clip
    from saas.render.config import render_settings

    monkeypatch.setattr(render_settings, "render_part_mb", 1)  # force several parts for the big clip
    job, h = _handed(client, saas_db, "e2e@example.com")
    calls: list = []
    rc, log = _run(rj, client, gha, job["id"], tmp_path, clipper=stub_clipper(calls, big=int(2.5 * 1024 * 1024)))
    assert rc == 0, log
    d = dispatch_of(saas_db, job["id"])
    assert d.state == "done"
    src = storage.resolve(d.source_path)
    assert calls[0]["bytes"].startswith(b"\x00\x00\x00\x18ftyp")  # the laptop's fetched source, downloaded
    assert calls[0]["prepared"]["title"] == "Mock source" and calls[0]["count"] == 2
    assert calls[0]["brand_name"] is None
    body = client.get(f"/api/jobs/{job['id']}", headers=h).json()
    assert body["status"] == "done" and len(body["clips"]) == 2 and body["credits_charged"] == 5
    assert body["source"]["title"] == "Talk" or body["source"]["title"]
    saas_db.expire_all()
    clips = saas_db.query(Clip).filter(Clip.job_id == job["id"]).order_by(Clip.idx).all()
    out_dir = storage.job_dir(clips[0].user_id, job["id"]) / "out"
    for c in clips:
        assert storage.resolve(c.path).is_file() and storage.within(storage.resolve(c.path), out_dir)
        assert storage.resolve(c.manifest_path).is_file() and storage.resolve(c.source_path).is_file()
        assert (out_dir / f"{Path(c.path).stem}_assets" / "meme_0.gif").is_file()  # the editor's bundle came too
    assert storage.resolve(clips[0].path).stat().st_size > 2.5 * 1024 * 1024
    assert client.get(f"/api/clips/{clips[0].id}/video", headers=h).status_code == 200
    assert not (storage.job_dir(clips[0].user_id, job["id"]) / "work").exists()  # inputs released
    assert src is None or not src.exists()
    u = saas_db.query(User).filter(User.email == "e2e@example.com").one()
    assert ledger.balance(saas_db, u.id) == 45
    for secret in ("Mock source", "Runner clip", "app.example", "rt1."):
        assert secret not in log  # the runner never prints titles, the address or the token
    assert not list(tmp_path.glob("render-*"))  # workspace removed


def test_runner_logs_mask_the_token_under_actions(rj, client, core, saas_db, sources, gha, tmp_path):
    job, _ = _handed(client, saas_db, "mask@example.com")
    ticket, target, key = _ticket(gha, job["id"])
    out = io.StringIO()
    rc = rj.run(ticket=ticket, key=key, repo=target, environ={"GITHUB_ACTIONS": "true"},
                http_factory=lambda url: nullcontext(client), clipper=stub_clipper([]),
                capabilities=lambda: dict(CAPS), workspace_root=tmp_path, say=rj.Say(out), sleep=lambda s: None)
    lines = out.getvalue().splitlines()
    assert rc == 0
    assert lines[0].startswith("::add-mask::rt1.") and lines[1] == "::add-mask::https://app.example"
    assert all("rt1." not in line for line in lines[3:])


def test_a_job_failure_fails_the_job_and_returns_credits(rj, client, core, saas_db, sources, gha, tmp_path):
    job, h = _handed(client, saas_db, "nm@example.com")
    rc, _ = _run(rj, client, gha, job["id"], tmp_path,
                 clipper=stub_clipper([], fail=ClipError("no_moments", "no usable moments were found in this video")))
    assert rc == 0
    body = client.get(f"/api/jobs/{job['id']}", headers=h).json()
    assert body["status"] == "failed" and body["error"]["code"] == "no_moments" and body["credits_charged"] == 0
    assert dispatch_of(saas_db, job["id"]).state == "failed"


def test_an_infrastructure_failure_renders_here_instead(rj, client, core, saas_db, sources, gha, tmp_path):
    from saas.jobs.engine import MockEngine
    from saas.render import dispatcher

    job, h = _handed(client, saas_db, "inf@example.com")
    rc, log = _run(rj, client, gha, job["id"], tmp_path, clipper=stub_clipper([], fail=RuntimeError("ffmpeg died")))
    assert rc == 1 and "runner crashed: RuntimeError" in log and "ffmpeg died" not in log
    d = dispatch_of(saas_db, job["id"])
    assert d.state == "fallback" and "runner_crashed" in d.reason
    eng = MockEngine()
    assert dispatcher.run_fallback(worker(eng))
    assert client.get(f"/api/jobs/{job['id']}", headers=h).json()["status"] == "done"


def test_a_runner_without_the_laptops_keys_refuses(rj, client, core, saas_db, sources, gha, tmp_path):
    job, _ = _handed(client, saas_db, "caps@example.com")
    calls: list = []
    rc, log = _run(rj, client, gha, job["id"], tmp_path, clipper=stub_clipper(calls),
                   caps={**CAPS, "deepgram": False})
    assert rc == 0 and not calls and "missing_capability" in log
    d = dispatch_of(saas_db, job["id"])
    assert d.state == "fallback" and "missing_capability" in d.reason


def test_a_cancel_mid_render_stops_the_runner(rj, client, core, saas_db, sources, gha, tmp_path):
    from saas.render.monitor import Monitor

    job, h = _handed(client, saas_db, "cn@example.com")

    def cancel():
        client.post(f"/api/jobs/{job['id']}/cancel", headers={**h, **csrf(client)})

    rc, log = _run(rj, client, gha, job["id"], tmp_path, clipper=stub_clipper([], on_rendering=cancel))
    assert rc == 0 and "canceled" in log
    Monitor(holder="t").tick()
    assert client.get(f"/api/jobs/{job['id']}", headers=h).json()["status"] == "canceled"


def test_a_stale_runner_cannot_land_a_result_after_a_fallback(rj, client, core, saas_db, sources, gha, tmp_path):
    from saas.jobs import storage
    from saas.render import dispatcher

    job, h = _handed(client, saas_db, "stale@example.com")

    def taken_back():
        d = dispatch_of(saas_db, job["id"])
        assert dispatcher.to_fallback(saas_db, d, "not_picked_up")

    rc, log = _run(rj, client, gha, job["id"], tmp_path, clipper=stub_clipper([], on_rendering=taken_back))
    assert rc == 0 and "stopped" in log
    d = dispatch_of(saas_db, job["id"])
    assert d.state == "fallback"
    assert not (storage.job_dir(d.user_id, job["id"]) / "out").exists() or \
        not any((storage.job_dir(d.user_id, job["id"]) / "out").iterdir())


def test_selftest_checks_the_ticket_tools_and_app(rj, client, tmp_path, monkeypatch):
    from saas.render import tokens

    target = "acct-a/render-1"
    ticket = tokens.seal_ticket(target, {"v": 1, "m": "selftest", "n": "x", "u": "https://app.example",
                                         "t": tokens.mint_selftest_token(60)})
    monkeypatch.setattr(rj.shutil, "which", lambda name: f"/usr/bin/{name}")
    out = io.StringIO()
    rc = rj.run(ticket=ticket, key=tokens.ticket_key_secret(target), repo=target, environ={},
                http_factory=lambda url: nullcontext(client), capabilities=lambda: dict(CAPS), say=rj.Say(out))
    assert rc == 0 and "app ping: ok" in out.getvalue() and "selftest passed" in out.getvalue()
    bad = rj.run(ticket=ticket, key=tokens.ticket_key_secret("acct-a/other"), repo=target, environ={},
                 say=rj.Say(io.StringIO()))
    assert bad == 2  # another repo's key opens nothing


def test_render_env_never_sets_dangerous_names(rj):
    env = {"CLIP_AI_API_KEY": "from-secret"}
    applied = rj.apply_env("CLIP_AI_BACKEND=api\nCLIP_AI_API_KEY=nope\nSAAS_SECRET_KEY=x\nENABLE_PUBLISH=true\n"
                           "CLIP_MUSIC_DIR=C:/owner\nexport CLIP_LAYOUT='fill'\nPATH=/evil\n# c\nGROWTH_ENABLED=1\n", env)
    assert env == {"CLIP_AI_API_KEY": "from-secret", "CLIP_AI_BACKEND": "api", "CLIP_LAYOUT": "fill"}
    assert sorted(applied) == ["CLIP_AI_BACKEND", "CLIP_LAYOUT"]
    env2 = {"DOOMSCROLLER_ENV_FILE": "", "DEEPGRAM_API_KEY": "", "X": "1"}
    rj.drop_empty(env2)
    assert env2 == {"DOOMSCROLLER_ENV_FILE": "", "X": "1"}


# ---- no cap on Shorts per job: "auto" reaches the runner, and the balance bounds what it is sent ---------------------

def _many_clipper(calls: list, found: int):
    """A runner clipper that finds `found` moments and makes as many as it is asked for (all of them for "auto")."""
    from saas.jobs import engine

    def clip(source, out_dir, **kw):
        calls.append(dict(kw))
        kw["on_stage"]("rendering", 0.5)
        n = found if kw["count"] == "auto" else min(found, int(kw["count"]))
        clips = []
        for i in range(n):
            video = Path(out_dir) / f"clip_{i + 1:02d}.mp4"
            video.write_bytes(engine._MOCK_MP4 + bytes([i]))
            clips.append({"path": str(video), "thumbnail_path": None, "duration_s": 30.0, "start_s": i * 40.0,
                          "end_s": i * 40.0 + 30, "title": f"Runner clip {i + 1}", "description": "", "hashtags": [],
                          "score": 0.8, "language": "en", "memes_used": []})
        return {"source": {"title": "Long talk", "duration_s": 1200.0, "author": ""}, "clips": clips,
                "moments_found": found, "warnings": [], "meter": {}}

    return clip


def test_a_runner_asked_for_as_many_as_possible_can_return_more_than_twenty(rj, client, core, saas_db, sources, gha,
                                                                            tmp_path, monkeypatch):
    from saas.billing import ledger
    from saas.models.core import User

    monkeypatch.setattr(core, "finished_minute_multiplier", 3)
    sources["duration_s"] = 1200.0  # 20 minutes: at most 40 Shorts
    make_user(saas_db, "auto-run@example.com", plan="studio", credits=500)
    h = login(client, "auto-run@example.com")
    job = create_job(client, h, clips="auto")
    worker().run_one()
    calls: list = []
    rc, log = _run(rj, client, gha, job["id"], tmp_path, clipper=_many_clipper(calls, 25))
    assert rc == 0, log
    assert calls[0]["count"] == "auto"
    body = client.get(f"/api/jobs/{job['id']}", headers=h).json()
    assert body["status"] == "done" and len(body["clips"]) == 25
    assert body["notes"][0] == "This video had 25 strong moments."
    assert body["credits_charged"] == 39  # 25 x 30 s = 12.5 minutes: 3 x 13 > 20 source minutes
    u = saas_db.query(User).filter(User.email == "auto-run@example.com").one()
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 461


def test_a_runner_is_sent_only_the_shorts_the_balance_pays_for(rj, client, core, saas_db, sources, gha, tmp_path,
                                                              monkeypatch):
    from saas.billing import ledger
    from saas.models.core import User

    monkeypatch.setattr(core, "finished_minute_multiplier", 3)
    sources["duration_s"] = 1200.0
    make_user(saas_db, "tight-run@example.com", plan="studio", credits=30)
    h = login(client, "tight-run@example.com")
    job = create_job(client, h, clips="auto")
    worker().run_one()
    calls: list = []
    rc, log = _run(rj, client, gha, job["id"], tmp_path, clipper=_many_clipper(calls, 25))
    assert rc == 0, log
    assert calls[0]["count"] == 10  # 30 credits: max(20, 3 x 10 minutes) for ten Shorts of up to 60 s
    body = client.get(f"/api/jobs/{job['id']}", headers=h).json()
    assert body["status"] == "done" and len(body["clips"]) == 10 and body["credits_charged"] == 20  # 10 x 30 s
    assert body["notes"][0] == "Your balance covered 10 Shorts, so the job stopped there."
    u = saas_db.query(User).filter(User.email == "tight-run@example.com").one()
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 10
    audit = ledger.audit(saas_db, u.id)
    assert audit["ledger_sum"] == audit["balance"]


def test_a_runner_from_before_auto_refuses_and_the_job_renders_here(rj, client, core, saas_db, sources, gha, tmp_path,
                                                                   monkeypatch):
    """A runner pinned to older code would read clips "auto" as a number and fail the job; the spec protocol says
    otherwise, so it refuses (infrastructure) and the laptop renders the job with its own per-Short gate."""
    from saas.jobs.engine import MockEngine
    from saas.render import dispatcher

    monkeypatch.setattr(rj, "SPEC_PROTOCOL", 1)  # what a runner from before this change expects
    make_user(saas_db, "old-run@example.com", plan="studio", credits=50)
    h = login(client, "old-run@example.com")
    job = create_job(client, h, clips="auto")
    worker().run_one()
    calls: list = []
    rc, log = _run(rj, client, gha, job["id"], tmp_path, clipper=_many_clipper(calls, 4))
    assert not calls and "protocol_mismatch" in log
    d = dispatch_of(saas_db, job["id"])
    assert d.state == "fallback" and "protocol_mismatch" in d.reason
    assert dispatcher.run_fallback(worker(MockEngine(moments=4)))
    body = client.get(f"/api/jobs/{job['id']}", headers=h).json()
    assert body["status"] == "done" and len(body["clips"]) == 4
