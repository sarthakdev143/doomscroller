"""Connections and posts: everything the web routes, /api/v1 and MCP share. Every lookup is scoped by user id.

Flags (saas.publish.config): a platform that is off for this user answers 404 `publishing_disabled` everywhere,
so with every flag off the feature does not exist.
"""
from __future__ import annotations

import base64
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import and_, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth.crypto import random_token, sha256_hex
from ..auth.errors import ApiError
from ..common import new_id, utcnow
from ..config import settings
from ..models.core import User
from ..models.jobs import Clip
from ..models.publish import (FINAL_POST_STATUSES, IN_FLIGHT_STATUSES, PLATFORMS, PublishConnection, PublishOAuthState,
                              PublishPost)
from . import access, providers, quota
from . import tokens as tokens_mod
from .config import FLAG_VALUES, publish_settings

log = logging.getLogger("saas.publish")

LABELS = {"youtube": "YouTube Shorts", "instagram": "Instagram Reels", "tiktok": "TikTok"}
PACKAGE_KEYS = {"youtube": "youtube_shorts", "instagram": "instagram_reels", "tiktok": "tiktok"}
STATE_TTL = timedelta(minutes=10)
STATE_COOKIE = "pub_state"
YT_PRIVACY = ("public", "unlisted", "private")
TT_PRIVACY = ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY")
NATIVE_SCHEDULE_MIN = timedelta(minutes=15)  # YouTube publishAt needs some lead time


# ---- flags ------------------------------------------------------------------------------------------------

def flag(platform: str) -> str:
    value = str(getattr(publish_settings, platform, "off") or "off").strip().lower()
    return value if value in FLAG_VALUES else "off"


def _beta_emails() -> set[str]:
    return {e.strip().lower() for e in publish_settings.beta_emails.split(",") if e.strip()}


def visible_to(user: Optional[User], platform: str) -> bool:
    mode = flag(platform)
    if mode == "on":
        return user is not None
    if mode == "beta" and user is not None:
        return user.role == "admin" or (user.email or "").lower() in _beta_emails()
    return False


def configured(platform: str) -> bool:
    return providers.get(platform).configured()


def any_flag_on() -> bool:
    return any(flag(p) != "off" for p in PLATFORMS)


def public_platforms() -> list[str]:
    return [p for p in PLATFORMS if flag(p) == "on" and configured(p)]


def enabled_for(user: Optional[User]) -> list[str]:
    return [p for p in PLATFORMS if visible_to(user, p)]


def require_any(user: User) -> None:
    if not enabled_for(user):
        raise ApiError(404, "publishing_disabled", "Posting isn't available.")


def require_platform(user: User, platform: str) -> None:
    if platform not in PLATFORMS or not visible_to(user, platform):
        raise ApiError(404, "publishing_disabled", "Posting there isn't available.")
    if not configured(platform):
        raise ApiError(503, "publishing_not_configured", f"Posting to {LABELS[platform]} isn't set up yet.")


def audited(platform: str) -> bool:
    """False while the platform keeps our posts private pending its audit (TikTok Direct Post only, today)."""
    if platform == "tiktok":
        return bool(publish_settings.tiktok_audited)
    return True


def platforms_view(user: Optional[User]) -> dict:
    out = {}
    for p in enabled_for(user):
        out[p] = {"label": LABELS[p], "mode": flag(p), "configured": configured(p), "audited": audited(p),
                  "package_key": PACKAGE_KEYS[p], "connect_url": f"/auth/connect/{p}/start"}
    return {"enabled": bool(out), "platforms": out}


# ---- connect ----------------------------------------------------------------------------------------------

def redirect_uri(platform: str) -> str:
    return settings.public_url.rstrip("/") + f"/auth/connect/{platform}/callback"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def start_connect(db: Session, user: User, platform: str, next_path: str) -> tuple[str, str]:
    require_platform(user, platform)
    state = random_token(32)
    verifier = random_token(64)[:96]
    now = utcnow()
    db.query(PublishOAuthState).filter(PublishOAuthState.expires_at < now - timedelta(days=1)).delete(
        synchronize_session=False)
    db.add(PublishOAuthState(state_hash=sha256_hex(state), user_id=user.id, platform=platform, code_verifier=verifier,
                             next_path=next_path, created_at=now, expires_at=now + STATE_TTL))
    db.commit()
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    url = providers.get(platform).authorize_url(state=state, code_challenge=challenge,
                                                redirect_uri=redirect_uri(platform))
    return url, state


def find_state(db: Session, state: Optional[str]) -> Optional[PublishOAuthState]:
    if not state or len(state) > 200:
        return None
    return db.query(PublishOAuthState).filter(PublishOAuthState.state_hash == sha256_hex(state)).one_or_none()


def consume_state(db: Session, user: User, platform: str, state: Optional[str],
                  cookie_state: Optional[str]) -> PublishOAuthState:
    import hmac

    row = find_state(db, state)
    if row is None or row.platform != platform:
        raise ApiError(400, "connect_state_mismatch", "That connection started somewhere else. Start again here.")
    if row.used_at is not None or row.expires_at <= utcnow():
        raise ApiError(400, "connect_expired", "That connection attempt expired. Start again.")
    if not cookie_state or not hmac.compare_digest(state or "", cookie_state):
        raise ApiError(400, "connect_state_mismatch", "That connection started in another browser. Start again here.")
    if row.user_id != user.id:
        raise ApiError(400, "connect_other_user", "That connection was started by another account. Start again here.")
    res = db.execute(update(PublishOAuthState).where(PublishOAuthState.id == row.id, PublishOAuthState.used_at.is_(None))
                     .values(used_at=utcnow()).execution_options(synchronize_session=False))
    db.commit()
    if res.rowcount != 1:
        raise ApiError(400, "connect_expired", "That connection attempt expired. Start again.")
    return row


def finish_connect(db: Session, user: User, platform: str, *, state: Optional[str], cookie_state: Optional[str],
                   code: Optional[str]) -> PublishConnection:
    require_platform(user, platform)
    row = consume_state(db, user, platform, state, cookie_state)
    if not code or len(code) > 4096:
        raise ApiError(400, "connect_failed", "The platform didn't send an authorisation code. Try again.")
    provider = providers.get(platform)
    try:
        tokens = provider.exchange_code(code=code, code_verifier=row.code_verifier, redirect_uri=redirect_uri(platform))
        acct = provider.account(tokens.access_token, tokens.account_hint)
    except providers.PublishError as exc:
        raise ApiError(400, exc.code if exc.code in _CONNECT_CODES else "connect_failed", exc.message)
    conn = (db.query(PublishConnection)
            .filter(PublishConnection.user_id == user.id, PublishConnection.platform == platform,
                    PublishConnection.account_id == acct.account_id).one_or_none())
    now = utcnow()
    if conn is None:
        conn = PublishConnection(id=new_id("pcn_"), user_id=user.id, platform=platform, account_id=acct.account_id,
                                 created_at=now)
        db.add(conn)
    conn.account_name = acct.name
    conn.account_handle = acct.handle
    conn.avatar_url = (acct.avatar_url or None) if (acct.avatar_url or "").startswith("https://") else None
    conn.meta = {**{k: v for k, v in (conn.meta or {}).items() if k != "broken_since"}, **(acct.meta or {}),
                 "checked_at": now.isoformat()}
    conn.status = "active"
    conn.last_error = None
    conn.revoked_at = None
    conn.token_version = (conn.token_version or 0) + 1
    tokens_mod.store(conn, tokens)
    try:
        db.commit()
    except IntegrityError:  # the same account connected twice at once
        db.rollback()
        raise ApiError(409, "already_connected", "That account was just connected. Reload the page.")
    log.info("publish connection %s for user %s on %s", conn.id, user.id, platform)
    return conn


_CONNECT_CODES = {"scope_missing", "no_channel", "not_professional", "oauth_exchange", "connect_failed"}


def connection_view(conn: PublishConnection) -> dict:
    return {"id": conn.id, "platform": conn.platform, "label": LABELS.get(conn.platform, conn.platform),
            "status": conn.status, "account": {"id": conn.account_id, "name": conn.account_name,
                                               "handle": conn.account_handle, "avatar_url": conn.avatar_url},
            "scopes": list(conn.scopes or []), "created_at": conn.created_at.isoformat() if conn.created_at else None,
            "last_used_at": conn.last_used_at.isoformat() if conn.last_used_at else None,
            "needs_reconnect": conn.status in ("needs_reconnect", "mismatch"),
            "reconnect_url": f"/auth/connect/{conn.platform}/start"}


def list_connections(db: Session, user: User, platform: Optional[str] = None) -> list[PublishConnection]:
    allowed = enabled_for(user)
    q = db.query(PublishConnection).filter(PublishConnection.user_id == user.id, PublishConnection.status != "revoked",
                                           PublishConnection.platform.in_(allowed or ["-"]))
    if platform:
        q = q.filter(PublishConnection.platform == platform)
    return q.order_by(PublishConnection.created_at.asc()).all()


def get_connection(db: Session, user: User, conn_id: str) -> PublishConnection:
    conn = (db.query(PublishConnection)
            .filter(PublishConnection.id == conn_id, PublishConnection.user_id == user.id,
                    PublishConnection.status != "revoked").one_or_none())
    if conn is None or not visible_to(user, conn.platform):
        raise ApiError(404, "not_found", "Connected account not found.")
    return conn


def _cancel_scheduled(db: Session, *, reason: str, message: str, **where: Any) -> int:
    now = utcnow()
    q = update(PublishPost).where(PublishPost.status == "scheduled",
                                  or_(PublishPost.lease_until.is_(None), PublishPost.lease_until < now))
    for col, value in where.items():
        q = q.where(getattr(PublishPost, col) == value)
    res = db.execute(q.values(status="canceled", dedupe_key=None, finished_at=now, error_code=reason,
                              error_message=message).execution_options(synchronize_session=False))
    return int(res.rowcount or 0)


def forget_connection(db: Session, conn: PublishConnection, *, revoke: bool = True, reason: str = "disconnected",
                      message: str = "You disconnected this account.") -> int:
    """Revoke at the platform (best effort), then delete what it gave us: the tokens, the account's name and
    picture, its id (kept only as a hash, so a reconnect starts a fresh row) and the ids of what we posted there.
    YouTube's developer policies want authorised data gone within 7 days of a revocation; this does it at once.
    Cancels what was waiting to go out and returns how many. Flushes; the caller commits.

    The platform call comes before any write, so no database lock is held across the network. `token_version` is
    bumped, so a refresh that was in flight when this ran can't write fresh tokens back onto the forgotten row."""
    if revoke:
        revoke_at_platform(conn)
    canceled = _cancel_scheduled(db, reason=reason, message=message, connection_id=conn.id)
    db.execute(update(PublishPost).where(PublishPost.connection_id == conn.id)
               .values(remote_id=None, remote_url=None, remote_ref=None, upload_session=None)
               .execution_options(synchronize_session=False))
    tokens_mod.wipe(conn)
    if not conn.account_id.startswith("forgotten:"):
        conn.account_id = "forgotten:" + hashlib.sha256(f"{conn.platform}:{conn.account_id}".encode()).hexdigest()[:40]
    conn.account_name = ""
    conn.account_handle = ""
    conn.avatar_url = None
    conn.meta = {}
    conn.scopes = []
    conn.status = "revoked"
    conn.revoked_at = conn.revoked_at or utcnow()
    conn.lease_until = None
    conn.leased_by = None
    conn.token_version = (conn.token_version or 0) + 1
    db.flush()
    return canceled


def revoke_at_platform(conn: PublishConnection) -> bool:
    """Best effort: the token is deleted here whatever the platform says."""
    if not conn.access_token:
        return False
    try:
        return bool(providers.get(conn.platform).revoke(tokens_mod.load(conn)))
    except Exception as exc:
        log.info("revoke at %s failed for %s: %s", conn.platform, conn.id, type(exc).__name__)
        return False


def disconnect(db: Session, user: User, conn_id: str) -> dict:
    conn = get_connection(db, user, conn_id)
    canceled = forget_connection(db, conn)
    db.commit()
    return {"ok": True, "canceled_posts": canceled}


def forget_user(db: Session, user_id: str) -> int:
    """Account deletion: revoke and forget every connection, cancel what was waiting. Flushes; the caller commits."""
    n = 0
    rows = [c for c in db.query(PublishConnection).filter(PublishConnection.user_id == user_id).all()
            if c.access_token or not c.account_id.startswith("forgotten:")]
    for conn in rows:  # every platform call first, then the writes
        revoke_at_platform(conn)
    for conn in rows:
        forget_connection(db, conn, revoke=False, reason="account_deleted", message="Account deleted.")
        n += 1
    _cancel_scheduled(db, reason="account_deleted", message="Account deleted.", user_id=user_id)
    db.query(PublishOAuthState).filter(PublishOAuthState.user_id == user_id).delete(synchronize_session=False)
    db.flush()
    return n


def export_rows(db: Session, user_id: str) -> dict:
    conns = db.query(PublishConnection).filter(PublishConnection.user_id == user_id).all()
    posts = db.query(PublishPost).filter(PublishPost.user_id == user_id).order_by(PublishPost.created_at).all()
    return {"connected_accounts": [{"id": c.id, "platform": c.platform, "account_id": c.account_id,
                                    "account_name": c.account_name, "status": c.status, "scopes": c.scopes,
                                    "created_at": c.created_at.isoformat() if c.created_at else None,
                                    "revoked_at": c.revoked_at.isoformat() if c.revoked_at else None} for c in conns],
            "posts": [{k: v for k, v in post_view(p).items() if k not in ("connection",)} for p in posts]}


# ---- TikTok creator info ----------------------------------------------------------------------------------

def creator_info(db: Session, user: User, conn_id: str) -> dict:
    conn = get_connection(db, user, conn_id)
    require_platform(user, conn.platform)
    if conn.platform != "tiktok":
        return {}
    if "video.publish" not in (conn.scopes or []):
        raise ApiError(409, "reconnect_required", "Connect TikTok again and allow direct posting.")
    if conn.status != "active":
        raise ApiError(409, "reconnect_required", "Connect this TikTok account again.")
    provider = providers.get("tiktok")
    who = f"web:{new_id()}"
    leased = access.try_lease(db, conn.id, who, 2)
    try:
        t = access.fresh_tokens(db, conn, provider, may_refresh=leased)
        info = provider.creator_info(t.access_token)
    except providers.PublishError as exc:
        status = 409 if exc.kind == "account" else 502
        raise ApiError(status, exc.code, exc.message)
    finally:
        if leased:
            access.release(db, conn.id, who)
    db.refresh(conn)
    values = {"meta": {**(conn.meta or {}), "creator": info, "creator_at": utcnow().isoformat()}}
    if info.get("username"):
        values["account_handle"] = info["username"][:200]  # user.info.basic has no username; links need it
    db.execute(update(PublishConnection).where(PublishConnection.id == conn.id, PublishConnection.status == "active")
               .values(**values).execution_options(synchronize_session=False))
    db.commit()
    return info


# ---- posts ------------------------------------------------------------------------------------------------

def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def post_view(post: PublishPost, conn: Optional[PublishConnection] = None) -> dict:
    when = post.publish_at or post.requested_at or post.run_at
    return {"id": post.id, "clip_id": post.clip_id, "platform": post.platform, "label": LABELS.get(post.platform),
            "connection_id": post.connection_id, "status": post.status, "mode": post.mode,
            "scheduled_for": _iso(when), "native_schedule": post.publish_at is not None,
            "title": post.title, "caption": post.caption, "tags": list(post.tags or []),
            "options": {k: v for k, v in (post.options or {}).items() if k != "consent" and not k.startswith("_")},
            "remote_id": post.remote_id, "remote_url": post.remote_url, "notice": post.notice,
            "error": ({"code": post.error_code, "message": post.error_message} if post.error_code else None),
            "attempts": post.attempts, "via": post.via, "created_at": _iso(post.created_at),
            "published_at": _iso(post.published_at), "finished_at": _iso(post.finished_at),
            "can_cancel": post.status == "scheduled", "can_retry": post.status == "failed",
            "connection": connection_view(conn) if conn is not None else None}


def _parse_at(raw: Any) -> Optional[datetime]:
    if raw in (None, "", "now"):
        return None
    if isinstance(raw, datetime):
        dt = raw
    else:
        try:
            dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        except ValueError:
            raise ApiError(400, "invalid_time", "Pick a valid date and time.")
    if dt.tzinfo is None:
        raise ApiError(400, "invalid_time", "The time needs a time zone (an ISO time with an offset).")
    return dt.astimezone(timezone.utc)


def _hashtag_count(text: str) -> int:
    return sum(1 for w in text.split() if w.startswith("#") and len(w) > 1)


def _bool(opts: dict, key: str, default: Optional[bool] = None) -> Optional[bool]:
    v = opts.get(key, default)
    if v is None:
        return None
    if not isinstance(v, bool):
        raise ApiError(400, "invalid_options", f"`{key}` must be true or false.")
    return v


def _youtube_options(opts: dict) -> dict:
    privacy = opts.get("privacy")
    if privacy not in YT_PRIVACY:
        raise ApiError(400, "invalid_options", "Choose who can see it on YouTube: public, unlisted or private.")
    kids = _bool(opts, "made_for_kids")
    if kids is None:
        raise ApiError(400, "invalid_options", "Say whether the video is made for kids (YouTube requires it).")
    if opts.get("guidelines") is not True:
        raise ApiError(400, "guidelines_required", "Confirm the video follows YouTube's Community Guidelines.")
    return {"privacy": privacy, "made_for_kids": kids, "synthetic_media": bool(_bool(opts, "synthetic_media", False)),
            "paid_promotion": bool(_bool(opts, "paid_promotion", False)), "guidelines": True}


def _instagram_options(opts: dict) -> dict:
    return {"share_to_feed": bool(_bool(opts, "share_to_feed", True))}


def _tiktok_options(db: Session, user: User, conn: PublishConnection, opts: dict, mode: str, clip: Clip) -> dict:
    if mode == "inbox":
        return {}
    info = creator_info(db, user, conn.id)  # TikTok's guidelines: the live options, every time
    level = opts.get("privacy_level")
    if level not in (info.get("privacy_level_options") or []):
        raise ApiError(400, "invalid_options", "Choose who can see it, from this account's TikTok options.")
    max_s = int(info.get("max_video_post_duration_sec") or 0)
    if max_s and clip.duration_s and clip.duration_s > max_s:
        raise ApiError(400, "clip_too_long", f"This TikTok account can post videos up to {max_s} seconds.")
    out = {"privacy_level": level}
    for key, disabled in (("allow_comment", "comment_disabled"), ("allow_duet", "duet_disabled"),
                          ("allow_stitch", "stitch_disabled")):
        on = bool(_bool(opts, key, False))
        if on and info.get(disabled):
            raise ApiError(400, "invalid_options", "That interaction is turned off for this TikTok account.")
        out[key] = on
    out["brand_organic"] = bool(_bool(opts, "brand_organic", False))
    out["brand_content"] = bool(_bool(opts, "brand_content", False))
    if out["brand_content"] and level == "SELF_ONLY":
        raise ApiError(400, "invalid_options", "Branded content can't be private on TikTok. Pick another audience.")
    out["is_aigc"] = bool(_bool(opts, "is_aigc", False))
    if opts.get("consent") is not True:
        raise ApiError(400, "consent_required", "Confirm TikTok's music usage terms to post.")
    out["consent"] = True
    out["creator_nickname"] = info.get("nickname") or ""
    return out


def _defaults(clip: Clip, platform: str) -> dict:
    from ..jobs import package

    copy = package.platform_copy(clip)[PACKAGE_KEYS[platform]]
    if platform == "youtube":
        return {"title": copy["title"], "caption": copy["description"], "tags": list(copy["tags"])}
    return {"title": (clip.title or "")[:200], "caption": copy["caption"], "tags": []}


def _texts(platform: str, defaults: dict, title: Optional[str], caption: Optional[str],
           tags: Optional[list]) -> tuple[str, str, list]:
    t = defaults["title"] if title is None else str(title)
    c = defaults["caption"] if caption is None else str(caption)
    g = defaults["tags"] if tags is None else [str(x)[:100] for x in tags][:30]
    if platform == "youtube":
        t = " ".join(t.split())
        if not t:
            raise ApiError(400, "invalid_text", "Give the video a title.")
        if len(t) > 100:
            raise ApiError(400, "invalid_text", "YouTube titles are at most 100 characters.")
        if len(c.encode("utf-8")) > 5000:
            raise ApiError(400, "invalid_text", "YouTube descriptions are at most 5,000 bytes (about 5,000 letters, "
                           "fewer with emoji or non-Latin script).")
        if "<" in t + c or ">" in t + c:
            raise ApiError(400, "invalid_text", "YouTube doesn't allow < or > in titles and descriptions.")
    else:
        if len(c) > 2200:
            raise ApiError(400, "invalid_text", "Captions are at most 2,200 characters.")
        if platform == "instagram" and _hashtag_count(c) > 30:
            raise ApiError(400, "invalid_text", "Instagram allows at most 30 hashtags.")
    return t[:200], c, g


def _check_time(clip: Clip, platform: str, at: Optional[datetime], now: datetime, *,
                native: bool = False) -> tuple[datetime, Optional[datetime]]:
    """(run_at, publish_at). A public YouTube post 15+ minutes out is uploaded now with publishAt (`native`), which
    YouTube turns public at that time; unlisted and private posts go out at the time instead, so they stay so."""
    if at is None or at <= now + timedelta(minutes=1):
        if at is not None and at < now - timedelta(minutes=5):
            raise ApiError(400, "time_in_past", "That time has passed. Pick a time from now on.")
        return now, None
    if at > now + timedelta(days=publish_settings.max_schedule_days):
        raise ApiError(400, "time_too_far", f"Schedule at most {publish_settings.max_schedule_days} days ahead.")
    if native and platform == "youtube" and at >= now + NATIVE_SCHEDULE_MIN:
        return now, at
    keep_until = (clip.created_at or now) + timedelta(days=settings.clip_retention_days) - timedelta(hours=1)
    if at > keep_until:
        raise ApiError(400, "time_after_retention", "Clips are kept for "
                       f"{settings.clip_retention_days} days, so pick a time before "
                       f"{keep_until.strftime('%d %b %Y %H:%M')} UTC.")
    return at, None


def _native(platform: str, opts: Optional[dict]) -> bool:
    return platform == "youtube" and (opts or {}).get("privacy") == "public"


def _watermarked(db: Session, clip: Clip) -> bool:
    from ..models.jobs import Job

    job = db.get(Job, clip.job_id)
    return bool(job is not None and job.watermark)


def _daily_cap(db: Session, user: User, now: datetime) -> None:
    n = (db.query(PublishPost.id).filter(PublishPost.user_id == user.id,
                                         PublishPost.created_at >= now - timedelta(hours=24)).count())
    if n >= publish_settings.max_posts_per_user_day:
        raise ApiError(429, "too_many_posts", "That's the most posts we schedule for one account in a day.")


def post_by_idempotency_key(db: Session, user_id: str, key: Optional[str]) -> Optional[PublishPost]:
    if not key:
        return None
    return (db.query(PublishPost).filter(PublishPost.user_id == user_id, PublishPost.idempotency_key == key)
            .order_by(PublishPost.created_at).first())


def replay_post(db: Session, user_id: str, key: Optional[str],
                fingerprint: Optional[str]) -> Optional[PublishPost]:
    """#217: a retried keyed create returns the original post in any state; another payload is a 409."""
    post = post_by_idempotency_key(db, user_id, key)
    if post is None:
        return None
    if post.request_fingerprint != fingerprint:
        raise ApiError(409, "idempotency_conflict",
                       f"That Idempotency-Key was already used for post {post.id} with a different request.",
                       post_id=post.id)
    return post


def create_post(db: Session, user: User, *, clip_id: str, connection_id: str, at: Any = None,
                title: Optional[str] = None, caption: Optional[str] = None, tags: Optional[list] = None,
                options: Optional[dict] = None, mode: str = "direct", via: str = "web",
                idempotency_key: Optional[str] = None,
                request_fingerprint: Optional[str] = None) -> PublishPost:
    from ..jobs import service as jobs

    if user.status != "active":
        raise ApiError(403, "account_unavailable", "This account can't post.")
    conn = get_connection(db, user, connection_id)
    require_platform(user, conn.platform)
    clip = jobs.get_clip(db, user.id, clip_id)
    if conn.status != "active":
        raise ApiError(409, "reconnect_required", f"Connect your {LABELS[conn.platform]} account again first.")
    platform = conn.platform
    now = utcnow()
    _daily_cap(db, user, now)
    if not isinstance(options, (dict, type(None))):
        raise ApiError(400, "invalid_options", "`options` must be an object.")
    opts = dict(options or {})
    mode = mode if mode in ("direct", "inbox") else "direct"
    if platform != "tiktok":
        mode = "direct"
    elif via in ("api", "mcp", "autopilot"):
        if mode == "direct":
            raise ApiError(400, "mode_not_allowed",
                           "TikTok posts from the API, MCP and Autopilot go to the creator's inbox; use mode 'inbox'.")
        mode = "inbox"  # TikTok's posting screen is ours to show; programs send to the creator's inbox instead
    if platform == "tiktok" and mode == "inbox" and "video.upload" not in (conn.scopes or []):
        raise ApiError(409, "reconnect_required", "Connect TikTok again to allow sending to your inbox.")
    if platform == "tiktok" and mode == "direct" and "video.publish" not in (conn.scopes or []):
        raise ApiError(409, "reconnect_required", "Connect TikTok again to allow posting.")
    run_at, publish_at = _check_time(clip, platform, _parse_at(at), now, native=_native(platform, opts))
    t, c, g = _texts(platform, _defaults(clip, platform), title, caption, tags)
    if platform == "youtube":
        clean = _youtube_options(opts)
        if clip.duration_s and clip.duration_s > 180:
            raise ApiError(400, "clip_too_long", "YouTube Shorts are at most 3 minutes.")
    elif platform == "instagram":
        clean = _instagram_options(opts)
        if clip.duration_s and (clip.duration_s < 3 or clip.duration_s > 900):
            raise ApiError(400, "clip_length", "Instagram Reels from apps are 3 seconds to 15 minutes.")
    else:
        if _watermarked(db, clip):
            raise ApiError(400, "watermarked", "Clips made on the free tier carry our watermark, and TikTok doesn't "
                           "allow apps to add branding to posts. Download it and post it yourself, or post clips made "
                           "with paid minutes.")
        clean = _tiktok_options(db, user, conn, opts, mode, clip)
    post = PublishPost(id=new_id("pst_"), user_id=user.id, clip_id=clip.id, connection_id=conn.id, platform=platform,
                       status="scheduled", mode=mode, run_at=run_at, publish_at=publish_at,
                       requested_at=_parse_at(at) or now, title=t, caption=c, tags=g, options=clean,
                       dedupe_key=f"{clip.id}:{conn.id}", via=via if via in ("web", "api", "mcp", "autopilot") else "web",
                       idempotency_key=idempotency_key or None, request_fingerprint=request_fingerprint,
                       created_at=now)
    db.add(post)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # #217: a concurrent same-key create committed first (unique user+key): return theirs / 409 on mismatch.
        existing = replay_post(db, user.id, idempotency_key, request_fingerprint)
        if existing is not None:
            return existing
        raise ApiError(409, "already_posted", f"This clip is already posted or queued for that "
                       f"{LABELS[platform]} account.")
    return post


def get_post(db: Session, user: User, post_id: str) -> PublishPost:
    post = db.query(PublishPost).filter(PublishPost.id == post_id, PublishPost.user_id == user.id).one_or_none()
    if post is None or not visible_to(user, post.platform):
        raise ApiError(404, "not_found", "Post not found.")
    return post


def list_posts(db: Session, user: User, *, clip_id: Optional[str] = None, status: Optional[str] = None,
               limit: int = 50, before: Optional[str] = None) -> list[PublishPost]:
    q = db.query(PublishPost).filter(PublishPost.user_id == user.id,
                                     PublishPost.platform.in_(enabled_for(user) or ["-"]))
    if clip_id:
        q = q.filter(PublishPost.clip_id == clip_id)
    if status:
        q = q.filter(PublishPost.status == status)
    if before:
        ref = db.query(PublishPost.created_at, PublishPost.id).filter(
            PublishPost.id == before, PublishPost.user_id == user.id).first()
        if ref is None:
            raise ApiError(400, "bad_cursor", "That page cursor is not valid. Reload your posts.")
        q = q.filter(or_(PublishPost.created_at < ref[0],
                         and_(PublishPost.created_at == ref[0], PublishPost.id < ref[1])))
    return q.order_by(PublishPost.created_at.desc(), PublishPost.id.desc()).limit(max(1, min(int(limit or 50), 200))).all()


def cancel_post(db: Session, user: User, post_id: str) -> PublishPost:
    post = get_post(db, user, post_id)
    now = utcnow()
    res = db.execute(update(PublishPost)
                     .where(PublishPost.id == post.id, PublishPost.user_id == user.id, PublishPost.status == "scheduled",
                            or_(PublishPost.lease_until.is_(None), PublishPost.lease_until < now))
                     .values(status="canceled", dedupe_key=None, finished_at=now, error_code=None, error_message=None,
                             notice="Canceled.")
                     .execution_options(synchronize_session=False))
    db.commit()
    db.refresh(post)
    if res.rowcount != 1:
        if post.status == "published" and post.publish_at is not None:
            raise ApiError(409, "already_uploaded", "It's already on YouTube, scheduled. Delete it in YouTube Studio "
                           "to cancel.")
        raise ApiError(409, "already_started", "It's already on its way, so it can't be canceled now.")
    return post


def update_post(db: Session, user: User, post_id: str, *, at: Any = None, title: Optional[str] = None,
                caption: Optional[str] = None, tags: Optional[list] = None, options: Optional[dict] = None,
                at_given: bool = False) -> PublishPost:
    from ..jobs import service as jobs

    post = (db.query(PublishPost)
            .filter(PublishPost.id == post_id, PublishPost.user_id == user.id).one_or_none())
    if post is None:
        raise ApiError(404, "not_found", "Post not found.")
    if post.status != "scheduled":
        raise ApiError(409, "already_started", "Only a post that hasn't started can be changed.")
    if user.status != "active":
        raise ApiError(403, "account_unavailable", "This account can't post.")
    conn = get_connection(db, user, post.connection_id) if post.connection_id else None
    if conn is None:
        raise ApiError(409, "not_editable", "This post can't be changed any more.")
    require_platform(user, conn.platform)
    if conn.platform != post.platform:
        raise ApiError(409, "not_editable", "This post can't be changed any more.")
    if conn.status != "active":
        raise ApiError(409, "reconnect_required", f"Connect your {LABELS[conn.platform]} account again first.")
    if post.platform == "tiktok":
        if post.mode == "inbox" and "video.upload" not in (conn.scopes or []):
            raise ApiError(409, "reconnect_required", "Connect TikTok again to allow sending to your inbox.")
        if post.mode == "direct" and "video.publish" not in (conn.scopes or []):
            raise ApiError(409, "reconnect_required", "Connect TikTok again to allow posting.")
    clip = jobs.get_clip(db, user.id, post.clip_id)
    now = utcnow()
    values: dict = {}
    if at_given or options is not None:
        when = _parse_at(at) if at_given else (post.requested_at or post.run_at)
        native = _native(post.platform, options if options is not None else post.options)
        run_at, publish_at = _check_time(clip, post.platform, when, now, native=native)
        values.update(run_at=run_at, publish_at=publish_at, requested_at=when or now, next_attempt_at=None,
                      error_code=None, error_message=None, notice=None)
    if title is not None or caption is not None or tags is not None:
        t, c, g = _texts(post.platform, {"title": post.title, "caption": post.caption, "tags": post.tags or []},
                         title, caption, tags)
        values.update(title=t, caption=c, tags=g)
    if options is not None:
        if post.platform == "youtube":
            values["options"] = _youtube_options(options)
        elif post.platform == "instagram":
            values["options"] = _instagram_options(options)
        else:
            values["options"] = _tiktok_options(db, user, conn, options, post.mode, clip)
    if not values:
        return post
    res = db.execute(update(PublishPost)
                     .where(PublishPost.id == post.id, PublishPost.status == "scheduled",
                            or_(PublishPost.lease_until.is_(None), PublishPost.lease_until < now))
                     .values(**values).execution_options(synchronize_session=False))
    db.commit()
    db.refresh(post)
    if res.rowcount != 1:
        raise ApiError(409, "already_started", "It's already on its way, so it can't be changed now.")
    return post


def retry_post(db: Session, user: User, post_id: str, *, at: Any = None) -> PublishPost:
    post = get_post(db, user, post_id)
    if post.status != "failed":
        raise ApiError(409, "not_failed", "Only a failed post can be tried again.")
    if post.error_code == "unknown_outcome":
        pass  # the person has checked their account and chose to send it again
    clip = db.get(Clip, post.clip_id)
    conn = db.get(PublishConnection, post.connection_id) if post.connection_id else None
    if clip is None or clip.deleted_at is not None or clip.user_id != user.id:
        raise ApiError(409, "clip_gone", "That clip was deleted.")
    if conn is None or conn.status != "active" or conn.user_id != user.id:
        raise ApiError(409, "reconnect_required", "Connect the account again first.")
    require_platform(user, post.platform)
    now = utcnow()
    run_at, publish_at = _check_time(clip, post.platform, _parse_at(at), now, native=_native(post.platform, post.options))
    try:
        res = db.execute(update(PublishPost)
                         .where(PublishPost.id == post.id, PublishPost.status == "failed")
                         .values(status="scheduled", run_at=run_at, publish_at=publish_at,
                                 requested_at=_parse_at(at) or now, dedupe_key=f"{post.clip_id}:{post.connection_id}",
                                 attempts=0, tries=0, next_attempt_at=None, lease_until=None, leased_by=None,
                                 remote_ref=None, upload_session=None, error_code=None, error_message=None, notice=None,
                                 finished_at=None, started_at=None)
                         .execution_options(synchronize_session=False))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError(409, "already_posted", "This clip is already posted or queued for that account.")
    db.refresh(post)
    if res.rowcount != 1:
        raise ApiError(409, "not_failed", "Only a failed post can be tried again.")
    return post


def clip_view(db: Session, user: User, clip_id: str) -> dict:
    from ..jobs import service as jobs

    clip = jobs.get_clip(db, user.id, clip_id)
    platforms = {}
    conns = list_connections(db, user)
    for p in enabled_for(user):
        mine = [connection_view(c) for c in conns if c.platform == p]
        view = {"label": LABELS[p], "mode": flag(p), "configured": configured(p), "audited": audited(p),
                "package_key": PACKAGE_KEYS[p], "connect_url": f"/auth/connect/{p}/start", "connections": mine,
                "defaults": _defaults(clip, p)}
        if p == "youtube":
            view["quota"] = quota.status(db, "youtube")
        platforms[p] = view
    by_conn = {c.id: c for c in conns}
    posts = [post_view(x, by_conn.get(x.connection_id)) for x in list_posts(db, user, clip_id=clip.id, limit=50)]
    return {"clip_id": clip.id, "duration_s": clip.duration_s, "enabled": bool(platforms), "platforms": platforms,
            "posts": posts}


def in_flight(post: PublishPost) -> bool:
    return post.status in IN_FLIGHT_STATUSES


def final(post: PublishPost) -> bool:
    return post.status in FINAL_POST_STATUSES
