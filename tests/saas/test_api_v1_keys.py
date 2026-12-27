"""API keys and the public v1 API: plan gate, hashing, scopes, revocation, per-key rate limit, IDOR."""
from __future__ import annotations

from core_fixtures import core, csrf, login, make_key, make_user  # noqa: F401


def test_key_creation_needs_studio_and_secret_is_shown_once(client, core, saas_db):
    from saas.models.core import ApiKey

    make_user(saas_db, "free@example.com")
    h = login(client, "free@example.com")
    r = client.post("/api/keys", json={"name": "ci"}, headers=h)
    assert r.status_code == 403 and r.json()["error"] == "plan_required"

    make_user(saas_db, "studio@example.com", plan="studio")
    h = login(client, "studio@example.com")
    r = client.post("/api/keys", json={"name": "ci", "scopes": ["jobs:read"]}, headers=h)
    assert r.status_code == 201
    raw = r.json()["key"]
    assert raw.startswith("dsk_live_") and len(raw) > 40
    row = saas_db.query(ApiKey).one()
    assert raw not in (row.secret_hash, row.prefix) and len(row.secret_hash) == 64
    listed = client.get("/api/keys").json()["keys"]
    assert "key" not in listed[0] and listed[0]["prefix"].endswith("…")
    assert client.post("/api/keys", json={"scopes": ["root"]}, headers=h).json()["error"] == "invalid_scope"


def test_v1_auth_errors_and_revocation(client, core, saas_db):
    u = make_user(saas_db, "v1@example.com", plan="studio", credits=10)
    raw = make_key(saas_db, u)
    assert client.get("/api/v1/balance").status_code == 401
    r = client.get("/api/v1/balance", headers={"Authorization": "Bearer dsk_live_wrong"})
    assert r.status_code == 401 and r.json()["error"] == "invalid_api_key"
    assert r.headers.get("www-authenticate", "").startswith("Bearer")
    r = client.get("/api/v1/balance", headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 200 and r.json()["balance"] == 10
    from saas.models.core import ApiKey

    key = saas_db.query(ApiKey).one()
    h = login(client, "v1@example.com")
    assert client.delete(f"/api/keys/{key.id}", headers=h).status_code == 200
    client.cookies.clear()
    assert client.get("/api/v1/balance", headers={"Authorization": f"Bearer {raw}"}).status_code == 401


def test_v1_plan_downgrade_disables_existing_keys(client, core, saas_db):
    u = make_user(saas_db, "down@example.com", plan="studio")
    raw = make_key(saas_db, u)
    u.plan_slug = "pro"
    saas_db.commit()
    r = client.get("/api/v1/balance", headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 403 and r.json()["error"] == "plan_required"


def test_v1_scopes_are_enforced(client, core, saas_db):
    u = make_user(saas_db, "scope@example.com", plan="studio", credits=50)
    raw = make_key(saas_db, u, ["jobs:read"])
    auth = {"Authorization": f"Bearer {raw}"}
    r = client.post("/api/v1/jobs", json={"source_url": "https://www.youtube.com/watch?v=x"}, headers=auth)
    assert r.status_code == 403 and r.json()["error"] == "insufficient_scope"
    assert client.get("/api/v1/balance", headers=auth).json()["error"] == "insufficient_scope"
    assert client.get("/api/v1/jobs", headers=auth).status_code == 200


def test_v1_rate_limit_per_key(client, core, saas_db, monkeypatch):
    monkeypatch.setattr(core, "api_rate_per_minute", 3)
    u = make_user(saas_db, "rl@example.com", plan="studio")
    raw = make_key(saas_db, u)
    codes = [client.get("/api/v1/balance", headers={"Authorization": f"Bearer {raw}"}).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_key_expiry_can_be_set_at_creation_and_is_surfaced(client, core, saas_db):
    from datetime import timedelta

    from saas.common import utcnow
    from saas.models.core import ApiKey

    make_user(saas_db, "exp@example.com", plan="studio")
    h = login(client, "exp@example.com")
    r = client.post("/api/keys", json={"name": "ci", "expires_in_days": 30}, headers=h)
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["expires_at"]
    row = saas_db.get(ApiKey, out["id"])
    assert row.expires_at is not None
    assert timedelta(days=29, hours=23) < row.expires_at - utcnow() <= timedelta(days=30)
    listed = client.get("/api/keys").json()["keys"][0]
    assert listed["expires_at"] == out["expires_at"]
    for bad in (0, -1, 366):
        r = client.post("/api/keys", json={"name": "bad", "expires_in_days": bad}, headers=h)
        assert r.status_code == 422 and r.json()["error"] == "invalid_request"
    forever = client.post("/api/keys", json={"name": "forever"}, headers=h)
    assert forever.status_code == 201 and forever.json()["expires_at"] is None


def test_expired_keys_free_the_key_cap_and_are_flagged(client, core, saas_db):
    """#193/#195: expired keys do not count toward the active-key cap; the API marks them expired."""
    from datetime import timedelta

    from saas.auth import keys as keys_mod
    from saas.auth.crypto import sha256_hex
    from saas.common import utcnow
    from saas.models.core import ApiKey

    u = make_user(saas_db, "cap@example.com", plan="studio")
    past = utcnow() - timedelta(days=1)
    for i in range(keys_mod.MAX_KEYS_PER_USER):
        saas_db.add(ApiKey(user_id=u.id, name=f"old-{i}", prefix=f"dsk_live_old{i:03d}",
                           secret_hash=sha256_hex(f"old-{i}"), scopes=list(keys_mod.DEFAULT_SCOPES),
                           expires_at=past))
    saas_db.commit()
    h = login(client, "cap@example.com")
    listed = client.get("/api/keys").json()["keys"]
    assert len(listed) == keys_mod.MAX_KEYS_PER_USER
    assert all(k["expired"] is True and k["revoked"] is False for k in listed)
    r = client.post("/api/keys", json={"name": "fresh"}, headers=h)
    assert r.status_code == 201, r.text
    assert r.json()["expired"] is False
    # ten live (unexpired) keys still fill the cap; the 409 copy says "active keys"
    for i in range(keys_mod.MAX_KEYS_PER_USER - 1):
        saas_db.add(ApiKey(user_id=u.id, name=f"live-{i}", prefix=f"dsk_live_live{i:02d}",
                           secret_hash=sha256_hex(f"live-{i}"), scopes=list(keys_mod.DEFAULT_SCOPES)))
    saas_db.commit()
    r = client.post("/api/keys", json={"name": "over"}, headers=h)
    assert r.status_code == 409 and r.json()["error"] == "too_many_keys"
    assert "active keys" in r.json()["message"]


def test_key_rotation_revokes_the_old_key_and_keeps_name_scopes_and_ttl(client, core, saas_db):
    from datetime import timedelta

    from saas.common import utcnow
    from saas.models.core import ApiKey

    u = make_user(saas_db, "rotk@example.com", plan="studio", credits=4)
    h = login(client, "rotk@example.com")
    created = client.post("/api/keys", json={"name": "deploy", "scopes": ["billing:read"], "expires_in_days": 10},
                          headers=h).json()
    old_raw, old = created["key"], created["id"]
    old_row = saas_db.get(ApiKey, old)
    assert client.get("/api/v1/balance", headers={"Authorization": f"Bearer {old_raw}"}).status_code == 200
    r = client.post(f"/api/keys/{old}/rotate", headers=h)
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["id"] != old and new["key"] != old_raw and new["name"] == "deploy"
    assert new["scopes"] == ["billing:read"] and new["revoked"] is False
    assert new["expires_at"] is not None
    new_row = saas_db.get(ApiKey, new["id"])
    assert timedelta(days=9, hours=23) < new_row.expires_at - utcnow() <= timedelta(days=10)
    saas_db.refresh(old_row)
    assert old_row.revoked_at is not None
    client.cookies.clear()
    assert client.get("/api/v1/balance", headers={"Authorization": f"Bearer {old_raw}"}).status_code == 401
    ok = client.get("/api/v1/balance", headers={"Authorization": f"Bearer {new['key']}"})
    assert ok.status_code == 200 and ok.json()["balance"] == 4

    # Re-rotating a revoked key, or rotating someone else's key, is a 404; anonymous is 401.
    h = login(client, "rotk@example.com")
    assert client.post(f"/api/keys/{old}/rotate", headers=h).status_code == 404
    assert client.post(f"/api/keys/{new['id']}/rotate", headers=h).status_code == 200  # live key rotates again
    make_user(saas_db, "otherk@example.com", plan="studio")
    oh = login(client, "otherk@example.com")
    assert client.post(f"/api/keys/{old}/rotate", headers=oh).status_code == 404
    client.cookies.clear()
    assert client.post(f"/api/keys/{old}/rotate").status_code == 401


def test_key_rotation_preserves_the_original_expiry(client, core, saas_db):
    """#188: rotating never extends a key: the replacement carries the old expires_at exactly."""
    from datetime import timedelta

    from saas.common import utcnow
    from saas.models.core import ApiKey

    make_user(saas_db, "rotexp@example.com", plan="studio")
    h = login(client, "rotexp@example.com")
    created = client.post("/api/keys", json={"name": "short", "expires_in_days": 30}, headers=h).json()
    old_row = saas_db.get(ApiKey, created["id"])
    fixed = (utcnow() + timedelta(hours=3)).replace(microsecond=0)
    old_row.expires_at = fixed
    saas_db.commit()
    r = client.post(f"/api/keys/{created['id']}/rotate", headers=h)
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["expires_at"] == fixed.isoformat()
    saas_db.expire_all()
    assert saas_db.get(ApiKey, new["id"]).expires_at == fixed

    forever = client.post("/api/keys", json={"name": "forever"}, headers=h).json()
    assert forever["expires_at"] is None
    again = client.post(f"/api/keys/{forever['id']}/rotate", headers=h).json()
    assert again["expires_at"] is None

    expired = client.post("/api/keys", json={"name": "expired", "expires_in_days": 1}, headers=h).json()
    saas_db.get(ApiKey, expired["id"]).expires_at = utcnow() - timedelta(minutes=1)
    saas_db.commit()
    assert client.post(f"/api/keys/{expired['id']}/rotate", headers=h).status_code == 404


def test_key_rotation_requires_recent_auth(client, core, saas_db):
    from datetime import timedelta

    from saas.auth.sessions import AuthSession
    from saas.common import utcnow

    u = make_user(saas_db, "reauthk@example.com", plan="studio")
    h = login(client, "reauthk@example.com")
    key_id = client.post("/api/keys", json={"name": "ci"}, headers=h).json()["id"]
    sess = saas_db.query(AuthSession).filter(AuthSession.user_id == u.id, AuthSession.revoked_at.is_(None)).one()
    sess.reauth_at = utcnow() - timedelta(hours=1)
    saas_db.commit()
    r = client.post(f"/api/keys/{key_id}/rotate", headers=h)
    assert r.status_code == 403 and r.json()["error"] == "reauth_required"


def test_keys_are_scoped_to_their_owner(client, core, saas_db):
    from saas.models.core import ApiKey

    a = make_user(saas_db, "ka@example.com", plan="studio")
    make_key(saas_db, a)
    a_key = saas_db.query(ApiKey).one()
    make_user(saas_db, "kb@example.com", plan="studio")
    h = login(client, "kb@example.com")
    assert client.delete(f"/api/keys/{a_key.id}", headers=h).status_code == 404
    assert client.get("/api/keys").json()["keys"] == []
    saas_db.refresh(a_key)
    assert a_key.revoked_at is None


def test_session_cookie_does_not_authenticate_v1(client, core, saas_db):
    make_user(saas_db, "cookie@example.com", plan="studio")
    login(client, "cookie@example.com")
    assert client.get("/api/v1/balance").status_code == 401
    csrf(client)
