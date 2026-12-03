"""Speech-to-text through any OpenAI-compatible ``/audio/transcriptions`` endpoint (Groq's Whisper, say).

Optional and off by default (``CLIP_STT_PROVIDER=openai_compatible``): Deepgram stays the owner's
transcriber. Whisper's word list carries timings but no punctuation, and the clipper finds sentences by
their punctuation, so each word takes its punctuated spelling from the segment text it belongs to.
Uploads are capped by these services (25 MB on Groq's free tier), so audio goes up in windows of ten
minutes and each window's timings are moved back onto the source clock. Any failure returns None.

Whisper's word timings are gapless: a word before or after a pause stretches over it. On a real talk a speaker
who stopped to eat had "Oh" timed 5.5s before she said it, so its caption sat over the pause. So each word is
trimmed to the audio's speaking frames (the activity mask Sarvam's word placement uses): on that talk the mean
onset error against Deepgram fell from 0.29s to 0.16s and the worst from 5.5s to 1.3s.

Trimming only shrinks a word inside its own span, so it cannot fix a timeline that is off as a whole. Groq's
Whisper timed all of NASA's "Shedding Light on Black Holes" 0.22s early (both halves of the file agree, 0.21 and
0.24s; "Eye on Neptune" was not off at all), and every caption led the voice by about that much, while words
ending before a pause were cut 0.1-0.3s short at the clip's cuts. So before trimming, the offset is measured: the
shift that lands Whisper's own pauses on the audio's pauses (see ``timing_offset``), applied only when both halves
of the evidence agree it fits clearly better than none. One shift leaves a few words a little late, so after the
trim an edge stopping just short of a pause is moved out to it (``snap_to_pauses``). Whisper also sometimes starts a
word inside the one before it ("disk's" began 0.68s before "the" ended); words are spoken in order, so a word now
starts no earlier than the previous one ends.

The same windows, punctuation and fitting serve the last route, ``local=True``: Whisper run on this machine by
faster-whisper (CPU, int8), when ``CLIP_LOCAL_STT_MODEL`` names a model and the package is installed (the render
runners install it from requirements-local-stt.txt; the laptop does not). It spends no quota, so it is what is left
when every hosted service is out of quota or down; it is capped at ``_LOCAL_MAX_SEC`` of transcribing per source.
"""
from __future__ import annotations

import importlib.util
import logging
import math
import os
import tempfile
import time
import unicodedata
from typing import Optional

import httpx

from app import apikeys
from app.config import settings
from app.logging_config import scrub_secrets
from app.transformers.fonts import script_of

from . import metering
from .languages import LANGUAGES
from .media import Interrupted, run_ffmpeg
from .transcribe import Transcript, Word

log = logging.getLogger(__name__)

_WINDOW_SEC = 600.0
# The most one source may spend in local transcription, so the render runner's job (150 min) keeps time to render.
_LOCAL_MAX_SEC = 40 * 60.0
_TIMEOUT = httpx.Timeout(300, connect=15)
# Whisper names the language it heard in English ("tamil"): every captioned one, and a few it is often mistaken for.
_LANGUAGE_CODES = {lang.name.lower(): lang.code for lang in LANGUAGES}
# Left to itself Whisper writes Mandarin in Traditional or Simplified characters; a Simplified prompt steers it to
# Simplified (https://github.com/openai/whisper/discussions/277), the Chinese the registry lists.
PROMPTS = {"zh": "以下是普通话的句子。"}
_CJK_TRAILING = "。、，！？：；」』）…"


def available() -> bool:
    provider = str(getattr(settings, "clip_stt_provider", "") or "").strip().lower().replace("-", "_")
    return (provider == "openai_compatible" and bool(str(settings.clip_stt_base_url or "").strip())
            and bool(str(settings.clip_stt_api_key or "").strip()))


def local_available() -> bool:
    """faster-whisper is installed here and ``CLIP_LOCAL_STT_MODEL`` names its model. Nothing heavy is imported."""
    return bool(str(settings.clip_local_stt_model or "").strip()) and importlib.util.find_spec("faster_whisper") is not None


def language_code(raw: object) -> str:
    text = str(raw or "").strip().lower()
    return _LANGUAGE_CODES.get(text, text if len(text) <= 3 else "")


def _norm(token: str) -> str:
    """A token without its punctuation. Marks stay: a Devanagari vowel sign is not a word character, and stripping it
    made "की" and "का" one token, so a word could take the wrong spelling from the segment text."""
    return "".join(c for c in token if c.isalnum() or unicodedata.category(c).startswith("M")).lower()


def punctuated_words(data: dict, offset: float) -> list[Word]:
    """Words with timings from ``words`` and spelling (punctuation, capitals) from ``segments``' text."""
    raw_words = data.get("words") if isinstance(data.get("words"), list) else []
    tokens: list[str] = []
    for segment in data.get("segments") if isinstance(data.get("segments"), list) else []:
        if isinstance(segment, dict):
            tokens += str(segment.get("text") or "").split()
    if not tokens:
        tokens = str(data.get("text") or "").split()
    # Chinese and Japanese segment text has no spaces to split into tokens: their words are found in it as written.
    stream = "".join(tokens)
    at = 0
    out: list[Word] = []
    cursor = 0
    for item in raw_words:
        if not isinstance(item, dict):
            continue
        text = str(item.get("word") or "").strip()
        try:
            start, end = float(item.get("start")), float(item.get("end"))
        except (TypeError, ValueError):
            continue
        if not text or not math.isfinite(start) or not math.isfinite(end) or end < start:
            continue
        if any(script_of(c) in ("han", "kana") for c in text):
            # Its punctuation is whatever follows it in the text (the word list leaves it out).
            found = stream.find(text, at, at + 60)
            if found >= 0:
                stop = found + len(text)
                while stop < len(stream) and stream[stop] in _CJK_TRAILING:
                    stop += 1
                text, at = stream[found:stop], stop
        else:
            # Find this word in the punctuated text, looking a few tokens ahead in case one was split.
            for ahead in range(cursor, min(len(tokens), cursor + 4)):
                if _norm(tokens[ahead]) == _norm(text) and _norm(text):
                    text, cursor = tokens[ahead], ahead + 1
                    break
        out.append(Word(text, round(start + offset, 3), round(end + offset, 3), 1.0))
    return out


_FRAME_SEC = 0.01  # sarvam.speech_frames judges activity per 10ms frame
_TRIM_MIN_SEC = 0.15  # only a pause this long inside a word's span is trimmed off it
# Where a trimmed word starts, before its first speaking frame. On two NASA narrations the first audible sound after
# a pause (15 dB over that pause's own floor, at 2.5ms) came at most 20ms before that frame, median 2-4ms, so the
# 80ms this used to be put every such caption visibly ahead of the voice. A caption a frame early reads as on time.
_ONSET_LEAD_SEC = 0.03
# An end may keep a little of the word's decay: it only times how long the caption holds, and the cut pads it anyway.
_DECAY_SEC = 0.08
_MIN_WORD_SEC = 0.05
# How far the whole timeline may be moved (later, earlier) to line Whisper's pauses up with the audio's.
_SHIFT_LATER_SEC, _SHIFT_EARLIER_SEC = 0.4, 0.15
_SHIFT_MIN_PAUSE_SEC = 0.2  # only a gap this long between two of Whisper's words is evidence of a pause
# A wrong shift makes words late, which nothing afterwards pulls back as far, so it needs plenty of evidence: enough
# pauses that each half of them can be judged alone, enough pause time, and a clear gain, the same in both halves.
# The black holes narration had 19 pauses (13.8s), a gain of 0.22 (0.69 to 0.92 of pause time on silence), and
# halves at +0.20 and +0.24s; on "Eye on Neptune" no shift beat none.
_SHIFT_MIN_PAUSES = 6
_SHIFT_MIN_PAUSE_TIME_SEC = 2.0
_SHIFT_MIN_GAIN = 0.10
_SHIFT_HALVES_AGREE_SEC = 0.06
# A timeline that is off as a whole moves both edges of every pause: the word before ends early by as much as the word
# after starts early (black holes: 0.21 and 0.27s). Whisper also stretches a word back over the pause before it while
# the timeline is on time, which moves only the start edge; shifting for that made every on-time word late. So the
# two edges must call for the same shift, within this.
_SHIFT_EDGES_AGREE_SEC = 0.10
# After the trim, an edge that stops just short of a pause is moved out to that pause's edge, never past a neighbour.
# A start only by as much as the shift made it late: one offset for the window took "So", "Myth 1" and "nothing",
# which Whisper had 0.1s early, 0.1s late, and a cut at a late start clips the word's first sound. Where Whisper's own
# start came after the speech began, it stays: before "Myth 3" the first 0.24s of "speech" is the narrator's breath.
# An end goes out up to this far (plus the shift): an end left early is a word clipped by the cut after it.
_SNAP_END_SEC = 0.5


def in_order(words: list[Word]) -> list[Word]:
    """Words spoken in order: none starts before the previous one ends. Whisper's alignment sometimes pulls a word's
    start back inside the word before it (on a NASA narration "disk's" began 0.68s before "the" ended), so its caption
    lit up early, and the caption code then read both as starting together."""
    out: list[Word] = []
    for word in words:
        if out and word.start < out[-1].end:
            start = out[-1].end
            word = Word(word.text, start, max(word.end, start + _MIN_WORD_SEC), word.confidence)
        out.append(word)
    return out


def _runs(active):
    """First and one-past-last frame of every run of speech in ``active``, as two arrays: computed once per window, so
    finding the run around a word costs a binary search, not a walk along it (a 60s run took ~12s a window)."""
    import numpy as np  # lazily, like the rest of the clipper's heavy imports

    edges = np.flatnonzero(np.diff(np.concatenate(([0], np.asarray(active, dtype=np.int8), [0]))))
    return edges[::2], edges[1::2]


def _run_at(starts, ends, frame: int) -> int:
    """Index of the speech run holding ``frame``, or -1."""
    import numpy as np

    index = int(np.searchsorted(starts, frame, side="right")) - 1
    return index if index >= 0 and frame < ends[index] else -1


def _shift_score(quiet, frames, shift: int) -> float:
    moved = frames + shift
    moved = moved[(moved >= 0) & (moved < len(quiet))]
    return float(quiet[moved].mean()) if len(moved) else 0.0


def _edge_shift(pauses: list) -> Optional[float]:
    """The shift both edges of these pauses call for, or None when the end edges and the start edges disagree.
    ``pauses``: (shift the word before needs to end where the speech does, shift the word after needs to start where
    the speech does), per pause."""
    import numpy as np

    if not pauses:
        return None
    ends, starts = float(np.median([p[0] for p in pauses])), float(np.median([p[1] for p in pauses]))
    if abs(ends - starts) > _SHIFT_EDGES_AGREE_SEC:
        return None
    return (ends + starts) / 2


def timing_offset(words: list[Word], active, offset: float = 0.0) -> float:
    """Seconds to move every word (positive = later) so Whisper's own pauses land on the audio's pauses, or 0.0.

    Each gap of at least ``_SHIFT_MIN_PAUSE_SEC`` between two words is a pause Whisper heard, matched to the pause in
    ``active`` it overlaps most within the shift range. Its two edges say how far the word before and the word after
    are off; the shift is used only when there is plenty of evidence: enough pauses and pause time, both edges calling
    for the same shift (``_SHIFT_EDGES_AGREE_SEC``), each half of the pauses alone finding it too
    (``_SHIFT_HALVES_AGREE_SEC``), and more of Whisper's pause time landing on silence than with no shift
    (``_SHIFT_MIN_GAIN``). Anything less means no shift, which is how the fit worked before.
    """
    if active is None or not len(active) or len(words) < 2:
        return 0.0
    import numpy as np

    quiet = ~np.asarray(active, dtype=bool)
    starts, ends = _runs(active)
    # Pauses in the audio: from the end of one run of speech to the start of the next, at least a trim long.
    gaps = [(int(e), int(s)) for e, s in zip(ends[:-1], starts[1:]) if (s - e) * _FRAME_SEC >= _TRIM_MIN_SEC]
    gap_starts = np.array([g[0] for g in gaps]) if gaps else np.zeros(0, dtype=int)
    later, earlier = int(round(_SHIFT_LATER_SEC / _FRAME_SEC)), int(round(_SHIFT_EARLIER_SEC / _FRAME_SEC))
    frames, edges = [], []
    for before, after in zip(words, words[1:]):
        if after.start - before.end < _SHIFT_MIN_PAUSE_SEC:
            continue
        a, b = int(round((before.end - offset) / _FRAME_SEC)), int(round((after.start - offset) / _FRAME_SEC))
        frames.append(np.arange(a, b))
        # The audio's pause this one is: of those reaching into where the shift range allows, the nearest by centre.
        lo = max(0, int(np.searchsorted(gap_starts, a - earlier, side="left")) - 1)
        hi = int(np.searchsorted(gap_starts, b + later, side="right"))
        near = [g for g in gaps[lo:hi] if g[1] > a - earlier and g[0] < b + later]
        best = min(near, key=lambda g: abs((g[0] + g[1]) - (a + b)), default=None)
        if best is not None:
            edges.append(((best[0] - a) * _FRAME_SEC, (best[1] - b) * _FRAME_SEC))
    if (len(frames) < _SHIFT_MIN_PAUSES or len(edges) < _SHIFT_MIN_PAUSES
            or sum(len(f) for f in frames) * _FRAME_SEC < _SHIFT_MIN_PAUSE_TIME_SEC):
        return 0.0
    whole = _edge_shift(edges)
    if whole is None or not -_SHIFT_EARLIER_SEC <= whole <= _SHIFT_LATER_SEC:
        return 0.0
    for half in (edges[:len(edges) // 2], edges[len(edges) // 2:]):
        alone = _edge_shift(half)
        if alone is None or abs(alone - whole) > _SHIFT_HALVES_AGREE_SEC:
            return 0.0
    every = np.concatenate(frames)
    shift = int(round(whole / _FRAME_SEC))
    if _shift_score(quiet, every, shift) - _shift_score(quiet, every, 0) < _SHIFT_MIN_GAIN:
        return 0.0
    return round(shift * _FRAME_SEC, 3)


def snap_to_pauses(words: list[Word], active, offset: float = 0.0, shift: float = 0.0) -> list[Word]:
    """Move the edges of words that stop just short of a pause out to that pause's edge (``shift``: how far the
    timeline was moved before this, positive = later).

    A word that starts inside a run of speech beginning after a pause, when the word before it ended before that
    pause, starts where the speech does (``_ONSET_LEAD_SEC`` ahead), but only when the shift is what made it late:
    its start before the shift was at or before the speech's. A word that ends inside a run of speech ending in a
    pause, when the next word starts after it, ends with the speech (plus ``_DECAY_SEC``), up to |shift| +
    ``_SNAP_END_SEC`` later. Edges only move outward, never past a neighbour."""
    if active is None or not len(active):
        return list(words)
    pause = int(round(_TRIM_MIN_SEC / _FRAME_SEC))
    starts, ends = _runs(active)
    count = len(active)
    out = list(words)
    for i, word in enumerate(out):
        start, end = word.start, word.end
        run = _run_at(starts, ends, int(round((start - offset) / _FRAME_SEC))) if shift > 0 else -1
        if run >= 0:
            first = int(starts[run])
            quiet_before = first - (int(ends[run - 1]) if run else 0)
            onset = offset + first * _FRAME_SEC
            before = out[i - 1].end if i else offset
            if (quiet_before >= pause and before <= onset and start - onset > _ONSET_LEAD_SEC
                    and start - shift <= onset + _FRAME_SEC):
                start = max(before, onset - _ONSET_LEAD_SEC)
        run = _run_at(starts, ends, int(round((end - offset) / _FRAME_SEC)) - 1)
        if run >= 0:
            stop = int(ends[run])
            quiet_after = (int(starts[run + 1]) if run + 1 < len(starts) else count) - stop
            spoken_to = offset + stop * _FRAME_SEC
            after = out[i + 1].start if i + 1 < len(out) else math.inf
            if quiet_after >= pause and after >= spoken_to and 0 < spoken_to - end <= abs(shift) + _SNAP_END_SEC:
                end = min(after, spoken_to + _DECAY_SEC)
        if (start, end) != (word.start, word.end):
            out[i] = Word(word.text, round(start, 3), round(end, 3), word.confidence)
    return out


def shifted(words: list[Word], seconds: float, lowest: float = 0.0, highest: float = math.inf) -> list[Word]:
    """Every word moved by ``seconds`` and kept inside [lowest, highest]. A word pushed against the far edge keeps
    ``_MIN_WORD_SEC`` of length where the word before leaves room, rather than becoming a zero-length caption."""
    out: list[Word] = []
    for i, w in enumerate(words):
        start = min(highest, max(lowest, w.start + seconds))
        end = min(highest, max(start, w.end + seconds))
        # Only a word the edge squeezed gets its length back: one Whisper timed short is left as it is, or it would
        # run into the word after it.
        squeezed = end - start < (w.end - w.start) - 1e-9
        if squeezed and end - start < _MIN_WORD_SEC:
            if start >= highest - _MIN_WORD_SEC:
                start = max(out[-1].end if out else lowest, lowest, min(start, highest - _MIN_WORD_SEC))
            following = min(highest, max(lowest, words[i + 1].start + seconds)) if i + 1 < len(words) else highest
            end = max(end, min(highest, following, start + _MIN_WORD_SEC))
        out.append(Word(w.text, round(start, 3), round(end, 3), w.confidence))
    return out


def fit_to_speech(words: list[Word], active, offset: float = 0.0) -> list[Word]:
    """Trim each word's leading and trailing non-speech runs (``active``: per-10ms speech frames whose first frame
    is at ``offset`` seconds). A word only ever shrinks inside its own span, so order and text are untouched; a word
    with no speech frames is kept."""
    if active is None or not len(active):
        return list(words)
    import numpy as np

    mask = np.asarray(active, dtype=bool)
    out: list[Word] = []
    for word in words:
        a = max(0, int(round((word.start - offset) / _FRAME_SEC)))
        b = min(len(mask), int(round((word.end - offset) / _FRAME_SEC)))
        start, end = word.start, word.end
        spoken = np.flatnonzero(mask[a:b]) + a if b > a else ()
        if len(spoken):
            if (spoken[0] - a) * _FRAME_SEC >= _TRIM_MIN_SEC:
                start = max(word.start, offset + int(spoken[0]) * _FRAME_SEC - _ONSET_LEAD_SEC)
            if (b - 1 - spoken[-1]) * _FRAME_SEC >= _TRIM_MIN_SEC:
                end = min(word.end, offset + (int(spoken[-1]) + 1) * _FRAME_SEC + _DECAY_SEC)
        end = max(end, min(word.end, start + _MIN_WORD_SEC))
        out.append(Word(word.text, round(start, 3), round(end, 3), word.confidence))
    return out


def align_to_speech(words: list[Word], active, offset: float = 0.0,
                    end: float = math.inf) -> tuple[list[Word], float]:
    """Whisper's words put in order, moved by the timeline's measured offset, trimmed to the speech, and their edges
    at pauses moved out to the speech's. ``end`` is where the window's audio stops. Returns the words and the shift."""
    ordered = in_order(words)
    if active is None or not len(active):
        return ordered, 0.0
    shift = timing_offset(ordered, active, offset)
    moved = shifted(ordered, shift, lowest=offset, highest=min(end, offset + len(active) * _FRAME_SEC))
    fitted = snap_to_pauses(fit_to_speech(moved, active, offset), active, offset, shift=shift)
    if math.isfinite(end):  # kept inside the window's audio: a word past the source's end is dropped by every caller
        fitted = shifted(fitted, 0.0, lowest=offset, highest=end)
    return fitted, shift


def _fitted(words: list[Word], piece: str, offset: float, end: float = math.inf) -> list[Word]:
    """One window's words fitted to that window's own speech frames (a window at a time, so a 90-minute source
    never decodes into memory at once). Any failure keeps Whisper's timings: looser, never lost.

    What happened is logged either way, because a fit that silently did nothing looks exactly like one that worked:
    the transcript a showcase run saved for NASA's black holes narration was Whisper's own, unfitted."""
    try:
        from .sarvam import speech_frames

        active = speech_frames(piece)
        if active is None:
            log.warning("whisper: no clear speech/pause contrast in the audio at %.0fs, so its word timings are "
                        "Whisper's own", offset)
            return in_order(words)
        fitted, shift = align_to_speech(words, active, offset, end)
        starts = sum(1 for a, b in zip(words, fitted) if abs(a.start - b.start) > 1e-6)
        ends = sum(1 for a, b in zip(words, fitted) if abs(a.end - b.end) > 1e-6)
        log.info("whisper: window at %.0fs: timeline moved %+.2fs to the speech; %d of %d word starts and %d ends "
                 "changed", offset, shift, starts, len(words), ends)
        return fitted
    except Interrupted:
        raise
    except Exception as exc:
        log.warning("whisper: could not fit word timings to the speech: %s", type(exc).__name__)
        return words


def _request(path: str, language: str = "") -> dict:
    """``language``: an ISO 639-1 code the speech is known to be in, so Whisper transcribes it rather than guessing."""
    base = str(settings.clip_stt_base_url or "").strip().rstrip("/")
    raw_keys = settings.clip_stt_api_key
    keys = apikeys.candidates(raw_keys) or [""]
    data = {"model": settings.clip_stt_model, "response_format": "verbose_json",
            "timestamp_granularities[]": ["word", "segment"]}
    if language:
        data["language"] = language
    if language in PROMPTS:
        data["prompt"] = PROMPTS[language]
    for index, key in enumerate(keys):
        with open(path, "rb") as audio:
            response = httpx.post(
                f"{base}/audio/transcriptions",
                headers={"authorization": f"Bearer {key}"},
                data=data,
                files={"file": (os.path.basename(path), audio, "audio/mpeg")},
                timeout=_TIMEOUT,
            )
        if response.status_code not in apikeys.REFUSED_STATUSES:
            if response.status_code == 200:
                apikeys.accept(key)
            break
        # A revoked or mistyped key: try the backup key in the same setting, if there is one.
        apikeys.refuse(key)
        if index + 1 < len(keys):
            log.warning("whisper: %s was refused (HTTP %s); trying %s", apikeys.label(key, raw_keys),
                        response.status_code, apikeys.label(keys[index + 1], raw_keys))
    if response.status_code != 200:
        raise RuntimeError(f"transcription returned {response.status_code}: {scrub_secrets(response.text[:200])}")
    body = response.json()
    if not isinstance(body, dict):
        raise RuntimeError("transcription sent an unreadable reply")
    return body


_local_model = None  # (name, faster_whisper.WhisperModel): loading takes seconds, so once per process


def _local_request(path: str, language: str, deadline: float) -> dict:
    """``_request``'s reply shape from faster-whisper on this machine. Raises TimeoutError past ``deadline``."""
    global _local_model
    from faster_whisper import WhisperModel

    name = str(settings.clip_local_stt_model).strip()
    if _local_model is None or _local_model[0] != name:
        _local_model = (name, WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 4))
    segments, info = _local_model[1].transcribe(path, language=language or None, word_timestamps=True, beam_size=1,
                                                initial_prompt=PROMPTS.get(language))
    out: dict = {"language": info.language, "segments": [], "words": []}
    for segment in segments:  # decoded lazily: the cap is checked every ~30s of audio
        if time.monotonic() > deadline:
            raise TimeoutError(f"local transcription passed its {_LOCAL_MAX_SEC / 60:.0f}-minute cap")
        out["segments"].append({"text": segment.text})
        out["words"] += [{"word": w.word, "start": w.start, "end": w.end} for w in segment.words or ()]
    return out


def transcribe(audio_path: str, duration: float, *, language: str = "", local: bool = False) -> Optional[Transcript]:
    """A transcript of an already-extracted audio file, or None on anything that goes wrong. ``language`` as in
    ``_request``. ``local``: faster-whisper on this machine instead of the endpoint (engine "local_whisper")."""
    if not (local_available() if local else available()) or not math.isfinite(duration) or duration <= 0:
        return None
    words: list[Word] = []
    languages: list[str] = []
    deadline = time.monotonic() + _LOCAL_MAX_SEC
    model = str(settings.clip_local_stt_model if local else settings.clip_stt_model)
    try:
        with tempfile.TemporaryDirectory(prefix="clipper-whisper-", ignore_cleanup_errors=True) as tmp:
            start = 0.0
            index = 0
            while start < duration - 0.05:
                length = min(_WINDOW_SEC, duration - start)
                piece = os.path.join(tmp, f"part_{index}.mp3")
                run_ffmpeg(["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", audio_path, "-c", "copy", piece])
                data = _local_request(piece, language, deadline) if local else _request(piece, language)
                metering.record("stt", provider="local" if local else "openai_compatible", model=model,
                                audio_seconds=round(length, 2))
                words += _fitted(punctuated_words(data, start), piece, start, start + length)
                if data.get("language"):
                    languages.append(language_code(data["language"]))
                start += length
                index += 1
    except Interrupted:
        raise
    except Exception as exc:  # optional transcriber: a failure means the caller's fallback
        log.warning("whisper%s: transcription failed: %s", " (local)" if local else "", scrub_secrets(str(exc))[:200])
        return None
    language = max(set(languages), key=languages.count) if languages else ""
    return Transcript(words=words, language=language, duration=duration, engine="local_whisper" if local else "whisper")
