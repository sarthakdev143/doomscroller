"""/_render/v1: every endpoint needs the job's own live token (wrong job, expired, tampered, finished job and
superseded hand-off are all refused), uploads are size-checked, resumable and sha256-verified, names are
allowlisted, and the middleware caps bodies before any route runs."""
from __future__ import annotations

import hashlib

import pytest

from core_fixtures import core, csrf, login, make_user  # noqa: F401
from render_fixtures import bearer_for, create_job, dispatch_of, gha, sources, worker  # noqa: F401


@pytest.fixture()
def handed(client, core, saas_db, sources, gha):
    make_user(saas_db, "ep@example.com", plan="studio", credits=50)
    h = login(client, "ep@example.com")
    job = create_job(client, h)
    worker().run_one()
    return {"job": job, "h": h, "auth": bearer_for(saas_db, job["id"]), "base": f"/_render/v1/jobs/{job['id']}"}


def _spec(client, handed):
    r = client.get(f"{handed['base']}/spec", headers=handed["auth"])
    assert r.status_code == 200, r.text
    return r.json()


def test_spec_needs_the_jobs_own_live_token(client, saas_db, handed):
    from saas.models.jobs import Job
    from saas.models.render import RenderDispatch
    from saas.render import tokens

    base, job_id = handed["base"], handed["job"]["id"]
    assert client.get(f"{base}/spec").status_code == 401
    assert client.get(f"{base}/spec", headers={"Authorization": "Bearer nonsense"}).json()["error"] == "invalid_token"
    d = dispatch_of(saas_db, job_id)
    forged = tokens.mint_job_token(d.id, job_id, d.token_exp + 60)  # a validly signed token that was never issued
    assert client.get(f"{base}/spec", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    tampered = handed["auth"]["Authorization"][:-2] + ("AA" if not handed["auth"]["Authorization"].endswith("AA") else "BB")
    assert client.get(f"{base}/spec", headers={"Authorization": tampered}).status_code == 401
    other = create_job(client, handed["h"])
    r = client.get(f"/_render/v1/jobs/{other['id']}/spec", headers=handed["auth"])
    assert r.status_code == 403 and r.json()["error"] == "wrong_job"
    spec = _spec(client, handed)
    assert spec["protocol"] == 3 and spec["source"]["size"] > 0 and spec["options"]["clips"] == 2
    assert spec["source"]["meta"]["title"] == "Mock source" and spec["capabilities"]["deepgram"] is True
    assert dispatch_of(saas_db, job_id).state == "running"
    # expired
    row = saas_db.get(RenderDispatch, d.id)
    issued = row.token_exp
    row.token_exp = 1000
    saas_db.commit()
    stale = {"Authorization": f"Bearer {tokens.mint_job_token(d.id, job_id, 1000)}"}
    assert client.get(f"{base}/spec", headers=stale).json()["error"] == "token_expired"
    row.token_exp = issued
    saas_db.commit()
    # superseded hand-off
    row.state = "superseded"
    saas_db.commit()
    r = client.get(f"{base}/spec", headers=handed["auth"])
    assert r.status_code == 409 and r.json()["error"] == "dispatch_inactive"
    row.state = "running"
    saas_db.commit()
    # finished job
    j = saas_db.get(Job, job_id)
    j.status = "done"
    saas_db.commit()
    assert client.get(f"{base}/spec", headers=handed["auth"]).status_code == 410


def test_every_endpoint_refuses_without_the_token(client, handed):
    base = handed["base"]
    for method, path in (("GET", "/spec"), ("GET", "/source"), ("GET", "/assets/a0"), ("POST", "/progress"),
                         ("PUT", "/files?path=a.mp4&offset=0&total=1&sha256=" + "0" * 64), ("POST", "/result"),
                         ("POST", "/failure")):
        r = client.request(method, base + path, json={} if method == "POST" else None)
        assert r.status_code == 401, (method, path, r.status_code)
    assert client.get("/_render/v1/ping").status_code == 401


def test_source_streams_and_resumes_with_range(client, saas_db, handed):
    from saas.jobs import storage

    _spec(client, handed)
    d = dispatch_of(saas_db, handed["job"]["id"])
    want = storage.resolve(d.source_path).read_bytes()
    r = client.get(f"{handed['base']}/source", headers=handed["auth"])
    assert r.status_code == 200 and r.content == want and r.headers["cache-control"] == "no-store"
    r = client.get(f"{handed['base']}/source", headers={**handed["auth"], "Range": "bytes=100-"})
    assert r.status_code == 206 and r.content == want[100:]


def test_progress_moves_the_job_page_and_carries_cancel(client, saas_db, handed):
    _spec(client, handed)
    r = client.post(f"{handed['base']}/progress", json={"stage": "selecting", "progress": 0.4}, headers=handed["auth"])
    assert r.status_code == 200 and r.json()["cancel"] is False
    body = client.get(f"/api/jobs/{handed['job']['id']}", headers=handed["h"]).json()
    assert body["stage"] == "selecting" and body["progress"] == 0.4
    client.post(f"/api/jobs/{handed['job']['id']}/cancel", headers={**handed["h"], **csrf(client)})
    r = client.post(f"{handed['base']}/progress", json={"stage": "rendering", "progress": 0.5}, headers=handed["auth"])
    assert r.status_code == 410 and r.json()["error"] == "job_canceled"  # the runner stops; the monitor finishes it


def _put(client, handed, path, data, *, offset=0, total=None, sha=None):
    total = len(data) if total is None else total
    return client.put(f"{handed['base']}/files", params={"path": path, "offset": offset, "total": total,
                                                       "sha256": sha or hashlib.sha256(data).hexdigest()},
                      content=data, headers={**handed["auth"], "Content-Type": "application/octet-stream"})


def test_uploads_resume_verify_and_refuse_bad_names(client, saas_db, handed, monkeypatch):
    from saas.render.config import render_settings

    _spec(client, handed)
    for bad in ("../x.mp4", "/abs.mp4", "a\\b.mp4", "con.mp4", "c:x.mp4", "a/b/c/d.mp4", "x.exe", "x.mp4.part", ".hidden"):
        assert _put(client, handed, bad, b"x").status_code == 400, bad
    whole = b"0123456789" * 1000
    sha = hashlib.sha256(whole).hexdigest()
    r = _put(client, handed, "clip_01_assets/meme_0.gif", whole[:4000], total=len(whole), sha=sha)
    assert r.status_code == 200 and r.json() == {"have": 4000, "complete": False}
    r = _put(client, handed, "clip_01_assets/meme_0.gif", whole[:10], offset=0, total=len(whole), sha=sha)
    assert r.status_code == 409 and r.json()["have"] == 4000  # resume from what the server has
    r = _put(client, handed, "clip_01_assets/meme_0.gif", whole[4000:], offset=4000, total=len(whole), sha=sha)
    assert r.json() == {"have": len(whole), "complete": True}
    r = _put(client, handed, "clip_01_assets/meme_0.gif", whole, total=len(whole), sha=sha)
    assert r.json()["complete"] is True  # a retry after a lost answer is fine
    r = _put(client, handed, "bad.mp4", b"abc", sha="0" * 64)
    assert r.status_code == 422 and r.json()["error"] == "sha_mismatch"
    r = _put(client, handed, "more.mp4", b"abcd", total=3)
    assert r.status_code == 413  # more bytes than total allows
    monkeypatch.setattr(render_settings, "render_max_file_mb", 1)
    assert _put(client, handed, "huge.mp4", b"x", total=2 * 1024 * 1024).json()["error"] == "file_too_large"
    monkeypatch.setattr(render_settings, "render_max_files", 1)
    assert _put(client, handed, "another.mp4", b"x").json()["error"] == "too_many_files"


def test_part_size_and_job_total_are_capped(client, saas_db, handed, monkeypatch):
    from saas.render.config import render_settings

    _spec(client, handed)
    monkeypatch.setattr(render_settings, "render_part_mb", 1)
    blob = b"z" * (1024 * 1024 + 10)
    r = _put(client, handed, "big.mp4", blob)
    assert r.status_code == 413
    monkeypatch.setattr(render_settings, "render_part_mb", 90)
    monkeypatch.setattr(render_settings, "render_max_job_mb", 1)
    assert _put(client, handed, "big.mp4", blob).json()["error"] == "job_too_large"


def test_the_middleware_caps_render_bodies(client, handed):
    r = client.post(f"{handed['base']}/progress", content=b"{" + b" " * (2 * 1024 * 1024) + b"}",
                    headers={**handed["auth"], "Content-Type": "application/json"})
    assert r.status_code == 413


def test_result_must_name_only_uploaded_files(client, saas_db, handed):
    _spec(client, handed)
    r = client.post(f"{handed['base']}/result", json={"result": {"clips": [{"path": "clip_01.mp4"}]}, "files": []},
                    headers=handed["auth"])
    assert r.status_code == 400 and r.json()["error"] == "missing_file"
    r = client.post(f"{handed['base']}/result", json={"result": {"clips": "nope"}}, headers=handed["auth"])
    assert r.status_code == 400
    assert dispatch_of(saas_db, handed["job"]["id"]).state == "running"


def test_malformed_result_shapes_are_400_not_500(client, saas_db, handed):
    """Regression (universe-05 F1): non-dict file items / null sha / non-list renditions or
    warnings used to 500 (or silently force a fallback re-render) instead of a clean 400."""
    _spec(client, handed)
    base = {"result": {"clips": [{"path": "clip_01.mp4"}], "warnings": [], "moments_found": 1}, "files": []}
    r = client.post(f"{handed['base']}/result", json={**base, "files": ["nope.mp4"]}, headers=handed["auth"])
    assert r.status_code == 400 and r.json()["error"] == "bad_result"
    r = client.post(f"{handed['base']}/result",
                    json={**base, "files": [{"path": "nope.mp4", "sha256": None, "size": None}]}, headers=handed["auth"])
    assert r.status_code == 400 and r.json()["error"] == "missing_file"
    r = client.post(f"{handed['base']}/result",
                    json={"result": {"clips": [{"path": "clip_01.mp4", "renditions": 5}], "warnings": []}, "files": []},
                    headers=handed["auth"])
    assert r.status_code == 400 and r.json()["error"] == "bad_result"
    r = client.post(f"{handed['base']}/result",
                    json={"result": {"clips": [{"path": "clip_01.mp4"}], "warnings": 5}, "files": []},
                    headers=handed["auth"])
    assert r.status_code == 400 and r.json()["error"] == "bad_result"
    assert dispatch_of(saas_db, handed["job"]["id"]).state == "running"


def test_failure_reports_split_into_job_failures_and_fallbacks(client, saas_db, handed, gha):
    from saas.billing import ledger
    from saas.models.core import User

    _spec(client, handed)
    r = client.post(f"{handed['base']}/failure", json={"kind": "infra", "code": "render_failed"}, headers=handed["auth"])
    assert r.json()["action"] == "fallback"
    assert dispatch_of(saas_db, handed["job"]["id"]).state == "fallback"
    r = client.post(f"{handed['base']}/failure", json={"kind": "job", "code": "no_moments"}, headers=handed["auth"])
    assert r.status_code == 409  # the token died with the hand-off
    # a definitive job failure on a fresh hand-off fails the job and returns the credits
    job2 = create_job(client, handed["h"])
    worker().run_one()
    auth2, base2 = bearer_for(saas_db, job2["id"]), f"/_render/v1/jobs/{job2['id']}"
    client.get(f"{base2}/spec", headers=auth2)
    r = client.post(f"{base2}/failure", json={"kind": "job", "code": "no_moments", "message": "no usable moments"},
                    headers=auth2)
    assert r.json()["action"] == "failed"
    body = client.get(f"/api/jobs/{job2['id']}", headers=handed["h"]).json()
    assert body["status"] == "failed" and body["error"]["code"] == "no_moments"
    saas_db.expire_all()
    u = saas_db.query(User).filter(User.email == "ep@example.com").one()
    assert ledger.balance(saas_db, u.id) == 50 - 5  # only the first job is still reserved


def test_ping_takes_a_selftest_token(client):
    from saas.render import tokens

    r = client.get("/_render/v1/ping", headers={"Authorization": f"Bearer {tokens.mint_selftest_token(60)}"})
    assert r.status_code == 200 and r.json() == {"ok": True, "protocol": 1}
    assert not tokens.selftest_token_valid(tokens.mint_selftest_token(-5))


def test_failed_tokens_are_rate_limited_per_address(client, handed):
    codes = [client.get(f"{handed['base']}/spec", headers={"Authorization": "Bearer rt1.rd_x.1.y"}).status_code
             for _ in range(35)]
    assert codes[0] == 401 and codes[-1] == 429


# ---------------------------------------------------------------- cycle-3 regressions (#112, #113, #114)

def test_stuck_jobs_with_a_live_dispatch_are_not_requeued(client, core, saas_db, handed, gha):
    """#112: recover_stuck requeued a job whose runner still owned it, so two renders ran at once."""
    from datetime import timedelta

    from saas.common import utcnow
    from saas.jobs.worker import Worker
    from saas.models.jobs import Job

    job_id = handed["job"]["id"]
    d = dispatch_of(saas_db, job_id)
    assert d.state == "dispatched"
    saas_db.expire_all()
    row = saas_db.get(Job, job_id)
    was = row.status
    row.heartbeat_at = utcnow() - timedelta(minutes=core.job_stuck_minutes + 1)
    saas_db.commit()
    assert Worker().recover_stuck() == {"requeued": 0, "failed": 0}
    saas_db.expire_all()
    row = saas_db.get(Job, job_id)
    assert row.status == was and row.worker_id
    assert dispatch_of(saas_db, job_id).state == "dispatched"


def test_rejected_upload_bytes_are_not_charged_to_the_job(client, saas_db, handed, monkeypatch):
    """#113: a sha-mismatched PUT was counted against the job budget, so the corrected retry got 413."""
    from saas.render.config import render_settings

    monkeypatch.setattr(render_settings, "render_max_job_mb", 1)
    _spec(client, handed)
    data = b"\x00" * (600 * 1024)
    bad = _put(client, handed, "clip_01.mp4", data, sha=hashlib.sha256(b"other").hexdigest())
    assert bad.status_code == 422 and bad.json()["error"] == "sha_mismatch"
    saas_db.expire_all()
    assert dispatch_of(saas_db, handed["job"]["id"]).bytes_received == 0
    good = _put(client, handed, "clip_01.mp4", data)
    assert good.status_code == 200 and good.json() == {"have": len(data), "complete": True}
    saas_db.expire_all()
    assert dispatch_of(saas_db, handed["job"]["id"]).bytes_received == len(data)


def test_stuck_jobs_with_a_dead_local_dispatch_are_requeued(client, core, saas_db, handed, gha):
    """#112 follow-up: a hand-off stuck in "local" whose fallback worker died is not held by the monitor."""
    from datetime import timedelta

    from saas.common import utcnow
    from saas.jobs.worker import Worker
    from saas.models.jobs import Job

    job_id = handed["job"]["id"]
    d = dispatch_of(saas_db, job_id)
    d.state, d.local_worker = "local", "dead-worker"
    saas_db.commit()
    saas_db.expire_all()
    row = saas_db.get(Job, job_id)
    row.heartbeat_at = utcnow() - timedelta(minutes=core.job_stuck_minutes + 1)
    saas_db.commit()
    assert Worker().recover_stuck()["requeued"] == 1
    saas_db.expire_all()
    assert saas_db.get(Job, job_id).status == "queued"


def test_partial_uploads_are_counted_against_the_job_budget(client, saas_db, handed, monkeypatch):
    """#113 follow-up: an uncharged half-file plus another completed file could pass the job cap."""
    from saas.render.config import render_settings

    monkeypatch.setattr(render_settings, "render_max_job_mb", 1)
    monkeypatch.setattr(render_settings, "render_part_mb", 1)
    _spec(client, handed)
    a = b"a" * (600 * 1024)
    b = b"b" * (800 * 1024)
    b_sha = hashlib.sha256(b).hexdigest()
    half = _put(client, handed, "b.mp4", b[:400 * 1024], total=len(b), sha=b_sha)
    assert half.status_code == 200 and half.json() == {"have": 400 * 1024, "complete": False}
    assert _put(client, handed, "a.mp4", a).status_code == 200  # fits beside the half-file
    rest = _put(client, handed, "b.mp4", b[400 * 1024:], offset=400 * 1024, total=len(b), sha=b_sha)
    assert rest.status_code == 413 and rest.json()["error"] == "job_too_large", rest.text
    saas_db.expire_all()
    assert dispatch_of(saas_db, handed["job"]["id"]).bytes_received == len(a)


def test_a_file_larger_than_the_job_cap_sent_in_chunks_is_stopped(client, saas_db, handed, monkeypatch):
    """#113 follow-up: a file over the cap could be completed in two chunks because the first was uncharged."""
    from saas.render.config import render_settings

    monkeypatch.setattr(render_settings, "render_part_mb", 1)
    monkeypatch.setattr(render_settings, "render_max_job_mb", 1)
    _spec(client, handed)
    big = b"c" * (1200 * 1024)
    big_sha = hashlib.sha256(big).hexdigest()
    first = _put(client, handed, "big.mp4", big[:1024 * 1024], total=len(big), sha=big_sha)
    assert first.status_code == 200 and first.json() == {"have": 1024 * 1024, "complete": False}
    second = _put(client, handed, "big.mp4", big[1024 * 1024:], offset=1024 * 1024, total=len(big), sha=big_sha)
    assert second.status_code == 413 and second.json()["error"] == "job_too_large", second.text
    saas_db.expire_all()
    assert dispatch_of(saas_db, handed["job"]["id"]).bytes_received == 0


def _uploaded(client, handed, name, data):
    r = _put(client, handed, name, data)
    assert r.status_code == 200 and r.json()["complete"] is True, r.text
    return {"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _result(client, handed, clips, files, source=None, **extra):
    return client.post(f"{handed['base']}/result", headers=handed["auth"],
                       json={"result": {"source": {} if source is None else source, "clips": clips,
                                        "warnings": [], **extra}, "files": files})


def test_result_rejects_empty_clips_and_bad_values(client, saas_db, handed):
    """#114: empty clips, strings/booleans for numbers, a non-dict rendition and a bad source must be 400 bad_result."""
    _spec(client, handed)
    f = _uploaded(client, handed, "clip_01.mp4", b"\x01" * 64)
    good_clip = {"path": "clip_01.mp4", "duration_s": 30.0, "start_s": 0.0, "end_s": 30.0, "score": 80.0,
                 "renditions": []}
    for clips, source in (([], {}),
                          ([{**good_clip, "duration_s": "abc"}], {}),
                          ([{**good_clip, "duration_s": True}], {}),
                          ([{**good_clip, "start_s": "0"}], {}),
                          ([{**good_clip, "score": True}], {}),
                          ([{**good_clip, "renditions": ["not-a-dict"]}], {}),
                          ([{**good_clip, "renditions": [{"path": "clip_01.mp4", "duration_s": "x"}]}], {}),
                          ([good_clip], "nope"),
                          ([good_clip], {"duration_s": "abc"}),
                          ([good_clip], {"duration_s": True})):
        r = _result(client, handed, clips, [f], source=source)
        assert r.status_code == 400 and r.json()["error"] == "bad_result", (clips, source, r.text)
    assert dispatch_of(saas_db, handed["job"]["id"]).state == "running"
    r = _result(client, handed, [good_clip], [f], source={"duration_s": 300})
    assert r.status_code == 200 and r.json()["status"] == "done", r.text


def test_result_rejects_an_uploaded_file_no_clip_uses(client, saas_db, handed):
    """#114: an extra uploaded file was moved into the job folder with no row naming it (orphan on done)."""
    from saas.jobs import storage
    from saas.models.jobs import Clip, Job

    _spec(client, handed)
    clip = _uploaded(client, handed, "clip_01.mp4", b"\x02" * 64)
    extra = _uploaded(client, handed, "extra.mp4", b"\x03" * 64)
    r = _result(client, handed, [{"path": "clip_01.mp4", "duration_s": 30.0}], [clip, extra])
    assert r.status_code == 400 and r.json()["error"] == "bad_result", r.text
    assert dispatch_of(saas_db, handed["job"]["id"]).state == "running"
    saas_db.expire_all()
    row = saas_db.get(Job, handed["job"]["id"])
    out = storage.job_dir(row.user_id, row.id) / "out"
    assert not (out / "extra.mp4").exists() and not (out / "clip_01.mp4").exists()
    assert saas_db.query(Clip).filter(Clip.job_id == row.id).count() == 0
