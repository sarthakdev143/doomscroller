"""The clipper as a self-contained function, for callers that are not the owner's growth loop (the SaaS).

``clip_to_directory`` takes one long video (a link or a file the caller has the rights to) and writes
finished 1080x1920 clips, each with a thumbnail, into one directory. It never touches the database or
any channel or growth state, and every file it writes lands under ``out_dir`` (downloads, stock and meme
caches and transcripts go to ``out_dir/.cache`` unless ``cache_dir`` names another place). The edit,
decoration and render go through :func:`app.clipper.produce.produce_clip`, the same core the owner's
queue uses, so both get the same fixes.

The clipper reads its options from the process-wide ``settings``, so a run applies the caller's options
as temporary overrides under a lock: one run at a time per process (renders are CPU-bound anyway).

Every stage is a module-level name (``fetch``, ``transcribe``, ``analyse``, ``pick_speech``,
``produce_clip``, ``make_thumbnail``...) so tests can replace the ffmpeg and network work.
"""
from __future__ import annotations

import json
import logging
import math
import threading
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterator, Optional, Sequence, Union

from app.config import settings
from app.logging_config import scrub_secrets

from . import ai, cc0_sfx, editor, languages, metering, subtitles
from . import canvas as canvases
from . import scoring, search, translate
from . import music as music_mod
from . import sfx as sfx_mod
from .broll import StockSession
from .caption_styles import DEFAULT as _DEFAULT_CAPTION_STYLE, NAMES as _CAPTION_STYLES
from .ingest import IngestError, SourceVideo, customer_source, fetch
from .media import Interrupted, MediaError, probe, require_tools, run_ffmpeg
from .memes import MemeSession, custom_candidates
from .moments import Moment, pick_speech, pick_visual
from .edit import EditPass
from .produce import Steps, produce_clip, render_edit
from .signals import analyse
from .transcribe import TranscribeError, transcribe

log = logging.getLogger(__name__)

STAGES = ("queued", "fetching", "transcribing", "selecting", "rendering", "done")
_LAYOUTS = ("framed", "fill")
_MAX_HASHTAGS = 5
_lock = threading.RLock()
# How many Shorts: no product cap. A caller asks for a number or "auto" (as many as the video holds); the only bound
# is this guard against abuse, which scales with length: at most one Short per this many seconds of source.
SECONDS_PER_SHORT = 30
# "auto" trusts a judge's score to say which moments are worth posting. Where nothing scores them (no AI, or rules
# ranking frames for a text-only model), "as many as possible" would tile the video, so it takes this many instead.
AUTO_WITHOUT_A_JUDGE = 3


def clip_target(count: Union[int, str, None], duration: float) -> int:
    """The most Shorts to make from a source this long: ``count`` ("auto" meaning as many as the guard allows),
    never above one per :data:`SECONDS_PER_SHORT` seconds, never below one."""
    ceiling = max(1, int(max(0.0, float(duration)) // SECONDS_PER_SHORT)) if math.isfinite(duration) else 1
    if is_auto(count):
        return ceiling
    try:
        return max(1, min(int(count), ceiling))
    except (TypeError, ValueError):
        return min(3, ceiling)


def is_auto(count: Union[int, str, None]) -> bool:
    return isinstance(count, str) and count.strip().lower() == "auto"


class ClipError(RuntimeError):
    """A job that produced no clips. ``code`` is machine-readable; the message is safe to show a customer.

    ``"ai_busy"`` is not a failure of the video: every AI model was at its limit (``retry_after_s`` until the first
    frees), so the caller should run the job again then. ``"ai_unavailable"``: the AI answered nothing usable where an
    answer was required."""

    def __init__(self, code: str, message: str, *, retry_after_s: Optional[float] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after_s = retry_after_s


@contextmanager
def _overrides(values: dict) -> Iterator[None]:
    before = {name: getattr(settings, name) for name in values}
    try:
        for name, value in values.items():
            setattr(settings, name, value)
        yield
    finally:
        for name, value in before.items():
            setattr(settings, name, value)


def _meter():
    """The caller's meter when one is active (the SaaS engine wraps the job), else one for this run."""
    current = metering.active()
    return nullcontext(current) if current is not None else metering.metered()


def hashtags(tags: Sequence[str], title: str = "") -> list[str]:
    """Up to five clean hashtags from the AI's topic tags, always ending with #shorts."""
    out: list[str] = []
    for raw in list(tags or ()):
        tag = languages.hashtag(raw).replace("_", "").lower()
        if tag and not tag.isdigit() and f"#{tag}" not in out:
            out.append(f"#{tag}")
        if len(out) >= _MAX_HASHTAGS - 1:
            break
    out.append("#shorts")
    return out


def logo_ok(path: str) -> bool:
    """Whether a customer's logo is a real image: checked once, so a bad upload cannot fail every clip."""
    try:
        from PIL import Image

        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            return img.width > 0 and img.height > 0
    except Exception:
        return False


def resolve_sfx_pack(explicit: Optional[Path], cache: Path) -> Path:
    """The caller's pack, else the CC0 pack. Resolved before CONTENT_DIR is pointed at the job's cache."""
    if explicit:
        return Path(explicit).expanduser()
    try:
        return cc0_sfx.ensure_pack()
    except (OSError, ValueError) as exc:
        # No pack at all means every cue is synthesised in the render, which is still licence-free.
        log.warning("standalone: no CC0 sound pack (%s); effects are synthesised", exc)
        return cache / "sfx_none"


def write_bundle(*args, **kwargs):
    """What a clip was made from, kept for :func:`rerender_clip` (a module-level name, so tests can stub it)."""
    return editor.write_bundle(*args, **kwargs)


def rerender_clip(manifest_path, spec, out_path, *, custom_memes: Sequence[str] = (), logo_path: Optional[str] = None,
                  sfx_pack_dir: Optional[Path] = None, music_dir: Optional[Path] = None,
                  cache_dir: Optional[Path] = None,
                  on_stage: Optional[Callable[[str, float], None]] = None, aspect: Optional[str] = None,
                  caption_language: Optional[str] = None) -> dict:
    """Render a clip again from its manifest with an edit spec applied, on its own canvas or ``aspect``'s, in its own
    language or ``caption_language``'s version. See :func:`app.clipper.editor.rerender_clip`; a highlights video's
    manifest (no captions, so no language versions) goes to app.longform.highlights."""
    if _manifest_kind(manifest_path) == "highlights":
        from app.longform import highlights

        return highlights.rerender(manifest_path, spec, out_path, on_stage=on_stage)
    return editor.rerender_clip(manifest_path, spec, out_path, custom_memes=custom_memes, logo_path=logo_path,
                                sfx_pack_dir=sfx_pack_dir, music_dir=music_dir, cache_dir=cache_dir,
                                on_stage=on_stage, aspect=aspect, caption_language=caption_language)


def _manifest_kind(manifest_path) -> str:
    try:
        data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""  # editor.rerender_clip reports an unreadable manifest itself
    return str(data.get("kind") or "") if isinstance(data, dict) else ""


def no_match(prompt: str, searched: bool) -> ClipError:
    """The error for a search that found nothing, in words a customer can act on."""
    asked = search.shown(prompt)
    if searched:
        return ClipError("no_match", f"Nothing in this video matches \u201c{asked}\u201d.")
    return ClipError("search_unavailable", f"We couldn't search this video for \u201c{asked}\u201d.")


def shown_score(moment: Moment, made, words: Sequence, signals) -> dict:
    """The 0-100 a customer sees for this clip, from the cut as rendered (app.clipper.scoring)."""
    edit = made.edit
    said = list(edit.output_words()) if edit is not None and edit.words else [
        w for w in words if w.start >= moment.start - 0.05 and w.end <= moment.end + 0.05]
    plan = made.plan
    length = max(0.0, float(plan.duration or 0.0) - float(getattr(plan, "tail", 0.0) or 0.0))
    return scoring.clip_score(kind=moment.kind, moment_score=float(moment.score or 0.0), judged=bool(moment.ai_title),
                              words=said, start=moment.start, end=moment.end, duration=length, signals=signals,
                              relevance=moment.relevance)


def rendition_path(clip_path: Path, aspect: str, language: str = "") -> Path:
    return clip_path.with_name(f"{clip_path.stem}_{aspect.replace(':', 'x')}{f'_{language}' if language else ''}.mp4")


def renditions(aspects: Sequence[str], *, src, info, signals, moment: Moment, words: Sequence, clip_path: Path,
               made, number: int, warn: Callable[[str], None], options: dict, language: str = "",
               translation: Optional[dict] = None) -> list[dict]:
    """The clip's edit rendered again on each other canvas asked for, or with ``translation`` (one language of
    :func:`app.clipper.translate.translate_clip`, ``language`` its code) on each canvas. One that fails costs only
    itself."""
    out: list[dict] = []
    extra: dict = {}
    if translation is not None:  # every word on screen is the translation's (the summary lines read these fields)
        moment = replace(moment, hook=translation["hook"], title=translation["title"], reveal=translation["reveal"],
                         description=translation["description"])
        extra = {"phrases": translation["lines"], "text_language": language}
    named = f"{languages.label(language)} " if language else ""
    for aspect in aspects:
        path = rendition_path(clip_path, aspect, language)
        try:
            with _overrides({"clip_aspect": aspect}):
                own = replace(made.edit) if made.edit is not None else None  # a failed picture costs this frame only
                if own is not None and translation is not None:
                    own.beats = translate.translated_beats(own.beats, translation["beats"])
                other = render_edit(src, info, signals, replace(moment), words, str(path), own, warn=warn,
                                    **options, **extra)
        except Interrupted:
            raise
        except Exception as exc:  # the clip stands; it only lacks this frame
            warn(f"clip {number} has no {named}{aspect} version: {exc}")
            continue
        thumb = make_thumbnail(path, other.plan.duration)
        row = {"aspect": aspect, "path": str(path), "thumbnail_path": str(thumb) if thumb else None,
               "duration_s": round(other.plan.duration, 2)}
        if translation is not None:  # the credits stay as they are: they name the footage's and music's owners
            row.update(language=language, title=translation["title"],
                       description=" ".join(p for p in (translation["description"], made.credit) if p)[:5000],
                       hashtags=list(translation["hashtags"]))
        out.append(row)
    return out


_PREPARED_FIELDS = ("title", "description", "author", "author_name", "url", "source", "source_id", "keywords",
                    "title_from_filename")


def capabilities() -> dict:
    """What this process's configuration lets a run do, for a caller that renders on another machine.

    A remote renderer compares its own answer with the dispatcher's: a runner without the transcription or AI
    keys the laptop has would quietly make worse clips (no captions, rule titles), so a mismatch is a reason to
    render elsewhere, not to ship them.
    """
    from . import broll, whisper_stt

    sarvam = bool(str(settings.sarvam_api_key or "").strip())
    return {
        "ai": bool(ai.available()),
        "vision": bool(ai.can_see()),
        "deepgram": bool(str(settings.deepgram_api_key or "").strip()),
        "whisper": bool(whisper_stt.available()),
        # faster-whisper on this machine, the route left when every hosted one is out of quota (render runners).
        "local_whisper": bool(whisper_stt.local_available()),
        "sarvam": sarvam,
        # Hindi captioned word by word (Sarvam's per-word timestamps): code from before it would cut Hindi with phrase
        # timing and no word captions, so a runner that does not name this refuses a job from a machine that does.
        "sarvam_word_timing": sarvam,
        # Every language in app/clipper/languages.py with its fonts: a runner on code from before the registry would
        # leave a Tamil or Spanish job's speech uncaptioned.
        **{f"language_{code}": True for code in languages.CODES},
        "stock": bool(broll.provider()),
        "giphy": bool(str(getattr(settings, "giphy_api_key", "") or "").strip()),
        # Features a job's options can ask for: a runner whose clipper predates them lacks the key and refuses it.
        "prompt_search": True,
        "formats": True,
        "translated_captions": True,
        "highlights": True,  # app.longform.highlights (options.output "highlights")
        # Every caption look this code can draw: a runner checked out at older code lacks a newer style's name and
        # refuses the job (it then renders here) rather than drawing a customer's chosen look as the default.
        **{f"caption_style_{name}": True for name in _CAPTION_STYLES},
    }


def prepare_source(source: str, cache_dir: Path) -> dict:
    """Fetch ``source`` (a link or a file) into ``cache_dir`` and describe it, without cutting anything.

    For a caller that fetches on one machine and renders on another (the SaaS fetches links from the owner's
    connection, because hosted runners' addresses are blocked by YouTube): pass the result back as
    ``clip_to_directory(path, ..., prepared=<this dict>)`` and the run uses this title, description and
    keywords instead of the file name. Raises :class:`ClipError` (``fetch_failed``, ``media_error``,
    ``unreadable_source``) as ``clip_to_directory`` would.
    """
    from . import ingest

    cache = Path(cache_dir).expanduser().resolve()
    cache.mkdir(parents=True, exist_ok=True)
    # A customer's link: on a build with the network guard (app.clipper.netguard), the same guard a direct run uses.
    guard = getattr(ingest, "customer_source", None)
    with _lock, _overrides({"content_dir": str(cache)}), _meter():
        try:
            with (guard() if callable(guard) else nullcontext()):
                src = fetch(source)
            require_tools()
            info = probe(src.path)
        except ClipError:
            raise
        except IngestError as exc:
            raise ClipError("fetch_failed", scrub_secrets(str(exc))) from None
        except MediaError as exc:
            raise ClipError("media_error", scrub_secrets(str(exc))) from None
    if not math.isfinite(info.duration) or info.duration <= 0:
        raise ClipError("unreadable_source", "the video has no playable length")
    path = Path(src.path)
    out = {name: getattr(src, name) for name in _PREPARED_FIELDS}
    out["keywords"] = [str(k)[:100] for k in list(out.get("keywords") or [])[:20]]
    out.update({"path": str(path), "duration_s": round(info.duration, 2),
                "size_bytes": path.stat().st_size if path.is_file() else 0})
    return out


def _prepared_source(path: str, prepared: dict) -> SourceVideo:
    """The source as :func:`prepare_source` described it, read from ``path`` (a copy on this machine)."""
    fields = {name: prepared.get(name) for name in _PREPARED_FIELDS if name in prepared}
    keywords = [str(k)[:100] for k in list(fields.pop("keywords", None) or [])[:20]]
    text = {k: str(v or "")[:4000 if k == "description" else 500] for k, v in fields.items()
            if k != "title_from_filename"}
    return SourceVideo(path=path, keywords=keywords, title_from_filename=bool(fields.get("title_from_filename")),
                       **text)


def make_thumbnail(clip_path: Path, duration: float) -> Optional[Path]:
    """A JPEG of one frame a third of the way in, after the hook has left the screen. None if it fails."""
    target = clip_path.with_suffix(".jpg")
    at = max(0.0, min(duration * 0.33, max(0.0, duration - 0.5))) if math.isfinite(duration) else 0.0
    try:
        with metering.timed("render", stage="thumbnail", output_seconds=0.0):
            run_ffmpeg(["-ss", f"{at:.3f}", "-i", str(clip_path), "-frames:v", "1", "-q:v", "3", str(target)])
    except MediaError as exc:
        log.warning("standalone: no thumbnail for %s: %s", clip_path.name, exc)
        return None
    return target if target.is_file() and target.stat().st_size > 0 else None


def clip_to_directory(source: str, out_dir: Path, *, count: Union[int, str] = 3, language: str = "auto",
                      layout: str = "framed", captions: bool = True, broll: bool = True,
                      memes: bool = True, sfx: bool = True, music: bool = False,
                      max_clip_seconds: int = 60, brand_name: Optional[str] = None,
                      watermark_text: Optional[str] = None, recent_memes: Sequence[str] = (),
                      on_stage: Optional[Callable[[str, float], None]] = None,
                      logo_path: Optional[str] = None, custom_memes: Sequence[str] = (),
                      cache_dir: Optional[Path] = None, sfx_pack_dir: Optional[Path] = None,
                      music_dir: Optional[Path] = None, shared_cache_dir: Optional[Path] = None,
                      prepared: Optional[dict] = None,
                      allow_clip: Optional[Callable[[int, float], bool]] = None,
                      prompt: str = "", aspects: Sequence[str] | str = (canvases.DEFAULT_ASPECT,),
                      caption_style: str = _DEFAULT_CAPTION_STYLE, caption_languages: Sequence[str] = ()) -> dict:
    """Cut up to ``count`` finished clips from ``source`` into ``out_dir``: a number, or ``"auto"`` for as many as the
    video holds. Either way only moments the judge scores as worth posting are cut, they never overlap, and there are
    at most one per :data:`SECONDS_PER_SHORT` seconds of source. Raises :class:`ClipError` if none can be made.

    ``allow_clip(index, finished_s)``, when given, is asked before each clip is rendered (``index`` counts the clips
    made, 1 for the first; ``finished_s`` is their total length so far). False stops the run there, keeping the clips
    already made: the SaaS uses it to make each further Short only once the customer's balance covers it.

    ``prompt`` is what the customer wants the clips to be about ("the part about pricing", "funny moments"): the
    pickers search for it and keep only what matches (app.clipper.search), so a run may return fewer clips than
    ``count``. Nothing matching raises ``ClipError("no_match")``; a request that could not be searched at all (no AI
    answered and its words name nothing to look for) raises ``ClipError("search_unavailable")``.

    ``aspects`` are the frames to render each clip in (app.clipper.canvas: "9:16", "1:1", "4:5", "16:9"). The first
    is the clip itself; each other one is the same edit rendered on that canvas, listed in the clip's
    ``renditions`` (``[{"aspect", "path", "thumbnail_path", "duration_s"}]``). Only the first carries the editing
    bundle. Each clip's ``score`` is the 0-100 shown to customers (app.clipper.scoring), with ``score_reason`` (one
    line) and ``score_parts``; None when nothing about the clip could be measured.

    Returns ``{"source": {...}, "clips": [...], "warnings": [...], "moments_found": int, "stopped_early": bool,
    "meter": <metering summary>}``. ``moments_found`` counts the moments picked (some may fail to render). Each clip's
    ``memes_used`` holds opaque meme identity keys: pass the ones from a customer's recent clips back in as
    ``recent_memes`` and their next clips will not repeat a meme. ``on_stage(stage, progress)`` is called
    with the job stages (fetching, transcribing, selecting, rendering, done) and overall progress 0..1; an
    exception raised from it stops the run (that is how a caller cancels).

    ``logo_path`` is an image shown small in the safe band where the brand handle would be (it replaces
    ``brand_name``'s text). ``custom_memes`` are the customer's own GIF/MP4/WebM/PNG files, offered before
    the meme library on each reaction beat, with the same no-repeat rule and a sound of their own or a
    matching sting. Both are read from where they are; nothing is written beside them.

    ``sfx_pack_dir`` defaults to the CC0-only pack (:mod:`app.clipper.cc0_sfx`, synthesised on first use), never
    the owner's meme-sound pack; ``music_dir`` defaults to an empty folder under the cache, so music (when on)
    is the zero-copyright synthesised bed.

    ``caption_style`` is the word captions' look (``app.clipper.caption_styles``: bold, minimal, karaoke, pop,
    boxed, twotone); anything else gets the default, bold. A clip re-rendered from its manifest keeps it.

    ``caption_languages`` (registry codes, at most :data:`app.clipper.translate.MAX_EXTRA`; the speech's own and
    unknown ones are skipped) adds the clip in each language: its captions as translated lines timed to the speech they
    carry, its hook, graphics, title, description and hashtags translated (one AI call per clip), rendered on every
    canvas asked for. Each is listed in ``renditions`` with its ``language``, ``title``, ``description`` and
    ``hashtags``. A language the AI did not translate completely is left out of that clip, with a warning.

    ``shared_cache_dir`` holds only stock-footage and meme searches and downloads, so jobs share them
    (Pixabay asks for 24h caching; Giphy's quota is small). The source, transcript and everything else
    stay private under ``cache_dir``. Without it those caches live under ``cache_dir`` too.

    ``prepared`` is :func:`prepare_source`'s description of ``source`` (then a file already fetched, possibly on
    another machine): the run takes its title, description and keywords from it rather than the file name.
    """
    out = Path(out_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    cache = Path(cache_dir).expanduser().resolve() if cache_dir else out / ".cache"
    pack = resolve_sfx_pack(sfx_pack_dir, cache)
    if not is_auto(count):
        try:
            count = max(1, int(count))
        except (TypeError, ValueError):
            count = 3
    max_clip_seconds = max(15, min(90, int(max_clip_seconds)))
    wanted_language = language if language in ("auto", *languages.CODES) else "auto"
    formats = canvases.aspects(aspects)
    extra_languages = tuple(dict.fromkeys(c for c in caption_languages if c in languages.CODES))[:translate.MAX_EXTRA]
    prompt = search.clean_prompt(prompt)

    def report(stage: str, progress: float) -> None:
        if on_stage is not None:
            on_stage(stage, round(max(0.0, min(1.0, progress)), 3))

    values = {
        "content_dir": str(cache),
        "clip_layout": layout if layout in _LAYOUTS else "framed",
        "clip_caption_style": caption_style if caption_style in _CAPTION_STYLES else _DEFAULT_CAPTION_STYLE,
        "clip_broll": bool(broll),
        "clip_memes": bool(memes),
        "clip_sfx": bool(sfx),
        "clip_music": bool(music),
        "clip_sfx_pack_dir": str(pack),
        "clip_music_dir": str(Path(music_dir).expanduser() if music_dir else cache / "music"),
        "clip_max_sec": max_clip_seconds,
        "clip_min_sec": min(settings.clip_min_sec, max_clip_seconds),
        "clip_edit_target_sec": min(settings.clip_edit_target_sec, max(12, int(max_clip_seconds * 0.8))),
        "clip_auto_queue": False,
        "brand_name": "",
        "clip_shared_cache_dir": str(Path(shared_cache_dir).expanduser().resolve()) if shared_cache_dir else "",
        # The edit, and the stock judged for it, are made on the first frame asked for; others re-render that edit.
        "clip_aspect": formats[0],
        "clip_source_ratio": 0.0,  # set once the source is probed; restored with the rest
    }
    with _lock, _overrides(values), _meter() as meter:
        try:
            result = _run(source, out, count=count, wanted_language=wanted_language, captions=captions,
                          max_clip_seconds=max_clip_seconds, brand=(brand_name or "").strip(),
                          watermark=(watermark_text or "").strip(), recent_memes=recent_memes, report=report,
                          logo=str(logo_path or "").strip(), custom_memes=custom_memes, prepared=prepared,
                          allow_clip=allow_clip, prompt=prompt, formats=formats, caption_languages=extra_languages)
        except (ClipError, Interrupted):
            raise
        except ai.AIBusy as exc:
            raise ClipError("ai_busy", f"the AI is at capacity: {exc}", retry_after_s=exc.retry_after_s) from None
        except ai.AIUnavailable as exc:
            raise ClipError("ai_unavailable", f"the AI could not judge this video: {exc}") from None
        except IngestError as exc:
            raise ClipError("fetch_failed", scrub_secrets(str(exc))) from None
        except MediaError as exc:
            raise ClipError("media_error", scrub_secrets(str(exc))) from None
        result["meter"] = meter.summary() if meter is not None else {}
    return result


def _run(source: str, out: Path, *, count: Union[int, str], wanted_language: str, captions: bool,
         max_clip_seconds: int, brand: str, watermark: str, recent_memes: Sequence[str],
         report: Callable[[str, float], None], logo: str = "", custom_memes: Sequence[str] = (),
         prepared: Optional[dict] = None, allow_clip: Optional[Callable[[int, float], bool]] = None,
         prompt: str = "", formats: Sequence[str] = (canvases.DEFAULT_ASPECT,),
         caption_languages: Sequence[str] = ()) -> dict:
    warnings: list[str] = []

    def warn(message: str) -> None:
        cleaned = scrub_secrets(str(message))
        if cleaned not in warnings:
            warnings.append(cleaned)
            log.warning("standalone: %s", cleaned)

    require_tools()
    # Before anything is downloaded or transcribed (both paid for again on a retry): a job the AI cannot serve now
    # waits for it instead.
    ai.require_capacity()
    report("fetching", 0.02)
    with customer_source():  # a customer's link: supported platforms only, never a non-public address
        src = fetch(source)
    info = probe(src.path)
    if prepared:  # fetched elsewhere (prepare_source): its own title and keywords, not the file name's
        src = _prepared_source(src.path, prepared)
    if not math.isfinite(info.duration) or info.duration <= 0:
        raise ClipError("unreadable_source", "the video has no playable length")

    report("transcribing", 0.15)
    transcript = None
    try:
        transcript = transcribe(src.path, info, sidecar=False,
                                language_hint="" if wanted_language == "auto" else wanted_language)
    except TranscribeError as exc:
        warn(f"transcription failed, so no captions: {exc}")
    except MediaError as exc:
        warn(f"transcription failed, so no captions: {exc}")
    if transcript is not None and transcript.engine == "local_whisper":
        warn("every hosted speech-to-text service was out of quota or unavailable, so the speech was transcribed on "
             "the render machine (local Whisper)")
    # Speech in a language app/clipper/languages.py captions; any other keeps no words and takes the visual path.
    language = transcript.speech_language if transcript is not None else ""
    speech = bool(language)
    words = [w for w in transcript.words if w.end <= info.duration] if speech else []
    language = language or (transcript.spoken_language if transcript else "")
    if wanted_language != "auto" and language and language != wanted_language:
        warn(f"asked for {wanted_language}, but the speech sounds like {language}; clips follow the speech")
    burned_in = speech and subtitles.already_captioned(src.path, info)
    if speech and ai.available() and not ai.can_see():
        warn("the AI model in use cannot look at pictures, so the video was not checked for captions of its "
             "own, stock footage is off, and visual moments are picked by rules")

    report("selecting", 0.3)
    signals = analyse(src.path, info)
    # Word captions, word cuts and the sentence edit only where the engine timed each word and its timings are proven
    # for the language (languages.word_timed); otherwise the clean-vlog edit with the hook and summary lines.
    timed = languages.word_timed(transcript)
    note = languages.caption_note(wanted_language, transcript, timed)
    if note:
        warn(note)
    clean_vlog = speech and not timed
    stings = sfx_mod.trending(language=language) if settings.clip_sfx else {}
    min_score = 75.0 if ai.available() else 0.0
    target = clip_target(count, info.duration)
    # Speech moments are scored whenever an AI is there; frames only when it can see them.
    speech_count = target if (min_score > 0 or not is_auto(count)) else min(target, AUTO_WITHOUT_A_JUDGE)
    visual_count = (target if ((min_score > 0 and ai.can_see()) or not is_auto(count))
                    else min(target, AUTO_WITHOUT_A_JUDGE))
    if clean_vlog:
        pick_kw = {"min_sec": 15, "max_sec": min(max_clip_seconds, 30), "target_sec": min(22, max_clip_seconds)}
    else:
        pick_kw = {"min_sec": min(settings.clip_min_sec, max_clip_seconds), "max_sec": max_clip_seconds,
                   "target_sec": settings.clip_edit_target_sec}
    if prompt:  # what matches is the answer, so a search asks for as many as allowed and keeps only those
        speech_count = visual_count = target
    searched = search.Outcome()
    moments: list[Moment] = (pick_speech(words, signals, count=speech_count, title=src.title, sounds=tuple(stings),
                                         min_score=min_score, language=language, **pick_kw,
                                         prompt=prompt, outcome=searched) if speech else [])
    # A search never falls back to footage ranked by motion alone: only a model that can see can say it matches.
    if not moments and (not prompt or ai.can_see()):
        moments = pick_visual(src.path, info, signals, count=visual_count, title=src.title, min_score=min_score,
                              max_sec=min(max_clip_seconds, settings.clip_visual_sec),
                              prompt=prompt, outcome=searched, words=words, language=language)
    if not moments and prompt:
        raise no_match(prompt, searched.searched)
    if not moments:
        raise ClipError("no_moments", "no usable moments were found in this video")

    # The customer owns the footage, so the clip carries no "Credit:" line naming their own channel.
    shown_src = SourceVideo(path=src.path, title=src.title, description=src.description, author="", author_name="",
                        url=src.url, source=src.source, source_id=src.source_id, keywords=list(src.keywords),
                        title_from_filename=src.title_from_filename)
    stock = StockSession()
    mstock = MemeSession(recent={str(k) for k in recent_memes if k}, custom=custom_candidates(custom_memes))
    if logo and not logo_ok(logo):
        warn("the logo file is not a readable image, so clips carry no logo")
        logo = ""
    chosen = moments[:target]
    # One edit-pass request covers several clips (their instructions are the same), asked for as the clips are reached.
    steps = Steps(build_edit=EditPass([m for m in chosen if m.kind == "speech"]))
    # Stock is judged in the shape the framed picture really has, which needs the source's own shape.
    if info.width > 0 and info.height > 0:
        settings.clip_source_ratio = round(info.width / info.height, 4)
    clips: list[dict] = []
    finished = 0.0
    stopped_early = False
    stopped_by: Optional[str] = None
    for number, moment in enumerate(chosen, 1):
        report("rendering", 0.4 + 0.55 * (number - 1) / len(chosen))
        if allow_clip is not None and not allow_clip(len(clips) + 1, finished):
            stopped_early = True  # the caller's reason (its balance, its time limit); the clips made so far stand
            break
        clip_path = out / f"clip_{number:02d}_{int(moment.start)}_{int(moment.end)}.mp4"
        track = music_mod.pick(f"{src.source_id}_{int(moment.start)}") if settings.clip_music else None
        render_options = dict(timed=timed, language=language, burned_in=burned_in, stings=stings, track=track,
                              brand=brand, watermark=watermark, logo=logo, captions=captions)
        try:
            made = produce_clip(shown_src, info, signals, moment, words, str(clip_path), timed=timed,
                                language=language, burned_in=burned_in, stings=stings, stock=stock, mstock=mstock,
                                warn=warn, track=track, brand=brand, watermark=watermark, logo=logo,
                                max_sec=max_clip_seconds, captions=captions, steps=steps)
        except Interrupted:
            raise
        except ai.AIBusy:
            if not clips:
                raise  # nothing made yet: the whole job waits for capacity and runs again
            # Shorts already made are kept and paid for; the rest are not cut without the AI's edit.
            stopped_early, stopped_by = True, "ai_busy"
            break
        except Exception as exc:  # one clip failing costs only that clip
            warn(f"clip {number} failed: {exc}")
            continue
        thumb = make_thumbnail(clip_path, made.plan.duration)
        shown = shown_score(moment, made, words, signals)
        title = moment.title or (f"{src.title} - part {number}" if src.title else f"Clip {number}")
        description = " ".join(p for p in (moment.description, made.credit) if p).strip()
        tags = hashtags(moment.tags or tuple(src.keywords), title)
        translations: dict = {}
        wanted = [code for code in caption_languages if code != language]
        if wanted:
            edit = made.edit
            translations = translate.translate_clip(
                wanted, spoken=language, lines=translate.phrases(edit.words if edit is not None and timed else []),
                hook=moment.hook, title=title, reveal=moment.reveal, description=moment.description, tags=tags,
                beats=[(b.at, b.text, b.label) for b in edit.beats] if edit is not None else [])
            for code in wanted:
                if code not in translations:
                    warn(translate.missing_note(number, code))
                else:
                    own = translations[code]
                    own["title"] = own["title"][:100]
                    own["hashtags"] = hashtags(own["hashtags"], own["title"])
        manifest = None
        try:
            manifest = write_bundle(
                clip_path, src_path=src.path, info=info, signals=signals, moment=moment, edit=made.edit,
                plan=made.plan, words=words,
                language=language, timed=timed, burned_in=burned_in, captions=captions, track=track,
                sting=str(stings[moment.sound]) if moment.sound in stings else None, brand=brand,
                watermark=watermark, logo=logo if getattr(made.plan, "logo", "") else "", title=title[:100],
                description=description[:5000], hashtags=tags,
                score=float(shown["score"] if shown["score"] is not None else 0.0), custom_memes=custom_memes,
                translations=translations,
                options={"captions": captions, "caption_style": settings.clip_caption_style,
                         "broll": settings.clip_broll, "memes": settings.clip_memes,
                         "sfx": settings.clip_sfx, "music": settings.clip_music, "max_clip_seconds": max_clip_seconds})
        except Interrupted:
            raise
        except Exception as exc:  # the clip is fine; only later editing is lost
            warn(f"clip {number} cannot be edited later: {exc}")
        clips.append({
            "path": str(clip_path),
            "thumbnail_path": str(thumb) if thumb else None,
            "duration_s": round(made.plan.duration, 2),
            "start_s": round(moment.start, 2),
            "end_s": round(moment.end, 2),
            "title": title[:100],
            "description": description[:5000],
            "hashtags": tags,
            "score": shown["score"],
            "score_reason": shown["reason"],
            "score_parts": shown["parts"],
            "language": language or "",
            "kind": moment.kind,
            "hook": moment.hook,
            "memes_used": [key for keys in made.meme_keys for key in keys],
            "manifest_path": str(manifest) if manifest else None,
            "source_excerpt_path": str(clip_path.with_name(f"{clip_path.stem}_source.mp4")) if manifest else None,
            "aspect": formats[0],
            "renditions": [*renditions(formats[1:], src=shown_src, info=info, signals=signals, moment=moment,
                                       words=words, clip_path=clip_path, made=made, number=number, warn=warn,
                                       options=render_options),
                           *(r for code, own in translations.items()
                             for r in renditions(formats, src=shown_src, info=info, signals=signals, moment=moment,
                                                 words=words, clip_path=clip_path, made=made, number=number,
                                                 warn=warn, options=render_options, language=code,
                                                 translation=own))],
        })
        finished += float(made.plan.duration or 0.0)
    if not clips:
        if stopped_early:
            raise ClipError("render_failed", "the run was stopped before any clip was made")
        raise ClipError("render_failed", warnings[-1] if warnings else "every clip failed to render")
    report("done", 1.0)
    return {
        "source": {"title": src.title, "duration_s": round(info.duration, 2), "author": src.author_name or src.author},
        "clips": clips,
        "warnings": warnings,
        "moments_found": len(chosen),
        "stopped_early": stopped_early,
        **({"stopped_by": stopped_by} if stopped_by else {}),
    }
