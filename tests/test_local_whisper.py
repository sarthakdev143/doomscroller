"""Local Whisper, the last speech-to-text route (faster-whisper on the render machine's CPU): where the registry puts
it, the fallback order and failure notes with fakes, the time cap, and one real transcription of a short clip (slow
tier, run by .github/workflows/local-stt.yml where faster-whisper is installed)."""
from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from app.clipper import languages, metering, transcribe as tr, whisper_stt
from app.clipper.media import MediaInfo
from app.clipper.transcribe import TranscribeError, Transcript, Word
from app.config import settings

INFO = MediaInfo(duration=120.0, width=1280, height=720, fps=30.0, has_audio=True)


def _words(text, per=0.4, count=150):  # 150 words a minute: speech, by Transcript._is_speech
    return [Word(t, i * per, i * per + 0.3, 0.95) for i, t in enumerate((text.split() * count)[:count])]


def test_local_whisper_is_the_last_route_wherever_whisper_is_one_and_proven_nowhere():
    for lang in languages.LANGUAGES:
        assert ("local_whisper" in lang.stt) == ("whisper" in lang.stt), lang.code
        if "local_whisper" in lang.stt:
            assert lang.stt[-1] == "local_whisper", f"{lang.code}: hosted routes first"
        assert "local_whisper" not in lang.proven, f"{lang.code}: its word starts measured ~270ms early"
    for code, text in (("en", "fine words here"), ("es", "hola que tal")):
        got = Transcript(words=_words(text), language=code, duration=60.0, engine="local_whisper")
        assert got.speech_language == code and not languages.word_timed(got), f"{code}: line captions"
        assert "not yet proven" in languages.caption_note(code, got, False)
    hosted = Transcript(words=_words("fine words here"), language="en", duration=60.0, engine="whisper")
    assert languages.word_timed(hosted), "hosted Whisper's English stays word by word"


def test_off_without_a_model_or_the_package(monkeypatch):
    monkeypatch.setattr(settings, "clip_local_stt_model", "")
    assert not whisper_stt.local_available()
    monkeypatch.setattr(settings, "clip_local_stt_model", "large-v3-turbo")
    monkeypatch.setattr(whisper_stt.importlib.util, "find_spec", lambda name: None)
    assert not whisper_stt.local_available()


@pytest.fixture
def video(monkeypatch, tmp_path):
    for name, value in (("deepgram_api_key", "dg"), ("sarvam_api_key", ""), ("clip_stt_provider", ""),
                        ("clip_stt_base_url", ""), ("clip_stt_api_key", "")):
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(whisper_stt, "available", lambda: True)
    monkeypatch.setattr(whisper_stt, "local_available", lambda: True)
    monkeypatch.setattr(tr, "run_ffmpeg", lambda args, **k: Path(args[-1]).write_bytes(b"mp3"))
    monkeypatch.setattr(tr, "_write_cache", lambda *a, **k: None)
    path = tmp_path / "v.mp4"
    path.write_bytes(b"video")
    return str(path)


def _out_of_quota(*a, **k):
    raise TranscribeError("Deepgram returned 402: out of credit")


def test_every_hosted_route_down_falls_to_local_whisper_last(video, monkeypatch):
    order = []

    def whisper(path, duration, language="", local=False):
        order.append(("local" if local else "whisper", language))
        if not local:
            return None  # Groq out of quota: whisper_stt returns None
        return Transcript(words=_words("fine words here"), language="en", duration=duration, engine="local_whisper")

    monkeypatch.setattr(whisper_stt, "transcribe", whisper)
    monkeypatch.setattr(tr, "_request", lambda *a, **k: order.append(("deepgram", "")) or _out_of_quota())
    got = tr.transcribe(video, INFO, sidecar=False)
    assert order == [("whisper", ""), ("deepgram", ""), ("local", "")]
    assert got.engine == "local_whisper" and got.speech_language == "en" and not languages.word_timed(got)

    order.clear()
    got = tr.transcribe(video, INFO, sidecar=False, language_hint="es")
    assert order == [("whisper", "es"), ("deepgram", ""), ("local", "es")], "told the language, as the others are"


def test_a_working_hosted_route_never_starts_local_whisper(video, monkeypatch):
    def whisper(path, duration, language="", local=False):
        assert not local, "local Whisper runs only when every hosted route has failed"
        return Transcript(words=_words("fine words here"), language="en", duration=duration, engine="whisper")

    monkeypatch.setattr(whisper_stt, "transcribe", whisper)
    assert tr.transcribe(video, INFO, sidecar=False).engine == "whisper"


def test_every_route_failing_is_an_error_the_job_reports_not_silence(video, monkeypatch):
    monkeypatch.setattr(whisper_stt, "transcribe", lambda *a, **k: None)
    monkeypatch.setattr(tr, "_request", _out_of_quota)
    with pytest.raises(TranscribeError) as exc:
        tr.transcribe(video, INFO, sidecar=False)
    text = str(exc.value)
    assert "whisper: no transcript" in text and "402" in text and "local_whisper: no transcript" in text


class _Model:
    """faster_whisper.WhisperModel's shape: lazy segments with words, and info.language."""
    loads = 0

    def __init__(self, name, **kw):
        type(self).loads += 1
        assert kw["device"] == "cpu" and kw["compute_type"] == "int8"

    def transcribe(self, path, language=None, word_timestamps=False, beam_size=5, initial_prompt=None):
        assert word_timestamps
        word = types.SimpleNamespace
        segments = (types.SimpleNamespace(text=" Hello, world.", words=[word(word=" Hello", start=0.5, end=0.9),
                                                                        word(word=" world", start=1.0, end=1.4)])
                    for _ in range(3))
        return segments, types.SimpleNamespace(language=language or "en")


@pytest.fixture
def local(monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=_Model))
    monkeypatch.setattr(settings, "clip_local_stt_model", "tiny")
    monkeypatch.setattr(whisper_stt, "local_available", lambda: True)
    monkeypatch.setattr(whisper_stt, "_local_model", None)
    monkeypatch.setattr(whisper_stt, "run_ffmpeg", lambda args, **k: Path(args[-1]).write_bytes(b"mp3"))
    monkeypatch.setattr(whisper_stt, "_fitted", lambda words, *a, **k: words)


def test_local_windows_punctuation_and_metering(local, tmp_path):
    _Model.loads = 0
    with metering.metered() as meter:
        got = whisper_stt.transcribe(str(tmp_path / "a.mp3"), 900.0, local=True)
    assert got.engine == "local_whisper" and got.language == "en" and _Model.loads == 1, "loaded once, two windows"
    assert [w.text for w in got.words[:2]] == ["Hello,", "world."] and got.words[6].start == 600.5
    assert meter.summary()["stt_seconds"] == {"local:tiny": 900.0}


def test_local_gives_up_at_its_time_cap(local, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(whisper_stt, "_LOCAL_MAX_SEC", -1.0)
    with caplog.at_level("WARNING", logger="app.clipper.whisper_stt"):
        assert whisper_stt.transcribe(str(tmp_path / "a.mp3"), 60.0, local=True) is None
    assert "cap" in caplog.text


@pytest.mark.slow
def test_a_real_short_clip_transcribes_on_this_cpu(tmp_path):
    """LibriSpeech 1089-134686-0000 (CC BY 4.0), ~10s: "He hoped there would be stew for dinner, turnips and..."."""
    pytest.importorskip("faster_whisper")
    import httpx

    audio = tmp_path / "stew.flac"
    audio.write_bytes(httpx.get("https://huggingface.co/datasets/Narsil/asr_dummy/resolve/main/1.flac",
                                follow_redirects=True, timeout=60).raise_for_status().content)
    mp3 = tmp_path / "stew.mp3"
    whisper_stt.run_ffmpeg(["-i", str(audio), "-ac", "1", "-ar", "16000", "-b:a", "48k", str(mp3)])
    import subprocess

    duration = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                     str(mp3)], capture_output=True, text=True, check=True,
                                    stdin=subprocess.DEVNULL).stdout)
    previous = settings.clip_local_stt_model
    settings.clip_local_stt_model = previous or "tiny"
    try:
        got = whisper_stt.transcribe(str(mp3), duration, local=True)
    finally:
        settings.clip_local_stt_model = previous
    assert got is not None and got.engine == "local_whisper" and got.language == "en"
    text = " ".join(w.text for w in got.words).lower()
    assert "stew for dinner" in text and "turnips and carrots" in text, text
    assert all(0 <= w.start <= w.end <= duration for w in got.words)
    assert all(a.end <= b.start + 1e-6 for a, b in zip(got.words, got.words[1:])), "words in order"
