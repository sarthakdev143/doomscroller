"""Editing a finished clip by rendering it again, server-side.

Clips stay burned-in (captions, graphics, memes and sound are part of the pixels and the mix), so an edit
is a re-render. When the seam makes a clip it also keeps what is needed to make it again without the
original video or the network:

* ``<clip>_source.mp4``: the stretch of the source the clip came from, two seconds either side (starting on
  a whole second), re-encoded near-losslessly so its first frame is exactly where the manifest says;
* ``<clip>_assets/``: the stock-footage windows, meme files, meme sounds, music bed, ending sting and logo;
* ``<clip>_manifest.json``: the moment, the measured signals and the whole edit plan in the excerpt's time,
  plus the clip-timeline view an editor shows (caption words, memes, cutaways, beats).

:func:`rerender_clip` applies an edit spec to a manifest and renders a new file. The spec is the whole
desired edit, always applied to the ORIGINAL manifest (it is not cumulative, and a re-render writes no new
manifest). It never searches or downloads anything: memes come only from the manifest or the customer's own
files. The same manifest and spec give the same render, and the work is metered like a clip job.

Editing by transcript: the excerpt reaches a few whole sentences past the cut on either side, and the manifest keeps
every word in it (``words``, numbered from 0) with its sentences. A spec's ``cut`` names the words the clip keeps, as
ranges of those numbers, so a customer can delete words or sentences, take back what the first edit dropped, and add
the sentence before or after. The cut is rebuilt exactly as the pipeline cuts speech (``timeline.edit_segments``:
boundaries on word edges, on the 30 fps grid), and every spec time (trim, memes) is on the timeline of the spec's cut.
"""
from __future__ import annotations

import contextlib
import json
import logging
import math
import re
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Callable, Optional, Sequence

import numpy as np

from app.config import settings

from . import metering
from .broll import StockClip
from .edit import Beat, Cutaway, EditPlan, MemeOverlay, Reaction
from .media import MediaError, MediaInfo, probe, run_ffmpeg
from .memes import CUSTOM, MemeClip, _playable, custom_candidates, identity_keys
from .moments import Moment
from .render import LOGO_POSITIONS, NO_SOUND, ClipPlan
from .sfx import IMPACT, POP, WHOOSH
from .signals import Signals
from .timeline import (LEAD_IN_SEC, TAIL_SEC, Segment, detect_silences, edit_segments, on_grid, source_time,
                       total_duration)
from .transcribe import Word

log = logging.getLogger(__name__)

MANIFEST_VERSION = 1
EXCERPT_PAD_SEC = 2.0
# The excerpt keeps this many whole sentences either side of the cut (none reaching further than CONTEXT_MAX_SEC from
# it), so an edit can add the sentence before or after. Older bundles keep only EXCERPT_PAD_SEC.
CONTEXT_SENTENCES = 2
CONTEXT_MAX_SEC = 15.0
# The longest a cut may play, in output seconds, whatever the job's own limit (clip_to_directory caps it at 90 too).
MAX_CUT_SEC = 90.0
# An ending sting may hold the last frame a moment past the limit (saas.jobs.budget.TOLERANCE_S).
CUT_TOLERANCE_SEC = 2.0
MAX_CUT_RANGES = 400
# How long the render runs a clip on past its last word (render._END_HOLD), for a cut whose ending changed.
END_HOLD_SEC = 0.45
# Overlays anchored on words: kept with them only while the cut still plays that moment. A reaction (and its meme)
# is anchored at the end of its punchline, which may sit just past the kept word in the pause after it.
_ANCHOR_BEFORE, _ANCHOR_AFTER, _REACTION_AFTER = 0.05, 0.15, 0.6
# A phrase-timed edge (Hindi without word timing) moves into a pause this close to it, so it never clips a syllable.
_PHRASE_SNAP_SEC = 0.8
_PHRASE_PAUSE_KEEP = 0.15
_KIND_SOUNDS = (IMPACT, POP, WHOOSH, NO_SOUND)
# Settings the render reads, kept so a later re-render looks like the first one.
_RENDER_SETTINGS = ("clip_backdrop_blur", "clip_caption_style", "clip_layout", "clip_loop_ending", "clip_music_db",
                    "clip_music_synth_fallback", "clip_silence_gap_sec", "clip_sfx",
                    "clip_aspect")  # a manifest from before formats has none: the default, 9:16
# Limits the spec is held to.
MAX_CAPTION_CHARS = 40
MAX_HOOK_CHARS = 80
MAX_WATERMARK_CHARS = 40
MAX_MEMES = 10
MIN_CLIP_SEC = 3.0
MEME_SEC_RANGE = (0.5, 4.0)
LOGO_SCALE_RANGE = (0.06, 0.25)
MUSIC_DB_RANGE = (-30.0, -6.0)
# The names saas/jobs/editor.py's mirror test reads.
_MEME_SEC_RANGE, _LOGO_SCALE_RANGE, _MUSIC_DB_RANGE = MEME_SEC_RANGE, LOGO_SCALE_RANGE, MUSIC_DB_RANGE
_SPEC_SHAPE = {
    "cut": {"keep"},
    "trim": {"start_s", "end_s"},
    "captions": {"enabled", "edits", "style"},
    "hook": {"enabled", "text"},
    "logo": {"enabled", "position", "scale"},
    "memes": None,
    "sfx": {"enabled"},
    "music": {"enabled", "volume_db"},
    "broll": {"enabled"},
    "watermark_text": None,
}
_MEME_KEYS = {"id", "start_s", "duration_s", "sound"}
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")


class SpecError(ValueError):
    """An edit spec that cannot be applied, with a message safe to show the customer."""


class ManifestError(SpecError):
    """A manifest, or a file it names, that is missing or damaged."""


# ---------------------------------------------------------------- writing the bundle

def _rel(path: Path, base: Path) -> str:
    return path.relative_to(base).as_posix()


def _copy(src: object, folder: Path, name: str) -> Optional[Path]:
    if not src:
        return None
    path = Path(str(src))
    if not path.is_file():
        return None
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{name}{path.suffix.lower()}"
    if not target.exists():
        shutil.copy2(path, target)
    return target


def _word(w: Word, shift: float) -> dict:
    return {"text": w.text, "start": w.start - shift, "end": w.end - shift, "confidence": float(w.confidence)}


def _signals_doc(signals: object, lo: int, hi: float) -> Optional[dict]:
    """The per-second signals of the excerpt, so a re-render frames shots exactly as the first render did."""
    try:
        a, b = lo, min(int(signals.seconds), int(math.ceil(hi)))
        if b <= a:
            return None
        return {"duration": hi - lo,
                **{name: np.asarray(getattr(signals, name))[a:b].tolist()
                   for name in ("motion", "loudness", "brightness", "centroid", "centroid_weight")},
                "cuts": [float(c) - lo for c in signals.cuts if math.isfinite(c) and lo <= c <= hi]}
    except (AttributeError, TypeError, ValueError):
        return None


def _sentences(words: Sequence[Word], punctuated: Optional[bool] = None) -> list:
    from .moments import build_sentences

    try:
        return build_sentences(list(words), punctuated=punctuated)
    except (AttributeError, TypeError, ValueError, IndexError):
        return []


PREVIEW_HEIGHT = 720
PREVIEW_GOP = 15


def preview_proxy(excerpt: Path, assets: Path) -> Optional[Path]:
    """A light copy of the excerpt for the editor's preview (``<clip>_assets/preview.mp4``), or None when it could not
    be made: the excerpt is near-lossless at the source's size, which a phone should not download twice to scrub."""
    target = assets / "preview.mp4"
    try:
        assets.mkdir(parents=True, exist_ok=True)
        with metering.timed("render", stage="excerpt", output_seconds=0.0):
            run_ffmpeg(["-i", str(excerpt), "-map", "0:v:0", "-map", "0:a:0?",
                        "-vf", f"scale=-2:'min({PREVIEW_HEIGHT},ih)'", "-c:v", "libx264", "-preset", "veryfast",
                        "-crf", "28", "-g", str(PREVIEW_GOP), "-keyint_min", str(PREVIEW_GOP), "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(target)])
    except MediaError as exc:
        log.warning("editor: no preview copy of %s: %s", excerpt.name, exc)
        return None
    return target if target.is_file() else None


def context_bounds(words: Sequence[Word], first: float, last: float) -> tuple[float, float]:
    """Where the excerpt's words should reach so a cut of [first, last] can take in whole sentences around it: up to
    :data:`CONTEXT_SENTENCES` that start before the cut (one the cut begins inside counts, so the clip can take back
    its own opening) and as many that end after it, none reaching more than :data:`CONTEXT_MAX_SEC` from the cut."""
    sentences = _sentences(words)
    lo, hi = first, last
    before = sorted((s for s in sentences if s.start < first - 0.05), key=lambda s: s.start, reverse=True)
    for s in before[:CONTEXT_SENTENCES]:
        if s.start < first - CONTEXT_MAX_SEC:
            break
        lo = min(lo, s.start)
    after = sorted((s for s in sentences if s.end > last + 0.05), key=lambda s: s.end)
    for s in after[:CONTEXT_SENTENCES]:
        if s.end > last + CONTEXT_MAX_SEC:
            break
        hi = max(hi, s.end)
    return lo, hi


def write_bundle(clip_path: Path, *, src_path: str, info: MediaInfo, signals: object, moment: Moment,
                 edit: Optional[EditPlan], plan: ClipPlan, words: Sequence[Word], language: str, timed: bool,
                 burned_in: bool, captions: bool, track: Optional[str], sting: Optional[str], brand: str,
                 watermark: str, logo: str, options: dict, title: str, description: str,
                 hashtags: Sequence[str], score: float, custom_memes: Sequence[str] = (),
                 translations: Optional[dict] = None) -> Path:
    """Write the excerpt, assets and manifest beside ``clip_path``. Returns the manifest's path. ``translations`` are
    the clip's other languages (app.clipper.translate.translate_clip), kept so each re-renders with the edit."""
    clip_path = Path(clip_path)
    base = clip_path.parent
    stem = clip_path.stem
    assets = base / f"{stem}_assets"
    # The cut as rendered: an opening the render skipped is gone, and the end hold is not part of it.
    cut: list[Segment] = [tuple(s) for s in getattr(plan, "edit_segments", ())] or (
        list(edit.segments) if edit else [(moment.start, moment.end)])
    start = getattr(plan, "moment_start", 0.0) or moment.start
    end = getattr(plan, "moment_end", 0.0) or moment.end
    speed = plan.speed if math.isfinite(plan.speed) and plan.speed > 0 else 1.0
    view = replace(edit, segments=cut, speed=speed) if edit else EditPlan(words=[], segments=cut, speed=1.0)
    first, last = min([start] + [s for s, _ in cut]), max([end] + [e for _, e in cut])
    duration = info.duration if math.isfinite(info.duration) and info.duration > 0 else last + EXCERPT_PAD_SEC
    # Whole sentences around a speech cut, so an edit can add the one before or after it.
    reach_lo, reach_hi = context_bounds(words, first, last) if (words and edit is not None) else (first, last)
    # A whole second, so the cut stays on the frame grid and the per-second signals slice cleanly.
    lo = max(0, int(math.floor(reach_lo - EXCERPT_PAD_SEC)))
    hi = min(duration, reach_hi + EXCERPT_PAD_SEC)
    excerpt = base / f"{stem}_source.mp4"
    with metering.timed("render", stage="excerpt", output_seconds=0.0):
        run_ffmpeg(["-ss", f"{lo}", "-i", str(src_path), "-t", f"{hi - lo:.3f}", "-map", "0:v:0", "-map", "0:a:0?",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(excerpt)])
    preview = preview_proxy(excerpt, base / f"{stem}_assets")

    def inside(t: float) -> bool:
        return cut[0][0] - 1e-6 <= t <= cut[-1][1] + 1e-6

    edit_doc = None
    captions_out: list[dict] = []
    memes_out: list[dict] = []
    cutaways_out: list[dict] = []
    beats_out: list[dict] = []
    available: dict[str, dict] = {}
    if edit is not None:
        cutaway_docs = []
        for index, c in enumerate(edit.cutaways):
            if c.clip is None:
                continue
            window = assets / f"broll_{index}.mp4"
            assets.mkdir(parents=True, exist_ok=True)
            # Only the stretch the render shows (it reads `seconds + 0.2` from the offset), at most 1080p.
            with metering.timed("render", stage="excerpt", output_seconds=0.0):
                run_ffmpeg(["-ss", f"{c.clip.offset:.3f}", "-i", c.clip.path, "-t", f"{c.seconds + 0.5:.3f}", "-an",
                            "-vf", "scale='min(1920,iw)':-2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                            "-pix_fmt", "yuv420p", str(window)])
            cutaway_docs.append({"at": c.at - lo, "seconds": c.seconds, "query": c.query, "subject": c.subject,
                                 "clip": {"video_id": c.clip.video_id, "path": _rel(window, base),
                                          "duration": c.seconds + 0.5, "author": c.clip.author,
                                          "page_url": c.clip.page_url, "provider": c.clip.provider}})
            when = view.to_output(c.at)
            if when is not None and inside(c.at):
                cutaways_out.append({"stock_id": c.clip.video_id, "start_s": round(when, 3),
                                     "duration_s": round(c.seconds, 3), "query": c.query})
        meme_docs = []
        for index, m in enumerate(edit.meme_overlays):
            if m.clip is None:
                continue
            copied = _copy(m.clip.path, assets, f"meme_{re.sub(r'[^A-Za-z0-9_-]+', '_', m.clip.meme_id)}")
            if copied is None:
                continue
            sound = m.sound if m.sound in _KIND_SOUNDS else None
            if sound is None:
                sound_file = _copy(m.sound, assets, f"meme_sound_{index}")
                sound = _rel(sound_file, base) if sound_file else IMPACT
            entry = {"meme_id": m.clip.meme_id, "path": _rel(copied, base), "title": m.clip.title,
                     "provider": m.clip.provider}
            meme_docs.append({"at": m.at - lo, "seconds": m.seconds, "mood": m.mood, "sound": sound, "clip": entry})
            available.setdefault(m.clip.meme_id, {"id": m.clip.meme_id, "path": entry["path"], "title": m.clip.title,
                                                  "provider": m.clip.provider, "mood": m.mood, "sound": sound})
            when = view.to_output(m.at)
            if when is not None:
                memes_out.append({"id": m.clip.meme_id, "start_s": round(when, 3), "duration_s": m.seconds,
                                  "sound": sound != NO_SOUND})
        for b in edit.beats:
            when = view.to_output(b.at)
            if when is not None and inside(b.at):
                beats_out.append({"start_s": round(when, 3), "style": b.style, "text": b.text})
        edit_doc = {
            "segments": [[s - lo, e - lo] for s, e in cut],
            "speed": edit.speed,
            "words": [_word(w, lo) for w in edit.words],
            "opening_words": [_word(w, lo) for w in edit.opening_words],
            "beats": [{"at": b.at - lo, "text": b.text, "style": b.style, "label": b.label} for b in edit.beats],
            "reactions": [{"at": r.at - lo, "mood": r.mood} for r in edit.reactions],
            "payoff_at": None if edit.payoff_at is None else edit.payoff_at - lo,
            "tail_room": edit.tail_room,
            "cutaways": cutaway_docs,
            "memes": meme_docs,
        }
    kept_words = [w for w in words if lo <= w.start and w.end <= hi]
    from .moments import is_punctuated

    # The excerpt's sentences, judged on the whole transcript's punctuation as the moment was: what a transcript edit
    # selects, and for phrase-timed speech the only units it may cut at.
    sentences = [[s.first_word, s.last_word] for s in _sentences(kept_words, is_punctuated(words) if words else None)]
    if timed and captions:
        # Caption i indexes the edit's words when there is an edit, else the manifest's own words.
        pool = edit.words if edit is not None else kept_words
        for i, w in enumerate(pool):
            begin, finish = view.to_output(w.start), view.to_output(w.end)
            if begin is not None and inside(w.start) and (edit is not None or start <= w.start < end):
                captions_out.append({"i": i, "text": w.text, "start_s": round(begin, 3),
                                     "end_s": round(finish if finish is not None else begin, 3)})
    for cand in custom_candidates(custom_memes):
        copied = _copy(cand.link, assets, f"custom_{cand.meme_id}")
        if copied is not None and cand.meme_id not in available:
            available[cand.meme_id] = {"id": cand.meme_id, "path": _rel(copied, base), "title": cand.title,
                                       "provider": CUSTOM, "mood": "", "sound": None}
    music_file = _copy(track, assets, "music") if track and plan.music else None
    sting_file = _copy(sting, assets, "ending_sting") if sting and plan.tail else None
    logo_file = _copy(logo, assets, "logo") if logo else None
    manifest = {
        "version": MANIFEST_VERSION,
        "clip": clip_path.name,
        "excerpt": excerpt.name,
        # What the editor's page previews from: the excerpt at most 720 high, a keyframe every half second (a cut is a
        # seek, and a seek lands on a keyframe), light enough for a phone. None: the page uses the excerpt itself.
        "preview": _rel(preview, base) if preview else None,
        "excerpt_offset_s": lo,
        "duration_s": round(plan.duration, 3),
        "moment": {"start": start - lo, "end": end - lo, "title": moment.title, "hook": moment.hook,
                   "reveal": moment.reveal, "kind": moment.kind, "description": moment.description,
                   "tags": list(moment.tags), "score": moment.score, "sound": moment.sound if sting_file else ""},
        "words": [_word(w, lo) for w in kept_words],
        "sentences": sentences,
        # The pause a transcript cut keeps between words (settings.clip_edit_gap_sec when the clip was made).
        "edit_gap_s": float(settings.clip_edit_gap_sec),
        "caption_words": "edit" if edit is not None else "words",
        "signals": _signals_doc(signals, lo, hi),
        "language": language,
        "timed": timed,
        "burned_in": burned_in,
        "layout": settings.clip_layout,
        "render_settings": {name: getattr(settings, name) for name in _RENDER_SETTINGS},
        "options": dict(options),
        "brand": brand,
        "watermark_text": watermark,
        "logo": _rel(logo_file, base) if logo_file else None,
        "music": {"track": _rel(music_file, base) if music_file else None, "volume_db": settings.clip_music_db},
        "ending_sting": _rel(sting_file, base) if sting_file else None,
        "title": title,
        "description": description,
        "hashtags": list(hashtags),
        "score": score,
        "edit": edit_doc,
        # The clip-timeline view an editor shows; every time is in seconds from the clip's first frame.
        "captions": captions_out,
        "memes": memes_out,
        "cutaways": cutaways_out,
        "beats": beats_out,
        "memes_available": list(available.values()),
        # Excerpt seconds, like the edit's own times.
        "translations": {code: {**t, "lines": [[s - lo, e - lo, text] for s, e, text in t["lines"]],
                                "beats": [[at - lo, text, label] for at, text, label in t["beats"]]}
                         for code, t in (translations or {}).items()},
    }
    path = base / f"{stem}_manifest.json"
    partial = path.with_suffix(".json.tmp")
    partial.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    partial.replace(path)
    return path


# ---------------------------------------------------------------- the spec

def _fail(message: str) -> None:
    raise SpecError(message)


def _keys(obj: object, allowed: set[str], where: str) -> dict:
    if not isinstance(obj, dict):
        _fail(f"{where} must be an object")
    unknown = sorted(str(k) for k in set(obj) - allowed)
    if unknown:
        _fail(f"unknown field{'s' if len(unknown) > 1 else ''} in {where}: {', '.join(unknown)[:200]}")
    return obj


def _bool(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        _fail(f"{where} must be true or false")
    return value


def _number(value: object, where: str, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        _fail(f"{where} must be a number")
    return min(hi, max(lo, float(value)))


def _text(value: object, where: str, limit: int, *, allow_empty: bool = False) -> str:
    from app.transformers.ffmpeg_transformer import is_renderable

    if not isinstance(value, str):
        _fail(f"{where} must be text")
    clean = " ".join(_CONTROL.sub(" ", value).split())
    if len(clean) > limit:
        _fail(f"{where} is longer than {limit} characters")
    if not clean and not allow_empty:
        _fail(f"{where} cannot be empty")
    if clean and not is_renderable(clean):
        _fail(f"{where} uses letters the caption font cannot draw")
    return clean


def _index(value: object, where: str, size: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < size:
        _fail(f"{where} is not a word of this clip")
    return value


def manifest_sentences(manifest: dict) -> list[tuple[int, int]]:
    """The excerpt's sentences as (first word, last word): the manifest's own, or worked out for an older one."""
    words = manifest.get("words") or []
    stored = manifest.get("sentences")
    if isinstance(stored, list) and stored:
        return [(int(a), int(b)) for a, b in stored]
    return [(s.first_word, s.last_word) for s in _sentences(_words(words))]


def _cut_ranges(part: dict, manifest: dict) -> list[list[int]]:
    """`cut.keep`: ascending, non-overlapping [first, last] word ranges (touching ones merged). Phrase-timed speech
    (no word timing) is cut only at whole sentences, because inside a phrase the word times are estimates."""
    words = manifest.get("words") or []
    if manifest.get("edit") is None or not words:
        _fail("this clip has no transcript to cut by")
    keep = part.get("keep")
    if not isinstance(keep, list) or not keep:
        _fail("cut.keep must list the words the clip keeps")
    if len(keep) > MAX_CUT_RANGES:
        _fail(f"cut.keep has more than {MAX_CUT_RANGES} ranges")
    ranges: list[list[int]] = []
    for n, item in enumerate(keep):
        if not isinstance(item, list) or len(item) != 2:
            _fail(f"cut.keep[{n}] must be [first word, last word]")
        a, b = (_index(v, f"cut.keep[{n}]", len(words)) for v in item)
        if b < a:
            _fail(f"cut.keep[{n}] ends before it starts")
        if ranges and a <= ranges[-1][1]:
            _fail("cut.keep must be in order without overlaps")
        if ranges and a == ranges[-1][1] + 1:
            ranges[-1][1] = b
        else:
            ranges.append([a, b])
    if not manifest.get("timed"):
        firsts = {a for a, _ in manifest_sentences(manifest)}
        lasts = {b for _, b in manifest_sentences(manifest)}
        if any(a not in firsts or b not in lasts for a, b in ranges):
            _fail("this clip's speech is timed by the phrase, so it can only be cut at whole sentences")
    return ranges


def _word_key(w: Word) -> tuple[float, float]:
    return round(w.start, 3), round(w.end, 3)


def _in_cut(words: Sequence[Word], segments: Sequence[Segment]) -> list[int]:
    """The words a cut plays: each one whose middle lies inside it."""
    out = []
    for i, w in enumerate(words):
        mid = (w.start + w.end) / 2
        if any(a - 1e-3 <= mid <= b + 1e-3 for a, b in segments):
            out.append(i)
    return out


def _speed(manifest: dict) -> float:
    edit = manifest.get("edit") or {}
    speed = float(edit.get("speed") or 1.0)
    return speed if math.isfinite(speed) and speed > 0 else 1.0


def _original_segments(manifest: dict) -> list[Segment]:
    edit = manifest.get("edit")
    if edit:
        return [(float(a), float(b)) for a, b in edit["segments"]]
    m = manifest.get("moment") or {}
    return [(float(m.get("start", 0.0)), float(m.get("end", manifest.get("duration_s") or 0.0)))]


def original_keep(manifest: dict) -> list[list[int]]:
    """The words the clip plays as first made, as `cut.keep` ranges: a cut equal to it is no cut at all."""
    played = _in_cut(_words(manifest.get("words") or []), _original_segments(manifest))
    out: list[list[int]] = []
    for n in played:
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return out


def timed_cut(manifest: dict, keep: Sequence[Sequence[int]]) -> list[Segment]:
    """The cut of word-timed speech that keeps ``keep``, exactly as the pipeline cuts it (every word boundary on the
    30 fps grid, the pause before a removed word always cut). The editor page computes the same in the browser."""
    words = _words(manifest.get("words") or [])
    kept = [i for a, b in keep for i in range(a, b + 1)]
    gap = float(manifest.get("edit_gap_s") or settings.clip_edit_gap_sec)
    return edit_segments(words, kept, gap, start=0.0, end=_excerpt_seconds(manifest, words))


def _excerpt_seconds(manifest: dict, words: Sequence[Word]) -> float:
    signals = manifest.get("signals") or {}
    span = float(signals.get("duration") or 0.0)
    last = max([w.end for w in words] + [e for _, e in _original_segments(manifest)] + [0.0])
    return max(span, last + TAIL_SEC)


def _phrase_cut(manifest: dict, keep: Sequence[Sequence[int]], silences: Sequence[Segment]) -> list[Segment]:
    """The cut of phrase-timed speech: each kept run of whole sentences, its edges moved into a nearby pause and its
    own long pauses removed, as the clean-vlog edit cuts (timeline.audio_keep_segments)."""
    from .timeline import audio_keep_segments

    words = _words(manifest.get("words") or [])
    out: list[Segment] = []
    for a, b in keep:
        start, end = max(0.0, words[a].start - LEAD_IN_SEC), words[b].end + TAIL_SEC
        # The edge moves to the pause it sits in, or one just before the first word (after the last one): a pause is
        # where the phrase's real edge is, whatever the estimated word time says.
        for s0, s1 in silences:
            if s0 - 1e-6 <= start <= s1 + _PHRASE_SNAP_SEC:
                start = max(s0, s1 - _PHRASE_PAUSE_KEEP)
        for s0, s1 in reversed(silences):
            if s0 - _PHRASE_SNAP_SEC <= end <= s1 + 1e-6:
                end = min(s1, s0 + _PHRASE_PAUSE_KEEP)
        inside = [(s0, s1) for s0, s1 in silences if s1 > start and s0 < end]
        out.extend(audio_keep_segments(start, end, inside))
    return out


def cut_timeline(manifest: dict, segments: Sequence[Segment], keep: Sequence[Sequence[int]]) -> tuple[float, bool]:
    """(seconds the clip plays on the cut's timeline, whether its ending changed). The timeline is the cut at the
    clip's speed plus what the clip shows after its last word: the first render's held ending and sting while the
    cut still ends on the same word, else only the run-on the render adds."""
    speed = _speed(manifest)
    words = _words(manifest.get("words") or [])
    original = _original_segments(manifest)
    before = _in_cut(words, original)
    kept_last = keep[-1][1] if keep else None
    same_end = bool(before) and kept_last == before[-1]
    extra = max(0.0, float(manifest.get("duration_s") or 0.0) - total_duration(original) / speed) if same_end \
        else END_HOLD_SEC
    return total_duration(segments) / speed + extra, not same_end


def validate_spec(spec: object, manifest: dict, available_ids: Sequence[str], *,
                  segments: Optional[Sequence[Segment]] = None) -> dict:
    """The spec, checked and clamped. Raises SpecError on anything it cannot apply.

    With a ``cut``, times are clamped to the timeline that cut makes (``segments``, worked out here for word-timed
    speech; a phrase-timed cut's pauses are only known once the excerpt is read, so its span is the bound)."""
    spec = _keys(spec if spec is not None else {}, set(_SPEC_SHAPE), "the edit")
    duration = float(manifest.get("duration_s") or 0.0)
    out: dict = {}
    if "cut" in spec and _cut_ranges(_keys(spec["cut"], _SPEC_SHAPE["cut"], "cut"), manifest) == original_keep(manifest):
        spec = {k: v for k, v in spec.items() if k != "cut"}  # the clip's own cut: nothing to recut
    if "cut" in spec:
        part = _keys(spec["cut"], _SPEC_SHAPE["cut"], "cut")
        keep = _cut_ranges(part, manifest)
        out["cut"] = {"keep": keep}
        if segments is None:
            words = _words(manifest.get("words") or [])
            segments = timed_cut(manifest, keep) if manifest.get("timed") else [
                (on_grid(max(0.0, words[a].start - LEAD_IN_SEC)), on_grid(words[b].end + TAIL_SEC)) for a, b in keep]
        if not segments:
            _fail("the edit leaves nothing of the clip")
        duration, _ = cut_timeline(manifest, segments, keep)
    for key, value in spec.items():
        if key == "cut":
            continue
        allowed = _SPEC_SHAPE[key]
        if key == "memes":
            if not isinstance(value, list):
                _fail("memes must be a list")
            if len(value) > MAX_MEMES:
                _fail(f"at most {MAX_MEMES} memes")
            if value and manifest.get("edit") is None:
                _fail("memes can only go on a clip cut from speech")
            memes = []
            for n, item in enumerate(value):
                item = _keys(item, _MEME_KEYS, f"memes[{n}]")
                if not isinstance(item.get("id"), str) or item["id"] not in available_ids:
                    _fail(f"memes[{n}].id must be one of the clip's memes or your own")
                memes.append({"id": item["id"],
                              "start_s": _number(item.get("start_s", 0.0), f"memes[{n}].start_s", 0.0,
                                                 max(0.0, duration - MEME_SEC_RANGE[0])),
                              "duration_s": _number(item.get("duration_s", 1.5), f"memes[{n}].duration_s",
                                                    *MEME_SEC_RANGE),
                              "sound": _bool(item.get("sound", True), f"memes[{n}].sound")})
            # Memes share one corner, so an earlier one ends where the next begins.
            memes.sort(key=lambda m: m["start_s"])
            for earlier, later in zip(memes, memes[1:]):
                room = later["start_s"] - earlier["start_s"]
                if room < MEME_SEC_RANGE[0]:
                    _fail("two memes start less than half a second apart")
                earlier["duration_s"] = min(earlier["duration_s"], room)
            out["memes"] = [{**m, "start_s": round(m["start_s"], 3), "duration_s": round(m["duration_s"], 3)}
                            for m in memes]
            continue
        if key == "watermark_text":
            out["watermark_text"] = None if value is None else _text(value, "watermark_text", MAX_WATERMARK_CHARS,
                                                                      allow_empty=True)
            continue
        part = _keys(value, allowed, key)
        checked: dict = {}
        if "enabled" in part:
            checked["enabled"] = _bool(part["enabled"], f"{key}.enabled")
        if key == "trim":
            start = _number(part.get("start_s", 0.0), "trim.start_s", 0.0, duration)
            end = _number(part.get("end_s", duration), "trim.end_s", 0.0, duration)
            if end - start < MIN_CLIP_SEC:
                _fail(f"a trimmed clip must keep at least {MIN_CLIP_SEC:g} seconds")
            checked = {"start_s": round(start, 3), "end_s": round(end, 3)}
        elif key == "captions" and "edits" in part:
            if not isinstance(part["edits"], list):
                _fail("captions.edits must be a list")
            known = {c["i"] for c in manifest.get("captions") or []}
            words = len(manifest.get("words") or [])
            edits, word_edits = {}, {}
            # A fix names its word by caption number (`i`, the manifest's captions) or by transcript number (`w`, the
            # manifest's words: what a transcript edit shows, including words the first cut left out).
            for n, item in enumerate(part["edits"]):
                item = _keys(item, {"i", "w", "text"}, f"captions.edits[{n}]")
                text = _text(item.get("text"), f"captions.edits[{n}].text", MAX_CAPTION_CHARS)
                if "w" in item and "i" not in item:
                    word_edits[_index(item["w"], f"captions.edits[{n}].w", words)] = text
                    continue
                index = item.get("i")
                if isinstance(index, bool) or not isinstance(index, int) or index not in known or "w" in item:
                    _fail(f"captions.edits[{n}].i is not a caption word of this clip")
                edits[index] = text
            checked["edits"] = edits
            if word_edits:
                checked["word_edits"] = word_edits
        if key == "captions" and "style" in part:
            from .caption_styles import NAMES

            if part["style"] not in NAMES:
                _fail(f"captions.style must be one of {', '.join(NAMES)}")
            checked["style"] = part["style"]
        if key == "hook" and "text" in part:
            checked["text"] = _text(part["text"], "hook.text", MAX_HOOK_CHARS, allow_empty=True)
        elif key == "logo":
            if "position" in part:
                if part["position"] not in LOGO_POSITIONS[1:]:
                    _fail(f"logo.position must be one of {', '.join(LOGO_POSITIONS[1:])}")
                checked["position"] = part["position"]
            if "scale" in part:
                checked["scale"] = round(_number(part["scale"], "logo.scale", *LOGO_SCALE_RANGE), 3)
        elif key == "music" and "volume_db" in part:
            checked["volume_db"] = round(_number(part["volume_db"], "music.volume_db", *MUSIC_DB_RANGE), 2)
        out[key] = checked
    return out


# ---------------------------------------------------------------- rebuilding and re-rendering

def _asset(base: Path, rel: object) -> str:
    """A path the manifest names, which must stay inside the clip's own folder."""
    path = (base / str(rel)).resolve()
    if not path.is_relative_to(base.resolve()) or not path.is_file():
        raise ManifestError(f"the clip's file {str(rel)[:80]} is missing")
    return str(path)


def _words(items: Sequence[dict]) -> list[Word]:
    return [Word(str(w["text"]), float(w["start"]), float(w["end"]), float(w.get("confidence", 1.0))) for w in items]


def load_signals(doc: Optional[dict]) -> Optional[Signals]:
    if not doc:
        return None
    return Signals(duration=float(doc["duration"]),
                   **{name: np.asarray(doc[name], dtype=np.float64)
                      for name in ("motion", "loudness", "brightness", "centroid", "centroid_weight")},
                   cuts=[float(c) for c in doc.get("cuts") or []])


def load_edit(doc: Optional[dict], base: Path) -> Optional[EditPlan]:
    if doc is None:
        return None
    plan = EditPlan(words=_words(doc.get("words") or []), segments=[(float(a), float(b)) for a, b in doc["segments"]],
                    speed=float(doc.get("speed") or 1.0), opening_words=_words(doc.get("opening_words") or []))
    plan.beats = [Beat(float(b["at"]), str(b.get("text") or ""), str(b["style"]), str(b.get("label") or ""))
                  for b in doc.get("beats") or []]
    plan.reactions = [Reaction(float(r["at"]), str(r["mood"])) for r in doc.get("reactions") or []]
    plan.payoff_at = doc.get("payoff_at")
    plan.tail_room = float(doc.get("tail_room") or 0.0)
    plan.cutaways = []
    for c in doc.get("cutaways") or []:
        clip = c["clip"]
        plan.cutaways.append(Cutaway(float(c["at"]), float(c["seconds"]), str(c.get("query") or ""),
                                     StockClip(clip["video_id"], _asset(base, clip["path"]), float(clip["duration"]),
                                               clip.get("author", ""), clip.get("page_url", ""), 0.0,
                                               clip.get("provider", "")),
                                     subject=str(c.get("subject") or "")))
    plan.meme_overlays = []
    for m in doc.get("memes") or []:
        clip = m["clip"]
        sound = m.get("sound") or IMPACT
        plan.meme_overlays.append(MemeOverlay(float(m["at"]), float(m["seconds"]),
                                              MemeClip(clip["meme_id"], _asset(base, clip["path"]),
                                                       clip.get("title", ""), clip.get("provider", "")),
                                              mood=str(m.get("mood") or ""),
                                              sound=sound if sound in _KIND_SOUNDS else _asset(base, sound)))
    return plan


def _keep_between(edit: EditPlan, a: float, b: float) -> None:
    """Drop what falls outside [a, b]: the timeline would snap it to the first frame instead."""
    def ok(t: Optional[float]) -> bool:
        return t is not None and a - 1e-6 <= t <= b + 1e-6

    edit.words = [w for w in edit.words if ok(w.start)]
    edit.opening_words = [w for w in edit.opening_words if ok(w.start)]
    edit.beats = [x for x in edit.beats if ok(x.at)]
    edit.reactions = [x for x in edit.reactions if ok(x.at)]
    edit.cutaways = [x for x in edit.cutaways if ok(x.at)]
    edit.meme_overlays = [x for x in edit.meme_overlays if ok(x.at)]
    if edit.payoff_at is not None and not ok(edit.payoff_at):
        edit.payoff_at = None


def _trim_edit(edit: EditPlan, start_out: float, end_out: float) -> bool:
    """Cut the edit to [start_out, end_out] of its own timeline. True when the end was cut."""
    speed = edit._effective_speed
    a = source_time(edit.segments, start_out * speed)
    b = source_time(edit.segments, end_out * speed) if end_out < edit.duration - 1e-3 else edit.segments[-1][1]
    kept = []
    for s, e in edit.segments:
        s2, e2 = max(s, a), min(e, b)
        if e2 - s2 > 0.05:
            kept.append((on_grid(s2), on_grid(e2)))
    if not kept:
        raise SpecError("the trim leaves nothing of the clip")
    full_end = end_out >= edit.duration - 1e-3
    edit.segments = kept
    # The tail after the last word belongs to the original ending; a trimmed one has none.
    _keep_between(edit, kept[0][0], kept[-1][1] + (edit.tail_room if full_end else 0.0))
    return not full_end


def _covered(segments: Sequence[Segment], t: Optional[float], after: float = _ANCHOR_AFTER) -> bool:
    return t is not None and any(a - _ANCHOR_BEFORE <= t <= b + after for a, b in segments)


def _cut_segments(manifest: dict, keep: Sequence[Sequence[int]], excerpt: str) -> list[Segment]:
    """The segments a ``cut`` plays: word-timed speech cut word by word, phrase-timed speech at its pauses."""
    if manifest.get("timed"):
        return timed_cut(manifest, keep)
    words = _words(manifest.get("words") or [])
    lo, hi = max(0.0, words[keep[0][0]].start - 2.0), words[keep[-1][1]].end + 2.0
    return _phrase_cut(manifest, keep, detect_silences(excerpt, lo, hi))


def _apply_fixes(manifest: dict, edit: Optional[EditPlan], words: list[Word], edits: dict, word_edits: dict) -> None:
    """Spelling fixes, by caption number or transcript number, onto both the edit's words and the transcript's, so a
    fix stays with its word whatever the cut. Timing never changes."""
    on_edit = manifest.get("caption_words") == "edit" and edit is not None
    by_key = {_word_key(w): n for n, w in enumerate(words)}
    for index, text in edits.items():
        if not on_edit:
            words[index] = replace(words[index], text=text)
            continue
        word = edit.words[index]
        edit.words[index] = replace(word, text=text)
        found = by_key.get(_word_key(word))
        if found is not None:
            words[found] = replace(words[found], text=text)
    for n, text in word_edits.items():
        key = _word_key(words[n])
        words[n] = replace(words[n], text=text)
        if edit is not None:
            edit.words = [replace(w, text=text) if _word_key(w) == key else w for w in edit.words]


def _recut(edit: EditPlan, words: Sequence[Word], keep: Sequence[Sequence[int]], segments: Sequence[Segment], *,
           timed: bool) -> bool:
    """Make ``segments`` the edit's cut, keeping only the words, beats, cutaways, reactions and memes it still plays.
    True when the clip no longer ends on its first ending (the sting and the frame held under it belonged to that)."""
    kept = [i for a, b in keep for i in range(a, b + 1)]
    before = _in_cut(words, edit.segments)
    end_changed = not before or kept[-1] != before[-1]
    edit.segments = list(segments)
    edit.words = [words[i] for i in kept] if timed else []
    edit.opening_words = [] if timed else [words[i] for i in kept]
    edit.beats = [b for b in edit.beats if _covered(segments, b.at)]
    edit.cutaways = [c for c in edit.cutaways if _covered(segments, c.at)]
    edit.reactions = [r for r in edit.reactions if _covered(segments, r.at, _REACTION_AFTER)]
    edit.meme_overlays = [m for m in edit.meme_overlays if _covered(segments, m.at, _REACTION_AFTER)]
    if not _covered(segments, edit.payoff_at):
        edit.payoff_at = words[keep[-1][0]].start if timed else None
    if end_changed:
        edit.tail_room = 0.0
    return end_changed


def rerender_clip(manifest_path: str | Path, spec: Optional[dict], out_path: str | Path, *,
                  custom_memes: Sequence[str] = (), logo_path: Optional[str] = None,
                  sfx_pack_dir: Optional[Path] = None, music_dir: Optional[Path] = None,
                  cache_dir: Optional[Path] = None,
                  on_stage: Optional[Callable[[str, float], None]] = None, aspect: Optional[str] = None,
                  caption_language: Optional[str] = None) -> dict:
    """Render a clip again from its manifest and excerpt with ``spec`` applied. Returns the clip dict.

    Spec times are on the timeline of the spec's cut (the ORIGINAL clip's, the manifest's, when the spec has no
    ``cut``), whatever the trim. ``aspect`` renders the edit on another canvas (app.clipper.canvas: "9:16", "1:1",
    "4:5", "16:9"); by default the clip's own. ``caption_language`` renders the clip's version in that language (the
    manifest's ``translations``): the same edit, with its translated lines kept on the speech they carry, and its own
    hook (a hook the spec turns off is off; hook text typed in the editor is the original's) and graphics. Raises
    :class:`app.clipper.standalone.ClipError` with code ``invalid_manifest``, ``invalid_spec`` or ``render_failed``.
    """
    from . import canvas as canvases
    from . import standalone

    manifest_path = Path(manifest_path)
    base = manifest_path.parent
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise standalone.ClipError("invalid_manifest", f"the clip's manifest could not be read: {exc}") from None
    if not isinstance(manifest, dict) or manifest.get("version") != MANIFEST_VERSION:
        raise standalone.ClipError("invalid_manifest", "the clip's manifest is from another version")
    if aspect is not None and canvases.normalise(aspect) is None:
        raise standalone.ClipError("invalid_spec", f"the format {str(aspect)[:20]} is not one of "
                                                   f"{', '.join(canvases.ASPECTS)}")
    translation = None
    if caption_language is not None:
        translation = (manifest.get("translations") or {}).get(caption_language)
        if not isinstance(translation, dict):
            raise standalone.ClipError("invalid_spec", f"this clip has no {str(caption_language)[:20]} version")
    available = {m["id"]: m for m in manifest.get("memes_available") or []}
    customs = custom_candidates(custom_memes)
    for cand in customs:
        # The caller's own files, named by them rather than by the manifest.
        available.setdefault(cand.meme_id, {"id": cand.meme_id, "file": str(Path(cand.link).resolve()),
                                            "title": cand.title, "provider": CUSTOM, "mood": "", "sound": None})
    segments = None
    try:
        excerpt = _asset(base, manifest["excerpt"])
        edit = load_edit(manifest.get("edit"), base)
        asked = spec if isinstance(spec, dict) else {}
        if isinstance(asked.get("cut"), dict) and edit is not None and manifest.get("words"):
            keep = _cut_ranges(_keys(asked["cut"], _SPEC_SHAPE["cut"], "cut"), manifest)
            if keep != original_keep(manifest):
                segments = _cut_segments(manifest, keep, excerpt)
        spec = validate_spec(spec, manifest, list(available), segments=segments)
    except ManifestError as exc:
        raise standalone.ClipError("invalid_manifest", str(exc)) from None
    except SpecError as exc:
        raise standalone.ClipError("invalid_spec", str(exc)) from None
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        raise standalone.ClipError("invalid_manifest", f"the clip's manifest is damaged: {exc}") from None

    def report(stage: str, progress: float) -> None:
        if on_stage is not None:
            on_stage(stage, progress)

    m = manifest["moment"]
    moment = Moment(float(m["start"]), float(m["end"]), title=m.get("title", ""), hook=m.get("hook", ""),
                    kind=m.get("kind", "speech"), description=m.get("description", ""), tags=tuple(m.get("tags") or ()),
                    score=float(m.get("score") or 0.0), reveal=m.get("reveal") or "", sound=m.get("sound") or "")
    source_words = _words(manifest.get("words") or [])
    original = list(edit.segments) if edit else [(moment.start, moment.end)]
    speed = edit._effective_speed if edit else 1.0
    options = dict(manifest.get("options") or {})
    timed = bool(manifest.get("timed"))
    captions_on = bool(options.get("captions", True))
    summary = True
    try:
        # Fixes first: a caption number names a word of the first edit, before a cut renumbers them.
        fixes = spec.get("captions", {})
        _apply_fixes(manifest, edit, source_words, fixes.get("edits") or {}, fixes.get("word_edits") or {})
        if "cut" in spec and edit is not None:
            first_out = total_duration(original) / speed
            end_changed = _recut(edit, source_words, spec["cut"]["keep"], segments, timed=timed)
            cut_out = total_duration(edit.segments) / speed
            limit = max(first_out, min(MAX_CUT_SEC, float(options.get("max_clip_seconds") or 60)))
            if cut_out < MIN_CLIP_SEC:
                raise SpecError(f"an edited clip must keep at least {MIN_CLIP_SEC:g} seconds")
            if cut_out + (0.0 if end_changed else edit.tail_room) > limit + CUT_TOLERANCE_SEC:
                raise SpecError(f"the edit runs {cut_out:.0f} seconds; this clip can run at most {limit:.0f}")
            moment = replace(moment, start=edit.segments[0][0], end=edit.segments[-1][1],
                             sound="" if end_changed else moment.sound)
            # Every other spec time is on the cut's own timeline.
            original = list(edit.segments)
        # Memes before the trim: their times are on the cut's whole timeline, before a trim moves it.
        if "memes" in spec:
            overlays = []
            for item in spec["memes"]:
                meme = available[item["id"]]
                path = meme["file"] if "file" in meme else _asset(base, meme["path"])
                if meme.get("provider") == CUSTOM and not _playable(Path(path), item["duration_s"]):
                    raise SpecError(f"the meme {meme.get('title') or item['id']} will not play")
                if not item["sound"]:
                    sound = NO_SOUND
                elif meme.get("sound") in _KIND_SOUNDS:
                    sound = meme["sound"]
                elif meme.get("sound"):
                    sound = _asset(base, meme["sound"])
                else:
                    sound = _custom_sound(path)
                at = source_time(original, item["start_s"] * speed)
                overlays.append(MemeOverlay(at, item["duration_s"],
                                            MemeClip(item["id"], path, meme.get("title", ""), meme.get("provider", "")),
                                            mood=meme.get("mood", ""), sound=sound))
            edit.meme_overlays = overlays
        if "enabled" in spec.get("captions", {}):
            captions_on = spec["captions"]["enabled"]
            summary = captions_on
        if "hook" in spec:
            if spec["hook"].get("enabled") is False:
                moment.hook = ""
            elif "text" in spec["hook"]:
                moment.hook = spec["hook"]["text"]
        if spec.get("broll", {}).get("enabled") is False and edit is not None:
            edit.cutaways = []
        if "trim" in spec:
            start, end = spec["trim"]["start_s"], spec["trim"]["end_s"]
            if edit is not None:
                end_cut = _trim_edit(edit, start, end)
            else:
                full = sum(e - s for s, e in original)
                end_cut = end < full - 1e-3
                moment = replace(moment, start=on_grid(source_time(original, start)),
                                 end=on_grid(source_time(original, end)) if end_cut else moment.end)
            if end_cut:
                # The ending sting (and the frame held under it) belongs to the original last line.
                moment = replace(moment, sound="")
        logo = _asset(base, manifest["logo"]) if manifest.get("logo") else ""
        track = _asset(base, manifest["music"]["track"]) if (manifest.get("music") or {}).get("track") else None
        sting = _asset(base, manifest["ending_sting"]) if manifest.get("ending_sting") else None
    except ManifestError as exc:
        raise standalone.ClipError("invalid_manifest", str(exc)) from None
    except SpecError as exc:
        raise standalone.ClipError("invalid_spec", str(exc)) from None
    phrases: list = []
    if translation is not None:
        from .translate import translated_beats

        try:
            moment = replace(moment, hook=str(translation["hook"]) if moment.hook else "",
                             title=str(translation["title"]), reveal=str(translation["reveal"]),
                             description=str(translation["description"]))
            phrases = [(float(s), float(e), str(text)) for s, e, text in translation["lines"]]
            if edit is not None:
                edit.beats = translated_beats(edit.beats, [(float(at), str(t), str(lb))
                                                           for at, t, lb in translation["beats"]])
        except (KeyError, TypeError, ValueError) as exc:
            raise standalone.ClipError("invalid_manifest", f"the clip's translation is damaged: {exc}") from None
    # logo_path is the customer's current logo: it replaces the clip's own logo file, and is what a spec that
    # turns a logo on uses for a clip made without one. It never adds a logo nobody asked for.
    logo_spec = spec.get("logo", {})
    asked = bool(logo_spec.get("enabled") or "position" in logo_spec or "scale" in logo_spec)
    if logo_spec.get("enabled") is False:
        logo = ""
    else:
        if logo_path and (logo or asked):
            if not standalone.logo_ok(str(logo_path)):
                raise standalone.ClipError("invalid_spec", "the logo file is not a readable image")
            logo = str(logo_path)
        if asked and not logo:
            raise standalone.ClipError("invalid_spec", "this clip has no logo to show")
    watermark = manifest.get("watermark_text") or ""
    if "watermark_text" in spec:
        watermark = spec["watermark_text"] or ""
    music_spec = spec.get("music", {})
    music_on = music_spec.get("enabled", track is not None)
    sfx_on = spec.get("sfx", {}).get("enabled", bool((manifest.get("render_settings") or {}).get("clip_sfx", True)))
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.ExitStack() as scratch:
        # Without a cache folder the scratch work (a synthesised music bed) goes in a temporary one, never
        # beside the clip, where it would outlive the edit.
        cache = (Path(cache_dir).expanduser().resolve() if cache_dir
                 else Path(scratch.enter_context(tempfile.TemporaryDirectory(prefix="rerender_"))))
        return _render(manifest, manifest_path, excerpt, edit, moment, source_words, out_path, cache,
                       caption_style=spec.get("captions", {}).get("style"),
                       timed=timed, captions_on=captions_on, summary=summary, logo=logo, logo_spec=logo_spec,
                       watermark=watermark, music_spec=music_spec, music_on=music_on, track=track, sfx_on=sfx_on,
                       sting=sting, sfx_pack_dir=sfx_pack_dir, music_dir=music_dir, report=report,
                       aspect=canvases.normalise(aspect) if aspect is not None else None,
                       phrases=phrases, translation=translation, caption_language=caption_language or "")


def _render(manifest: dict, manifest_path: Path, excerpt: str, edit: Optional[EditPlan], moment: Moment,
            source_words: list[Word], out_path: Path, cache: Path, *, caption_style: Optional[str] = None,
            timed: bool, captions_on: bool, summary: bool,
            logo: str, logo_spec: dict, watermark: str, music_spec: dict, music_on: bool, track: Optional[str],
            sfx_on: bool, sting: Optional[str], sfx_pack_dir: Optional[Path], music_dir: Optional[Path],
            report: Callable[[str, float], None], aspect: Optional[str] = None, phrases: Sequence = (),
            translation: Optional[dict] = None, caption_language: str = "") -> dict:
    from . import standalone
    from .render import render_moment
    from .signals import analyse

    values = {name: value for name, value in (manifest.get("render_settings") or {}).items() if name in _RENDER_SETTINGS}
    values.update({
        "content_dir": str(cache),
        "clip_sfx": bool(sfx_on),
        "clip_music": bool(music_on),
        "clip_sfx_pack_dir": str(standalone.resolve_sfx_pack(sfx_pack_dir, cache)),
        "clip_music_dir": str(Path(music_dir).expanduser() if music_dir else cache / "music"),
        "brand_name": "",
    })
    if "volume_db" in music_spec:
        values["clip_music_db"] = music_spec["volume_db"]
    if caption_style:
        values["clip_caption_style"] = caption_style
    if aspect:
        values["clip_aspect"] = aspect  # another frame of the same edit (a manifest from before formats is 9:16)
    with standalone._lock, standalone._overrides(values), standalone._meter() as meter:
        if music_on and track is None:
            from . import music as music_mod
            picked = music_mod.pick(Path(manifest["clip"]).stem)
            track = str(picked) if picked else None
        report("rendering", 0.1)
        info = probe(excerpt)
        signals = load_signals(manifest.get("signals")) or analyse(excerpt, info)
        try:
            plan = render_moment(excerpt, info, signals, moment, source_words if timed else [], str(out_path),
                                 edit=edit, creator="", music=track if music_on else None,
                                 captions=timed and captions_on, source_captioned=bool(manifest.get("burned_in")),
                                 brand=manifest.get("brand") or "", sting=sting if moment.sound else None,
                                 language=manifest.get("language") or "", watermark=watermark, logo=logo,
                                 logo_position=logo_spec.get("position", "center"),
                                 logo_scale=float(logo_spec.get("scale", 0.0)), summary=summary,
                                 skip_dark_opening=False,
                                 **({"phrases": phrases, "text_language": caption_language} if translation else {}))
        except MediaError as exc:
            raise standalone.ClipError("render_failed", str(exc)) from None
        thumb = standalone.make_thumbnail(out_path, plan.duration)
        report("done", 1.0)
        meter_summary = meter.summary() if meter is not None else {}
    used = [o.clip for o in (edit.meme_overlays if edit else []) if o.clip is not None and edit.to_output(o.at) is not None]
    offset = float(manifest.get("excerpt_offset_s") or 0.0)
    cut = plan.edit_segments or ((tuple(edit.segments) if edit else ((moment.start, moment.end),)))
    return {
        "path": str(out_path),
        "thumbnail_path": str(thumb) if thumb else None,
        "duration_s": round(plan.duration, 2),
        "start_s": round(offset + cut[0][0], 2),
        "end_s": round(offset + cut[-1][1], 2),
        "title": (translation or manifest).get("title", ""),
        "description": (translation or manifest).get("description", ""),
        "hashtags": list((translation or manifest).get("hashtags") or []),
        "score": manifest.get("score", 0.0),
        "language": caption_language or manifest.get("language", ""),
        "kind": moment.kind,
        "hook": moment.hook,
        "memes_used": [key for clip in used for key in identity_keys(clip)],
        "manifest_path": str(manifest_path),
        "source_excerpt_path": excerpt,
        "meter": meter_summary,
    }


def _custom_sound(path: str) -> str:
    """A customer's own meme plays its own audio when it has some, else a hit."""
    try:
        if Path(path).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".gif"} and probe(path).has_audio:
            return path
    except MediaError:
        pass
    return IMPACT
