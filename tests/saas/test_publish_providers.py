"""The real providers' HTTP, offline: request shapes, error classification and reconciliation, driven through
httpx.MockTransport. Nothing here reaches a platform."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest


@pytest.fixture()
def keys(monkeypatch):
    from saas.publish.config import publish_settings

    for name, value in (("youtube_client_id", "yt-id"), ("youtube_client_secret", "yt-secret"),
                        ("instagram_app_id", "ig-id"), ("instagram_app_secret", "ig-secret"),
                        ("tiktok_client_key", "tt-key"), ("tiktok_client_secret", "tt-secret")):
        monkeypatch.setattr(publish_settings, name, value)
    return publish_settings


@pytest.fixture()
def video(tmp_path):
    p = tmp_path / "clip.mp4"
    p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 40)
    return p


def ctx_for(video, **kw):
    from saas.publish.providers import PublishContext, UploadFile

    saved: dict = {}
    base = dict(access_token="AT", account_id="acct", file=UploadFile(path=video, size=video.stat().st_size),
                title="My clip", caption="Words #shorts", tags=["#shorts", "fun"], save=lambda **v: saved.update(v))
    base.update(kw)
    return PublishContext(**base), saved


def transport(handler, log):
    def wrapped(request: httpx.Request):
        body = request.read()
        log.append((request.method, str(request.url), dict(request.headers), body))
        return handler(request, body)
    return httpx.MockTransport(wrapped)


# ---- YouTube ----------------------------------------------------------------------------------------------

def test_youtube_authorize_url_asks_for_offline_access_with_pkce(keys):
    from saas.publish.providers.youtube import READ_SCOPE, UPLOAD_SCOPE, YouTubeProvider

    url = YouTubeProvider().authorize_url(state="s1", code_challenge="cc", redirect_uri="https://app/cb")
    q = parse_qs(urlsplit(url).query)
    assert q["client_id"] == ["yt-id"] and q["access_type"] == ["offline"] and q["code_challenge_method"] == ["S256"]
    assert set(q["scope"][0].split()) == {UPLOAD_SCOPE, READ_SCOPE} and q["include_granted_scopes"] == ["false"]


def test_youtube_exchange_refuses_an_unticked_upload_box(keys):
    from saas.publish.providers import PublishError
    from saas.publish.providers.youtube import READ_SCOPE, UPLOAD_SCOPE, YouTubeProvider

    log: list = []

    def handler(req, body):
        form = parse_qs(body.decode())
        assert form["code_verifier"] == ["v"] and form["client_secret"] == ["yt-secret"]
        scope = READ_SCOPE if form["code"] == ["partial"] else f"{UPLOAD_SCOPE} {READ_SCOPE}"
        return httpx.Response(200, json={"access_token": "a", "refresh_token": "r", "expires_in": 3599, "scope": scope})

    p = YouTubeProvider(transport(handler, log))
    with pytest.raises(PublishError) as e:
        p.exchange_code(code="partial", code_verifier="v", redirect_uri="https://app/cb")
    assert e.value.code == "scope_missing"
    t = p.exchange_code(code="full", code_verifier="v", redirect_uri="https://app/cb")
    assert t.refresh_token == "r" and UPLOAD_SCOPE in t.scopes


def test_youtube_upload_saves_the_session_before_sending_bytes(keys, video):
    from saas.publish.providers.youtube import YouTubeProvider

    log: list = []
    session = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&upload_id=XYZ"

    def handler(req, body):
        if req.method == "POST":
            meta = json.loads(body)
            assert meta["status"]["privacyStatus"] == "private" and meta["status"]["publishAt"].endswith("Z")
            assert meta["status"]["selfDeclaredMadeForKids"] is False
            assert meta["paidProductPlacementDetails"] == {"hasPaidProductPlacement": True}
            assert meta["snippet"]["title"] == "My clip" and meta["snippet"]["tags"] == ["shorts", "fun"]
            assert req.headers["x-upload-content-length"] == str(video.stat().st_size)
            assert "paidProductPlacementDetails" in req.url.params["part"]
            return httpx.Response(200, headers={"Location": session})
        assert saved.get("upload_session") == session  # saved before the PUT
        assert body == video.read_bytes()
        return httpx.Response(201, json={"id": "vid123"})

    at = datetime.now(timezone.utc) + timedelta(days=2)
    ctx, saved = ctx_for(video, options={"privacy": "public", "made_for_kids": False, "paid_promotion": True},
                         publish_at=at)
    out = YouTubeProvider(transport(handler, log)).publish(ctx)
    assert out.state == "published" and out.remote_id == "vid123"
    assert out.remote_url == "https://www.youtube.com/shorts/vid123"
    assert log[0][2]["authorization"] == "Bearer AT"
    assert "authorization" not in log[1][2]  # the session URL carries the upload; the token stays home


def test_youtube_refuses_a_session_url_off_google(keys, video):
    from saas.publish.providers import PublishError
    from saas.publish.providers.youtube import YouTubeProvider

    def handler(req, body):
        return httpx.Response(200, headers={"Location": "https://evil.example/upload"})

    ctx, saved = ctx_for(video, options={"privacy": "public"})
    with pytest.raises(PublishError) as e:
        YouTubeProvider(transport(handler, [])).publish(ctx)
    assert e.value.code == "unexpected_upload_url" and "upload_session" not in saved


@pytest.mark.parametrize("status,reason,kind,code", [
    (403, "quotaExceeded", "quota", "youtube_quota"),
    (400, "uploadLimitExceeded", "quota", "channel_upload_limit"),
    (401, "authError", "account", "reconnect_required"),
    (401, "youtubeSignupRequired", "account", "no_channel"),
    (403, "insufficientPermissions", "account", "reconnect_required"),
    (400, "invalidTitle", "content", "rejected"),
    (403, "forbiddenPrivacySetting", "content", "rejected"),
    (403, "rateLimitExceeded", "transient", "rate_limited"),
    (503, "backendError", "transient", "rate_limited"),
    (500, "", "transient", "youtube_unavailable"),
])
def test_youtube_errors_are_classified(status, reason, kind, code):
    from saas.publish.providers.youtube import classify

    errors = [{"reason": reason}] if reason else []
    resp = httpx.Response(status, json={"error": {"code": status, "errors": errors}})
    err = classify(resp, sent=False)
    assert (err.kind, err.code) == (kind, code)
    if kind == "quota" and code == "youtube_quota":
        assert 0 < err.retry_after <= 86400 + 600


def test_youtube_dropped_bytes_are_unknown_and_reconcile_asks_the_session(keys, video):
    from saas.publish.providers.youtube import YouTubeProvider

    session = "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=S"
    state = {"phase": "init"}

    def handler(req, body):
        if req.method == "POST":
            return httpx.Response(200, headers={"Location": session})
        if state["phase"] == "init":
            state["phase"] = "query"
            raise httpx.ReadError("connection reset")
        assert req.headers["content-range"] == f"bytes */{video.stat().st_size}"
        return httpx.Response(state.get("answer", 201), json={"id": "vidZ"} if state.get("answer", 201) != 308 else {})

    p = YouTubeProvider(transport(handler, []))
    ctx, saved = ctx_for(video, options={"privacy": "private"})
    from saas.publish.providers import PublishError

    with pytest.raises(PublishError) as e:
        p.publish(ctx)
    assert e.value.kind == "unknown"
    assert p.reconcile(ctx, None, saved["upload_session"]).state == "published"
    state["answer"] = 308
    assert p.reconcile(ctx, None, saved["upload_session"]).state == "not_posted"
    assert p.reconcile(ctx, None, None).state == "not_posted"
    assert p.reconcile(ctx, None, "https://evil.example/x").state == "unknown"


# ---- Instagram --------------------------------------------------------------------------------------------

def test_instagram_exchange_swaps_for_a_long_lived_token(keys):
    from saas.publish.providers.instagram import InstagramProvider

    log: list = []

    def handler(req, body):
        if req.url.host == "api.instagram.com":
            assert parse_qs(body.decode())["code"] == ["abc"]  # the "#_" Instagram appends is stripped
            return httpx.Response(200, json={"data": [{"access_token": "short", "user_id": "1789",
                                                       "permissions": "instagram_business_basic,"
                                                                      "instagram_business_content_publish"}]})
        assert req.url.params["grant_type"] == "ig_exchange_token" and req.url.params["access_token"] == "short"
        return httpx.Response(200, json={"access_token": "long", "token_type": "bearer", "expires_in": 5183944})

    t = InstagramProvider(transport(handler, log)).exchange_code(code="abc#_", code_verifier="", redirect_uri="https://app/cb")
    assert t.access_token == "long" and t.account_hint == "1789"
    assert t.expires_at > datetime.now(timezone.utc) + timedelta(days=59)


def test_instagram_needs_a_professional_account(keys):
    from saas.publish.providers import PublishError
    from saas.publish.providers.instagram import InstagramProvider

    def handler(req, body):
        assert req.headers["authorization"] == "Bearer TOK" and "access_token" not in req.url.params
        return httpx.Response(200, json={"user_id": "1", "username": "me", "account_type": "PERSONAL"})

    with pytest.raises(PublishError) as e:
        InstagramProvider(transport(handler, [])).account("TOK")
    assert e.value.code == "not_professional"


def test_instagram_reel_by_url_then_publish(keys, video):
    from saas.publish.providers.instagram import InstagramProvider

    log: list = []
    status = {"code": "IN_PROGRESS"}

    def handler(req, body):
        path = req.url.path
        if path.endswith("/acct/media"):
            form = parse_qs(body.decode())
            assert form["media_type"] == ["REELS"] and form["video_url"] == ["https://app/files/x"]
            assert form["share_to_feed"] == ["true"] and "upload_type" not in form
            return httpx.Response(200, json={"id": "C1"})
        if path.endswith("/C1"):
            return httpx.Response(200, json={"status_code": status["code"]})
        if path.endswith("/acct/media_publish"):
            assert parse_qs(body.decode())["creation_id"] == ["C1"]
            return httpx.Response(200, json={"id": "M1"})
        if path.endswith("/M1"):
            return httpx.Response(200, json={"permalink": "https://www.instagram.com/reel/abc/"})
        raise AssertionError(path)

    p = InstagramProvider(transport(handler, log))
    ctx, saved = ctx_for(video, source_url="https://app/files/x", options={"share_to_feed": True})
    first = p.publish(ctx)
    assert first.state == "processing" and saved["remote_ref"] == "C1"
    assert p.poll(ctx, "C1").state == "processing"
    status["code"] = "FINISHED"
    done = p.poll(ctx, "C1")
    assert done.state == "published" and done.remote_id == "M1" and done.remote_url.endswith("/reel/abc/")
    status["code"] = "PUBLISHED"
    assert p.reconcile(ctx, "C1", None).state == "published"
    status["code"] = "EXPIRED"
    assert p.reconcile(ctx, "C1", None).state == "not_posted"


def test_instagram_resumable_sends_bytes_to_rupload(keys, video):
    from saas.publish.providers.instagram import InstagramProvider

    def handler(req, body):
        if req.url.host == "rupload.facebook.com":
            assert req.headers["authorization"] == "OAuth AT" and req.headers["offset"] == "0"
            assert req.headers["file_size"] == str(video.stat().st_size) and body == video.read_bytes()
            return httpx.Response(200, json={"success": True})
        form = parse_qs(body.decode())
        assert form["upload_type"] == ["resumable"] and "video_url" not in form
        return httpx.Response(200, json={"id": "C2"})

    ctx, saved = ctx_for(video)
    assert InstagramProvider(transport(handler, [])).publish(ctx).state == "processing"
    assert saved["remote_ref"] == "C2"


@pytest.mark.parametrize("code,sub,kind,out", [
    (190, 463, "account", "reconnect_required"),
    (9, 2207042, "quota", "instagram_daily_limit"),
    (4, None, "transient", "rate_limited"),
    (352, 2207026, "content", "rejected"),
    (9004, 2207052, "transient", "retry_fresh"),
    (9007, 2207027, "transient", "not_ready"),
    (25, 2207050, "content", "rejected"),
])
def test_instagram_errors_are_classified(code, sub, kind, out):
    from saas.publish.providers.instagram import classify

    err = classify(httpx.Response(400, json={"error": {"code": code, "error_subcode": sub, "message": "x"}}), sent=False)
    assert (err.kind, err.code) == (kind, out)


# ---- TikTok -----------------------------------------------------------------------------------------------

def test_tiktok_chunk_plan_follows_the_media_transfer_rules():
    from saas.publish.providers.tiktok import chunk_plan

    assert chunk_plan(3_000_000) == (3_000_000, 1)
    assert chunk_plan(64_000_000) == (64_000_000, 1)
    size, count = chunk_plan(105_000_000)
    assert (size, count) == (10_000_000, 10) and 105_000_000 - size * (count - 1) <= 128_000_000


def test_tiktok_creator_info_and_direct_post(keys, video):
    from saas.publish.providers.tiktok import TikTokProvider

    log: list = []
    status = {"s": "PROCESSING_UPLOAD"}

    def handler(req, body):
        path = req.url.path
        if path.endswith("/creator_info/query/"):
            return httpx.Response(200, json={"data": {"creator_nickname": "Nick", "creator_username": "nick",
                                                      "privacy_level_options": ["SELF_ONLY", "PUBLIC_TO_EVERYONE"],
                                                      "comment_disabled": False, "duet_disabled": True,
                                                      "stitch_disabled": True, "max_video_post_duration_sec": 600},
                                             "error": {"code": "ok"}})
        if path.endswith("/post/publish/video/init/"):
            payload = json.loads(body)
            info, src = payload["post_info"], payload["source_info"]
            assert info["privacy_level"] == "SELF_ONLY" and info["disable_comment"] is False
            assert info["disable_duet"] is True and info["brand_organic_toggle"] is True
            assert info["brand_content_toggle"] is False and info["title"] == "Words #shorts"
            assert src == {"source": "FILE_UPLOAD", "video_size": video.stat().st_size,
                           "chunk_size": video.stat().st_size, "total_chunk_count": 1}
            return httpx.Response(200, json={"data": {"publish_id": "P1",
                                                      "upload_url": "https://open-upload.tiktokapis.com/video/?id=1"},
                                             "error": {"code": "ok"}})
        if req.url.host == "open-upload.tiktokapis.com":
            assert saved.get("remote_ref") == "P1"  # saved before any byte
            size = video.stat().st_size
            assert req.headers["content-range"] == f"bytes 0-{size - 1}/{size}" and body == video.read_bytes()
            return httpx.Response(201)
        if path.endswith("/status/fetch/"):
            return httpx.Response(200, json={"data": {"status": status["s"]}, "error": {"code": "ok"}})
        raise AssertionError(path)

    p = TikTokProvider(transport(handler, log))
    info = p.creator_info("AT")
    assert info["nickname"] == "Nick" and info["duet_disabled"] is True
    ctx, saved = ctx_for(video, options={"privacy_level": "SELF_ONLY", "allow_comment": True, "brand_organic": True})
    assert p.publish(ctx).state == "processing"
    assert p.poll(ctx, "P1").state == "processing"
    status["s"] = "PUBLISH_COMPLETE"
    assert p.poll(ctx, "P1").state == "published"
    assert p.reconcile(ctx, None, None).state == "not_posted"


def test_tiktok_inbox_and_pull_from_url(keys, video):
    from saas.publish.providers.tiktok import INBOX_NOTICE, TikTokProvider

    def handler(req, body):
        payload = json.loads(body)
        assert req.url.path.endswith("/post/publish/inbox/video/init/") and "post_info" not in payload
        assert payload["source_info"] == {"source": "PULL_FROM_URL", "video_url": "https://app/files/v"}
        return httpx.Response(200, json={"data": {"publish_id": "P9"}, "error": {"code": "ok"}})

    ctx, saved = ctx_for(video, mode="inbox", source_url="https://app/files/v")
    out = TikTokProvider(transport(handler, [])).publish(ctx)
    assert out.state == "processing" and out.notice == INBOX_NOTICE and saved["remote_ref"] == "P9"


def test_tiktok_errors_come_in_the_body_even_with_200(keys):
    from saas.publish.providers.tiktok import classify

    def err(code, status=200):
        return classify(httpx.Response(status, json={"error": {"code": code, "message": "m"}}), sent=False)

    assert err("spam_risk_too_many_posts").kind == "quota"
    assert err("reached_active_user_cap", 403).kind == "quota"
    assert err("access_token_invalid", 401).kind == "account"
    assert err("unaudited_client_can_only_post_to_private_accounts", 403).kind == "content"
    assert "private TikTok account" in err("unaudited_client_can_only_post_to_private_accounts", 403).message
    assert err("spam_risk_user_banned_from_posting", 403).kind == "content"
    assert err("rate_limit_exceeded", 429).kind == "transient"
    assert err("internal_error", 500).kind == "transient"


def test_tiktok_failed_upload_chunk_before_the_last_is_a_plain_retry(keys, tmp_path):
    from saas.publish.providers import PublishContext, PublishError, UploadFile
    from saas.publish.providers.tiktok import TikTokProvider

    big = tmp_path / "big.mp4"
    with open(big, "wb") as fh:
        fh.truncate(70_000_000)
    calls = {"put": 0}

    def handler(req, body):
        if req.method == "POST":
            return httpx.Response(200, json={"data": {"publish_id": "P2", "upload_url":
                                                      "https://open-upload.tiktokapis.com/video/?id=2"},
                                             "error": {"code": "ok"}})
        calls["put"] += 1
        return httpx.Response(503)

    ctx = PublishContext(access_token="AT", account_id="a", file=UploadFile(path=big, size=70_000_000),
                         caption="c", options={"privacy_level": "SELF_ONLY"})
    with pytest.raises(PublishError) as e:
        TikTokProvider(transport(handler, [])).publish(ctx)
    assert e.value.kind == "transient" and calls["put"] == 1


def test_tiktok_upload_url_must_be_tiktoks(keys, video):
    from saas.publish.providers import PublishError
    from saas.publish.providers.tiktok import TikTokProvider

    def handler(req, body):
        return httpx.Response(200, json={"data": {"publish_id": "P3", "upload_url": "https://evil.example/u"},
                                         "error": {"code": "ok"}})

    ctx, _saved = ctx_for(video, options={"privacy_level": "SELF_ONLY"})
    with pytest.raises(PublishError) as e:
        TikTokProvider(transport(handler, [])).publish(ctx)
    assert e.value.code == "unexpected_upload_url"


def test_tiktok_webhook_signature(client, monkeypatch, saas_db):
    import hashlib
    import hmac
    import time

    from saas.publish.config import publish_settings
    from saas.publish.routes import tiktok_signature_ok

    monkeypatch.setattr(publish_settings, "tiktok_client_secret", "tt-secret")
    raw = json.dumps({"event": "authorization.removed", "user_openid": "nobody", "content": "{\"reason\": 1}"}).encode()
    t = str(int(time.time()))
    s = hmac.new(b"tt-secret", t.encode() + b"." + raw, hashlib.sha256).hexdigest()
    assert tiktok_signature_ok(raw, f"t={t},s={s}")
    assert not tiktok_signature_ok(raw + b" ", f"t={t},s={s}")
    assert not tiktok_signature_ok(raw, f"t={int(t) - 7200},s={s}")
    r = client.post("/webhooks/tiktok", content=raw, headers={"TikTok-Signature": f"t={t},s={s}",
                                                              "Content-Type": "application/json"})
    assert r.status_code == 200 and r.json() == {"ok": True, "forgotten": 0}
    assert client.post("/webhooks/tiktok", content=raw, headers={"TikTok-Signature": "t=1,s=00"}).status_code == 400
