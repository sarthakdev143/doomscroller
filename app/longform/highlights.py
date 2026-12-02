"""Long highlights: one long video, or several, condensed into one 16:9 video with chapters (docs/saas/highlights.md).

The SaaS's second output beside Shorts. The moments come from the clipper's own pickers (speech by the AI judge on the
transcript; the busiest windows by motion, loudness and cuts, ranked by a vision model when there is one), the cut is
ordered and rendered by the long-form engine the owner's compilations use (planner, render, thumbnails). Nothing here
invents an event: a chapter's title is the judge's line for that stretch, the stretch's own first sentence, or its
place in the source.

``highlights_to_directory`` returns the shape ``app.clipper.standalone.clip_to_directory`` does, with one clip: the
video, its ``chapters`` and an editing bundle (``<stem>_manifest.json`` with ``kind: "highlights"`` and one clean
excerpt per chapter in ``<stem>_assets/``), which ``rerender`` renders again with chapters dropped or retitled.
"""
from __future__ import annotations

import json
import logging
import math
import shutil
from pathlib import Path
from typing import Callable, Optional, Sequence

from app.clipper import ai, languages, standalone
from app.clipper.ingest import IngestError, customer_source, fetch
from app.clipper.media import Interrupted, MediaError, probe, require_tools, run_ffmpeg
from app.clipper.moments import Moment, clean_title, pick_speech, pick_visual
from app.clipper.signals import analyse
from app.clipper.transcribe import TranscribeError, transcribe
from app.logging_config import scrub_secrets

from . import render, thumbnails
from .planner import CompilationPlan, SegmentPlan, _enforce_source_chronology, order_energy_curve

log = logging.getLogger(__name__)

# The lengths a customer picks (saas/jobs/service.py mirrors them; a test keeps the two in step).
MINUTES = (3, 5, 10)
MAX_SOURCES = 10
# A moment of a highlights cut: long enough to follow, short enough for several in three minutes.
SEG_MIN_S, SEG_MAX_S, SEG_TARGET_S = 20, 60, 35
# The judge's floor (0-100). Shorts keep 75 and up; a highlights cut wants the good moments, not only the viral ones.
MIN_SCORE = 60.0
# Each chapter is opened by the renderer's transition; the cut keeps this much spare under the target.
_TRANSITION_S = 0.2
_SLACK_S = 2.0
MIN_CHAPTERS = 3
MIN_TOTAL_S = 45.0


def _stamp(seconds: float) -> str:
    sec = max(0, int(seconds))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _not_enough() -> standalone.ClipError:
    return standalone.ClipError("no_highlights", "This video doesn't have enough strong moments for a highlights cut.")


def fit(segments: Sequence[SegmentPlan], budget_s: float) -> list[SegmentPlan]:
    """The best-scored segments whose lengths (each plus its transition) fit ``budget_s``, in their given order."""
    taken: set[int] = set()
    used = 0.0
    for i in sorted(range(len(segments)), key=lambda i: segments[i].score, reverse=True):
        cost = segments[i].duration + _TRANSITION_S
        if used + cost <= budget_s:
            taken.add(i)
            used += cost
    return [s for i, s in enumerate(segments) if i in taken]


def arrange(segments: Sequence[SegmentPlan], *, minutes: int, several: bool) -> list[SegmentPlan]:
    """Choose and order the cut: best first up to the target, then chronological for one source, or the long-form
    engine's story arc (best last, second best first) with each source's own moments in order for several. Raises
    ClipError("no_highlights") when what is left is too little to call highlights."""
    target = float(minutes) * 60.0
    chosen = fit(segments, target - _SLACK_S)
    total = sum(s.duration for s in chosen)
    if len(chosen) < MIN_CHAPTERS or total < max(MIN_TOTAL_S, 0.25 * target):
        raise _not_enough()
    if several:
        return _enforce_source_chronology(order_energy_curve(chosen))
    return sorted(chosen, key=lambda s: (s.start, s.end))


def _segments(n: int, src, info, link: str, *, need: int, budget_s: float, language_hint: str,
              warn: Callable[[str], None], several: bool) -> tuple[list[SegmentPlan], str]:
    """The source's moments as segment plans, and its spoken language ("" when none was heard)."""
    transcript = None
    try:
        transcript = transcribe(src.path, info, sidecar=False, language_hint=language_hint)
    except (TranscribeError, MediaError) as exc:
        log.warning("highlights: transcription of source %d failed: %s", n + 1, scrub_secrets(str(exc)))
        warn(f"We couldn't transcribe video {n + 1}, so its moments were picked from the picture.")
    language = transcript.speech_language if transcript is not None else ""
    words = [w for w in transcript.words if w.end <= info.duration] if language else []
    signals = analyse(src.path, info)
    floor = MIN_SCORE if ai.available() else 0.0
    picked: list[Moment] = []
    if words:
        picked = pick_speech(words, signals, count=need, title=src.title, min_sec=SEG_MIN_S, max_sec=SEG_MAX_S,
                             target_sec=SEG_TARGET_S, min_score=floor, language=language)
    if sum(m.duration for m in picked) < budget_s and len(picked) < need:
        try:
            # With the transcript's words, no visual window starts or ends mid-sentence.
            picked += pick_visual(src.path, info, signals, count=need - len(picked), title=src.title, used=picked,
                                  min_sec=SEG_MIN_S, max_sec=SEG_MAX_S, min_score=floor, words=words)
        except ai.AIUnavailable:
            if not picked:
                raise
            warn(f"the AI could not rank the picture of video {n + 1}, so its cut is speech only")
    out = []
    for m in picked:
        said = " ".join(w.text for w in words if m.start <= w.start <= m.end).strip()
        titled = m.ai_title or m.kind == "speech"  # a speech moment's title is the judge's, or its first sentence
        where = f"At {_stamp(m.start)}" + (f" in {src.title[:40]}" if several and src.title else "")
        out.append(SegmentPlan(
            source_path=src.path, source_url=link if "://" in link else "", source_id=str(n),
            creator=src.author or "", creator_name=src.author_name or src.author or "", video_title=src.title or "",
            start=round(m.start, 2), end=round(m.end, 2), score=float(m.score or 0.0),
            moment_title=(clean_title(m.title) if titled and m.title else "") or where,
            language=language or "", transcript_excerpt=said[:600], reason=m.reason or ""))
    return out, language


def _excerpts(chosen: Sequence[SegmentPlan], assets: Path) -> list[str]:
    """One clean copy of each chapter's span beside the video, so an edit re-renders without the source."""
    assets.mkdir(parents=True, exist_ok=True)
    names = []
    for i, seg in enumerate(chosen, 1):
        dest = assets / f"ch_{i:02d}.mp4"
        run_ffmpeg(["-ss", f"{seg.start:.3f}", "-i", str(seg.source_path), "-t", f"{seg.duration:.3f}",
                    "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(dest)])
        names.append(f"{assets.name}/{dest.name}")
    return names


def _thumbnail(video: Path, title: str, stamps: Sequence[float], duration: float) -> Optional[str]:
    """1280x720: the sharpest, best-exposed chapter frame (faces weigh in) with the title, in the long-form engine's
    hero style. No AI image call. Falls back to a plain frame."""
    dest = video.with_suffix(".jpg")
    try:
        frames = thumbnails.extract_candidate_frames(str(video), list(stamps)[:8], video.parent / f"{video.stem}_frames")
        if frames:
            best = max(frames, key=lambda c: c["score"])
            return thumbnails._render_variant_hero(best["path"], dest, title=title, badge="HIGHLIGHTS")
    except Exception as exc:  # the video stands without a designed thumbnail
        log.warning("highlights: designed thumbnail failed: %s", scrub_secrets(str(exc)))
    finally:
        shutil.rmtree(video.parent / f"{video.stem}_frames", ignore_errors=True)
    made = standalone.make_thumbnail(video, duration)
    return str(made) if made else None


def _chapters(result: render.RenderResult, chosen: Sequence[SegmentPlan], links: Sequence[str],
              titles: Sequence[str]) -> list[dict]:
    starts = [0.0] + [float(t) for t, _ in result.chapters[1:]]
    ends = starts[1:] + [float(result.duration)]
    out = []
    for i, seg in enumerate(chosen):
        k = int(seg.source_id) if str(seg.source_id).isdigit() else 0
        out.append({"start_s": round(starts[i], 2), "end_s": round(ends[i], 2), "title": seg.moment_title,
                    "source_index": k, "source_title": titles[k] if k < len(titles) else "",
                    "source_url": links[k] if k < len(links) and "://" in links[k] else "",
                    "source_start_s": seg.start, "source_end_s": seg.end})
    return out


def _metadata(fetched: Sequence, chosen: Sequence[SegmentPlan]) -> tuple[str, str, list[str]]:
    """Title, description and hashtags from the sources themselves: no AI call, nothing they don't say."""
    srcs = [src for src, _ in fetched]
    if len(srcs) == 1:
        title = f"{srcs[0].title or 'Highlights'} | Highlights" if srcs[0].title else "Highlights"
        lead = f"The best moments of {srcs[0].title}." if srcs[0].title else "The best moments."
    else:
        authors = {s.author_name or s.author for s in srcs if s.author_name or s.author}
        who = next(iter(authors)) if len(authors) == 1 else ""
        title = f"Best of {who}" if who else "The best moments"
        lead = f"The best moments from {len(srcs)} videos" + (f" by {who}." if who else ".")
    tags: list[str] = []
    for s in srcs:
        for k in s.keywords or []:
            if k not in tags:
                tags.append(k)
    hashtags = [t for t in standalone.hashtags(tags[:6], title) if t != "#shorts"] + ["#highlights"]
    return title[:100], lead, list(dict.fromkeys(hashtags))[:6]


def highlights_to_directory(sources: Sequence[str], out_dir: Path, *, minutes: int = 5, language: str = "auto",
                            sfx: bool = True, watermark_text: Optional[str] = None,
                            on_stage: Optional[Callable[[str, float], None]] = None,
                            cache_dir: Optional[Path] = None, prepared: Optional[dict] = None) -> dict:
    """Condense ``sources`` (links or files the caller has the rights to; one to :data:`MAX_SOURCES`) into one
    highlights video of at most ``minutes`` (one of :data:`MINUTES`) in ``out_dir``. Raises
    ``standalone.ClipError``: ``no_highlights`` when they hold too little, and the clipper's own codes (fetch_failed,
    media_error, unreadable_source, ai_busy, ai_unavailable). ``prepared`` describes a single source fetched elsewhere
    (``standalone.prepare_source``). ``on_stage`` as for clip_to_directory (raising from it cancels)."""
    links = [str(s) for s in sources][:MAX_SOURCES]
    if not links:
        raise standalone.ClipError("unreadable_source", "no video was given")
    minutes = int(minutes) if int(minutes) in MINUTES else 5
    out = Path(out_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    cache = Path(cache_dir).expanduser().resolve() if cache_dir else out / ".cache"
    hint = "" if language in ("auto", "", None) or language not in languages.CODES else language
    warnings: list[str] = []

    def warn(message: str) -> None:
        cleaned = scrub_secrets(str(message))
        if cleaned not in warnings:
            warnings.append(cleaned)
            log.warning("highlights: %s", cleaned)

    def report(stage: str, progress: float) -> None:
        if on_stage is not None:
            on_stage(stage, round(max(0.0, min(1.0, progress)), 3))

    values = {"content_dir": str(cache), "clip_sfx": bool(sfx), "clip_music": False, "clip_auto_queue": False,
              "clip_sfx_pack_dir": str(standalone.resolve_sfx_pack(None, cache)),
              "clip_music_dir": str(cache / "music"), "brand_name": "", "clip_shared_cache_dir": ""}
    with standalone._lock, standalone._overrides(values), standalone._meter() as meter:
        try:
            result = _run(links, out, minutes=minutes, hint=hint, sfx=sfx, watermark=(watermark_text or "").strip(),
                          report=report, warn=warn, prepared=prepared)
        except (standalone.ClipError, Interrupted):
            raise
        except ai.AIBusy as exc:
            raise standalone.ClipError("ai_busy", f"the AI is at capacity: {exc}",
                                       retry_after_s=exc.retry_after_s) from None
        except ai.AIUnavailable as exc:
            raise standalone.ClipError("ai_unavailable", f"the AI could not judge this video: {exc}") from None
        except IngestError as exc:
            raise standalone.ClipError("fetch_failed", scrub_secrets(str(exc))) from None
        except MediaError as exc:
            raise standalone.ClipError("media_error", scrub_secrets(str(exc))) from None
        result["warnings"] = warnings
        result["meter"] = meter.summary() if meter is not None else {}
    return result


def _run(links: list[str], out: Path, *, minutes: int, hint: str, sfx: bool, watermark: str,
         report: Callable[[str, float], None], warn: Callable[[str], None], prepared: Optional[dict]) -> dict:
    require_tools()
    ai.require_capacity()  # before anything is downloaded: a job the AI cannot serve now waits for it
    several = len(links) > 1
    fetched = []
    for n, link in enumerate(links):
        report("fetching", 0.02 + 0.12 * n / len(links))
        with customer_source():
            src = fetch(link)
        info = probe(src.path)
        if prepared and not several:
            src = standalone._prepared_source(src.path, prepared)
        if not math.isfinite(info.duration) or info.duration <= 0:
            raise standalone.ClipError("unreadable_source", "the video has no playable length")
        fetched.append((src, info))
    budget = float(minutes) * 60.0 - _SLACK_S
    need = math.ceil(budget / SEG_TARGET_S) + 2
    per_source = need if not several else math.ceil(need / len(links)) + 1
    segments: list[SegmentPlan] = []
    spoken: list[str] = []
    for n, (src, info) in enumerate(fetched):
        report("transcribing" if n == 0 else "selecting", 0.15 + 0.3 * n / len(fetched))
        found, language = _segments(n, src, info, links[n], need=per_source, budget_s=budget / len(fetched),
                                    language_hint=hint, warn=warn, several=several)
        segments += found
        spoken.append(language)
    report("selecting", 0.45)
    chosen = arrange(segments, minutes=minutes, several=several)
    title, lead, tags = _metadata(fetched, chosen)
    language = max(set(spoken), key=spoken.count) if any(spoken) else ""
    plan = CompilationPlan(format_kind="highlights", channel_slug="", part_number=None,
                           targets=tuple(s.author for s, _ in fetched), theme="", title=title, description=lead,
                           tags=tuple(tags), language=language or "en", target_seconds=budget, cold_open=chosen[0],
                           segments=tuple(chosen))
    report("rendering", 0.5)
    video = out / "highlights.mp4"
    assets = out / "highlights_assets"
    excerpts = _excerpts(chosen, assets)
    report("rendering", 0.6)
    made = render.render_compilation(plan, str(video), brand_name=watermark, include_end_screen=False,
                                     include_voiceover=False)
    titles = [src.title or "" for src, _ in fetched]
    chapters = _chapters(made, chosen, links, titles)
    thumb = _thumbnail(video, title, made.timestamps_for_thumbs, made.duration)
    manifest = video.with_name(f"{video.stem}_manifest.json")
    manifest.write_text(json.dumps({
        "version": 1, "kind": "highlights", "clip": video.name, "duration_s": made.duration, "title": title,
        "language": language, "watermark_text": watermark, "options": {"minutes": minutes, "sfx": bool(sfx)},
        "chapters": [{**c, "excerpt": excerpts[i], "score": chosen[i].score} for i, c in enumerate(chapters)],
    }, ensure_ascii=False), encoding="utf-8")
    report("done", 1.0)
    clip = {"path": str(video), "thumbnail_path": thumb, "duration_s": round(made.duration, 2),
            "start_s": 0.0, "end_s": round(made.duration, 2), "title": title, "description": lead,
            "hashtags": tags, "score": None, "language": language, "kind": "highlights", "memes_used": [],
            "chapters": chapters, "manifest_path": str(manifest),
            "source_excerpt_path": str(assets / Path(excerpts[0]).name), "aspect": "16:9", "renditions": []}
    return {"source": {"title": title if several else (fetched[0][0].title or title),
                       "duration_s": round(sum(i.duration for _, i in fetched), 2),
                       "author": fetched[0][0].author_name or fetched[0][0].author},
            "clips": [clip], "moments_found": len(chosen), "stopped_early": False}


def check_spec(manifest: dict, spec: dict) -> list[dict]:
    """The chapters an edit keeps, with their titles: ``spec = {"chapters": [{"keep": bool, "title": str}, ...]}``,
    one entry per chapter of the manifest, in order. Raises ``standalone.ClipError("invalid_spec")``."""
    have = manifest.get("chapters") if isinstance(manifest.get("chapters"), list) else []
    asked = spec.get("chapters") if isinstance(spec, dict) else None
    if not isinstance(asked, list) or len(asked) != len(have):
        raise standalone.ClipError("invalid_spec", f"The edit must list all {len(have)} chapters, in order.")
    kept = []
    for i, (part, ch) in enumerate(zip(asked, have), 1):
        if not isinstance(part, dict) or not isinstance(part.get("keep", True), bool):
            raise standalone.ClipError("invalid_spec", f"Chapter {i} must say whether it is kept.")
        title = " ".join(str(part.get("title") if part.get("title") is not None else ch.get("title") or "").split())
        if not 1 <= len(title) <= 80:
            raise standalone.ClipError("invalid_spec", f"Chapter {i} needs a title of 1 to 80 characters.")
        if part.get("keep", True):
            kept.append({**ch, "title": title})
    if not kept:
        raise standalone.ClipError("invalid_spec", "Keep at least one chapter.")
    return kept


def rerender(manifest_path, spec: dict, out_path, *, on_stage: Optional[Callable[[str, float], None]] = None) -> dict:
    """The highlights video again from its chapter excerpts, with chapters dropped or retitled (``check_spec``) and
    the watermark the caller's ``spec["watermark_text"]`` says. -> {"path", "thumbnail_path", "duration_s",
    "chapters", "memes_used"}."""
    manifest_path = Path(manifest_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    kept = check_spec(manifest, spec)
    base = manifest_path.parent
    segments = []
    for i, ch in enumerate(kept):
        excerpt = (base / str(ch.get("excerpt") or "")).resolve()
        if not excerpt.is_file() or base.resolve() not in excerpt.parents:
            raise standalone.ClipError("invalid_spec", "A chapter's footage is gone, so this video can't be edited.")
        length = probe(str(excerpt)).duration
        segments.append(SegmentPlan(source_path=str(excerpt), source_url=ch.get("source_url") or "",
                                    source_id=str(ch.get("source_index") or 0), creator="", creator_name="",
                                    video_title=ch.get("source_title") or "", start=0.0, end=round(length, 2),
                                    score=float(ch.get("score") or 0.0), moment_title=ch["title"],
                                    language=manifest.get("language") or ""))
    options = manifest.get("options") if isinstance(manifest.get("options"), dict) else {}
    plan = CompilationPlan(format_kind="highlights", channel_slug="", part_number=None, targets=(), theme="",
                           title=str(manifest.get("title") or ""), description="", tags=(),
                           language=manifest.get("language") or "en", target_seconds=0.0, cold_open=segments[0],
                           segments=tuple(segments))
    out = Path(out_path)
    watermark = str((spec.get("watermark_text") if "watermark_text" in spec else manifest.get("watermark_text")) or "")
    cache = out.parent / f"{out.stem}_cache"
    values = {"content_dir": str(cache), "clip_sfx": bool(options.get("sfx", True)), "clip_music": False,
              "clip_sfx_pack_dir": str(standalone.resolve_sfx_pack(None, cache)), "clip_music_dir": str(cache / "music")}
    try:
        with standalone._lock, standalone._overrides(values):
            if on_stage is not None:
                on_stage("rendering", 0.1)
            made = render.render_compilation(plan, str(out), brand_name=watermark.strip(), include_end_screen=False,
                                             include_voiceover=False)
            thumb = _thumbnail(out, plan.title, made.timestamps_for_thumbs, made.duration)
    finally:
        shutil.rmtree(cache, ignore_errors=True)
    starts = [0.0] + [float(t) for t, _ in made.chapters[1:]]
    ends = starts[1:] + [float(made.duration)]
    chapters = [{k: v for k, v in ch.items() if k not in ("excerpt", "score")}
                | {"start_s": round(starts[i], 2), "end_s": round(ends[i], 2)} for i, ch in enumerate(kept)]
    return {"path": str(out), "thumbnail_path": thumb, "duration_s": round(made.duration, 2), "chapters": chapters,
            "memes_used": []}
