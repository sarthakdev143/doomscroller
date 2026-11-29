"""The edges where a post could go out twice, go out wrongly public, or leave a token behind: lost claims, dropped
replies after the bytes went, disconnects racing a refresh, retries of long-held posts, unreadable sessions."""
from __future__ import annotations

from datetime import timedelta

import httpx
import pytest

from core_fixtures import core, csrf, login, make_user  # noqa: F401
from publish_fixtures import YT_OPTS, connected, due_now, make_clip, post_row, pub, runner  # noqa: F401


def _post(client, h, clip, conn, **body):
    r = client.post("/api/publish/posts", json={"clip_id": clip.id, "connection_id": conn["id"], **body}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def _setup(client, saas_db, email, platform="youtube"):
    u = make_user(saas_db, email)
    clip = make_clip(saas_db, u)
    h = login(client, email)
    return u, clip, h, connected(client, platform)


@pytest.mark.parametrize("status,reason", [(503, "backendError"), (500, ""), (429, ""), (403, "rateLimitExceeded"),
                                           (403, "quotaExceeded"), (401, "authError")])
def test_youtube_anything_but_a_content_fault_after_the_bytes_is_unknown(status, reason):
    from saas.publish.providers.youtube import classify

    resp = httpx.Response(status, json={"error": {"errors": [{"reason": reason}] if reason else []}})
    assert classify(resp, sent=True).kind == "unknown"
    content = httpx.Response(400, json={"error": {"errors": [{"reason": "invalidTitle"}]}})
    assert classify(content, sent=True).kind == "content"


def test_youtube_partial_upload_reads_as_partial():
    from saas.publish.providers import PublishContext
    from saas.publish.providers.youtube import YouTubeProvider

    p = YouTubeProvider(httpx.MockTransport(lambda req: httpx.Response(308, headers={"Range": "bytes=0-999"})))
    ctx = PublishContext(access_token="a", account_id="c", file=None)
    session = "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=1"
    assert p.reconcile(ctx, None, session).state == "partial"
    assert p.reconcile(ctx, None, "https://storage.googleapis.com/bucket/x").state == "unknown"  # pinned to www


def test_unlisted_or_private_later_is_posted_at_the_time_not_made_public(client, pub, saas_db):
    from saas.common import utcnow

    _u, clip, h, yt = _setup(client, saas_db, "unl@example.com")
    clip2 = make_clip(saas_db, _u, title="Two")
    at = (utcnow() + timedelta(days=1)).isoformat()
    unlisted = _post(client, h, clip, yt, at=at, options={**YT_OPTS, "privacy": "unlisted"})
    assert unlisted["native_schedule"] is False
    assert post_row(saas_db, unlisted["id"]).run_at > utcnow() + timedelta(hours=23)
    public = _post(client, h, clip2, yt, at=at, options=YT_OPTS)
    assert public["native_schedule"] is True and post_row(saas_db, public["id"]).run_at <= utcnow()


def test_a_runner_that_lost_its_claim_stops_before_sending(client, pub, saas_db):
    from saas.models.publish import PublishPost
    from saas.publish import providers
    from saas.publish.providers.mock import MockProvider

    _u, clip, h, yt = _setup(client, saas_db, "lost@example.com")
    post = _post(client, h, clip, yt, options=YT_OPTS)
    sent = []

    class Thief(MockProvider):
        def publish(self, ctx):
            from saas.db import SessionLocal

            other = SessionLocal()
            row = other.get(PublishPost, post["id"])
            row.leased_by = "another-runner"  # its lease ran out and someone else took it
            other.commit()
            other.close()
            ctx.save(upload_session="https://www.googleapis.com/upload/x")
            sent.append(1)  # never reached
            return super().publish(ctx)

    providers.override("youtube", Thief("youtube"))
    try:
        assert runner().tick()["posts"][post["id"]] == "lost"
    finally:
        providers.override("youtube", None)
    assert sent == [] and post_row(saas_db, post["id"]).upload_session is None


def test_tiktok_pull_init_dropped_is_never_retried(tmp_path):
    from saas.publish.providers import PublishContext, PublishError, UploadFile
    from saas.publish.providers.tiktok import TikTokProvider

    def boom(req):
        raise httpx.ReadTimeout("no answer")

    f = tmp_path / "v.mp4"
    f.write_bytes(b"x" * 100)
    ctx = PublishContext(access_token="a", account_id="o", file=UploadFile(path=f, size=100), mode="inbox",
                         source_url="https://app/files/v")
    with pytest.raises(PublishError) as e:
        TikTokProvider(httpx.MockTransport(boom)).publish(ctx)
    assert e.value.kind == "content" and e.value.code == "unknown_outcome"


def test_a_refresh_racing_a_disconnect_writes_nothing_back(client, pub, saas_db):
    from saas.common import utcnow
    from saas.models.publish import PublishConnection
    from saas.publish import access, providers
    from saas.publish.providers import PublishError

    _u, _clip, h, yt = _setup(client, saas_db, "race2@example.com")
    stale = saas_db.get(PublishConnection, yt["id"])
    stale.access_expires_at = utcnow() - timedelta(minutes=1)  # due for a refresh
    saas_db.commit()
    assert client.delete(f"/api/publish/connections/{yt['id']}", headers=h).status_code == 200
    with pytest.raises(PublishError):
        access.fresh_tokens(saas_db, stale, providers.get("youtube"))
    saas_db.expire_all()
    row = saas_db.get(PublishConnection, yt["id"])
    assert row.status == "revoked" and row.access_token is None


def test_revoked_rows_never_keep_a_token(client, pub, saas_db):
    from saas.models.publish import PublishConnection

    _u, _clip, h, yt = _setup(client, saas_db, "wipe@example.com")
    row = saas_db.get(PublishConnection, yt["id"])
    blob = row.access_token
    client.delete(f"/api/publish/connections/{yt['id']}", headers=h)
    saas_db.expire_all()
    row = saas_db.get(PublishConnection, yt["id"])
    row.access_token = blob  # as if a racing write had put it back
    saas_db.commit()
    assert runner().tick()["swept"]["wiped"] == 1
    saas_db.expire_all()
    assert saas_db.get(PublishConnection, yt["id"]).access_token is None


def test_a_retried_post_gets_its_own_clock(client, pub, saas_db):
    from saas.common import utcnow
    from saas.publish.providers import PublishError
    from saas.publish.providers.mock import MockProvider

    _u, clip, h, ig = _setup(client, saas_db, "clock@example.com", "instagram")
    post = _post(client, h, clip, ig)
    MockProvider.script["instagram"] = [PublishError("rejected", "bad", kind="content")]
    runner().tick()
    row = post_row(saas_db, post["id"])
    row.started_at = utcnow() - timedelta(hours=7)
    saas_db.commit()
    assert client.post(f"/api/publish/posts/{post['id']}/retry", json={}, headers=h).status_code == 200
    assert runner().tick()["posts"][post["id"]] == "processing"
    due_now(saas_db, post["id"])
    assert runner().tick()["posts"][post["id"]] == "published"  # not processing_timeout


def test_retry_onto_a_newer_post_for_the_same_account_is_a_409(client, pub, saas_db):
    from saas.publish.providers import PublishError
    from saas.publish.providers.mock import MockProvider

    _u, clip, h, ig = _setup(client, saas_db, "dup@example.com", "instagram")
    first = _post(client, h, clip, ig)
    MockProvider.script["instagram"] = [PublishError("rejected", "bad", kind="content")]
    runner().tick()
    _post(client, h, clip, ig)  # a new post took the slot
    r = client.post(f"/api/publish/posts/{first['id']}/retry", json={}, headers=h)
    assert r.status_code == 409 and r.json()["error"] == "already_posted"


def test_an_unreadable_upload_session_is_never_taken_for_never_started(client, pub, saas_db):
    from saas.publish.providers.mock import MockProvider

    _u, clip, h, yt = _setup(client, saas_db, "sealed@example.com")
    post = _post(client, h, clip, yt, options=YT_OPTS)
    row = post_row(saas_db, post["id"])
    row.status, row.upload_session, row.remote_ref = "checking", "v1.not-a-real-blob", "ref-x"
    saas_db.commit()
    assert runner().tick()["posts"][post["id"]] == "checking"
    assert not [c for c in MockProvider.calls if c[1] in ("publish", "reconcile")]


def test_malformed_tiktok_signatures_are_refused_quietly(monkeypatch):
    from saas.publish.config import publish_settings
    from saas.publish.routes import tiktok_signature_ok

    monkeypatch.setattr(publish_settings, "tiktok_client_secret", "s")
    for header in ("t=²,s=00", "t=1,s=é" * 3, "t=,s=", "garbage", "t=1"):
        assert tiktok_signature_ok(b"{}", header) is False


def test_instagram_keeps_every_id_meta_may_name(monkeypatch):
    from saas.publish.config import publish_settings
    from saas.publish.providers.instagram import InstagramProvider

    monkeypatch.setattr(publish_settings, "instagram_app_id", "i")
    resp = {"id": "app-scoped-9", "user_id": "pro-1", "username": "me", "account_type": "MEDIA_CREATOR"}
    acct = InstagramProvider(httpx.MockTransport(lambda req: httpx.Response(200, json=resp))).account("t", "token-7")
    assert acct.account_id == "pro-1"
    assert acct.meta["app_user_id"] == "app-scoped-9" and acct.meta["token_user_id"] == "token-7"
