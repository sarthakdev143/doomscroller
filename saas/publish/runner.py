"""The posting runner: takes due posts, sends them, and settles what happened. Never posts twice.

    python -m saas.publish.runner --once      # one pass, JSON summary
    python -m saas.publish.runner --loop      # until Ctrl+C (scripts/saas_serve.py runs it in the web process)

Status machine (models/publish.py):

    scheduled --claim--> uploading --> published
        ^                    |   \\--> processing --poll--> published | failed
        |                    |                \\--(dropped publish call)--> checking
        +--(transient, hold, not posted)------+--> checking --ask the platform--> published | processing
        |                                                                         | scheduled (never went out)
        +--> canceled (customer)          failed <---- content fault / window over | failed (still unknown)

* Claims. A post moves `scheduled -> uploading` only through `UPDATE ... WHERE id=:id AND status='scheduled' AND
  lease free AND due`; the rowcount decides, as in the clip worker and the owner's `publish_task`. Every later write
  is guarded on the expected status and on `leased_by` being this runner.
* One post per account at a time: the connection row is leased first (saas.publish.access), which also serialises
  token refreshes.
* Before the irreversible step the provider saves the platform's handle for this post (resumable session, container
  id, publish id). A run that dies mid-upload leaves `uploading` with a lease that runs out; `recover` turns it into
  `checking`, and the platform is asked with that handle. "Never went out" goes back to `scheduled`; "can't tell" is
  asked again and finally reported to the customer (`unknown_outcome`). Nothing is re-uploaded blindly.
* Isolation. Before any token is unsealed, the post, its clip and its connection must name the same user, the user
  must be active, and the file must sit inside that user's own data folder.
* Time. A post that came due while the studio was offline goes out up to SAAS_PUBLISH_LATE_GRACE_HOURS late, never
  later (`missed_window`); retries and holds end at the same deadline. YouTube posts for later are uploaded at once
  with `publishAt`, so their deadline is the publish time itself.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from ..common import new_id, utcnow
from ..db import SessionLocal
from ..jobs import storage
from ..models.core import User
from ..models.jobs import Clip
from ..models.publish import PublishConnection, PublishPost
from . import access, providers, quota, service
from . import tokens as tokens_mod
from .config import publish_settings
from .providers import PublishContext, PublishError, Reconciled, StepResult, UploadFile

log = logging.getLogger("saas.publish.runner")

MISSED = "We couldn't post at the time you picked (our posting service was offline), so it didn't go out. Pick a new time."
UNKNOWN = ("We couldn't confirm whether it went out. Check your account before trying again, so it isn't posted "
           "twice.")
# YouTube's developer policies (III.E.4): data of a user whose token can't be refreshed (access removed in Google's
# settings) is deleted within 30 calendar days. A token is tried at least every RECHECK_DAYS and a broken connection
# forgotten FORGET_DAYS later, so the two together stay under that (tests/saas/test_publish_flow.py).
RECHECK_DAYS = 7
FORGET_DAYS = 21


class _LostClaim(Exception):
    """This runner's claim on the post is gone (its lease ran out and another worker took over)."""


@dataclass
class _Stop(Exception):
    """End this step: `to` is failed (final) or a hold (back to the step's own status, retried later)."""

    to: str
    code: str
    message: str
    retry_after: Optional[float] = None


class Runner:
    def __init__(self, *, session_factory: sessionmaker = SessionLocal, runner_id: Optional[str] = None,
                 clock=utcnow):
        self.sessions = session_factory
        self.id = runner_id or f"{socket.gethostname()}:{os.getpid()}:{new_id()[:6]}"
        self.now = clock
        self._last_maintenance: Optional[datetime] = None

    # ---- the loop ---------------------------------------------------------------------------------------

    def tick(self) -> dict:
        out = {"swept": self.sweep(), "recovered": self.recover(), "posts": {}}
        for post_id in self.due():
            try:
                out["posts"][post_id] = self.run_post(post_id)
            except Exception:  # one bad post never stops the others
                log.exception("publish post %s crashed the runner step", post_id)
                out["posts"][post_id] = "crashed"
        return out

    def due(self, limit: int = 20) -> list[str]:
        db = self.sessions()
        try:
            now = self.now()
            free = or_(PublishPost.lease_until.is_(None), PublishPost.lease_until < now)
            ready = or_(PublishPost.next_attempt_at.is_(None), PublishPost.next_attempt_at <= now)
            rows = (db.query(PublishPost.id)
                    .filter(free, ready, or_(PublishPost.status.in_(("processing", "checking")),
                                             (PublishPost.status == "scheduled") & (PublishPost.run_at <= now)))
                    .order_by(PublishPost.run_at.asc()).limit(limit).all())
            return [r[0] for r in rows]
        finally:
            db.close()

    def recover(self) -> int:
        """An `uploading` post whose lease ran out was cut off mid-step: find out from the platform what happened."""
        db = self.sessions()
        try:
            now = self.now()
            res = db.execute(update(PublishPost)
                             .where(PublishPost.status == "uploading", PublishPost.lease_until < now)
                             .values(status="checking", lease_until=None, leased_by=None, next_attempt_at=now,
                                     attempts=PublishPost.attempts + 1, notice="Checking whether it went out.")
                             .execution_options(synchronize_session=False))
            db.commit()
            return int(res.rowcount or 0)
        finally:
            db.close()

    def sweep(self) -> dict:
        """Cancel what can no longer go out (deleted clips), wipe tokens of deleted accounts, keep tokens alive."""
        db = self.sessions()
        out = {"canceled": 0, "forgotten": 0, "wiped": 0}
        now = self.now()
        steps = [("canceled", self._cancel_deleted_clips), ("forgotten", self._forget_closed_accounts),
                 ("wiped", self._wipe_revoked)]
        if self._last_maintenance is None or now - self._last_maintenance >= timedelta(hours=1):
            self._last_maintenance = now
            steps += [("refreshed", self._keep_alive), ("rechecked", self._recheck), ("expired", self._expire_broken)]
        try:
            for name, step in steps:  # one failing step never stops the others, or the posting after them
                try:
                    out[name] = step(db, now)
                except Exception:
                    db.rollback()
                    log.exception("publish sweep step %s failed", name)
        finally:
            db.close()
        return out

    def _cancel_deleted_clips(self, db: Session, now: datetime) -> int:
        gone = select(Clip.id).where(Clip.deleted_at.is_not(None))
        res = db.execute(update(PublishPost)
                         .where(PublishPost.status == "scheduled", PublishPost.clip_id.in_(gone),
                                or_(PublishPost.lease_until.is_(None), PublishPost.lease_until < now))
                         .values(status="canceled", dedupe_key=None, finished_at=now, error_code="clip_deleted",
                                 error_message="The clip was deleted.")
                         .execution_options(synchronize_session=False))
        db.commit()
        return int(res.rowcount or 0)

    def _forget_closed_accounts(self, db: Session, now: datetime) -> int:
        n = 0
        closed = (db.query(PublishConnection.user_id).join(User, User.id == PublishConnection.user_id)
                  .filter(User.status == "deleted", PublishConnection.access_token.is_not(None)).distinct().all())
        for (uid,) in closed:
            n += service.forget_user(db, uid)
            db.commit()
        return n

    def _wipe_revoked(self, db: Session, now: datetime) -> int:
        """Backstop: a revoked row never keeps a token (e.g. one written by a refresh racing a disconnect)."""
        n = 0
        for conn in (db.query(PublishConnection)
                     .filter(PublishConnection.status == "revoked", PublishConnection.access_token.is_not(None))
                     .limit(100).all()):
            service.revoke_at_platform(conn)
            tokens_mod.wipe(conn)
            conn.token_version = (conn.token_version or 0) + 1
            db.commit()
            n += 1
        return n

    def _keep_alive(self, db: Session, now: datetime) -> int:
        """Instagram's long-lived tokens die after 60 days unless renewed; renew them in their last 10."""
        n = 0
        rows = (db.query(PublishConnection)
                .filter(PublishConnection.platform == "instagram", PublishConnection.status == "active",
                        PublishConnection.access_token.is_not(None),
                        PublishConnection.access_expires_at < now + timedelta(days=10)).limit(50).all())
        for conn in rows:
            if not service.visible_to(db.get(User, conn.user_id), "instagram"):
                continue
            provider = providers.get("instagram")
            db.refresh(conn)
            if conn.status != "active":
                continue
            if conn.access_expires_at and conn.access_expires_at <= now:
                access.mark(db, conn, "needs_reconnect", "token expired")
                continue
            try:
                with access.lease(db, conn.id, self.id, 2):
                    access.fresh_tokens(db, conn, provider)
                    n += 1
            except (access.Busy, PublishError) as exc:
                log.info("instagram token renewal for %s skipped: %s", conn.id, type(exc).__name__)
        return n

    def _recheck(self, db: Session, now: datetime) -> int:
        """Data we hold about an account (its name, picture) is refreshed at least every RECHECK_DAYS, inside the 30 days
        YouTube's developer policies allow for authorised data; a connection that can't be refreshed is marked for
        reconnect."""
        n = 0
        cutoff = now - timedelta(days=RECHECK_DAYS)
        rows = (db.query(PublishConnection).filter(PublishConnection.status == "active",
                                                   PublishConnection.access_token.is_not(None)).limit(500).all())
        for conn in rows:
            checked = access.checked_at(conn)
            if checked is not None and checked > cutoff:
                continue
            provider = providers.get(conn.platform)
            if not provider.configured():
                continue
            try:
                with access.lease(db, conn.id, self.id, 2):
                    t = access.fresh_tokens(db, conn, provider)
                    acct = provider.account(t.access_token, conn.account_id)
                    if acct.account_id != conn.account_id:
                        access.mark(db, conn, "mismatch", "token belongs to another account")
                    else:
                        access.note_account(db, conn, acct)
                    n += 1
            except access.Busy:
                continue
            except PublishError as exc:
                if exc.kind == "account":
                    access.mark(db, conn, "needs_reconnect", exc.code)
                log.info("recheck of %s skipped: %s", conn.id, exc.code)
            if n >= 50:
                break
        return n

    def _expire_broken(self, db: Session, now: datetime) -> int:
        """A connection that has needed reconnecting for FORGET_DAYS is forgotten (tokens and account data deleted)."""
        n = 0
        for conn in (db.query(PublishConnection)
                     .filter(PublishConnection.status.in_(("needs_reconnect", "mismatch"))).limit(200).all()):
            db.refresh(conn)  # reconnected during this pass? then it's active again and left alone
            if conn.status not in ("needs_reconnect", "mismatch"):
                continue
            since = access.broken_since(conn)
            if since is not None and now - since >= timedelta(days=FORGET_DAYS):
                service.forget_connection(db, conn, reason="reconnect_expired",
                                          message=f"The account wasn't reconnected within {FORGET_DAYS} days.")
                db.commit()
                n += 1
        return n

    # ---- one post ---------------------------------------------------------------------------------------

    def run_post(self, post_id: str) -> str:
        db = self.sessions()
        try:
            post = db.get(PublishPost, post_id)
            if post is None or post.status not in ("scheduled", "processing", "checking"):
                return "skip"
            conn = db.get(PublishConnection, post.connection_id) if post.connection_id else None
            if conn is None:
                return self._end(db, post, post.status, "failed", "reconnect_required",
                                 "The account was disconnected, so it didn't go out.", claimed=False)
            try:
                with access.lease(db, conn.id, self.id, publish_settings.lease_minutes):
                    return self._run_leased(db, post_id, conn.id)
            except access.Busy:
                return "busy"
        finally:
            db.close()

    def _claim(self, db: Session, post: PublishPost) -> Optional[str]:
        now = self.now()
        frm = post.status
        q = (update(PublishPost)
             .where(PublishPost.id == post.id, PublishPost.status == frm,
                    or_(PublishPost.lease_until.is_(None), PublishPost.lease_until < now),
                    or_(PublishPost.next_attempt_at.is_(None), PublishPost.next_attempt_at <= now)))
        values = {"lease_until": now + timedelta(minutes=publish_settings.lease_minutes), "leased_by": self.id,
                  "tries": PublishPost.tries + 1}
        if frm == "scheduled":
            q = q.where(PublishPost.run_at <= now)
            values.update(status="uploading", started_at=now)  # each attempt's own clock (timeouts)
        res = db.execute(q.values(**values).execution_options(synchronize_session=False))
        db.commit()
        if res.rowcount != 1:
            return None
        db.refresh(post)
        return frm

    def _run_leased(self, db: Session, post_id: str, conn_id: str) -> str:
        post = db.get(PublishPost, post_id)
        db.refresh(post)
        conn = db.get(PublishConnection, conn_id)
        db.refresh(conn)
        frm = self._claim(db, post)
        if frm is None:
            return "lost"
        cur = post.status  # uploading | processing | checking
        provider = providers.get(post.platform)
        try:
            ctx = self._prepare(db, post, conn, provider, frm)
            if frm == "scheduled":
                units = self._reserve(db, provider)
                try:
                    result = provider.publish(ctx)
                except _LostClaim:
                    if units:
                        quota.refund(db, provider.quota_platform, units)
                    raise
                except Exception as exc:
                    db.rollback()
                    db.refresh(post)
                    if units and isinstance(exc, PublishError) and exc.kind == "quota" and exc.code == "youtube_quota":
                        quota.exhaust(db, provider.quota_platform)  # Google's count wins over ours
                    elif units and not post.upload_session and (not isinstance(exc, PublishError)
                                                                or exc.kind in ("transient", "account")):
                        quota.refund(db, provider.quota_platform, units)  # the upload never started
                    raise
                return self._step(db, post, cur, result, first=True)
            if frm == "processing":
                if post.started_at and self.now() - post.started_at > timedelta(hours=publish_settings.processing_timeout_hours):
                    raise _Stop("failed", "processing_timeout", f"{service.LABELS[post.platform]} didn't finish "
                                "processing the video. Check your account; if it isn't there, try again.")
                return self._step(db, post, cur, provider.poll(ctx, post.remote_ref or ""))
            try:
                session = tokens_mod.open_session(post)
            except tokens_mod.TokenUnreadable:
                return self._reconciled(db, post, cur, Reconciled("unknown", message="The saved upload is unreadable."))
            return self._reconciled(db, post, cur, provider.reconcile(ctx, post.remote_ref, session))
        except _LostClaim:
            log.warning("publish %s: another worker took this post over; stopping before sending", post.id)
            return "lost"
        except _Stop as stop:
            return self._stop(db, post, cur, frm, stop)
        except PublishError as exc:
            return self._error(db, post, cur, frm, conn, exc)
        except Exception as exc:
            log.exception("publish %s: unexpected error", post.id)
            db.rollback()
            db.refresh(post)
            if frm == "scheduled" and not post.remote_ref and not post.upload_session:
                err = PublishError("internal_error", "Something went wrong on our side. We'll try again shortly.",
                                   kind="transient", detail=type(exc).__name__)
            else:
                err = PublishError("outcome_unknown", "Something went wrong while it was going out.", kind="unknown",
                                   detail=type(exc).__name__)
            return self._error(db, post, cur, frm, conn, err)

    def _reserve(self, db: Session, provider) -> int:
        """The project-wide units this upload will spend (YouTube), or a hold until the allowance resets."""
        units = provider.publish_units() if provider.quota_platform else 0
        if not units:
            return 0
        now = self.now()
        if not quota.reserve(db, provider.quota_platform, units, now):
            reset = quota.reset_at(provider.quota_platform, now)
            wait = (reset - now).total_seconds() if reset else 3600
            raise _Stop("hold", "youtube_quota", "Waiting for this app's daily YouTube upload allowance, which resets "
                        "at midnight Pacific time.", retry_after=wait)
        return units

    def _deadline(self, post: PublishPost) -> datetime:
        if post.publish_at is not None:
            return post.publish_at - timedelta(minutes=10)
        return post.run_at + timedelta(hours=publish_settings.late_grace_hours)

    def _prepare(self, db: Session, post: PublishPost, conn: PublishConnection, provider, frm: str) -> PublishContext:
        now = self.now()
        user = db.get(User, post.user_id)
        if user is None or user.status != "active":
            raise _Stop("failed", "account_unavailable", "This account can no longer post.")
        clip = db.get(Clip, post.clip_id)
        if conn.user_id != post.user_id or (clip is not None and clip.user_id != post.user_id):
            log.error("publish %s: owner mismatch between post, clip and connection; refusing", post.id)
            raise _Stop("failed", "account_mismatch", "This post doesn't match its account.")
        if frm == "scheduled":
            if post.tries <= 1 and post.attempts == 0 and now > self._deadline(post):
                raise _Stop("failed", "missed_window", MISSED)
            if now > self._deadline(post):
                raise _Stop("failed", post.error_code or "gave_up", post.error_message or MISSED)
            if clip is None or clip.deleted_at is not None:
                raise _Stop("failed", "clip_gone", "The clip was deleted before it could go out.")
        if not service.visible_to(user, post.platform) or not provider.configured():
            raise _Stop("hold", "publishing_paused", f"Posting to {service.LABELS[post.platform]} is paused for now.",
                        retry_after=15 * 60)
        if conn.status != "active":
            raise _Stop("hold", "reconnect_required", f"Connect your {service.LABELS[post.platform]} account again "
                        "to post this.", retry_after=10 * 60)
        file = None
        if frm == "scheduled":
            path = storage.resolve(clip.path)
            if path is None or not path.is_file() or not storage.within(path, storage.user_dir(post.user_id)):
                raise _Stop("failed", "clip_gone", "The clip's video file is gone.")
            file = UploadFile(path=path, size=path.stat().st_size, duration_s=clip.duration_s or 0.0)
        elif post.options and post.options.get("_file_size"):
            path = storage.resolve(clip.path) if clip is not None else None
            file = UploadFile(path=path, size=int(post.options["_file_size"])) if path else None
        t = access.fresh_tokens(db, conn, provider)
        if frm == "scheduled":
            acct = provider.account(t.access_token, conn.account_id)
            if acct.account_id != conn.account_id:
                access.mark(db, conn, "mismatch", "token belongs to another account")
                raise _Stop("failed", "account_mismatch", f"That {service.LABELS[post.platform]} sign-in now belongs "
                            "to a different account, so we didn't post. Connect the right account again.")
            access.note_account(db, conn, acct)
            if file is not None:
                self._write(db, post, options={**(post.options or {}), "_file_size": file.size},
                            clip_version=clip.version)
        opts = {k: v for k, v in (post.options or {}).items() if not k.startswith("_") and k != "consent"}
        source_url = None
        pulls = ((post.platform == "tiktok" and publish_settings.tiktok_source == "url")
                 or (post.platform == "instagram" and publish_settings.instagram_upload != "resumable"))
        if frm == "scheduled" and pulls:
            source_url, _exp = storage.signed_file_url(clip.id, "video", ttl=3 * 3600)
        # A translated version (another frame of the clip, in its own language) speaks the first clip's language.
        spoken = (db.query(Clip.language).filter(Clip.id == clip.primary_id, Clip.user_id == clip.user_id).scalar()
                  if clip is not None and clip.primary_id else None)
        return PublishContext(access_token=t.access_token, account_id=conn.account_id, file=file, title=post.title,
                              caption=post.caption, tags=list(post.tags or []), options=opts, mode=post.mode,
                              publish_at=post.publish_at, language=(clip.language if clip else "") or "",
                              audio_language=spoken or "",
                              account_handle=conn.account_handle or "", source_url=source_url,
                              save=self._saver(db, post))

    def _saver(self, db: Session, post: PublishPost):
        """Called by the provider right before the irreversible step. Saves the handle, renews the post's and the
        connection's leases for the upload ahead, and stops the step if this runner no longer holds the post."""
        def save(remote_ref: Optional[str] = None, upload_session: Optional[str] = None) -> None:
            until = self.now() + timedelta(minutes=publish_settings.lease_minutes)
            values: dict = {"lease_until": until}
            if remote_ref is not None:
                values["remote_ref"] = str(remote_ref)[:200]
            if upload_session is not None:
                values["upload_session"] = tokens_mod.seal_session(post, upload_session)
            if not self._write(db, post, **values):
                raise _LostClaim(post.id)
            db.execute(update(PublishConnection)
                       .where(PublishConnection.id == post.connection_id, PublishConnection.leased_by == self.id)
                       .values(lease_until=until).execution_options(synchronize_session=False))
            db.commit()
        return save

    def _write(self, db: Session, post: PublishPost, **values) -> bool:
        res = db.execute(update(PublishPost).where(PublishPost.id == post.id, PublishPost.leased_by == self.id)
                         .values(**values).execution_options(synchronize_session=False))
        db.commit()
        db.refresh(post)
        return res.rowcount == 1

    def _move(self, db: Session, post: PublishPost, cur: str, **values) -> bool:
        values.setdefault("lease_until", None)
        values.setdefault("leased_by", None)
        res = db.execute(update(PublishPost)
                         .where(PublishPost.id == post.id, PublishPost.status == cur, PublishPost.leased_by == self.id)
                         .values(**values).execution_options(synchronize_session=False))
        db.commit()
        db.refresh(post)
        if res.rowcount != 1:
            log.warning("publish %s: lost the claim before writing %s", post.id, values.get("status", cur))
        return res.rowcount == 1

    def _end(self, db: Session, post: PublishPost, cur: str, to: str, code: str, message: str, *,
             claimed: bool = True) -> str:
        now = self.now()
        values = {"status": to, "error_code": code, "error_message": message[:500], "finished_at": now,
                  "next_attempt_at": None}
        if to in ("failed", "canceled"):
            values["dedupe_key"] = None
        if claimed:
            self._move(db, post, cur, **values)
        else:
            db.execute(update(PublishPost).where(PublishPost.id == post.id, PublishPost.status == cur)
                       .values(**values).execution_options(synchronize_session=False))
            db.commit()
        log.info("publish %s -> %s (%s)", post.id, to, code)
        return f"{to}:{code}"

    def _published(self, db: Session, post: PublishPost, cur: str, result: StepResult) -> str:
        now = self.now()
        conn = db.get(PublishConnection, post.connection_id) if post.connection_id else None
        if conn is not None:
            db.refresh(conn)
        if conn is None or conn.status == "revoked":
            # Disconnected while it went out: it is live, but we keep nothing from that account.
            self._move(db, post, cur, status="published", remote_id=None, remote_url=None, remote_ref=None,
                       notice="Posted. You disconnected the account meanwhile, so we kept no link to it.",
                       published_at=now, finished_at=now, error_code=None, error_message=None, next_attempt_at=None,
                       upload_session=None)
            return "published"
        self._move(db, post, cur, status="published", remote_id=result.remote_id or post.remote_id,
                   remote_url=result.remote_url or post.remote_url, notice=result.notice, published_at=now,
                   finished_at=now, error_code=None, error_message=None, next_attempt_at=None, upload_session=None)
        db.execute(update(PublishConnection).where(PublishConnection.id == post.connection_id)
                   .values(last_used_at=now).execution_options(synchronize_session=False))
        db.commit()
        return "published"

    def _step(self, db: Session, post: PublishPost, cur: str, result: StepResult, *, first: bool = False) -> str:
        if result.state == "published":
            return self._published(db, post, cur, result)
        now = self.now()
        self._move(db, post, cur, status="processing", notice=result.notice or post.notice,
                   next_attempt_at=now + timedelta(seconds=max(0.0, result.poll_after_s)), error_code=None,
                   error_message=None)
        return "processing"

    def _reconciled(self, db: Session, post: PublishPost, cur: str, rec: Reconciled) -> str:
        now = self.now()
        if rec.state == "published" and rec.result is not None:
            return self._published(db, post, cur, rec.result)
        if rec.state == "published":
            return self._published(db, post, cur, StepResult(state="published"))
        if rec.state == "processing":
            return self._step(db, post, cur, rec.result or StepResult(state="processing"))
        if rec.state == "not_posted":
            if post.attempts >= publish_settings.max_content_attempts or now > self._deadline(post):
                return self._end(db, post, cur, "failed", post.error_code or "not_posted",
                                 post.error_message or "It didn't go out, and its time has passed. Pick a new time.")
            self._move(db, post, cur, status="scheduled", remote_ref=None, upload_session=None, next_attempt_at=now,
                       notice="It didn't go out last time; trying again.")
            return "rescheduled"
        if rec.state == "failed":
            return self._end(db, post, cur, "failed", "rejected", rec.message or "The platform refused it.")
        started = post.started_at or post.created_at or now
        if rec.state == "partial":
            # Part of the file is there. Past two leases since this attempt began, no worker can still be sending
            # it, so the upload was cut off and nothing was published: start again. Until then, wait.
            if now - started > timedelta(minutes=2 * publish_settings.lease_minutes):
                return self._reconciled(db, post, cur, Reconciled("not_posted", message=rec.message))
            self._move(db, post, cur, next_attempt_at=now + timedelta(minutes=5), notice="Checking whether it went out.")
            return "checking"
        if now - started > timedelta(hours=publish_settings.processing_timeout_hours):
            return self._end(db, post, cur, "failed", "unknown_outcome", UNKNOWN)
        self._move(db, post, cur, next_attempt_at=now + self._backoff(post), notice="Checking whether it went out.")
        return "checking"

    def _backoff(self, post: PublishPost, retry_after: Optional[float] = None) -> timedelta:
        if retry_after is not None:
            return timedelta(seconds=max(5.0, retry_after))
        return timedelta(seconds=min(1800, 30 * 2 ** min(max(post.tries - 1, 0), 6)))

    def _stop(self, db: Session, post: PublishPost, cur: str, frm: str, stop: _Stop) -> str:
        if stop.to == "failed":
            return self._end(db, post, cur, "failed", stop.code, stop.message)
        return self._hold(db, post, cur, frm, stop.code, stop.message, stop.retry_after)

    def _hold(self, db: Session, post: PublishPost, cur: str, frm: str, code: str, message: str,
              retry_after: Optional[float]) -> str:
        """Back to where the step started, to be tried again, unless that would pass the post's window."""
        now = self.now()
        nxt = now + self._backoff(post, retry_after)
        if frm == "scheduled" and nxt > self._deadline(post):
            return self._end(db, post, cur, "failed", code, message)
        if frm != "scheduled":
            started = post.started_at or now
            if nxt - started > timedelta(hours=publish_settings.processing_timeout_hours):
                return self._end(db, post, cur, "failed", "unknown_outcome" if frm == "checking" else code,
                                 UNKNOWN if frm == "checking" else message)
        self._move(db, post, cur, status=frm, next_attempt_at=nxt, error_code=code, error_message=message[:500],
                   notice=message[:300])
        return f"held:{code}"

    def _error(self, db: Session, post: PublishPost, cur: str, frm: str, conn: PublishConnection,
               exc: PublishError) -> str:
        log.info("publish %s: %s %s (%s)", post.id, exc.kind, exc.code, exc.detail)
        if exc.code == "retry_fresh" and frm in ("processing", "checking"):
            # The platform dropped this attempt and said a new one is fine (TikTok's retryable fail_reasons).
            self._write(db, post, attempts=post.attempts + 1, error_code=exc.code, error_message=exc.message)
            return self._reconciled(db, post, cur, Reconciled("not_posted", message=exc.message))
        if exc.kind == "content":
            if frm == "checking":
                return self._end(db, post, cur, "failed", exc.code, exc.message)
            return self._end(db, post, cur, "failed", exc.code, exc.message)
        if exc.kind == "unknown":
            now = self.now()
            started = post.started_at or post.created_at or now
            if frm != "scheduled" and now - started > timedelta(hours=publish_settings.processing_timeout_hours):
                return self._end(db, post, cur, "failed", "unknown_outcome", UNKNOWN)
            self._move(db, post, cur, status="checking", attempts=post.attempts + 1, next_attempt_at=now +
                       timedelta(seconds=60), error_code=exc.code, error_message=exc.message,
                       notice="Checking whether it went out.")
            return "checking"
        # B-M4 (2026-12-25 audit): interrupted UPLOADS count as attempts; pre-send transients do not.
        # The distinction matters: a network blip before any bytes went out is free to retry
        # (test_transient_error_is_retried_without_counting_an_attempt), but a TikTok chunk 500
        # after bytes were sent burns a whole server-side upload session per cycle — counting
        # those bounds the init→fail loop by attempts as well as by the deadline.
        interrupted_upload = (frm == "scheduled" and (post.remote_ref or post.upload_session)
                              and exc.code in ("upload_interrupted", "outcome_unknown"))
        if frm == "scheduled" and (post.remote_ref or post.upload_session):
            # A refusal or a clear error before the bytes finished: what exists on the platform's side (an upload
            # session, a container) is not public, so a fresh attempt is safe and the stale handle is dropped.
            # (A dropped connection mid-upload is kind "unknown" and never comes here.)
            self._write(db, post, remote_ref=None, upload_session=None,
                        attempts=post.attempts + 1 if interrupted_upload else post.attempts)
            if interrupted_upload and post.attempts >= publish_settings.max_content_attempts:
                return self._end(db, post, cur, "failed", exc.code,
                                 "The upload kept being interrupted. Check the file and try posting again.")
        if exc.kind == "account":
            db.refresh(conn)
            if conn.status == "active":
                access.mark(db, conn, "needs_reconnect", exc.code)
            return self._hold(db, post, cur, frm, "reconnect_required", exc.message, 10 * 60)
        return self._hold(db, post, cur, frm, exc.code, exc.message, exc.retry_after)  # transient / quota

    # ---- running it -------------------------------------------------------------------------------------

    def run_forever(self, stop: threading.Event, interval: Optional[float] = None) -> None:
        every = max(2.0, float(interval if interval is not None else publish_settings.poll_seconds))
        last_error = None
        while not stop.is_set():
            try:
                out = self.tick()
                if out["posts"]:
                    print(f"[saas] publish: {json.dumps(out['posts'])}", flush=True)
                last_error = None
            except Exception as exc:
                msg = f"{type(exc).__name__}: {exc}"
                if msg != last_error:
                    print(f"[saas] publish runner error: {msg}", flush=True)
                    log.exception("publish tick failed")
                last_error = msg
            stop.wait(every)


def should_run() -> bool:
    return bool(publish_settings.runner_enabled) and service.any_flag_on()


def run_forever(stop: threading.Event) -> None:
    Runner().run_forever(stop)


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Send due social posts.")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="one pass and a JSON summary (default)")
    mode.add_argument("--loop", action="store_true", help="every SAAS_PUBLISH_POLL_SECONDS until Ctrl+C")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from ..db import init_db

    init_db()
    if args.loop:
        stop = threading.Event()
        try:
            run_forever(stop)
        except KeyboardInterrupt:
            stop.set()
        return 0
    print(json.dumps(Runner().tick(), indent=2, default=str))
    return 0


if __name__ == "__main__":
    os.environ["DOOMSCROLLER_ENV_FILE"] = ""  # never the owner's .env, as scripts/saas_serve.py does
    raise SystemExit(main())
