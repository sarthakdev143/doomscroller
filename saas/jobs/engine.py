"""The clip engine seam. The worker calls `get_engine().run(...)` and never touches app.clipper directly.

* `ClipperEngine` calls `app.clipper.standalone.clip_to_directory` (pipeline agent; signature in the
  contract) inside `app.clipper.metering.metered()` and returns the meter summary with the result.
  It is imported lazily: the web process never imports app.* at all.
* `MockEngine` writes tiny placeholder files and walks the stages, for tests and local end-to-end runs.

`on_stage(stage, progress)` may raise JobCanceled (the worker raises it when the customer cancels),
which aborts the run between stages.

`options["clips"]` is a number of Shorts or "auto" (as many as the video holds). `allow_clip(index, finished_s)`,
when given, is asked before each Short is rendered (`index`: 1 for the job's first Short, counting Shorts made;
`finished_s`: seconds of Shorts made so far). False means stop there and return the Shorts already made: that is how
the worker stops a job its balance no longer covers (saas.jobs.budget). An engine that renders elsewhere and can't ask
is still safe: the worker keeps only the Shorts the job's hold pays for.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Callable, Optional, Protocol, Sequence

from ..config import settings

log = logging.getLogger("saas.jobs.engine")

StageCallback = Callable[[str, float], None]
AllowClip = Callable[[int, float], bool]


class EngineError(Exception):
    def __init__(self, code: str, message: str, *, retryable: bool = False, meter: Optional[dict] = None,
                 retry_after: Optional[float] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        # What the run spent before it failed (app.clipper.metering summary): a failed job still paid for its
        # transcription and AI calls, and the admin cost view must show that.
        self.meter = meter
        # code "ai_busy": every AI model was at its limit; seconds until the first frees. The worker requeues the job.
        self.retry_after = retry_after


AI_BUSY = "ai_busy"


def clip_error_to_engine(exc: BaseException, meter: Optional[dict], default_code: str) -> "EngineError":
    """app.clipper.standalone.ClipError as an EngineError, carrying an AI-busy wait through."""
    retry_after = getattr(exc, "retry_after_s", None)
    return EngineError(str(getattr(exc, "code", default_code)), str(getattr(exc, "message", exc))[:300], meter=meter,
                       retry_after=float(retry_after) if isinstance(retry_after, (int, float)) else None)


class JobCanceled(Exception):
    pass


class Engine(Protocol):
    name: str

    def run(self, *, source: str, out_dir: Path, options: dict, brand_name: Optional[str],
            watermark_text: Optional[str], recent_memes: Sequence[str], on_stage: StageCallback,
            logo_path: Optional[str] = None, custom_memes: Sequence[str] = (),
            allow_clip: Optional[AllowClip] = None) -> dict:
        """-> {"source": {"title", "duration_s", "author"}, "clips": [{"path", "thumbnail_path", "duration_s",
        "start_s", "end_s", "title", "description", "hashtags", "score", "language", "memes_used"}],
        "moments_found": int, "meter": {...}}. Paths must be inside out_dir. Editable clips also carry
        "manifest_path" and "source_excerpt_path" (app.clipper.editor's bundle beside the clip)."""
        ...

    def rerender(self, *, manifest_path: str, spec: dict, out_path: Path, on_stage: StageCallback,
                 logo_path: Optional[str] = None, custom_memes: Sequence[str] = (), aspect: Optional[str] = None,
                 caption_language: Optional[str] = None) -> dict:
        """Render the clip again from its manifest with `spec` applied (app.clipper.standalone.rerender_clip), on the
        clip's own canvas or `aspect`'s (another format of it), in `caption_language`'s translated version when given.
        -> {"path", "thumbnail_path", "duration_s",
        "memes_used", "meter", ...}. Raises EngineError ("invalid_spec" with a customer-safe message for a spec the
        engine cannot apply)."""
        ...

    def highlights(self, *, sources: Sequence[str], out_dir: Path, options: dict, watermark_text: Optional[str],
                   on_stage: StageCallback, prepared: Optional[dict] = None) -> dict:
        """One highlights video of `options["minutes"]` from `sources` (app.longform.highlights): run()'s result
        shape with one clip, which also carries "chapters". Raises EngineError ("no_highlights" when the sources hold
        too little)."""
        ...

    # "Prompt to video" (docs/saas/motion-product.md): the script steps, one AI call each, run here; the render runs only
    # on a GitHub runner (render/gha/run_job.py), never through this seam. Each raises EngineError (AI_BUSY to wait).
    def motion_write(self, *, options: dict) -> dict:
        """The script (app.motion.script.write, sized to options["seconds"]); "script_failed" without one."""
        ...

    def motion_check(self, *, options: dict, script: dict) -> dict:
        """app.motion.review.check: {"script" (sure fixes applied), "checks", "post"}."""
        ...

    def motion_rewrite(self, *, options: dict, script: dict, beat_id: str) -> Optional[tuple]:
        """app.motion.review.rewrite: (script, {old beat id: new id}, the beat's check entry), or None without an
        answer."""
        ...

    # Optional, for saas.render (rendering on another machine): `prepare(source=, work_dir=)` fetches the source
    # here and describes it -> app.clipper.standalone.prepare_source's dict ({"path", "title", ...,
    # "duration_s", "size_bytes"}) plus "meter" and "capabilities". `run(..., prepared=that dict)` then renders
    # from the fetched file with the source's own title and keywords.


def search_and_format_kwargs(options: dict) -> dict:
    """The clipper keywords for a job's prompt, frames and caption languages (`standalone.clip_to_directory(prompt=,
    aspects=, caption_languages=)`), only when the job sets them, so a job without them calls the clipper exactly as
    before. Anything that runs the clipper from job options (this engine, a remote renderer) should pass these
    through."""
    out: dict = {}
    prompt = str(options.get("prompt") or "").strip()
    if prompt:
        out["prompt"] = prompt
    aspects = options.get("aspect")
    aspects = [aspects] if isinstance(aspects, str) else list(aspects or [])
    if aspects and aspects != ["9:16"]:
        out["aspects"] = tuple(str(a) for a in aspects)
    caption_languages = [str(c) for c in options.get("caption_languages") or []]
    if caption_languages:
        out["caption_languages"] = tuple(caption_languages)
    return out


# A tiny but structurally valid MP4 header ("ftyp" box) so magic-byte sniffers accept mock output.
_MOCK_MP4 = (b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 2048)
_MOCK_JPG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


class MockEngine:
    name = "mock"

    def __init__(self, *, fail_with: Optional[EngineError] = None, source_duration_s: Optional[float] = None,
                 rerender_fail_with: Optional[EngineError] = None, prepare_fail_with: Optional[EngineError] = None,
                 moments: int = 5, prompt_matches: Optional[int] = None):
        self.fail_with = fail_with
        self.source_duration_s = source_duration_s
        self.rerender_fail_with = rerender_fail_with
        self.prepare_fail_with = prepare_fail_with
        self.moments = moments  # how many strong moments the mock "finds" when asked for as many as possible
        # With a prompt, how many moments "match" (None: as many as asked; 0: none, which fails as no_match).
        self.prompt_matches = prompt_matches
        # Caption languages the mock "AI" cannot translate: left out with a note, as the engine does.
        self.untranslatable: set[str] = set()
        self.capabilities = {"ai": True, "vision": True, "deepgram": True, "whisper": False, "sarvam": False,
                             "stock": False, "giphy": False}
        self.ai_wait_s = 0.0  # tests: seconds the AI is known to be at capacity (ClipperEngine.ai_wait)
        self.calls: list[dict] = []
        self.rerenders: list[dict] = []
        self.prepares: list[dict] = []
        # "Prompt to video": the committed sample scripts stand in for the AI. The check flags these beats (by their
        # place in narration order) as unsure, and corrects none; `motion_fail_with` fails the next script step.
        self.motion_flags: set[int] = {1}
        self.motion_fail_with: Optional[EngineError] = None
        self.motion_calls: list[str] = []

    def ai_wait(self) -> float:
        return float(self.ai_wait_s)

    def _motion_step(self, name: str) -> None:
        self.motion_calls.append(name)
        if self.motion_fail_with is not None:
            fail, self.motion_fail_with = self.motion_fail_with, None
            raise fail

    def motion_write(self, *, options: dict) -> dict:
        from app.motion import script

        self._motion_step("write")
        sample = Path(script.__file__).parent / "samples" / f"{options.get('template') or 'facts'}_en.json"
        return script.clean(options.get("template") or "facts", json.loads(sample.read_text(encoding="utf-8")))

    def motion_check(self, *, options: dict, script: dict) -> dict:
        from app.motion import review

        self._motion_step("check")
        checks = {}
        for i, beat in enumerate(review.beats(script)):
            unsure = i in self.motion_flags
            checks[beat["id"]] = {"verdict": "unsure" if unsure else "ok", "confidence": 55 if unsure else 95,
                                  "note": "Mock check.", "source": "Mock encyclopedia", "flagged": unsure}
        return {"script": script, "checks": checks,
                "post": {"title": f"{script['title']}?", "description": "A mock video.", "hashtags": ["#shorts"]}}

    def motion_rewrite(self, *, options: dict, script: dict, beat_id: str) -> Optional[tuple]:
        from app.motion import review

        self._motion_step("rewrite")
        beats = [{**b, "say": "A fresher mock line."} if b["id"] == beat_id else b for b in review.beats(script)]
        out, moved = review.rebuild(script, beats)
        return out, moved, {"verdict": "ok", "confidence": 90, "note": "Mock.", "source": "", "rewritten": True,
                                     "flagged": False}

    def prepare(self, *, source: str, work_dir: Path) -> dict:
        """A placeholder source file in the job's scratch dir, described as prepare_source would."""
        self.prepares.append({"source": source, "work_dir": str(work_dir)})
        if self.prepare_fail_with is not None:
            raise self.prepare_fail_with
        work = Path(work_dir) / "long"
        work.mkdir(parents=True, exist_ok=True)
        path = work / "source.mp4"
        path.write_bytes(_MOCK_MP4 * 4)
        return {"path": str(path), "title": "Mock source", "description": "A mock source.", "author": "",
                "author_name": "mock", "url": source if "://" in source else "", "source": "mock",
                "source_id": "mock-source", "keywords": ["mock"], "title_from_filename": False,
                "duration_s": self.source_duration_s or 300.0, "size_bytes": path.stat().st_size,
                "meter": {"wall_seconds": 0.01, "download": {"mock_bytes": float(path.stat().st_size)}},
                "capabilities": dict(self.capabilities)}

    def run(self, *, source: str, out_dir: Path, options: dict, brand_name: Optional[str],
            watermark_text: Optional[str], recent_memes: Sequence[str], on_stage: StageCallback,
            logo_path: Optional[str] = None, custom_memes: Sequence[str] = (), prepared: Optional[dict] = None,
            allow_clip: Optional[AllowClip] = None) -> dict:
        self.calls.append({"source": source, "options": dict(options), "watermark_text": watermark_text,
                           "recent_memes": list(recent_memes), "logo_path": logo_path,
                           "custom_memes": list(custom_memes), "prepared": prepared})
        for stage, progress in (("fetching", 0.1), ("transcribing", 0.3), ("selecting", 0.5), ("rendering", 0.7)):
            on_stage(stage, progress)
        if self.fail_with is not None:
            raise self.fail_with
        out_dir.mkdir(parents=True, exist_ok=True)
        wanted = options.get("clips", 3)
        found = int(self.moments) if wanted == "auto" else int(wanted)
        clips = []
        extra = search_and_format_kwargs(options)
        if extra.get("prompt") and self.prompt_matches is not None:
            if self.prompt_matches <= 0:
                raise EngineError("no_match", f"Nothing in this video matches \u201c{extra['prompt']}\u201d.")
            found = min(found, self.prompt_matches)
        finished = 0.0
        for i in range(found):
            if allow_clip is not None and not allow_clip(i + 1, finished):
                break
            video = out_dir / f"clip_{i + 1:02d}.mp4"
            thumb = out_dir / f"clip_{i + 1:02d}.jpg"
            video.write_bytes(_MOCK_MP4 + i.to_bytes(4, "big"))
            thumb.write_bytes(_MOCK_JPG)
            length = min(float(options.get("max_clip_seconds", 60)), 30.0 + i)
            manifest, excerpt = _mock_bundle(video, length, options=options, watermark_text=watermark_text,
                                             logo_path=logo_path)
            clips.append({"path": str(video), "thumbnail_path": str(thumb), "duration_s": length,
                          "start_s": 60.0 * i, "end_s": 60.0 * i + length, "title": f"Mock clip {i + 1}",
                          "description": "A mock clip for testing.", "hashtags": ["#shorts", "#mock"],
                          "score": 84 - 6 * i, "language": "en",
                          "score_reason": "A strong opening line and tight pacing.",
                          "score_parts": {"hook": 82.0, "pacing": 90.0, "completeness": 85.0, "story": 80.0 - 6 * i,
                                          "relevance": 88.0 if extra.get("prompt") else None},
                          "memes_used": [f"meme-{i}"] if options.get("memes") else [],
                          "manifest_path": str(manifest), "source_excerpt_path": str(excerpt),
                          "aspect": (extra.get("aspects") or ("9:16",))[0],
                          "renditions": _mock_renditions(video, extra.get("aspects", ())[1:], length)
                          + [r for code in extra.get("caption_languages", ()) if code != "en"
                             and code not in self.untranslatable
                             for r in _mock_renditions(video, extra.get("aspects") or ("9:16",), length, code)]})
            finished += length
            on_stage("rendering", 0.7 + 0.3 * (i + 1) / max(1, found))
        from app.clipper import languages  # stdlib only

        # The engine's note for a language a clip was not translated into (app.clipper.translate.missing_note).
        warnings = [f"Clip {n} has no {languages.label(code)} version: the AI could not translate it."
                    for n in range(1, len(clips) + 1) for code in extra.get("caption_languages", ())
                    if code in self.untranslatable]
        return {"source": {"title": "Mock source", "duration_s": self.source_duration_s, "author": "mock"},
                "clips": clips, "moments_found": found, "warnings": warnings,
                "meter": {"wall_seconds": 0.01, "stt_seconds": {}, "llm": {}, "render": {"calls": len(clips)},
                          "download": {}, "api_requests": {}, "entries": 0}}

    def highlights(self, *, sources: Sequence[str], out_dir: Path, options: dict, watermark_text: Optional[str],
                   on_stage: StageCallback, prepared: Optional[dict] = None) -> dict:
        """A placeholder highlights video: `self.moments` chapters of 40 s each, cut to fit the target (fewer than
        three fail as no_highlights, as the engine does), with the engine's bundle beside it."""
        self.calls.append({"sources": list(sources), "options": dict(options), "watermark_text": watermark_text,
                           "prepared": prepared, "output": "highlights"})
        for stage, progress in (("fetching", 0.1), ("transcribing", 0.3), ("selecting", 0.5), ("rendering", 0.7)):
            on_stage(stage, progress)
        if self.fail_with is not None:
            raise self.fail_with
        target = int(options.get("minutes") or 5) * 60
        count = min(int(self.moments), int((target - 2) // 40.2))
        if count < 3:
            raise EngineError("no_highlights", "This video doesn't have enough strong moments for a highlights cut.")
        out_dir.mkdir(parents=True, exist_ok=True)
        video = out_dir / "highlights.mp4"
        video.write_bytes(_MOCK_MP4 + b"highlights")
        thumb = video.with_suffix(".jpg")
        thumb.write_bytes(_MOCK_JPG)
        assets = out_dir / "highlights_assets"
        assets.mkdir(exist_ok=True)
        chapters = []
        for i in range(count):
            k = i % max(1, len(sources))
            (assets / f"ch_{i + 1:02d}.mp4").write_bytes(_MOCK_MP4)
            chapters.append({"start_s": 40.0 * i, "end_s": 40.0 * (i + 1), "title": f"Mock moment {i + 1}",
                             "source_index": k, "source_title": f"Mock source {k + 1}",
                             "source_url": str(sources[k]) if "://" in str(sources[k]) else "",
                             "source_start_s": 100.0 * i, "source_end_s": 100.0 * i + 40.0})
        duration = 40.0 * count
        manifest = video.with_name("highlights_manifest.json")
        manifest.write_text(json.dumps({"version": 1, "kind": "highlights", "clip": video.name, "duration_s": duration,
                                        "title": "Mock highlights", "watermark_text": (watermark_text or "").strip(),
                                        "chapters": [{**c, "excerpt": f"highlights_assets/ch_{i + 1:02d}.mp4"}
                                                     for i, c in enumerate(chapters)]}), encoding="utf-8")
        return {"source": {"title": "Mock source", "duration_s": self.source_duration_s, "author": "mock"},
                "clips": [{"path": str(video), "thumbnail_path": str(thumb), "duration_s": duration, "start_s": 0.0,
                           "end_s": duration, "title": "Mock highlights", "description": "The best moments.",
                           "hashtags": ["#mock", "#highlights"], "score": None, "language": "en", "memes_used": [],
                           "chapters": chapters, "manifest_path": str(manifest),
                           "source_excerpt_path": str(assets / "ch_01.mp4"), "aspect": "16:9", "renditions": []}],
                "moments_found": count, "warnings": [],
                "meter": {"wall_seconds": 0.01, "render": {"calls": 1}}}

    def rerender(self, *, manifest_path: str, spec: dict, out_path: Path, on_stage: StageCallback,
                 logo_path: Optional[str] = None, custom_memes: Sequence[str] = (), aspect: Optional[str] = None,
                 caption_language: Optional[str] = None) -> dict:
        self.rerenders.append({"manifest_path": manifest_path, "spec": dict(spec), "out_path": str(out_path),
                               "logo_path": logo_path, "custom_memes": list(custom_memes), "aspect": aspect,
                               "caption_language": caption_language})
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        on_stage("rendering", 0.5)
        if self.rerender_fail_with is not None:
            raise self.rerender_fail_with
        if manifest.get("kind") == "highlights":  # the engine's own check of the chapter edit, then their sum
            from app.clipper.standalone import ClipError
            from app.longform.highlights import check_spec

            try:
                kept = check_spec(manifest, spec)
            except ClipError as exc:
                raise EngineError(exc.code, exc.message)
            Path(out_path).write_bytes(_MOCK_MP4 + json.dumps(spec, sort_keys=True).encode("utf-8"))
            at, chapters = 0.0, []
            for ch in kept:
                length = float(ch["end_s"]) - float(ch["start_s"])
                chapters.append({k: v for k, v in ch.items() if k != "excerpt"} | {"start_s": at,
                                                                                    "end_s": at + length})
                at += length
            thumb = Path(out_path).with_suffix(".jpg")
            thumb.write_bytes(_MOCK_JPG)
            return {"path": str(out_path), "thumbnail_path": str(thumb), "duration_s": at, "chapters": chapters,
                    "memes_used": [], "meter": {"wall_seconds": 0.01, "render": {"calls": 1}}}
        trim = spec.get("trim") or {}
        duration = float(trim.get("end_s", manifest["duration_s"])) - float(trim.get("start_s", 0.0))
        out_path = Path(out_path)
        source = Path(manifest_path).with_name(manifest.get("clip") or "")
        if aspect and manifest.get("clip"):  # another format: its own first file, where the mock keeps one
            source = source.with_name(f"{source.stem}_{aspect.replace(':', 'x')}.mp4")
        if source.is_file() and source.stat().st_size > 64 * 1024:
            out_path.write_bytes(source.read_bytes())  # a real video (the preview seed's): it stays playable
        else:
            out_path.write_bytes(_MOCK_MP4 + json.dumps({**spec, "aspect": aspect}, sort_keys=True).encode("utf-8"))
        thumb = out_path.with_suffix(".jpg")
        thumb.write_bytes(_MOCK_JPG)
        return {"path": str(out_path), "thumbnail_path": str(thumb), "duration_s": round(duration, 2),
                "memes_used": [m["id"] for m in spec.get("memes") or []],
                "meter": {"wall_seconds": 0.01, "render": {"calls": 1}}}


def _mock_renditions(video: Path, aspects: Sequence[str], length: float, language: str = "") -> list[dict]:
    """The clip's other frames, or its frames translated into ``language``, as clip_to_directory lists them."""
    out = []
    for aspect in aspects:
        other = video.with_name(f"{video.stem}_{aspect.replace(':', 'x')}{f'_{language}' if language else ''}.mp4")
        other.write_bytes(_MOCK_MP4 + f"{aspect}{language}".encode("ascii"))
        thumb = other.with_suffix(".jpg")
        thumb.write_bytes(_MOCK_JPG)
        row = {"aspect": aspect, "path": str(other), "thumbnail_path": str(thumb), "duration_s": length}
        if language:
            row.update(language=language, title=f"Mock clip ({language})", description=f"A mock clip in {language}.",
                       hashtags=["#shorts", f"#{language}"])
        out.append(row)
    return out


def _mock_bundle(video: Path, length: float, *, options: Optional[dict] = None, watermark_text: Optional[str] = None,
                 logo_path: Optional[str] = None) -> tuple[Path, Path]:
    """What app.clipper.editor.write_bundle leaves beside a clip, in miniature (same keys and time fields:
    every clip-timeline time is `*_s` seconds from the clip's first frame)."""
    options = options or {}
    stem = video.stem
    excerpt = video.with_name(f"{stem}_source.mp4")
    excerpt.write_bytes(_MOCK_MP4)
    assets = video.with_name(f"{stem}_assets")
    assets.mkdir(exist_ok=True)
    (assets / "meme_0.gif").write_bytes(b"GIF89a")
    logo = None
    if logo_path and Path(logo_path).is_file():
        (assets / "logo.png").write_bytes(Path(logo_path).read_bytes())
        logo = f"{stem}_assets/logo.png"
    words = ["this", "is", "the", "moment"]
    # The excerpt's transcript (app.clipper.editor): a sentence before the cut, the cut's four words, one after.
    pre = 2.5
    said = ([(w, n * 0.5) for n, w in enumerate(["Before", "that", "we", "tried."])]
            + [(w, pre + n * 0.5) for n, w in enumerate(words)]
            + [(w, pre + length + 0.5 + n * 0.5) for n, w in enumerate(["And", "then", "it", "worked."])])
    transcript = [{"text": w, "start": t, "end": round(t + 0.4, 3), "confidence": 1.0} for w, t in said]
    manifest = {
        "version": 1, "clip": video.name, "excerpt": excerpt.name, "excerpt_offset_s": 0.0, "duration_s": length,
        "moment": {"hook": "Watch this", "title": "Mock", "start": pre, "end": pre + length, "kind": "speech"},
        "words": transcript, "sentences": [[0, 3], [4, 7], [8, 11]], "timed": True, "edit_gap_s": 0.12,
        "caption_words": "edit", "signals": {"duration": pre + length + 3.0}, "layout": "framed",
        "options": {"captions": bool(options.get("captions", True)),
                    "caption_style": str(options.get("caption_style") or "bold"), "broll": False,
                    "memes": bool(options.get("memes", True)), "sfx": True, "music": False,
                    "max_clip_seconds": int(options.get("max_clip_seconds", 60))},
        "watermark_text": (watermark_text or "").strip(), "logo": logo,
        # Cut from speech, so memes can be placed and the transcript cut.
        "edit": {"segments": [[pre, pre + length]], "speed": 1.0, "words": transcript[4:8]},
        "captions": [{"i": n, "text": w, "start_s": n * 0.5, "end_s": n * 0.5 + 0.4} for n, w in enumerate(words)],
        "memes": [{"id": "giphy-mock1", "start_s": 2.0, "duration_s": 1.5}],
        "cutaways": [], "beats": [{"start_s": 1.0, "style": "punch", "text": ""}],
        "memes_available": [{"id": "giphy-mock1", "path": f"{stem}_assets/meme_0.gif", "title": "lol",
                             "provider": "giphy", "mood": "funny", "sound": None}],
    }
    path = video.with_name(f"{stem}_manifest.json")
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path, excerpt


def _share_ai_capacity() -> None:
    """Workers are separate processes: how much each shared key and route was used, and which are resting at a limit
    until when, is shared through one file in the data dir (app/balance.py), so the workers spread calls together and
    a worker that learned of a limit spares the others a refused request."""
    from app.config import settings as app_settings

    from ..config import settings as saas_settings

    if not str(getattr(app_settings, "balance_state_file", "") or "").strip():
        app_settings.balance_state_file = str(Path(saas_settings.data_dir) / "_shared_cache" / "balance.json")


class ClipperEngine:
    name = "clipper"

    def ai_wait(self) -> float:
        """Seconds until the AI can take a job (every model it may use at its rate limit), 0 when it can now. Asked
        before a job is fetched or handed to a runner, so a job the AI cannot serve waits without spending a download
        or a transcription."""
        os.environ.setdefault("DOOMSCROLLER_ENV_FILE", "")
        if os.environ.get("DOOMSCROLLER_ENV_FILE"):
            return 0.0
        try:
            from app.clipper import ai

            _share_ai_capacity()
            return float(ai.capacity_wait())
        except Exception:  # never a reason to hold a job back
            log.exception("could not read the AI's capacity")
            return 0.0

    def prepare(self, *, source: str, work_dir: Path) -> dict:
        """Fetch the source into the job's scratch dir (where `run` would download it) and describe it, for a render
        on another machine (saas.render). Raises EngineError as `run` would for a source it cannot fetch."""
        os.environ.setdefault("DOOMSCROLLER_ENV_FILE", "")
        if os.environ.get("DOOMSCROLLER_ENV_FILE"):
            raise EngineError("engine_misconfigured", "The clip engine is misconfigured.")
        try:
            from app.clipper import metering
            from app.clipper import standalone
        except ImportError as exc:
            log.error("clipper engine unavailable: %s", exc)
            raise EngineError("engine_unavailable", "The clip engine is not available right now.", retryable=True)
        with metering.metered() as meter:
            try:
                prepared = standalone.prepare_source(source, Path(work_dir))
            except Exception as exc:
                clip_error = getattr(standalone, "ClipError", None)
                if clip_error is not None and isinstance(exc, clip_error):
                    raise EngineError(str(getattr(exc, "code", "fetch_failed")), str(getattr(exc, "message", exc))[:300],
                                      meter=meter.summary())
                log.exception("clip engine crashed while fetching")
                raise EngineError("engine_crashed", "Something went wrong while fetching your video.", retryable=True,
                                  meter=meter.summary())
            summary = meter.summary()
        return {**prepared, "meter": summary, "capabilities": standalone.capabilities()}

    def run(self, *, source: str, out_dir: Path, options: dict, brand_name: Optional[str],
            watermark_text: Optional[str], recent_memes: Sequence[str], on_stage: StageCallback,
            logo_path: Optional[str] = None, custom_memes: Sequence[str] = (), prepared: Optional[dict] = None,
            allow_clip: Optional[AllowClip] = None) -> dict:
        # The owner's growth-loop .env must never configure a customer job (it carries their cookies,
        # keys and turns real uploads on). saas_serve.py sets this before anything imports app.*; this
        # is the second lock on the same door.
        os.environ.setdefault("DOOMSCROLLER_ENV_FILE", "")
        if os.environ.get("DOOMSCROLLER_ENV_FILE"):
            raise EngineError("engine_misconfigured", "The clip engine is misconfigured.")
        try:
            from app.clipper import metering
            from app.clipper import standalone
        except ImportError as exc:
            log.error("clipper engine unavailable: %s", exc)
            raise EngineError("engine_unavailable", "The clip engine is not available right now.", retryable=True)
        # cache_dir also receives the source download and transcript, so it is per job (private, and
        # removed by the worker afterwards), never a cache shared between customers. shared_cache_dir holds only
        # public stock/meme search results and downloads: shared so Pixabay's 24h cache rule holds and Giphy
        # quota is not re-spent on every job.
        from ..config import settings as saas_settings

        shared_cache = Path(saas_settings.data_dir) / "_shared_cache"
        _share_ai_capacity()
        fetched = str((prepared or {}).get("path") or "")
        if prepared and fetched and Path(fetched).is_file():
            source = fetched  # already fetched (saas.render): render that file, never download the link again
        else:
            prepared = None
        with metering.metered() as meter:
            try:
                result = standalone.clip_to_directory(
                    source, out_dir, count=options.get("clips", 3), language=options.get("language", "auto"),
                    layout=options.get("layout", "framed"), captions=bool(options.get("captions", True)),
                    broll=bool(options.get("broll", True)), memes=bool(options.get("memes", True)),
                    sfx=bool(options.get("sfx", True)), music=bool(options.get("music", False)),
                    max_clip_seconds=int(options.get("max_clip_seconds", 60)), brand_name=brand_name,
                    watermark_text=watermark_text, recent_memes=tuple(recent_memes), on_stage=on_stage,
                    logo_path=logo_path, custom_memes=tuple(custom_memes),
                    cache_dir=Path(out_dir).parent / "work", shared_cache_dir=shared_cache,
                    allow_clip=allow_clip, caption_style=str(options.get("caption_style") or "bold"),
                    **({"prepared": prepared_fields(prepared)} if prepared else {}),
                    **search_and_format_kwargs(options))
            except JobCanceled:
                raise
            except Exception as exc:
                clip_error = getattr(standalone, "ClipError", None)
                if clip_error is not None and isinstance(exc, clip_error):
                    raise clip_error_to_engine(exc, meter.summary(), "clip_failed")
                log.exception("clip engine crashed")
                raise EngineError("engine_crashed", "Something went wrong while making your clips.", retryable=True,
                                  meter=meter.summary())
            summary = meter.summary()
        if not isinstance(result, dict):
            raise EngineError("engine_crashed", "The clip engine returned nothing.")
        result = dict(result)
        result["meter"] = result.get("meter") or summary
        return result

    def highlights(self, *, sources: Sequence[str], out_dir: Path, options: dict, watermark_text: Optional[str],
                   on_stage: StageCallback, prepared: Optional[dict] = None) -> dict:
        os.environ.setdefault("DOOMSCROLLER_ENV_FILE", "")
        if os.environ.get("DOOMSCROLLER_ENV_FILE"):
            raise EngineError("engine_misconfigured", "The clip engine is misconfigured.")
        try:
            from app.clipper import metering, standalone
            from app.longform import highlights
        except ImportError as exc:
            log.error("highlights engine unavailable: %s", exc)
            raise EngineError("engine_unavailable", "The clip engine is not available right now.", retryable=True)
        _share_ai_capacity()
        fetched = str((prepared or {}).get("path") or "")
        if prepared and fetched and Path(fetched).is_file() and len(sources) == 1:
            sources = [fetched]  # already fetched (saas.render): never download the link again
        else:
            prepared = None
        with metering.metered() as meter:
            try:
                result = highlights.highlights_to_directory(
                    list(sources), out_dir, minutes=int(options.get("minutes") or 5),
                    language=options.get("language", "auto"), sfx=bool(options.get("sfx", True)),
                    watermark_text=watermark_text, on_stage=on_stage, cache_dir=Path(out_dir).parent / "work",
                    **({"prepared": prepared_fields(prepared)} if prepared else {}))
            except JobCanceled:
                raise
            except standalone.ClipError as exc:
                raise clip_error_to_engine(exc, meter.summary(), "clip_failed")
            except Exception:
                log.exception("highlights engine crashed")
                raise EngineError("engine_crashed", "Something went wrong while making your highlights.",
                                  retryable=True, meter=meter.summary())
            summary = meter.summary()
        result = dict(result)
        result["meter"] = result.get("meter") or summary
        return result

    def _motion(self, call):
        """A motion script step, with an AI at its limits as AI_BUSY (the job waits) and a crash as engine_crashed."""
        os.environ.setdefault("DOOMSCROLLER_ENV_FILE", "")
        if os.environ.get("DOOMSCROLLER_ENV_FILE"):
            raise EngineError("engine_misconfigured", "The clip engine is misconfigured.")
        try:
            from app.clipper import ai
        except ImportError as exc:
            log.error("motion script engine unavailable: %s", exc)
            raise EngineError("engine_unavailable", "The script writer is not available right now.", retryable=True)
        _share_ai_capacity()
        try:
            return call()
        except ai.AIBusy as exc:
            raise EngineError(AI_BUSY, "Our AI is at capacity.", retry_after=exc.retry_after_s)
        except EngineError:
            raise
        except Exception:
            log.exception("motion script step crashed")
            raise EngineError("engine_crashed", "Something went wrong while writing your script.", retryable=True)

    def motion_write(self, *, options: dict) -> dict:
        def call():
            from app.motion import script

            got = script.write(options["template"], options["prompt"], options["language"], options["tone"],
                               int(options.get("seconds") or 45))
            if not got:
                raise EngineError("script_failed", "Our AI couldn't write a usable script for that prompt.")
            return got
        return self._motion(call)

    def motion_check(self, *, options: dict, script: dict) -> dict:
        from app.motion import review

        return self._motion(lambda: review.check(script, topic=options["prompt"], lang=options["language"]))

    def motion_rewrite(self, *, options: dict, script: dict, beat_id: str) -> Optional[tuple]:
        from app.motion import review

        return self._motion(lambda: review.rewrite(script, beat_id, topic=options["prompt"], lang=options["language"],
                                                   tone=options["tone"]))

    def rerender(self, *, manifest_path: str, spec: dict, out_path: Path, on_stage: StageCallback,
                 logo_path: Optional[str] = None, custom_memes: Sequence[str] = (), aspect: Optional[str] = None,
                 caption_language: Optional[str] = None) -> dict:
        os.environ.setdefault("DOOMSCROLLER_ENV_FILE", "")
        if os.environ.get("DOOMSCROLLER_ENV_FILE"):
            raise EngineError("engine_misconfigured", "The clip engine is misconfigured.")
        try:
            from app.clipper import metering
            from app.clipper import standalone
        except ImportError as exc:
            log.error("clipper engine unavailable: %s", exc)
            raise EngineError("engine_unavailable", "The clip editor is not available right now.", retryable=True)
        if not hasattr(standalone, "rerender_clip"):
            raise EngineError("engine_unavailable", "The clip editor is not available right now.", retryable=True)
        with metering.metered() as meter:
            try:
                result = standalone.rerender_clip(manifest_path, spec, out_path, custom_memes=tuple(custom_memes),
                                                  logo_path=logo_path, on_stage=on_stage,
                                                  **({"aspect": aspect} if aspect else {}),
                                                  **({"caption_language": caption_language} if caption_language else {}))
            except JobCanceled:
                raise
            except Exception as exc:
                clip_error = getattr(standalone, "ClipError", None)
                if clip_error is not None and isinstance(exc, clip_error):
                    raise EngineError(str(getattr(exc, "code", "clip_failed")), str(getattr(exc, "message", exc))[:300],
                                      meter=meter.summary())
                log.exception("clip editor crashed")
                raise EngineError("engine_crashed", "Something went wrong while rendering your edit.", retryable=True,
                                  meter=meter.summary())
            summary = meter.summary()
        if not isinstance(result, dict):
            raise EngineError("engine_crashed", "The clip editor returned nothing.")
        result = dict(result)
        result["meter"] = result.get("meter") or summary
        return result


def prepared_fields(prepared: dict) -> dict:
    """The source description clip_to_directory takes: prepare()'s dict without its bookkeeping."""
    return {k: v for k, v in (prepared or {}).items()
            if k not in ("meter", "capabilities", "path", "size_bytes", "duration_s")}


def get_engine() -> Engine:
    name = (settings.engine or "mock").lower()
    if name == "clipper":
        return ClipperEngine()
    if settings.is_prod:
        log.warning("SAAS_ENGINE=%s in prod: jobs will produce placeholder clips", name)
    return MockEngine()
