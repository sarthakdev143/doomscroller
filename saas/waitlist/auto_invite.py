"""Capacity-paced invites from the waitlist: off unless the owner turns it on.

A viral spike of sign-ups must not land all at once on one laptop and a free AI quota. Every
SAAS_AUTO_INVITE_EVERY_MINUTES (20) the web process (scripts/saas_serve.py) invites the next people in line, in the
same order the admin panel's batches use (place in line: join order, moved up by counted referrals), skipping flagged
entries and addresses that are invalid or disposable, but only while every gate holds:

* the render queue (jobs queued plus running) is under `max_queue`;
* the AI is healthy: the clipper's capacity tracker has a model free, and fewer than `max_ai_failures` failed AI calls
  happened in the last hour (`ai_capacity_ok`);
* at most `per_run` this run and `daily_cap` in any 24 hours (counted from this job's own invite batches).

Modes (SAAS_AUTO_INVITE=off|dry_run|on, default off; the admin panel's Waitlist page overrides it and the caps, kept in
auto_invite_config): `dry_run` evaluates everything and records whom it would invite without touching anyone; `on`
invites them through saas.waitlist.service.invite (an email when this server sends mail; either way the website's
status page shows them they are in, saas/waitlist/site_status.py). Every run is recorded in auto_invite_runs.

Never twice: only `confirmed` entries that never had an invite code are picked, and each is claimed with a conditional
UPDATE, so a manual batch or a second process running at the same moment cannot invite the same person again.
"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Optional

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import func, select, update

from ..common import utcnow

log = logging.getLogger("saas.waitlist.auto_invite")

MODES = ("off", "dry_run", "on")
ACTOR = "auto-invite"  # InviteBatch.created_by for this job's batches
LIMITS = {"daily_cap": (0, 1000), "per_run": (1, 100), "max_queue": (1, 1000), "max_ai_failures": (1, 1000)}
KEEP_RUNS_DAYS = 30


class AutoInviteSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SAAS_AUTO_INVITE_",
                                      env_file=os.environ.get("SAAS_ENV_FILE", ".env.saas") or None,
                                      env_file_encoding="utf-8", extra="ignore", populate_by_name=True)

    mode: str = Field("off", validation_alias=AliasChoices("SAAS_AUTO_INVITE", "SAAS_AUTO_INVITE_MODE"))
    daily_cap: int = 20
    per_run: int = 5
    max_queue: int = 3  # hold while this many jobs are queued or rendering
    max_ai_failures: int = 3  # hold after this many failed AI calls in the last hour
    every_minutes: float = 20.0


auto_settings = AutoInviteSettings()
_run_lock = threading.Lock()


@dataclass
class Config:
    mode: str
    daily_cap: int
    per_run: int
    max_queue: int
    max_ai_failures: int


def _clamp(name: str, value) -> int:
    lo, hi = LIMITS[name]
    return max(lo, min(hi, int(value)))


def _mode(value) -> str:
    v = str(value or "").strip().lower().replace("-", "_")
    return v if v in MODES else "off"


def config(db) -> Config:
    """The admin panel's choices where it made one, else the SAAS_AUTO_INVITE* defaults."""
    from ..models.waitlist import AutoInviteConfig

    try:
        row = db.get(AutoInviteConfig, "auto")
    except Exception:  # a database from before this table: init_db makes it at the next start
        db.rollback()
        row = None

    def pick(name):
        v = getattr(row, name, None) if row is not None else None
        return getattr(auto_settings, name) if v is None else v

    return Config(mode=_mode(pick("mode")), **{k: _clamp(k, pick(k)) for k in LIMITS})


def save_config(db, data: dict, actor_id: Optional[str]) -> Config:
    """Apply the admin card's form. Raises ValueError with a sentence for the admin on a bad value."""
    from ..models.waitlist import AutoInviteConfig

    row = db.get(AutoInviteConfig, "auto") or AutoInviteConfig(id="auto")
    if "mode" in data:
        mode = str(data["mode"] or "").strip().lower().replace("-", "_")
        if mode not in MODES:
            raise ValueError("Mode must be off, dry run or on.")
        row.mode = mode
    for name, (lo, hi) in LIMITS.items():
        if name in data and str(data[name]).strip() != "":
            try:
                v = int(str(data[name]).strip())
            except ValueError:
                raise ValueError(f"{name.replace('_', ' ')} must be a whole number.")
            if not lo <= v <= hi:
                raise ValueError(f"{name.replace('_', ' ')} must be between {lo} and {hi}.")
            setattr(row, name, v)
    row.updated_at, row.updated_by = utcnow(), actor_id
    db.add(row)
    db.commit()
    return config(db)


# ---- the gates ----------------------------------------------------------------------------------------------------
def render_load(db) -> int:
    """Jobs queued plus running (fetching, transcribing, selecting, rendering)."""
    from ..models.jobs import ACTIVE_STATUSES, Job

    return int(db.execute(select(func.count(Job.id)).where(Job.status.in_(ACTIVE_STATUSES))).scalar_one())


def recent_ai_failures(db, now: Optional[datetime] = None, hours: float = 1.0) -> int:
    """Failed AI calls (busy, rate-limited, refused) in jobs that finished in the last `hours`, from each job's cost
    meter (app.clipper.metering: meter["llm"][provider:model]["failed"]). Workers are separate processes, so the
    database is the one place they all report to."""
    from ..models.jobs import Job

    since = (now or utcnow()) - timedelta(hours=hours)
    failed = 0
    for (meter,) in db.execute(select(Job.meter).where(Job.finished_at.is_not(None), Job.finished_at >= since)):
        for bucket in ((meter or {}).get("llm") or {}).values():
            try:
                failed += int(float((bucket or {}).get("failed") or 0))
            except (TypeError, ValueError, AttributeError):
                continue
    return failed


def ai_capacity_ok(db, cfg: Config, now: Optional[datetime] = None) -> tuple[bool, str, dict]:
    """Is there AI capacity for more people? -> (ok, reason when not, signals for the record).

    Two signals: the clipper's per-model capacity tracker (every model it may use at its rate limit, shared by the
    workers through a file; engine.ai_wait), then the failed AI calls in jobs that finished in the last hour. The
    second fails closed: if it cannot be read, nobody is invited.
    """
    from ..jobs.engine import get_engine

    wait = get_engine().ai_wait()
    if wait > 0:
        return False, f"AI at capacity for about {max(1, round(wait / 60))} min", {"ai_wait_s": round(wait)}
    try:
        failures = recent_ai_failures(db, now)
    except Exception as exc:
        db.rollback()
        return False, f"AI signal unreadable ({type(exc).__name__})", {"ai_failures": None}
    if failures >= cfg.max_ai_failures:
        return False, f"{failures} failed AI calls in the last hour (limit {cfg.max_ai_failures})", {"ai_failures": failures}
    return True, "", {"ai_failures": failures}


def used_today(db, mode: str, now: Optional[datetime] = None) -> int:
    """Invites this job made in the last 24 hours (on), or would have made (dry_run)."""
    from ..models.waitlist import AutoInviteRun, InviteBatch

    since = (now or utcnow()) - timedelta(hours=24)
    if mode == "on":
        q = select(func.coalesce(func.sum(InviteBatch.invited), 0)).where(
            InviteBatch.created_by == ACTOR, InviteBatch.created_at >= since)
    else:
        q = select(func.coalesce(func.sum(AutoInviteRun.count), 0)).where(
            AutoInviteRun.mode == "dry_run", AutoInviteRun.decision == "would_invite", AutoInviteRun.at >= since)
    return int(db.execute(q).scalar_one())


def _valid(email: str) -> bool:
    from ..auth import service as auth_service
    from ..auth.errors import ApiError
    from ..security import disposable

    try:
        auth_service.normalise_email(email)
    except ApiError:
        return False
    return not disposable.is_disposable(email)


def next_in_line(db, n: int) -> tuple[list, int]:
    """The next `n` people an invite would go to, and how many invalid addresses were passed over to find them."""
    from ..models.waitlist import WaitlistEntry
    from . import service as wl

    picks, skipped = [], 0
    if n <= 0:
        return picks, skipped
    rows = db.execute(select(WaitlistEntry).where(
        WaitlistEntry.status.in_(wl.WAITING), WaitlistEntry.flagged.is_(False), WaitlistEntry.invite_code.is_(None))
        .order_by(WaitlistEntry.rank_key, WaitlistEntry.seq).limit(n * 4 + 20)).scalars()
    for e in rows:
        if not _valid(e.email):
            skipped += 1
            continue
        picks.append(e)
        if len(picks) >= n:
            break
    return picks, skipped


# ---- one run ------------------------------------------------------------------------------------------------------
def _record(db, *, mode: str, decision: str, reason: str = "", picked=(), signals=None, batch_id=None) -> dict:
    from ..models.waitlist import AutoInviteRun

    now = utcnow()
    run = AutoInviteRun(at=now, mode=mode, decision=decision, reason=(reason or None) and reason[:300],
                        count=len(picked), picked=[{"id": e.id, "email": e.email} for e in picked] or None,
                        signals=signals or None, batch_id=batch_id)
    db.add(run)
    db.query(AutoInviteRun).filter(AutoInviteRun.at < now - timedelta(days=KEEP_RUNS_DAYS)).delete(
        synchronize_session=False)
    db.commit()
    return {"mode": mode, "decision": decision, "reason": reason, "count": len(picked),
            "picked": [e.email for e in picked], "signals": signals or {}, "batch": batch_id}


def run_once(*, mode: Optional[str] = None, now: Optional[datetime] = None) -> dict:
    """One pass. Never raises; returns what it decided."""
    from ..db import SessionLocal

    if not _run_lock.acquire(blocking=False):
        return {"skipped": "already running"}
    db = SessionLocal()
    try:
        return _run(db, mode=mode, now=now)
    except Exception as exc:  # type only: a database error's message can quote an email
        db.rollback()
        log.warning("auto-invite run failed: %s", type(exc).__name__)
        return {"error": f"auto-invite failed ({type(exc).__name__})"}
    finally:
        db.close()
        _run_lock.release()


def _run(db, *, mode: Optional[str], now: Optional[datetime]) -> dict:
    from ..models.waitlist import InviteBatch, WaitlistEntry
    from . import service as wl

    cfg = config(db)
    mode = _mode(mode or cfg.mode)
    if mode == "off":
        return {"mode": "off", "skipped": "off"}
    used = used_today(db, mode, now)
    signals = {"render_queue": render_load(db), "daily_used": used, "daily_cap": cfg.daily_cap}
    held = []
    if signals["render_queue"] >= cfg.max_queue:
        held.append(f"render queue {signals['render_queue']} (limit {cfg.max_queue})")
    ai_ok, ai_why, ai_signals = ai_capacity_ok(db, cfg, now)
    signals.update(ai_signals)
    if not ai_ok:
        held.append(ai_why)
    room = min(cfg.per_run, cfg.daily_cap - used)
    if room <= 0:
        held.append(f"daily cap reached ({used} of {cfg.daily_cap} in 24 h)")
    if held:
        return _record(db, mode=mode, decision="held", reason="; ".join(held), signals=signals)
    picks, skipped = next_in_line(db, room)
    signals["skipped_invalid"] = skipped
    if not picks:
        return _record(db, mode=mode, decision="idle", reason="nobody waiting", signals=signals)
    if mode == "dry_run":
        return _record(db, mode=mode, decision="would_invite", picked=picks, signals=signals)

    batch = InviteBatch(created_by=ACTOR, requested=len(picks), invited=0, note="auto-invite", created_at=utcnow())
    db.add(batch)
    db.commit()
    invited = []
    for e in picks:
        # The claim: only a row still waiting and never invited moves, so nobody is invited twice.
        claimed = db.execute(update(WaitlistEntry).where(
            WaitlistEntry.id == e.id, WaitlistEntry.status.in_(wl.WAITING), WaitlistEntry.invite_code.is_(None),
            WaitlistEntry.flagged.is_(False)).values(status="invited").execution_options(synchronize_session=False))
        if claimed.rowcount != 1:
            db.rollback()
            continue
        db.refresh(e)
        wl.invite(db, e, batch_id=batch.id)
        batch.invited += 1
        db.commit()
        invited.append(e)
    out = _record(db, mode=mode, decision="invited", picked=invited, signals=signals, batch_id=batch.id)
    log.info("auto-invite: invited %d (%d in 24 h of %d)", len(invited), used + len(invited), cfg.daily_cap)
    return out


def run_forever(stop: threading.Event) -> None:
    """Started by scripts/saas_serve.py. Off is checked each round, so the admin card's switch needs no restart."""
    if stop.wait(60):
        return
    while not stop.is_set():
        try:
            out = run_once()
            if out.get("decision") == "invited" and out.get("count"):
                print(f"[saas] auto-invite: invited {out['count']} from the waitlist", flush=True)
            elif out.get("error"):
                print(f"[saas] auto-invite: {out['error']}", flush=True)
        except Exception as exc:
            print(f"[saas] auto-invite loop error: {type(exc).__name__}", flush=True)
        stop.wait(max(5.0, min(120.0, float(auto_settings.every_minutes))) * 60)


# ---- the admin card -----------------------------------------------------------------------------------------------
def overview(db, now: Optional[datetime] = None) -> dict:
    """For the admin card: settings, today's count, the live signals, the next people in line and the last runs."""
    from ..models.waitlist import AutoInviteRun

    cfg = config(db)
    ok, why, ai = ai_capacity_ok(db, cfg, now)
    upcoming, skipped = next_in_line(db, 5)
    runs = db.execute(select(AutoInviteRun).order_by(AutoInviteRun.at.desc()).limit(6)).scalars().all()
    return {"config": asdict(cfg), "modes": MODES, "env_mode": _mode(auto_settings.mode),
            "used": used_today(db, cfg.mode if cfg.mode != "off" else "on", now),
            "render_queue": render_load(db), "ai_failures": ai.get("ai_failures"), "ai_ok": ok, "ai_reason": why,
            "next": [{"id": e.id, "email": e.email, "position": None} for e in upcoming], "skipped_invalid": skipped,
            "runs": runs, "every_minutes": auto_settings.every_minutes}
