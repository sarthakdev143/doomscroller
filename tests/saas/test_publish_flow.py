"""Social publishing end to end with the mock provider: flags, connect (state bound to browser and user, sealed
tokens, one row per platform account), posting now / later, the runner's claim, retries by failure kind, crash
recovery without a second upload, quota, isolation between users, disconnect, account deletion, Meta callbacks."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import timedelta

import pytest

from core_fixtures import core, csrf, login, make_key, make_user  # noqa: F401
from publish_fixtures import YT_OPTS, connect, connected, due_now, make_clip, post_row, pub, runner  # noqa: F401


def _post(client, h, clip, conn, **body):
    return client.post("/api/publish/posts", json={"clip_id": clip.id, "connection_id": conn["id"], **body}, headers=h)


# ---- flags ------------------------------------------------------------------------------------------------

def test_flags_off_means_the_feature_does_not_exist(client, core, saas_db):
    u = make_user(saas_db, "off@example.com")
    clip = make_clip(saas_db, u)
    h = login(client, "off@example.com")
    assert client.get("/api/publish/platforms").json()["error"] == "publishing_disabled"
    assert client.get(f"/api/publish/clips/{clip.id}").status_code == 404
    r = client.get("/auth/connect/youtube/start", follow_redirects=False)
    assert r.status_code == 303 and "publish_error=publishing_disabled" in r.headers["location"]
    settings_page = client.get("/app/settings").text
    assert "app-connections.js" not in settings_page and "Connected accounts" not in settings_page
    job_page = client.get(f"/app/jobs/{clip.job_id}").text
    assert "app-publish.js" not in job_page
    assert "publish:write" not in client.get("/app/developers").text
    pkg = client.get(f"/api/clips/{clip.id}/package").json()
    assert pkg["posting"].startswith("We don't post for you")
    from saas.publish import runner as runner_mod

    assert runner_mod.should_run() is False
    assert client.post("/api/publish/posts", json={"clip_id": clip.id, "connection_id": "x"}, headers=h).status_code == 404


def test_pages_offer_posting_when_a_platform_is_on(client, pub, saas_db):
    u = make_user(saas_db, "on@example.com")
    clip = make_clip(saas_db, u)
    login(client, "on@example.com")
    assert "app-connections.js" in client.get("/app/settings").text
    assert "app-publish.js" in client.get(f"/app/jobs/{clip.job_id}").text
    dev = client.get("/app/developers").text
    assert 'value="publish:write" data-track' in dev  # offered, never pre-ticked
    assert client.get(f"/api/clips/{clip.id}/package").json()["posting"].startswith("Post it from the clip")
    view = client.get(f"/api/publish/clips/{clip.id}").json()
    assert set(view["platforms"]) == {"youtube", "instagram", "tiktok"}
    assert view["platforms"]["youtube"]["defaults"]["title"] == "A great clip"
    assert "#Shorts" in view["platforms"]["youtube"]["defaults"]["caption"]


def test_beta_flag_is_only_for_admins_and_listed_addresses(client, pub, saas_db, monkeypatch):
    monkeypatch.setattr(pub, "youtube", "beta")
    monkeypatch.setattr(pub, "instagram", "off")
    monkeypatch.setattr(pub, "tiktok", "off")
    make_user(saas_db, "nobody@example.com")
    make_user(saas_db, "tester@example.com")
    login(client, "nobody@example.com")
    assert client.get("/api/publish/platforms").status_code == 404
    monkeypatch.setattr(pub, "beta_emails", "Tester@example.com")
    login(client, "tester@example.com")
    assert set(client.get("/api/publish/platforms").json()["platforms"]) == {"youtube"}


# ---- connect ----------------------------------------------------------------------------------------------

def test_connect_seals_tokens_and_scopes_them_to_the_owner(client, pub, saas_db):
    from saas.models.publish import PublishConnection
    from saas.publish import tokens

    make_user(saas_db, "a@example.com")
    make_user(saas_db, "b@example.com")
    login(client, "a@example.com")
    conn = connected(client, "youtube")
    assert conn["status"] == "active" and conn["account"]["id"] == "youtube-acct-1"
    saas_db.expire_all()
    row = saas_db.get(PublishConnection, conn["id"])
    assert row.access_token.startswith("v1.") and "at-" not in row.access_token and "rt-" not in row.refresh_token
    assert tokens.load(row).access_token.startswith("at-youtube-acct-1")
    # A sealed blob moved onto another user's row does not decrypt.
    other = PublishConnection(id="pcn_forged", user_id=make_user(saas_db, "c@example.com").id, platform="youtube",
                              account_id="x", access_token=row.access_token)
    with pytest.raises(tokens.TokenUnreadable):
        tokens.load(other)
    h = login(client, "b@example.com")
    assert client.get("/api/publish/connections").json()["connections"] == []
    assert client.delete(f"/api/publish/connections/{conn['id']}", headers=h).status_code == 404


def test_connect_state_is_bound_to_the_browser_and_the_user(client, pub, saas_db):
    from urllib.parse import urlsplit

    make_user(saas_db, "a2@example.com")
    make_user(saas_db, "b2@example.com")
    login(client, "a2@example.com")
    r = client.get("/auth/connect/youtube/start", follow_redirects=False)
    loc = urlsplit(r.headers["location"])
    # Another browser (no state cookie) finishing A's attempt is refused.
    client.cookies.delete("pub_state", path="/auth/connect")
    r2 = client.get(f"{loc.path}?{loc.query}", follow_redirects=False)
    assert "publish_error=connect_state_mismatch" in r2.headers["location"]
    # Same browser, but now signed in as B: refused, and A's attempt can't be replayed.
    r = client.get("/auth/connect/youtube/start", follow_redirects=False)
    loc = urlsplit(r.headers["location"])
    state_cookie = client.cookies.get("pub_state")
    login(client, "b2@example.com")
    client.cookies.set("pub_state", state_cookie, path="/auth/connect")
    r3 = client.get(f"{loc.path}?{loc.query}", follow_redirects=False)
    assert "publish_error=connect_other_user" in r3.headers["location"]
    assert client.get("/api/publish/connections").json()["connections"] == []


def test_denied_consent_and_bad_next_are_handled(client, pub, saas_db):
    from urllib.parse import urlsplit

    make_user(saas_db, "deny@example.com")
    login(client, "deny@example.com")
    r = client.get("/auth/connect/tiktok/start", params={"next": "https://evil.example/x"}, follow_redirects=False)
    loc = urlsplit(r.headers["location"])
    state = dict(p.split("=") for p in loc.query.split("&"))["state"]
    r2 = client.get(f"{loc.path}?error=access_denied&state={state}", follow_redirects=False)
    assert r2.headers["location"].startswith("/app/settings?publish_error=connect_cancelled")


def test_reconnecting_another_account_makes_a_new_row(client, pub, saas_db):
    from saas.publish.providers.mock import MockProvider

    make_user(saas_db, "two@example.com")
    login(client, "two@example.com")
    first = connected(client, "youtube")
    MockProvider.accounts["youtube"] = "youtube-acct-2"
    second = connected(client, "youtube")
    assert first["id"] != second["id"] and second["account"]["id"] == "youtube-acct-2"
    MockProvider.accounts["youtube"] = "youtube-acct-1"
    again = connected(client, "youtube")
    assert again["id"] == first["id"]  # the same channel reconnects onto its own row
    assert len(client.get("/api/publish/connections").json()["connections"]) == 2


# ---- posting ----------------------------------------------------------------------------------------------

def test_post_now_goes_out_once(client, pub, saas_db):
    from saas.publish.providers.mock import MockProvider

    u = make_user(saas_db, "now@example.com")
    clip = make_clip(saas_db, u)
    h = login(client, "now@example.com")
    conn = connected(client, "youtube")
    r = _post(client, h, clip, conn, options=YT_OPTS)
    assert r.status_code == 201, r.text
    post = r.json()
    assert post["status"] == "scheduled" and post["title"] == "A great clip" and post["can_cancel"]
    assert _post(client, h, clip, conn, options=YT_OPTS).json()["error"] == "already_posted"
    out = runner().tick()
    assert out["posts"][post["id"]] == "published"
    assert runner().tick()["posts"] == {}
    calls = [c for c in MockProvider.calls if c[1] == "publish"]
    assert len(calls) == 1 and calls[0][2]["options"] == {"privacy": "public", "made_for_kids": False,
                                                          "synthetic_media": False, "paid_promotion": False,
                                                          "guidelines": True}
    body = client.get(f"/api/publish/posts/{post['id']}").json()
    assert body["status"] == "published" and body["remote_url"].startswith("https://www.youtube.com/shorts/")
    assert body["connection"]["account"]["id"] == "youtube-acct-1"
    assert _post(client, h, clip, conn, options=YT_OPTS).json()["error"] == "already_posted"


def test_youtube_later_is_uploaded_now_with_publish_at(client, pub, saas_db):
    from saas.common import utcnow
    from saas.publish.providers.mock import MockProvider

    u = make_user(saas_db, "later@example.com")
    clip = make_clip(saas_db, u)
    h = login(client, "later@example.com")
    conn = connected(client, "youtube")
    at = (utcnow() + timedelta(days=3)).isoformat()
    post = _post(client, h, clip, conn, at=at, options=YT_OPTS).json()
    assert post["native_schedule"] is True
    runner().tick()
    sent = [c for c in MockProvider.calls if c[1] == "publish"][0][2]
    assert sent["publish_at"] is not None and abs((sent["publish_at"] - utcnow()).total_seconds() - 3 * 86400) < 120
    after = client.get(f"/api/publish/posts/{post['id']}").json()
    assert after["status"] == "published" and not after["can_cancel"]
    assert client.post(f"/api/publish/posts/{post['id']}/cancel", headers=h).json()["error"] == "already_uploaded"


def test_instagram_waits_until_due_then_processes(client, pub, saas_db):
    from saas.common import utcnow
    from saas.models.publish import PublishPost

    u = make_user(saas_db, "ig@example.com")
    clip = make_clip(saas_db, u)
    h = login(client, "ig@example.com")
    conn = connected(client, "instagram")
    post = _post(client, h, clip, conn, at=(utcnow() + timedelta(hours=2)).isoformat()).json()
    assert runner().tick()["posts"] == {}
    row = post_row(saas_db, post["id"])
    row.run_at = utcnow() - timedelta(minutes=1)
    saas_db.commit()
    assert runner().tick()["posts"][post["id"]] == "processing"
    assert post_row(saas_db, post["id"]).status == "processing"
    due_now(saas_db, post["id"])
    assert runner().tick()["posts"][post["id"]] == "published"
    assert post_row(saas_db, post["id"]).remote_url


def test_validation_follows_each_platform(client, pub, saas_db):
    from saas.common import utcnow

    u = make_user(saas_db, "val@example.com")
    clip = make_clip(saas_db, u)
    long_clip = make_clip(saas_db, u, duration=200)
    h = login(client, "val@example.com")
    yt = connected(client, "youtube")
    tt = connected(client, "tiktok")
    ig = connected(client, "instagram")
    assert _post(client, h, clip, yt, options={"privacy": "public"}).json()["error"] == "invalid_options"
    assert _post(client, h, clip, yt, options={"made_for_kids": False}).json()["error"] == "invalid_options"
    no_guidelines = {"privacy": "public", "made_for_kids": False}
    assert _post(client, h, clip, yt, options=no_guidelines).json()["error"] == "guidelines_required"
    assert _post(client, h, clip, yt, title="a <b>", options=YT_OPTS).json()["error"] == "invalid_text"
    assert _post(client, h, clip, yt, caption="é" * 2600, options=YT_OPTS).json()["error"] == "invalid_text"  # bytes
    assert _post(client, h, long_clip, yt, options=YT_OPTS).json()["error"] == "clip_too_long"
    assert _post(client, h, clip, yt, title="x" * 101, options=YT_OPTS).json()["error"] == "invalid_text"
    far = (utcnow() + timedelta(days=40)).isoformat()
    assert _post(client, h, clip, ig, at=far).json()["error"] == "time_too_far"
    past = (utcnow() - timedelta(hours=1)).isoformat()
    assert _post(client, h, clip, ig, at=past).json()["error"] == "time_in_past"
    assert _post(client, h, clip, ig, at="tomorrow").json()["error"] == "invalid_time"
    assert _post(client, h, clip, ig, at="2030-01-01T10:00:00").json()["error"] == "invalid_time"  # no offset
    assert _post(client, h, clip, ig, caption="#a " * 31).json()["error"] == "invalid_text"
    tt_ok = {"privacy_level": "PUBLIC_TO_EVERYONE", "consent": True}
    assert _post(client, h, clip, tt, options={"privacy_level": "PUBLIC_TO_EVERYONE"}).json()["error"] == "consent_required"
    assert _post(client, h, clip, tt, options={"privacy_level": "FOLLOWER_OF_CREATOR", "consent": True}).json()["error"] == "invalid_options"
    assert _post(client, h, clip, tt, options={**tt_ok, "allow_stitch": True}).json()["error"] == "invalid_options"
    assert _post(client, h, clip, tt, options={"privacy_level": "SELF_ONLY", "brand_content": True,
                                               "consent": True}).json()["error"] == "invalid_options"
    ok = _post(client, h, clip, tt, options={**tt_ok, "allow_comment": True, "brand_organic": True})
    assert ok.status_code == 201, ok.text
    assert ok.json()["options"]["allow_comment"] is True and "consent" not in ok.json()["options"]


def test_clip_retention_bounds_scheduling(client, pub, saas_db, monkeypatch):
    from saas.common import utcnow
    from saas.config import settings

    monkeypatch.setattr(settings, "clip_retention_days", 3)
    u = make_user(saas_db, "ret@example.com")
    clip = make_clip(saas_db, u)
    h = login(client, "ret@example.com")
    ig = connected(client, "instagram")
    at = (utcnow() + timedelta(days=5)).isoformat()
    assert _post(client, h, clip, ig, at=at).json()["error"] == "time_after_retention"


def test_tiktok_direct_and_inbox(client, pub, saas_db):
    from saas.publish.providers.mock import MockProvider

    u = make_user(saas_db, "tt@example.com")
    clip = make_clip(saas_db, u)
    clip2 = make_clip(saas_db, u, title="Second")
    h = login(client, "tt@example.com")
    tt = connected(client, "tiktok")
    info = client.get(f"/api/publish/connections/{tt['id']}/creator").json()["creator"]
    assert info["nickname"] == "Test creator" and "SELF_ONLY" in info["privacy_level_options"]
    direct = _post(client, h, clip, tt, options={"privacy_level": "SELF_ONLY", "consent": True}).json()
    inbox = _post(client, h, clip2, tt, mode="inbox").json()
    assert inbox["mode"] == "inbox"
    runner().tick()
    for pid in (direct["id"], inbox["id"]):
        due_now(saas_db, pid)
    runner().tick()
    assert post_row(saas_db, direct["id"]).status == "published"
    modes = [c[2]["mode"] for c in MockProvider.calls if c[1] == "publish"]
    assert sorted(modes) == ["direct", "inbox"]


def test_programmatic_tiktok_direct_is_refused_not_silently_rewritten(client, pub, saas_db):
    from saas.auth.errors import ApiError
    from saas.models.core import User
    from saas.models.publish import PublishPost
    from saas.publish import service

    u = make_user(saas_db, "ttapi@example.com")
    clip = make_clip(saas_db, u)
    h = login(client, "ttapi@example.com")
    tt = connected(client, "tiktok")
    for via in ("api", "mcp", "autopilot"):
        with pytest.raises(ApiError) as exc:
            service.create_post(saas_db, u, clip_id=clip.id, connection_id=tt["id"], mode="direct", via=via)
        assert exc.value.status == 400 and exc.value.code == "mode_not_allowed"
        assert "inbox" in exc.value.message.lower()
    assert saas_db.query(PublishPost).count() == 0
    ok = service.create_post(saas_db, saas_db.get(User, u.id), clip_id=clip.id, connection_id=tt["id"],
                             mode="inbox", via="api")
    assert ok.mode == "inbox"
    assert h


# ---- the runner's outcomes --------------------------------------------------------------------------------

def _scheduled(client, saas_db, email, platform="youtube", **body):
    u = make_user(saas_db, email)
    clip = make_clip(saas_db, u)
    h = login(client, email)
    conn = connected(client, platform)
    opts = YT_OPTS if platform == "youtube" else {}
    r = _post(client, h, clip, conn, options=opts, **body)
    assert r.status_code == 201, r.text
    return u, clip, h, conn, r.json()


def test_missed_window_fails_without_posting(client, pub, saas_db):
    from saas.common import utcnow
    from saas.publish.providers.mock import MockProvider

    _u, _c, _h, _conn, post = _scheduled(client, saas_db, "missed@example.com", "instagram")
    row = post_row(saas_db, post["id"])
    row.run_at = utcnow() - timedelta(hours=pub.late_grace_hours, minutes=5)
    saas_db.commit()
    assert runner().tick()["posts"][post["id"]] == "failed:missed_window"
    assert not [c for c in MockProvider.calls if c[1] == "publish"]
    body = client.get(f"/api/publish/posts/{post['id']}").json()
    assert body["can_retry"] and "offline" in body["error"]["message"]


def test_transient_error_is_retried_without_counting_an_attempt(client, pub, saas_db):
    from saas.publish.providers import PublishError
    from saas.publish.providers.mock import MockProvider

    _u, _c, _h, _conn, post = _scheduled(client, saas_db, "flaky@example.com")
    MockProvider.script["youtube"] = [PublishError("network", "no network", kind="transient")]
    assert runner().tick()["posts"][post["id"]] == "held:network"
    row = post_row(saas_db, post["id"])
    assert row.status == "scheduled" and row.attempts == 0 and row.next_attempt_at is not None
    assert runner().tick()["posts"] == {}  # backing off
    due_now(saas_db, post["id"])
    assert runner().tick()["posts"][post["id"]] == "published"
    assert post_row(saas_db, post["id"]).error_code is None


def test_b_m4_interrupted_uploads_count_toward_attempts(client, pub, saas_db):
    """B-M4 (2026-12-25 audit): a transient error AFTER bytes were sent (an interrupted upload
    session exists) burns an attempt; past max_content_attempts the post fails instead of
    looping init→fail until the deadline. Pre-send transients stay free (previous test)."""
    from saas.publish.providers import PublishError
    from saas.publish.providers.mock import MockProvider

    _u, _c, _h, _conn, post = _scheduled(client, saas_db, "interrupt@example.com")
    row = post_row(saas_db, post["id"])
    row.upload_session = "sess-1"  # bytes already went out on a previous try
    saas_db.commit()
    MockProvider.script["youtube"] = [
        PublishError("upload_interrupted", "interrupted", kind="transient")] * 5
    for _ in range(5):
        outcome = runner().tick()["posts"].get(post["id"], "")
        due_now(saas_db, post["id"])
        if outcome.startswith("failed"):
            break
    row = post_row(saas_db, post["id"])
    assert row.status == "failed", (row.status, row.attempts, row.error_code)
    assert row.error_code == "upload_interrupted"


def test_content_error_is_final_and_can_be_retried_by_hand(client, pub, saas_db):
    from saas.publish.providers import PublishError
    from saas.publish.providers.mock import MockProvider

    _u, _c, h, _conn, post = _scheduled(client, saas_db, "bad@example.com")
    MockProvider.script["youtube"] = [PublishError("rejected", "YouTube refused this video (invalidtitle).", kind="content")]
    assert runner().tick()["posts"][post["id"]] == "failed:rejected"
    row = post_row(saas_db, post["id"])
    assert row.status == "failed" and row.dedupe_key is None
    r = client.post(f"/api/publish/posts/{post['id']}/retry", json={}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "scheduled"
    assert runner().tick()["posts"][post["id"]] == "published"


def test_account_error_marks_the_connection_and_holds_the_post(client, pub, saas_db):
    from saas.models.publish import PublishConnection
    from saas.publish.providers import PublishError
    from saas.publish.providers.mock import MockProvider

    _u, _c, _h, conn, post = _scheduled(client, saas_db, "revoked@example.com")
    MockProvider.script["youtube"] = [PublishError("reconnect_required", "revoked", kind="account")]
    assert runner().tick()["posts"][post["id"]] == "held:reconnect_required"
    saas_db.expire_all()
    assert saas_db.get(PublishConnection, conn["id"]).status == "needs_reconnect"
    row = post_row(saas_db, post["id"])
    assert row.status == "scheduled" and row.error_code == "reconnect_required"
    due_now(saas_db, post["id"])
    assert runner().tick()["posts"][post["id"]] == "held:reconnect_required"  # still waiting for the customer
    connected(client, "youtube")  # the customer reconnects the same channel
    due_now(saas_db, post["id"])
    assert runner().tick()["posts"][post["id"]] == "published"


def test_unknown_outcome_is_settled_by_asking_never_by_uploading_again(client, pub, saas_db):
    from saas.publish.providers import PublishError
    from saas.publish.providers.mock import MockProvider

    _u, _c, _h, _conn, post = _scheduled(client, saas_db, "unknown@example.com")
    MockProvider.script["youtube"] = [PublishError("outcome_unknown", "dropped", kind="unknown")]
    assert runner().tick()["posts"][post["id"]] == "checking"
    row = post_row(saas_db, post["id"])
    assert row.status == "checking" and row.upload_session and row.attempts == 1
    due_now(saas_db, post["id"])
    assert runner().tick()["posts"][post["id"]] == "published"
    assert len([c for c in MockProvider.calls if c[1] == "publish"]) == 1
    assert [c for c in MockProvider.calls if c[1] == "reconcile"]


def test_a_crash_mid_upload_is_recovered_by_asking(client, pub, saas_db):
    from saas.common import utcnow
    from saas.publish.providers import Reconciled
    from saas.publish.providers.mock import MockProvider

    _u, _c, _h, _conn, post = _scheduled(client, saas_db, "crash@example.com")
    row = post_row(saas_db, post["id"])
    row.status, row.leased_by, row.remote_ref = "uploading", "dead-runner", "ref-crashed"
    row.lease_until = utcnow() - timedelta(minutes=1)
    saas_db.commit()
    MockProvider.reconcile_with["youtube"] = Reconciled("not_posted")
    out = runner().tick()
    assert out["recovered"] == 1 and out["posts"][post["id"]] == "rescheduled"
    assert runner().tick()["posts"][post["id"]] == "published"  # it never went out, so now it goes once
    assert len([c for c in MockProvider.calls if c[1] == "publish"]) == 1


def test_still_unknown_is_reported_not_resent(client, pub, saas_db, monkeypatch):
    from saas.common import utcnow
    from saas.publish.providers import Reconciled
    from saas.publish.providers.mock import MockProvider

    _u, _c, _h, _conn, post = _scheduled(client, saas_db, "lost@example.com")
    row = post_row(saas_db, post["id"])
    row.status, row.remote_ref, row.started_at = "checking", "ref-lost", utcnow() - timedelta(hours=7)
    saas_db.commit()
    MockProvider.reconcile_with["youtube"] = Reconciled("unknown")
    assert runner().tick()["posts"][post["id"]] == "failed:unknown_outcome"
    assert not [c for c in MockProvider.calls if c[1] == "publish"]


def test_one_post_per_account_at_a_time(client, pub, saas_db):
    from saas.publish import access

    _u, _c, _h, conn, post = _scheduled(client, saas_db, "busy@example.com")
    assert access.try_lease(saas_db, conn["id"], "another-runner", 5)
    assert runner().tick()["posts"][post["id"]] == "busy"
    access.release(saas_db, conn["id"], "another-runner")
    assert runner().tick()["posts"][post["id"]] == "published"


def test_claim_is_guarded(client, pub, saas_db):
    from saas.publish.runner import Runner

    _u, _c, _h, _conn, post = _scheduled(client, saas_db, "race@example.com")
    a, b = Runner(runner_id="a"), Runner(runner_id="b")
    row = post_row(saas_db, post["id"])
    assert a._claim(saas_db, row) == "scheduled"
    assert b._claim(saas_db, post_row(saas_db, post["id"])) is None
    assert post_row(saas_db, post["id"]).leased_by == "a"


def test_cancel_only_before_it_starts(client, pub, saas_db):
    from saas.common import utcnow

    _u, clip, h, conn, post = _scheduled(client, saas_db, "cancel@example.com", "instagram",
                                         at=(utcnow() + timedelta(hours=1)).isoformat())
    r = client.post(f"/api/publish/posts/{post['id']}/cancel", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "canceled"
    again = _post(client, h, clip, conn).json()  # a canceled post frees the slot
    row = post_row(saas_db, again["id"])
    row.status, row.leased_by, row.lease_until = "uploading", "x", utcnow() + timedelta(minutes=5)
    saas_db.commit()
    assert client.post(f"/api/publish/posts/{again['id']}/cancel", headers=h).json()["error"] == "already_started"


def test_patch_changes_a_waiting_post(client, pub, saas_db):
    from saas.common import utcnow

    _u, _c, h, _conn, post = _scheduled(client, saas_db, "patch@example.com", "instagram",
                                        at=(utcnow() + timedelta(hours=1)).isoformat())
    later = (utcnow() + timedelta(hours=5)).isoformat()
    r = client.patch(f"/api/publish/posts/{post['id']}", json={"caption": "New words", "at": later}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["caption"] == "New words"
    assert post_row(saas_db, post["id"]).run_at > utcnow() + timedelta(hours=4)


def test_patch_enforces_the_same_account_platform_and_connection_gates_as_creating(client, pub, saas_db, monkeypatch):
    from saas.common import utcnow
    from saas.models.publish import PublishConnection
    from saas.publish import service as publish_service

    u, _c, h, conn, post = _scheduled(client, saas_db, "patch-gates@example.com", "instagram",
                                      at=(utcnow() + timedelta(hours=1)).isoformat())
    row = saas_db.get(PublishConnection, conn["id"])
    row.status = "needs_reconnect"
    saas_db.commit()
    r = client.patch(f"/api/publish/posts/{post['id']}", json={"caption": "Changed"}, headers=h)
    assert r.status_code == 409 and r.json()["error"] == "reconnect_required", r.text
    row.status = "active"
    saas_db.commit()
    monkeypatch.setattr(pub, "instagram", "off")
    r = client.patch(f"/api/publish/posts/{post['id']}", json={"caption": "Changed"}, headers=h)
    assert r.status_code == 404 and r.json()["error"] == "not_found", r.text  # as create: hidden platform hides the account
    monkeypatch.setattr(pub, "instagram", "on")
    real_configured = publish_service.configured
    monkeypatch.setattr(publish_service, "configured", lambda platform: False)
    r = client.patch(f"/api/publish/posts/{post['id']}", json={"caption": "Changed"}, headers=h)
    assert r.status_code == 503 and r.json()["error"] == "publishing_not_configured", r.text
    monkeypatch.setattr(publish_service, "configured", real_configured)
    u = saas_db.get(type(u), u.id)
    u.status = "disabled"
    saas_db.commit()
    from saas.auth.errors import ApiError

    with pytest.raises(ApiError) as exc:
        publish_service.update_post(saas_db, saas_db.get(type(u), u.id), post["id"], title="Changed")
    assert exc.value.status == 403 and exc.value.code == "account_unavailable"
    assert post_row(saas_db, post["id"]).caption != "Changed"


def test_patch_checks_tiktok_scopes_for_the_posts_mode(client, pub, saas_db):
    from saas.models.publish import PublishConnection

    u = make_user(saas_db, "patch-scope@example.com")
    clip = make_clip(saas_db, u)
    h = login(client, "patch-scope@example.com")
    conn = connected(client, "tiktok")
    post = _post(client, h, clip, conn, options={"privacy_level": "SELF_ONLY", "consent": True}).json()
    row = saas_db.get(PublishConnection, conn["id"])
    row.scopes = ["user.info.basic"]
    saas_db.commit()
    r = client.patch(f"/api/publish/posts/{post['id']}", json={"title": "Changed"}, headers=h)
    assert r.status_code == 409 and r.json()["error"] == "reconnect_required", r.text
    assert post_row(saas_db, post["id"]).title != "Changed"


def test_youtube_upload_allowance_is_shared_and_waits_for_the_reset(client, pub, saas_db, monkeypatch):
    from saas.publish import quota

    monkeypatch.setattr(pub, "youtube_daily_uploads", 1)  # the project's videos.insert bucket, for every customer
    u = make_user(saas_db, "quota@example.com")
    c1, c2 = make_clip(saas_db, u), make_clip(saas_db, u, title="Two")
    h = login(client, "quota@example.com")
    conn = connected(client, "youtube")
    p1 = _post(client, h, c1, conn, options=YT_OPTS).json()
    p2 = _post(client, h, c2, conn, options=YT_OPTS).json()
    out = runner().tick()
    assert out["posts"][p1["id"]] == "published"
    assert out["posts"][p2["id"]] in ("held:youtube_quota", "failed:youtube_quota")  # failed when the reset is
    row = post_row(saas_db, p2["id"])                                                # past the post's window
    assert row.error_code == "youtube_quota"
    if row.status == "scheduled":
        assert row.next_attempt_at > row.run_at + timedelta(minutes=5)
    assert quota.status(saas_db, "youtube")["used"] == 1


def test_youtube_says_quota_exceeded_and_we_believe_it(client, pub, saas_db):
    from saas.publish import quota
    from saas.publish.providers import PublishError
    from saas.publish.providers.mock import MockProvider

    _u, _c, _h, _conn, post = _scheduled(client, saas_db, "gquota@example.com")
    MockProvider.script["youtube"] = [PublishError("youtube_quota", "used up", kind="quota", retry_after=3600)]
    runner().tick()
    assert quota.status(saas_db, "youtube")["used"] == pub.youtube_daily_uploads


def test_account_mismatch_is_refused(client, pub, saas_db):
    from saas.models.publish import PublishConnection
    from saas.publish.providers.mock import MockProvider

    _u, _c, _h, conn, post = _scheduled(client, saas_db, "mismatch@example.com")
    MockProvider.accounts["youtube"] = "someone-elses-channel"
    assert runner().tick()["posts"][post["id"]] == "failed:account_mismatch"
    saas_db.expire_all()
    assert saas_db.get(PublishConnection, conn["id"]).status == "mismatch"
    assert not [c for c in MockProvider.calls if c[1] == "publish"]


# ---- isolation --------------------------------------------------------------------------------------------

def test_one_users_token_never_touches_anothers_clip(client, pub, saas_db):
    from saas.models.publish import PublishPost
    from saas.publish.providers.mock import MockProvider

    a = make_user(saas_db, "ia@example.com")
    b = make_user(saas_db, "ib@example.com")
    clip_a = make_clip(saas_db, a)
    clip_b = make_clip(saas_db, b)
    login(client, "ia@example.com")
    conn_a = connected(client, "youtube")
    h = login(client, "ib@example.com")
    conn_b = connected(client, "youtube")
    assert _post(client, h, clip_a, conn_b, options=YT_OPTS).status_code == 404  # A's clip
    assert _post(client, h, clip_b, conn_a, options=YT_OPTS).status_code == 404  # A's account
    # A forged row that pairs B's clip with A's connection is refused by the runner before any token is used.
    saas_db.add(PublishPost(id="pst_forged", user_id=b.id, clip_id=clip_b.id, connection_id=conn_a["id"],
                            platform="youtube", options=YT_OPTS, title="x"))
    saas_db.commit()
    MockProvider.calls.clear()
    assert runner().tick()["posts"]["pst_forged"] == "failed:account_mismatch"
    assert not [c for c in MockProvider.calls if c[1] in ("publish", "refresh", "account")]


def test_disconnect_revokes_wipes_and_cancels(client, pub, saas_db):
    from saas.common import utcnow
    from saas.models.publish import PublishConnection
    from saas.publish.providers.mock import MockProvider

    _u, _c, h, conn, post = _scheduled(client, saas_db, "bye@example.com", "instagram",
                                       at=(utcnow() + timedelta(hours=1)).isoformat())
    r = client.delete(f"/api/publish/connections/{conn['id']}", headers=h)
    assert r.json() == {"ok": True, "canceled_posts": 1}
    saas_db.expire_all()
    row = saas_db.get(PublishConnection, conn["id"])
    assert row.status == "revoked" and row.access_token is None and row.refresh_token is None
    assert row.account_name == "" and row.account_id.startswith("forgotten:")  # authorised data goes with the token
    assert ("instagram", "revoke", None) in MockProvider.calls
    assert post_row(saas_db, post["id"]).status == "canceled"
    assert client.get("/api/publish/connections").json()["connections"] == []


def test_deleted_clip_cancels_its_waiting_posts(client, pub, saas_db):
    from saas.common import utcnow

    _u, clip, h, _conn, post = _scheduled(client, saas_db, "gone@example.com", "instagram",
                                          at=(utcnow() + timedelta(hours=1)).isoformat())
    assert client.delete(f"/api/clips/{clip.id}", headers=h).status_code == 200
    assert runner().tick()["swept"]["canceled"] == 1
    assert post_row(saas_db, post["id"]).error_code == "clip_deleted"


def test_account_deletion_wipes_tokens_and_export_has_no_secrets(client, pub, saas_db):
    from saas.auth import service as auth_service
    from saas.models.core import User
    from saas.models.publish import PublishConnection

    u, _c, h, conn, post = _scheduled(client, saas_db, "del@example.com", "tiktok", mode="inbox")
    export = auth_service.export_account(saas_db, saas_db.get(User, u.id))
    text = json.dumps(export, default=str)
    assert export["connected_accounts"][0]["id"] == conn["id"] and export["posts"][0]["id"] == post["id"]
    assert "v1." not in text and "at-" not in text
    auth_service.delete_account(saas_db, saas_db.get(User, u.id))
    saas_db.commit()
    saas_db.expire_all()
    row = saas_db.get(PublishConnection, conn["id"])
    assert row.access_token is None and row.status == "revoked" and row.account_name == ""
    assert post_row(saas_db, post["id"]).status == "canceled"


# ---- Meta's callbacks -------------------------------------------------------------------------------------

def _signed(secret: str, payload: dict) -> str:
    def b64(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).decode().rstrip("=")
    body = b64(json.dumps(payload).encode())
    sig = b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
    return f"{sig}.{body}"


def test_instagram_deauthorize_and_data_deletion(client, pub, saas_db, monkeypatch):
    from saas.models.publish import PublishConnection

    monkeypatch.setattr(pub, "instagram_app_secret", "meta-secret")
    _u, _c, _h, conn, post = _scheduled(client, saas_db, "meta@example.com", "instagram",
                                        at=(__import__("saas.common", fromlist=["utcnow"]).utcnow()
                                            + timedelta(hours=1)).isoformat())
    bad = client.post("/webhooks/instagram/deauthorize", data={"signed_request": _signed("wrong", {"user_id": "x"})})
    assert bad.status_code == 400
    ok = client.post("/webhooks/instagram/data-deletion",
                     data={"signed_request": _signed("meta-secret", {"algorithm": "HMAC-SHA256",
                                                                     "user_id": conn["account"]["id"]})})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["url"].endswith(body["confirmation_code"])
    saas_db.expire_all()
    row = saas_db.get(PublishConnection, conn["id"])
    assert row.access_token is None and row.account_id.startswith("forgotten:") and row.account_name == ""
    assert post_row(saas_db, post["id"]).status == "canceled"
    # Meta: the link and code must give the person "a human-readable explanation of the status"
    status = client.get(f"/webhooks/instagram/deletion/{body['confirmation_code']}")
    assert status.status_code == 200 and status.headers["content-type"].startswith("text/html")
    assert "Your Instagram data is deleted." in status.text and body["confirmation_code"] in status.text
    assert client.get("/webhooks/instagram/deletion/del_nope").status_code == 404


def test_a_revoked_youtube_users_data_goes_within_30_days():
    """YouTube's developer policies III.E.4: data of a user whose token can no longer be refreshed is deleted within
    30 calendar days. The runner tries each token every RECHECK_DAYS and forgets a broken one FORGET_DAYS later."""
    from saas.publish import runner

    assert runner.RECHECK_DAYS + runner.FORGET_DAYS < 30
