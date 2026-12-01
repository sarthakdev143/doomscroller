"""Hindi word captions: Sarvam's per-word timestamps, the fail-safe back to phrase timing, and what a word-timed Hindi
transcript switches on (word captions, the sentence edit, and the stock step, whose Hindi rules are in
tests/test_clipper_hindi_broll.py). No network, no ffmpeg."""
import json
from pathlib import Path

import httpx
import pytest

from app.clipper import edit, moments, produce, sarvam, standalone, whisper_stt
from app.clipper import transcribe as tr
from app.clipper.media import MediaInfo
from app.clipper.moments import Moment
from app.clipper.transcribe import Transcript, Word
from app.config import settings

INFO = MediaInfo(duration=600.0, width=1280, height=720, fps=30.0, has_audio=True)


def _reply(words, *, transcript=None, chunks=True):
    """A saaras:v4 reply with ``timestamp_granularity=word`` (and the older chunk timestamps alongside)."""
    text = transcript if transcript is not None else " ".join(w[0] for w in words)
    body = {"request_id": "r", "transcript": text, "language_code": "hi-IN",
            "words": [{"text": t, "start": s, "end": e} for t, s, e in words]}
    if chunks:
        body["timestamps"] = {"words": [text], "start_time_seconds": [0.0], "end_time_seconds": [5.0]}
    return body


@pytest.fixture(autouse=True)
def _word_mode_on():
    sarvam._word_mode["on"] = True
    yield
    sarvam._word_mode["on"] = True


def test_word_timestamps_land_on_the_source_clock():
    words = sarvam._timed_words(_reply([("नमस्ते", 0.12, 0.6), ("दोस्तों।", 0.7, 1.31)]), offset=25.0, seg_len=25.0)
    assert [(w.text, w.start, w.end) for w in words] == [("नमस्ते", 25.12, 25.6), ("दोस्तों।", 25.7, 26.31)]


def test_a_word_sarvam_could_not_time_is_placed_between_its_neighbours():
    reply = _reply([("एक", 1.0, 1.4), ("दो", None, None), ("तीन", None, None), ("चार", 2.6, 3.0), ("पांच", 3.1, 3.5),
                    ("छह", 3.6, 4.0), ("सात", 4.1, 4.5), ("आठ", 4.6, 5.0), ("नौ", 5.1, 5.5), ("दस", 5.6, 6.0)])
    words = sarvam._timed_words(reply, offset=0.0, seg_len=25.0)
    assert [w.text for w in words][:4] == ["एक", "दो", "तीन", "चार"]
    assert (words[1].start, words[1].end) == (1.4, 2.0) and (words[2].start, words[2].end) == (2.0, 2.6)


@pytest.mark.parametrize("reply", [
    {"transcript": "बिना शब्द", "timestamps": {}},                       # an older API: no word list
    _reply([("एक", None, None), ("दो", None, None), ("तीन", 1.0, 1.2)]),   # mostly untimed
    _reply([("एक", 0.0, 0.3)], transcript="एक दो तीन चार पांच छह"),          # a list cut short
    _reply([("एक", 1.0, 1.0), ("दो", 1.0, 1.0), ("तीन", 1.0, 1.0)]),       # zero-length "timings"
    _reply([("एक", "x", 1.0), ("दो", True, 1.2), ("तीन", float("nan"), 2)]),
    {"words": "एक दो", "transcript": "एक दो"},
    {"words": [["एक", 0, 1]], "transcript": "एक"},
])
def test_a_word_list_not_worth_trusting_is_refused(reply):
    assert sarvam._timed_words(reply, offset=0.0, seg_len=25.0) is None


def test_a_silent_window_is_timed_and_empty():
    assert sarvam._timed_words({"transcript": "", "words": []}, offset=0.0, seg_len=10.0) == []


def _windows(monkeypatch, replies):
    monkeypatch.setattr(settings, "sarvam_api_key", "sk_test")
    monkeypatch.setattr(sarvam, "_segment", lambda *a, **k: None)
    monkeypatch.setattr(sarvam, "speech_frames", lambda path: None)
    queue = iter(replies)
    monkeypatch.setattr(sarvam, "_call", lambda path, language_code: next(queue))


def test_every_window_word_timed_makes_a_word_timed_transcript(monkeypatch):
    _windows(monkeypatch, [_reply([("पहला", 1.0, 1.5), ("वाक्य।", 1.6, 2.2)]), _reply([("दूसरा", 0.4, 0.9)])])
    t = sarvam.transcribe("audio.mp3", duration=50.0)
    assert t.engine == "sarvam" and t.word_timed is True and t.is_hindi_speech
    assert [(w.text, w.start) for w in t.words] == [("पहला", 1.0), ("वाक्य।", 1.6), ("दूसरा", 25.4)]


def test_one_window_without_word_times_keeps_the_phrase_timing_of_before(monkeypatch):
    chunk_only = {"transcript": "दूसरा भाग", "timestamps": {"words": ["दूसरा भाग"], "start_time_seconds": [0.0],
                                                            "end_time_seconds": [4.0]}}
    _windows(monkeypatch, [_reply([("पहला", 1.0, 1.5)]), chunk_only])
    t = sarvam.transcribe("audio.mp3", duration=50.0)
    assert t.word_timed is False and [w.text for w in t.words] == ["पहला", "दूसरा", "भाग"]


def test_the_call_asks_for_word_times_and_stops_asking_once_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "sarvam_api_key", "sk_test")
    wav = tmp_path / "seg.wav"
    wav.write_bytes(b"RIFF")
    sent = []

    def post(url, headers, data, files, timeout):
        sent.append(dict(data))
        if "timestamp_granularity" in data:
            return httpx.Response(400, json={"error": "timestamp_granularity is not supported"})
        return httpx.Response(200, json={"transcript": "ठीक"})

    monkeypatch.setattr(sarvam.httpx, "post", post)
    assert sarvam._call(str(wav), "hi-IN") == {"transcript": "ठीक"}
    assert sent[0]["timestamp_granularity"] == "word" and sent[0]["with_timestamps"] == "true"
    assert "timestamp_granularity" not in sent[1]
    sarvam._call(str(wav), "hi-IN")
    assert len(sent) == 3 and "timestamp_granularity" not in sent[2], "the refusal is remembered"
    assert "sk_test" not in json.dumps(sent)


def test_a_400_about_something_else_never_turns_word_timing_off(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "sarvam_api_key", "sk_test")
    wav = tmp_path / "seg.wav"
    wav.write_bytes(b"RIFF")
    sent = []

    def post(url, headers, data, files, timeout):
        sent.append(dict(data))
        return httpx.Response(400, json={"error": "audio too short"})

    monkeypatch.setattr(sarvam.httpx, "post", post)
    with pytest.raises(RuntimeError, match="400"):
        sarvam._call(str(wav), "hi-IN")
    assert "timestamp_granularity" in sent[0] and "timestamp_granularity" not in sent[1]
    assert sarvam._word_mode["on"] is True, "the next window still asks for word times"


def test_word_timing_is_cached_and_old_phrase_timed_hindi_is_fetched_again(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "sarvam_api_key", "sk_test")
    fingerprint = {"content": "abc"}
    path = tmp_path / "t.json"
    timed = Transcript(words=[Word("नमस्ते", 0.0, 0.5)], language="hi", duration=5.0, engine="sarvam", word_timed=True)
    tr._write_cache((str(path),), fingerprint, timed)
    assert tr._load_cache(str(path), fingerprint, 5.0).word_timed is True
    old = {"source": fingerprint, "language": "hi", "engine": "sarvam", "words": [{"text": "क", "start": 0, "end": 1}]}
    path.write_text(json.dumps(old), encoding="utf-8")
    assert tr._load_cache(str(path), fingerprint, 5.0) is None, "a phrase-timed Hindi cache is asked for again"
    monkeypatch.setattr(settings, "sarvam_api_key", "")
    assert tr._load_cache(str(path), fingerprint, 5.0).word_timed is False, "no key: keep what there is"
    old["engine"] = "deepgram"
    path.write_text(json.dumps(old), encoding="utf-8")
    assert tr._load_cache(str(path), fingerprint, 5.0).word_timed is True


def _seam(monkeypatch, tmp_path, transcript):
    from app.clipper.ingest import SourceVideo

    src = tmp_path / "talk.mp4"
    src.write_bytes(b"v")
    seen = {"produce": [], "pick": []}
    monkeypatch.setattr(standalone, "require_tools", lambda: None)
    monkeypatch.setattr(standalone, "fetch", lambda s: SourceVideo(path=str(src), title="Talk", source="local",
                                                                    source_id="abc"))
    monkeypatch.setattr(standalone, "probe", lambda p: INFO)
    monkeypatch.setattr(standalone, "transcribe", lambda p, i, **k: transcript)
    monkeypatch.setattr(standalone.subtitles, "already_captioned", lambda p, i: False)
    monkeypatch.setattr(standalone, "analyse", lambda p, i: object())
    monkeypatch.setattr(standalone.ai, "available", lambda: False)

    def pick_speech(words, signals, **kw):
        seen["pick"].append(kw)
        return [Moment(words[0].start, words[-1].end, kind="speech", title="Hindi")]

    monkeypatch.setattr(standalone, "pick_speech", pick_speech)
    monkeypatch.setattr(standalone, "pick_visual", lambda *a, **k: [])

    class Plan:
        duration, tail, music = 20.0, 0.0, ""

    def produce_clip(src_, info, signals, moment, words, out_path, **kw):
        seen["produce"].append(kw)
        Path(out_path).write_bytes(b"clip")
        return produce.Produced(plan=Plan(), edit=None)

    monkeypatch.setattr(standalone, "produce_clip", produce_clip)
    monkeypatch.setattr(standalone, "make_thumbnail", lambda path, d: None)
    monkeypatch.setattr(standalone, "write_bundle", lambda clip_path, **kw: None)
    monkeypatch.setattr(standalone, "resolve_sfx_pack", lambda explicit, cache: tmp_path / "cc0")
    return seen


def _hindi(word_timed):
    words = [Word(t, 1.0 + i * 0.4, 1.3 + i * 0.4, 1.0) for i, t in enumerate("यह बहुत अच्छा है। अब देखो".split() * 20)]
    return Transcript(words=words, language="hi", duration=600.0, engine="sarvam", word_timed=word_timed)


def test_word_timed_hindi_gets_word_captions_and_the_sentence_edit(monkeypatch, tmp_path):
    seen = _seam(monkeypatch, tmp_path, _hindi(True))
    result = standalone.clip_to_directory("x", tmp_path / "job", count=1, caption_style="karaoke")
    assert result["clips"][0]["language"] == "hi"
    assert seen["produce"][0]["timed"] is True and seen["produce"][0]["language"] == "hi"
    assert seen["pick"][0]["max_sec"] == 60, "the English pacing, not the 30s clean-vlog cap"


def test_phrase_timed_hindi_keeps_todays_clean_vlog_edit(monkeypatch, tmp_path):
    seen = _seam(monkeypatch, tmp_path, _hindi(False))
    standalone.clip_to_directory("x", tmp_path / "job", count=1)
    assert seen["produce"][0]["timed"] is False
    assert seen["pick"][0]["max_sec"] == 30


def test_the_caption_style_reaches_the_render_settings_and_is_put_back(monkeypatch, tmp_path):
    seen = _seam(monkeypatch, tmp_path, _hindi(True))
    inside = []
    original = standalone.produce_clip

    def spy(*a, **kw):
        inside.append(settings.clip_caption_style)
        return original(*a, **kw)

    monkeypatch.setattr(standalone, "produce_clip", spy)
    before = settings.clip_caption_style
    standalone.clip_to_directory("x", tmp_path / "job", count=1, caption_style="boxed")
    assert inside == ["boxed"] and settings.clip_caption_style == before
    standalone.clip_to_directory("x", tmp_path / "job2", count=1, caption_style="wordart")
    assert inside[-1] == "bold", "an unknown style gets the default"
    assert seen["produce"]


def test_a_word_timed_hindi_clip_reaches_the_stock_step_and_keeps_its_edit(monkeypatch):
    """Hindi used to skip attach_stock. It now goes through it like English; attach_stock itself refuses a Hindi
    cutaway without a confirmed English gloss, as this one (from before glosses) is."""
    from app.clipper.edit import Cutaway, EditPlan
    from app.clipper.ingest import SourceVideo
    from app.clipper.memes import MemeSession

    attached = []
    plan = EditPlan(words=[Word("यह", 1.0, 1.3)], segments=[(1.0, 10.0)],
                    cutaways=[Cutaway(at=2.0, seconds=2.0, query="tea cup", subject="चाय")])

    class Done:
        duration, tail, music = 9.0, 0.0, ""

    # A stand-in for attach_stock that, like the real one, keeps only cutaways it filled (here: none).
    steps = produce.Steps(build_edit=lambda *a, **k: plan,
                          attach_stock=lambda e, s: attached.append(e) or e.cutaways.clear() or [],
                          attach_memes=lambda *a, **k: [], render_moment=lambda *a, **k: Done())
    made = produce.produce_clip(SourceVideo(path="s.mp4", title="t"), INFO, object(), Moment(1.0, 10.0, kind="speech"),
                                [Word("यह", 1.0, 1.3)], "out.mp4", timed=True, language="hi", burned_in=False,
                                stings={}, stock=None, mstock=MemeSession(), warn=lambda m: None, steps=steps)
    assert attached == [plan] and made.edit is plan, "the stock step sees the Hindi edit"
    produce.produce_clip(SourceVideo(path="s.mp4", title="t"), INFO, object(), Moment(1.0, 10.0, kind="speech"),
                         [Word("it", 1.0, 1.3)], "out.mp4", timed=True, language="en", burned_in=False, stings={},
                         stock=None, mstock=MemeSession(), warn=lambda m: None, steps=steps)
    assert len(attached) == 2, "English keeps its B-roll"

    from app.clipper import broll

    monkeypatch.setattr(settings, "pixabay_api_key", "k")
    monkeypatch.setattr(settings, "clip_broll", True)
    monkeypatch.setattr(edit.ai, "available", lambda: True)
    monkeypatch.setattr(edit.ai, "can_see", lambda: True)
    monkeypatch.setattr(broll, "fetch", lambda *a, **k: pytest.fail("a gloss-less Hindi cutaway was searched"))
    real = produce.Steps(build_edit=lambda *a, **k: EditPlan(
        words=[Word("यह", 1.0, 1.3)], segments=[(1.0, 10.0)],
        cutaways=[Cutaway(at=2.0, seconds=2.0, query="tea cup", subject="चाय")]),
        attach_memes=lambda *a, **k: [], render_moment=lambda *a, **k: Done())
    made = produce.produce_clip(SourceVideo(path="s.mp4", title="t"), INFO, object(), Moment(1.0, 10.0, kind="speech"),
                                [Word("यह", 1.0, 1.3)], "out.mp4", timed=True, language="hi", burned_in=False,
                                stings={}, stock=broll.StockSession(), mstock=MemeSession(), warn=lambda m: None,
                                steps=real)
    assert made.edit.cutaways == [] and made.credit == ""


def _timed_hindi(gap_after_danda):
    words, now = [], 0.0
    for sentence in range(8):
        for i in range(9):
            text = "कहा।" if i == 8 else "भाई"
            words.append(Word(text, round(now, 3), round(now + 0.3, 3), 1.0))
            now += 0.3 + (gap_after_danda if i == 8 else 0.05)
    return words


def test_a_danda_with_a_pause_after_it_ends_a_sentence():
    words = _timed_hindi(0.4)
    sentences = moments.build_sentences(words)
    assert len(sentences) == 8 and all(s.text.endswith("कहा।") for s in sentences)
    assert moments.is_punctuated(words)
    assert moments.is_finished("यह सच है।")


def test_a_danda_run_straight_on_is_not_read_as_an_end():
    words = _timed_hindi(0.05)
    assert not moments.is_punctuated(words)
    assert len(moments.build_sentences(words)) < 8


def test_hindi_doubled_words_are_meant_and_marks_tell_words_apart():
    assert not edit._is_stutter(Word("बहुत", 0.0, 0.3), Word("बहुत", 0.35, 0.6))
    assert not edit._is_stutter(Word("धीरे", 0.0, 0.3), Word("धीरे।", 0.35, 0.6))
    assert edit._is_stutter(Word("we", 0.0, 0.2), Word("we", 0.25, 0.4)), "English stutters still go"
    assert edit._token("की") != edit._token("का") and edit._token("की,") == edit._token("की")
    assert edit._token("It's") == "its" and edit._token("40°C") == "40°c"
    assert whisper_stt._norm("की") != whisper_stt._norm("का") and whisper_stt._norm("है।") == "है"
    assert whisper_stt._norm("Don't!") == "dont"
