"""The whole clipper run, and the queue that lets it run unattended."""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional, Sequence

from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.db import session_scope
from app.models import ClipJob, Video, VideoStatus

from . import ai
from .broll import StockSession, credit_line
from .edit import EditPlan, attach_stock, build_edit
from .ingest import IngestError, SourceVideo, fetch, is_url, too_short, will_download
from .media import Interrupted, MediaError, probe, require_space, require_tools
from .moments import Moment, clashes, pick_speech, pick_visual, rank_windows, speech_left
from .render import HEIGHT, WIDTH, ClipPlan, can_tone_map, render_moment
from .signals import analyse
from .transcribe import DeepgramRefused, TranscribeError, transcribe

log = logging.getLogger(__name__)

_NOTHING_NEW = "nothing new: every usable moment in this video has already been used or rejected"

Progress = Callable[[str], None]

# Rendering is CPU-heavy, so one job at a time. Holding this also proves that any
# row still marked running was orphaned by a crash or restart.
_queue_lock = threading.Lock()
# A job stopped this many times is probably what is stopping things.
_MAX_ATTEMPTS = 3
_FINISH_RETRY_SECONDS = (1, 3, 10)


def _require_disk_space() -> None:
    require_space(settings.content_path, settings.clip_min_free_mb * 1024 * 1024)


def _clip_id(src: SourceVideo, moment: Moment) -> str:
    return f"{src.source_id}_{int(moment.start)}_{int(moment.end)}"


def _find_row(db, src: SourceVideo, moment: Moment) -> Optional[Video]:
    return db.execute(
        select(Video).where(Video.source == src.source, Video.source_id == _clip_id(src, moment))
    ).scalar_one_or_none()


def _clip_view(video_id: str, path: str, title: str, duration: float, moment: Moment, ai_used: bool) -> dict:
    return {
        "id": video_id, "path": path, "title": title, "hook": moment.hook,
        "start": round(moment.start, 2), "end": round(moment.end, 2),
        "duration": duration, "score": round(moment.score, 2),
        "kind": moment.kind, "reason": moment.reason, "ai_used": ai_used,
    }


def _cut_quality(kind: str, by_ai: bool) -> int:
    """Motion cuts, then speech cut by rules, then speech the AI really picked and edited."""
    if kind != "speech":
        return 0
    return 2 if by_ai else 1


@dataclass(frozen=True)
class _EarlierClip:
    clip_id: str
    moment: Moment
    status: VideoStatus
    view: dict
    job_id: Optional[str] = None
    upload_interrupted: bool = False

    @property
    def in_play(self) -> bool:
        """Not rejected or published, so its file is still needed."""
        return self.status not in (VideoStatus.REJECTED, VideoStatus.PUBLISHED)

    @property
    def on_disk(self) -> bool:
        return bool(self.view["path"] and os.path.exists(self.view["path"]))

    @property
    def lost(self) -> bool:
        """Someone may still want this clip, and its file has gone. An interrupted upload waits for Retry instead."""
        return self.in_play and not self.on_disk and not self.upload_interrupted

    def blocks(self, kind: str, by_ai: bool = False) -> bool:
        """Whether this clip rules out a new clip of its footage. A rejected one counts: that footage was seen.

        Not for a better kind of cut. Motion cuts through a talk during a Deepgram outage, a rule-based
        pick, or an AI pick whose edit fell back, say nothing about what a proper cut of the same footage would be.
        """
        if self.status != VideoStatus.REJECTED:
            return True
        return _cut_quality(kind, by_ai) <= _cut_quality(self.moment.kind, self.view["ai_used"])


def _earlier_clips(src: SourceVideo) -> list[_EarlierClip]:
    """Clips already made from this source.

    An interrupted upload counts, because it may be on the channel. Any other failure is not a clip.
    """
    with session_scope() as db:
        rows = db.execute(
            select(Video).where(
                Video.source == src.source,
                Video.source_id.startswith(f"{src.source_id}_", autoescape=True),
            )
        ).scalars().all()
        earlier = []
        for row in rows:
            if row.status == VideoStatus.FAILED and not row.upload_interrupted:
                continue
            meta = row.meta or {}
            if meta.get("clip_parent") == src.source_id and "clip_start" in meta:
                moment = Moment(
                    meta["clip_start"], meta["clip_end"], title=row.title or "", hook=meta.get("clip_hook") or "",
                    reason=meta.get("clip_reason") or "", score=meta.get("clip_score") or 0.0,
                    kind=meta.get("clip_kind", "visual"), description=meta.get("clip_description") or "",
                    tags=tuple(meta.get("clip_tags") or ()), by_ai=bool(meta.get("clip_by_ai")),
                )
                view = _clip_view(row.id, row.transformed_path, row.title, float(row.duration_sec or 0), moment,
                                  bool(meta.get("clip_ai_used")))
                earlier.append(_EarlierClip(row.source_id, moment, row.status, view, meta.get("clip_job"),
                                            row.upload_interrupted))
        return earlier


def _existing_row(src: SourceVideo, moment: Moment) -> tuple[Optional[VideoStatus], Optional[str], Optional[dict]]:
    """Status, id and saved summary of the row for this exact moment, if any."""
    with session_scope() as db:
        row = _find_row(db, src, moment)
        if row is None:
            return None, None, None
        path = row.transformed_path
        return row.status, row.id, {
            "path": path, "exists": bool(path and os.path.exists(path)),
            "title": row.title, "duration": row.duration_sec,
            "upload_interrupted": row.upload_interrupted,
            "ai_used": bool((row.meta or {}).get("clip_ai_used")),
        }


def _save_clip(src: SourceVideo, moment: Moment, path: str, duration: float, *, language: str,
               auto_queue: bool, credit: str = "", job_id: Optional[str] = None,
               ai_used: bool = False) -> tuple[str, VideoStatus]:
    """Record a finished render without undoing anything a person decided."""
    now = datetime.now(timezone.utc)
    description = f"{moment.description or src.description[:2000]} {credit}".strip()
    # Empty unless the AI wrote one, so the metadata step falls back to the source's.
    written = f"{moment.description} {credit}".strip() if moment.description else ""
    with session_scope() as db:
        video = _find_row(db, src, moment)
        if video is not None and (video.upload_interrupted
                                  or video.status not in (VideoStatus.FAILED, VideoStatus.PENDING)):
            if video.status not in (VideoStatus.REJECTED, VideoStatus.PUBLISHED):
                # A lost file was re-rendered: the status stands, but the credit and
                # length must describe the file that exists now.
                video.local_path = path
                video.transformed_path = path
                video.duration_sec = int(round(duration))
                video.description = description
                video.meta = {**(video.meta or {}), "llm_description": written, "clip_ai_used": ai_used}
            return video.id, video.status
        if video is None:
            video = Video(source=src.source, source_id=_clip_id(src, moment))
            db.add(video)
        video.source_url = src.url or Path(src.path).name
        video.author = src.author
        video.author_name = src.author_name
        video.title = moment.title or src.title or "Clip"
        video.description = description
        video.language = language
        video.keywords = list(moment.tags) + list(src.keywords)
        video.local_path = path
        video.transformed_path = path
        video.duration_sec = int(round(duration))
        video.width, video.height = WIDTH, HEIGHT
        video.status = VideoStatus.TRANSFORMED if auto_queue else VideoStatus.PENDING
        video.transformed_at = now if auto_queue else None
        video.error = None
        video.meta = {
            "clip_rendered": True,
            "clip_kind": moment.kind,
            "clip_start": moment.start,
            "clip_end": moment.end,
            "clip_score": moment.score,
            "clip_reason": moment.reason,
            "clip_hook": moment.hook,
            "clip_description": moment.description,
            "clip_tags": list(moment.tags),
            "clip_parent": src.source_id,
            "clip_job": job_id or (video.meta or {}).get("clip_job"),
            "clip_by_ai": moment.by_ai,
            "clip_ai_used": ai_used,
            "llm_title": moment.title,
            "llm_description": written,
            **({"mock": True} if src.mock else {}),
        }
        db.flush()
        return video.id, video.status


def clip_source(source: str | SourceVideo, *, count: Optional[int] = None, auto_queue: Optional[bool] = None,
                progress: Optional[Progress] = None, job_id: Optional[str] = None) -> dict:
    """Turn one long video into finished clips.

    ``count`` means new clips: footage that earlier clips used is left alone, so asking
    again gives the next ones. A job that was stopped and run again, known by ``job_id``,
    only makes what it still owes.

    Never raises for a bad input or a failed clip, and keeps any clips already
    made. Only :class:`Interrupted` escapes, because shutting down is not a failure.
    """
    with ai.job_scope() as ai_state:
        return _clip_source(source, count, auto_queue, progress, job_id, ai_state)


def _clip_source(source: str | SourceVideo, count: Optional[int], auto_queue: Optional[bool],
                 progress: Optional[Progress], job_id: Optional[str], ai_state: ai.JobState) -> dict:
    from tasks.pipeline import generate_metadata_for_video

    report = progress or (lambda stage: log.info("clipper: %s", stage))
    count = count or settings.max_clips_per_video
    auto_queue = settings.clip_auto_queue if auto_queue is None else auto_queue
    warnings: list[str] = []
    clips: list[dict] = []
    statuses: list[VideoStatus] = []
    label, kind, language = str(source), "visual", ""
    made = from_earlier_jobs = 0
    more_left: Callable[[], bool] = lambda: False

    def outcome(ok: bool, error: Optional[str] = None) -> dict:
        # It may have stopped on the last thing it was asked, with nothing after it to say so.
        if ai_state.stopped:
            ai_fell_back("")
        result = {
            "ok": ok, "source": label, "kind": kind,
            "queued": VideoStatus.TRANSFORMED in statuses, "clips": clips, "warnings": warnings,
            "language": language,
            # Enough for a "more clips" button: it only has to ask again with this job's source.
            "asked": count, "made": made, "earlier": from_earlier_jobs, "more_possible": more_left(),
            # Whether the AI really did the work, not whether it is installed.
            "ai_used": bool(clips) and all(clip["ai_used"] for clip in clips),
        }
        if error:
            result["error"] = error
        return result

    def warn(message: str) -> None:
        warnings.append(message)
        log.warning("clipper: %s", message)

    def ai_fell_back(consequence: str) -> None:
        """Say why the AI gave nothing. The owner cannot otherwise tell its edit from a fallback."""
        if ai_state.stopped:
            message = (f"{ai_state.problem}, so it was not asked again: the rest of this job ran on rules, "
                       "with plain edits and no B-roll")
        elif ai.available():
            message = f"{consequence}: {ai_state.problem or 'the reply from the AI could not be used'}"
        else:
            message = "OpenCode is not installed, so this job ran on rules: measured picks, plain edits and no B-roll"
        if message not in warnings:
            warn(message)

    def stopped_early(reason: str) -> dict:
        # A job with clips finishes as done, and the job card only shows warnings on those.
        if clips:
            warn(f"the job stopped early, with {len(clips)} of {count} clips made: {reason}")
        return outcome(bool(clips), reason)

    try:
        require_tools()
        _require_disk_space()
        if isinstance(source, SourceVideo):
            src = source
        else:
            if will_download(source):
                report("downloading the video")
            src = fetch(source)
        label = src.title or src.path
        info = probe(src.path)
        if info.duration < settings.clip_source_min_sec:
            return outcome(False, too_short(info.duration))
        if info.is_hdr and not can_tone_map():
            warn("this source is HDR but ffmpeg has no zscale or tonemap filter, so its clips will look washed out")

        earlier = _earlier_clips(src)
        already_mine = [old for old in earlier if job_id and old.job_id == job_id]
        from_earlier_jobs = len(earlier) - len(already_mine)
        for old in already_mine:
            kind = old.moment.kind
            if old.in_play and old.on_disk:
                statuses.append(old.status)
                clips.append(old.view)
        wanted = count - len(already_mine)
        if wanted <= 0 and not any(old.lost for old in earlier):
            more_left = lambda: True  # not worth measuring the whole video to find out
            if clips:
                return outcome(True)
            return outcome(False, "this job has nothing left to make: its clips have all been rejected or published. "
                                  "Paste the video again for new ones.")

        if info.has_audio and settings.deepgram_api_key:
            report("transcribing with Deepgram")
        transcript = None
        try:
            transcript = transcribe(src.path, info)
        except DeepgramRefused as exc:
            # Talk cut on motion, with no captions, is the worst thing to send on to the channel.
            return outcome(False, f"{exc}. Nothing was cut. Fix the key or add credit, then try this video again.")
        except (TranscribeError, MediaError) as exc:
            warn(f"transcription failed, so these clips have no captions and wait for review: {exc}")
            auto_queue = False
        speech = transcript is not None and transcript.is_english_speech
        # A cached transcript or an audio track can run past the end of the picture.
        words = [w for w in transcript.words if w.end <= info.duration] if speech else []
        language = "en" if speech else ""
        if transcript is not None and transcript.words and not speech:
            # Recorded so the channel's language filter can see these clips: unknown ones pass it.
            language = transcript.language
            foreign = bool(language) and not language.lower().startswith("en")
            hold = foreign or transcript.may_be_talk
            if transcript.is_speech:
                warn(f"the speech is in another language ({language}). Only English gets captions and sentence cuts "
                     "for now, so these clips are cut on motion and sound with no captions, and wait for review")
            else:
                heard = f"{len(transcript.words)} words" + (f" in another language ({language})" if foreign else "")
                held = ", and wait for review" if hold else ""
                warn(f"Deepgram heard {heard}, too few or too unclear for captions, "
                     f"so these clips are cut on motion and sound{held}")
            auto_queue = auto_queue and not hold
        if info.has_audio and transcript is None and not settings.deepgram_api_key:
            warn("DEEPGRAM_API_KEY is not set, so speech gets no captions")

        report("measuring motion and sound")
        signals = analyse(src.path, info)

        report("AI picking moments" if ai.can_ask() else "picking moments")
        moments: list[Moment] = []
        if speech and wanted > 0:
            used = [old.moment for old in earlier if old.blocks("speech", by_ai=True)]
            rejected = [old.moment for old in earlier if old.blocks("speech") and not old.blocks("speech", by_ai=True)]
            moments = pick_speech(words, signals, count=wanted, title=src.title, exclude=used, rejected=rejected)
            # Once speech clips exist, motion cuts would only go through the sentences that are left.
            if not moments and not any(old.moment.kind == "speech" for old in earlier):
                warn("too little continuous speech for a speech clip, so cutting on motion and sound instead")
                speech = False
        if not speech and wanted > 0:
            moments = pick_visual(src.path, info, signals, count=wanted, title=src.title,
                                  exclude=[old.moment for old in earlier])  # no cut is worse than motion
        kind = "speech" if speech else "visual"
        cut: list[Moment] = []

        def left_after(taken: Sequence[Moment]) -> bool:
            """Whether asking again would really give something, even with only the rules to ask."""
            barred = [*(old.moment for old in earlier if old.blocks(kind)), *taken]
            return speech_left(words, signals.duration, barred) if speech else bool(rank_windows(signals, 1, barred))

        more_left = lambda: left_after(cut)

        # A lost file is cut again as it was. A speech clip cannot be without its words.
        restoring = [old.moment for old in earlier if old.lost and (old.moment.kind != "speech" or words)]
        if not moments and not restoring:
            if clips:
                if wanted > 0:
                    warn(f"this job made {len(clips)} of the {count} clips asked for, and this video has no more usable moments")
                return outcome(True)
            if earlier:
                return outcome(False, _NOTHING_NEW)
            return outcome(False, "no usable moments found: the picture is dark, or frozen with no sound, throughout")
        if len(moments) < wanted:
            shortfall = f"found {len(moments)} new, rather than the {wanted} asked for"
            if left_after(moments):
                picker = "the AI" if moments and all(moment.by_ai for moment in moments) else "picking"
                warn(f"{shortfall}: {picker} only found that many, and asking again can give more")
            else:
                warn(f"{shortfall}: the rest of this video is already used or has nothing to cut")

        if not all(moment.by_ai for moment in moments):
            ai_fell_back("moments were picked by rules, so trying again later may do better")

        # The pickers were told what to avoid. This is the last check that nothing nearly identical goes out twice.
        restored_ids = {_clip_id(src, moment) for moment in restoring}
        fresh = list(restoring)
        for moment in moments:
            if _clip_id(src, moment) in restored_ids:
                continue
            repeat = next((old.clip_id for old in earlier if old.clip_id != _clip_id(src, moment)
                           and clashes(moment, old.moment) and old.blocks(moment.kind, moment.by_ai)), None)
            if repeat:
                warn(f"skipped {moment.start:.1f}-{moment.end:.1f}s: it repeats clip {repeat}")
            else:
                fresh.append(moment)

        if fresh and not is_url(src.url) and not src.author:
            # The description is the only credit a clip has, and a file gives it nothing to say.
            warn("this file has no source link or creator, so these clips carry no credit and wait for review. "
                 "If it is not your own video, add the credit to the description before publishing")
            auto_queue = False

        out_dir = settings.content_path / "clips" / f"{src.source}_{src.source_id}"
        failed = 0
        stock = StockSession()

        def render_clip(number: int, moment: Moment, out_path: str, edit: Optional[EditPlan]) -> ClipPlan:
            try:
                return render_moment(src.path, info, signals, moment, words, out_path, edit=edit)
            except MediaError as exc:
                if not (info.is_hdr and can_tone_map()):
                    raise
                # Only trying without the map shows if it was at fault, and washed out beats no clip.
                plan = render_moment(src.path, replace(info, color_transfer=""), signals, moment, words, out_path, edit=edit)
                warn(f"clip {number} is HDR but ffmpeg would not tone map it, so it will look washed out: {exc}")
                return plan

        for number, moment in enumerate(fresh, 1):
            status, row_id, saved = _existing_row(src, moment)
            if any(clip["id"] == row_id for clip in clips):
                continue
            if status in (VideoStatus.REJECTED, VideoStatus.PUBLISHED):
                warn(f"clip {number} is already {status.value}; left as it is")
                continue
            if saved and saved["upload_interrupted"]:
                # Back in the queue, this would post a second copy with nobody looking.
                warn(f"clip {number} was uploading when the app stopped; left as it is. "
                     "Check the channel, then press Retry")
                continue
            if status in (VideoStatus.PENDING, VideoStatus.APPROVED, VideoStatus.TRANSFORMED,
                          VideoStatus.PUBLISHING) and saved["exists"]:
                # Waiting for someone, or chosen by them. Keep this exact file rather than swap in a new render.
                statuses.append(status)
                clips.append(_clip_view(row_id, saved["path"], saved["title"], float(saved["duration"] or 0), moment,
                                        saved["ai_used"]))
                continue

            # Outside the per-clip try: every later clip would pay for an AI edit and fail the same way.
            _require_disk_space()
            which = f"clip {number} of {len(fresh)}"
            out_path = str(out_dir / f"{int(moment.start)}_{int(moment.end)}.mp4")
            try:
                edit = None
                if moment.kind == "speech":
                    report(f"AI editing {which}" if ai.can_ask() else f"editing {which}")
                    edit = build_edit(moment, words, title=src.title, source_end=info.duration,
                                      next_shot_after=signals.next_shot_after)
                if edit and not edit.ai_used:
                    ai_fell_back("some clips got a plain edit with no B-roll")
                if edit:
                    if edit.cutaways:
                        report(f"finding B-roll for {which}")
                    for message in attach_stock(edit, stock):
                        if message not in warnings:
                            warn(message)
                report(f"rendering {which}")
                try:
                    plan = render_clip(number, moment, out_path, edit)
                except MediaError as exc:
                    if not (edit and edit.cutaways):
                        raise
                    # B-roll is optional, so a shot that will not render costs only itself.
                    warn(f"clip {number} lost its B-roll, which would not render: {exc}")
                    edit.cutaways = []
                    plan = render_clip(number, moment, out_path, edit)
                credit = ""
                if edit and edit.cutaways:
                    credit = credit_line((c.clip.author for c in edit.cutaways), edit.cutaways[0].clip.provider)
                ai_used = moment.by_ai and (edit is None or edit.ai_used)
                restored = _clip_id(src, moment) in restored_ids
                # A restored clip stays with the job that made it, or a restart here would count it as owed.
                owner = None if restored else job_id
                # Someone turned this footage down once, so a new cut of it goes back to them first.
                seen_before = not restored and any(old.status == VideoStatus.REJECTED and clashes(moment, old.moment)
                                                   for old in earlier)
                if seen_before and auto_queue:
                    warn(f"clip {number} covers footage rejected earlier, so it waits for review")
                # A restored clip keeps its place too: one held for review must not reach the channel unseen.
                video_id, saved_status = _save_clip(src, moment, out_path, plan.duration, language=language,
                                                    auto_queue=auto_queue and not (seen_before or restored),
                                                    credit=credit, job_id=owner, ai_used=ai_used)
            except Interrupted:
                raise
            except Exception as exc:
                failed += 1
                warn(f"clip {number} failed: {exc}")
                continue
            statuses.append(saved_status)
            try:
                generate_metadata_for_video(video_id)
            except Exception as exc:  # metadata can be redone at publish time
                log.warning("clipper: metadata failed for %s: %s", video_id, exc)
            if not restored:
                made += 1
                cut.append(moment)
            clips.append(_clip_view(video_id, out_path, moment.title, round(plan.duration, 1), moment, ai_used))
        if failed and not clips:
            return outcome(False, "every clip failed to render")
        if not clips:
            return outcome(False, _NOTHING_NEW)
        return outcome(True)
    except Interrupted:
        raise
    except (IngestError, MediaError) as exc:
        return stopped_early(str(exc))
    except Exception as exc:
        log.exception("clipper: unexpected failure")
        return stopped_early(str(exc))


def clip_existing_video(video_id: str) -> dict:
    """Clip a video that is already on disk and in the database."""
    with session_scope() as db:
        video = db.get(Video, video_id)
        if video is None:
            return {"ok": False, "error": "video not found"}
        # A clip starts with fresh metadata, so this is the last place that can tell.
        if video.is_mock and not settings.use_mock:
            return {"ok": False, "error": "mock-mode test data, not clipped because USE_MOCK is off"}
        src = SourceVideo(
            path=video.local_path or "", title=video.title or "",
            description=video.description or "", author=video.author or "",
            author_name=video.author_name or "", url=video.source_url or "",
            source=video.source or "local", source_id=video.source_id or video.id,
            keywords=list(video.keywords or []), mock=video.is_mock,
        )
    if not src.path or not Path(src.path).exists():
        return {"ok": False, "error": "source file missing"}
    return clip_source(src)


def enqueue(source: str, *, count: Optional[int] = None, auto_queue: Optional[bool] = None) -> str:
    with session_scope() as db:
        job = ClipJob(source=source.strip(), count=count, auto_queue=auto_queue)
        db.add(job)
        db.flush()
        return job.id


def retry_job(job_id: str) -> bool:
    """Put a job that went wrong back in the queue, with its attempts reset. False if there is nothing to retry.

    A job that made some clips and then hit an error finished as done, so it counts too. Its clips
    stay in place and count towards the total, so the retry only makes the rest.
    """
    with session_scope() as db:
        job = db.get(ClipJob, job_id)
        if job is None or not (job.status == "failed" or (job.status == "done" and job.error)):
            return False
        job.status, job.stage, job.error = "queued", "", None
        job.attempts = 0
        job.result = {}
        job.started_at = job.finished_at = None
        return True


def _set_stage(job_id: str, stage: str) -> None:
    # Only a progress label, so a locked database must not fail the job.
    try:
        with session_scope() as db:
            job = db.get(ClipJob, job_id)
            if job is not None:
                job.stage = stage
    except OperationalError as exc:
        log.warning("clipper: could not record stage %r: %s", stage, exc)


def _next_job() -> Optional[tuple[str, str, Optional[int], Optional[bool]]]:
    with session_scope() as db:
        stale = db.execute(select(ClipJob).where(ClipJob.status == "running")).scalars().all()
        for job in stale:
            job.status = "queued"
        db.flush()
        while True:
            job = db.execute(
                select(ClipJob).where(ClipJob.status == "queued").order_by(ClipJob.created_at).limit(1)
            ).scalar_one_or_none()
            if job is None:
                return None
            job.attempts = (job.attempts or 0) + 1
            if job.attempts <= _MAX_ATTEMPTS:
                job.status = "running"
                job.started_at = datetime.now(timezone.utc)
                return job.id, job.source, job.count, job.auto_queue
            job.status = "failed"
            job.error = f"stopped {_MAX_ATTEMPTS} times without finishing"
            job.finished_at = datetime.now(timezone.utc)
            db.flush()


def _finish_job(job_id: str, result: dict) -> None:
    """Record the outcome, waiting out a briefly locked database."""
    for delay in (*_FINISH_RETRY_SECONDS, None):
        try:
            with session_scope() as db:
                job = db.get(ClipJob, job_id)
                job.status = "done" if result.get("ok") else "failed"
                job.stage = ""
                job.result = result
                job.error = result.get("error")
                job.finished_at = datetime.now(timezone.utc)
            return
        except OperationalError:
            if delay is None:
                raise
            time.sleep(delay)


def clip_queue_job() -> dict:
    """Work through queued clip jobs. Every outcome lands on the job's row."""
    if not _queue_lock.acquire(blocking=False):
        return {"skipped": "already running"}
    processed = failed = 0
    try:
        while True:
            claimed = _next_job()
            if claimed is None:
                break
            job_id, source, count, auto_queue = claimed
            try:
                result = clip_source(source, count=count, auto_queue=auto_queue, job_id=job_id,
                                     progress=lambda stage, jid=job_id: _set_stage(jid, stage))
            except Interrupted:
                # The app is stopping. Leave the job to run again after the restart.
                with session_scope() as db:
                    job = db.get(ClipJob, job_id)
                    job.status, job.stage = "queued", ""
                break
            except Exception as exc:
                log.exception("clip job %s crashed", job_id)
                result = {"ok": False, "error": str(exc)}
            _finish_job(job_id, result)
            processed += 1
            failed += 0 if result.get("ok") else 1
    except OperationalError as exc:
        # A long lock or a full disk. A row left running is picked up again by the next run.
        log.error("clip queue: the database is not usable: %s", exc)
        return {"processed": processed, "failed": failed, "error": str(exc.orig or exc)}
    finally:
        _queue_lock.release()
    return {"processed": processed, "failed": failed}
