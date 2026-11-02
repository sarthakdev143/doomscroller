"""Word-level transcripts from Deepgram, cached next to the video and under content/.

The cache is what makes re-rendering free: changing the caption style or the
moment picker should never pay to transcribe the same file twice. It is tied to
the file's size and the bytes at both ends, so a new video saved under an old name
is not cut and captioned from the old words. Not to its mtime: ingest refreshes that
on every fetch of a link so cleanup keeps the file, which would re-bill every retry.
The copy under content/ is what a moved file or a copy of it finds.

The first release only captions English. Anything else, like music or ambience
that Deepgram hears a few stray words in, goes down the no-speech path instead.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

import httpx

from app.config import settings

from .media import MediaInfo, run_ffmpeg

log = logging.getLogger(__name__)

_LISTEN_URL = "https://api.deepgram.com/v1/listen"
_REFUSED_STATUSES = {401, 402, 403}
# Below this a video is not really speech: lyrics, a stray announcement, noise.
_MIN_WORDS_PER_MINUTE = 40
_MIN_MEAN_CONFIDENCE = 0.55
# Enough words that talk filling only part of a long video is more than a stray announcement.
_MIN_WORDS_IN_PART = 300
# Fewer than this is a line of lyrics or a stray announcement, however clear.
_MIN_WORDS_OF_TALK = 50
# Enough to tell two videos apart without reading all of a 2-hour file.
_FINGERPRINT_BYTES = 1024 * 1024


class TranscribeError(RuntimeError):
    """Deepgram rejected the request or could not be reached."""


class DeepgramRefused(TranscribeError):
    """A bad key or no credit: nothing will work until the owner fixes it."""

    def __init__(self, status: int):
        super().__init__(f"Deepgram refused the key or is out of credit ({status})")


@dataclass(frozen=True)
class Word:
    text: str
    start: float
    end: float
    confidence: float = 1.0


@dataclass
class Transcript:
    words: list[Word] = field(default_factory=list)
    language: str = ""
    duration: float = 0.0

    @property
    def is_speech(self) -> bool:
        """Someone is really talking, in any language."""
        if not self.words or self.duration <= 0:
            return False
        if sum(w.confidence for w in self.words) / len(self.words) < _MIN_MEAN_CONFIDENCE:
            return False
        if len(self.words) / (self.duration / 60) >= _MIN_WORDS_PER_MINUTE:
            return True
        # 30 minutes of talk in a 2-hour video averages too low, but its own minutes sound like talk.
        spoken_minutes = len({int(w.start // 60) for w in self.words})
        return len(self.words) >= _MIN_WORDS_IN_PART and len(self.words) / spoken_minutes >= _MIN_WORDS_PER_MINUTE

    @property
    def may_be_talk(self) -> bool:
        """Too many words to call stray, even when they miss the bar for captions."""
        return len(self.words) >= _MIN_WORDS_OF_TALK

    @property
    def is_english_speech(self) -> bool:
        return self.is_speech and (not self.language or self.language.lower().startswith("en"))


def parse_response(payload: dict, duration: float) -> Transcript:
    channel = ((payload.get("results") or {}).get("channels") or [{}])[0]
    alternative = (channel.get("alternatives") or [{}])[0]
    words = [
        Word(
            text=str(w.get("punctuated_word") or w.get("word") or "").strip(),
            start=float(w.get("start") or 0),
            end=float(w.get("end") or 0),
            confidence=float(w.get("confidence") or 0),
        )
        for w in alternative.get("words") or []
    ]
    return Transcript(
        words=[w for w in words if w.text],
        language=str(channel.get("detected_language") or ""),
        duration=duration,
    )


def _request(audio_path: str) -> dict:
    params = {
        "model": settings.deepgram_model,
        "smart_format": "true",
        "punctuate": "true",
        "detect_language": "true",
    }
    headers = {
        "Authorization": f"Token {settings.deepgram_api_key}",
        "Content-Type": "audio/mpeg",
    }
    try:
        with open(audio_path, "rb") as audio:
            response = httpx.post(
                _LISTEN_URL, params=params, headers=headers, content=audio,
                timeout=httpx.Timeout(900, connect=30),
            )
    except httpx.HTTPError as exc:
        raise TranscribeError(f"could not reach Deepgram: {exc}") from exc
    if response.status_code in _REFUSED_STATUSES:
        log.warning("transcribe: Deepgram said %s: %s", response.status_code, response.text[:300])
        raise DeepgramRefused(response.status_code)
    if response.status_code != 200:
        raise TranscribeError(f"Deepgram returned {response.status_code}: {response.text[:300]}")
    try:
        return response.json()
    except ValueError as exc:
        raise TranscribeError(f"Deepgram sent an unreadable reply: {response.text[:200]!r}") from exc


def _fingerprint(video_path: str) -> dict:
    size = os.stat(video_path).st_size
    digest = hashlib.sha1()
    with open(video_path, "rb") as video:
        digest.update(video.read(_FINGERPRINT_BYTES))
        video.seek(max(0, size - _FINGERPRINT_BYTES))
        digest.update(video.read(_FINGERPRINT_BYTES))
    return {"size": size, "sha1": digest.hexdigest()}


def _cache_paths(video_path: str, fingerprint: dict) -> tuple[str, str]:
    """Next to the video, and under content/ where any copy of the file will look."""
    key = fingerprint["sha1"][:16]
    return f"{video_path}.transcript.json", str(settings.content_path / "transcripts" / f"{fingerprint['size']}_{key}.json")


def _load_cache(path: str, fingerprint: dict, duration: float) -> Optional[Transcript]:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        if data.get("source") != fingerprint:
            return None
        return Transcript(
            words=[Word(**w) for w in data["words"]],
            language=data.get("language", ""),
            duration=duration,
        )
    except (AttributeError, OSError, ValueError, KeyError, TypeError):
        return None


def _write_cache(paths: tuple[str, str], fingerprint: dict, transcript: Transcript) -> None:
    body = {"source": fingerprint, "language": transcript.language,
            "words": [asdict(w) for w in transcript.words]}
    for path in paths:
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(body, handle)
        except OSError as exc:
            log.warning("transcribe: could not cache at %s: %s", path, exc)


def transcribe(video_path: str, info: MediaInfo) -> Optional[Transcript]:
    """Return a transcript, or None when there is no audio or no API key."""
    if not info.has_audio:
        return None
    # Taken first, so a file replaced during the request is not stamped as current.
    fingerprint = _fingerprint(video_path)
    caches = _cache_paths(video_path, fingerprint)
    for cache in caches:
        cached = _load_cache(cache, fingerprint, info.duration)
        if cached is not None:
            return cached
    if not settings.deepgram_api_key:
        log.warning("DEEPGRAM_API_KEY not set; treating this video as no-speech")
        return None
    with tempfile.TemporaryDirectory(prefix="clipper-audio-") as tmp:
        audio_path = os.path.join(tmp, "audio.mp3")
        run_ffmpeg(["-i", video_path, "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
                    "-b:a", "48k", audio_path])
        payload = _request(audio_path)
    try:
        transcript = parse_response(payload, info.duration)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise TranscribeError(f"unexpected Deepgram reply: {exc!r}") from exc
    _write_cache(caches, fingerprint, transcript)
    log.info("transcribe: %d words, language=%s", len(transcript.words), transcript.language or "?")
    return transcript
