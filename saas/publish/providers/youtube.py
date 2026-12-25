"""YouTube Shorts through the YouTube Data API v3 (videos.insert, resumable upload), httpx only.

Not yet run against the live API (no OAuth client exists yet); every request shape here is covered offline by
tests/saas/test_publish_providers.py against httpx.MockTransport.

* OAuth: Google's web-server flow with PKCE, `access_type=offline` and `prompt=consent` so a refresh token always
  comes back, `include_granted_scopes=false` so this grant stays separate from sign-in. Its own OAuth client
  (SAAS_PUBLISH_YOUTUBE_CLIENT_ID): the sign-in client never asks for a sensitive scope.
* Scopes: `youtube.upload` (post) and `youtube.readonly` (show which channel is connected, and check before each
  post that the token still belongs to that channel). Google's consent screen lets a person untick a box, so the
  granted `scope` is checked: no upload scope, no connection.
* A Short is an ordinary upload: vertical and at most 3 minutes. YouTube decides the shelf.
* Scheduling is native: a post for later is uploaded now as private with `status.publishAt`, so it goes live on
  time even while the studio is offline.
* The resumable session URL is saved (sealed) before the bytes go. After a dropped connection, `reconcile` asks
  that session what it holds (`Content-Range: bytes */<size>`): 200/201 means the video exists, 308 means the
  upload never finished (nothing was published), anything else is unknown and is never re-uploaded blindly.
* Privacy, made-for-kids, altered/synthetic content and paid product placement are always sent explicitly: since
  November 2026 a missing `privacyStatus` means public and a missing `hasPaidProductPlacement` is no longer read as
  false (developers.google.com/youtube/data/revision_history). The old rule that kept uploads from unverified
  projects private was reversed on 2 November 2026.
* Quota: videos.insert has its own bucket, 100 calls a day per project (saas.publish.quota counts them).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, time, timedelta, timezone
from typing import Optional
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx

from app.clipper import languages

from ..config import publish_settings
from ._http import Http, body, file_slice, network_error, pinned
from .base import Account, PublishContext, PublishError, Reconciled, StepResult, TokenSet

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
READ_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
SCOPES = [UPLOAD_SCOPE, READ_SCOPE]
PRIVACY = ("public", "unlisted", "private")
UPLOAD_HOSTS = ("www.googleapis.com",)  # where resumable sessions live; never any *.googleapis.com (e.g. storage)
PACIFIC = ZoneInfo("America/Los_Angeles")

_ANGLE = re.compile(r"[<>]")
_CONTENT_REASONS = {"invalidtitle", "invaliddescription", "invalidtags", "invalidcategoryid", "invalidvideometadata",
                    "mediabodyrequired", "invalidpublishat", "invalidrecordingdetails", "invalidfilename",
                    "defaultlanguagenotset", "invalidvideogamerating", "forbiddenprivacysetting",
                    "forbiddenlicensesetting"}
_QUOTA_REASONS = {"quotaexceeded", "dailylimitexceeded"}
_RATE_REASONS = {"ratelimitexceeded", "userratelimitexceeded", "servinglimitexceeded", "backenderror"}
_ACCOUNT_REASONS = {"autherror", "authorizationrequired", "insufficientpermissions",
                    "youtubesignuprequired", "channelclosed", "channelsuspended", "accountdelegationforbidden",
                    "authenticatedusernotchannel", "authenticateduseraccountsuspended",
                    "authenticateduseraccountclosed"}


def next_quota_reset(now: datetime) -> datetime:
    """YouTube's daily quota resets at midnight Pacific time."""
    local = now.astimezone(PACIFIC)
    midnight = datetime.combine(local.date() + timedelta(days=1), time(0, 5), tzinfo=PACIFIC)
    return midnight.astimezone(timezone.utc)


def quota_day(now: datetime) -> str:
    return now.astimezone(PACIFIC).date().isoformat()


def _resume_offset(range_header: Optional[str]) -> Optional[int]:
    """B-S11: parse YouTube's `Range: bytes=0-<n>` (n = last byte held) into the next offset to send."""
    if not range_header:
        return None
    try:
        last = int(str(range_header).rsplit("=", 1)[-1].rsplit("-", 1)[-1].strip())
    except (TypeError, ValueError):
        return None
    return last + 1 if last >= 0 else None


def clean_title(text: str) -> str:
    t = _ANGLE.sub("", " ".join((text or "").split())).strip()
    return (t[:99].rstrip() + "…") if len(t) > 100 else t or "New Short"


def clean_description(text: str) -> str:
    """YouTube counts the description in bytes (5000). The service refuses longer text, so this only guards."""
    t = _ANGLE.sub("", text or "").strip()
    raw = t.encode("utf-8")[:5000]
    return raw.decode("utf-8", errors="ignore")


def clean_tags(tags: list[str]) -> list[str]:
    out, seen, used = [], set(), 0
    for raw in tags or []:
        t = _ANGLE.sub("", str(raw)).lstrip("#").strip()
        if not t or t.lower() in seen:
            continue
        cost = len(t) + (2 if " " in t else 0) + (1 if out else 0)
        if used + cost > 480:
            continue
        seen.add(t.lower())
        out.append(t)
        used += cost
    return out[:30]


def _reasons(resp: httpx.Response) -> set[str]:
    err = body(resp).get("error")
    if not isinstance(err, dict):
        return set()
    entries = (err.get("errors") or []) + (err.get("details") or [])
    return {str(e.get("reason", "")).lower() for e in entries if isinstance(e, dict) and e.get("reason")}


def classify(resp: httpx.Response, *, sent: bool, now: Optional[datetime] = None) -> PublishError:
    """An HTTP error from Google as one of the runner's outcomes (the classify_publish_error idea, per tenant).

    Once the bytes are on their way (`sent`), only a named fault in the video is final: anything else (a 5xx, a 429,
    a backendError) does not say whether YouTube kept the file, so it is "unknown" and the session is asked."""
    err = _classify(resp, now=now)
    if sent and err.kind != "content":
        return PublishError("outcome_unknown", "YouTube didn't confirm the upload.", kind="unknown",
                            detail=f"{resp.status_code} {err.code}")
    return err


def _classify(resp: httpx.Response, *, now: Optional[datetime] = None) -> PublishError:
    status = resp.status_code
    reasons = _reasons(resp)
    said = json.dumps(body(resp).get("error", ""))[:300].lower()
    now = now or datetime.now(timezone.utc)
    if reasons & _QUOTA_REASONS:
        wait = (next_quota_reset(now) - now).total_seconds()
        return PublishError("youtube_quota", "This app's daily YouTube upload allowance is used up. It resets at "
                            "midnight Pacific time.", kind="quota", retry_after=wait, detail=",".join(sorted(reasons)))
    if "uploadlimitexceeded" in reasons:
        return PublishError("channel_upload_limit", "Your channel reached YouTube's daily upload limit. We'll try "
                            "again in a few hours.", kind="quota", retry_after=3 * 3600)
    if reasons & _CONTENT_REASONS:
        what = ", ".join(sorted(reasons))
        return PublishError("rejected", f"YouTube refused this video ({what}). Check its details.", kind="content",
                            detail=what)
    if reasons & _RATE_REASONS or status == 429:
        return PublishError("rate_limited", "YouTube asked us to slow down. We'll try again shortly.", kind="transient",
                            retry_after=120)
    if status == 401 or "invalid_grant" in said or reasons & _ACCOUNT_REASONS:
        if "youtubesignuprequired" in reasons:
            return PublishError("no_channel", "This Google account has no YouTube channel yet. Create one, then "
                                "connect again.", kind="account")
        return PublishError("reconnect_required", "YouTube no longer accepts this connection. Connect your channel "
                            "again.", kind="account", detail=",".join(sorted(reasons)) or str(status))
    if status >= 500:
        return PublishError("youtube_unavailable", "YouTube had a problem on its side. We'll try again shortly.",
                            kind="transient", detail=str(status))
    if reasons & _CONTENT_REASONS or status in (400, 413, 415):
        what = ", ".join(sorted(reasons)) or f"HTTP {status}"
        return PublishError("rejected", f"YouTube refused this video ({what}). Check the title and description.",
                            kind="content", detail=what)
    if status == 403:
        return PublishError("reconnect_required", "YouTube refused the request for this channel. Connect it again.",
                            kind="account", detail=",".join(sorted(reasons)) or "403")
    return PublishError("rejected", f"YouTube refused the request (HTTP {status}).", kind="content", detail=str(status))


class YouTubeProvider:
    platform = "youtube"
    label = "YouTube Shorts"
    quota_platform = "youtube"

    def __init__(self, transport: Optional[httpx.BaseTransport] = None):
        self.http = Http(transport)

    # ---- connection ---------------------------------------------------------------------------------------

    def configured(self) -> bool:
        return bool(publish_settings.youtube_client_id and publish_settings.youtube_client_secret)

    def scopes(self) -> list[str]:
        return list(SCOPES)

    def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        params = {
            "client_id": publish_settings.youtube_client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "access_type": "offline",
            "prompt": "consent select_account",
            "include_granted_scopes": "false",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        return f"{AUTH_URL}?{urlencode(params)}"

    def _tokens(self, data: dict, *, previous: Optional[TokenSet] = None) -> TokenSet:
        if not data.get("access_token"):
            raise PublishError("oauth_exchange", "Google didn't return a token.", kind="account")
        expires = datetime.now(timezone.utc) + timedelta(seconds=int(data.get("expires_in") or 3600))
        scopes = str(data.get("scope") or "").split() or (previous.scopes if previous else [])
        return TokenSet(access_token=str(data["access_token"]),
                        refresh_token=str(data.get("refresh_token") or (previous.refresh_token if previous else "")
                                          or "") or None,
                        expires_at=expires, scopes=scopes)

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        try:
            with self.http.client(20) as c:
                r = c.post(TOKEN_URL, data={"code": code, "client_id": publish_settings.youtube_client_id,
                                            "client_secret": publish_settings.youtube_client_secret,
                                            "redirect_uri": redirect_uri, "grant_type": "authorization_code",
                                            "code_verifier": code_verifier},
                           headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=False, platform="Google")
        if r.status_code != 200:
            raise PublishError("oauth_exchange", "Google refused the connection. Try again.", kind="account",
                               detail=str(body(r).get("error", r.status_code)))
        tokens = self._tokens(body(r))
        if UPLOAD_SCOPE not in tokens.scopes:
            raise PublishError("scope_missing", "Tick the box that lets us upload videos to your channel, then "
                               "try again.", kind="account")
        if not tokens.refresh_token:
            raise PublishError("oauth_exchange", "Google didn't give us lasting access. Try connecting again.",
                               kind="account")
        return tokens

    def needs_refresh(self, tokens: TokenSet, now: datetime) -> bool:
        return tokens.expires_at is None or tokens.expires_at <= now + timedelta(minutes=5)

    def refresh(self, tokens: TokenSet) -> TokenSet:
        if not tokens.refresh_token:
            raise PublishError("reconnect_required", "Connect your YouTube channel again.", kind="account")
        try:
            with self.http.client(20) as c:
                r = c.post(TOKEN_URL, data={"client_id": publish_settings.youtube_client_id,
                                            "client_secret": publish_settings.youtube_client_secret,
                                            "refresh_token": tokens.refresh_token, "grant_type": "refresh_token"},
                           headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=False, platform="Google")
        if r.status_code in (400, 401) and body(r).get("error") in ("invalid_grant", "unauthorized_client",
                                                                    "invalid_client"):
            raise PublishError("reconnect_required", "Google ended this connection (it was revoked or expired). "
                               "Connect your channel again.", kind="account", detail=str(body(r).get("error")))
        if r.status_code != 200:
            raise PublishError("google_unavailable", "Couldn't renew access with Google. We'll try again shortly.",
                               kind="transient", detail=str(r.status_code))
        return self._tokens(body(r), previous=tokens)

    def account(self, access_token: str, hint: Optional[str] = None) -> Account:
        try:
            with self.http.client(20) as c:
                r = c.get(f"{API}/channels", params={"part": "snippet", "mine": "true"},
                          headers={"Authorization": f"Bearer {access_token}"})
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=False, platform="YouTube")
        if r.status_code != 200:
            raise classify(r, sent=False)
        items = body(r).get("items") or []
        if not items or not isinstance(items[0], dict) or not items[0].get("id"):
            raise PublishError("no_channel", "This Google account has no YouTube channel yet. Create one in YouTube, "
                               "then connect again.", kind="account")
        ch = items[0]
        snip = ch.get("snippet") or {}
        thumbs = snip.get("thumbnails") or {}
        avatar = (thumbs.get("default") or thumbs.get("medium") or {}).get("url")
        return Account(account_id=str(ch["id"]), name=str(snip.get("title") or "")[:200],
                       handle=str(snip.get("customUrl") or "")[:200], avatar_url=avatar)

    def revoke(self, tokens: TokenSet) -> bool:
        token = tokens.refresh_token or tokens.access_token
        if not token:
            return False
        try:
            with self.http.client(15) as c:
                r = c.post(REVOKE_URL, data={"token": token},
                           headers={"Content-Type": "application/x-www-form-urlencoded"})
        except httpx.HTTPError:
            return False
        return r.status_code in (200, 400)  # 400 invalid_token: already gone

    def creator_info(self, access_token: str) -> dict:
        return {}

    def publish_units(self) -> int:
        return 1  # one call from the project's videos.insert bucket

    # ---- posting ------------------------------------------------------------------------------------------

    def _video_body(self, ctx: PublishContext) -> dict:
        opts = ctx.options or {}
        privacy = str(opts.get("privacy") or "private")
        if privacy not in PRIVACY:
            privacy = "private"
        status = {"privacyStatus": privacy, "selfDeclaredMadeForKids": bool(opts.get("made_for_kids", False)),
                  "containsSyntheticMedia": bool(opts.get("synthetic_media", False))}
        placement = {"hasPaidProductPlacement": bool(opts.get("paid_promotion", False))}
        if ctx.publish_at is not None:
            status["privacyStatus"] = "private"  # publishAt only applies to private videos
            status["publishAt"] = ctx.publish_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        snippet = {"title": clean_title(ctx.title), "description": clean_description(ctx.caption),
                   "tags": clean_tags(ctx.tags), "categoryId": publish_settings.youtube_category_id}
        lang = languages.youtube_code((ctx.language or "").strip().lower())
        audio = languages.youtube_code((ctx.audio_language or "").strip().lower()) or lang
        if lang and len(lang) <= 8 and lang.replace("-", "").isalpha():
            snippet["defaultLanguage"] = lang
        if audio and len(audio) <= 8 and audio.replace("-", "").isalpha():
            snippet["defaultAudioLanguage"] = audio
        return {"snippet": snippet, "status": status, "paidProductPlacementDetails": placement}

    def publish(self, ctx: PublishContext) -> StepResult:
        if ctx.file is None:
            raise PublishError("file_missing", "The clip's file is gone.", kind="content")
        headers = {"Authorization": f"Bearer {ctx.access_token}", "X-Upload-Content-Length": str(ctx.file.size),
                   "X-Upload-Content-Type": "video/mp4", "Content-Type": "application/json; charset=UTF-8"}
        try:
            with self.http.client(30) as c:
                r = c.post(UPLOAD_URL, params={"uploadType": "resumable", "part": "snippet,status,paidProductPlacementDetails"},
                           content=json.dumps(self._video_body(ctx)).encode("utf-8"), headers=headers)
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=False, platform="YouTube")
        if r.status_code not in (200, 201) or not r.headers.get("location"):
            raise classify(r, sent=False)
        session = pinned(r.headers["location"], UPLOAD_HOSTS, "upload address")
        ctx.save(upload_session=session)  # before a single byte goes
        return self._send(ctx, session)

    def _send(self, ctx: PublishContext, session: str) -> StepResult:
        size = ctx.file.size
        try:
            with self.http.client(publish_settings.http_timeout_s * 10) as c:
                r = c.put(session, content=file_slice(ctx.file.path, 0, size),
                          headers={"Content-Length": str(size), "Content-Type": "video/mp4"})
                if r.status_code in (200, 201):
                    return self._done(ctx, body(r))
                if r.status_code == 308:
                    # B-S11 (2026-12-25 audit): resumable upload — YouTube kept a prefix. Query the
                    # held offset (Range) and resume from there in the SAME session instead of
                    # escalating to unknown (which cost ~90 min + a fresh quota unit per stall).
                    held = _resume_offset(r.headers.get("range"))
                    if held is None or held >= size:
                        raise PublishError("outcome_unknown", "YouTube kept only part of the upload.", kind="unknown")
                    r2 = c.put(session, content=file_slice(ctx.file.path, held, size - held),
                               headers={"Content-Length": str(size - held), "Content-Type": "video/mp4",
                                        "Content-Range": f"bytes {held}-{size - 1}/{size}"})
                    if r2.status_code in (200, 201):
                        return self._done(ctx, body(r2))
                    if r2.status_code == 308:
                        raise PublishError("outcome_unknown", "YouTube kept only part of the upload.", kind="unknown")
                    raise classify(r2, sent=True)
                raise classify(r, sent=True)
        except PublishError:
            raise
        except httpx.HTTPError as exc:
            raise network_error(exc, sent=True, platform="YouTube")

    def _done(self, ctx: PublishContext, video: dict) -> StepResult:
        vid = str(video.get("id") or "")
        if not vid:
            raise PublishError("outcome_unknown", "YouTube didn't say which video it made.", kind="unknown")
        notice = None
        if ctx.publish_at is not None:
            notice = "Uploaded. YouTube makes it public at the time you picked."
        return StepResult(state="published", remote_id=vid, remote_url=f"https://www.youtube.com/shorts/{vid}",
                          notice=notice)

    def poll(self, ctx: PublishContext, remote_ref: str) -> StepResult:
        raise PublishError("nothing_to_poll", "Nothing to check on YouTube.", kind="content")

    def reconcile(self, ctx: PublishContext, remote_ref: Optional[str], upload_session: Optional[str]) -> Reconciled:
        if not upload_session:
            return Reconciled("not_posted", message="The upload never started.")
        size = ctx.file.size if ctx.file else 0
        try:
            session = pinned(upload_session, UPLOAD_HOSTS, "upload address")
            with self.http.client(30) as c:
                r = c.put(session, content=b"", headers={"Content-Length": "0", "Content-Range": f"bytes */{size}"})
        except PublishError:
            return Reconciled("unknown", message="The saved upload address was not YouTube's.")
        except httpx.HTTPError:
            return Reconciled("unknown", message="Couldn't reach YouTube to check.")
        if r.status_code in (200, 201):
            try:
                return Reconciled("published", result=self._done(ctx, body(r)))
            except PublishError:
                return Reconciled("unknown", message="YouTube didn't say which video it made.")
        if r.status_code == 308:
            if r.headers.get("range"):
                # Part of the file arrived. Either the upload was cut off (nothing published) or another worker is
                # still sending it; the runner tells the two apart by how long ago this attempt started.
                return Reconciled("partial", message="YouTube holds part of the upload.")
            return Reconciled("not_posted", message="The upload didn't finish, so nothing was published.")
        if r.status_code == 404:
            return Reconciled("unknown", message="YouTube no longer knows that upload session.")
        return Reconciled("unknown", message=f"YouTube answered {r.status_code} about the upload.")
