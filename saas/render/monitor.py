"""The GitHub side of remote rendering. One process polls at a time (a lease in the database), every
SAAS_GHA_POLL_S seconds; scripts/saas_serve.py starts it.

Each tick:
1. Every held job (dispatched, running, or waiting for a local fallback): a canceled job is finished as canceled
   (credits released) and its run cancelled; a job that ended or went back to the queue drops its hand-off; the
   others get a fresh heartbeat, so `Worker.recover_stuck` never requeues a job a runner still owns.
2. Per target, one listing of this workflow's recent runs, matched to dispatches by the id in `run-name`. A run
   nobody started within SAAS_GHA_PICKUP_MINUTES is cancelled and the job rendered here; so is one that never
   appeared, ended without reporting, or outlived its deadline. Runs of hand-offs that already ended on our side
   (superseded, fallen back, canceled, refused) are cancelled.
3. Once a minute, each target's queued + in-progress count (`GET /repos/{o}/{r}/actions/runs?status=`), which
   the balancer reads.
"""
from __future__ import annotations

import logging
import os
import socket
import threading
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from ..common import utcnow
from ..db import SessionLocal
from ..models.jobs import FINAL_STATUSES, RUNNING_STATUSES, Job
from ..models.render import HELD, ORPHANED, REMOTE_ACTIVE, TERMINAL, RenderDispatch, RenderLease
from . import dispatcher
from .config import render_settings
from .github import ACTIVE_STATUSES, GitHubError, correlation_of

log = logging.getLogger("saas.render.monitor")

LEASE = "gha-monitor"
APPEAR_S = 180  # a dispatched run that has not shown up in this long never will
COMPLETE_GRACE_S = 90  # a finished run's result request may still be in flight
DEADLINE_SLACK_MIN = 15
ORPHAN_WINDOW_H = 12
OWNER_STALE_MIN = 10  # an owner session whose app has not beaten this long is given up (its runner cancelled)
# A handler in `finishing` does seconds of file work, so 10 min -- the same window OWNER_STALE_MIN and
# `job_stuck_minutes` give a silent owner/worker -- cannot be a live handler; it is a killed one (#345).
FINISHING_STALE_MIN = 10


def _parse_time(value) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


class _NoEngine:
    name = "remote"


def finalizer(sessions: sessionmaker):
    """A Worker used only for its endings (_succeed, _fail, _finish_without_clips, _release_inputs)."""
    from ..jobs.worker import Worker

    return Worker(engine=_NoEngine(), session_factory=sessions, worker_id="render", privileged=True)


def acquire_lease(db: Session, holder: str, ttl_s: int) -> bool:
    now = utcnow()
    until = now + timedelta(seconds=ttl_s)
    if db.get(RenderLease, LEASE) is None:
        try:
            db.add(RenderLease(name=LEASE, holder=holder, expires_at=until))
            db.commit()
            return True
        except IntegrityError:
            db.rollback()
    res = db.execute(update(RenderLease).where(RenderLease.name == LEASE,
                                               (RenderLease.holder == holder) | (RenderLease.expires_at < now))
                     .values(holder=holder, expires_at=until))
    db.commit()
    return res.rowcount == 1


class Monitor:
    def __init__(self, *, sessions: sessionmaker = SessionLocal, holder: Optional[str] = None):
        self.sessions = sessions
        self.holder = holder or f"{socket.gethostname()}:{os.getpid()}:monitor"
        self._capacity_at: Optional[datetime] = None
        self._canceled: dict[int, datetime] = {}  # run id -> when this monitor asked GitHub to cancel it
        self._swept_at: Optional[datetime] = None

    # ---- one tick ---------------------------------------------------------------------------------

    def tick(self) -> dict:
        out = {"held": 0, "fallbacks": 0, "canceled": 0, "runs_canceled": 0, "reaped": 0, "lease": True}
        db = self.sessions()
        try:
            if not acquire_lease(db, self.holder, max(90, 3 * render_settings.gha_poll_s)):
                out["lease"] = False
                return out
            now = utcnow()
            held = db.query(RenderDispatch).filter(RenderDispatch.state.in_(HELD)).all()
            orphans = (db.query(RenderDispatch)
                       .filter(RenderDispatch.state.in_(ORPHANED),
                               RenderDispatch.created_at > now - timedelta(hours=ORPHAN_WINDOW_H),
                               (RenderDispatch.run_status.is_(None)) |
                               (RenderDispatch.run_status.notin_(("completed", "gone")))).all())
            out["held"] = len(held)
            self._reap_finishing(db, now, out)
            live = self._jobs(db, held, out)
            if (live or orphans) and dispatcher.targets():
                self._github(db, live, orphans, out)
            if dispatcher.enabled():
                self._capacity(db)
            self._sweep_owner_spools(db)
        finally:
            db.close()
        return out

    def _sweep_owner_spools(self, db: Session) -> None:
        """Owner sessions' files whose session ended over 6 h ago (the owner's app normally removes them itself)."""
        now = utcnow()
        if self._swept_at and now - self._swept_at < timedelta(hours=1):
            return
        self._swept_at = now
        from ..jobs import storage

        root = storage.root() / "_owner"
        if not root.is_dir():
            return
        for folder in list(root.iterdir())[:500]:
            if not folder.is_dir() or not folder.name.startswith("job_"):
                continue
            d = (db.query(RenderDispatch).filter(RenderDispatch.job_id == folder.name)
                 .order_by(RenderDispatch.created_at.desc()).first())
            if d is not None and d.state not in TERMINAL:
                continue
            try:
                old = now.timestamp() - folder.stat().st_mtime > 6 * 3600
            except OSError:
                continue
            if old:
                storage.remove_tree(folder)

    def _reap_finishing(self, db: Session, now, out: dict) -> None:
        """Give up hand-offs stranded in `finishing` by a killed result handler (#345): the flip to
        `finishing` commits before the file work, and no path but that handler ever leaves the state.
        The job itself was already settled by `recover_stuck`/`_succeed`, so this only ends the dispatch
        row -- guarded by its id, it can never touch the job or a later attempt's dispatch. A handler
        that wakes after losing the race finds its exit UPDATE matching nothing and no-ops."""
        cutoff = now - timedelta(minutes=FINISHING_STALE_MIN)
        stale = (db.query(RenderDispatch)
                 .filter(RenderDispatch.state == "finishing",
                         (RenderDispatch.updated_at.is_(None)) | (RenderDispatch.updated_at < cutoff)).all())
        for d in stale:
            if not dispatcher._guarded(db, d.id, ("finishing",), state="abandoned", finished_at=now,
                                       reason="the result handler stopped (reaped)"):
                continue
            dispatcher.event(db, "abandoned", target=d.target, job_id=d.job_id, dispatch_id=d.id,
                             detail="stranded in finishing; reaped")
            db.commit()
            out["reaped"] += 1
            if d.origin != "owner":  # owner staging is the spool sweep's, and owner hand-offs never finish here
                try:
                    from ..jobs import storage

                    storage.remove_tree(storage.job_dir(d.user_id, d.job_id) / "work" / "gha" / d.id)
                except Exception:
                    log.warning("render monitor: could not remove the staged tree of %s", d.id)

    def _jobs(self, db: Session, held: list[RenderDispatch], out: dict) -> list[RenderDispatch]:
        """Settle hand-offs whose job moved on; heartbeat the rest. Returns the ones still owned by a runner."""
        now = utcnow()
        live = []
        for d in held:
            if d.origin == "owner":  # the owner's app owns the session; it beats while it waits
                if d.owner_seen_at is None or now - d.owner_seen_at > timedelta(minutes=OWNER_STALE_MIN):
                    dispatcher._guarded(db, d.id, HELD, state="abandoned", finished_at=now,
                                        reason="the owner's app stopped waiting")
                    dispatcher.event(db, "abandoned", target=d.target, job_id=d.job_id, dispatch_id=d.id,
                                     detail="owner session went quiet")
                    db.commit()
                elif d.state in REMOTE_ACTIVE:
                    live.append(d)
                continue
            job = db.get(Job, d.job_id)
            if job is None or job.status in FINAL_STATUSES:
                dispatcher._guarded(db, d.id, HELD, state="abandoned", finished_at=now, reason="the job had ended")
                continue
            if job.status == "queued":  # recover_stuck put it back; its next claim starts afresh
                dispatcher._guarded(db, d.id, HELD, state="superseded", finished_at=now, reason="the job was requeued")
                continue
            if job.cancel_requested:
                if dispatcher._guarded(db, d.id, HELD, state="canceled", finished_at=now, reason="canceled"):
                    fin = finalizer(self.sessions)
                    fin._finish_without_clips(d.job_id, "canceled", "canceled", "Canceled.")
                    fin._release_inputs(d.job_id)
                    dispatcher.event(db, "canceled", target=d.target, job_id=d.job_id, dispatch_id=d.id)
                    db.commit()
                    out["canceled"] += 1
                continue
            db.execute(update(Job).where(Job.id == d.job_id, Job.status.in_(RUNNING_STATUSES))
                       .values(heartbeat_at=now))
            db.commit()
            if d.state in REMOTE_ACTIVE:
                live.append(d)
        return live

    def _github(self, db: Session, live: list[RenderDispatch], orphans: list[RenderDispatch], out: dict) -> None:
        gh = dispatcher.github()
        by_target: dict[str, list[RenderDispatch]] = defaultdict(list)
        for d in live + orphans:
            if d.target:
                by_target[d.target].append(d)
        now = utcnow()
        pickup = timedelta(minutes=render_settings.gha_pickup_minutes)
        deadline = pickup + timedelta(minutes=render_settings.gha_run_timeout_minutes + DEADLINE_SLACK_MIN)
        for target, rows in by_target.items():
            since = min(r.created_at for r in rows) - timedelta(minutes=2)
            try:
                runs = gh.list_runs(target, render_settings.gha_workflow, since)
            except GitHubError as exc:
                log.warning("render monitor: listing runs on %s failed: %s", target, exc.message)
                if exc.kind == "rate_limited" or exc.blocks_target:
                    dispatcher.record_failure(db, target, exc)
                runs = None
            by_corr = {}
            for run in runs or []:
                corr = correlation_of(run)
                if corr and corr not in by_corr:
                    by_corr[corr] = run
            for d in rows:
                run = by_corr.get(d.id)
                if run is not None:
                    self._note_run(db, d, run)
                if d.state in REMOTE_ACTIVE:
                    self._judge(db, gh, d, run, listed=runs is not None, now=now, pickup=pickup, deadline=deadline,
                                out=out)
                elif run is not None and run.get("status") != "completed":
                    if self._cancel(db, gh, d, run):
                        out["runs_canceled"] += 1
                elif run is None and runs is not None and now - d.created_at > timedelta(minutes=30):
                    dispatcher._guarded(db, d.id, (d.state,), run_status="gone")

    def _note_run(self, db: Session, d: RenderDispatch, run: dict) -> None:
        values = {"run_status": str(run.get("status") or "")[:20], "run_conclusion": (str(run["conclusion"])[:30]
                                                                                    if run.get("conclusion") else None),
                  "run_seen_at": utcnow()}
        if run.get("id"):
            values["run_id"] = int(run["id"])
        if run.get("html_url"):
            values["run_url"] = str(run["html_url"])[:500]
        db.execute(update(RenderDispatch).where(RenderDispatch.id == d.id).values(**values))
        db.commit()
        for k, v in values.items():
            setattr(d, k, v)

    def _judge(self, db: Session, gh, d: RenderDispatch, run: Optional[dict], *, listed: bool, now, pickup, deadline,
               out: dict) -> None:
        age = now - (d.dispatched_at or d.created_at)
        if d.state == "dispatching" and age < timedelta(minutes=5):
            return  # a worker is in the middle of dispatching it
        if run is None:
            if age > deadline:
                if dispatcher.to_fallback(db, d, "deadline"):
                    out["fallbacks"] += 1
            elif listed and d.started_at is None and age > timedelta(seconds=APPEAR_S):
                if dispatcher.to_fallback(db, d, "run_missing"):
                    out["fallbacks"] += 1
            return
        status = run.get("status")
        if status == "completed":
            ended = _parse_time(run.get("updated_at")) or now
            if now - ended > timedelta(seconds=COMPLETE_GRACE_S):
                if dispatcher.to_fallback(db, d, f"run_{run.get('conclusion') or 'ended'}_without_result"):
                    out["fallbacks"] += 1
            return
        if status in ACTIVE_STATUSES and status != "in_progress" and d.started_at is None and age > pickup:
            self._cancel(db, gh, d, run)
            if dispatcher.to_fallback(db, d, "not_picked_up"):
                out["fallbacks"] += 1
            return
        if age > deadline:
            self._cancel(db, gh, d, run)
            if dispatcher.to_fallback(db, d, "deadline"):
                out["fallbacks"] += 1

    def _cancel(self, db: Session, gh, d: RenderDispatch, run: dict) -> bool:
        run_id = run.get("id") or d.run_id
        if not run_id:
            return False
        now = utcnow()
        asked = self._canceled.get(int(run_id))
        if asked and now - asked < timedelta(minutes=5):
            return False  # GitHub is still stopping it
        self._canceled = {k: v for k, v in self._canceled.items() if now - v < timedelta(hours=1)}
        self._canceled[int(run_id)] = now
        try:
            gh.cancel_run(d.target, int(run_id))
        except GitHubError as exc:
            log.warning("render monitor: cancelling run %s on %s failed: %s", run_id, d.target, exc.message)
            return False
        dispatcher.event(db, "run_canceled", target=d.target, job_id=d.job_id, dispatch_id=d.id,
                         detail=f"run {run_id} ({d.state})")
        db.commit()
        return True

    def _capacity(self, db: Session) -> None:
        """Refresh the load GitHub reports for every target. Every call spends the account's hourly API budget, so
        the check is every five minutes, not every poll: the balancer sees the external load within one tick of it."""
        now = utcnow()
        if self._capacity_at and now - self._capacity_at < timedelta(seconds=300):
            return
        gh = dispatcher.github()
        rows = dispatcher.target_rows(db)
        self._capacity_at = now  # after the work: a failed refresh is retried on the next tick
        for name, row in rows.items():
            if row.backoff_until and row.backoff_until > now:
                continue
            try:
                row.gh_active = gh.count_active(name)
                row.gh_checked_at = utcnow()
                db.add(row)
                db.commit()
            except GitHubError as exc:
                db.rollback()
                if exc.kind == "rate_limited" or exc.blocks_target:
                    dispatcher.record_failure(db, name, exc)

    # ---- the loop ---------------------------------------------------------------------------------

    def run_forever(self, stop: threading.Event) -> None:
        log.info("render monitor started (%s)", self.holder)
        while not stop.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("render monitor tick failed")
            stop.wait(max(5, render_settings.gha_poll_s))


def start(stop: threading.Event) -> threading.Thread:
    """For scripts/saas_serve.py: always safe to start (a tick with nothing held and the backend off is one query)."""
    t = threading.Thread(target=Monitor().run_forever, args=(stop,), daemon=True, name="saas-render-monitor")
    t.start()
    return t
