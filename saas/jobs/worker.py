"""The job worker: one job at a time per process (metering keeps a process-wide fallback meter).

    python -m saas.jobs.worker            # or scripts/saas_serve.py --workers N

* Claim: `UPDATE jobs SET status='fetching' ... WHERE id=:id AND status='queued'`; the rowcount
  decides, so two workers can never take the same job. Higher plan priority first, then oldest.
* Heartbeat: a thread stamps `heartbeat_at` every SAAS_JOB_HEARTBEAT_S while the engine runs.
* Stuck jobs (no heartbeat for SAAS_JOB_STUCK_MINUTES, e.g. a killed worker) go back to the queue
  until SAAS_JOB_MAX_ATTEMPTS, then fail with their credits released.
* Finishing goes through one guarded transition (`WHERE status IN running`), and the ledger allows
  one finalisation per job, so a recovered job and a late-finishing worker can't both charge.
* Paying per Short (saas.jobs.budget): the engine asks a ClipGate before each Short, which tops the job's hold up
  first; `_succeed` makes the hold cover the real charge (or keeps only the Shorts it pays for), then settles.
* SIGINT/SIGTERM: stop claiming, finish (or cancel at the next stage boundary) the current job, exit.
* SAAS_RENDER_BACKEND=gha (saas.render): after the claim the job is fetched here and handed to a GitHub Actions
  runner, which finishes it through /_render/v1; this worker moves on. Hand-offs that fail come back here
  (`run_fallback`), and a full backend holds new claims back (`may_claim`).
"""
from __future__ import annotations

import json
import logging
import os
import re
import signal
import socket
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Optional

from sqlalchemy import and_, or_, update
from sqlalchemy.orm import Session, sessionmaker

from app.clipper import languages

from ..billing import ledger
from ..common import utcnow
from ..config import settings
from ..db import SessionLocal
from ..models.core import User
from ..models.jobs import (AI_WAIT_STAGE, FINAL_STATUSES, REVIEW_STATUS, RUNNER_WAIT_STAGE, RUNNING_STATUSES, Clip,
                           ClipVersion, Job, Upload)
from ..auth.errors import ApiError
from . import brand, budget, editor, probe, service, ssrf, storage
from .engine import AI_BUSY, Engine, EngineError, JobCanceled, get_engine

log = logging.getLogger("saas.jobs.worker")

_SAFE_ERRORS = {"canceled", "source_unavailable", "source_private", "source_too_long", "no_clips", "engine_unavailable",
                "engine_crashed", "timeout", "worker_lost", "source_not_allowed", "clip_failed", "no_speech",
                "download_failed", "invalid_media", "fetch_failed", "unreadable_source",
                "no_moments", "render_failed", "media_error", "no_match", "search_unavailable",
                "ai_unavailable", "ai_busy", "ai_busy_timeout", "no_highlights", "script_failed", "motion_failed",
                "no_runner"}

# The engine's failure text and warnings can carry internals: absolute paths (the owner's user name and folder
# layout), ffmpeg's stderr, yt-dlp's own output and operator instructions ("set COOKIES_FROM_BROWSER in .env").
# Customers get a fixed sentence for these codes and path-free notes; the engine's own text goes to the log only.
_CUSTOMER_FAILURES = {
    "fetch_failed": "We couldn't download that video. Check that the link is public, or upload the file instead.",
    "media_error": "We couldn't read that video. Try another link, or export it again as an MP4 and upload it.",
    "unreadable_source": "That video has no playable length.",
    "render_failed": "Rendering failed on our side.",
    "ai_unavailable": "Our AI couldn't judge this video.",
    "ai_busy": "Our AI is at capacity.",
    "ai_busy_timeout": "Our AI stayed at capacity for hours, so this job stopped.",
    "no_highlights": "There weren't enough strong moments for a highlights video. Try a shorter cut, more links, "
                     "or Shorts.",
    "motion_failed": "This video couldn't be rendered. Make it again from its script, with the last beat you changed "
                     "written another way.",
    "no_runner": "No render machine was free for hours, so this video stopped. Make it again from its script.",
}
# A search that found nothing: the engine's sentence names what was asked for, and it is built to be shown as it is.
_SEARCH_FAILURES = {
    "no_match": "Try a broader prompt, or leave it empty for our best picks.",
    "search_unavailable": "Try a prompt that names what is said (a name, a product, a topic), or leave it empty "
                          "for our best picks.",
}
_GONE = "That video isn't available: it may be private, removed or blocked where we are."
# fetch_failed text from app.clipper.ingest (its VIMEO_LOCKED and DRM_PROTECTED; a test keeps them in step), most
# specific first. The sentences are probe.py's, so the estimate and a failed job say the same thing.
_FETCH_FAILURES = (
    ("source is not available: vimeo only lets this video play", probe.VIMEO_LOCKED),
    ("source is not available: the video is copy-protected (drm)", probe.DRM_PROTECTED),
    ("source is not available", _GONE),
)
_WIN_PATH = re.compile(r"(?<![\w])[A-Za-z]:[\\/][^\s'\"<>|]*")
_POSIX_PATH = re.compile(r"(?<![\w:/.])/(?:[^\s/'\"<>]+/)+[^\s'\"<>]*")
_CLIP_NOTE = re.compile(r"^clip (\d+) (failed|cannot be edited later|has no [^:]{1,40} version):", re.I)


def scrub_internal(text: str) -> str:
    """`text` with filesystem paths replaced, for anything engine-written that a customer sees."""
    return _POSIX_PATH.sub("<file>", _WIN_PATH.sub("<file>", str(text or "")))


def customer_failure(code: str, message: str) -> str:
    """What a customer is told about a failed job. Every failure path releases the hold, so every
    sentence ends with the refund (universe-02 F6) — except `canceled`, whose own text says so."""
    if code == "canceled":
        return scrub_internal(message) or "Canceled."
    if code in _SEARCH_FAILURES:
        said = scrub_internal(message).strip() or "Nothing in this video matches what you asked for."
        return f"{said} {_SEARCH_FAILURES[code]} Your credits were returned."
    base = _CUSTOMER_FAILURES.get(code)
    if base is None:
        said = scrub_internal(message).strip()
        return f"{said} Your credits were returned." if said else "Something went wrong. Your credits were returned."
    if code == "fetch_failed":
        said = str(message or "").lower()
        base = next((sentence for prefix, sentence in _FETCH_FAILURES if said.startswith(prefix)), base)
    return f"{base} Your credits were returned."


def customer_note(warning: str) -> str:
    """An engine warning as a job note: the gist without the engine's internals."""
    text = str(warning or "")
    if text.lower().startswith("transcription failed"):
        return "Transcription failed, so these clips have no captions."
    text = scrub_internal(text)
    m = _CLIP_NOTE.match(text)
    if m:
        reason = text[m.end():].strip()
        if len(reason) > 120 or any(k in reason.lower() for k in ("ffmpeg", "ffprobe", "<file>", "traceback",
                                                                    "exit code", "error:")):
            what = m.group(2).lower()
            if what.startswith("has no"):  # a frame or translated version that would not render
                return f"Clip {m.group(1)} {m.group(2)}: it couldn't be rendered."
            verb = "couldn't be rendered" if what == "failed" else "can't be edited later"
            return f"Clip {m.group(1)} {verb}."
    return text


class Worker:
    def __init__(self, engine: Optional[Engine] = None, *, session_factory: sessionmaker = SessionLocal,
                 worker_id: Optional[str] = None, stop_event: Optional[threading.Event] = None,
                 privileged: bool = False):
        self.engine = engine or get_engine()
        self.sessions = session_factory
        self.worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}"
        # privileged: settles jobs it did not claim (the render monitor's finalizer: worker_id "render").
        self.privileged = privileged
        self.stop = stop_event or threading.Event()
        self._last_maintenance = 0.0
        self._last_retention = 0.0
        self._gates: dict[str, budget.ClipGate] = {}  # job id -> the gate its engine run asks before each Short

    # ---- queue ------------------------------------------------------------------------------------

    def claim(self, kinds: Optional[tuple[str, ...]] = None) -> Optional[str]:
        db: Session = self.sessions()
        try:
            now = utcnow()
            # A job waiting for AI capacity is skipped until its time, in the query itself: filtered after the limit,
            # five waiting jobs would starve every job behind them.
            q = db.query(Job.id).filter(Job.status == "queued", Job.cancel_requested.is_(False),
                                        or_(Job.not_before.is_(None), Job.not_before <= now))
            if kinds:
                q = q.filter(Job.kind.in_(kinds))
            candidates = q.order_by(Job.priority.desc(), Job.created_at.asc()).limit(5).all()
            for (job_id,) in candidates:
                res = db.execute(update(Job).where(Job.id == job_id, Job.status == "queued")
                                 .values(status="fetching", stage="fetching", worker_id=self.worker_id,
                                         claimed_at=now, heartbeat_at=now, started_at=now,
                                         attempts=Job.attempts + 1, progress=0.0, not_before=None))
                db.commit()
                if res.rowcount == 1:
                    return job_id
            return None
        finally:
            db.close()

    def run_one(self, kinds: Optional[tuple[str, ...]] = None) -> Optional[str]:
        job_id = self.claim(kinds)
        if job_id is not None:
            self.process(job_id)
        return job_id

    # ---- one job ----------------------------------------------------------------------------------

    def _update(self, job_id: str, **values) -> int:
        db = self.sessions()
        try:
            cond = [Job.id == job_id, Job.status.in_(RUNNING_STATUSES)]
            if not self.privileged:  # only the worker that owns the claim may write it
                cond.append(Job.worker_id == self.worker_id)
            res = db.execute(update(Job).where(*cond).values(**values))
            db.commit()
            return int(res.rowcount or 0)
        finally:
            db.close()

    def _cancel_requested(self, job_id: str) -> bool:
        db = self.sessions()
        try:
            row = db.query(Job.cancel_requested, Job.status).filter(Job.id == job_id).first()
            return bool(row is None or row[0] or row[1] not in RUNNING_STATUSES)
        finally:
            db.close()

    def process(self, job_id: str, *, local_only: bool = False, prepared: Optional[dict] = None) -> None:
        """Run one claimed job. `local_only` (a remote hand-off that fell back) renders here, from `prepared`, the
        source the hand-off already fetched, when it is still on disk."""
        db = self.sessions()
        try:
            job = db.get(Job, job_id)
            user = db.get(User, job.user_id) if job else None
            if job is None or user is None:
                return
            if job.kind == "rerender":
                db.close()
                self._process_rerender(job_id)
                return
            if (job.options or {}).get("output") == "motion":
                db.close()
                self._process_motion(job_id, local_only=local_only)
                return
            source = self._source(db, job)
            # A highlights job from several links: every one re-checked, as the first is (DNS may have changed).
            sources = [ssrf.validate_url(str(s.get("url") or "")) for s in job.source_urls] if job.source_urls \
                else [source]
            highlights = (job.options or {}).get("output") == "highlights"
            jdir = storage.job_dir(job.user_id, job.id)
            out_dir = jdir / "out"
            storage.remove_tree(out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            memes = service.recent_memes(db, job.user_id)
            options = dict(job.options or {})
            if options.get("clips") != "auto" and job.source_duration_s:  # the length guard, whatever engine renders
                options["clips"] = service.wanted_clips(options.get("clips", 3), job.source_duration_s)
            watermark = settings.brand_name if job.watermark else None
            logo_path, custom_memes = brand.engine_assets(db, job.user_id, options)
            started = time.monotonic()
            gate = budget.ClipGate(self.sessions, job_id, source_s=float(job.source_duration_s or 0),
                                   max_clip_seconds=int(options.get("max_clip_seconds", 60)),
                                   free=job.funding == "free", started=started)
            self._gates[job_id] = gate
            # A render elsewhere can't ask the gate before each Short: it is sent at most what the balance pays for.
            remote_options = dict(options)
            can_pay = budget.affordable(db, job, int(options.get("max_clip_seconds", 60)))
            if can_pay < service.wanted_clips(options.get("clips", 3), job.source_duration_s or 0):
                remote_options["clips"] = can_pay
        except EngineError as exc:
            db.close()
            self._fail(job_id, exc.code, exc.message)
            return
        except ApiError as exc:  # e.g. the source host now resolves to a private address
            db.close()
            self._fail(job_id, exc.code, exc.message)
            return
        except Exception:
            db.close()
            log.exception("job %s could not start", job_id)
            self._fail(job_id, "engine_crashed", "Something went wrong while starting your job.")
            return
        db.close()

        # Before the source is fetched or handed to a runner: a job the AI cannot serve now waits for it, and spends
        # no download or transcription it would pay for again.
        ai_wait = self._ai_wait()
        if ai_wait > 0:
            self._defer(job_id, ai_wait)
            self._gates.pop(job_id, None)
            return

        hb_stop, hb = self._start_heartbeat(job_id, started)
        on_stage = self._stage_callback(job_id)
        handed_off = False

        try:
            if not local_only:
                from ..render import dispatcher as render_dispatcher

                offered = render_dispatcher.offer(self, job_id, source=source, options=remote_options,
                                                  watermark_text=watermark,
                                                  recent_memes=memes, logo_path=logo_path, custom_memes=custom_memes,
                                                  work_dir=jdir / "work", on_stage=on_stage)
                handed_off, prepared = offered.dispatched, offered.prepared or prepared
            if not handed_off and highlights:  # held whole at creation: no per-Short gate
                result = self.engine.highlights(sources=sources, out_dir=out_dir, options=options,
                                                watermark_text=watermark, on_stage=on_stage, prepared=prepared)
                self._succeed(job_id, result, out_dir)
            elif not handed_off:  # a runner owns it otherwise, and finishes it through /_render/v1
                result = self.engine.run(source=source, out_dir=out_dir, options=options, brand_name=None,
                                         watermark_text=watermark, recent_memes=memes, on_stage=on_stage,
                                         logo_path=logo_path, custom_memes=custom_memes,
                                         allow_clip=gate,
                                         **({"prepared": prepared} if prepared else {}))
                self._succeed(job_id, result, out_dir)
        except JobCanceled:
            self._finish_without_clips(job_id, "canceled", "canceled", "Canceled.")
        except EngineError as exc:
            if exc.code == AI_BUSY:
                self._defer(job_id, exc.retry_after, meter=exc.meter)
            else:
                self._fail(job_id, exc.code, exc.message, meter=exc.meter)
        except Exception:
            log.exception("job %s crashed", job_id)
            self._fail(job_id, "engine_crashed", "Something went wrong while making your clips.")
        finally:
            self._gates.pop(job_id, None)
            hb_stop.set()
            hb.join(timeout=5)
            if not handed_off:  # the runner is still downloading the fetched source
                self._release_inputs(job_id)

    def _start_heartbeat(self, job_id: str, started: float) -> tuple[threading.Event, threading.Thread]:
        stop = threading.Event()
        hb = threading.Thread(target=self._heartbeat, args=(job_id, stop, started), daemon=True,
                              name=f"hb-{job_id[-6:]}")
        hb.start()
        return stop, hb

    def _stage_callback(self, job_id: str):
        def on_stage(stage: str, progress: float) -> None:
            if stage not in RUNNING_STATUSES:
                stage = "rendering"
            values = {"stage": stage, "progress": max(0.0, min(1.0, float(progress))), "heartbeat_at": utcnow()}
            if stage in RUNNING_STATUSES:
                values["status"] = stage
            self._update(job_id, **values)
            if self._cancel_requested(job_id):
                raise JobCanceled()
        return on_stage

    # ---- Prompt to video (docs/saas/motion-product.md) ---------------------------------------------

    def _process_motion(self, job_id: str, *, local_only: bool = False) -> None:
        """A motion job: its script steps run here (AI calls only, then it waits in review for the customer); once
        they confirm it, its render goes to a GitHub runner and never runs on this machine."""
        db = self.sessions()
        try:
            job = db.get(Job, job_id)
            options, state = dict(job.options or {}), dict(job.script or {})
            watermark = settings.brand_name if job.watermark else None
        finally:
            db.close()
        if state.get("confirmed"):
            self._render_motion(job_id, options, state, watermark, local_only=local_only)
            return
        ai_wait = self._ai_wait()
        if ai_wait > 0:
            self._defer(job_id, ai_wait)
            return
        self._update(job_id, status="writing", stage="writing", progress=0.1)
        hb_stop, hb = self._start_heartbeat(job_id, time.monotonic())
        notes: list[str] = []
        try:
            if not state.get("script"):  # call 1, kept at once: a busy AI before the check costs it nothing again
                state = {"script": self.engine.motion_write(options=options), "checked": False, "rewrites": 0}
                self._update(job_id, script=state, progress=0.5)
            if not state.get("checked"):  # call 2: every claim checked, the publish package written
                state = {**state, **self.engine.motion_check(options=options, script=state["script"]), "checked": True}
            elif state.get("rewrite"):  # one small call, asked for by the customer
                beat = state["rewrite"]
                try:
                    got = self.engine.motion_rewrite(options=options, script=state["script"], beat_id=beat)
                except EngineError as exc:
                    if exc.code == AI_BUSY:
                        raise
                    got = None
                if got is None:
                    notes = ["Our AI couldn't rewrite that beat. Edit it yourself, or try again."]
                else:
                    state["rewrites"] = int(state.get("rewrites") or 0) + 1
                    script, moved, entry = got
                    checks = {moved.get(k, k): v for k, v in (state.get("checks") or {}).items()}
                    state.update(script=script, checks={**checks, moved[beat]: entry})
            state["rewrite"] = None
            if self._cancel_requested(job_id):
                self._finish_without_clips(job_id, "canceled", "canceled", "Canceled.")
            else:
                self._update(job_id, status=REVIEW_STATUS, stage=REVIEW_STATUS, progress=0.0, worker_id=None,
                             script=state, notes=notes)
        except EngineError as exc:
            if exc.code == AI_BUSY:
                self._defer(job_id, exc.retry_after, meter=exc.meter)
            else:
                self._fail(job_id, exc.code, exc.message, meter=exc.meter)
        except Exception:
            log.exception("motion job %s crashed while writing", job_id)
            self._fail(job_id, "engine_crashed", "Something went wrong while writing your script.")
        finally:
            hb_stop.set()
            hb.join(timeout=5)

    def _render_motion(self, job_id: str, options: dict, state: dict, watermark: Optional[str], *,
                       local_only: bool) -> None:
        """Hand the confirmed script to a GitHub runner. With none to take it, or a hand-off that came back
        (`local_only`), the job waits in the queue for one: a motion video never renders here."""
        if self._cancel_requested(job_id):
            self._finish_without_clips(job_id, "canceled", "canceled", "Canceled.")
            self._release_inputs(job_id)
            return
        if not local_only:
            from ..render import dispatcher as render_dispatcher

            self._update(job_id, status="rendering", stage="rendering", progress=0.05)
            try:
                if render_dispatcher.offer_motion(self, job_id, options=options, script=state["script"],
                                                  watermark_text=watermark).dispatched:
                    return
            except Exception:
                log.exception("motion job %s: the hand-off failed; it waits for a runner", job_id)
        self._defer(job_id, None, stage=RUNNER_WAIT_STAGE, timeout_code="no_runner")

    # ---- editor re-renders ------------------------------------------------------------------------

    def _process_rerender(self, job_id: str) -> None:
        db = self.sessions()
        try:
            job = db.get(Job, job_id)
            clip = (db.query(Clip).filter(Clip.id == job.clip_id, Clip.user_id == job.user_id,
                                          Clip.deleted_at.is_(None)).one_or_none())
            if clip is None:
                raise EngineError("clip_gone", "That clip was deleted.")
            # Every format of a clip renders from the bundle kept with the first one made (editor.primary_of).
            primary = clip
            if clip.primary_id:
                primary = (db.query(Clip).filter(Clip.id == clip.primary_id, Clip.user_id == job.user_id,
                                                 Clip.deleted_at.is_(None)).one_or_none())
                if primary is None:
                    raise EngineError("not_editable", "This format can't be edited: the clip it was made from was "
                                                      "deleted.")
            aspect = str((job.options or {}).get("aspect") or clip.aspect or "9:16")
            manifest = storage.resolve(primary.manifest_path)
            if manifest is None or not manifest.is_file():
                raise EngineError("not_editable", "This clip can't be edited (it was made before editing existed).")
            try:
                bundle = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                bundle = None
            if not isinstance(bundle, dict):
                raise EngineError("not_editable", "This clip's edit data is unreadable.")
            user = db.get(User, job.user_id)
            if user is None:
                raise EngineError("clip_gone", "That clip was deleted.")
            version = int(clip.version or 1) + 1
            stem = manifest.name[: -len("_manifest.json")] if manifest.name.endswith("_manifest.json") else manifest.stem
            # A translated version re-renders in its own language (the bundle keeps its translation).
            translated = clip.primary_id is not None and bool(clip.language) and clip.language != primary.language
            frame = f"_{aspect.replace(':', 'x')}" if clip.primary_id else ""
            frame += f"_{clip.language}" if translated else ""
            out_path = manifest.parent / f"{stem}{frame}_v{version}.mp4"
            # What the customer asked for (stored on the version) never carries a watermark; the render gets
            # the one the customer's plan says, always explicitly, so the engine never falls back to the
            # watermark the clip was first made with.
            spec = editor.customer_spec((job.options or {}).get("spec"))
            watermark = editor.plan_watermark(db, user)
            render_spec = {**spec, "watermark_text": watermark}
            logo_path, custom_memes = brand.engine_assets(
                db, job.user_id, {"logo": editor.logo_wanted(bundle, spec), "custom_memes": True})
            cond = [Job.id == job_id, Job.status.in_(RUNNING_STATUSES)]
            if not self.privileged:  # only the worker that owns the claim may write it
                cond.append(Job.worker_id == self.worker_id)
            db.execute(update(Job).where(*cond).values(watermark=bool(watermark)))  # #198
            db.commit()
            started = time.monotonic()
        except EngineError as exc:
            db.close()
            self._fail(job_id, exc.code, exc.message)
            return
        except Exception:
            db.close()
            log.exception("re-render %s could not start", job_id)
            self._fail(job_id, "engine_crashed", "Something went wrong while starting your edit.")
            return
        db.close()
        hb_stop, hb = self._start_heartbeat(job_id, started)
        try:
            # Another format of the clip: the same edit on that canvas. The first format renders on its own.
            extra = {"aspect": aspect} if clip.primary_id else {}
            if translated:
                extra["caption_language"] = clip.language
            result = self.engine.rerender(manifest_path=str(manifest), spec=render_spec, out_path=out_path,
                                          on_stage=self._stage_callback(job_id), logo_path=logo_path,
                                          custom_memes=custom_memes, **extra)
            self._succeed_rerender(job_id, result, manifest.parent, version, spec)
        except JobCanceled:
            # The engine may have written the new video and thumbnail before its last stage callback noticed the
            # cancel: no row names them, so remove them here (retention only deletes files a row names) — unless a
            # replacement worker now owns or has settled them (#299).
            rels = (storage.relative(out_path), storage.relative(out_path.with_suffix(".jpg")))
            if not self._rerender_cleanup_keeps_files(job_id, rels):
                storage.remove_file(rels[0])
                storage.remove_file(rels[1])
            self._finish_without_clips(job_id, "canceled", "canceled", "Canceled.")
        except EngineError as exc:
            self._fail(job_id, exc.code, exc.message, meter=exc.meter)
        except Exception:
            log.exception("re-render %s crashed", job_id)
            self._fail(job_id, "engine_crashed", "Something went wrong while rendering your edit.")
        finally:
            hb_stop.set()
            hb.join(timeout=5)

    def _rerender_cleanup_keeps_files(self, job_id: str, rels: tuple[Optional[str], ...]) -> bool:
        """Fresh ownership read before deleting rerender output (#299): keep when a replacement owns the running
        job, settled it done, or a Clip/ClipVersion row names the exact path; delete only when nobody settled
        them (own running job, unnamed failed/canceled/missing job, queued+canceled). Unreadable state keeps —
        a leak beats deleting a live worker's output (#279 rule, privileged callers included)."""
        paths = [r for r in rels if r]
        try:
            db = self.sessions()
            try:
                if paths and (db.query(Clip.id).filter(or_(Clip.path.in_(paths),
                                                           Clip.thumbnail_path.in_(paths))).first() is not None
                              or db.query(ClipVersion.id).filter(
                                  or_(ClipVersion.path.in_(paths),
                                      ClipVersion.thumbnail_path.in_(paths))).first() is not None):
                    return True
                state = db.query(Job.worker_id, Job.status, Job.cancel_requested).filter(
                    Job.id == job_id).one_or_none()
            finally:
                db.close()
        except Exception:
            log.exception("re-render %s: could not check who owns the job before file cleanup", job_id)
            return True
        if state is None:
            return False
        owner, status, canceled = state
        if status in RUNNING_STATUSES or status == "done":
            return owner != self.worker_id
        if status in FINAL_STATUSES:  # failed/canceled and unnamed (named returned above): nobody settled it
            return False
        return not canceled  # queued retry overwrites the same path; queued+canceled never runs again

    def _succeed_rerender(self, job_id: str, result: dict, clip_dir: Path, version: int, spec: dict) -> None:
        vid = Path(str((result or {}).get("path") or ""))
        if not vid.is_file() or not storage.within(vid, clip_dir):
            self._fail(job_id, "render_failed", "The edit didn't produce a video. Your credits were returned.")
            return
        thumb = Path(str(result.get("thumbnail_path") or ""))
        thumb_rel = storage.relative(thumb) if result.get("thumbnail_path") and thumb.is_file() and \
            storage.within(thumb, clip_dir) else None
        db = self.sessions()
        try:
            job = db.get(Job, job_id)
            if job is None or job.status not in RUNNING_STATUSES:
                # The job ended while the engine ran: no row will name the new files, so remove them. A queued
                # retry overwrites the same deterministic path itself; do not race a replacement worker.
                if job is None or job.status in FINAL_STATUSES:
                    rels = (storage.relative(vid), thumb_rel)
                    if not self._rerender_cleanup_keeps_files(job_id, rels):
                        storage.remove_file(rels[0])
                        if thumb_rel:
                            storage.remove_file(thumb_rel)
                return
            clip = (db.query(Clip).filter(Clip.id == job.clip_id, Clip.user_id == job.user_id,
                                          Clip.deleted_at.is_(None)).one_or_none())
            # The clip may be deleted or the job canceled while the engine ran: neither may settle the new
            # file or leave it behind (no row names it, so retention would never delete it).
            if clip is None or self._cancel_requested(job_id):
                db.close()
                rels = (storage.relative(vid), thumb_rel)
                if not self._rerender_cleanup_keeps_files(job_id, rels):
                    storage.remove_file(rels[0])
                    if thumb_rel:
                        storage.remove_file(thumb_rel)
                if clip is None:
                    self._fail(job_id, "clip_gone", "That clip was deleted.", meter=result.get("meter"))
                else:
                    self._finish_without_clips(job_id, "canceled", "canceled", "Canceled.",
                                               meter=result.get("meter"))
                return
            now = utcnow()
            cond = [Job.id == job_id, Job.status.in_(RUNNING_STATUSES), Job.cancel_requested.is_(False)]
            if not self.privileged:  # only the worker that owns the claim may settle it
                cond.append(Job.worker_id == self.worker_id)
            res = db.execute(update(Job).where(*cond)
                             .values(status="done", stage="done", progress=1.0, finished_at=now,
                                     credits_charged=job.credits_reserved, meter=_safe_meter(result.get("meter"))))
            if res.rowcount != 1:  # a cancel landed after the check above: drop the new files and end canceled
                db.rollback()
                state = db.query(Job.worker_id, Job.status, Job.cancel_requested).filter(Job.id == job_id).one_or_none()
                if state is not None and not self.privileged:
                    owner, status, canceled = state
                    if status in RUNNING_STATUSES and owner != self.worker_id:
                        return  # another worker re-claimed it: its files and state are not ours to touch
                    if status not in FINAL_STATUSES and not canceled:
                        return  # queued for a retry, which overwrites the same path itself
                    rels = [r for r in (storage.relative(vid), thumb_rel) if r]
                    if (db.query(Clip.id).filter(or_(Clip.path.in_(rels),
                                                     Clip.thumbnail_path.in_(rels))).first() is not None
                            or db.query(ClipVersion.id).filter(
                                or_(ClipVersion.path.in_(rels),
                                    ClipVersion.thumbnail_path.in_(rels))).first() is not None):
                        return  # a replacement settled these exact files done: rows name them (#299)
                storage.remove_file(storage.relative(vid))
                if thumb_rel:
                    storage.remove_file(thumb_rel)
                self._finish_without_clips(job_id, "canceled", "canceled", "Canceled.",
                                           meter=result.get("meter"))
                self._release_inputs(job_id)
                return
            duration = float(result.get("duration_s") or clip.duration_s or 0)
            db.add(ClipVersion(clip_id=clip.id, user_id=clip.user_id, version=version, path=storage.relative(vid),
                               thumbnail_path=thumb_rel, size_bytes=vid.stat().st_size, duration_s=duration,
                               spec=spec, job_id=job_id, credits_charged=job.credits_reserved))
            clip.path = storage.relative(vid)
            clip.thumbnail_path = thumb_rel or clip.thumbnail_path
            clip.size_bytes = vid.stat().st_size
            clip.duration_s = duration
            clip.version = version
            clip.spec = spec
            if result.get("memes_used"):
                clip.memes_used = [str(m)[:200] for m in result["memes_used"]][:20]
            if clip.chapters is not None and isinstance(result.get("chapters"), list):  # a highlights edit
                clip.chapters = clean_chapters(result["chapters"])
                clip.end_s = duration
            ledger.settle(db, job_id, job.credits_reserved)
            db.commit()
        except Exception:
            db.rollback()
            log.exception("re-render %s: saving the new version failed", job_id)
            db.close()
            # No row names the new files after the rollback, so retention would leak them (#279) — unless the
            # job now belongs to a replacement worker or awaits a retry, which owns the same path itself
            # (the late-result guards above). When in doubt (state unreadable) keep them: a leak beats
            # deleting a live worker's output.
            keep = True
            try:
                state_db = self.sessions()
                try:
                    state = state_db.query(Job.worker_id, Job.status, Job.cancel_requested).filter(
                        Job.id == job_id).one_or_none()
                finally:
                    state_db.close()
                if state is not None:
                    owner, status, _canceled = state
                    # Only files on a job still running under us are ours to delete: a replacement may own
                    # the job (running or done, its ClipVersion naming these paths), and a queued retry
                    # overwrites the same path itself — keeping beats deleting either one's output. The
                    # same rule guards a privileged caller (its worker_id differs from the owner's).
                    keep = owner != self.worker_id or status not in RUNNING_STATUSES
            except Exception:
                log.exception("re-render %s: could not check who owns the job after a save failure", job_id)
            if not keep:
                storage.remove_file(storage.relative(vid))
                if thumb_rel:
                    storage.remove_file(thumb_rel)
            self._fail(job_id, "engine_crashed", "Something went wrong while saving your edit.")
            return
        finally:
            db.close()

    def _source(self, db: Session, job: Job) -> str:
        if job.source_kind == "url":
            return ssrf.validate_url(job.source_url or "")  # re-checked: DNS may have changed since creation
        up = db.query(Upload).filter(Upload.id == job.upload_id, Upload.user_id == job.user_id,
                                     Upload.deleted_at.is_(None)).one_or_none()
        path = storage.resolve(up.path) if up is not None else None
        if path is None or not path.is_file():
            raise EngineError("source_unavailable", "The uploaded file is gone. Upload it again.")
        return str(path)

    def _heartbeat(self, job_id: str, stop: threading.Event, started: float) -> None:
        limit = settings.job_timeout_minutes * 60
        while not stop.wait(settings.job_heartbeat_s):
            try:
                self._update(job_id, heartbeat_at=utcnow())
            except Exception:
                log.exception("heartbeat failed for %s", job_id)
            if time.monotonic() - started > limit:
                log.error("job %s exceeded %s minutes; failing it and restarting the worker", job_id,
                          settings.job_timeout_minutes)
                self._fail(job_id, "timeout", "Your job took too long and was stopped. Your credits were returned.")
                self._release_inputs(job_id)
                if os.environ.get("SAAS_WORKER_EXIT_ON_TIMEOUT", "1") == "1":
                    # B-S9 + reviewer LOW: os._exit orphans engine child processes (ffmpeg/yt-dlp).
                    # Kill the process TREE first — taskkill /T on Windows (production), SIGTERM to the
                    # process group elsewhere — then exit for the supervisor restart.
                    try:
                        if os.name == "nt":
                            import subprocess as _sp

                            _sp.run(["taskkill", "/PID", str(os.getpid()), "/T", "/F"],
                                    capture_output=True, timeout=10, stdin=_sp.DEVNULL)
                        else:
                            import signal as _signal

                            os.killpg(os.getpgid(0), _signal.SIGTERM)
                    except Exception:
                        pass
                    os._exit(3)  # the engine thread can't be interrupted; the supervisor restarts us
                # With exit disabled the engine thread keeps running against a now-final job: its
                # guarded transitions reject the result, but compute continues to the next stage
                # boundary. This mode is a debugging aid, not a production setting.
                return

    # ---- endings ----------------------------------------------------------------------------------

    def _release_inputs(self, job_id: str) -> None:
        """Once a job is final its inputs go: the engine's scratch dir (source download, transcript) and,
        for an upload, the uploaded source file. Clips stay until retention.

        A clip job that ended without Shorts (failed, canceled) also loses what the engine wrote before it stopped:
        a Short rendered before the customer pressed Cancel has no row, and retention only deletes files a row
        names, so it would otherwise stay on the server for good."""
        db = self.sessions()
        try:
            job = db.get(Job, job_id)
            if job is None or job.status == "queued":
                return  # waiting for AI capacity: the fetched source stays for the next try (yt-dlp reuses it)
            if not self.privileged and job.status in RUNNING_STATUSES and job.worker_id not in (None, self.worker_id):
                return  # a stale worker must not delete the inputs its replacement is rendering from
            storage.remove_tree(storage.job_dir(job.user_id, job.id) / "work")
            if job.status in ("failed", "canceled") and job.kind != "rerender":
                storage.remove_tree(storage.job_dir(job.user_id, job.id))
            if job.status in FINAL_STATUSES and job.upload_id:
                up = db.query(Upload).filter(Upload.id == job.upload_id, Upload.user_id == job.user_id).one_or_none()
                if up is not None and up.deleted_at is None:
                    storage.remove_file(up.path)
                    up.deleted_at = utcnow()
                    db.commit()
        except Exception:
            db.rollback()
            log.exception("job %s: releasing inputs failed", job_id)
        finally:
            db.close()

    def _succeed(self, job_id: str, result: dict, out_dir: Path, *, remote: bool = False) -> None:
        clips_in = result.get("clips") if isinstance(result, dict) else None
        if not clips_in:
            self._fail(job_id, "no_clips", "We couldn't find any good moments in that video. Your credits were returned.",
                       meter=(result or {}).get("meter"))
            return
        db = self.sessions()
        try:
            job = db.get(Job, job_id)
            if job is None or job.status not in RUNNING_STATUSES:
                return
            rows = []
            formats: list = []  # (the clip's row, the engine's other frames of it)
            lost_frames: list = []
            for i, c in enumerate(clips_in):
                vid = Path(str(c.get("path", "")))
                if not vid.is_file() or not storage.within(vid, out_dir):
                    log.error("job %s: engine returned a path outside its folder: %s", job_id, vid)
                    continue
                thumb = Path(str(c.get("thumbnail_path") or ""))
                thumb_rel = storage.relative(thumb) if c.get("thumbnail_path") and thumb.is_file() and \
                    storage.within(thumb, out_dir) else None
                bundle = {}
                for key, src_key in (("manifest_path", "manifest_path"), ("source_path", "source_excerpt_path")):
                    p = Path(str(c.get(src_key) or ""))
                    bundle[key] = storage.relative(p) if c.get(src_key) and p.is_file() and storage.within(p, out_dir) \
                        else None
                rows.append(Clip(job_id=job.id, user_id=job.user_id, idx=i, path=storage.relative(vid),
                                 manifest_path=bundle["manifest_path"], source_path=bundle["source_path"], version=1,
                                 spec={},
                                 thumbnail_path=thumb_rel, size_bytes=vid.stat().st_size,
                                 duration_s=float(c.get("duration_s") or 0), start_s=float(c.get("start_s") or 0),
                                 end_s=float(c.get("end_s") or 0), title=str(c.get("title") or "")[:200],
                                 description=str(c.get("description") or "")[:5000],
                                 hashtags=[str(h)[:60] for h in (c.get("hashtags") or [])][:30],
                                 score=float(c.get("score") or 0), language=str(c.get("language") or "")[:8],
                                 memes_used=[str(m)[:200] for m in (c.get("memes_used") or [])][:20],
                                 **_score_fields(c), aspect=_aspect(c.get("aspect")),
                                 chapters=clean_chapters(c.get("chapters"))))
                formats.append((rows[-1], c.get("renditions")))
            if not rows:
                db.close()
                self._fail(job_id, "no_clips", "We couldn't produce clips from that video. Your credits were returned.")
                return
            src = result.get("source") or {}
            try:
                actual_s = float(src.get("duration_s") or 0)
            except (TypeError, ValueError):
                actual_s = 0.0
            # A remote runner's report is untrusted: charge on the duration probed at creation (the accepted
            # quote), not what it claims (#136). A local engine measures the file we fetched ourselves.
            probed_s = float(job.source_duration_s or 0)
            if remote and probed_s > 0:
                if actual_s > 0 and abs(actual_s - probed_s) > budget.TOLERANCE_S:
                    log.warning("job %s: runner reported a %.1fs source; probed %.1fs (charged on the probed length)",
                                job_id, actual_s, probed_s)
                actual_s = probed_s
            # max(ceil(source minutes), 3 x ceil(finished minutes)), measured. The hold must cover it: topped up as
            # far as the balance goes, else only the Shorts it pays for are kept (saas.jobs.budget.fit).
            free = job.funding == "free"
            made = len(rows)
            target_s = _highlights_target(job)
            motion = (job.options or {}).get("output") == "motion"
            if motion:  # one video, charged as quoted at confirmation, or less when it came out shorter
                motion_words(rows[0], job)
                kept, charge, basis = 1, min(service.motion_credits(rows[0].duration_s),
                                             ledger.held(db, job_id)["minutes"]), "finished"
            elif target_s:  # a highlights video: charged as quoted, a finished output of at most its target length
                kept, charge, basis = budget.fit(db, job_id, [min(float(r.duration_s or 0), target_s) for r in rows],
                                                 job.source_duration_s, free=free)
            else:
                kept, charge, basis = budget.fit(db, job_id, [float(r.duration_s or 0) for r in rows],
                                                 actual_s if actual_s > 0 else job.source_duration_s, free=free)
            rows, dropped = rows[:kept], rows[kept:]
            shorts = len(rows) if free else 0
            gate = self._gates.get(job_id)
            stopped = gate.stopped if gate is not None else None
            if stopped is None and result.get("stopped_by") == "ai_busy":
                stopped = "ai"  # the AI ran out of capacity after these Shorts; they are kept and paid for
            if dropped:
                stopped = "free" if free else "balance"
            try:
                found = max(int(result.get("moments_found") or made), made)
            except (TypeError, ValueError):
                found = made
            asked = (job.options or {}).get("clips", made)
            if (stopped is None and found > len(rows) and (asked == "auto" or len(rows) < service.wanted_clips(
                    asked, job.source_duration_s or 0))
                    and budget.affordable(db, job, int((job.options or {}).get("max_clip_seconds", 60))) <= len(rows)):
                stopped = "free" if free else "balance"  # e.g. a render elsewhere was sent only what the balance paid
            notes = list(dict.fromkeys(customer_note(w)[:300] for w in (result.get("warnings") or []) if w))[:10]
            lead = budget.shortfall_note(asked=asked, found=found, made=len(rows), stopped=stopped)
            prompt = (job.options or {}).get("prompt")
            if prompt and stopped is None and not motion:  # a search found only so many: say so in its own words
                lead = prompt_note(asked=asked, found=found, prompt=prompt) or lead
            if motion:
                lead = motion_note(job)
            if target_s:
                lead = highlights_note(rows[0].duration_s if rows else 0.0, target_s, found,
                                       several=bool(job.source_urls))
            if lead:
                notes.insert(0, lead)
            # A cancel that landed during the final render must still win (universe-02 F1): the flag
            # was set while the engine ran; settling here without re-checking charged the user anyway.
            # Refresh on this session (a second session would roll back this one's uncommitted hold on a shared
            # in-memory test connection); this still reads the committed flag downstream of a fresh SELECT.
            db.refresh(job)
            if job.cancel_requested or job.status not in RUNNING_STATUSES:
                db.rollback()
                db.close()
                self._finish_without_clips(job_id, "canceled", "canceled", "Canceled. Your credits were returned.",
                                           meter=result.get("meter"))
                self._release_inputs(job_id)
                return
            now = utcnow()
            cond = [Job.id == job_id, Job.status.in_(RUNNING_STATUSES), Job.cancel_requested.is_(False)]
            if not self.privileged:  # only the worker that owns the claim may settle it
                cond.append(Job.worker_id == self.worker_id)
            res = db.execute(update(Job).where(*cond)
                             .values(status="done", stage="done", progress=1.0, finished_at=now, credits_charged=charge,
                                     credits_reserved=ledger.held(db, job_id)["minutes"],
                                     charge_basis=basis, shorts_charged=shorts, notes=notes,
                                     meter=_safe_meter(_with_earlier_spend(job, result.get("meter"))),
                                     source_title=(str(src.get("title"))[:300] if src.get("title") else job.source_title)))
            if res.rowcount != 1:  # a cancel landed after the check above: take the canceled path instead
                db.rollback()
                self._finish_without_clips(job_id, "canceled", "canceled", "Canceled.",
                                           meter=result.get("meter"))
                self._release_inputs(job_id)
                return
            for r in rows:
                db.add(r)
            db.flush()
            # The other frames of each clip: rows of their own (download, package and posting work per clip), never
            # counted as Shorts or finished minutes, which were settled on the clips above.
            # Only the paid-for clips' frames: a clip the balance did not cover goes with every frame of it.
            kept_ids = {id(r) for r in rows}
            extra = [r for first, made in formats if id(first) in kept_ids
                     for r in _format_rows(first, made, out_dir, job_id)]
            lost_frames = [made for first, made in formats if id(first) not in kept_ids]
            for r in extra:
                db.add(r)
            db.flush()
            for r in (*rows, *extra):
                db.add(ClipVersion(clip_id=r.id, user_id=r.user_id, version=1, path=r.path,
                                   thumbnail_path=r.thumbnail_path, size_bytes=r.size_bytes, duration_s=r.duration_s,
                                   spec={}, job_id=job_id))
            ledger.settle(db, job_id, charge, shorts=len(rows))
            db.commit()
        except Exception:
            db.rollback()
            log.exception("job %s: saving results failed", job_id)
            db.close()
            self._fail(job_id, "engine_crashed", "Something went wrong while saving your clips.")
            return
        finally:
            db.close()
        for r in dropped:  # made, but not paid for: their files go now (no row will ever point at them)
            video = storage.resolve(r.path)
            for rel in (r.path, r.thumbnail_path, r.manifest_path, r.source_path):
                if rel:
                    storage.remove_file(rel)
            if video is not None:
                storage.remove_tree(video.with_name(f"{video.stem}_assets"))
        for made in lost_frames:  # the other frames of those clips, likewise
            for r in made if isinstance(made, list) else []:
                for key in ("path", "thumbnail_path"):
                    p = Path(str((r or {}).get(key) or "")) if isinstance(r, dict) else None
                    if p is not None and str(p) and p.is_file() and storage.within(p, out_dir):
                        p.unlink(missing_ok=True)

    def _finish_without_clips(self, job_id: str, status: str, code: str, message: str,
                              meter: Optional[dict] = None) -> None:
        db = self.sessions()
        try:
            now = utcnow()
            meter = _with_earlier_spend(db.get(Job, job_id), meter)
            cond = [Job.id == job_id, Job.status.in_(RUNNING_STATUSES + ("queued",))]
            if not self.privileged:  # only the owner (or a queued job being canceled) may end it
                cond.append(or_(Job.worker_id == self.worker_id,
                                and_(Job.status == "queued", Job.cancel_requested.is_(True))))
            res = db.execute(update(Job).where(*cond)
                             .values(status=status, stage=status, finished_at=now, credits_charged=0,
                                     credits_reserved=0,
                                     error_code=code, error_message=message[:500], meter=_safe_meter(meter)))
            if res.rowcount == 1:
                ledger.release(db, job_id, note="Job canceled" if status == "canceled" else "Job failed")
            db.commit()
        except Exception:
            db.rollback()
            log.exception("job %s: could not record %s", job_id, status)
        finally:
            db.close()

    def _fail(self, job_id: str, code: str, message: str, meter: Optional[dict] = None) -> None:
        if code not in _SAFE_ERRORS:
            log.info("job %s failed with engine code %s", job_id, code)
        shown = customer_failure(code, message)
        if shown != message:
            log.info("job %s failed (%s): %s", job_id, code, str(message)[:1000])
        self._finish_without_clips(job_id, "failed", code[:40], shown, meter)

    # ---- waiting for AI capacity ------------------------------------------------------------------

    def _ai_wait(self) -> float:
        probe_wait = getattr(self.engine, "ai_wait", None)
        if probe_wait is None:
            return 0.0
        try:
            wait = float(probe_wait() or 0.0)
        except Exception:
            log.exception("asking the engine for AI capacity failed")
            return 0.0
        return wait if wait > 0 and wait == wait else 0.0

    def _defer(self, job_id: str, retry_after: Optional[float], meter: Optional[dict] = None, *,
               stage: str = AI_WAIT_STAGE, timeout_code: str = "ai_busy_timeout") -> None:
        """Every AI model is at its limit: the job goes back to the queue until the provider's retry-after (at least 2
        minutes, doubling with each wait up to SAAS_JOB_AI_RETRY_MAX_MINUTES), keeping everything it holds. The hold
        stays as it is (a finalised hold can never be taken again, so releasing and reserving anew could not work),
        and the job is still settled once, when it finishes. A wait is not an attempt (recover_stuck counts those).
        Past SAAS_JOB_AI_WAIT_MAX_HOURS since its first wait it fails as ai_busy_timeout and is refunded.
        A motion job waiting for a GitHub runner waits the same way (stage waiting_runner, failing as no_runner)."""
        db = self.sessions()
        try:
            job = db.get(Job, job_id)
            if job is None:
                return
            now = utcnow()
            since = job.ai_wait_since or now
            deadline = since + timedelta(hours=float(settings.job_ai_wait_max_hours))
            canceled = bool(job.cancel_requested)
            waits = int(job.ai_waits or 0)
            spent = merge_meters(job.meter, meter)  # each try's spend adds up while the job waits
        finally:
            db.close()
        if canceled:  # claim skips a flagged job, so queued it would hold its credits forever
            self._finish_without_clips(job_id, "canceled", "canceled", "Canceled.", meter=meter)
            self._release_inputs(job_id)
            return
        if now >= deadline:
            self._fail(job_id, timeout_code, "The wait ran too long.", meter=meter)
            self._release_inputs(job_id)
            return
        try:
            wait = float(retry_after) if retry_after is not None else 0.0
        except (TypeError, ValueError):
            wait = 0.0
        backoff = 120.0 * (2 ** min(waits, 10))
        cap = max(60.0, float(settings.job_ai_retry_max_minutes) * 60)
        wait = min(max(wait if wait == wait else 0.0, backoff), cap)
        resume = min(now + timedelta(seconds=wait), deadline)
        moved = self._update(job_id, status="queued", stage=stage, progress=0.0, worker_id=None,
                             not_before=resume, ai_wait_since=since, ai_waits=waits + 1,
                             attempts=Job.attempts - 1, meter=spent)
        if not moved:
            return
        log.info("job %s: %s; back in the queue until %s (wait %d)", job_id,
                 "no runner is free" if stage == RUNNER_WAIT_STAGE else "the AI is at capacity",
                 resume.isoformat(timespec="seconds"), waits + 1)
        db = self.sessions()
        try:
            flagged = db.query(Job.cancel_requested).filter(Job.id == job_id).scalar()
        finally:
            db.close()
        if flagged:  # canceled while it was being put back: end it now rather than hold its credits
            self._finish_without_clips(job_id, "canceled", "canceled", "Canceled.")
            self._release_inputs(job_id)

    # ---- maintenance ------------------------------------------------------------------------------

    def recover_stuck(self) -> dict:
        db = self.sessions()
        out = {"requeued": 0, "failed": 0}
        try:
            from ..models.render import HELD, RenderDispatch

            now = utcnow()
            cutoff = now - timedelta(minutes=settings.job_stuck_minutes)
            now_ts = int(now.timestamp())
            stuck = (db.query(Job).filter(Job.status.in_(RUNNING_STATUSES),
                                          or_(Job.heartbeat_at.is_(None), Job.heartbeat_at < cutoff)).limit(100).all())
            for job in stuck:
                # A hand-off the monitor still holds (a runner is on it, or waiting for a fallback) settles the
                # job itself; requeuing it here would run a second copy beside the live one. A "local" hand-off
                # is not held: its worker owns the job heartbeat, so a stale one means that worker died.
                # Skip only while the hand-off shows liveness: a dead monitor leaves a stale one behind, and
                # skipping it past the token's life would strand the job forever (#139).
                held = db.query(RenderDispatch).filter(RenderDispatch.job_id == job.id,
                                                       RenderDispatch.state.in_(HELD)).all()
                if any(d.token_exp > now_ts or d.created_at > cutoff for d in held):
                    continue
                failed_now = False
                old_hb = job.heartbeat_at
                cond = [Job.id == job.id, Job.status.in_(RUNNING_STATUSES)]
                cond.append(Job.heartbeat_at.is_(None) if old_hb is None else Job.heartbeat_at == old_hb)
                if job.cancel_requested:
                    # The customer pressed Cancel before the worker died: end it canceled, not
                    # worker_lost (universe-02 F4) — same release path, honest final state.
                    res = db.execute(update(Job).where(*cond).values(
                        status="canceled", stage="canceled", finished_at=utcnow(), credits_charged=0,
                        credits_reserved=0, error_code="canceled", error_message="Canceled."))
                    failed_now = res.rowcount == 1
                    if failed_now:
                        ledger.release(db, job.id, note="Job canceled")
                        out["failed"] += 1
                elif job.attempts < settings.job_max_attempts:
                    res = db.execute(update(Job).where(*cond).values(status="queued", stage="queued", worker_id=None,
                                                                     progress=0.0))
                    out["requeued"] += int(res.rowcount or 0)
                else:
                    res = db.execute(update(Job).where(*cond).values(
                        status="failed", stage="failed", finished_at=utcnow(), credits_charged=0, credits_reserved=0,
                        error_code="worker_lost", error_message="Processing stopped unexpectedly. Your credits were returned."))
                    failed_now = res.rowcount == 1
                    if failed_now:
                        ledger.release(db, job.id, note="Worker lost the job")
                        out["failed"] += 1
                db.commit()
                if failed_now:
                    self._release_inputs(job.id)
        except Exception:
            db.rollback()
            log.exception("stuck-job recovery failed")
        finally:
            db.close()
        return out

    def maintenance(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._last_maintenance >= 60:
            self._last_maintenance = now
            self.recover_stuck()
            db = self.sessions()
            try:
                from ..billing import service as billing

                billing.grant_due_subscription_credits(db)
                billing.expire_ended_subscriptions(db)
                billing.release_stale_promo_holds(db)
                db.commit()
            except Exception:
                db.rollback()
                log.exception("billing maintenance failed")
            finally:
                db.close()
        if force or now - self._last_retention >= 3600:
            self._last_retention = now
            db = self.sessions()
            try:
                service.cleanup_retention(db)
            except Exception:
                db.rollback()
                log.exception("retention cleanup failed")
            finally:
                db.close()

    def run_forever(self) -> None:
        from ..render import dispatcher as render_dispatcher

        log.info("worker %s started (engine=%s)", self.worker_id, getattr(self.engine, "name", "?"))
        while not self.stop.is_set():
            try:
                self.maintenance()
                if render_dispatcher.run_fallback(self):
                    continue
                if not render_dispatcher.may_claim(self):  # the remote backend is full: clip jobs wait in the queue,
                    if self.run_one(kinds=("rerender",)) is None:  # editor re-renders (always local) do not
                        self.stop.wait(settings.worker_poll_s)
                    continue
                if self.run_one() is None:
                    self.stop.wait(settings.worker_poll_s)
            except Exception:
                log.exception("worker loop error")
                self.stop.wait(5)
        log.info("worker %s stopped", self.worker_id)


def prompt_note(*, asked, found: int, prompt: str) -> Optional[str]:
    """A search's lead note: how many moments matched the prompt, when that is fewer than asked or the job asked
    for as many as possible. None when every Short asked for was found."""
    about = str(prompt).strip()
    about = about if len(about) <= 60 else about[:60].rsplit(" ", 1)[0] + "\u2026"
    if asked == "auto":
        return (f"{found} moment{'' if found == 1 else 's'} in this video match"
                f"{'es' if found == 1 else ''} \u201c{about}\u201d.")
    try:
        if found < int(asked):
            return f"Only {found} of the {int(asked)} Shorts you asked for match \u201c{about}\u201d."
    except (TypeError, ValueError):
        pass
    return None


def motion_words(row: Clip, job: Job) -> None:
    """A motion video's words: the publish package its script's check wrote, in the language's own title style, with
    the credit its voice's licence asks for (CC BY) appended to the description."""
    from app.motion.worker import credits

    post = (job.script or {}).get("post") or {}
    row.title = str(post.get("title") or job.source_title or "")[:200]
    owed = "\n".join(credits(str((job.options or {}).get("voice") or "")))
    row.description = "\n\n".join(p for p in (str(post.get("description") or "")[:4800], owed) if p)
    row.hashtags = [str(h)[:60] for h in post.get("hashtags") or []][:30]
    row.language = str((job.options or {}).get("language") or "")[:8]
    row.start_s, row.end_s = 0.0, float(row.duration_s or 0)


def motion_note(job: Job) -> Optional[str]:
    """A motion video's lead note: the facts it carries that the check could not confirm and the customer did."""
    n = sum(1 for c in ((job.script or {}).get("checks") or {}).values() if (c or {}).get("flagged"))
    return f"You confirmed {n} fact{'s' if n != 1 else ''} our check could not confirm." if n else None


def _highlights_target(job: Job) -> float:
    """A highlights job's target length in seconds, 0 for a Shorts job."""
    opts = job.options or {}
    return float(int(opts.get("minutes") or 5) * 60) if opts.get("output") == "highlights" else 0.0


def highlights_note(made_s: float, target_s: float, found: int, *, several: bool = False) -> Optional[str]:
    """A highlights job's lead note, when the video came out well short of the length asked for."""
    if made_s >= 0.85 * target_s:
        return None
    m, s = divmod(int(round(made_s)), 60)
    return f"{'These videos' if several else 'This video'} had {found} strong moments, enough for {m}:{s:02d} of highlights."


def clean_chapters(raw) -> Optional[list]:
    """A highlights video's chapters as the engine sent them, bounded; None for a Short."""
    if not isinstance(raw, list):
        return None
    out = []
    for c in raw[:100]:
        if not isinstance(c, dict):
            continue
        num = {k: round(float(c.get(k) or 0), 2) for k in ("start_s", "end_s", "source_start_s", "source_end_s")
               if isinstance(c.get(k), (int, float)) and not isinstance(c.get(k), bool)}
        url = str(c.get("source_url") or "")
        out.append({**num, "title": str(c.get("title") or "")[:80],
                    "source_index": int(c.get("source_index") or 0) if str(c.get("source_index") or 0).isdigit() else 0,
                    "source_title": str(c.get("source_title") or "")[:300],
                    "source_url": url[:2000] if url.startswith(("https://", "http://")) else ""})
    return out


def _aspect(raw) -> Optional[str]:
    text = str(raw or "").strip()
    return text if text in service.ASPECTS else None


def _score_fields(c: dict) -> dict:
    """The shown score's reason and parts as the engine sent them (bounded), or none from an engine without them."""
    parts = c.get("score_parts")
    if not isinstance(parts, dict):
        return {}
    clean = {}
    for key in ("hook", "pacing", "completeness", "story", "relevance"):
        value = parts.get(key)
        clean[key] = round(max(0.0, min(100.0, float(value))), 1) if isinstance(value, (int, float)) else None
    return {"score_reason": str(c.get("score_reason") or "")[:200], "score_parts": clean}


def _format_rows(first: Clip, renditions, out_dir: Path, job_id: str) -> list:
    """Clip rows for the other frames and the translated versions the engine rendered of ``first``: each file checked
    to be in the job's folder. A translated version (a registry ``language`` of its own) carries its own words."""
    rows = []
    for r in renditions if isinstance(renditions, list) else []:
        if not isinstance(r, dict) or _aspect(r.get("aspect")) is None:
            continue
        language = str(r.get("language") or "")
        translated = bool(language) and languages.get(language) is not None and language != first.language
        if language and not translated:
            continue  # a version in a language we do not list (or the clip's own) is not a translation we made
        vid = Path(str(r.get("path") or ""))
        if not vid.is_file() or not storage.within(vid, out_dir):
            log.error("job %s: engine returned a format outside its folder: %s", job_id, vid)
            continue
        thumb = Path(str(r.get("thumbnail_path") or ""))
        thumb_rel = storage.relative(thumb) if r.get("thumbnail_path") and thumb.is_file() and \
            storage.within(thumb, out_dir) else None
        rows.append(Clip(job_id=first.job_id, user_id=first.user_id, idx=first.idx, path=storage.relative(vid),
                         manifest_path=None, source_path=None, version=1, spec={}, thumbnail_path=thumb_rel,
                         size_bytes=vid.stat().st_size, duration_s=float(r.get("duration_s") or first.duration_s),
                         start_s=first.start_s, end_s=first.end_s,
                         title=str(r.get("title") or "")[:200] if translated else first.title,
                         description=str(r.get("description") or "")[:5000] if translated else first.description,
                         hashtags=([str(h)[:60] for h in (r.get("hashtags") or [])][:30] if translated
                                   else list(first.hashtags or [])),
                         score=first.score, language=language if translated else first.language,
                         memes_used=[], score_reason=first.score_reason, score_parts=first.score_parts,
                         aspect=_aspect(r.get("aspect")), primary_id=first.id))
    return rows


def _safe_meter(meter) -> dict:
    return meter if isinstance(meter, dict) else {}


def merge_meters(a: object, b: object) -> dict:
    """Sum two app.clipper.metering summaries (numbers add, nested buckets merge)."""
    out = dict(b) if isinstance(b, dict) else {}
    for k, v in (a.items() if isinstance(a, dict) else []):
        mine = out.get(k)
        if isinstance(v, bool) or isinstance(mine, bool):
            out.setdefault(k, v)
        elif isinstance(v, (int, float)) and isinstance(mine, (int, float)):
            out[k] = round(mine + v, 2)
        elif isinstance(v, dict):
            out[k] = merge_meters(v, mine if isinstance(mine, dict) else {})
        elif k not in out:
            out[k] = v
    return out


def _with_earlier_spend(job: Optional[Job], meter) -> dict:
    """This run's meter, plus what the job's earlier tries spent while it waited for AI capacity (kept on the row)."""
    if job is not None and int(job.ai_waits or 0) > 0 and isinstance(job.meter, dict) and job.meter:
        return merge_meters(job.meter, meter)
    return _safe_meter(meter)


def wait_for_exit(pid: int) -> bool:
    """Block until process `pid` (the supervisor) exits: True then, False when it cannot be watched.

    Never by reading stdin: on Windows a thread blocked reading a pipe stalls every other use of that handle, and DLL
    loads and child processes touch it, so the first job froze while importing the clipper (2026-12-01)."""
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE: a handle to wait on, no other rights
        if not handle:
            return kernel32.GetLastError() == 87  # ERROR_INVALID_PARAMETER: no such process, so it is gone
        try:
            kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)
        finally:
            kernel32.CloseHandle(handle)
        return True
    while True:
        try:
            os.kill(pid, 0)  # signal 0 only checks that the process exists (POSIX)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        time.sleep(5)


def main(argv: Optional[list[str]] = None) -> int:
    os.environ.setdefault("DOOMSCROLLER_ENV_FILE", "")  # before anything can import app.config
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from ..db import init_db

    init_db()
    stop = threading.Event()

    def _stop(_sig, _frame) -> None:
        log.info("shutdown requested; finishing the current job")
        stop.set()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _stop)  # Windows console close / CTRL_BREAK
    parent = os.environ.get("SAAS_WORKER_PARENT_PID", "")
    if parent.isdigit():
        def _watch_parent() -> None:
            if wait_for_exit(int(parent)):
                log.info("supervisor gone; stopping after the current job")
                stop.set()

        threading.Thread(target=_watch_parent, daemon=True, name="parent-watch").start()
    Worker(stop_event=stop).run_forever()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
