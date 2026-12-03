"""Hindi (and other Indic) speech transcripts from Sarvam, for the clipper's speech path.

Deepgram (transcribe.py) captions English with word-level timing. Sarvam is the Indic captioner: its
REST speech-to-text is meant for audio under 30 seconds, so this module cuts the audio into <=25s windows,
calls Sarvam per window and offsets each window's timestamps back onto the source clock.

Word timings. Since 2026-11-26 ``saaras:v4`` returns a ``words`` list, one ``{text, start, end}`` per word, when
asked with ``timestamp_granularity=word`` (https://docs.sarvam.ai/api-reference-docs/speech-to-text/transcribe,
https://docs.sarvam.ai/changelog). Every call asks for it alongside the older chunk timestamps
(``with_timestamps``), so one reply carries both. When every window's word list is usable (most words timed, a
``null`` time filled in from its neighbours), the transcript is word-timed (``Transcript.word_timed``) and Hindi
clips get the same word captions, word cuts and sentence edit as English; the words are then fitted to the audio's
speaking frames exactly as Whisper's are (``whisper_stt.align_to_speech``). If any window's list is missing or
unusable, the whole transcript falls back to the chunk path below, which is how every Hindi transcript worked
before: no word captions.

The chunk path splits each phrase chunk into Words so the rest of the clipper — which is built on word
timings — works unchanged, with approximate times.

On real Hindi audio Sarvam returns ONE timestamp chunk per request (the whole window), so the window
boundaries are the only real timing there is. Two things keep the words near the speech anyway: each
window ends in the longest pause between 15s and 25s (never mid-word), and a chunk's words are spread over
the frames where someone is actually speaking rather than evenly over the clock, so a pause no longer
drags every later word in the window early.

Fail-safe on purpose: anything that goes wrong (no key, a bad window, a network or API error, an
unreadable reply) returns None, and the caller then falls back to the no-speech (motion) path, exactly as
before Sarvam existed. The key travels in the `api-subscription-key` header, never in a URL, so ordinary
request logging cannot leak it.
"""
from __future__ import annotations

import logging
import math
import os
import tempfile
import time
import wave
from typing import Optional, Sequence

import numpy as np

import httpx

from app import apikeys
from app.config import settings
from app.logging_config import scrub_secrets

from . import languages, metering
from .media import Interrupted, read_ffmpeg, run_ffmpeg
from .transcribe import Transcript, Word

log = logging.getLogger(__name__)

_STT_URL = "https://api.sarvam.ai/speech-to-text"
_MODEL = "saaras:v4"
_CHUNK_SEC = 25.0  # the REST endpoint is intended for audio under 30s; stay under that
_MIN_WINDOW_SEC = 15.0  # a window ends in a pause found after this much audio
_FRAME_SEC = 0.01  # speech activity is judged per 10ms frame
_MIN_PAUSE_FRAMES = 20  # a window boundary needs at least 0.2s of quiet
_TIMEOUT = httpx.Timeout(120, connect=30)
_MAX_RETRIES = 3
_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
# A window's word list is used only when at least this share of its words came back with both times...
_MIN_TIMED_SHARE = 0.8
# ...and it holds most of the transcript's words (a list cut short says nothing about the rest).
_MIN_WORD_COVERAGE = 0.8
# A list where more than this share of the timed words last under 20ms is not real timing.
_MAX_INSTANT_SHARE = 0.3
# Off for the rest of the process once Sarvam refuses the word-timestamp field (an older API, a changed plan):
# the call then goes again without it, exactly as before word timings existed.
_word_mode = {"on": True}


def _segment(audio_path: str, out_path: str, start: float, length: float) -> None:
    """Cut one <=25s mono 16kHz window out of the extracted audio."""
    run_ffmpeg(["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", audio_path,
                "-ac", "1", "-ar", "16000", out_path])


def _basename(path: str) -> str:
    """Final path segment on either OS. Uploads must never leak local directories,
    including when a Windows-style path reaches a POSIX host."""
    return str(path or "").replace("\\", "/").rsplit("/", 1)[-1] or "audio.wav"


def _call(path: str, language_code: str) -> dict:
    filename = _basename(path)
    last_exc: Optional[Exception] = None
    without_words = False  # this call has dropped the word-timestamp field after a 400 that may have been about it
    for attempt in range(_MAX_RETRIES):
        data = {"model": _MODEL, "language_code": language_code, "with_timestamps": "true"}
        if _word_mode["on"] and not without_words:
            data["timestamp_granularity"] = "word"

        def post(key: str, data: dict = data) -> httpx.Response:
            with open(path, "rb") as audio:
                return httpx.post(_STT_URL, headers={"api-subscription-key": key}, data=data,
                                  files={"file": (filename, audio, "audio/wav")}, timeout=_TIMEOUT)

        try:
            # SARVAM_API_KEY may hold several keys: calls spread over them (app/balance.py, pool "sarvam").
            response = apikeys.send("sarvam", settings.sarvam_api_key, post)
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt + 1 < _MAX_RETRIES:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise
        if response.status_code == 200:
            if without_words:
                # The same request without the field went through, so the field was what Sarvam refused: stop asking
                # for it in this process. A 400 about anything else (a bad window) never turns word timing off.
                _word_mode["on"] = False
                log.warning("sarvam: word timestamps were refused, so its languages keep phrase timing from here on")
            return response.json()
        if response.status_code in (400, 422) and "timestamp_granularity" in data:
            # Maybe the word-timestamp field: ask again the way every call did before it.
            without_words = True
            log.warning("sarvam: HTTP %s with word timestamps asked for; asking without them: %s",
                        response.status_code, scrub_secrets(response.text[:160]))
            continue
        if response.status_code in _RETRYABLE_STATUS and attempt + 1 < _MAX_RETRIES:
            time.sleep(0.5 * (attempt + 1))
            continue
        # The body carries no key; status plus a short excerpt is safe and tells the real cause (quota, etc.).
        raise RuntimeError(f"Sarvam returned {response.status_code}: {scrub_secrets(response.text[:200])}")
    if last_exc is None:
        raise RuntimeError("Sarvam gave no usable reply")
    raise last_exc


def speech_frames(audio_path: str) -> Optional[np.ndarray]:
    """Per-10ms-frame speech activity of a 16-bit mono WAV, or None when the audio shows no clear
    contrast between talking and pauses (then words keep the even spread)."""
    try:
        with wave.open(str(audio_path), "rb") as handle:
            if handle.getsampwidth() != 2 or handle.getnchannels() != 1:
                raise wave.Error("not 16-bit mono")
            rate = handle.getframerate()
            pcm = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2").astype(np.float64) / 32768.0
    except (OSError, EOFError, wave.Error):
        # The clipper hands Sarvam the 16kHz MP3 it made for Deepgram: decode that instead.
        try:
            rate = 16000
            raw = read_ffmpeg(["-i", str(audio_path), "-map", "0:a:0", "-ac", "1", "-ar", str(rate), "-f", "f32le", "-"])
            pcm = np.frombuffer(raw, dtype=np.float32).astype(np.float64)
        except Interrupted:
            raise
        except Exception:
            return None
    hop = max(1, int(rate * _FRAME_SEC))
    count = len(pcm) // hop
    if count < 50:
        return None
    rms = np.sqrt(np.mean(pcm[:count * hop].reshape(count, hop) ** 2, axis=1) + 1e-12)
    level = 20 * np.log10(rms)
    # The valley between the quiet and the loud frames (Otsu's split of the level histogram). A fixed
    # "floor + 10 dB" breaks on dense speech, where the floor percentile is itself speech.
    hist, edges = np.histogram(level, bins=120)
    centres = (edges[:-1] + edges[1:]) / 2
    below = np.cumsum(hist)[:-1].astype(np.float64)
    above = hist.sum() - below
    below_sum = np.cumsum(hist * centres)[:-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        quiet_mean = below_sum / below
        loud_mean = ((hist * centres).sum() - below_sum) / above
        spread = np.where((below > 0) & (above > 0), below * above * (loud_mean - quiet_mean) ** 2, -1.0)
    split = int(np.argmax(spread))
    if spread[split] <= 0 or loud_mean[split] - quiet_mean[split] < 8.0:
        return None  # no believable speech/pause contrast: keep the even spread
    active = level > edges[split + 1]
    if active.mean() < 0.15:
        return None
    # Close gaps under 120ms (between syllables) and drop blips under 80ms (clicks), as runs.
    for value, shortest in ((False, 12), (True, 8)):
        edges = np.flatnonzero(np.diff(np.concatenate(([not value], active == value, [not value])).astype(int)))
        for a, b in zip(edges[::2], edges[1::2]):
            if b - a < shortest and 0 < a and b < count:
                active[a:b] = not value
    return active


def _window_end(active: Optional[np.ndarray], start: float, duration: float) -> float:
    """Where a window starting at ``start`` ends: in the longest pause between 15s and 25s, else at 25s."""
    hard = min(duration, start + _CHUNK_SEC)
    if active is None or hard >= duration - 0.05:
        return hard
    lo, hi = int((start + _MIN_WINDOW_SEC) / _FRAME_SEC), min(len(active), int(hard / _FRAME_SEC))
    quiet = ~active[lo:hi]
    if not quiet.any():
        return hard
    edges = np.flatnonzero(np.diff(np.concatenate(([0], quiet.astype(int), [0]))))
    runs = list(zip(edges[::2], edges[1::2]))
    a, b = max(runs, key=lambda r: r[1] - r[0])
    if b - a < _MIN_PAUSE_FRAMES:
        return hard
    return round(float((lo + (a + b) / 2) * _FRAME_SEC), 3)


def _split_chunk(text: str, start: float, end: float, active: Optional[np.ndarray] = None) -> list[Word]:
    """Turn one phrase chunk into words. Sarvam gives chunk timings only, so word times are approximate:
    spread over the chunk's speaking frames when the audio's activity is known, else evenly."""
    if not math.isfinite(start) or not math.isfinite(end):
        return []
    tokens = [t for t in (text or "").split() if t]
    if not tokens:
        return []
    start = max(0.0, start)
    span = max(end - start, 0.0)
    if active is not None and span > 0:
        a, b = int(start / _FRAME_SEC), min(len(active), int(math.ceil(end / _FRAME_SEC)))
        spoken = np.flatnonzero(active[a:b]) if b > a else np.array([], dtype=int)
        if len(spoken) >= 50:  # half a second of speech: enough to place words by
            # Word i starts at the (i/n)th share of the speaking time and ends where the next begins.
            marks = [a + int(spoken[min(len(spoken) - 1, int(len(spoken) * i / len(tokens)))]) for i in range(len(tokens))]
            stops = marks[1:] + [a + int(spoken[-1]) + 1]
            words = []
            for tok, m, s in zip(tokens, marks, stops):
                # A word before a pause ends where the sound stops, not when the next word begins.
                silent = np.flatnonzero(~active[m:s]) if s > m else np.array([], dtype=int)
                last = m + int(silent[0]) if len(silent) and silent[0] > 0 else max(m + 1, s)
                words.append(Word(text=tok, start=m * _FRAME_SEC, end=last * _FRAME_SEC, confidence=1.0))
            return words
    step = span / len(tokens) if tokens else 0.0
    return [Word(text=tok, start=start + i * step, end=start + (i + 1) * step, confidence=1.0)
            for i, tok in enumerate(tokens)]


def _words_from(payload: dict, offset: float, seg_len: float, active: Optional[np.ndarray] = None) -> list[Word]:
    """Map one window's response onto the source clock. Prefers the chunk timestamps; if they are missing
    or malformed, spreads the whole window transcript across the window's own span."""
    if not isinstance(payload, dict) or not math.isfinite(offset) or not math.isfinite(seg_len) or seg_len < 0:
        return []
    win_start = max(0.0, offset)
    win_end = win_start + seg_len
    stamps = payload.get("timestamps") if isinstance(payload.get("timestamps"), dict) else {}
    chunks = stamps.get("words") or []
    starts = stamps.get("start_time_seconds") or []
    ends = stamps.get("end_time_seconds") or []
    words: list[Word] = []
    if (isinstance(chunks, list) and isinstance(starts, list) and isinstance(ends, list)
            and chunks and len(chunks) == len(starts) == len(ends)):
        for text, s, e in zip(chunks, starts, ends):
            try:
                s_val = float(s) if s is not None else 0.0
                e_val = float(e) if e is not None else s_val
            except (TypeError, ValueError):
                continue
            if not math.isfinite(s_val):
                s_val = 0.0
            clamped_s = min(win_end, max(win_start, win_start + s_val))
            clamped_e = clamped_s if not math.isfinite(e_val) else min(win_end, max(clamped_s, win_start + e_val))
            words += _split_chunk(str(text or ""), clamped_s, clamped_e, active)
    if not words:
        words = _split_chunk(str(payload.get("transcript") or ""), win_start, win_end, active)
    return words


def _seconds(raw: object, seg_len: float) -> Optional[float]:
    """One of Sarvam's word times inside its window, or None when it is missing or unusable."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value < -0.5 or value > seg_len + 0.5:
        return None
    return min(seg_len, max(0.0, value))


def _timed_words(payload: object, offset: float, seg_len: float) -> Optional[list[Word]]:
    """One window's words with Sarvam's own per-word times, on the source clock; [] for a window with no speech;
    None when the reply has no word list worth trusting (then the whole transcript takes the chunk path).

    A word Sarvam could not time (``null``) is placed between the timed words either side of it, a run of them
    spread evenly over that gap, so one hard word never costs the clip its captions."""
    if not isinstance(payload, dict) or not math.isfinite(offset) or not math.isfinite(seg_len) or seg_len <= 0:
        return None
    raw = payload.get("words")
    spoken = [t for t in str(payload.get("transcript") or "").split() if t]
    if not isinstance(raw, list):
        return None
    texts: list[str] = []
    times: list[tuple[Optional[float], Optional[float]]] = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        text = str(item.get("text") or "").strip()
        if text:
            texts.append(text)
            times.append((_seconds(item.get("start"), seg_len), _seconds(item.get("end"), seg_len)))
    if not texts:
        return [] if not spoken else None
    timed = [(a, b) for a, b in times if a is not None and b is not None]
    if len(timed) < _MIN_TIMED_SHARE * len(texts) or (spoken and len(texts) < _MIN_WORD_COVERAGE * len(spoken)):
        return None
    if sum(1 for a, b in timed if b - a < 0.02) > _MAX_INSTANT_SHARE * len(timed):
        return None
    spans: list[Optional[tuple[float, float]]] = [
        (a, max(a, b)) if a is not None and b is not None else None for a, b in times]
    index = 0
    while index < len(spans):
        if spans[index] is not None:
            index += 1
            continue
        stop = index
        while stop < len(spans) and spans[stop] is None:
            stop += 1
        low = spans[index - 1][1] if index > 0 else 0.0
        high = max(low, spans[stop][0] if stop < len(spans) else seg_len)
        step = (high - low) / (stop - index)
        for k in range(index, stop):
            spans[k] = (low + (k - index) * step, low + (k - index + 1) * step)
        index = stop
    words: list[Word] = []
    last = 0.0
    for text, span in zip(texts, spans):
        a = max(span[0], last)
        b = max(a, span[1])
        words.append(Word(text=text, start=round(offset + a, 3), end=round(offset + b, 3), confidence=1.0))
        last = a
    return words


def _fitted(words: list[Word], active: Optional[np.ndarray], duration: float) -> list[Word]:
    """Sarvam's word times fitted to the speaking frames, as Whisper's are (``whisper_stt.align_to_speech``: spoken
    in order, a word's leading or trailing silence trimmed, an edge at a pause moved out to it). Any failure keeps
    Sarvam's own times."""
    from . import whisper_stt

    try:
        if active is None:
            return whisper_stt.in_order(words)
        fitted, shift = whisper_stt.align_to_speech(words, active, 0.0, duration)
        moved = sum(1 for a, b in zip(words, fitted) if abs(a.start - b.start) > 1e-6 or abs(a.end - b.end) > 1e-6)
        log.info("sarvam: word times fitted to the speech: timeline moved %+.2fs, %d of %d words adjusted",
                 shift, moved, len(words))
        return fitted
    except Interrupted:
        raise
    except Exception as exc:
        log.warning("sarvam: could not fit word times to the speech: %s", type(exc).__name__)
        return words


def transcribe(audio_path: str, duration: float, *, language_code: str = "hi-IN") -> Optional[Transcript]:
    """A transcript in ``language_code`` (Sarvam's: "hi-IN", "ta-IN"...) of an already-extracted audio file, or None
    on anything that goes wrong. Its ``language`` is the app/clipper/languages.py code ("hi", "ta").

    `audio_path` is the mono 16kHz file the clipper already made for Deepgram; `duration` is the source
    length. Never raises — a None here means the caller keeps the no-speech path.
    """
    if not (settings.sarvam_api_key or "").strip() or not math.isfinite(duration) or duration <= 0:
        return None
    found = languages.get(language_code)
    language = found.code if found else "hi"

    words: list[Word] = []
    timed: list[Word] = []
    every_window_timed = True
    active = speech_frames(audio_path)
    try:
        with tempfile.TemporaryDirectory(prefix="clipper-sarvam-", ignore_cleanup_errors=True) as tmp:
            start = 0.0
            index = 0
            while start < duration - 0.05:
                seg_len = max(0.05, _window_end(active, start, duration) - start)
                seg = os.path.join(tmp, f"seg_{index}.wav")
                _segment(audio_path, seg, start, seg_len)
                payload = _call(seg, language_code)
                words += _words_from(payload, start, seg_len, active)
                window_words = _timed_words(payload, start, seg_len) if every_window_timed else None
                if window_words is None:
                    every_window_timed = False
                else:
                    timed += window_words
                metering.record("stt", provider="sarvam", model=_MODEL, audio_seconds=round(seg_len, 2))
                start += seg_len
                index += 1
    except Interrupted:
        raise
    except Exception as exc:  # fail-safe: never break the clip job over the captioner
        log.warning("sarvam: %s transcription failed, using the no-speech path: %s", language_code,
                    type(exc).__name__)
        return None

    timed = [w for w in timed if w.text]
    if every_window_timed and timed:
        timed = _fitted(timed, active, duration)
        log.info("sarvam: %d words with their own timings across %.0fs of %s audio", len(timed), duration, language)
        return Transcript(words=timed, language=language, duration=duration, engine="sarvam", word_timed=True)
    words = [w for w in words if w.text]
    if not words:
        return None
    log.info("sarvam: %d words across %.0fs of %s audio, timed by the phrase (no usable word timings)",
             len(words), duration, language)
    return Transcript(words=words, language=language, duration=duration, engine="sarvam", word_timed=False)
