""""Prompt to video" (docs/saas/motion-product.md) end to end with fakes: no AI (MockEngine's sample scripts, a faked
ai.ask_json for the check itself) and no rendering (a stub renderer behind render/gha/run_job.py, the real app).

The options and their validation, the lifecycle (write -> check -> review -> confirm -> runner -> done), the fact-check
flags and the confirm gate, edits and one-beat rewrites, billing (nothing held before confirmation, exactly the quote
after, nothing for a failure, a remake pays only its render), the runner's motion capability and mode, no local
fallback ever, API v1, MCP and the ready mail."""
from __future__ import annotations

import io
from contextlib import nullcontext
from pathlib import Path

import pytest

from core_fixtures import core, login, make_key, make_user  # noqa: F401
from render_fixtures import dispatch_of, gha  # noqa: F401
from test_mcp_server import tool
from test_render_e2e import CAPS, _ticket, rj  # noqa: F401

OPTS = {"output": "motion", "prompt": "What would happen if the Moon disappeared", "template": "facts",
        "language": "en", "tone": "curious", "seconds": 45}


@pytest.fixture(autouse=True)
def motion_on(monkeypatch):
    """Switched on (SAAS_MOTION_ENABLED) before any app is built; off is test_motion_switch.py."""
    from saas.config import settings

    monkeypatch.setattr(settings, "motion_enabled", True)


def _worker(engine=None):
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker

    eng = engine or MockEngine()
    return Worker(engine=eng), eng


def _user(saas_db, client, email, credits=50, plan="studio"):
    u = make_user(saas_db, email, plan=plan, credits=credits)
    return u, login(client, email)


def _reviewed(client, saas_db, email, engine=None, **opts):
    """A motion job written and checked by the worker, waiting in review."""
    u, h = _user(saas_db, client, email)
    r = client.post("/api/jobs", json={"options": {**OPTS, **opts}}, headers=h)
    assert r.status_code == 201, r.text
    w, eng = _worker(engine)
    w.run_one()
    job = client.get(f"/api/jobs/{r.json()['id']}", headers=h).json()
    assert job["status"] == "review", job
    return u, h, job, w, eng


def _balance(saas_db, u):
    from saas.billing import ledger

    saas_db.expire_all()
    return ledger.balance(saas_db, u.id)


def _renderer(calls: list, *, fail: Exception | None = None, duration: float = 41.5):
    from saas.jobs import engine

    def render_script(script, lang, tone, out_dir, **kw):
        calls.append({"script": script, "lang": lang, "tone": tone, **kw})
        kw["on_stage"]("rendering", 0.5)
        if fail is not None:
            raise fail
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "motion.mp4").write_bytes(engine._MOCK_MP4 + b"motion")
        (out / "motion.jpg").write_bytes(engine._MOCK_JPG)
        (out / "voice.wav").write_bytes(b"RIFF")  # scratch the runner must not upload
        return {"video": str(out / "motion.mp4"), "thumbnail": str(out / "motion.jpg"), "duration": duration,
                "total_seconds": 90.0}

    return render_script


def _run_runner(rj, client, gha, job_id, tmp_path, calls, *, caps=None, fail=None):
    ticket, target, key = _ticket(gha, job_id)
    out = io.StringIO()
    rc = rj.run(ticket=ticket, key=key, repo=target, environ={}, http_factory=lambda url: nullcontext(client),
                capabilities=lambda: dict(caps if caps is not None else {**CAPS, "motion": True}),
                motion_renderer=_renderer(calls, fail=fail), workspace_root=tmp_path, say=rj.Say(out),
                sleep=lambda s: None)
    return rc, out.getvalue()


# ---------------------------------------------------------------- options and price

def test_options_are_the_engines_own_choices():
    from app.motion import script, worker
    from saas.auth.errors import ApiError
    from saas.jobs.service import MotionOptions, parse_options

    opts = parse_options(dict(OPTS))
    assert isinstance(opts, MotionOptions) and opts.voice == worker.DEFAULT_VOICE["en"]
    assert parse_options({**OPTS, "language": "hi"}).voice == "hm_omega"
    assert parse_options({**OPTS, "language": "mr", "voice": "mr_female"}).voice == "mr_female"
    assert set(MotionOptions.model_fields["language"].annotation.__args__) == {"en", "hi", "mr"}
    assert set(worker.LANGUAGES["en"]) == {v for v, spec in worker.VOICES.items() if spec["lang"] == "en" and "cpu" not in spec}
    assert parse_options({**OPTS, "prompt": "  two\n\x00 words "}).prompt == "two words"
    for bad in ({**OPTS, "voice": "hm_omega"}, {**OPTS, "language": "es"}, {**OPTS, "template": "vlog"},
                {**OPTS, "seconds": 90}, {**OPTS, "tone": "angry"}, {**OPTS, "prompt": "x"}, {**OPTS, "clips": 3},
                {**OPTS, "prompt": "y" * 301}):
        with pytest.raises(ApiError) as err:
            parse_options(bad)
        assert err.value.code == "invalid_options", bad
    assert set(MotionOptions.model_fields["template"].annotation.__args__) == set(script.TEMPLATES)


def test_the_price_is_the_finished_term_at_the_motion_multiplier(core):
    from saas.jobs import service

    assert core.motion_minute_multiplier == 10
    assert [service.motion_quote(s)["credits"] for s in (30, 45, 60)] == [10, 10, 10]
    assert service.motion_credits(61) == 20 and service.motion_credits(0) == 10
    q = service.motion_quote(45)
    assert q["credits"] == q["credits_max"] and q["basis"] == "finished"
    terms = service.motion_terms()
    assert terms["credits"] == {"30": 10, "45": 10, "60": 10} and "costs 10" in terms["rule"]


def test_estimate_catalog_and_pricing_say_the_same(client, core, saas_db, gha):
    from saas.jobs import service

    _u, h = _user(saas_db, client, "est-motion@example.com", credits=4)
    r = client.post("/api/jobs/estimate", json={"output": "motion", "seconds": 30}, headers=h).json()
    assert r["credits"] == 10 and r["ok"] is False and r["reason"] == "insufficient_credits"
    bad = client.post("/api/jobs/estimate", json={"output": "motion", "url": "https://youtu.be/x"}, headers=h)
    assert bad.status_code == 422
    assert client.get("/api/billing/catalog").json()["motion"] == service.motion_terms()
    assert service.motion_terms()["rule"] in client.get("/pricing").text


def test_nothing_starts_without_the_runners_or_the_credits(client, core, saas_db, gha, monkeypatch):
    from saas.render.config import render_settings

    _u, h = _user(saas_db, client, "poor-motion@example.com", credits=3)
    r = client.post("/api/jobs", json={"options": OPTS}, headers=h)
    assert r.status_code == 402 and r.json()["error"] == "insufficient_credits"
    _u, h = _user(saas_db, client, "src-motion@example.com")
    r = client.post("/api/jobs", json={"source_url": "https://youtu.be/x", "options": OPTS}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "invalid_source"
    monkeypatch.setattr(render_settings, "render_backend", "local")
    r = client.post("/api/jobs", json={"options": OPTS}, headers=h)
    assert r.status_code == 503 and r.json()["error"] == "motion_unavailable"


# ---------------------------------------------------------------- write, check, review

def test_the_script_is_written_checked_and_waits_for_review_holding_nothing(client, core, saas_db, gha):
    u, h, job, _w, eng = _reviewed(client, saas_db, "review@example.com")
    assert eng.motion_calls == ["write", "check"]  # two AI calls, nothing rendered
    assert job["credits_reserved"] == 0 and _balance(saas_db, u) == 50 and not gha.dispatches
    view = client.get(f"/api/jobs/{job['id']}/script", headers=h).json()
    assert view["editable"] and view["checked"] and view["flags"] == 1 and view["rewrites_left"] == 3
    assert view["beats"][1]["check"]["flagged"] and view["beats"][1]["check"]["confidence"] == 55
    assert view["beats"][0]["id"] == "scenes.0" and view["heading"]["title"]
    assert view["quote"]["credits"] == 10 and view["quote"]["funding"] == "credits"
    assert view["post"]["title"] and view["limits"]["headline"] == 26


def test_confirm_needs_the_flags_accepted_then_holds_exactly_the_quote(client, core, saas_db, gha):
    u, h, job, w, eng = _reviewed(client, saas_db, "confirm@example.com")
    r = client.post(f"/api/jobs/{job['id']}/confirm", json={}, headers=h)
    assert r.status_code == 409 and r.json()["error"] == "unchecked_claims" and _balance(saas_db, u) == 50
    r = client.post(f"/api/jobs/{job['id']}/confirm", json={"accept_flags": True}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "queued" and r.json()["credits_reserved"] == 10
    assert _balance(saas_db, u) == 40
    w.run_one()
    sent = gha.dispatches[-1]
    assert sent["inputs"]["mode"] == "motion" and sent["inputs"]["job"] == job["id"]
    d = dispatch_of(saas_db, job["id"])
    assert d.capabilities == {"motion": True} and d.spec["script"]["template"] == "facts" and d.source_path == ""
    assert not eng.calls  # never the local engine
    again = client.put(f"/api/jobs/{job['id']}/script", json={"beats": [{"id": "scenes.0"}]}, headers=h)
    assert again.status_code == 409 and again.json()["error"] == "not_in_review"


def test_a_script_without_flags_confirms_without_accepting(client, core, saas_db, gha):
    from saas.jobs.engine import MockEngine

    eng = MockEngine()
    eng.motion_flags = set()
    _u, h, job, _w, _e = _reviewed(client, saas_db, "noflags@example.com", engine=eng)
    assert client.post(f"/api/jobs/{job['id']}/confirm", json={}, headers=h).status_code == 200


def test_edits_are_validated_kept_and_marked(client, core, saas_db, gha):
    _u, h, job, _w, _e = _reviewed(client, saas_db, "edit@example.com")
    url = f"/api/jobs/{job['id']}/script"
    view = client.get(url, headers=h).json()
    beats = [{k: v for k, v in b.items() if k != "check"} for b in view["beats"]]
    beats[1]["number"] = 30
    beats[1]["headline"] = "Tides shrink a lot, far more than this field may hold"
    r = client.put(url, json={"beats": beats, "heading": {"title": "No Moon"}}, headers=h)
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["heading"]["title"] == "No Moon" and got["beats"][1]["number"] == 30.0
    assert len(got["beats"][1]["headline"]) <= got["limits"]["headline"]
    assert got["beats"][1]["check"]["edited"] and got["beats"][1]["check"]["flagged"]  # still the customer's call
    assert not got["beats"][2]["check"].get("edited")
    for bad in ([*beats[:-1]], [{**beats[0], "say": ""}, *beats[1:]], [{**beats[0], "id": "scenes.99"}, *beats[1:]]):
        r = client.put(url, json={"beats": bad}, headers=h)
        assert r.status_code == 400 and r.json()["error"] == "invalid_script", bad


def test_a_ranking_edit_that_reorders_keeps_each_check_with_its_beat(client, core, saas_db, gha):
    _u, h, job, _w, _e = _reviewed(client, saas_db, "rank@example.com", template="ranking")
    url = f"/api/jobs/{job['id']}/script"
    view = client.get(url, headers=h).json()
    beats = [{k: v for k, v in b.items() if k != "check"} for b in view["beats"]]
    flagged_name = view["beats"][1]["name"]  # the mock flags the first item (beat 1)
    beats[1]["value"] = 99999  # now the biggest: it moves to the end of the ranking
    got = client.put(url, json={"beats": beats}, headers=h).json()
    moved = next(b for b in got["beats"] if b.get("name") == flagged_name)
    assert moved["id"] == got["beats"][-2]["id"] and moved["check"]["flagged"] and moved["check"]["edited"]
    assert got["flags"] == 1


def test_one_beat_is_rewritten_by_one_small_call_up_to_the_limit(client, core, saas_db, gha, monkeypatch):
    monkeypatch.setattr(core, "motion_rewrites", 1)
    _u, h, job, w, eng = _reviewed(client, saas_db, "rewrite@example.com")
    r = client.post(f"/api/jobs/{job['id']}/script/rewrite", json={"beat": "scenes.1"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "queued"
    w.run_one()
    view = client.get(f"/api/jobs/{job['id']}/script", headers=h).json()
    assert eng.motion_calls == ["write", "check", "rewrite"] and view["status"] == "review"
    assert view["beats"][1]["say"] == "A fresher mock line." and view["beats"][1]["check"]["rewritten"]
    assert view["flags"] == 0 and view["rewrites_left"] == 0
    r = client.post(f"/api/jobs/{job['id']}/script/rewrite", json={"beat": "scenes.2"}, headers=h)
    assert r.status_code == 429 and r.json()["error"] == "rewrite_limit"
    r = client.post(f"/api/jobs/{job['id']}/script/rewrite", json={"beat": "nope"}, headers=h)
    assert r.status_code == 429  # the limit comes first; an unknown beat is a 400 below it


def test_a_retried_motion_create_with_the_same_key_is_one_job(client, core, saas_db, gha):
    """Regression (universe-05 F5): motion creates dropped Idempotency-Key, so a lost-response
    retry queued a second script — both confirmable, both charged."""
    _u, h = _user(saas_db, client, "motion-idem@example.com")
    hdr = {**h, "Idempotency-Key": "motion-req-1"}
    r1 = client.post("/api/jobs", json={"options": OPTS}, headers=hdr)
    r2 = client.post("/api/jobs", json={"options": OPTS}, headers=hdr)
    assert r1.status_code == 201 and r2.status_code == 201, r2.text
    assert r1.json()["id"] == r2.json()["id"]
    from saas.models.jobs import Job

    assert saas_db.query(Job).filter(Job.user_id == _u.id).count() == 1


def test_a_retried_motion_create_with_a_different_payload_is_a_conflict(client, core, saas_db, gha):
    """#24: the same Idempotency-Key with a different prompt conflicts and names the original job."""
    u, h = _user(saas_db, client, "motion-idem-mismatch@example.com")
    hdr = {**h, "Idempotency-Key": "motion-req-2"}
    r1 = client.post("/api/jobs", json={"options": OPTS}, headers=hdr)
    assert r1.status_code == 201, r1.text
    r2 = client.post("/api/jobs", json={"options": {**OPTS, "prompt": "Why do cats purr"}}, headers=hdr)
    assert r2.status_code == 409 and r2.json()["error"] == "idempotency_conflict", r2.text
    assert r2.json()["job_id"] == r1.json()["id"] and r1.json()["id"] in r2.json()["message"]
    from saas.models.jobs import Job

    assert saas_db.query(Job).filter(Job.user_id == u.id).count() == 1


def test_rewrite_after_an_old_ai_wait_gets_a_fresh_wait_clock(client, core, saas_db, gha):
    """Regression (universe-02 F2): rewrite_beat reused the initial write's ai_wait_since, so a
    6h+-old wait made the rewrite fail instantly as ai_busy_timeout with a false refund message."""
    from datetime import timedelta

    from saas.common import utcnow
    from saas.models.jobs import Job

    _u, h, job, w, eng = _reviewed(client, saas_db, "stale-wait@example.com")
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    row.ai_waits, row.ai_wait_since = 3, utcnow() - timedelta(hours=7)
    saas_db.commit()
    r = client.post(f"/api/jobs/{job['id']}/script/rewrite", json={"beat": "scenes.1"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "queued"
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    assert row.ai_waits == 0 and row.ai_wait_since is None and row.attempts == 0
    w.run_one()
    assert client.get(f"/api/jobs/{job['id']}/script", headers=h).json()["status"] == "review"


def test_a_busy_ai_waits_and_keeps_the_draft(client, core, saas_db, gha):
    from saas.jobs.engine import AI_BUSY, EngineError, MockEngine
    from saas.models.jobs import Job

    _u, h = _user(saas_db, client, "busy-motion@example.com")
    job_id = client.post("/api/jobs", json={"options": OPTS}, headers=h).json()["id"]
    eng = MockEngine()
    w, _ = _worker(eng)
    real = eng.motion_check

    def busy_check(**kw):
        eng.motion_check = real
        raise EngineError(AI_BUSY, "busy", retry_after=30)

    eng.motion_check = busy_check
    w.run_one()
    saas_db.expire_all()
    row = saas_db.get(Job, job_id)
    assert row.status == "queued" and row.stage == "waiting_ai" and row.script["script"] and not row.script["checked"]
    row.not_before = None
    saas_db.commit()
    w.run_one()
    assert eng.motion_calls == ["write", "check"]  # the draft was not written again
    assert client.get(f"/api/jobs/{job_id}", headers=h).json()["status"] == "review"


def test_no_usable_script_fails_without_charging(client, core, saas_db, gha):
    from saas.jobs.engine import EngineError, MockEngine

    u, h = _user(saas_db, client, "noscript@example.com")
    job_id = client.post("/api/jobs", json={"options": OPTS}, headers=h).json()["id"]
    eng = MockEngine()
    eng.motion_fail_with = EngineError("script_failed", "Our AI couldn't write a usable script for that prompt.")
    _worker(eng)[0].run_one()
    job = client.get(f"/api/jobs/{job_id}", headers=h).json()
    assert job["status"] == "failed" and job["error"]["code"] == "script_failed" and _balance(saas_db, u) == 50


def test_a_review_can_be_canceled_and_expires(client, core, saas_db, gha):
    from datetime import timedelta

    from saas.common import utcnow
    from saas.jobs import service
    from saas.models.jobs import Job

    _u, h, job, _w, _e = _reviewed(client, saas_db, "cancel-review@example.com")
    assert client.post(f"/api/jobs/{job['id']}/cancel", headers=h).json()["status"] == "canceled"
    _u, h, job, _w, _e = _reviewed(client, saas_db, "expire-review@example.com")
    saas_db.expire_all()
    saas_db.get(Job, job["id"]).updated_at = utcnow() - timedelta(days=8)
    saas_db.commit()
    assert service.cleanup_retention(saas_db)["reviews"] == 1
    assert client.get(f"/api/jobs/{job['id']}", headers=h).json()["error"]["code"] == "review_expired"


# ---------------------------------------------------------------- the runner

def test_the_runner_renders_the_script_and_the_job_is_charged_as_quoted(rj, client, core, saas_db, gha, tmp_path):
    from saas.jobs import ready_mail
    from saas.models.core import User
    from saas.models.jobs import Job

    u, h, job, w, _e = _reviewed(client, saas_db, "runner-motion@example.com", language="hi", voice="hf_alpha")
    client.post(f"/api/jobs/{job['id']}/confirm", json={"accept_flags": True}, headers=h)
    w.run_one()
    calls: list = []
    rc, log = _run_runner(rj, client, gha, job["id"], tmp_path, calls)
    assert rc == 0, log
    assert calls[0]["lang"] == "hi" and calls[0]["voice"] == "hf_alpha" and calls[0]["script"]["scenes"]
    assert calls[0]["watermark_text"] == ""  # a paid plan
    done = client.get(f"/api/jobs/{job['id']}", headers=h).json()
    assert done["status"] == "done" and done["credits_charged"] == 10 and _balance(saas_db, u) == 40
    clip = done["clips"][0]
    assert clip["title"].endswith("?") and clip["hashtags"] == ["#shorts"] and clip["language"] == "hi"
    assert clip["aspect"] == "9:16" and clip["duration_s"] == 41.5
    assert done["notes"] == ["You confirmed 1 fact our check could not confirm."]
    assert client.get(f"/api/clips/{clip['id']}/download", headers=h).status_code == 200
    pkg = client.get(f"/api/clips/{clip['id']}/package", headers=h).json()
    assert "youtube_shorts" in pkg["platforms"]
    assert dispatch_of(saas_db, job["id"]).state == "done"
    saas_db.expire_all()
    mail = ready_mail.message(saas_db, saas_db.get(Job, job["id"]), saas_db.get(User, u.id))
    assert mail.subject.startswith("Your video is ready:")


def test_a_failed_render_fails_the_job_and_returns_the_credits(rj, client, core, saas_db, gha, tmp_path):
    u, h, job, w, _e = _reviewed(client, saas_db, "fail-motion@example.com")
    client.post(f"/api/jobs/{job['id']}/confirm", json={"accept_flags": True}, headers=h)
    w.run_one()
    rc, log = _run_runner(rj, client, gha, job["id"], tmp_path, [], fail=RuntimeError("template error"))
    assert rc == 0, log
    failed = client.get(f"/api/jobs/{job['id']}", headers=h).json()
    assert failed["status"] == "failed" and failed["error"]["code"] == "motion_failed"
    assert "credits were returned" in failed["error"]["message"] and _balance(saas_db, u) == 50


def test_a_runner_without_the_motion_stack_refuses_and_the_job_never_renders_here(rj, client, core, saas_db, gha,
                                                                                 tmp_path):
    from saas.render import dispatcher

    u, h, job, w, eng = _reviewed(client, saas_db, "oldrunner@example.com")
    client.post(f"/api/jobs/{job['id']}/confirm", json={"accept_flags": True}, headers=h)
    w.run_one()
    calls: list = []
    rc, log = _run_runner(rj, client, gha, job["id"], tmp_path, calls, caps=CAPS)
    assert rc == 0 and not calls and "missing_capability" in log
    assert dispatcher.run_fallback(w)  # the hand-off came back: it waits for a runner instead of rendering here
    back = client.get(f"/api/jobs/{job['id']}", headers=h).json()
    assert back["status"] == "queued" and back["stage"] == "waiting_runner" and back["resumes_at"]
    assert not eng.calls and not back["clips"] and _balance(saas_db, u) == 40  # still held, not charged


def test_with_no_runner_the_job_waits_then_fails_refunded(client, core, saas_db, gha, monkeypatch):
    from saas.models.jobs import Job
    from saas.render.config import render_settings

    u, h, job, w, eng = _reviewed(client, saas_db, "norunner@example.com")
    client.post(f"/api/jobs/{job['id']}/confirm", json={"accept_flags": True}, headers=h)
    monkeypatch.setattr(render_settings, "render_backend", "local")
    w.run_one()
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    assert row.status == "queued" and row.stage == "waiting_runner" and not eng.calls and not gha.dispatches
    monkeypatch.setattr(core, "job_ai_wait_max_hours", 0.0)
    row.not_before = None
    saas_db.commit()
    w.run_one()
    failed = client.get(f"/api/jobs/{job['id']}", headers=h).json()
    assert failed["status"] == "failed" and failed["error"]["code"] == "no_runner" and _balance(saas_db, u) == 50
    assert not eng.calls


def test_a_remake_starts_in_review_with_the_same_script_and_pays_only_its_render(rj, client, core, saas_db, gha,
                                                                                 tmp_path):
    u, h, job, w, eng = _reviewed(client, saas_db, "remake@example.com")
    client.post(f"/api/jobs/{job['id']}/confirm", json={"accept_flags": True}, headers=h)
    w.run_one()
    _run_runner(rj, client, gha, job["id"], tmp_path, [])
    r = client.post(f"/api/jobs/{job['id']}/remake", headers=h)
    assert r.status_code == 201 and r.json()["status"] == "review"
    copy = client.get(f"/api/jobs/{r.json()['id']}/script", headers=h).json()
    first = client.get(f"/api/jobs/{job['id']}/script", headers=h).json()
    assert copy["beats"] == first["beats"] and eng.motion_calls == ["write", "check"]  # no AI call for the copy
    assert _balance(saas_db, u) == 40
    client.post(f"/api/jobs/{r.json()['id']}/confirm", json={"accept_flags": True}, headers=h)
    assert _balance(saas_db, u) == 30
    review_copy = client.post(f"/api/jobs/{r.json()['id']}/remake", headers=h)
    assert review_copy.status_code == 409  # only a finished job


# ---------------------------------------------------------------- API v1 and MCP

def test_api_v1_runs_the_same_flow(client, core, saas_db, gha):
    u = make_user(saas_db, "v1-motion@example.com", plan="studio", credits=50)
    key = {"Authorization": f"Bearer {make_key(saas_db, u)}"}
    r = client.post("/api/v1/jobs", json={"options": OPTS}, headers=key)
    assert r.status_code == 201, r.text
    _worker()[0].run_one()
    jid = r.json()["id"]
    view = client.get(f"/api/v1/jobs/{jid}/script", headers=key).json()
    beats = [{k: v for k, v in b.items() if k != "check"} for b in view["beats"]]
    assert client.put(f"/api/v1/jobs/{jid}/script", json={"beats": beats}, headers=key).status_code == 200
    assert client.post(f"/api/v1/jobs/{jid}/confirm", json={"accept_flags": "maybe"},
                       headers=key).status_code == 422
    assert client.post(f"/api/v1/jobs/{jid}/confirm", json={"accept_flags": True}, headers=key).json()["status"] == \
        "queued"
    other = make_user(saas_db, "v1-other@example.com", plan="studio", credits=50)
    assert client.get(f"/api/v1/jobs/{jid}/script",
                      headers={"Authorization": f"Bearer {make_key(saas_db, other)}"}).status_code == 404


def test_mcp_creates_reviews_and_confirms(client, core, saas_db, gha):
    u = make_user(saas_db, "mcp-motion@example.com", plan="studio", credits=50)
    key = make_key(saas_db, u)
    job = tool(client, key, "create_motion_video", prompt="The 5 tallest buildings in the world", template="ranking")
    assert job["status"] == "queued"
    bad = tool(client, key, "create_motion_video", prompt="Moon", language="hi", voice="af_heart")
    assert bad["_error"]["error"] == "invalid_options"
    _worker()[0].run_one()
    script = tool(client, key, "get_motion_script", job_id=job["id"])
    assert script["template"] == "ranking" and script["flags"] == 1
    beats = [{k: v for k, v in b.items() if k != "check"} for b in script["beats"]]
    beats[0]["say"] = "Which building wins?"
    assert tool(client, key, "update_motion_script", job_id=job["id"], beats=beats)["beats"][0]["say"] == \
        "Which building wins?"
    refused = tool(client, key, "render_motion_video", job_id=job["id"])
    assert refused["_error"]["error"] == "unchecked_claims"
    assert tool(client, key, "render_motion_video", job_id=job["id"], accept_flags=True)["credits_reserved"] == 10


# ---------------------------------------------------------------- the check itself (faked AI)

def _facts():
    from app.motion import script

    return script.clean("facts", {"title": "Moon", "scenes": [
        {"kind": "hook", "say": "What if the Moon vanished?", "headline": "Moon gone", "emoji": "x"},
        {"kind": "stat", "say": "Tides would drop by two thirds.", "headline": "Tides", "emoji": "x", "number": 50,
         "suffix": "%", "label": "tides left"},
        {"kind": "fact", "say": "Nights would be darker.", "headline": "Dark", "emoji": "x"},
        {"kind": "outro", "say": "What would you miss?", "headline": "You?", "emoji": "x"}]})


def test_the_check_applies_only_sure_fixes_and_flags_the_rest(monkeypatch):
    from app.clipper import ai
    from app.motion import review

    reply = {"claims": [
        {"id": "scenes.0", "verdict": "none", "confidence": 99},
        {"id": "scenes.1", "verdict": "wrong", "confidence": 88, "fix": {"number": 33, "kind": "fact"},
         "note": "About a third remain.", "source": "NASA"},
        {"id": "scenes.2", "verdict": "ok", "confidence": 40}],  # scenes.3 left out
        "post": {"title": "If the Moon vanished", "description": "Tides.", "hashtags": ["#moon", "space!", "#moon"]}}
    prompts = []
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: prompts.append(prompt) or reply)
    out = review.check(_facts(), topic="moon", lang="hi")
    assert len(prompts) == 1 and "Hinglish" in prompts[0]  # the publish words in the language's own style
    checks = out["checks"]
    assert out["script"]["scenes"][1]["number"] == 33.0 and out["script"]["scenes"][1]["kind"] == "stat"
    assert checks["scenes.1"]["corrected"] == {"number": [50.0, 33]} and not checks["scenes.1"]["flagged"]
    assert not checks["scenes.0"]["flagged"] and checks["scenes.2"]["flagged"]
    assert checks["scenes.3"]["verdict"] == "unchecked" and checks["scenes.3"]["flagged"]
    assert out["post"]["hashtags"] == ["#moon", "#space"]

    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: None)  # no model answered: every beat flagged
    out = review.check(_facts(), topic="moon", lang="en")
    assert all(c["flagged"] for c in out["checks"].values()) and out["post"]["title"] == "Moon"


@pytest.mark.parametrize("bad", [
    {"claims": 5},
    {"claims": {"x": 1}},
    {"claims": "not-a-list"},
    {"claims": ["junk", 5, None]},
    {"claims": ["junk", 5, None], "post": "nope"},
    ["not", "a", "dict"],
    "text",
])
def test_a_malformed_check_reply_degrades_to_unchecked_every_beat(monkeypatch, bad):
    """#254: a valid-JSON reply of the wrong shape must never crash check(); every beat is unchecked."""
    from app.clipper import ai
    from app.motion import review

    script = _facts()
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: bad)
    out = review.check(script, topic="moon", lang="en")
    assert out["script"] == script
    assert set(out["checks"]) == {b["id"] for b in review.beats(script)}
    assert all(c["verdict"] == "unchecked" and c["flagged"] for c in out["checks"].values())
    assert out["post"]["title"] == "Moon"


def test_a_claim_with_odd_field_types_is_coerced_not_crashed(monkeypatch):
    from app.clipper import ai
    from app.motion import review

    reply = {"claims": [{"id": "scenes.1", "verdict": ["ok"], "confidence": {"n": 1}, "note": {"a": 1},
                         "source": 5, "fix": ["nope"]}, "junk", 5, None]}
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: reply)
    out = review.check(_facts(), topic="moon", lang="en")
    entry = out["checks"]["scenes.1"]
    assert entry["verdict"] == "unsure" and entry["confidence"] == 0 and entry["flagged"]
    assert entry["source"] == "5" and out["checks"]["scenes.0"]["verdict"] == "unchecked"


def test_a_malformed_rewrite_reply_returns_none_instead_of_raising(monkeypatch):
    from app.clipper import ai
    from app.motion import review

    for bad in (["not", "a", "dict"], "text", {"beat": "not-a-dict"}, {"beat": None}):
        monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: bad)
        assert review.rewrite(_facts(), "scenes.1", topic="moon", lang="en", tone="curious") is None


def _nest(depth):
    out = {}
    for _ in range(depth):
        out = {"x": out}
    return out


@pytest.mark.parametrize("beat", [{"text": "Tides would fall."}, {"x": _nest(300)}, {}, {"id": "scenes.9"},
                                  {"kind": "fact"}])
def test_a_rewrite_with_no_mergable_key_returns_none(monkeypatch, beat):
    """#325: rebuild merges only keys already in the beat and not in _FIXED, so a beat carrying none of those
    changes no word; it must not be reported as a (flag-clearing) rewrite."""
    from app.clipper import ai
    from app.motion import review

    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: {
        "beat": beat, "verdict": "ok", "confidence": 90, "note": "fine", "source": "NASA"})
    assert review.rewrite(_facts(), "scenes.1", topic="moon", lang="en", tone="curious") is None


def test_a_valid_rewrite_still_applies(monkeypatch):
    from app.clipper import ai
    from app.motion import review

    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: {
        "beat": {"say": "Tides would fall by a third."}, "verdict": "ok", "confidence": 90,
        "note": "fine", "source": "NASA"})
    out, moved, entry = review.rewrite(_facts(), "scenes.1", topic="moon", lang="en", tone="curious")
    assert out["scenes"][1]["say"] == "Tides would fall by a third."
    assert moved["scenes.1"] == "scenes.1" and entry["rewritten"] and not entry["flagged"]


def test_a_valid_non_say_rewrite_still_applies(monkeypatch):
    from app.clipper import ai
    from app.motion import review

    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: {
        "beat": {"headline": "Fewer tides"}, "verdict": "ok", "confidence": 90,
        "note": "fine", "source": "NASA"})
    out, _moved, entry = review.rewrite(_facts(), "scenes.1", topic="moon", lang="en", tone="curious")
    assert out["scenes"][1]["headline"] == "Fewer tides"
    assert out["scenes"][1]["say"] == "Tides would drop by two thirds."
    assert entry["rewritten"] and not entry["flagged"]


def test_a_fix_the_template_cannot_take_is_not_applied(monkeypatch):
    from app.clipper import ai
    from app.motion import review

    reply = {"claims": [{"id": "scenes.1", "verdict": "wrong", "confidence": 95, "fix": {"say": ""}}]}
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: reply)
    out = review.check(_facts(), topic="moon", lang="en")
    assert out["script"] == _facts() and out["checks"]["scenes.1"]["flagged"]


def test_the_check_asks_for_category_membership_and_swaps_a_non_member(monkeypatch):
    """Tokyo Skytree is a tower, not a building: the check is asked about membership, and its sure fix (a real
    building in its place) is applied, re-sorted into the ranking."""
    from app.clipper import ai
    from app.motion import review, script

    tallest = script.clean("ranking", {"title": "Tallest buildings", "unit": "height", "hook": "Which is tallest?",
                                       "outro": "Which one would you climb?", "items": [
        {"name": "Shanghai Tower", "value": 632, "shown": "632 m", "say": "Shanghai Tower twists to 632 metres."},
        {"name": "Tokyo Skytree", "value": 634, "shown": "634 m", "say": "Tokyo Skytree reaches 634 metres."},
        {"name": "Burj Khalifa", "value": 828, "shown": "828 m", "say": "Burj Khalifa rises to 828 metres."}]})
    fix = {"name": "Merdeka 118", "value": 679, "shown": "679 m", "say": "Merdeka 118 rises to 679 metres."}
    reply = {"claims": [{"id": "items.1", "verdict": "wrong", "confidence": 92, "fix": fix,
                         "note": "Skytree is a broadcast tower, not a building.", "source": "CTBUH"}]
             + [{"id": i, "verdict": "ok", "confidence": 95} for i in ("hook", "items.0", "items.2", "outro")]}
    prompts = []
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: prompts.append(prompt) or reply)
    out = review.check(tallest, topic="tallest buildings", lang="en")
    assert "category" in prompts[0] and "Tallest buildings" in prompts[0] and "NOT a building" in prompts[0]
    names = [it["name"] for it in out["script"]["items"]]
    assert names == ["Shanghai Tower", "Merdeka 118", "Burj Khalifa"] and "Tokyo Skytree" not in str(out["script"])
    fixed = out["checks"]["items.1"]
    assert fixed["corrected"]["name"] == ["Tokyo Skytree", "Merdeka 118"] and not fixed["flagged"]


def test_every_template_round_trips_through_the_review_and_shows_its_chart_to_the_check(monkeypatch):
    import json
    from pathlib import Path

    from app.clipper import ai
    from app.motion import review, script

    for path in sorted(Path("app/motion/samples").glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        s = script.clean(raw["template"], raw)
        out, moved = review.rebuild(s, review.beats(s))
        assert out == s and all(k == v for k, v in moved.items()), path.name
        assert set(review.LIMITS[s["template"]]) >= {"title", "say"}, path.name
    race = script.clean("barrace", json.loads(Path("app/motion/samples/barrace_en.json").read_text(encoding="utf-8")))
    prompts = []
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: prompts.append(prompt) or None)
    review.check(race, topic="population", lang="en")
    assert json.dumps(race["frames"][0]["values"]) in prompts[0]


def test_the_marathi_voice_credit_goes_into_the_description():
    from types import SimpleNamespace

    from saas.jobs.worker import motion_words

    post = {"title": "t", "description": "About tall towers.", "hashtags": ["#a"]}
    for voice, credited in (("mr_male", True), ("af_heart", False)):
        row = SimpleNamespace(duration_s=30.0)
        motion_words(row, SimpleNamespace(script={"post": post}, source_title="", options={"voice": voice,
                                                                                         "language": "x"}))
        assert row.description.startswith("About tall towers.")
        assert ("CC BY 4.0" in row.description) is credited, voice


def test_limits_match_what_clean_keeps():
    from app.motion import review, script

    long = "w" * 300
    ranking = script.clean("ranking", {"title": long, "unit": long, "hook": long, "outro": long, "items": [
        {"name": long, "emoji": long, "value": i + 1, "shown": long, "say": long} for i in range(3)]})
    assert len(ranking["title"]) <= review.LIMITS["ranking"]["title"] and len(ranking["unit"]) <= 24
    for k in ("name", "emoji", "shown", "say"):
        assert len(ranking["items"][0][k]) <= review.LIMITS["ranking"][k], k
    facts = script.clean("facts", {"title": "t", "scenes": [
        {"kind": "stat", "say": long, "headline": long, "emoji": long, "number": 1, "prefix": long, "suffix": long,
         "label": long}] * 4})
    for k in ("say", "headline", "emoji", "prefix", "suffix", "label"):
        assert len(facts["scenes"][0][k]) <= review.LIMITS["facts"][k], k


def test_format_char_only_labels_are_blank_but_mixed_visible_text_survives():
    """#330: Cf-only (ZWSP/BOM/ZWNJ/ZWJ/WJ/SHY/MVS/ISP) strings bypass every blank gate in script._text, render
    blank and are uneditable in review (series/frames appear in no beat). They must clean to "" so the existing
    gates drop the row/frame/beat exactly as Zs-only already does — but Cf inside visible text (ZWJ/ZWNJ shaping,
    trailing ZWSP) must survive verbatim. Script-level model must be _text-bounded like item-level."""
    from app.motion import script

    cf_chars = ("\u200b", "\ufeff", "\u200c", "\u200d", "\u2060", "\u00ad", "\u180e", "\u2063")

    items = [{"name": n, "value": v, "say": f"{n} say"} for n, v in (("A", 1), ("B", 2), ("C", 3))]
    base = {"title": "T", "unit": "u", "hook": "h", "outro": "o", "items": items}
    race = {"title": "T", "unit": "u", "hook": "h", "outro": "o",
            "series": [{"name": "A"}, {"name": "B"}, {"name": "C"}],
            "frames": [{"label": "1950", "values": [1, 2, 3]}, {"label": "2000", "values": [4, 5, 6]}],
            "beats": [{"say": "b1"}]}
    for cf in cf_chars:
        assert script._text(cf, 10) == "" and script._text(f" {cf} {cf} ", 10) == "", repr(cf)
        assert script._text(cf * 20 + " visible", 10) == "", repr(cf)  # visible past the limit is truncated away
        # series name drop-row
        out = script.clean("barrace", {**race, "series": [{"name": cf}, *race["series"]]})
        assert [s["name"] for s in out["series"]] == ["A", "B", "C"], repr(cf)
        # frame label drop-frame
        out = script.clean("barrace", {**race, "frames": [{"label": "1900", "values": [0, 0, 0]},
                                                          {"label": cf, "values": [9, 9, 9]}, *race["frames"]]})
        assert [f["label"] for f in out["frames"]] == ["1900", "1950", "2000"], repr(cf)
        # beats say: all-Cf beats fail safe, a Cf beat among visible ones is dropped
        assert script.clean("barrace", {**race, "beats": [{"say": cf}]}) is None, repr(cf)
        assert script.lines(script.clean("barrace", {**race, "beats": [{"say": cf}, {"say": "b1"}]})) == ["h", "b1", "o"]
        # ranking item name+say drop the item; Cf-only hook fails safe
        bad = {"name": cf, "value": 9, "say": "bad say"}
        assert [i["name"] for i in script.clean("ranking", {**base, "items": [*items, bad]})["items"]] == ["A", "B", "C"]
        assert [i["name"] for i in script.clean("ranking", {**base, "items": [*items, {**bad, "name": "Bad", "say": cf}]})["items"]] == ["A", "B", "C"]
        assert script.clean("ranking", {**base, "hook": cf}) is None, repr(cf)
        # script-level model: blank/Cf-only drops the key; 5000 chars bounded to 24; valid key kept (bounded)
        assert "model" not in script.clean("ranking", {**base, "model": cf}), repr(cf)
        assert "model" not in script.clean("sizes", {**base, "model": cf}), repr(cf)

    # Zs-only unchanged: whitespace-only still drops series row (pre-existing behaviour)
    assert script._text("   ", 10) == ""
    assert [s["name"] for s in script.clean("barrace", {**race, "series": [{"name": "   "}, *race["series"]]})["series"]] == ["A", "B", "C"]

    # mixed visible+Cf preserved verbatim (no blanket Cf-strip of stored text)
    zwj_word, zwnj_word = "A\u200dB", "A\u200cB"
    out = script.clean("barrace", {**race, "series": [{"name": zwj_word}, {"name": "B"}, {"name": "C"}],
                                   "frames": [{"label": "1950\u200b", "values": [1, 2, 3]}, race["frames"][1]],
                                   "beats": [{"say": zwnj_word}]})
    assert out["series"][0]["name"] == zwj_word and out["frames"][0]["label"] == "1950\u200b"
    assert script.lines(out) == ["h", zwnj_word, "o"]
    mixed = script.clean("ranking", {**base, "items": [{**items[0], "name": zwj_word, "say": f"x\u200b"}, *items[1:]]})
    assert mixed["items"][0]["name"] == zwj_word and mixed["items"][0]["say"] == "x\u200b"

    # script-level model bounded like item-level (24)
    assert "model" not in script.clean("ranking", {**base, "model": "   "})
    long_model = script.clean("ranking", {**base, "model": "x" * 5000})
    assert len(long_model["model"]) == 24 and set(long_model["model"]) == {"x"}
    assert script.clean("ranking", {**base, "model": " satellite "})["model"] == "satellite"
    assert "model" not in script.clean("ranking", base)


def test_invisible_only_labels_are_blank_but_mixed_visible_text_survives():
    """#331: Cc controls, DEL, variation selectors and CGJ survive .split() and the Cf-only blank test in
    script._text, so invisible-only series/frame/beat text bypassed every gate. They must clean to "" (judged
    on the post-truncation copy, stored text never stripped) -- but visible+invisible survives verbatim, and
    combining marks / Cn / PUA stay visible per #330 scope."""
    from app.motion import script

    invisible = ("\x00", "\x07", "\x08", "\x0e", "\x7f", "\ufe0f", "\ufe0e", "\ufe00", "\u034f",
                 "\U000e0100", "\U000e01ef")
    race = {"title": "T", "unit": "u", "hook": "h", "outro": "o",
            "series": [{"name": "A"}, {"name": "B"}, {"name": "C"}],
            "frames": [{"label": "1950", "values": [1, 2, 3]}, {"label": "2000", "values": [4, 5, 6]}],
            "beats": [{"say": "b1"}]}
    for ch in invisible:
        assert script._text(ch, 10) == "" and script._text(f" {ch} {ch} ", 10) == "", repr(ch)
        assert script._text(ch * 20 + " visible", 10) == "", repr(ch)  # visible past the limit is truncated away
        # series name drop-row
        out = script.clean("barrace", {**race, "series": [{"name": ch}, *race["series"]]})
        assert [s["name"] for s in out["series"]] == ["A", "B", "C"], repr(ch)
        # frame label drop-frame
        out = script.clean("barrace", {**race, "frames": [{"label": ch, "values": [9, 9, 9]}, *race["frames"]]})
        assert [f["label"] for f in out["frames"]] == ["1950", "2000"], repr(ch)
        # beats say: all-invisible beats fail safe, an invisible beat among visible ones is dropped
        assert script.clean("barrace", {**race, "beats": [{"say": ch}]}) is None, repr(ch)
        assert script.lines(script.clean("barrace", {**race, "beats": [{"say": ch}, {"say": "b1"}]})) == ["h", "b1", "o"]

    # mixed visible+invisible preserved verbatim (no blanket strip of stored text)
    heart, family = "\u2764\ufe0f", "\U0001f468\u200d\U0001f469\u200d\U0001f467"  # heart+VS16, ZWJ family emoji
    assert script._text(heart, 10) == heart and script._text("1950\ufe0f", 10) == "1950\ufe0f"
    assert script._text("word\u034f", 16) == "word\u034f"
    out = script.clean("barrace", {**race, "series": [{"name": heart}, {"name": family}, {"name": "C"}],
                                   "frames": [{"label": "1950\ufe0f", "values": [1, 2, 3]}, race["frames"][1]],
                                   "beats": [{"say": heart}]})
    assert out["series"][0]["name"] == heart and out["series"][1]["name"] == family
    assert out["frames"][0]["label"] == "1950\ufe0f" and script.lines(out) == ["h", heart, "o"]
    items = [{"name": n, "value": v, "say": f"{n} say"} for n, v in (("A", 1), ("B", 2), ("C", 3))]
    mixed = script.clean("ranking", {"title": "T", "unit": "u", "hook": "h", "outro": "o",
                                     "items": [{**items[0], "name": heart, "say": heart}, *items[1:]]})
    assert mixed["items"][0]["name"] == heart and mixed["items"][0]["say"] == heart

    # scope locks: combining marks generally, unassigned Cn and PUA remain visible (not widened)
    assert script._text("\u0301", 10) == "\u0301" and script._text("\u0378", 10) == "\u0378"
    assert script._text("\ue000", 10) == "\ue000"


def test_a_story_edit_changes_words_not_its_shot_plan():
    from app.motion import review

    script = {"schema": "motion/1", "template": "story", "title": "Struck",
              "cast": {"roy": {"model": "mpfb:ranger", "look": "a ranger"}},
              "scenes": [{"kind": kind, "say": say, "place": "lake",
                          "shots": [{"cut_on": "his", "subject": "roy", "action": "idle", "expression": "neutral",
                                     "camera": "push_in", "size": "medium", "shows": "x"}]}
                         for kind, say in (("hook", "His hair was on fire."), ("beat", "It hit him again."),
                                           ("beat", "He ran."), ("outro", "Untouched."))]}
    edited = review.beats(script)
    edited[1]["say"] = "It hit him once more."
    out, moved = review.rebuild(script, edited)
    assert out["scenes"][1]["say"] == "It hit him once more."
    assert out["scenes"][1]["shots"] == script["scenes"][1]["shots"]
    assert all(k == v for k, v in moved.items())
    assert set(review.LIMITS["story"]) >= {"title", "say"}


def test_a_story_job_speaks_english_only():
    import pytest

    from saas.auth.errors import ApiError
    from saas.jobs import service

    base = {"output": "motion", "prompt": "The dog came back three times", "template": "story"}
    assert service.parse_options({**base, "language": "en"}).template == "story"
    with pytest.raises(ApiError):
        service.parse_options({**base, "language": "hi"})


# ---------------------------------------------------------------- cycle-10 regressions (#262, #263)

def _story(template="story"):
    return {"schema": 2, "template": template, "title": "Struck",
            "cast": {"roy": {"model": "mpfb:ranger", "size": 1.66, "dim": "h", "look": "a ranger"}},
            "scenes": [{"kind": kind, "say": say, "place": "lake",
                        "shots": [{"cut_on": "his", "subject": "roy", "action": "idle",
                                   "expression": "neutral", "camera": "push_in", "size": "medium",
                                   "shows": "x"}]}
                       for kind, say in (("hook", "His hair was on fire."), ("beat", "It hit him again."),
                                         ("beat", "He ran."), ("outro", "Untouched."))]}


def test_an_infinite_verdict_confidence_is_invalid():
    from app.motion import review

    for bad in (float("inf"), "inf", "Infinity", "1e999", 10 ** 400):
        got = review._verdict({"verdict": "ok", "confidence": bad})
        assert got["confidence"] == 0 and got["verdict"] == "ok", bad
    assert review._verdict({"verdict": "ok", "confidence": "90"})["confidence"] == 90


@pytest.mark.parametrize("confidence", [float("inf"), float("-inf"), "inf", "Infinity", "1e999", 10 ** 400])
def test_an_overflowing_check_confidence_degrades_to_flagged(monkeypatch, confidence):
    from app.clipper import ai
    from app.motion import review

    reply = {"claims": [{"id": "scenes.0", "verdict": "ok", "confidence": confidence},
                        {"id": "scenes.1", "verdict": "wrong", "confidence": confidence,
                         "fix": {"number": 33}}]}
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: reply)
    out = review.check(_facts(), topic="moon", lang="en")
    for beat in ("scenes.0", "scenes.1"):
        assert out["checks"][beat]["confidence"] == 0 and out["checks"][beat]["flagged"], beat
    assert out["script"] == _facts()


def test_a_json_1e999_confidence_extracts_and_degrades(monkeypatch):
    from app.clipper import ai
    from app.metadata import _extract_json
    from app.motion import review

    parsed = _extract_json('{"claims": [{"id": "scenes.0", "verdict": "ok", "confidence": 1e999}]}')
    assert parsed["claims"][0]["confidence"] == float("inf")
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: parsed)
    out = review.check(_facts(), topic="moon", lang="en")
    entry = out["checks"]["scenes.0"]
    assert entry["confidence"] == 0 and entry["verdict"] == "ok" and entry["flagged"]


@pytest.mark.parametrize("template", ["story", "story3d"])
@pytest.mark.parametrize("say", [12345, ["a"], {"a": 1}, []])
def test_a_story_fix_with_non_string_say_never_stores_raw(monkeypatch, template, say):
    from app.clipper import ai
    from app.motion import review

    script = _story(template)
    reply = {"claims": [{"id": "scenes.1", "verdict": "wrong", "confidence": 95, "fix": {"say": say}},
                        *[{"id": f"scenes.{i}", "verdict": "ok", "confidence": 95} for i in (0, 2, 3)]]}
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: reply)
    out = review.check(script, topic="struck", lang="en")
    got = out["script"]["scenes"][1]["say"]
    entry = out["checks"]["scenes.1"]
    assert isinstance(got, str) and got
    if template == "story3d":  # story3d degrades the fix; story coerces it through story.clean
        assert entry["flagged"] and "corrected" not in entry and out["script"] == script


@pytest.mark.parametrize("template", ["story", "story3d"])
def test_a_string_say_fix_still_applies_and_records_correction(monkeypatch, template):
    from app.clipper import ai
    from app.motion import review
    from app.motion.cartoon import product

    script = _story(template)
    reply = {"claims": [{"id": "scenes.1", "verdict": "wrong", "confidence": 95,
                         "fix": {"say": "It hit him once more."}},
                        *[{"id": f"scenes.{i}", "verdict": "ok", "confidence": 95} for i in (0, 2, 3)]]}
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: reply)
    out = review.check(script, topic="struck", lang="en")
    entry = out["checks"]["scenes.1"]
    assert out["script"]["scenes"][1]["say"] == "It hit him once more."
    assert entry["corrected"] == {"say": ["It hit him again.", "It hit him once more."]} and not entry["flagged"]
    assert product.board_for(out["script"])["lines"]


@pytest.mark.parametrize("template", ["story", "story3d"])
def test_a_rewrite_with_a_non_string_say_is_refused(monkeypatch, template):
    from app.clipper import ai
    from app.motion import review

    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: {
        "beat": {"say": 12345}, "verdict": "ok", "confidence": 90})
    assert review.rewrite(_story(template), "scenes.1", topic="struck", lang="en", tone="curious") is None


def test_story_rebuild_coerces_a_non_string_say_through_clean():
    from app.motion import review
    from app.motion.cartoon import product

    script = _story()
    edited = review.beats(script)
    edited[1]["say"] = 12345
    out, _moved = review.rebuild(script, edited)
    assert out["template"] == "story" and out["scenes"][1]["say"] == "12345"
    assert product.board_for(out)["lines"]


def test_story3d_rebuild_refuses_a_non_string_say():
    from app.motion import review

    script = _story("story3d")
    edited = review.beats(script)
    edited[1]["say"] = 12345
    with pytest.raises(ValueError):
        review.rebuild(script, edited)


# ---------------------------------------------------------------- cycle-3 regressions (#111, #117, #118)

def test_a_cancel_while_the_motion_result_is_saved_still_wins(client, core, saas_db, gha, monkeypatch):
    """#111: _succeed read cancel_requested from its own stale identity map; cancel during row building was lost."""
    from saas.billing import ledger
    from saas.db import SessionLocal
    from saas.jobs import engine as engine_mod, service, storage
    from saas.models.jobs import Clip, Job
    from saas.render.monitor import finalizer

    u, h, job, _w, _e = _reviewed(client, saas_db, "stale-cancel@example.com")
    service.confirm_script(saas_db, u.id, job["id"], accept_flags=True)
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    row.status, row.stage, row.attempts = "rendering", "rendering", 1
    saas_db.commit()
    out_dir = storage.job_dir(u.id, job["id"]) / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    vid = out_dir / "motion.mp4"
    vid.write_bytes(engine_mod._MOCK_MP4)

    real_held, fired = ledger.held, {"n": 0}

    def held_then_cancel(db, job_id, **kw):
        if fired["n"] == 0:
            fired["n"] += 1
            db2 = SessionLocal()
            try:
                service.cancel_job(db2, u.id, job_id)
            finally:
                db2.close()
        return real_held(db, job_id, **kw)

    monkeypatch.setattr(ledger, "held", held_then_cancel)
    finalizer(SessionLocal)._succeed(job["id"], {"source": {}, "clips": [{"path": str(vid), "duration_s": 40.0}]},
                                     out_dir)
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    assert fired["n"] == 1 and row.cancel_requested
    assert row.status == "canceled" and row.credits_charged == 0 and row.credits_reserved == 0
    assert _balance(saas_db, u) == 50
    assert saas_db.query(Clip).filter(Clip.job_id == job["id"]).count() == 0


def test_a_failed_rewrite_does_not_use_up_the_quota(client, core, saas_db, gha):
    """#117: a rewrite the AI could not produce still incremented the rewrite counter."""
    from saas.jobs.engine import MockEngine
    from saas.models.jobs import Job

    class NoneRewrite(MockEngine):
        def motion_rewrite(self, **kw):
            self._motion_step("rewrite")
            return None

    u, h, job, _w, _e = _reviewed(client, saas_db, "rwfail@example.com")
    r = client.post(f"/api/jobs/{job['id']}/script/rewrite", json={"beat": "scenes.1"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "queued"
    _worker(NoneRewrite())[0].run_one()
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    assert row.status == "review" and row.script["rewrites"] == 0
    assert "couldn't rewrite" in (row.notes or [""])[0]
    view = client.get(f"/api/jobs/{job['id']}/script", headers=h).json()
    assert view["rewrites_left"] == 3 and view["status"] == "review"


def test_a_cancel_before_the_motion_handoff_ends_canceled_with_no_dispatch(client, core, saas_db, gha, monkeypatch):
    """#118: a cancel landing after the claim was ignored: _render_motion handed the script to a runner anyway."""
    from saas.db import SessionLocal
    from saas.jobs import service
    from saas.jobs.worker import Worker
    from saas.models.jobs import Job
    from saas.models.render import RenderDispatch

    u, h, job, w, _e = _reviewed(client, saas_db, "prehandoff@example.com")
    r = client.post(f"/api/jobs/{job['id']}/confirm", json={"accept_flags": True}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "queued"
    orig = Worker._render_motion

    def cancel_first(self, job_id, options, state, watermark, *, local_only):
        db2 = SessionLocal()
        try:
            service.cancel_job(db2, u.id, job_id)
        finally:
            db2.close()
        return orig(self, job_id, options, state, watermark, local_only=local_only)

    monkeypatch.setattr(Worker, "_render_motion", cancel_first)
    w.run_one()
    saas_db.expire_all()
    row = saas_db.get(Job, job["id"])
    assert row.cancel_requested and row.status == "canceled"
    assert row.credits_charged == 0 and row.credits_reserved == 0 and _balance(saas_db, u) == 50
    assert not gha.dispatches
    assert saas_db.query(RenderDispatch).filter(RenderDispatch.job_id == job["id"]).count() == 0


def test_story_edits_reject_what_the_cartoon_cannot_draw(client, core, saas_db, gha):
    """#116: an undrawable story edit was accepted and failed only at render, after TTS was paid."""
    from saas.auth.errors import ApiError
    from saas.jobs import service
    from saas.models.jobs import Job

    u, _h, job, _w, _e = _reviewed(client, saas_db, "story-edit@example.com")
    row = saas_db.get(Job, job["id"])
    story_script = {"title": "T", "template": "story",
                    "cast": {"roy": {"model": "mpfb:ranger", "size": 1.75, "dim": "h", "look": ""}},
                    "scenes": [{"kind": "beat", "say": f"Line {i} spoken here now", "place": "lake",
                                "shots": [{"subject": "roy", "action": "run", "expression": "neutral",
                                           "camera": "push_in", "size": "medium", "props": ["rod"],
                                           "place": "lake", "cut_on": "Line"}]} for i in range(4)]}
    row.script = {"script": story_script, "checked": True, "checks": {}, "confirmed": False, "rewrites": 0,
                  "post": {"title": "T", "description": "d", "hashtags": []}}
    saas_db.commit()
    good = [{"id": f"scenes.{i}", "say": f"Line {i} spoken here now", "place": "lake",
             "shots": [{"subject": "roy", "action": "run", "expression": "neutral",
                        "camera": "push_in", "size": "medium", "props": ["rod"],
                        "place": "lake", "cut_on": "Line"}]} for i in range(4)]
    view = service.update_script(saas_db, u.id, job["id"], beats=good)
    assert view["beats"][0]["shots"][0]["action"] == "run"
    bad = [dict(b, shots=[{"subject": "ghost", "action": "bogus_action_xyz", "expression": "neutral",
                           "camera": "push_in", "size": "medium", "props": ["office_laptop"],
                           "place": "office", "cut_on": "Line"}]) for b in good]
    with pytest.raises(ApiError) as err:
        service.update_script(saas_db, u.id, job["id"], beats=bad)
    assert err.value.status == 400 and err.value.code == "invalid_script"


# ---------------------------------------------------------------- cycle-11 regressions (#276, #278)

@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan")])
def test_a_non_finite_check_fix_is_dropped_and_the_beat_flagged(monkeypatch, bad):
    """#278: a 1e999/Infinity/NaN fix value stored raw in corrected made GET/PUT /script 500 forever."""
    import json

    from app.clipper import ai
    from app.motion import review

    script = _facts()
    reply = {"claims": [{"id": "scenes.0", "verdict": "wrong", "confidence": 95, "fix": {"say": bad}},
                        *[{"id": f"scenes.{i}", "verdict": "ok", "confidence": 95} for i in (1, 2, 3)]]}
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: reply)
    out = review.check(script, topic="moon", lang="en")
    entry = out["checks"]["scenes.0"]
    assert entry["flagged"] and "corrected" not in entry
    assert out["script"]["scenes"][0]["say"] == script["scenes"][0]["say"]
    json.dumps(out, ensure_ascii=False, allow_nan=False)  # the stored review JSON must serialise


def test_a_mixed_fix_with_one_non_finite_field_is_dropped_wholesale(monkeypatch):
    """#278 (reviewer): a valid sibling field must not be applied unflagged while the bad one is dropped."""
    import json

    from app.clipper import ai
    from app.motion import review

    script = _facts()
    original = dict(script["scenes"][1])
    reply = {"claims": [{"id": "scenes.0", "verdict": "ok", "confidence": 95},
                        {"id": "scenes.1", "verdict": "wrong", "confidence": 95,
                         "fix": {"say": float("inf"), "headline": "Fixed headline"}},
                        *[{"id": f"scenes.{i}", "verdict": "ok", "confidence": 95} for i in (2, 3)]]}
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: reply)
    out = review.check(script, topic="moon", lang="en")
    entry = out["checks"]["scenes.1"]
    assert entry["flagged"] and "corrected" not in entry
    assert out["script"]["scenes"][1] == original
    json.dumps(out, ensure_ascii=False, allow_nan=False)


def test_a_non_finite_fix_does_not_lock_the_review_screen(client, core, saas_db, gha, monkeypatch):
    """#278 verbatim: after an inf fix the job still reaches review and GET/PUT /script answer 200."""
    from app.clipper import ai
    from app.motion import review
    from saas.jobs.engine import MockEngine

    class InfFix(MockEngine):
        def motion_check(self, *, options, script):
            self._motion_step("check")
            return review.check(script, topic=options.get("prompt") or "moon", lang="en")

    reply = {"claims": [{"id": "scenes.0", "verdict": "wrong", "confidence": 95, "fix": {"say": float("inf")}},
                        *[{"id": f"scenes.{i}", "verdict": "ok", "confidence": 95} for i in (1, 2, 3, 4, 5)]]}
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **kw: reply)
    u, h, job, _w, _e = _reviewed(client, saas_db, "inf-fix@example.com", engine=InfFix())
    r = client.get(f"/api/jobs/{job['id']}/script", headers=h)
    assert r.status_code == 200, r.text
    view = r.json()
    first = view["beats"][0]["check"]
    assert first["flagged"] and "corrected" not in first
    beats = [{k: v for k, v in b.items() if k != "check"} for b in view["beats"]]
    r = client.put(f"/api/jobs/{job['id']}/script", json={"beats": beats, "heading": view["heading"]}, headers=h)
    assert r.status_code == 200, r.text


def test_the_story_review_ui_never_sends_structured_beat_fields(client, core, saas_db, gha):
    """#276: app-motion.js stringified a story beat's shots array to "[object Object]", so any edit PUT 400ed."""
    import json
    import shutil
    import subprocess

    from saas.models.jobs import Job

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    js = Path(__file__).resolve().parents[2] / "saas" / "web" / "static" / "js" / "app-motion.js"
    script = """
globalThis.window = { __dsSiteReady: true };
class Node { constructor() { this.children = []; } }
class Text extends Node { constructor(t) { super(); this.textContent = t; } }
class El extends Node {
  constructor(tag) { super(); this.tagName = tag; this.dataset = {}; this.attrs = {}; this.value = ""; }
  setAttribute(k, v) { this.attrs[k] = v;
    if (k.startsWith("data-")) this.dataset[k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = v; }
  addEventListener() {}
  append(...kids) { for (const c of kids.flat()) this.children.push(c); }
  querySelectorAll(sel) {
    let current = [this];
    for (const part of sel.trim().split(/\\s+/)) {
      const key = part.match(/^\\[([a-z-]+)\\]$/)[1]; const next = [];
      const walk = (el) => { for (const c of el.children || []) if (c instanceof El) { if (key in c.attrs) next.push(c); walk(c); } };
      current.forEach(walk); current = next;
    }
    return current;
  }
}
globalThis.Node = Node;
globalThis.document = { createElement: (t) => new El(t), createTextNode: (t) => new Text(t),
  querySelector: () => null, querySelectorAll: () => [], addEventListener: () => {}, cookie: "" };
globalThis.location = { pathname: "/app/jobs/x", search: "", href: "http://x/" };
const m = await import(%s);
const beat = { id: "scenes.1", kind: "beat", say: "It hit him again.", place: "lake",
  shots: [{ subject: "roy", action: "run" }] };
const card = m.beatCard(beat, 1, { editable: true, rewrites_left: 1, limits: {} }, () => {});
card.querySelectorAll("[data-key]").forEach((i) => { if (i.dataset.key === "say") i.value = "It hit him once more."; });
const box = document.createElement("div"); box.append(card);
console.log(JSON.stringify(m.collect(box)));
""" % json.dumps(js.as_uri())
    run = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60,
                         cwd=str(Path(__file__).resolve().parents[2]))
    assert run.returncode == 0, run.stderr[-1200:]
    payload = json.loads(run.stdout)
    assert payload["beats"] == [{"id": "scenes.1", "say": "It hit him once more.", "place": "lake"}]

    # and that exact payload shape is accepted by PUT /script (the server preserves the omitted shots)
    u, h, job, _w, _e = _reviewed(client, saas_db, "story-ui@example.com")
    row = saas_db.get(Job, job["id"])
    story_script = {"title": "T", "template": "story",
                    "cast": {"roy": {"model": "mpfb:ranger", "size": 1.75, "dim": "h", "look": ""}},
                    "scenes": [{"kind": "beat", "say": f"Line {i} spoken here now", "place": "lake",
                                "shots": [{"subject": "roy", "action": "run", "expression": "neutral",
                                           "camera": "push_in", "size": "medium", "props": ["rod"],
                                           "place": "lake", "cut_on": "Line"}]} for i in range(4)]}
    row.script = {"script": story_script, "checked": True, "checks": {}, "confirmed": False, "rewrites": 0,
                  "post": {"title": "T", "description": "d", "hashtags": []}}
    saas_db.commit()
    beats = []
    for i in range(4):
        beats.append(payload["beats"][0] if i == 1 else
                     {"id": f"scenes.{i}", "say": f"Line {i} spoken here now", "place": "lake"})
    r = client.put(f"/api/jobs/{job['id']}/script", json={"beats": beats, "heading": {"title": "T"}}, headers=h)
    assert r.status_code == 200, r.text
    saas_db.expire_all()
    saved = saas_db.get(Job, job["id"]).script["script"]
    assert saved["scenes"][1]["say"] == "It hit him once more."
    assert saved["scenes"][1]["shots"] == story_script["scenes"][1]["shots"]
