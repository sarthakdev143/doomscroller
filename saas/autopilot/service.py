"""Autopilot settings, the queue and the plan's limits: what the app's routes, /api/v1 and MCP share. Every lookup is
scoped by user id, so another account's ids answer 404.

The plan decides (features `autopilot_channels`, `autopilot_daily_posts`; saas/billing/seed_catalog.json): how many
channels a customer may watch and how many Shorts a day each may post. The channel brain may post fewer, never more.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Optional

from pydantic import BaseModel, Field
from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth.errors import ApiError
from ..billing import catalog
from ..common import utcnow
from ..jobs import schedule
from ..jobs import service as jobs
from ..models.autopilot import AutopilotChannel, AutopilotItem, AutopilotVideo
from ..models.core import User
from ..models.jobs import Clip
from ..models.publish import PublishConnection
from . import feed

DEFAULT_TIMES = tuple(schedule.RULES["youtube_shorts"]["weekday"])
MAX_TIMES = 12
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
STATE_WORDS = {
    "new": "Getting to know your channel",
    "recovering": "Easing back in",
    "growing": "Posting at full pace",
    "steady": "Holding a gentle pace",
    "struggling": "Slowed down",
    "flatlined": "Paused: views flatlined",
}


class ChannelIn(BaseModel):
    model_config = {"extra": "forbid"}

    channel: str = Field(max_length=300, description="Your YouTube channel's link, @handle or UC id")
    enabled: bool = False
    options: Optional[dict] = None
    daily_posts: Optional[int] = Field(default=None, ge=1, le=24)
    post_times: Optional[list[str]] = Field(default=None, max_length=MAX_TIMES)
    made_for_kids: bool = False


class ChannelPatch(BaseModel):
    model_config = {"extra": "forbid"}

    enabled: Optional[bool] = None
    options: Optional[dict] = None
    daily_posts: Optional[int] = Field(default=None, ge=1, le=24)
    post_times: Optional[list[str]] = Field(default=None, max_length=MAX_TIMES)
    made_for_kids: Optional[bool] = None
    resume: Optional[bool] = None  # after the brain paused posting on a flatline


class ItemPatch(BaseModel):
    at: Optional[str] = Field(default=None, max_length=40)  # ISO with an offset: when to post it
    title: Optional[str] = Field(default=None, max_length=100)
    description: Optional[str] = Field(default=None, max_length=5000)


# ---- the plan ---------------------------------------------------------------------------------------------------

def limits(db: Session, user: User) -> dict:
    feats = catalog.features_for(db, user)
    return {"channels": max(0, int(feats.get("autopilot_channels") or 0)),
            "daily_posts": max(0, int(feats.get("autopilot_daily_posts") or 0))}


def autopilot_plans(db: Session, country: Optional[str] = None) -> list[dict]:
    """The published plans that include Autopilot, cheapest first, with their monthly price in the currency `country`
    pays (the upsell names them)."""
    out = []
    for p in catalog.public_catalog(db, country)["plans"]:
        if int(p["features"].get("autopilot_channels") or 0) > 0 and p["prices"]["month"]:
            out.append({"slug": p["slug"], "name": p["name"], "channels": int(p["features"]["autopilot_channels"]),
                        "daily_posts": int(p["features"].get("autopilot_daily_posts") or 0),
                        "price": p["prices"]["month"]["display"], "amount_minor": p["prices"]["month"]["amount_minor"]})
    return sorted(out, key=lambda p: p["amount_minor"])


def _plan_required(db: Session) -> ApiError:
    names = [p["name"] for p in autopilot_plans(db)]
    which = " and ".join(names) if names else "a plan with Autopilot"
    return ApiError(403, "plan_required", f"Autopilot comes with the {which} plan{'s' if len(names) > 1 else ''}.")


# ---- settings ---------------------------------------------------------------------------------------------------

def _options(raw: Optional[dict]) -> dict:
    opts = jobs.parse_options(raw)
    if opts.output != "shorts":
        raise ApiError(400, "invalid_options", "Autopilot makes Shorts: options.output must be \"shorts\".")
    return opts.model_dump()


def _times(raw: list[str]) -> list[str]:
    times = sorted(dict.fromkeys(str(t).strip() for t in raw))
    if not times or any(not _TIME.match(t) for t in times):
        raise ApiError(400, "invalid_settings", "Posting times are 24-hour HH:MM, like 12:00 or 19:30.")
    return times


# ---- ownership: only the customer's own channel -----------------------------------------------------------------
# A connected YouTube account (saas.publish) records its channel id as `account_id`, read from channels.list(mine=true)
# when it connects: the only proof the channel is the customer's. A pasted channel is never trusted on its own.
OWNED_STATUSES = ("active", "needs_reconnect")  # needs_reconnect: an expired token, still their channel
NOT_YOURS = "Connect this channel's YouTube account first, so we know it's yours."
NOT_LIVE = ("Autopilot turns on once connecting YouTube is live here: it only runs on a channel you've connected, so "
            "we know it's yours.")


def youtube_connectable(user: User) -> bool:
    from ..publish import service as publish

    return publish.visible_to(user, "youtube") and publish.configured("youtube")


def owned_channels(db: Session, user: User) -> list[PublishConnection]:
    if not youtube_connectable(user):
        return []
    return (db.query(PublishConnection)
            .filter(PublishConnection.user_id == user.id, PublishConnection.platform == "youtube",
                    PublishConnection.status.in_(OWNED_STATUSES)).order_by(PublishConnection.created_at).all())


def owns(db: Session, user: User, channel_id: str) -> bool:
    return any(c.account_id == channel_id for c in owned_channels(db, user))


def _require_owner(db: Session, user: User, channel_id: str) -> None:
    if not youtube_connectable(user):
        raise ApiError(400, "channel_not_yours", NOT_LIVE)
    if not owns(db, user, channel_id):
        raise ApiError(400, "channel_not_yours", NOT_YOURS)


def _check(db: Session, user: User, row: AutopilotChannel) -> None:
    lim = limits(db, user)
    if lim["channels"] <= 0:
        raise _plan_required(db)
    if row.enabled:
        _require_owner(db, user, row.channel_id)
    if row.enabled:
        others = (db.query(AutopilotChannel.id).filter(AutopilotChannel.user_id == user.id, AutopilotChannel.enabled,
                                                       AutopilotChannel.id != row.id).count())
        if others + 1 > lim["channels"]:
            raise ApiError(403, "plan_limit", f"Your plan runs Autopilot on {lim['channels']} channel"
                           f"{'s' if lim['channels'] != 1 else ''} at once. Turn another off first.")
    if row.daily_posts > lim["daily_posts"]:
        raise ApiError(400, "invalid_settings", f"Your plan posts up to {lim['daily_posts']} Shorts a day per channel.",
                       max_daily_posts=lim["daily_posts"])
    if len(row.post_times) < row.daily_posts:
        raise ApiError(400, "invalid_settings", f"Pick at least {row.daily_posts} posting times for "
                       f"{row.daily_posts} Shorts a day.")


def get_channel(db: Session, user: User, channel_row_id: str) -> AutopilotChannel:
    row = (db.query(AutopilotChannel)
           .filter(AutopilotChannel.id == channel_row_id, AutopilotChannel.user_id == user.id).one_or_none())
    if row is None:
        raise ApiError(404, "not_found", "Autopilot channel not found.")
    return row


def create_channel(db: Session, user: User, body: ChannelIn) -> AutopilotChannel:
    lim = limits(db, user)
    if lim["channels"] <= 0:
        raise _plan_required(db)
    have = db.query(AutopilotChannel.id).filter(AutopilotChannel.user_id == user.id).count()
    if have >= lim["channels"]:
        raise ApiError(403, "plan_limit", f"Your plan runs Autopilot on {lim['channels']} channel"
                       f"{'s' if lim['channels'] != 1 else ''}. Remove one first, or move to a bigger plan.")
    if not youtube_connectable(user):
        raise ApiError(400, "channel_not_yours", NOT_LIVE)
    channel_id = feed.resolve(body.channel)
    _require_owner(db, user, channel_id)
    try:
        info = feed.read(channel_id)
    except feed.FeedError:
        raise ApiError(400, "channel_unreachable", "We couldn't read that channel's uploads on YouTube. Check the "
                                                   "link, or try again in a minute.")
    daily = body.daily_posts or lim["daily_posts"]
    row = AutopilotChannel(user_id=user.id, channel_id=channel_id, title=info["title"] or channel_id,
                           enabled=body.enabled, options=_options(body.options), daily_posts=daily,
                           post_times=_times(body.post_times or list(DEFAULT_TIMES)[:max(1, daily)]),
                           made_for_kids=body.made_for_kids)
    _check(db, user, row)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError(409, "channel_exists", "Autopilot already watches that channel.")
    return row


def update_channel(db: Session, user: User, channel_row_id: str, body: ChannelPatch) -> AutopilotChannel:
    row = get_channel(db, user, channel_row_id)
    if body.options is not None:
        row.options = _options(body.options)
    if body.daily_posts is not None:
        row.daily_posts = body.daily_posts
    if body.post_times is not None:
        row.post_times = _times(body.post_times)
    if body.made_for_kids is not None:
        row.made_for_kids = body.made_for_kids
    if body.enabled is not None:
        row.enabled = body.enabled
        if body.enabled:
            row.notice, row.notice_code = None, None
    if body.resume:
        row.resumed_at = utcnow()  # the brain judges only uploads after this, from 1 a day (brain.assess_health)
        row.brain = {**(row.brain or {}), "state": "recovering", "cap": min(row.daily_posts, 1)}
        row.notice, row.notice_code = None, None
    try:
        _check(db, user, row)
    except ApiError:
        db.rollback()  # nothing of a refused change stays on the session
        raise
    db.commit()
    return row


def delete_channel(db: Session, user: User, channel_row_id: str) -> None:
    """Stops watching the channel and forgets its queue. Posts already handed to a platform are the publish runner's:
    they stay in the customer's posts, where they can be canceled."""
    _forget(db, AutopilotChannel.id == get_channel(db, user, channel_row_id).id)
    db.commit()


def forget_user(db: Session, user_id: str) -> None:
    """Account deletion: every watched channel, its uploads and its queue. Flushes; the caller commits."""
    _forget(db, AutopilotChannel.user_id == user_id)


def _forget(db: Session, which) -> None:
    ids = [i for (i,) in db.query(AutopilotChannel.id).filter(which)]
    for model in (AutopilotItem, AutopilotVideo):
        db.query(model).filter(model.channel_row_id.in_(ids or ["-"])).delete(synchronize_session=False)
    db.query(AutopilotChannel).filter(AutopilotChannel.id.in_(ids or ["-"])).delete(synchronize_session=False)
    db.flush()


# ---- posting state ----------------------------------------------------------------------------------------------

def posting_state(db: Session, user: User) -> dict:
    """Where Autopilot can post for this user right now, in one plain sentence. Never claims a post it can't make."""
    from ..publish import service as publish

    platforms = [p for p in publish.enabled_for(user) if publish.configured(p)]
    if not platforms:
        return {"on": False, "code": "posting_off", "platforms": [],
                "message": "Posting turns on when YouTube approves us. Until then Autopilot makes your Shorts and "
                           "queues them: download them from the queue and post them yourself."}
    conns = [c for c in publish.list_connections(db, user) if c.status == "active" and c.platform in platforms]
    labels = [publish.LABELS[p] for p in platforms]
    if not conns:
        return {"on": False, "code": "no_account", "platforms": labels,
                "message": f"Connect an account in Settings to post ({', '.join(labels)})."}
    return {"on": True, "code": "on", "platforms": labels,
            "accounts": [{"id": c.id, "platform": c.platform, "name": c.account_name} for c in conns],
            "message": "Autopilot posts to " + ", ".join(sorted({publish.LABELS[c.platform] for c in conns})) + "."}


# ---- views ------------------------------------------------------------------------------------------------------

def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def status_words(row: AutopilotChannel) -> str:
    """The channel's state in plain words, for the page and the API."""
    if not row.enabled:
        return row.notice or "Autopilot is off for this channel."
    brain = row.brain or {}
    state = brain.get("state")
    if not state:
        return "Watching for your next upload."
    words = STATE_WORDS.get(state, state)
    return f"{words}. {brain.get('reason', '')}".strip()


def channel_view(db: Session, row: AutopilotChannel) -> dict:
    counts = dict(db.query(AutopilotItem.status, func.count(AutopilotItem.id))
                  .filter(AutopilotItem.channel_row_id == row.id).group_by(AutopilotItem.status).all())
    nxt = (db.query(AutopilotItem.slot_at).filter(AutopilotItem.channel_row_id == row.id,
                                                  AutopilotItem.status == "queued", AutopilotItem.slot_at.is_not(None))
           .order_by(AutopilotItem.slot_at).limit(1).scalar())
    brain = row.brain or {}
    memory = row.memory or {}
    return {"id": row.id, "channel_id": row.channel_id, "title": row.title,
            "url": f"https://www.youtube.com/channel/{row.channel_id}", "enabled": bool(row.enabled),
            "options": row.options, "daily_posts": row.daily_posts, "post_times": list(row.post_times or []),
            "made_for_kids": bool(row.made_for_kids),
            "brain": {"state": brain.get("state"), "cap": brain.get("cap"), "reason": brain.get("reason"),
                      "evidence": brain.get("evidence"), "checked_at": brain.get("checked_at")},
            "memory": {"works": memory.get("works", []), "fails": memory.get("fails", []),
                       "skipped_times": memory.get("benched_times", []), "judged": memory.get("judged", 0)},
            "status": status_words(row), "notice": row.notice, "notice_code": row.notice_code,
            "queue": {k: int(v) for k, v in counts.items()}, "next_post_at": _iso(nxt),
            "checked_at": _iso(row.checked_at), "created_at": _iso(row.created_at)}


def overview(db: Session, user: User, country: Optional[str] = None) -> dict:
    rows = (db.query(AutopilotChannel).filter(AutopilotChannel.user_id == user.id)
            .order_by(AutopilotChannel.created_at).all())
    lim = limits(db, user)
    return {"plan": {**lim, "included": lim["channels"] > 0}, "upsell": autopilot_plans(db, country) if not lim["channels"] else [],
            "timezone": schedule.valid_timezone(user.timezone) or "UTC", "posting": posting_state(db, user),
            "youtube": {"connectable": youtube_connectable(user),
                        "channels": [{"channel_id": c.account_id, "name": c.account_name}
                                     for c in owned_channels(db, user)],
                        "message": NOT_LIVE if not youtube_connectable(user) else NOT_YOURS},
            "default_times": list(DEFAULT_TIMES), "channels": [channel_view(db, r) for r in rows]}


def item_view(item: AutopilotItem, clip: Optional[Clip], posting_on: bool) -> dict:
    live = item.status == "queued"
    return {"id": item.id, "channel_id": item.channel_row_id, "clip_id": item.clip_id, "job_id": item.job_id,
            "title": clip.title if clip else "", "duration_s": clip.duration_s if clip else None,
            "thumbnail_url": f"/api/clips/{item.clip_id}/thumbnail", "video_url": f"/api/clips/{item.clip_id}/video",
            "download_url": f"/api/clips/{item.clip_id}/download",
            "status": item.status, "slot_at": _iso(item.slot_at), "pinned": bool(item.pinned),
            "posted_at": _iso(item.posted_at), "views": item.views,
            "remote_url": f"https://www.youtube.com/shorts/{item.remote_id}" if item.remote_id else None,
            "message": item.message, "can_skip": live, "can_edit": live, "can_post_now": live and posting_on}


def queue(db: Session, user: User, *, channel_row_id: Optional[str] = None,
          limit: Optional[int] = 100) -> dict:
    q = db.query(AutopilotItem).filter(AutopilotItem.user_id == user.id)
    if channel_row_id:
        q = q.filter(AutopilotItem.channel_row_id == get_channel(db, user, channel_row_id).id)
    n = 100 if limit is None else int(limit)
    rows = q.order_by(AutopilotItem.created_at.desc()).limit(max(1, min(n, 200))).all()
    clips = {c.id: c for c in db.query(Clip).filter(Clip.id.in_([r.clip_id for r in rows] or ["-"]))}
    on = posting_state(db, user)["on"]
    upcoming = sorted((r for r in rows if r.status == "queued"), key=lambda r: (r.slot_at is None, r.slot_at or r.created_at))
    rest = [r for r in rows if r.status != "queued"]
    return {"items": [item_view(r, clips.get(r.clip_id), on) for r in upcoming + rest]}


# ---- queue actions ----------------------------------------------------------------------------------------------

def get_item(db: Session, user: User, item_id: str) -> AutopilotItem:
    item = db.query(AutopilotItem).filter(AutopilotItem.id == item_id, AutopilotItem.user_id == user.id).one_or_none()
    if item is None:
        raise ApiError(404, "not_found", "Queued Short not found.")
    return item


def _queued(db: Session, item: AutopilotItem, **values) -> None:
    res = db.execute(update(AutopilotItem).where(AutopilotItem.id == item.id, AutopilotItem.status == "queued")
                     .values(**values).execution_options(synchronize_session=False))
    if res.rowcount != 1:
        db.rollback()
        raise ApiError(409, "already_started", "That Short has already gone out or left the queue.")
    db.commit()
    db.refresh(item)


def skip_item(db: Session, user: User, item_id: str) -> AutopilotItem:
    item = get_item(db, user, item_id)
    _queued(db, item, status="skipped", slot_at=None, message="You skipped it.")
    return item


def edit_item(db: Session, user: User, item_id: str, body: ItemPatch) -> AutopilotItem:
    from ..publish.service import _parse_at

    item = get_item(db, user, item_id)
    if item.status != "queued":
        raise ApiError(409, "already_started", "That Short has already gone out or left the queue.")
    at = _parse_at(body.at) if body.at is not None else None
    now = utcnow()
    if body.at is not None and (at is None or at < now - timedelta(minutes=5)):
        raise ApiError(400, "time_in_past", "Pick a time from now on.")
    if at is not None and at > now + timedelta(days=28):
        raise ApiError(400, "time_too_far", "Schedule at most 28 days ahead.")
    if body.title is not None and not body.title.strip():
        raise ApiError(400, "invalid_text", "Give the Short a title.")
    edited = body.title is not None or body.description is not None
    if not edited and at is None:
        return item
    if edited:
        # #183: flush the clip edit without committing; the guarded AutopilotItem update below owns the slot, so
        # if the Short left the queue meanwhile the rollback discards the clip edit with it.
        jobs.update_clip(db, user.id, item.clip_id, title=body.title, description=body.description, commit=False)
    _queued(db, item, **({"slot_at": at, "pinned": True} if at is not None else {"updated_at": now}))
    return item


def post_now(db: Session, user: User, item_id: str) -> AutopilotItem:
    """Posts it at once through the publish runner (every connected account). Refused, never faked, while posting
    is off."""
    from . import runner

    item = get_item(db, user, item_id)
    state = posting_state(db, user)
    if not state["on"]:
        raise ApiError(409, state["code"], state["message"])
    _queued(db, item, slot_at=utcnow(), pinned=True)
    runner.post_item(db, user, item, get_channel(db, user, item.channel_row_id))
    db.refresh(item)
    return item
