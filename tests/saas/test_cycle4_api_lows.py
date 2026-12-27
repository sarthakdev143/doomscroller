"""Cycle 4 API lows (#57-#61): v1 list param validation, publish/remake Idempotency-Key, upload reads under
jobs:read, and MCP argument-error envelopes (with `supported` preserved)."""
from __future__ import annotations

import json

import pytest

from core_fixtures import core, csrf, login, make_key, make_user  # noqa: F401
from publish_fixtures import YT_OPTS, connected, make_clip, pub  # noqa: F401
from render_fixtures import gha  # noqa: F401
from test_jobs_lifecycle import URL, sources  # noqa: F401
from test_autopilot import CHANNEL, ready, yt  # noqa: F401
from test_mcp_server import rpc, tool
from test_render_e2e import rj  # noqa: F401


@pytest.fixture(autouse=True)
def motion_on(monkeypatch):
    from saas.config import settings

    monkeypatch.setattr(settings, "motion_enabled", True)


def _auth(raw: str) -> dict:
    return {"Authorization": f"Bearer {raw}"}


def _expect_422(r, field: str) -> None:
    assert r.status_code == 422, (r.status_code, r.text)
    data = r.json()
    assert data["error"] == "invalid_request", data
    assert field in data["message"], data
    assert any(f["field"] == field for f in data["fields"]), data


# ---- #57: v1 list params validated at the route, caps identical to the service clamps --------------------------

def test_v1_list_params_are_validated(client, core, saas_db, pub):
    u = make_user(saas_db, "lists@example.com", plan="studio", credits=50)
    auth = _auth(make_key(saas_db, u, ["jobs:read", "clips:read", "publish:read", "publish:write",
                                       "webhooks:read", "webhooks:write"]))
    caps = {"/api/v1/jobs": 100, "/api/v1/clips": 200, "/api/v1/publish/posts": 200,
            "/api/v1/autopilot/queue": 200}
    for path, cap in caps.items():
        for bad in (0, -5, cap + 1):
            _expect_422(client.get(f"{path}?limit={bad}", headers=auth), "limit")
        r = client.get(f"{path}?limit={cap}", headers=auth)
        assert r.status_code == 200, (path, r.text)
    for path in ("/api/v1/jobs", "/api/v1/publish/posts"):
        _expect_422(client.get(f"{path}?status=banana", headers=auth), "status")
    assert client.get("/api/v1/jobs?status=done", headers=auth).status_code == 200
    assert client.get("/api/v1/publish/posts?status=scheduled", headers=auth).status_code == 200

    ep = client.post("/api/v1/webhooks", json={"url": "https://example.com/hook"}, headers=auth)
    assert ep.status_code == 201, ep.text
    base = f"/api/v1/webhooks/{ep.json()['endpoint']['id']}/deliveries"
    for bad in (0, -5, 101):
        _expect_422(client.get(f"{base}?limit={bad}", headers=auth), "limit")
    _expect_422(client.get(f"{base}?status=banana", headers=auth), "status")
    r = client.get(f"{base}?limit=100&status=pending", headers=auth)
    assert r.status_code == 200 and r.json()["deliveries"] == [], r.text


# ---- #58: REST v1 publish create honours Idempotency-Key on retry ----------------------------------------------

def test_v1_publish_create_replays_on_idempotency_key(client, core, saas_db, pub, monkeypatch):
    from saas.models.publish import PublishPost
    from saas.publish.config import publish_settings

    u = make_user(saas_db, "pub-idem@example.com", plan="studio")
    clip = make_clip(saas_db, u)
    login(client, "pub-idem@example.com")
    yt = connected(client, "youtube")
    client.cookies.clear()
    auth = _auth(make_key(saas_db, u, ["publish:write"]))
    body = {"clip_id": clip.id, "account_id": yt["id"], "options": YT_OPTS}
    hdr = {**auth, "Idempotency-Key": "pub-retry-1"}
    first = client.post("/api/v1/publish/posts", json=body, headers=hdr)
    assert first.status_code == 201, first.text
    again = client.post("/api/v1/publish/posts", json=body, headers=hdr)
    assert again.status_code == 201, again.text
    assert again.json()["id"] == first.json()["id"]
    assert saas_db.query(PublishPost).count() == 1
    # No key: a second post for the same clip/account is still the same 409 conflict as before.
    plain = client.post("/api/v1/publish/posts", json=body, headers=auth)
    assert plain.status_code == 409 and plain.json()["error"] == "already_posted"
    # A retry still replays even when daily cap/time checks would now refuse a fresh post.
    monkeypatch.setattr(publish_settings, "max_posts_per_user_day", 0)
    replayed = client.post("/api/v1/publish/posts", json=body, headers=hdr)
    assert replayed.status_code == 201 and replayed.json()["id"] == first.json()["id"], replayed.text


def _pub_api_user(client, saas_db, email):
    u = make_user(saas_db, email, plan="studio")
    clip = make_clip(saas_db, u)
    login(client, email)
    yt = connected(client, "youtube")
    client.cookies.clear()
    auth = _auth(make_key(saas_db, u, ["publish:write"]))
    return u, clip, yt, auth


def test_v1_publish_idempotency_replays_terminal_posts(client, core, saas_db, pub):
    """#217: a keyed retry returns the original post in any state; no fresh scheduled post is queued."""
    from saas.models.publish import PublishPost

    u, clip, yt, auth = _pub_api_user(client, saas_db, "pub-idem-terminal@example.com")
    body = {"clip_id": clip.id, "account_id": yt["id"], "options": YT_OPTS}
    hdr = {**auth, "Idempotency-Key": "pub-term-1"}
    first = client.post("/api/v1/publish/posts", json=body, headers=hdr)
    assert first.status_code == 201, first.text
    pid = first.json()["id"]

    # canceled: dedupe_key cleared, replay still returns the canceled original
    canceled = client.post(f"/api/v1/publish/posts/{pid}/cancel", headers=auth)
    assert canceled.status_code == 200 and canceled.json()["status"] == "canceled", canceled.text
    replay = client.post("/api/v1/publish/posts", json=body, headers=hdr)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == pid and replay.json()["status"] == "canceled", replay.text
    assert saas_db.query(PublishPost).filter(PublishPost.user_id == u.id).count() == 1

    # failed: runner cleared dedupe_key; replay returns the failed original, not a fresh attempt
    clip2 = make_clip(saas_db, u)
    body2 = {"clip_id": clip2.id, "account_id": yt["id"], "options": YT_OPTS}
    hdr2 = {**auth, "Idempotency-Key": "pub-term-2"}
    failed_first = client.post("/api/v1/publish/posts", json=body2, headers=hdr2)
    assert failed_first.status_code == 201, failed_first.text
    fid = failed_first.json()["id"]
    row = saas_db.get(PublishPost, fid)
    row.status = "failed"
    row.dedupe_key = None
    row.error_code = "mock_failed"
    saas_db.commit()
    failed_replay = client.post("/api/v1/publish/posts", json=body2, headers=hdr2)
    assert failed_replay.status_code == 201, failed_replay.text
    assert failed_replay.json()["id"] == fid and failed_replay.json()["status"] == "failed", failed_replay.text
    assert saas_db.query(PublishPost).filter(PublishPost.user_id == u.id).count() == 2

    # published: dedupe_key stays set; replay still returns the published original
    clip3 = make_clip(saas_db, u)
    body3 = {"clip_id": clip3.id, "account_id": yt["id"], "options": YT_OPTS}
    hdr3 = {**auth, "Idempotency-Key": "pub-term-3"}
    pub_first = client.post("/api/v1/publish/posts", json=body3, headers=hdr3)
    assert pub_first.status_code == 201, pub_first.text
    pub_id = pub_first.json()["id"]
    row = saas_db.get(PublishPost, pub_id)
    row.status = "published"
    shared = row.dedupe_key
    saas_db.commit()
    assert shared  # the live-slot guard is still held for published posts
    pub_replay = client.post("/api/v1/publish/posts", json=body3, headers=hdr3)
    assert pub_replay.status_code == 201 and pub_replay.json()["id"] == pub_id, pub_replay.text
    assert pub_replay.json()["status"] == "published", pub_replay.text


def test_v1_publish_idempotency_conflicts_on_changed_payload(client, core, saas_db, pub):
    """#217: the same key on another clip or changed fields is 409 idempotency_conflict naming the post."""
    from saas.models.publish import PublishPost

    u, clip, yt, auth = _pub_api_user(client, saas_db, "pub-idem-conflict@example.com")
    clip2 = make_clip(saas_db, u)
    body = {"clip_id": clip.id, "account_id": yt["id"], "options": YT_OPTS}
    hdr = {**auth, "Idempotency-Key": "pub-conflict-1"}
    first = client.post("/api/v1/publish/posts", json=body, headers=hdr)
    assert first.status_code == 201, first.text
    pid = first.json()["id"]
    for changed in ({**body, "clip_id": clip2.id}, {**body, "title": "Another title"},
                    {**body, "options": {**YT_OPTS, "privacy": "private"}}):
        r = client.post("/api/v1/publish/posts", json=changed, headers=hdr)
        assert r.status_code == 409, (changed, r.text)
        data = r.json()
        assert data["error"] == "idempotency_conflict" and data["post_id"] == pid, data
        assert pid in data["message"] and "options" not in data, data
    assert saas_db.query(PublishPost).filter(PublishPost.user_id == u.id).count() == 1


def test_v1_publish_fallback_binds_key_to_the_keyless_post(client, core, saas_db, pub):
    """#241: a keyed create answered with a live keyless post binds the key, so later retries replay it."""
    from saas.models.publish import PublishPost

    u, clip, yt, auth = _pub_api_user(client, saas_db, "pub-idem-fallback@example.com")
    body = {"clip_id": clip.id, "account_id": yt["id"], "options": YT_OPTS}
    plain = client.post("/api/v1/publish/posts", json=body, headers=auth)
    assert plain.status_code == 201, plain.text
    pid = plain.json()["id"]
    hdr = {**auth, "Idempotency-Key": "pub-fallback-1"}
    bound = client.post("/api/v1/publish/posts", json=body, headers=hdr)
    assert bound.status_code == 201 and bound.json()["id"] == pid, bound.text
    saas_db.expire_all()
    row = saas_db.get(PublishPost, pid)
    assert row.idempotency_key == "pub-fallback-1" and row.request_fingerprint, (row.idempotency_key, row.request_fingerprint)
    canceled = client.post(f"/api/v1/publish/posts/{pid}/cancel", headers=auth)
    assert canceled.status_code == 200 and canceled.json()["status"] == "canceled", canceled.text
    replay = client.post("/api/v1/publish/posts", json=body, headers=hdr)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == pid and replay.json()["status"] == "canceled", replay.text
    assert saas_db.query(PublishPost).filter(PublishPost.user_id == u.id).count() == 1
    # The bound fingerprint is the keyed request's: another payload under the same key is a 409 naming the post.
    clip2 = make_clip(saas_db, u)
    conflict = client.post("/api/v1/publish/posts", json={**body, "clip_id": clip2.id}, headers=hdr)
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"] == "idempotency_conflict" and conflict.json()["post_id"] == pid, conflict.text


def test_v1_publish_fallback_does_not_bind_key_to_a_post_that_left_the_live_slot(client, core, saas_db, pub):
    """#241 observation: a cancel landing between the fallback SELECT and its guarded UPDATE wins; the key
    is not bound to the terminal post and the caller gets the original already_posted conflict."""
    from sqlalchemy import event, text

    from saas.db import engine
    from saas.models.publish import PublishPost

    u, clip, yt, auth = _pub_api_user(client, saas_db, "pub-idem-fallback-race@example.com")
    body = {"clip_id": clip.id, "account_id": yt["id"], "options": YT_OPTS}
    plain = client.post("/api/v1/publish/posts", json=body, headers=auth)
    assert plain.status_code == 201, plain.text
    pid = plain.json()["id"]
    hdr = {**auth, "Idempotency-Key": "pub-fallback-race-1"}
    fired = []

    def cancel_between_select_and_update(conn, cursor, statement, parameters, context, executemany):
        if not fired and "UPDATE publish_posts" in statement and "SET idempotency_key" in statement:
            fired.append(statement)
            conn.execute(text("UPDATE publish_posts SET status='canceled', error_code='canceled' WHERE id=:pid"),
                         {"pid": pid})

    event.listen(engine, "before_cursor_execute", cancel_between_select_and_update)
    try:
        r = client.post("/api/v1/publish/posts", json=body, headers=hdr)
    finally:
        event.remove(engine, "before_cursor_execute", cancel_between_select_and_update)
    assert fired, "the race hook never saw the fallback UPDATE"
    assert r.status_code == 409 and r.json()["error"] == "already_posted", r.text
    saas_db.expire_all()
    row = saas_db.get(PublishPost, pid)
    assert row.idempotency_key is None and row.request_fingerprint is None
    assert saas_db.query(PublishPost).filter(PublishPost.user_id == u.id).count() == 1


def test_v1_publish_fallback_never_returns_a_terminal_keyless_post(client, core, saas_db, pub):
    """#241: the fallback only answers with a live keyless post; a canceled/failed one is not resurrected."""
    from saas.models.publish import PublishPost

    u, clip, yt, auth = _pub_api_user(client, saas_db, "pub-idem-fallback-live@example.com")
    body = {"clip_id": clip.id, "account_id": yt["id"], "options": YT_OPTS}
    old = client.post("/api/v1/publish/posts", json=body, headers=auth)
    assert old.status_code == 201, old.text
    old_id = old.json()["id"]
    assert client.post(f"/api/v1/publish/posts/{old_id}/cancel", headers=auth).json()["status"] == "canceled"
    live = client.post("/api/v1/publish/posts", json=body, headers={**auth, "Idempotency-Key": "pub-fallback-live-1"})
    assert live.status_code == 201 and live.json()["id"] != old_id, live.text
    fresh = client.post("/api/v1/publish/posts", json=body, headers={**auth, "Idempotency-Key": "pub-fallback-live-2"})
    assert fresh.status_code == 409 and fresh.json()["error"] == "already_posted", fresh.text
    saas_db.expire_all()
    assert saas_db.get(PublishPost, old_id).idempotency_key is None
    assert saas_db.query(PublishPost).filter(PublishPost.user_id == u.id).count() == 2


def test_v1_publish_idempotency_replay_precedes_rate_limit(client, core, saas_db, pub, monkeypatch):
    """#217: a keyed replay is checked before the rate limiter, so retries never 429."""
    from saas.auth import compat

    u, clip, yt, auth = _pub_api_user(client, saas_db, "pub-idem-rate@example.com")
    body = {"clip_id": clip.id, "account_id": yt["id"], "options": YT_OPTS}
    hdr = {**auth, "Idempotency-Key": "pub-rate-1"}
    calls = []
    real = compat.rate_limit

    def spy(*a, **k):
        bucket = a[1] if len(a) > 1 else k.get("bucket")
        if bucket == "publish_post":
            calls.append(bucket)
        return real(*a, **k)

    monkeypatch.setattr(compat, "rate_limit", spy)
    first = client.post("/api/v1/publish/posts", json=body, headers=hdr)
    assert first.status_code == 201, first.text
    seen = len(calls)
    assert seen >= 1
    again = client.post("/api/v1/publish/posts", json=body, headers=hdr)
    assert again.status_code == 201 and again.json()["id"] == first.json()["id"], again.text
    assert len(calls) == seen, "a keyed replay never reaches the rate limiter"


# ---- #59: /api/v1/jobs/{id}/remake honours Idempotency-Key -----------------------------------------------------

def test_v1_remake_honours_idempotency_key(client, core, saas_db, gha, rj, tmp_path):
    from saas.billing import catalog
    from saas.models.jobs import Job
    from test_motion_product import OPTS, _reviewed, _run_runner

    u, h, job, w, eng = _reviewed(client, saas_db, "v1-remake-idem@example.com")
    client.post(f"/api/jobs/{job['id']}/confirm", json={"accept_flags": True}, headers=h)
    w.run_one()
    _run_runner(rj, client, gha, job["id"], tmp_path, [])
    auth = _auth(make_key(saas_db, u))
    hdr = {**auth, "Idempotency-Key": "remake-retry-1"}
    first = client.post(f"/api/v1/jobs/{job['id']}/remake", headers=hdr)
    assert first.status_code == 201, first.text
    again = client.post(f"/api/v1/jobs/{job['id']}/remake", headers=hdr)
    assert again.status_code == 201, again.text
    assert again.json()["id"] == first.json()["id"]
    assert saas_db.query(Job).filter(Job.user_id == u.id).count() == 2  # the done source + one remake
    # Retry still replays after the plan is at its daily cap (previously checked before the replay).
    plan = catalog.plan_for_user(saas_db, u)
    plan.features = {**(plan.features or {}), "daily_jobs": 1}
    saas_db.commit()
    capped = client.post(f"/api/v1/jobs/{job['id']}/remake", headers=hdr)
    assert capped.status_code == 201 and capped.json()["id"] == first.json()["id"], capped.text
    assert client.post(f"/api/v1/jobs/{job['id']}/remake",
                       headers={**auth, "Idempotency-Key": "remake-retry-2"}).status_code == 429
    # The same key on another request type/payload is a conflict, not the remake result.
    conflict = client.post("/api/v1/jobs", json={"options": OPTS}, headers=hdr)
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"] == "idempotency_conflict"
    assert conflict.json()["job_id"] == first.json()["id"]


# ---- #60: upload-session reads need jobs:read, writes still jobs:write -----------------------------------------

def test_v1_upload_session_reads_need_only_jobs_read(client, core, saas_db):
    u = make_user(saas_db, "up-read@example.com", plan="studio", credits=50)
    writer = _auth(make_key(saas_db, u, ["jobs:write"]))
    r = client.post("/api/v1/uploads/sessions", json={"name": "a.mp4", "size": 1024}, headers=writer)
    assert r.status_code == 201, r.text
    sid = r.json()["upload_session_id"]
    reader = _auth(make_key(saas_db, u, ["jobs:read"]))
    listed = client.get("/api/v1/uploads/sessions", headers=reader)
    assert listed.status_code == 200, listed.text
    assert [s["upload_session_id"] for s in listed.json()["sessions"]] == [sid]
    got = client.get(f"/api/v1/uploads/sessions/{sid}", headers=reader)
    assert got.status_code == 200 and got.json()["upload_session_id"] == sid, got.text
    assert client.delete(f"/api/v1/uploads/sessions/{sid}", headers=reader).status_code == 403
    other = make_user(saas_db, "up-other@example.com", plan="studio")
    other_reader = _auth(make_key(saas_db, other, ["jobs:read"]))
    assert client.get(f"/api/v1/uploads/sessions/{sid}", headers=other_reader).status_code == 404


# ---- #61: MCP argument errors use the JSON envelope; ApiError `supported` is preserved -------------------------

def test_mcp_error_envelope_and_supported(client, core, saas_db):
    u = make_user(saas_db, "mcp-env@example.com", plan="studio", credits=30)
    key = make_key(saas_db, u)
    bad = tool(client, key, "create_clips", url="http://169.254.169.254/latest/meta-data")
    assert bad["_error"]["error"] == "source_not_allowed"
    assert bad["_error"]["supported"], bad
    rest = client.post("/api/v1/jobs", json={"source_url": "http://169.254.169.254/latest/meta-data"},
                       headers=_auth(key))
    assert rest.status_code == 400 and rest.json()["supported"] == bad["_error"]["supported"]

    r = rpc(client, key, "tools/call", {"name": "list_jobs", "arguments": {"limit": 999}})
    result = r.json()["result"]
    assert result["isError"] is True
    payload = json.loads(result["content"][0]["text"])
    assert payload["error"] == "invalid_arguments" and "limit" in payload["message"]
    assert any(f["field"] == "limit" for f in payload["fields"])
    assert "pydantic.dev" not in payload["message"]

    r = rpc(client, key, "tools/call", {"name": "create_clips", "arguments": {"url": URL, "bogus_arg": 1}})
    payload = json.loads(r.json()["result"]["content"][0]["text"])
    assert payload["error"] == "invalid_arguments"
    assert "bogus_arg" in payload["message"] and "Extra inputs are not permitted" in payload["message"]


# ---- #62: estimates stay on jobs:read, bounded by the per-user hourly cap shared with MCP -----------------------

def test_v1_estimate_stays_jobs_read_but_shares_the_hourly_probe_cap(client, core, saas_db, sources, monkeypatch):
    monkeypatch.setattr(core, "api_estimate_per_hour", 2)
    u = make_user(saas_db, "est-read@example.com", plan="studio", credits=30)
    key = make_key(saas_db, u, ["jobs:read"])
    auth = _auth(key)
    first = client.post("/api/v1/estimate", json={"url": URL}, headers=auth)
    assert first.status_code == 200 and first.json()["ok"] is True, first.text
    assert tool(client, key, "estimate_video", url=URL)["ok"] is True
    again = client.post("/api/v1/estimate", json={"url": URL}, headers=auth)
    assert again.status_code == 429 and again.json()["error"] == "rate_limited"


# ---- #63: unauthenticated malformed JSON keeps the clean validation envelope (no auth-ordering fix) --------------

def test_unauthenticated_malformed_json_gets_a_clean_422_envelope(client, core):
    r = client.post("/api/v1/jobs", content=b"{not json", headers={"Content-Type": "application/json"})
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["error"] == "invalid_request" and "JSON decode error" in body["message"]
    assert "invalid_api_key" not in r.text and "traceback" not in r.text.lower()
    bad_key = client.post("/api/v1/jobs", json={"source_url": URL}, headers={"Authorization": "Bearer dsk_live_bogus"})
    assert bad_key.status_code == 401 and bad_key.json()["error"] == "invalid_api_key"


# ---- #64: Autopilot reads stay on jobs:read and only show the caller's own channels/queue -------------------------

def test_v1_autopilot_reads_stay_on_jobs_read_and_own_data_only(client, core, saas_db, ready, yt):  # noqa: F811
    u = saas_db.merge(ready["user"])
    auth = _auth(make_key(saas_db, u, ["jobs:read"]))
    body = client.get("/api/v1/autopilot", headers=auth).json()
    assert body["channels"][0]["channel_id"] == CHANNEL and body["channels"][0]["title"]
    assert client.get("/api/v1/autopilot/queue", headers=auth).status_code == 200
    other = make_user(saas_db, "v1-ap-other@example.com", plan="studio")
    other_auth = _auth(make_key(saas_db, other))
    assert client.get("/api/v1/autopilot", headers=other_auth).json()["channels"] == []
    assert client.get("/api/v1/autopilot/queue", headers=other_auth).json() == {"items": []}
