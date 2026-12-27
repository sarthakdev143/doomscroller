"""Cycle 3 API mediums (#54, #55, #56): clip patching with a write-only key, MCP create idempotency,
and unknown request fields rejected on the v1 API and MCP."""
from __future__ import annotations

import pytest

from core_fixtures import core, make_key, make_user  # noqa: F401
from render_fixtures import gha  # noqa: F401
from test_jobs_lifecycle import URL, sources  # noqa: F401
from test_mcp_server import rpc, tool


@pytest.fixture(autouse=True)
def motion_on(monkeypatch):
    """Motion routes and MCP tools exist for the validation tests; off is test_motion_switch.py."""
    from saas.config import settings

    monkeypatch.setattr(settings, "motion_enabled", True)


def _auth(raw: str) -> dict:
    return {"Authorization": f"Bearer {raw}"}


# ---- #54: clips:write must not hand out signed download URLs ------------------------------------------------------

def test_patch_clip_write_only_key_gets_no_signed_urls(client, core, saas_db):
    from publish_fixtures import make_clip

    u = make_user(saas_db, "patch-scope@example.com", plan="studio")
    clip = make_clip(saas_db, u, title="Old title")
    write = _auth(make_key(saas_db, u, ["clips:write"]))
    r = client.patch(f"/api/v1/clips/{clip.id}", json={"title": "Renamed"}, headers=write)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["title"] == "Renamed"
    assert "links_expire_at" not in body and "sig=" not in r.text
    assert body["download_url"] == f"/api/clips/{clip.id}/download"
    assert body["video_url"] == f"/api/clips/{clip.id}/video"
    assert client.get(f"/api/v1/clips/{clip.id}", headers=write).status_code == 403

    both = _auth(make_key(saas_db, u, ["clips:read", "clips:write"]))
    r = client.patch(f"/api/v1/clips/{clip.id}", json={"title": "Again"}, headers=both)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["title"] == "Again" and "links_expire_at" in out and "sig=" in out["download_url"]


# ---- #55: MCP create tools accept an idempotency_key ---------------------------------------------------------------

def test_mcp_create_clips_idempotency_key(client, core, saas_db, sources):
    u = make_user(saas_db, "mcp-idem-clips@example.com", plan="studio", credits=50)
    key = make_key(saas_db, u)
    schema = next(t for t in rpc(client, key, "tools/list").json()["result"]["tools"] if t["name"] == "create_clips")
    assert "idempotency_key" in schema["inputSchema"]["properties"]

    first = tool(client, key, "create_clips", url=URL, idempotency_key="clips-retry-1")
    assert first["status"] == "queued"
    again = tool(client, key, "create_clips", url=URL, idempotency_key="clips-retry-1")
    assert again["id"] == first["id"]
    assert tool(client, key, "get_balance")["balance"] == 45
    conflict = tool(client, key, "create_clips", url=URL, clips=2, idempotency_key="clips-retry-1")
    assert conflict["_error"]["error"] == "idempotency_conflict"
    assert conflict["_error"]["job_id"] == first["id"]
    assert len(tool(client, key, "list_jobs")["jobs"]) == 1
    assert tool(client, key, "get_balance")["balance"] == 45


def test_mcp_create_highlights_idempotency_key(client, core, saas_db, sources):
    u = make_user(saas_db, "mcp-idem-hl@example.com", plan="studio", credits=50)
    key = make_key(saas_db, u)
    first = tool(client, key, "create_highlights", urls=[URL], minutes=3, idempotency_key="hl-retry-1")
    assert first["status"] == "queued"
    again = tool(client, key, "create_highlights", urls=[URL], minutes=3, idempotency_key="hl-retry-1")
    assert again["id"] == first["id"]
    assert tool(client, key, "get_balance")["balance"] == 45
    conflict = tool(client, key, "create_highlights", urls=[URL], minutes=3, sfx=False,
                    idempotency_key="hl-retry-1")
    assert conflict["_error"]["error"] == "idempotency_conflict"
    assert conflict["_error"]["job_id"] == first["id"]
    assert len(tool(client, key, "list_jobs")["jobs"]) == 1


def test_mcp_create_motion_video_idempotency_key(client, core, saas_db, gha):
    u = make_user(saas_db, "mcp-idem-motion@example.com", plan="studio", credits=50)
    key = make_key(saas_db, u)
    first = tool(client, key, "create_motion_video", prompt="What if the Moon disappeared", template="facts",
                 idempotency_key="motion-retry-1")
    assert first["status"] == "queued"
    again = tool(client, key, "create_motion_video", prompt="What if the Moon disappeared", template="facts",
                 idempotency_key="motion-retry-1")
    assert again["id"] == first["id"]
    conflict = tool(client, key, "create_motion_video", prompt="What if the Moon disappeared", template="ranking",
                    idempotency_key="motion-retry-1")
    assert conflict["_error"]["error"] == "idempotency_conflict"
    assert conflict["_error"]["job_id"] == first["id"]
    assert len(tool(client, key, "list_jobs")["jobs"]) == 1


# ---- #56: unknown fields are rejected, not silently dropped --------------------------------------------------------

def test_v1_rejects_unknown_fields(client, core, saas_db):
    from publish_fixtures import make_clip

    u = make_user(saas_db, "v1-strict@example.com", plan="studio", credits=50)
    key = make_key(saas_db, u, ["jobs:read", "jobs:write", "clips:read", "clips:write", "publish:read",
                                "publish:write", "webhooks:read", "webhooks:write"])
    auth = _auth(key)
    clip = make_clip(saas_db, u, title="Original")
    jobs_before = [j["id"] for j in client.get("/api/v1/jobs", headers=auth).json()["jobs"]]
    cases = [
        ("POST", "/api/v1/estimate", {"url": URL, "bogus_field": 1}, "bogus_field"),
        ("POST", "/api/v1/jobs", {"source_url": URL, "souce_url": "https://x"}, "souce_url"),
        ("PUT", "/api/v1/jobs/job_x/script", {"beats": [{"id": "b1"}], "bogus_field": 1}, "bogus_field"),
        ("POST", "/api/v1/jobs/job_x/script/rewrite", {"beat": "b1", "bogus_field": 1}, "bogus_field"),
        ("POST", "/api/v1/jobs/job_x/confirm", {"accept_flags": True, "bogus_field": 1}, "bogus_field"),
        ("PATCH", f"/api/v1/clips/{clip.id}", {"titel": "NEW TITLE"}, "titel"),
        ("POST", "/api/v1/publish/posts", {"clip_id": clip.id, "account_id": "pcn_x", "bogus_field": 1},
         "bogus_field"),
        ("POST", "/api/v1/webhooks", {"url": "https://example.com/hook", "eventz": ["job.failed"]}, "eventz"),
        ("PATCH", "/api/v1/webhooks/whk_x", {"enable": False}, "enable"),
        ("POST", "/api/v1/webhooks/whk_x/rotate", {"expire_previous_after_hours": 1, "bogus_field": 1},
         "bogus_field"),
        ("POST", "/api/v1/webhooks/whk_x/test", {"type": "job.completed", "bogus_field": 1}, "bogus_field"),
        ("POST", "/api/v1/autopilot/channels", {"channel": "@somechannel", "bogus_field": 1}, "bogus_field"),
        ("PATCH", "/api/v1/autopilot/channels/apc_x", {"daily": 2}, "daily"),
        ("POST", "/api/v1/uploads/sessions", {"name": "a.mp4", "size": 10, "bogus_field": 1}, "bogus_field"),
        ("POST", "/api/v1/uploads/sessions/ups_x/complete", {"parts_sha256": [], "bogus_field": 1}, "bogus_field"),
    ]
    for method, path, body, field in cases:
        r = client.request(method, path, json=body, headers=auth)
        assert r.status_code == 422, (method, path, r.status_code, r.text)
        data = r.json()
        assert data["error"] == "invalid_request", (path, data)
        assert field in data["message"], (path, data)
        assert any(f["field"] == field for f in data["fields"]), (path, data)
    assert [j["id"] for j in client.get("/api/v1/jobs", headers=auth).json()["jobs"]] == jobs_before
    assert client.get(f"/api/v1/clips/{clip.id}", headers=auth).json()["title"] == "Original"


def test_mcp_rejects_unknown_arguments(client, core, saas_db, sources):
    u = make_user(saas_db, "mcp-strict@example.com", plan="studio", credits=30)
    key = make_key(saas_db, u)
    r = rpc(client, key, "tools/call", {"name": "create_clips", "arguments": {"url": URL, "bogus_arg": 1}})
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is True
    text = result["content"][0]["text"]
    assert "bogus_arg" in text and "Extra inputs are not permitted" in text
    assert tool(client, key, "list_jobs")["jobs"] == []
    assert tool(client, key, "get_balance")["balance"] == 30
    schema = next(t for t in rpc(client, key, "tools/list").json()["result"]["tools"] if t["name"] == "create_clips")
    assert schema["inputSchema"].get("additionalProperties") is False
