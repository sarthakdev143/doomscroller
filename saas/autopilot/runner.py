"""The Autopilot loop: a thread in the web process (scripts/saas_serve.py), one round a minute.

For each channel that is on, a round:
1. reads the channel's RSS feed (every POLL_MINUTES): new uploads become `autopilot_videos` rows (unique per channel,
   so a restart or a second read never makes a second row), and the Shorts it posted get their view counts;
2. moves finished jobs' Shorts into the queue and the posts it handed to the publish runner forward;
3. asks the channel brain (app.growth.brain, the owner pipeline's own) how hard to post from the views, and learns
   what worked (posting time, length) once enough Shorts are judged;
4. plans every queued Short a slot in the customer's posting times, within the brain's daily cap and gap;
5. posts what is due through saas.publish (only platforms that are on, never a pretend post), or marks it held for
   the customer to post by hand while posting is off;
6. starts at most one normal Shorts job per channel (`via="autopilot"`), only when the queue holds less than a day's
   posts and the AI has capacity: never more jobs than the posting needs.

Credits are the jobs' own rules: a job reserves, settles or releases as any job does (a failed job costs nothing).
When the balance can't start a job, the channel says so in one sentence and the video waits for the next round.
"""
from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Iterator, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.growth import brain

from ..auth.errors import ApiError
from ..billing import ledger
from ..common import utcnow
from ..db import SessionLocal
from ..jobs import schedule
from ..jobs import service as jobs
from ..models.autopilot import AutopilotChannel, AutopilotItem, AutopilotVideo
from ..models.core import User
from ..models.jobs import Clip, Job
from ..models.publish import FINAL_POST_STATUSES, PublishConnection, PublishPost
from . import feed, service

log = logging.getLogger("saas.autopilot")

POLL = timedelta(minutes=15)
JUDGE_AFTER = timedelta(hours=48)  # a Short's views are judged once the feed has had two days to test it
MEMORY_EVERY = timedelta(hours=6)
MEMORY_MIN = 8  # judged Shorts before the model is asked what worked
FACTORS = ("time", "length")
MAX_AGE = timedelta(days=7)  # an upload older than this when first seen is not clipped
STARTING_STALE = timedelta(minutes=10)
CREDITS_NOTICE = ("You're out of minutes, so Autopilot stopped making Shorts. Shorts already in the queue still go "
                  "out; add minutes on the Billing page and it picks up your next upload.")


@dataclass
class Result:
    """One judged Short, in the shape app.growth.brain reads."""
    published_at: datetime
    views: int
    shorts_feed_share: Optional[float] = None
    engaged_rate: Optional[float] = None


def watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def _notice(ch: AutopilotChannel, code: Optional[str], text: Optional[str] = None) -> None:
    ch.notice, ch.notice_code = text, code


def _clear(ch: AutopilotChannel, code: str) -> None:
    if ch.notice_code == code:
        _notice(ch, None)


def _items(db: Session, ch: AutopilotChannel, *statuses: str) -> list[AutopilotItem]:
    q = db.query(AutopilotItem).filter(AutopilotItem.channel_row_id == ch.id)
    if statuses:
        q = q.filter(AutopilotItem.status.in_(statuses))
    return q.order_by(AutopilotItem.created_at, AutopilotItem.id).all()


def _cap(ch: AutopilotChannel) -> int:
    brain_state = ch.brain if isinstance(ch.brain, dict) else {}
    try:
        cap = int(brain_state.get("cap"))
    except (TypeError, ValueError, OverflowError):
        return ch.daily_posts
    return min(ch.daily_posts, cap) if cap >= 0 else ch.daily_posts


# ---- 0. the plan still allows it ------------------------------------------------------------------------------

def _allowed(db: Session, ch: AutopilotChannel, user: Optional[User]) -> bool:
    if user is None or user.status != "active":
        ch.enabled = False
        return False
    lim = service.limits(db, user)
    on = (db.query(AutopilotChannel.id).filter(AutopilotChannel.user_id == user.id, AutopilotChannel.enabled)
          .order_by(AutopilotChannel.created_at, AutopilotChannel.id).all())
    if lim["channels"] <= 0 or [r.id for r in on].index(ch.id) >= lim["channels"]:
        ch.enabled = False
        _notice(ch, "plan", "Your plan no longer includes Autopilot on this channel, so it is off. Choose a plan with "
                            "Autopilot on the Billing page to turn it back on.")
        return False
    if not service.owns(db, user, ch.channel_id):
        ch.enabled = False
        _notice(ch, "not_yours", "Autopilot paused: this channel's YouTube connection was removed or now belongs to "
                                 "another channel. Connect this channel's YouTube account again, then turn Autopilot "
                                 "back on.")
        return False
    if ch.daily_posts > lim["daily_posts"]:
        ch.daily_posts = lim["daily_posts"]
    return True


# ---- 1. the feed ----------------------------------------------------------------------------------------------

def poll(db: Session, ch: AutopilotChannel, now: datetime) -> int:
    """Read the feed when due. Returns how many new uploads it found."""
    if ch.checked_at is not None and now - ch.checked_at < POLL:
        return 0
    ch.checked_at = now
    try:
        info = feed.read(ch.channel_id)
    except feed.FeedError as exc:
        log.info("autopilot feed %s: %s", ch.id, exc)
        return 0
    known = {v for (v,) in db.query(AutopilotVideo.video_id).filter(AutopilotVideo.channel_row_id == ch.id)}
    ours = {i.remote_id: i for i in _items(db, ch) if i.remote_id}
    found = 0
    for e in info["entries"]:
        if e["video_id"] in ours:
            if e["views"] is not None:
                ours[e["video_id"]].views = e["views"]
            continue
        if e["video_id"] in known:
            continue
        fresh = ch.seeded and (e["published_at"] is None or now - e["published_at"] <= MAX_AGE)
        db.add(AutopilotVideo(channel_row_id=ch.id, user_id=ch.user_id, video_id=e["video_id"], title=e["title"],
                              published_at=e["published_at"], status="new" if fresh else "seen"))
        known.add(e["video_id"])
        found += int(fresh)
    if info["title"]:
        ch.title = info["title"]
    ch.seeded = True  # what was there when Autopilot first looked is the baseline, never clipped
    return found


# ---- 2. jobs and posts move forward ---------------------------------------------------------------------------

def recover(db: Session, ch: AutopilotChannel, now: datetime) -> None:
    """A round that died between claiming a video and recording its job: find the job, else let it be tried again."""
    for v in db.query(AutopilotVideo).filter(AutopilotVideo.channel_row_id == ch.id,
                                             AutopilotVideo.status == "starting",
                                             AutopilotVideo.updated_at < now - STARTING_STALE).all():
        job = (db.query(Job).filter(Job.user_id == ch.user_id, Job.via == "autopilot",
                                    Job.source_url.contains(v.video_id)).order_by(Job.created_at.desc()).first())
        v.status, v.job_id = ("job", job.id) if job else ("new", None)


def sync_jobs(db: Session, ch: AutopilotChannel) -> None:
    for v in db.query(AutopilotVideo).filter(AutopilotVideo.channel_row_id == ch.id,
                                             AutopilotVideo.status == "job").all():
        job = db.get(Job, v.job_id) if v.job_id else None
        if job is None:
            v.status, v.message = "failed", "Its job is gone."
        elif job.status == "done":
            have = {c for (c,) in db.query(AutopilotItem.clip_id).filter(AutopilotItem.job_id == job.id)}
            clips = (db.query(Clip).filter(Clip.job_id == job.id, Clip.user_id == ch.user_id, Clip.primary_id.is_(None),
                                           Clip.deleted_at.is_(None)).order_by(Clip.idx).all())
            for c in clips:
                if c.id not in have:
                    db.add(AutopilotItem(channel_row_id=ch.id, user_id=ch.user_id, clip_id=c.id, job_id=job.id))
            v.status = "done"
            v.message = None if clips else "This video had no moments worth a Short."
            if any("balance covered" in str(n) for n in job.notes or []):
                _notice(ch, "credits", CREDITS_NOTICE)
        elif job.status in ("failed", "canceled"):
            v.status = "failed"
            v.message = f"{job.error_message or 'The job did not finish.'} It used no minutes."
    db.flush()  # the session doesn't autoflush: the planner must see the new queue rows


POSTING_STUCK_AFTER = timedelta(hours=2)  # B-S2: a claim older than this with nothing to show is reset


def sync_posts(db: Session, ch: AutopilotChannel) -> None:
    for item in _items(db, ch, "posting", "posted"):
        if item.status == "posted" and item.remote_id:
            continue
        posts = db.query(PublishPost).filter(PublishPost.id.in_(item.post_ids or ["-"]),
                                             PublishPost.user_id == ch.user_id).all()
        live = [p for p in posts if p.status == "published"]
        youtube = next((p for p in live if p.platform == "youtube" and p.remote_id), None)
        if youtube is not None:
            item.remote_id = youtube.remote_id[:40]
        if live:
            item.status = "posted"
            item.posted_at = item.posted_at or min(p.published_at or utcnow() for p in live)
            item.message = None
        elif posts and all(p.status in FINAL_POST_STATUSES for p in posts):
            item.status = "failed"
            item.message = next((p.error_message for p in posts if p.error_message), "Posting didn't go through.")
        elif item.status == "posting" and not posts and item.updated_at is not None \
                and item.updated_at <= utcnow() - POSTING_STUCK_AFTER:
            # B-S2: post_item claims (commits "posting") BEFORE creating posts; a crash between
            # the claim and the final commit strands the item here forever. Reset it to queued
            # so the next round retries (create_post's dedupe makes a double-post impossible).
            item.status = "queued"
            item.slot_at = None
            item.message = "Posting was interrupted; it will be tried again."


# ---- 3. the brain ---------------------------------------------------------------------------------------------

def _judged(db: Session, ch: AutopilotChannel, now: datetime) -> list[tuple[AutopilotItem, Optional[Clip]]]:
    rows = [i for i in _items(db, ch, "posted")
            if i.views is not None and i.posted_at is not None and i.posted_at <= now - JUDGE_AFTER]
    clips = {c.id: c for c in db.query(Clip).filter(Clip.id.in_([i.clip_id for i in rows] or ["-"]))}
    return [(i, clips.get(i.clip_id)) for i in rows]


def think(db: Session, ch: AutopilotChannel, now: datetime, tz: ZoneInfo) -> None:
    judged = _judged(db, ch, now)
    verdict = brain.assess_health([Result(i.posted_at, int(i.views)) for i, _ in judged], ch.daily_posts,
                                  ch.resumed_at)
    before = ch.brain.get("state") if isinstance(ch.brain, dict) else None
    ch.brain = {**verdict, "checked_at": now.isoformat()}
    if verdict["state"] == "flatlined" and before != "flatlined":
        _notice(ch, "flatlined", "Views flatlined: " + verdict["reason"] + " Autopilot paused posting; your Shorts stay "
                                 "in the queue. Press Resume when you want it to try again.")
    elif verdict["state"] != "flatlined":
        _clear(ch, "flatlined")
    memory = ch.memory if isinstance(ch.memory, dict) else {}
    last = None
    if isinstance(memory.get("at"), str):
        try:
            last = datetime.fromisoformat(memory["at"])
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            last = None
    check_now = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    if len(judged) >= MEMORY_MIN and (last is None or check_now - last >= MEMORY_EVERY):
        ch.memory = remember(judged, tz, now)


def remember(judged: list, tz: ZoneInfo, now: datetime) -> dict:
    """What worked, from the channel's own judged Shorts: the owner pipeline's model over posting time and length."""
    from app.growth import model  # numpy: only here, in the background thread, once there is something to learn

    first = min(i.posted_at for i, _ in judged)
    obs = [model.Observation(arms={"time": (i.slot_at or i.posted_at).astimezone(tz).strftime("%H:%M"),
                                   "length": "up to 30 s" if c is not None and c.duration_s <= 30 else "over 30 s"},
                             reward=math.log1p(max(0, int(i.views))),
                             day=(i.posted_at - first).total_seconds() / 86400)
           for i, c in judged]
    summary = model.Model(obs).summary()
    learned = brain.lessons(summary, FACTORS)
    benched = brain.benched_arms(summary, ("time",))
    return {**learned, "benched_times": sorted(benched.get("time", ())), "judged": len(judged), "at": now.isoformat()}


# ---- 4. the calendar ------------------------------------------------------------------------------------------

def _free_slots(times: list[str], cap: int, gap: timedelta, taken: dict, tz: ZoneInfo,
                now: datetime) -> Iterator[datetime]:
    day = now.astimezone(tz).date()
    for _ in range(60):
        used = list(taken.get(day, []))
        for hhmm in times:
            if len(used) >= cap:
                break
            h, m = (int(x) for x in hhmm.split(":"))
            local = datetime.combine(day, time(h, m), tzinfo=tz)
            if local <= now or any(abs(local - u) < gap for u in used):
                continue
            used.append(local)
            yield local
        day += timedelta(days=1)


def plan(db: Session, ch: AutopilotChannel, tz: ZoneInfo, now: datetime) -> None:
    """Every queued Short the customer didn't time gets the next free posting time, at most the brain's cap a day and
    its gap apart. A posting time the memory benched is skipped while others remain. Cap 0 (paused): no times."""
    cap = _cap(ch)
    brain_state = ch.brain if isinstance(ch.brain, dict) else {}
    try:
        gap = timedelta(minutes=max(0, int(brain_state.get("gap_minutes") or 0)))
    except (TypeError, ValueError, OverflowError):
        gap = timedelta(0)
    memory = ch.memory if isinstance(ch.memory, dict) else {}
    raw_benched = memory.get("benched_times")
    benched = {t for t in raw_benched if isinstance(t, str)} \
        if isinstance(raw_benched, (list, tuple, set)) else set()
    times = [t for t in sorted(ch.post_times or []) if t not in benched] or sorted(ch.post_times or [])
    items = _items(db, ch)
    if cap <= 0:  # paused: nothing the brain timed goes out
        for i in items:
            if i.status == "queued" and not i.pinned:
                i.slot_at = None
        return
    due = {i.id for i in items if i.status == "queued" and i.slot_at is not None and i.slot_at <= now}
    taken: dict = {}
    for i in items:
        if i.slot_at is not None and (i.status in ("posting", "posted", "held") or (i.status == "queued" and (i.pinned or i.id in due))):
            local = i.slot_at.astimezone(tz)
            taken.setdefault(local.date(), []).append(local)
    slots = _free_slots(times, cap, gap, taken, tz, now) if times else iter(())
    for i in items:
        if i.status == "queued" and not i.pinned and i.id not in due:
            nxt = next(slots, None)
            i.slot_at = nxt.astimezone(now.tzinfo) if nxt else None


# ---- 5. posting -----------------------------------------------------------------------------------------------

def post_item(db: Session, user: User, item: AutopilotItem, ch: AutopilotChannel) -> None:
    """Hand one Short to the publish runner for every connected account on a platform that is on."""
    from ..publish import service as publish

    state = service.posting_state(db, user)
    # On YouTube a channel's Shorts go to that channel only, never to another channel the customer connected.
    elsewhere = {c.id for c in db.query(PublishConnection).filter(
        PublishConnection.user_id == user.id, PublishConnection.platform == "youtube",
        PublishConnection.account_id != ch.channel_id)}
    accounts = [a for a in state.get("accounts", []) if a["id"] not in elsewhere]
    held = state["message"] if not state["on"] else (
        "Connect this channel's YouTube account in Settings to post, or download it and post it yourself.")
    # Claimed by one guarded UPDATE: the round and a "Post now" racing on the same Short never both hand it off (the
    # loser's already_posted would otherwise mark a published Short failed).
    claimed = db.execute(update(AutopilotItem).where(AutopilotItem.id == item.id, AutopilotItem.status == "queued")
                         .values(status="posting" if accounts else "held", message=None if accounts else held)
                         .execution_options(synchronize_session=False))
    db.commit()  # create_post commits (and rolls back on a clash): nothing of ours may be pending across it
    db.refresh(item)
    if claimed.rowcount != 1 or not accounts:
        return
    made, errors = [], []
    for acct in accounts:
        opts = ({"privacy": "public", "made_for_kids": bool(ch.made_for_kids), "guidelines": True}
                if acct["platform"] == "youtube" else {})
        try:
            post = publish.create_post(db, user, clip_id=item.clip_id, connection_id=acct["id"], options=opts,
                                       mode="inbox", via="autopilot")
            made.append(post.id)
        except ApiError as exc:
            errors.append(exc.message)
    db.refresh(item)
    item.post_ids = list(item.post_ids or []) + made
    item.status = "posting" if made else "failed"
    item.message = " ".join(errors) or None
    db.commit()


def post_due(db: Session, ch: AutopilotChannel, user: User, now: datetime) -> int:
    n = 0
    for item in _items(db, ch, "queued"):
        clip = db.get(Clip, item.clip_id)
        if clip is None or clip.deleted_at is not None:  # leaves at once: it must not hold a time or a queue place
            item.status, item.slot_at, item.message = "failed", None, "The Short was deleted before its time."
            continue
        if item.slot_at is None or item.slot_at > now:
            continue
        post_item(db, user, item, ch)
        n += 1
    return n


# ---- 6. making Shorts -----------------------------------------------------------------------------------------

def _ai_busy() -> bool:
    from ..jobs.engine import get_engine

    try:
        return get_engine().ai_wait() > 0
    except Exception:
        return False


def _credit_fundable(db: Session, user_id: str, credits: int) -> bool:
    """Whether the current paid balance or free meters could start a job needing `credits`."""
    if ledger.balance(db, user_id) >= credits:
        return True
    free_m, free_s = ledger.free_balance(db, user_id)
    return free_m >= credits and free_s >= 1


def start_job(db: Session, ch: AutopilotChannel, user: User) -> Optional[str]:
    """At most one job a channel at a time, and only while the queue holds less than a day's posts."""
    cap = _cap(ch)
    if cap <= 0 or not ch.enabled:
        return None
    busy = db.query(AutopilotVideo.id).filter(AutopilotVideo.channel_row_id == ch.id,
                                              AutopilotVideo.status.in_(("starting", "job"))).first()
    if busy is not None or len(_items(db, ch, "queued")) >= cap:
        return None
    v = (db.query(AutopilotVideo).filter(AutopilotVideo.channel_row_id == ch.id, AutopilotVideo.status == "new")
         .order_by(AutopilotVideo.published_at.desc(), AutopilotVideo.created_at.desc()).first())
    if v is None or _ai_busy():
        return None
    if v.credits_needed is not None and not _credit_fundable(db, user.id, v.credits_needed):
        return None
    claimed = db.execute(update(AutopilotVideo).where(AutopilotVideo.id == v.id, AutopilotVideo.status == "new")
                         .values(status="starting", updated_at=utcnow()).execution_options(synchronize_session=False))
    db.commit()
    if claimed.rowcount != 1:
        return None
    if feed.is_short(v.video_id):
        db.refresh(v)
        v.status, v.message = "skipped", "A Short already: Autopilot clips your longer uploads."
        db.commit()
        return None
    options = {**(ch.options or {}), "output": "shorts"}
    try:
        job = jobs.create_job(db, user, source_url=watch_url(v.video_id), options=options, via="autopilot")
    except ApiError as exc:
        db.rollback()
        db.refresh(v)
        db.refresh(ch)
        if exc.code == "insufficient_credits":
            v.status = "new"
            v.credits_needed = exc.extra.get("needed")
            _notice(ch, "credits", CREDITS_NOTICE)
        elif exc.code in ("billing_hold", "email_unverified", "account_unavailable"):
            v.status = "new"
            _notice(ch, exc.code, exc.message)
        elif exc.status == 429 or exc.status >= 500:
            v.status = "new"  # too many jobs at once, a daily cap, YouTube busy: the next round tries again
        else:
            v.status, v.message = "failed", exc.message
        db.commit()
        return None
    db.refresh(v)
    db.refresh(ch)
    v.status, v.job_id, v.message, v.credits_needed = "job", job.id, None, None
    _clear(ch, "credits")
    db.commit()
    return job.id


# ---- the round ------------------------------------------------------------------------------------------------

def run_channel(db: Session, ch: AutopilotChannel, now: datetime) -> dict:
    user = db.get(User, ch.user_id)
    if not _allowed(db, ch, user):
        db.commit()
        return {"off": True}
    tz = ZoneInfo(schedule.valid_timezone(user.timezone) or "UTC")
    sync_posts(db, ch)
    found = poll(db, ch, now)
    recover(db, ch, now)
    sync_jobs(db, ch)
    think(db, ch, now, tz)
    plan(db, ch, tz, now)
    db.commit()
    posted = post_due(db, ch, user, now)
    db.commit()
    job = start_job(db, ch, user)
    if job:
        plan(db, ch, tz, now)
    db.commit()
    return {"found": found, "posted": posted, "job": job}


def tick(db: Session, now: Optional[datetime] = None) -> dict:
    now = now or utcnow()
    out = {"channels": 0, "found": 0, "posted": 0, "jobs": 0}
    for (cid,) in db.query(AutopilotChannel.id).filter(AutopilotChannel.enabled).all():
        ch = db.get(AutopilotChannel, cid)
        try:
            res = run_channel(db, ch, now)
        except Exception:  # one channel's trouble never stops the others
            db.rollback()
            log.exception("autopilot round failed for %s", cid)
            continue
        out["channels"] += 1
        out["found"] += res.get("found", 0)
        out["posted"] += res.get("posted", 0)
        out["jobs"] += int(bool(res.get("job")))
    return out


def run_forever(stop: threading.Event, every: float = 60.0) -> None:
    """Started by scripts/saas_serve.py in the web process. With no channel on, a round is one query."""
    if stop.wait(30):
        return
    while not stop.is_set():
        db = SessionLocal()
        try:
            out = tick(db)
            if out["jobs"] or out["posted"]:
                print(f"[saas] autopilot: {out['jobs']} job(s) started, {out['posted']} Short(s) sent", flush=True)
        except Exception as exc:
            print(f"[saas] autopilot loop error: {type(exc).__name__}", flush=True)
        finally:
            db.close()
        stop.wait(every)
