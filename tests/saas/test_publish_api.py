"""Posting through API keys and MCP: opt-in scopes, TikTok forced to the inbox, tools only when a flag is on."""
from __future__ import annotations

import json

from core_fixtures import core, csrf, login, make_key, make_user  # noqa: F401
from publish_fixtures import YT_OPTS, connected, make_clip, pub, runner  # noqa: F401
from test_mcp_server import rpc, tool


def test_default_keys_cannot_post(client, pub, saas_db):
    from saas.auth import keys

    u = make_user(saas_db, "k@example.com", plan="studio")
    raw = make_key(saas_db, u)
    assert not {"publish:read", "publish:write"} & set(keys.DEFAULT_SCOPES)
    r = client.get("/api/v1/publish/accounts", headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 403 and r.json()["error"] == "insufficient_scope"


def test_v1_posts_with_opt_in_scopes(client, pub, saas_db):
    from saas.publish.providers.mock import MockProvider

    u = make_user(saas_db, "v1@example.com", plan="studio")
    clip = make_clip(saas_db, u)
    clip2 = make_clip(saas_db, u, title="Two")
    login(client, "v1@example.com")
    yt = connected(client, "youtube")
    tt = connected(client, "tiktok")
    client.cookies.clear()
    raw = make_key(saas_db, u, ["publish:read", "publish:write", "clips:read"])
    h = {"Authorization": f"Bearer {raw}"}
    accounts = client.get("/api/v1/publish/accounts", headers=h).json()["accounts"]
    assert {a["id"] for a in accounts} == {yt["id"], tt["id"]}
    r = client.post("/api/v1/publish/posts", json={"clip_id": clip.id, "account_id": yt["id"], "options": YT_OPTS},
                    headers=h)
    assert r.status_code == 201, r.text
    assert r.json()["via"] == "api"
    t = client.post("/api/v1/publish/posts", json={"clip_id": clip2.id, "account_id": tt["id"],
                                                   "options": {"privacy_level": "PUBLIC_TO_EVERYONE"}}, headers=h)
    assert t.status_code == 201 and t.json()["mode"] == "inbox"  # programs never Direct Post to TikTok
    runner().tick()
    assert client.get(f"/api/v1/publish/posts/{r.json()['id']}", headers=h).json()["status"] == "published"
    modes = {c[0]: c[2]["mode"] for c in MockProvider.calls if c[1] == "publish"}
    assert modes == {"youtube": "direct", "tiktok": "inbox"}
    other = make_user(saas_db, "v1b@example.com", plan="studio")
    oh = {"Authorization": f"Bearer {make_key(saas_db, other, ['publish:read', 'publish:write'])}"}
    assert client.get(f"/api/v1/publish/posts/{r.json()['id']}", headers=oh).status_code == 404
    assert client.post("/api/v1/publish/posts", json={"clip_id": clip.id, "account_id": yt["id"],
                                                      "options": YT_OPTS}, headers=oh).status_code == 404


def test_mcp_tools_appear_only_with_a_flag_on(pub, saas_db, monkeypatch):
    from fastapi.testclient import TestClient

    from saas.main import create_app

    u = make_user(saas_db, "mcp-pub@example.com", plan="studio")
    clip = make_clip(saas_db, u)
    raw_all = make_key(saas_db, u, ["publish:read", "publish:write", "clips:read"])
    raw_plain = make_key(saas_db, u)
    with TestClient(create_app()) as c:
        names = {t["name"] for t in rpc(c, raw_all, "tools/list").json()["result"]["tools"]}
        assert {"list_social_accounts", "post_clip", "get_post", "list_posts", "cancel_post"} <= names
        init = rpc(c, raw_all, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                             "clientInfo": {"name": "pytest", "version": "1"}}).json()
        assert "explicit yes" in init["result"]["instructions"]
        assert tool(c, raw_plain, "list_social_accounts")["_error"]["error"] == "insufficient_scope"
        login(c, "mcp-pub@example.com")
        yt = connected(c, "youtube")
        c.cookies.clear()
        assert tool(c, raw_all, "list_social_accounts")["accounts"][0]["id"] == yt["id"]
        missing = tool(c, raw_all, "post_clip", clip_id=clip.id, account_id=yt["id"], youtube_privacy="public",
                       made_for_kids=False)
        assert missing["_error"]["error"] == "guidelines_required"
        post = tool(c, raw_all, "post_clip", clip_id=clip.id, account_id=yt["id"], youtube_privacy="unlisted",
                    made_for_kids=False, confirm_community_guidelines=True)
        assert post["status"] == "scheduled" and post["account"]["id"] == yt["id"]
        assert tool(c, raw_all, "cancel_post", post_id=post["id"])["status"] == "canceled"
    for p in ("youtube", "instagram", "tiktok"):
        monkeypatch.setattr(pub, p, "off")
    with TestClient(create_app()) as c:
        names = {t["name"] for t in rpc(c, raw_all, "tools/list").json()["result"]["tools"]}
        assert not names & {"list_social_accounts", "post_clip"}
        assert json.dumps(rpc(c, raw_all, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                        "clientInfo": {"name": "p", "version": "1"}}).json()).count(
            "explicit yes") == 0
