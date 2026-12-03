"""Word-level transcripts from Deepgram, cached next to the video.

The cache is what makes re-rendering free: changing the caption style or the
moment picker should never pay to transcribe the same file twice. It is tied to
the file's contents, so a new video saved under an old name is not cut and
captioned from the old words, and fetching a link again is not a new video.

English is captioned from Deepgram (or Whisper) and Hindi from Sarvam (sarvam.py), word by word when
Sarvam times each word. Anything else, like music or ambience that Deepgram hears a few stray words in,
goes down the no-speech path instead.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

import httpx

from app import apikeys
from app.config import settings
from app.logging_config import scrub_secrets

from . import languages, metering
from .media import MediaInfo, content_id, run_ffmpeg

log = logging.getLogger(__name__)

_LISTEN_URL = "https://api.deepgram.com/v1/listen"
# Below this a video is not really speech: lyrics, a stray announcement, noise.
_MIN_WORDS_PER_MINUTE = 40
_MIN_MEAN_CONFIDENCE = 0.55


class TranscribeError(RuntimeError):
    """Deepgram rejected the request or could not be reached."""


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
    # Which service produced this. "sarvam" is the Hindi captioner (app/clipper/sarvam.py), with its own speech gate.
    engine: str = "deepgram"
    # Whether every word carries the engine's own start and end (Deepgram, Whisper, Sarvam's word timestamps), rather
    # than a phrase's time spread over its words (Sarvam's chunk timestamps). Only word-timed Hindi gets word captions,
    # word cuts and the sentence edit; phrase-timed Hindi keeps the clean-vlog edit with no word captions. Left unsaid,
    # a Sarvam transcript is phrase-timed: only sarvam.transcribe's word-timestamp path marks one word-timed.
    word_timed: Optional[bool] = None

    def __post_init__(self) -> None:
        if self.word_timed is None:
            self.word_timed = self.engine != "sarvam"

    @property
    def is_english_speech(self) -> bool:
        if self.language and not self.language.lower().startswith("en"):
            return False
        return self._is_speech

    @property
    def is_hindi_speech(self) -> bool:
        """Sarvam only runs when we already want its captions, so words from it mean real speech. Its
        word count and (absent) per-word confidence are not Deepgram's, so the Deepgram heuristic is skipped."""
        return self.engine == "sarvam" and bool(self.words) and self.language.lower() in ("", "hi")

    @property
    def speech_language(self) -> str:
        """The code of the language (app/clipper/languages.py) this is captionable speech in, else ""."""
        from .languages import speech_language

        return speech_language(self)

    @property
    def spoken_language(self) -> str:
        """Empty unless this really is speech: a language detected from lyrics or noise says nothing about the video."""
        if self.engine == "sarvam" and self.words:
            return self.language.lower() or "hi"
        return self.language.lower() if self._is_speech else ""

    @property
    def _is_speech(self) -> bool:
        if not self.words or not math.isfinite(self.duration) or self.duration <= 0:
            return False
        per_minute = len(self.words) / (self.duration / 60)
        confidences = [w.confidence if math.isfinite(w.confidence) else 0.0 for w in self.words]
        confidence = sum(confidences) / len(confidences)
        return per_minute >= _MIN_WORDS_PER_MINUTE and confidence >= _MIN_MEAN_CONFIDENCE


def _clean_float(raw: object, default: float = 0.0, *, strict: bool = False) -> float:
    if raw is None:
        return default
    if isinstance(raw, bool):
        if strict:
            raise TypeError("boolean is not a timestamp")
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        if strict:
            raise
        return default
    return value if math.isfinite(value) else default


def _clean_word(text: object, start_raw: object, end_raw: object, conf_raw: object,
                *, default_conf: float = 0.0, strict: bool = False) -> Optional[Word]:
    cleaned_text = str(text or "").strip()
    start = max(0.0, _clean_float(start_raw, 0.0, strict=strict))
    end = max(start, _clean_float(end_raw, start, strict=strict))
    confidence = min(1.0, max(0.0, _clean_float(conf_raw, default_conf, strict=strict)))
    if not cleaned_text:
        return None
    return Word(text=cleaned_text, start=start, end=end, confidence=confidence)


def parse_response(payload: dict, duration: float) -> Transcript:
    if not isinstance(payload, dict):
        raise TypeError("Deepgram reply must be a JSON object")
    raw_channels = (payload.get("results") or {}).get("channels") or [{}]
    channels = [c for c in raw_channels if isinstance(c, dict)]
    channel = channels[0] if channels else {}
    alts = [a for a in (channel.get("alternatives") or [{}]) if isinstance(a, dict)]
    alternative = alts[0] if alts else {}
    words: list[Word] = []
    for item in alternative.get("words") or []:
        if item is None:
            continue
        word = _clean_word(
            item.get("punctuated_word") or item.get("word"),
            item.get("start"),
            item.get("end"),
            item.get("confidence"),
            default_conf=0.0,
            strict=True,
        )
        if word is not None:
            words.append(word)
    safe_duration = duration if math.isfinite(duration) and duration > 0 else 0.0
    return Transcript(
        words=words,
        language=str(channel.get("detected_language") or ""),
        duration=safe_duration,
    )


def _request(audio_path: str, language: str = "") -> dict:
    """Deepgram's reply for the audio: in ``language`` when it is known, else in the language Deepgram detects."""
    params = {
        "model": settings.deepgram_model,
        "smart_format": "true",
        "punctuate": "true",
        **({"language": language} if language else {"detect_language": "true"}),
    }
    raw_keys = settings.deepgram_api_key
    keys = apikeys.candidates(raw_keys) or [""]
    for index, key in enumerate(keys):
        headers = {"Authorization": f"Token {key}", "Content-Type": "audio/mpeg"}
        try:
            with open(audio_path, "rb") as audio:
                response = httpx.post(
                    _LISTEN_URL, params=params, headers=headers, content=audio,
                    timeout=httpx.Timeout(900, connect=30),
                )
        except httpx.HTTPError as exc:
            raise TranscribeError(f"could not reach Deepgram: {scrub_secrets(str(exc))}") from exc
        if response.status_code not in apikeys.REFUSED_STATUSES:
            if response.status_code == 200:
                apikeys.accept(key)
            break
        # DEEPGRAM_API_KEY may hold a backup key ("key1,key2"): a refused key passes the request to the next.
        apikeys.refuse(key)
        if index + 1 < len(keys):
            log.warning("transcribe: Deepgram refused %s (HTTP %s); trying %s", apikeys.label(key, raw_keys),
                        response.status_code, apikeys.label(keys[index + 1], raw_keys))
    if response.status_code != 200:
        raise TranscribeError(f"Deepgram returned {response.status_code}: {scrub_secrets(response.text[:300])}")
    try:
        return response.json()
    except ValueError as exc:
        raise TranscribeError(f"Deepgram sent an unreadable reply: {scrub_secrets(response.text[:200])!r}") from exc


def _fingerprint(video_path: str) -> dict:
    return {"content": content_id(video_path)}


def _cache_paths(video_path: str, fingerprint: dict) -> tuple[str, str]:
    """Next to the video, or under content/ when the video's folder is read-only."""
    key = hashlib.sha1(f"{video_path}|{fingerprint['content']}".encode()).hexdigest()[:16]
    return f"{video_path}.transcript.json", str(settings.content_path / "transcripts" / f"{key}.json")


def _load_cache(path: str, fingerprint: dict, duration: float) -> Optional[Transcript]:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict) or data.get("source") != fingerprint:
            return None
        engine = str(data.get("engine") or "deepgram")
        # A Sarvam transcript from before Sarvam timed each word was timed by the phrase. With a key to ask again, it
        # is fetched once more, so the source gets word captions; the new cache says which timing it got.
        if engine == "sarvam" and "word_timed" not in data and (settings.sarvam_api_key or "").strip():
            return None
        raw_words = data["words"]
        if not isinstance(raw_words, list):
            return None
        words: list[Word] = []
        for item in raw_words:
            if not isinstance(item, dict):
                return None
            built = _clean_word(
                item.get("text"),
                item.get("start"),
                item.get("end"),
                item.get("confidence", 1.0),
                default_conf=1.0,
            )
            if built is not None:
                words.append(built)
        safe_duration = duration if math.isfinite(duration) and duration > 0 else 0.0
        return Transcript(
            words=words,
            language=str(data.get("language") or ""),
            duration=safe_duration,
            engine=engine,
            word_timed=bool(data.get("word_timed", engine != "sarvam")),
        )
    except (AttributeError, OSError, ValueError, KeyError, TypeError):
        return None


def _write_cache(paths: tuple[str, str], fingerprint: dict, transcript: Transcript) -> None:
    body = {"source": fingerprint, "language": transcript.language, "engine": transcript.engine,
            "word_timed": bool(transcript.word_timed), "words": [asdict(w) for w in transcript.words]}
    for path in paths:
        tmp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as handle:
                json.dump(body, handle)
            os.replace(tmp_path, path)
            return
        except OSError as exc:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            log.warning("transcribe: could not cache at %s: %s", path, exc)


# Below this length a full Deepgram pass is cheap enough that sampling the language first saves nothing.
_SAMPLE_MIN_SEC = 180.0
_SAMPLE_SEC = 20.0
# Where the two samples are taken, as shares of the length: clear of intros and outros.
_SAMPLE_AT = (0.35, 0.65)


def _deepgram(audio_path: str, duration: float, language: str = "") -> Transcript:
    """Deepgram's transcript of the audio, in ``language`` when given (its reply then names no language)."""
    payload = _request(audio_path, language)
    metering.record("stt", provider="deepgram", model=settings.deepgram_model, audio_seconds=round(duration, 2))
    try:
        transcript = parse_response(payload, duration)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise TranscribeError(f"unexpected Deepgram reply: {exc!r}") from exc
    transcript.language = transcript.language or language
    return transcript


def _sample_language(audio_path: str, duration: float) -> str:
    """A language Sarvam transcribes first ("hi", "ta"...) only when two 20-second Deepgram samples are both real
    speech in it, else "".

    One window can land on music, a guest or a code-switched aside, and a wrong "hi" would send an
    English video to Sarvam and lose its captions, so anything short of two clear agreeing samples
    falls through to the full pass, exactly as before.
    """
    heard: list[str] = []
    for index, share in enumerate(_SAMPLE_AT):
        sample = os.path.join(os.path.dirname(audio_path), f"sample_{index}.mp3")
        try:
            run_ffmpeg(["-ss", f"{max(0.0, duration * share - _SAMPLE_SEC / 2):.3f}", "-t", f"{_SAMPLE_SEC:.3f}",
                        "-i", audio_path, "-c", "copy", sample])
            payload = _request(sample)
            metering.record("stt", provider="deepgram", model=settings.deepgram_model, audio_seconds=_SAMPLE_SEC)
            piece = parse_response(payload, _SAMPLE_SEC)
        except TranscribeError as exc:
            # Deepgram itself refused (a revoked key, no credit, a malformed DEEPGRAM_API_KEY such as two keys
            # joined by a comma): say so, because every later Deepgram call fails the same way.
            log.warning("transcribe: no language from the sample: %s", exc)
            return ""
        except Exception as exc:  # the full pass still runs, so a failed sample only costs the saving
            log.info("transcribe: no language from the sample (%s)", type(exc).__name__)
            return ""
        found = languages.heard(piece.language)
        if found is None or not languages.sarvam_code(found.code) or not piece._is_speech:
            return ""
        heard.append(found.code)
    return heard[0] if heard == heard[:1] * len(_SAMPLE_AT) else ""


def transcribe(video_path: str, info: MediaInfo, *, sidecar: bool = True, language_hint: str = "") -> Optional[Transcript]:
    """Return a transcript, or None when there is no audio or no API key.

    ``sidecar=False`` keeps the cache under content/transcripts only, never beside the video: a caller
    that must write nothing outside its own directory (the SaaS seam) points content/ there.

    The engines are tried in the order app/clipper/languages.py gives the language (``Language.stt``): when
    ``language_hint`` names one (or, with Sarvam configured, two Deepgram samples from the middle agree on one Sarvam
    leads for), its routes run first, told the language. Otherwise Whisper (else Deepgram, else local Whisper) detects
    it, and a language another engine ranks above it (Hindi or Tamil: Sarvam) is transcribed again by that one.
    Local Whisper (faster-whisper on this machine, ``whisper_stt.local_available``) is the last route wherever Whisper
    is one. Raises TranscribeError when routes ran and every one of them failed, so the job says so.
    """
    from . import whisper_stt

    if not info.has_audio or not math.isfinite(info.duration) or info.duration <= 0:
        return None
    # Taken first, so a file replaced during the request is not stamped as current.
    fingerprint = _fingerprint(video_path)
    caches = _cache_paths(video_path, fingerprint)
    if not sidecar:
        caches = caches[1:]
    for cache in caches:
        cached = _load_cache(cache, fingerprint, info.duration)
        if cached is not None:
            return cached
    deepgram = bool((settings.deepgram_api_key or "").strip())
    whisper = whisper_stt.available()
    local = whisper_stt.local_available()
    has_sarvam = bool((settings.sarvam_api_key or "").strip())
    known = languages.get(language_hint)
    hint = known.code if known else ""
    if not (deepgram or whisper or local or (has_sarvam and languages.sarvam_code(hint))):
        log.warning("DEEPGRAM_API_KEY not set; treating this video as no-speech")
        return None
    from . import sarvam

    with tempfile.TemporaryDirectory(prefix="clipper-audio-", ignore_cleanup_errors=True) as tmp:
        audio_path = os.path.join(tmp, "audio.mp3")
        with metering.timed("render", stage="extract", output_seconds=round(info.duration, 2)):
            run_ffmpeg(["-i", video_path, "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
                        "-b:a", "48k", audio_path])
        # Each engine for a language code ("" = detect it), or None when its key is missing.
        engines = {
            "sarvam": (lambda code: sarvam.transcribe(audio_path, info.duration,
                                                      language_code=languages.sarvam_code(code)))
            if has_sarvam else None,
            "whisper": (lambda code: whisper_stt.transcribe(audio_path, info.duration, language=code))
            if whisper else None,
            "deepgram": (lambda code: _deepgram(audio_path, info.duration, code)) if deepgram else None,
            # faster-whisper on this machine: no quota, so the last route wherever Whisper is one.
            "local_whisper": (lambda code: whisper_stt.transcribe(audio_path, info.duration, language=code, local=True))
            if local else None,
        }
        tried: set[str] = set()
        failed: list[str] = []  # routes that errored, for the job's note when none is left

        def run(name: str, code: str) -> Optional[Transcript]:
            tried.add(name)
            try:
                got = engines[name](code)
            except TranscribeError as exc:  # the next route, as Sarvam's and Whisper's failures do
                log.warning("transcribe: %s could not transcribe the %s speech: %s", name,
                            languages.label(code) or "", exc)
                failed.append(f"{name}: {exc}")
                return None
            if got is None and name != "sarvam":  # Sarvam's None can be no speech; the others' is a failure
                failed.append(f"{name}: no transcript")
            return got

        transcript: Optional[Transcript] = None
        if has_sarvam and not hint and deepgram and info.duration > _SAMPLE_MIN_SEC:
            hint = _sample_language(audio_path, info.duration)
        # A known language: its routes, best first (languages.Language.stt).
        for name in (languages.BY_CODE[hint].stt if hint else ()):
            if transcript is None and engines[name] is not None:
                transcript = run(name, hint)
        # Otherwise the engine detects the language, as before: Whisper when configured, else Deepgram, else local.
        for name in ("whisper", "deepgram", "local_whisper"):
            if transcript is None and engines[name] is not None and name not in tried:
                transcript = run(name, "")
        if transcript is None:
            if failed:  # never captionless in silence: the job says every route failed
                raise TranscribeError("every speech-to-text route failed (" + "; ".join(failed)[:400] + ")")
            return None
        # It heard a language another engine transcribes better (Hindi or Tamil: Sarvam). Any failure there keeps
        # the first result.
        heard = languages.heard(transcript.language)
        if heard is not None and not transcript.is_english_speech:
            better = next((n for n in heard.stt if engines[n] is not None and n not in tried), None)
            ranked = heard.stt.index(transcript.engine) if transcript.engine in heard.stt else len(heard.stt)
            if better is not None and heard.stt.index(better) < ranked:
                transcript = run(better, heard.code) or transcript
    _write_cache(caches, fingerprint, transcript)
    log.info("transcribe: %d words, language=%s, via=%s",
             len(transcript.words), transcript.language or "?", transcript.engine)
    return transcript
