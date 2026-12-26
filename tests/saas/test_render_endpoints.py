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
