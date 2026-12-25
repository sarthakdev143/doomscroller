"""Instagram Reels through the Instagram API with Instagram Login (graph.instagram.com), httpx only.

Not yet run against the live API (no Meta app exists yet); request shapes are covered offline by
tests/saas/test_publish_providers.py.

* Needs a Professional (Business or Creator) Instagram account. No Facebook Page is required with Instagram Login.
* Scopes: `instagram_business_basic` (who the account is) and `instagram_business_content_publish` (post).
* OAuth: authorize on instagram.com, exchange the code for a short-lived token (1 hour), swap that for a long-lived
  one (60 days), refresh it before it ends (`ig_refresh_token`, once it is at least 24 hours old). There is no
  separate refresh token. Tokens ride the Authorization header on Graph calls; the two token endpoints take them
  in the query string, which is why the httpx logger stays quiet (providers/_http.py).
* Posting is a two-step container: create a REELS container, let Meta take the video, poll the container until
  FINISHED (Meta suggests once a minute), then `media_publish`. The container id is saved before anything goes out.
  A container publishes once at most, so asking it (`status_code` PUBLISHED / FINISHED / ERROR / EXPIRED) settles a
  dropped `media_publish` call without any risk of a second post.
* How Meta gets the file (SAAS_PUBLISH_INSTAGRAM_UPLOAD):
    url        (default, the documented path for Instagram Login) `video_url` = a signed /files/ link to the clip,
               valid 3 hours. The studio is online when it creates the container, and must stay reachable (and not
               bot-challenged by Cloudflare) until the container is FINISHED.
    resumable  bytes to rupload.facebook.com. Meta documents this only for Facebook Login for Business apps, so
               it is off until a tester account proves it works with an Instagram Login token.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlencode

import httpx

from ..config import publish_settings
from ._http import Http, body, file_slice, network_error
from .base import Account, PublishContext, PublishError, Reconciled, StepResult, TokenSet

AUTH_URL = "https://www.instagram.com/oauth/authorize"
TOKEN_URL = "https://api.instagram.com/oauth/access_token"
GRAPH = "https://graph.instagram.com"
RUPLOAD = "https://rupload.facebook.com/ig-api-upload"
SCOPES = ["instagram_business_basic", "instagram_business_content_publish"]
PROFESSIONAL = ("BUSINESS", "MEDIA_CREATOR", "CREATOR")

_RATE_CODES = {4, 17, 32, 341, 613}
_ACCOUNT_CODES = {10, 102, 190, 200, 3}
# Subcodes (developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/error-codes):
_FRESH = {2207053, 2207032, 2207052, 2207003, 2207020}  # the upload/fetch failed or expired: a new container is safe
_NOT_READY = {2207027}  # "the media is not ready for publishing": poll again
_TEMPORARY = {2207008}  # temporary publish failure: retry in a minute or two
_USER_ACTION = {2207050: "This Instagram account is restricted. Open Instagram to see why, then try again.",
                2207051: "Instagram flagged this post as possible spam.",
                2207026: "Instagram doesn't support this video's format."}


def _v() -> str:
    return publish_settings.instagram_api_version.strip("/") or "v27.0"


def _err(resp: httpx.Response) -> dict:
    e = body(resp).get("error")
    return e if isinstance(e, dict) else {}


def classify(resp: httpx.Response, *, sent: bool) -> PublishError:
    e = _err(resp)
    code = e.get("code")
    sub = e.get("error_subcode")
    msg = str(e.get("error_user_msg") or e.get("message") or "")[:200]
    detail = f"code={code} sub={sub}"
    if sub in _USER_ACTION:
        return PublishError("rejected", _USER_ACTION[sub], kind="content", detail=detail)
    if sub in _FRESH:
        return PublishError("retry_fresh", "Instagram couldn't take the video this time. We'll send it again.",
                            kind="transient", retry_after=60, detail=detail)
    if sub in _NOT_READY:
        return PublishError("not_ready", "Instagram is still processing the Reel.", kind="transient", retry_after=60,
                            detail=detail)
    if sub in _TEMPORARY:
        return PublishError("instagram_busy", "Instagram couldn't publish it just now. We'll try again shortly.",
                            kind="transient", retry_after=90, detail=detail)
    if code == 368:
        return PublishError("rejected", "Instagram has temporarily blocked posting from this account for a policy "
                            "reason. Open Instagram to see why.", kind="content", detail=detail)
    if sub == 2207042 or (code == 9 and sub in (2207042, None)):
        return PublishError("instagram_daily_limit", "This account reached Instagram's limit on posts from apps for "
                            "the last 24 hours. We'll try again later.", kind="quota", retry_after=3 * 3600,
                            detail=detail)
    if code in _RATE_CODES or resp.status_code == 429:
        return PublishError("rate_limited", "Instagram asked us to slow down. We'll try again shortly.",
                            kind="transient", retry_after=15 * 60, detail=detail)
    if code in _ACCOUNT_CODES or resp.status_code == 401:
        return PublishError("reconnect_required", "Instagram no longer accepts this connection. Connect your account "
                            "again.", kind="account", detail=detail)
    if resp.status_code >= 500 or code in (1, 2):
        if sent:
            return PublishError("outcome_unknown", "Instagram didn't confirm the post.", kind="unknown", detail=detail)
        return PublishError("instagram_unavailable", "Instagram had a problem on its side. We'll try again shortly.",
                            kind="transient", detail=detail)
    return PublishError("rejected", f"Instagram refused this Reel{': ' + msg if msg else '.'}", kind="content",
                        detail=detail)


class InstagramProvider:
    platform = "instagram"
    label = "Instagram Reels"
    quota_platform = None

    def __init__(self, transport: Optional[httpx.BaseTransport] = None):
        self.http = Http(transport)

    def configured(self) -> bool:
        return bool(publish_settings.instagram_app_id and publish_settings.instagram_app_secret)

    def scopes(self) -> list[str]:
        return list(SCOPES)

    def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        params = {"client_id": publish_settings.instagram_app_id, "redirect_uri": redirect_uri,
                  "response_type": "code", "scope": ",".join(SCOPES), "state": state}
        return f"{AUTH_URL}?{urlencode(params)}"

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        code = code.split("#", 1)[0]  # Instagram appends "#_" to the code in the redirect
        try:
            with self.http.client(20) as c:
                r = c.post(TOKEN_URL, data={"client_id": publish_settings.instagram_app_id,
                                            "client_secret": publish_settings.instagram_app_secret,
                                            "grant_type": "authorization_code", "redirect_uri": redirect_uri,
                                            "code": code})
                if r.status_code != 200:
                    raise PublishError("oauth_exchange", "Instagram refused the connection. Try again.",
                                       kind="account", detail=str(_err(r).get("code") or r.status_code))
                data = body(r)
                if isinstance(data.get("data"), list) and data["data"]:
                    data = data["data"][0]
                short = data.get("access_token")
                if not short:
                    raise PublishError("oauth_exchange", "Instagram didn't return a token.", kind="account")
                granted = data.get("permissions")  # B-S10: None (absent) is NOT the same as granted-all
                if isinstance(granted, str):
                    granted = [p.strip() for p in granted.split(",") if p.strip()]
                r2 = c.get(f"{GRAPH}/access_token", params={"grant_type": "ig_exchange_token",
                                                            "client_secret": publish_settings.instagram_app_secret,
                                                            "access_token": short})
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=False, platform="Instagram")
        if r2.status_code != 200 or not body(r2).get("access_token"):
            raise PublishError("oauth_exchange", "Instagram didn't give us lasting access. Try connecting again.",
                               kind="account", detail=str(_err(r2).get("code") or r2.status_code))
        long = body(r2)
        expires = datetime.now(timezone.utc) + timedelta(seconds=int(long.get("expires_in") or 60 * 86400))
        # B-S10 (2026-12-25 audit): when Meta returns no `permissions` field we cannot prove the
        # publish scope was granted — fail as scope_missing instead of asserting every scope.
        if granted is None or "instagram_business_content_publish" not in (granted or []):
            raise PublishError("scope_missing", "Allow posting when Instagram asks, then try again.", kind="account")
        return TokenSet(access_token=str(long["access_token"]), expires_at=expires, refresh_expires_at=expires,
                        scopes=list(granted or []), account_hint=str(data.get("user_id") or "") or None)

    def needs_refresh(self, tokens: TokenSet, now: datetime) -> bool:
        # Long-lived tokens last 60 days; renew in the last 10 (a token must be 24 hours old to refresh).
        return tokens.expires_at is not None and tokens.expires_at <= now + timedelta(days=10)

    def refresh(self, tokens: TokenSet) -> TokenSet:
        now = datetime.now(timezone.utc)
        if tokens.expires_at is not None and tokens.expires_at <= now:
            raise PublishError("reconnect_required", "Your Instagram connection expired. Connect it again.",
                               kind="account")
        try:
            with self.http.client(20) as c:
                r = c.get(f"{GRAPH}/refresh_access_token", params={"grant_type": "ig_refresh_token",
                                                                   "access_token": tokens.access_token})
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=False, platform="Instagram")
        if r.status_code != 200 or not body(r).get("access_token"):
            err = classify(r, sent=False)
            if err.kind == "account":
                raise err
            raise PublishError("refresh_failed", "Couldn't renew the Instagram connection yet.", kind="transient",
                               detail=err.detail)
        data = body(r)
        expires = now + timedelta(seconds=int(data.get("expires_in") or 60 * 86400))
        return TokenSet(access_token=str(data["access_token"]), expires_at=expires, refresh_expires_at=expires,
                        scopes=tokens.scopes, account_hint=tokens.account_hint)

    def _auth(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def account(self, access_token: str, hint: Optional[str] = None) -> Account:
        try:
            with self.http.client(20) as c:
                r = c.get(f"{GRAPH}/{_v()}/me",
                          params={"fields": "user_id,username,name,account_type,profile_picture_url"},
                          headers=self._auth(access_token))
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=False, platform="Instagram")
        if r.status_code != 200:
            raise classify(r, sent=False)
        me = body(r)
        account_id = str(me.get("user_id") or me.get("id") or "")
        if not account_id:
            raise PublishError("oauth_exchange", "Instagram didn't say which account this is.", kind="account")
        kind = str(me.get("account_type") or "").upper()
        if kind and kind not in PROFESSIONAL:
            raise PublishError("not_professional", "Posting from apps needs an Instagram professional account "
                               "(Creator or Business). Switch it in Instagram's settings, then connect again.",
                               kind="account")
        return Account(account_id=account_id, name=str(me.get("name") or me.get("username") or "")[:200],
                       handle=str(me.get("username") or "")[:200], avatar_url=me.get("profile_picture_url"),
                       meta={"account_type": kind, "app_user_id": str(me.get("id") or ""),
                             "token_user_id": str(hint or "")})

    def revoke(self, tokens: TokenSet) -> bool:
        # Instagram Login has no token-revoke call: we delete the token here, and the person can remove the app
        # under Settings > Apps and websites in Instagram. Meta then calls our deauthorize webhook.
        return False

    def creator_info(self, access_token: str) -> dict:
        return {}

    def publish_units(self) -> int:
        return 0

    def publish(self, ctx: PublishContext) -> StepResult:
        if ctx.file is None:
            raise PublishError("file_missing", "The clip's file is gone.", kind="content")
        opts = ctx.options or {}
        data = {"media_type": "REELS", "caption": ctx.caption[:2200]}
        if ctx.source_url:
            data.update(video_url=ctx.source_url,
                        share_to_feed="true" if opts.get("share_to_feed", True) else "false")
        else:
            data["upload_type"] = "resumable"  # share_to_feed isn't accepted with resumable containers
        try:
            with self.http.client(30) as c:
                r = c.post(f"{GRAPH}/{_v()}/{ctx.account_id}/media", headers=self._auth(ctx.access_token), data=data)
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=False, platform="Instagram")
        container = str(body(r).get("id") or "")
        if r.status_code != 200 or not container:
            raise classify(r, sent=False)
        ctx.save(remote_ref=container)
        if ctx.source_url:
            return StepResult(state="processing", notice="Instagram is fetching and processing the Reel.",
                              poll_after_s=30)
        try:
            with self.http.client(publish_settings.http_timeout_s * 10) as c:
                up = c.post(f"{RUPLOAD}/{_v()}/{container}", content=file_slice(ctx.file.path, 0, ctx.file.size),
                            headers={"Authorization": f"OAuth {ctx.access_token}", "offset": "0",
                                     "file_size": str(ctx.file.size), "Content-Length": str(ctx.file.size),
                                     "Content-Type": "application/octet-stream"})
        except httpx.HTTPError as exc:
            # The container isn't public, so a failed upload is just retried (into a fresh container).
            raise network_error(exc, sent=False, platform="Instagram")
        if up.status_code != 200 or body(up).get("success") is False:
            raise classify(up, sent=False)
        return StepResult(state="processing", notice="Instagram is processing the Reel.", poll_after_s=30)

    def _container(self, ctx: PublishContext, container: str) -> dict:
        try:
            with self.http.client(20) as c:
                r = c.get(f"{GRAPH}/{_v()}/{container}", params={"fields": "status_code,status"},
                          headers=self._auth(ctx.access_token))
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=False, platform="Instagram")
        if r.status_code != 200:
            raise classify(r, sent=False)
        return body(r)

    def _publish_container(self, ctx: PublishContext, container: str) -> StepResult:
        try:
            with self.http.client(60) as c:
                r = c.post(f"{GRAPH}/{_v()}/{ctx.account_id}/media_publish", data={"creation_id": container},
                           headers=self._auth(ctx.access_token))
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=True, platform="Instagram")
        media = str(body(r).get("id") or "")
        if r.status_code != 200 or not media:
            raise classify(r, sent=True)
        return StepResult(state="published", remote_id=media, remote_url=self._permalink(ctx, media))

    def _permalink(self, ctx: PublishContext, media: str) -> Optional[str]:
        try:
            with self.http.client(20) as c:
                r = c.get(f"{GRAPH}/{_v()}/{media}", params={"fields": "permalink"},
                          headers=self._auth(ctx.access_token))
            link = body(r).get("permalink") if r.status_code == 200 else None
            return str(link) if isinstance(link, str) and link.startswith("https://") else None
        except httpx.HTTPError:
            return None

    def poll(self, ctx: PublishContext, remote_ref: str) -> StepResult:
        info = self._container(ctx, remote_ref)
        code = str(info.get("status_code") or "").upper()
        if code == "FINISHED":
            return self._publish_container(ctx, remote_ref)
        if code == "PUBLISHED":
            return StepResult(state="published", notice="Posted to Instagram.")
        if code == "EXPIRED":
            raise PublishError("retry_fresh", "Instagram let the upload expire. We'll send it again.",
                               kind="transient", detail=code)
        if code == "ERROR":
            raise PublishError("rejected", "Instagram couldn't process this video"
                               + (f": {str(info.get('status'))[:160]}" if info.get("status") else "."), kind="content",
                               detail=code)
        return StepResult(state="processing", notice="Instagram is processing the Reel.", poll_after_s=60)

    def reconcile(self, ctx: PublishContext, remote_ref: Optional[str], upload_session: Optional[str]) -> Reconciled:
        if not remote_ref:
            return Reconciled("not_posted", message="No container was made.")
        try:
            info = self._container(ctx, remote_ref)
        except PublishError as exc:
            return Reconciled("unknown", message=exc.message)
        code = str(info.get("status_code") or "").upper()
        if code == "PUBLISHED":
            return Reconciled("published", result=StepResult(state="published", notice="Posted to Instagram."))
        if code in ("FINISHED", "IN_PROGRESS"):
            return Reconciled("processing", result=StepResult(state="processing", poll_after_s=5))
        if code in ("ERROR", "EXPIRED"):
            return Reconciled("not_posted", message="Instagram dropped that upload, so nothing was posted.")
        return Reconciled("unknown", message="Instagram didn't say what happened to the upload.")
