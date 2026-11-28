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
"""
from __future__ import annotations

import logging
import math
import os
import re
import tempfile
from typing import Optional

import httpx

from app import apikeys
from app.config import settings
from app.logging_config import scrub_secrets

from . import metering
from .media import Interrupted, run_ffmpeg
from .transcribe import Transcript, Word

log = logging.getLogger(__name__)

_WINDOW_SEC = 600.0
_TIMEOUT = httpx.Timeout(300, connect=15)
_LANGUAGE_CODES = {"english": "en", "hindi": "hi", "urdu": "ur", "spanish": "es", "french": "fr", "german": "de",
                   "portuguese": "pt", "italian": "it", "japanese": "ja", "korean": "ko", "chinese": "zh",
                   "russian": "ru", "arabic": "ar", "bengali": "bn", "tamil": "ta", "telugu": "te", "marathi": "mr"}


def available() -> bool:
    provider = str(getattr(settings, "clip_stt_provider", "") or "").strip().lower().replace("-", "_")
    return (provider == "openai_compatible" and bool(str(settings.clip_stt_base_url or "").strip())
            and bool(str(settings.clip_stt_api_key or "").strip()))


def language_code(raw: object) -> str:
    text = str(raw or "").strip().lower()
    return _LANGUAGE_CODES.get(text, text if len(text) <= 3 else "")


def _norm(token: str) -> str:
    return re.sub(r"[^\w]", "", token).lower()


def punctuated_words(data: dict, offset: float) -> list[Word]:
    """Words with timings from ``words`` and spelling (punctuation, capitals) from ``segments``' text."""
    raw_words = data.get("words") if isinstance(data.get("words"), list) else []
    tokens: list[str] = []
    for segment in data.get("segments") if isinstance(data.get("segments"), list) else []:
        if isinstance(segment, dict):
            tokens += str(segment.get("text") or "").split()
    if not tokens:
        tokens = str(data.get("text") or "").split()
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
_SHIFT_PLATEAU = 0.01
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


def _best_shift(quiet, pauses: list) -> Optional[int]:
    """The shift, in frames, that puts the most of these pause frames on silence, or None unless it beats no shift by
    ``_SHIFT_MIN_GAIN``. Pauses are wider in the mask than in Whisper's words, so several shifts can fit equally well:
    the middle of that run is taken, which centres Whisper's pauses in the audio's rather than leaning on one edge."""
    import numpy as np  # lazily, like the rest of the clipper's heavy imports

    frames = np.concatenate(pauses)
    later, earlier = int(round(_SHIFT_LATER_SEC / _FRAME_SEC)), int(round(_SHIFT_EARLIER_SEC / _FRAME_SEC))
    shifts = list(range(-earlier, later + 1))
    scores = []
    for shift in shifts:
        moved = frames + shift
        moved = moved[(moved >= 0) & (moved < len(quiet))]
        scores.append(float(quiet[moved].mean()) if len(moved) else 0.0)
    best = int(np.argmax(scores))
    if scores[best] - scores[shifts.index(0)] < _SHIFT_MIN_GAIN:
        return None
    low = high = best
    while low > 0 and scores[low - 1] >= scores[best] - _SHIFT_PLATEAU:
        low -= 1
    while high + 1 < len(scores) and scores[high + 1] >= scores[best] - _SHIFT_PLATEAU:
        high += 1
    return shifts[(low + high) // 2]


def timing_offset(words: list[Word], active, offset: float = 0.0) -> float:
    """Seconds to move every word (positive = later) so Whisper's own pauses land on the audio's pauses, or 0.0.

    Each gap of at least ``_SHIFT_MIN_PAUSE_SEC`` between two words is a pause Whisper heard. The shift that puts
    most of that pause time on non-speech frames of ``active`` is used only when there is plenty of evidence (see
    ``_SHIFT_MIN_PAUSES``): the first and second half of the pauses, judged alone, must each find the same shift
    within ``_SHIFT_HALVES_AGREE_SEC``. Anything less means no shift, which is how the fit worked before.
    """
    if active is None or not len(active) or len(words) < 2:
        return 0.0
    import numpy as np

    quiet = ~np.asarray(active, dtype=bool)
    pauses = []
    for before, after in zip(words, words[1:]):
        if after.start - before.end >= _SHIFT_MIN_PAUSE_SEC:
            pauses.append(np.arange(int(round((before.end - offset) / _FRAME_SEC)),
                                    int(round((after.start - offset) / _FRAME_SEC))))
    if len(pauses) < _SHIFT_MIN_PAUSES or sum(len(p) for p in pauses) * _FRAME_SEC < _SHIFT_MIN_PAUSE_TIME_SEC:
        return 0.0
    whole = _best_shift(quiet, pauses)
    if whole is None:
        return 0.0
    agree = int(round(_SHIFT_HALVES_AGREE_SEC / _FRAME_SEC))
    for half in (pauses[:len(pauses) // 2], pauses[len(pauses) // 2:]):
        alone = _best_shift(quiet, half)
        if alone is None or abs(alone - whole) > agree:
            return 0.0
    return round(whole * _FRAME_SEC, 3)


def _speech_run(active, frame: int) -> tuple[int, int]:
    """First and one-past-last frame of the speech run holding ``frame``."""
    first, last = frame, frame
    while first > 0 and active[first - 1]:
        first -= 1
    while last + 1 < len(active) and active[last + 1]:
        last += 1
    return first, last + 1


def _quiet(active, a: int, b: int) -> bool:
    """Whether frames [a, b) exist and are all non-speech."""
    return 0 <= a < b <= len(active) and not any(active[a:b])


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
    out = list(words)
    for i, word in enumerate(out):
        start, end = word.start, word.end
        frame = int(round((start - offset) / _FRAME_SEC))
        if shift > 0 and 0 <= frame < len(active) and active[frame]:
            first, _ = _speech_run(active, frame)
            onset = offset + first * _FRAME_SEC
            before = out[i - 1].end if i else offset
            if (_quiet(active, first - pause, first) and before <= onset and start - onset > _ONSET_LEAD_SEC
                    and start - shift <= onset + _FRAME_SEC):
                start = max(before, onset - _ONSET_LEAD_SEC)
        frame = int(round((end - offset) / _FRAME_SEC)) - 1
        if 0 <= frame < len(active) and active[frame]:
            _, stop = _speech_run(active, frame)
            spoken_to = offset + stop * _FRAME_SEC
            after = out[i + 1].start if i + 1 < len(out) else math.inf
            if (_quiet(active, stop, stop + pause) and after >= spoken_to
                    and 0 < spoken_to - end <= abs(shift) + _SNAP_END_SEC):
                end = min(after, spoken_to + _DECAY_SEC)
        if (start, end) != (word.start, word.end):
            out[i] = Word(word.text, round(start, 3), round(end, 3), word.confidence)
    return out


def shifted(words: list[Word], seconds: float, lowest: float = 0.0, highest: float = math.inf) -> list[Word]:
    """Every word moved by ``seconds``, kept inside [lowest, highest]."""
    if not seconds:
        return list(words)
    return [Word(w.text, round(min(highest, max(lowest, w.start + seconds)), 3),
                 round(min(highest, max(lowest, w.end + seconds)), 3), w.confidence) for w in words]


def fit_to_speech(words: list[Word], active, offset: float = 0.0) -> list[Word]:
    """Trim each word's leading and trailing non-speech runs (``active``: per-10ms speech frames whose first frame
    is at ``offset`` seconds). A word only ever shrinks inside its own span, so order and text are untouched; a word
    with no speech frames is kept."""
    if active is None or not len(active):
        return list(words)
    out: list[Word] = []
    for word in words:
        a = max(0, int(round((word.start - offset) / _FRAME_SEC)))
        b = min(len(active), int(round((word.end - offset) / _FRAME_SEC)))
        start, end = word.start, word.end
        spoken = [i for i in range(a, b) if active[i]] if b > a else []
        if spoken:
            if (spoken[0] - a) * _FRAME_SEC >= _TRIM_MIN_SEC:
                start = max(word.start, offset + spoken[0] * _FRAME_SEC - _ONSET_LEAD_SEC)
            if (b - 1 - spoken[-1]) * _FRAME_SEC >= _TRIM_MIN_SEC:
                end = min(word.end, offset + (spoken[-1] + 1) * _FRAME_SEC + _DECAY_SEC)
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
        fitted = [Word(w.text, min(w.start, end), min(w.end, end), w.confidence) for w in fitted]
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


def _request(path: str) -> dict:
    base = str(settings.clip_stt_base_url or "").strip().rstrip("/")
    raw_keys = settings.clip_stt_api_key
    keys = apikeys.candidates(raw_keys) or [""]
    for index, key in enumerate(keys):
        with open(path, "rb") as audio:
            response = httpx.post(
                f"{base}/audio/transcriptions",
                headers={"authorization": f"Bearer {key}"},
                data={"model": settings.clip_stt_model, "response_format": "verbose_json",
                      "timestamp_granularities[]": ["word", "segment"]},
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


def transcribe(audio_path: str, duration: float) -> Optional[Transcript]:
    """A transcript of an already-extracted audio file, or None on anything that goes wrong."""
    if not available() or not math.isfinite(duration) or duration <= 0:
        return None
    words: list[Word] = []
    languages: list[str] = []
    try:
        with tempfile.TemporaryDirectory(prefix="clipper-whisper-", ignore_cleanup_errors=True) as tmp:
            start = 0.0
            index = 0
            while start < duration - 0.05:
                length = min(_WINDOW_SEC, duration - start)
                piece = os.path.join(tmp, f"part_{index}.mp3")
                run_ffmpeg(["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", audio_path, "-c", "copy", piece])
                data = _request(piece)
                metering.record("stt", provider="openai_compatible", model=settings.clip_stt_model,
                                audio_seconds=round(length, 2))
                words += _fitted(punctuated_words(data, start), piece, start, start + length)
                if data.get("language"):
                    languages.append(language_code(data["language"]))
                start += length
                index += 1
    except Interrupted:
        raise
    except Exception as exc:  # optional transcriber: a failure means the caller's fallback
        log.warning("whisper: transcription failed: %s", scrub_secrets(str(exc))[:200])
        return None
    language = max(set(languages), key=languages.count) if languages else ""
    return Transcript(words=words, language=language, duration=duration, engine="whisper")
