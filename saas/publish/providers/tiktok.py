"""TikTok through the Content Posting API (Direct Post, or Upload to the creator's inbox), httpx only.

Not yet run against the live API (no TikTok app exists yet); request shapes are covered offline by
tests/saas/test_publish_providers.py.

* Scopes: `user.info.basic` (who the account is), `video.publish` (Direct Post) and `video.upload` (send to the
  creator's TikTok inbox, where they finish posting in the app).
* Direct Post must follow TikTok's content-sharing guidelines, which the audit checks in our UI: the creator's
  nickname from `creator_info`, a privacy choice from *their* options with no default, comment/duet/stitch off
  unless the person turns them on (and greyed out where the creator has them off), the commercial-content
  disclosure, and the music-usage consent line. The service layer enforces the same rules server-side.
* Until the app passes TikTok's audit every Direct Post is private (`SELF_ONLY`); SAAS_PUBLISH_TIKTOK_AUDITED says
  whether it has.
* FILE_UPLOAD by default (no URL-prefix verification needed): one chunk up to 64 MB, otherwise 10,000,000-byte chunks
  with the remainder in the last one (TikTok: 5 MB to 64 MB per chunk, the last up to 128 MB, at most 1000).
  SAAS_PUBLISH_TIKTOK_SOURCE=url switches to PULL_FROM_URL from a signed /files/ link, which TikTok's guidelines
  prefer for server-side files but which needs the app origin's URL prefix verified in TikTok's portal.
* The `publish_id` is saved before any byte goes. A chunk that fails before the last one leaves nothing on TikTok
  (it publishes only a complete upload), so it is a plain retry; a dropped last chunk is "unknown" and the status
  endpoint settles it.
* Some refusals (spam_risk_*, reached_active_user_cap) come back as HTTP 200 with an error code, so every response
  is judged by `error.code`, never by the status alone.
* Free-tier clips carry our watermark, which TikTok's guidelines forbid on shared content, so the service refuses
  them for TikTok (saas.publish.service).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlencode

import httpx

from ..config import publish_settings
from ._http import Http, body, file_slice, network_error, pinned
from .base import Account, PublishContext, PublishError, Reconciled, StepResult, TokenSet

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com/v2"
SCOPES = ["user.info.basic", "video.publish", "video.upload"]
PRIVACY_LEVELS = ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY")
SINGLE_CHUNK_MAX = 64_000_000
CHUNK = 10_000_000

_ACCOUNT = {"access_token_invalid", "scope_not_authorized", "scope_permission_missed", "invalid_token",
            "token_not_authorized_for_specified_open_id", "auth_removed"}
_TRANSIENT = {"rate_limit_exceeded", "internal_error", "server_error"}
_QUOTA = {"spam_risk_too_many_posts", "reached_active_user_cap", "spam_risk_too_many_pending_share"}
_MESSAGES = {
    "unaudited_client_can_only_post_to_private_accounts":
        "Until TikTok finishes reviewing our app, posts can only go to a private TikTok account.",
    "privacy_level_option_mismatch": "That privacy choice isn't available for this account any more. Pick another.",
    "spam_risk_user_banned_from_posting": "TikTok isn't letting this account post right now.",
    "spam_risk_too_many_posts": "This account reached TikTok's daily limit for posts from apps. We'll try later.",
    "reached_active_user_cap": "TikTok's daily limit for our app is reached. We'll try again later.",
    "spam_risk_too_many_pending_share": "Too many uploads are waiting in this account's TikTok inbox. Post or delete "
                                        "some in the TikTok app, then try again.",
}


INBOX_NOTICE = ("Sent to your TikTok inbox. Open the notification in the TikTok app to finish editing and post "
                "it.")


def _error(resp: httpx.Response) -> tuple[str, str]:
    e = body(resp).get("error")
    if isinstance(e, dict):
        return str(e.get("code") or ""), str(e.get("message") or "")[:200]
    return "", ""


def classify(resp: httpx.Response, *, sent: bool) -> PublishError:
    code, msg = _error(resp)
    friendly = _MESSAGES.get(code)
    if code in _ACCOUNT or resp.status_code == 401:
        return PublishError("reconnect_required", "TikTok no longer accepts this connection. Connect your account "
                            "again.", kind="account", detail=code or str(resp.status_code))
    if code in _QUOTA:
        return PublishError(code, friendly or "TikTok's daily limit is reached.", kind="quota", retry_after=3 * 3600)
    if code in _TRANSIENT or resp.status_code == 429:
        return PublishError("rate_limited", "TikTok asked us to slow down. We'll try again shortly.", kind="transient",
                            retry_after=90, detail=code)
    if resp.status_code >= 500:
        if sent:
            return PublishError("outcome_unknown", "TikTok didn't confirm the upload.", kind="unknown", detail=code)
        return PublishError("tiktok_unavailable", "TikTok had a problem on its side. We'll try again shortly.",
                            kind="transient", detail=code or str(resp.status_code))
    return PublishError(code or "rejected", friendly or f"TikTok refused this post{': ' + msg if msg else '.'}",
                        kind="content", detail=code)


def _pull_unknown(detail: str) -> PublishError:
    """With PULL_FROM_URL the init call is itself the irreversible step: TikTok may have started pulling the file
    though we never saw its publish_id. There is nothing to ask TikTok with, so the post stops here for the person
    to check, never a second init."""
    return PublishError("unknown_outcome", "We couldn't confirm whether TikTok took this video. Check your TikTok "
                        "account before trying again, so it isn't posted twice.", kind="content", detail=detail)


def chunk_plan(size: int) -> tuple[int, int]:
    """(chunk_size, total_chunk_count): one chunk up to 64 MB, else 10 MB chunks with the remainder in the last
    (total_chunk_count = floor(video_size / chunk_size), TikTok's media transfer guide)."""
    if size <= SINGLE_CHUNK_MAX:
        return size, 1
    return CHUNK, size // CHUNK


class TikTokProvider:
    platform = "tiktok"
    label = "TikTok"
    quota_platform = None

    def __init__(self, transport: Optional[httpx.BaseTransport] = None):
        self.http = Http(transport)

    def configured(self) -> bool:
        return bool(publish_settings.tiktok_client_key and publish_settings.tiktok_client_secret)

    def scopes(self) -> list[str]:
        return list(SCOPES)

    def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        params = {"client_key": publish_settings.tiktok_client_key, "scope": ",".join(SCOPES),
                  "response_type": "code", "redirect_uri": redirect_uri, "state": state}
        return f"{AUTH_URL}?{urlencode(params)}"

    def _tokens(self, data: dict, previous: Optional[TokenSet] = None) -> TokenSet:
        if not data.get("access_token"):
            raise PublishError("oauth_exchange", "TikTok didn't return a token.", kind="account",
                               detail=str(data.get("error") or ""))
        now = datetime.now(timezone.utc)
        scopes = [s.strip() for s in str(data.get("scope") or "").split(",") if s.strip()]
        return TokenSet(access_token=str(data["access_token"]),
                        refresh_token=str(data.get("refresh_token") or (previous.refresh_token if previous else "")) or None,
                        expires_at=now + timedelta(seconds=int(data.get("expires_in") or 86400)),
                        refresh_expires_at=now + timedelta(seconds=int(data.get("refresh_expires_in") or 365 * 86400)),
                        scopes=scopes or (previous.scopes if previous else []),
                        account_hint=str(data.get("open_id") or (previous.account_hint if previous else "")) or None)

    def _token_call(self, data: dict) -> dict:
        try:
            with self.http.client(20) as c:
                r = c.post(f"{API}/oauth/token/", data=data,
                           headers={"Content-Type": "application/x-www-form-urlencoded"})
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=False, platform="TikTok")
        out = body(r)
        if r.status_code != 200 or out.get("error"):
            if out.get("error") in ("invalid_grant", "invalid_request", "access_denied") or r.status_code in (400, 401):
                raise PublishError("reconnect_required", "TikTok ended this connection. Connect your account again.",
                                   kind="account", detail=str(out.get("error") or r.status_code))
            raise PublishError("tiktok_unavailable", "Couldn't reach TikTok's sign-in. Try again shortly.",
                               kind="transient", detail=str(r.status_code))
        return out

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        tokens = self._tokens(self._token_call({
            "client_key": publish_settings.tiktok_client_key, "client_secret": publish_settings.tiktok_client_secret,
            "code": code, "grant_type": "authorization_code", "redirect_uri": redirect_uri}))
        if not ({"video.publish", "video.upload"} & set(tokens.scopes)):
            raise PublishError("scope_missing", "Allow posting when TikTok asks, then try again.", kind="account")
        return tokens

    def needs_refresh(self, tokens: TokenSet, now: datetime) -> bool:
        return tokens.expires_at is None or tokens.expires_at <= now + timedelta(minutes=10)

    def refresh(self, tokens: TokenSet) -> TokenSet:
        if not tokens.refresh_token:
            raise PublishError("reconnect_required", "Connect your TikTok account again.", kind="account")
        return self._tokens(self._token_call({
            "client_key": publish_settings.tiktok_client_key, "client_secret": publish_settings.tiktok_client_secret,
            "grant_type": "refresh_token", "refresh_token": tokens.refresh_token}), previous=tokens)

    def _post(self, path: str, token: str, payload: dict, *, timeout: float = 30) -> httpx.Response:
        with self.http.client(timeout) as c:
            return c.post(f"{API}{path}", content=json.dumps(payload).encode("utf-8"),
                          headers={"Authorization": f"Bearer {token}",
                                   "Content-Type": "application/json; charset=UTF-8"})

    def account(self, access_token: str, hint: Optional[str] = None) -> Account:
        try:
            with self.http.client(20) as c:
                r = c.get(f"{API}/user/info/", params={"fields": "open_id,union_id,avatar_url,display_name"},
                          headers={"Authorization": f"Bearer {access_token}"})
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=False, platform="TikTok")
        code, _msg = _error(r)
        if r.status_code != 200 or (code and code != "ok"):
            raise classify(r, sent=False)
        user = (body(r).get("data") or {}).get("user") or {}
        open_id = str(user.get("open_id") or "")  # never the hint: the mismatch check would compare it with itself
        if not open_id:
            raise PublishError("oauth_exchange", "TikTok didn't say which account this is.", kind="account")
        return Account(account_id=open_id, name=str(user.get("display_name") or "")[:200], handle="",
                       avatar_url=user.get("avatar_url"))

    def revoke(self, tokens: TokenSet) -> bool:
        try:
            with self.http.client(15) as c:
                r = c.post(f"{API}/oauth/revoke/", data={"client_key": publish_settings.tiktok_client_key,
                                                         "client_secret": publish_settings.tiktok_client_secret,
                                                         "token": tokens.access_token},
                           headers={"Content-Type": "application/x-www-form-urlencoded"})
        except httpx.HTTPError:
            return False
        return r.status_code == 200

    def creator_info(self, access_token: str) -> dict:
        try:
            r = self._post("/post/publish/creator_info/query/", access_token, {}, timeout=20)
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=False, platform="TikTok")
        code, _msg = _error(r)
        if r.status_code != 200 or (code and code != "ok"):
            raise classify(r, sent=False)
        d = body(r).get("data") or {}
        options = [o for o in (d.get("privacy_level_options") or []) if o in PRIVACY_LEVELS]
        return {"nickname": str(d.get("creator_nickname") or "")[:200],
                "username": str(d.get("creator_username") or "")[:200],
                "avatar_url": d.get("creator_avatar_url"),
                "privacy_level_options": options,
                "comment_disabled": bool(d.get("comment_disabled")),
                "duet_disabled": bool(d.get("duet_disabled")),
                "stitch_disabled": bool(d.get("stitch_disabled")),
                "max_video_post_duration_sec": int(d.get("max_video_post_duration_sec") or 0)}

    def publish_units(self) -> int:
        return 0

    def _post_info(self, ctx: PublishContext) -> dict:
        o = ctx.options or {}
        info = {"title": ctx.caption[:2200], "privacy_level": o.get("privacy_level"),
                "disable_comment": not bool(o.get("allow_comment")), "disable_duet": not bool(o.get("allow_duet")),
                "disable_stitch": not bool(o.get("allow_stitch")), "video_cover_timestamp_ms": 1000,
                "brand_content_toggle": bool(o.get("brand_content")),
                "brand_organic_toggle": bool(o.get("brand_organic")), "is_aigc": bool(o.get("is_aigc"))}
        return info

    def publish(self, ctx: PublishContext) -> StepResult:
        if ctx.file is None:
            raise PublishError("file_missing", "The clip's file is gone.", kind="content")
        chunk, count = chunk_plan(ctx.file.size)
        pull = bool(ctx.source_url)
        if pull:
            source = {"source": "PULL_FROM_URL", "video_url": ctx.source_url}
        else:
            source = {"source": "FILE_UPLOAD", "video_size": ctx.file.size, "chunk_size": chunk,
                      "total_chunk_count": count}
        if ctx.mode == "inbox":
            path, payload = "/post/publish/inbox/video/init/", {"source_info": source}
        else:
            path, payload = "/post/publish/video/init/", {"post_info": self._post_info(ctx), "source_info": source}
        try:
            r = self._post(path, ctx.access_token, payload)
        except httpx.HTTPError as exc:
            if pull:
                raise _pull_unknown(type(exc).__name__)
            raise network_error(exc, sent=False, platform="TikTok")
        code, _msg = _error(r)
        data = body(r).get("data") or {}
        if pull and r.status_code >= 500:
            raise _pull_unknown(str(r.status_code))
        if r.status_code != 200 or (code and code != "ok") or not data.get("publish_id"):
            raise classify(r, sent=False)
        publish_id = str(data["publish_id"])
        ctx.save(remote_ref=publish_id)
        if not pull:
            self._upload(ctx, pinned(str(data.get("upload_url") or ""), ("tiktokapis.com",), "upload address"),
                         chunk, count)
        notice = (INBOX_NOTICE if ctx.mode == "inbox"
                  else "TikTok is processing the video. It can take a few minutes to appear on your profile.")
        return StepResult(state="processing", notice=notice, poll_after_s=10)

    def _upload(self, ctx: PublishContext, upload_url: str, chunk: int, count: int) -> None:
        size = ctx.file.size
        with self.http.client(publish_settings.http_timeout_s * 10) as c:
            for i in range(count):
                last = i == count - 1
                start = i * chunk
                end = size - 1 if last else start + chunk - 1
                length = end - start + 1
                try:
                    up = c.put(upload_url, content=file_slice(ctx.file.path, start, length),
                               headers={"Content-Type": "video/mp4", "Content-Length": str(length),
                                        "Content-Range": f"bytes {start}-{end}/{size}"})
                except httpx.HTTPError as exc:
                    raise network_error(exc, sent=last, platform="TikTok")
                if up.status_code in (200, 201, 206):
                    continue
                if up.status_code >= 500 and last:
                    raise PublishError("outcome_unknown", "TikTok didn't confirm the upload.", kind="unknown",
                                       detail=str(up.status_code))
                if up.status_code >= 500 or up.status_code in (403, 404, 416):
                    # Expired upload address, no upload task, or out of step: nothing was published; start over.
                    raise PublishError("upload_interrupted", "The upload to TikTok was interrupted. We'll try again.",
                                       kind="transient", detail=str(up.status_code))
                raise PublishError("rejected", f"TikTok refused the file (HTTP {up.status_code}).", kind="content",
                                   detail=str(up.status_code))

    def _status(self, ctx: PublishContext, publish_id: str) -> dict:
        try:
            r = self._post("/post/publish/status/fetch/", ctx.access_token, {"publish_id": publish_id}, timeout=20)
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=False, platform="TikTok")
        code, _msg = _error(r)
        if r.status_code != 200 or (code and code != "ok"):
            raise classify(r, sent=False)
        return body(r).get("data") or {}

    def _result(self, ctx: PublishContext, data: dict) -> StepResult:
        status = str(data.get("status") or "").upper()
        if status == "PUBLISH_COMPLETE":
            ids = data.get("publicaly_available_post_id") or data.get("publicly_available_post_id") or []
            post_id = str(ids[0]) if ids else None
            handle = (ctx.account_handle or "").lstrip("@")
            url = f"https://www.tiktok.com/@{handle}/video/{post_id}" if post_id and handle else None
            notice = None
            if not publish_settings.tiktok_audited:
                notice = "Posted as private (only you can see it) until TikTok finishes reviewing our app."
            return StepResult(state="published", remote_id=post_id, remote_url=url, notice=notice)
        if status == "SEND_TO_USER_INBOX":
            return StepResult(state="published", notice=INBOX_NOTICE)
        if status == "FAILED":
            reason = str(data.get("fail_reason") or "unknown")[:80]
            if reason in ("internal", "video_pull_failed"):  # TikTok: retryable
                raise PublishError("retry_fresh", f"TikTok couldn't take the video ({reason}). We'll send it "
                                   "again.", kind="transient", detail=reason)
            if reason == "auth_removed":
                raise PublishError("reconnect_required", "TikTok access was removed. Connect your account again.",
                                   kind="account", detail=reason)
            raise PublishError("rejected", f"TikTok couldn't post this video ({reason}).", kind="content",
                               detail=reason)
        return StepResult(state="processing", notice="TikTok is processing the video.", poll_after_s=15)

    def poll(self, ctx: PublishContext, remote_ref: str) -> StepResult:
        return self._result(ctx, self._status(ctx, remote_ref))

    def reconcile(self, ctx: PublishContext, remote_ref: Optional[str], upload_session: Optional[str]) -> Reconciled:
        if not remote_ref:
            return Reconciled("not_posted", message="The upload never started.")
        try:
            result = self._result(ctx, self._status(ctx, remote_ref))
        except PublishError as exc:
            if exc.code == "retry_fresh":
                return Reconciled("not_posted", message=exc.message)
            if exc.kind == "content":
                return Reconciled("failed", message=exc.message)
            return Reconciled("unknown", message=exc.message)
        return Reconciled(result.state, result=result)
