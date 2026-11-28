"""Caption timing on the Whisper path: the whole timeline's offset, word order, and how far a trimmed word leads.

The recorded case is NASA's "Shedding Light on Black Holes" as Groq's Whisper timed it in a showcase run: every
pause edge came 0.21-0.27s early, so captions led the voice and the clip's cuts clipped the ends of words. The
fixture holds those words and the 10ms speech mask ``sarvam.speech_frames`` finds in the same audio.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import numpy as np
import pytest

from app.clipper import whisper_stt
from app.clipper.transcribe import Word

_FIXTURE = Path(__file__).parent / "fixtures" / "clipper" / "whisper_nasa_narrations.json"


def _recorded(name: str) -> tuple[list[Word], np.ndarray]:
    doc = json.loads(_FIXTURE.read_text(encoding="utf-8"))[name]
    words = [Word(text, start, end) for text, start, end in doc["words"]]
    active = np.zeros(doc["frames"], dtype=bool)
    at, speaking = 0, True
    for length in doc["speech_runs"]:
        active[at:at + length] = speaking
        at, speaking = at + length, not speaking
    return words, active


def _quiet_runs(active, shortest=15):
    runs, i = [], 0
    while i < len(active):
        if not active[i]:
            j = i
            while j < len(active) and not active[j]:
                j += 1
            if j - i >= shortest:
                runs.append((i * 0.01, j * 0.01))
            i = j
        else:
            i += 1
    return runs


def _pause_edges(words, reference, active):
    """(end of the word before, start of the word after) minus the audio's pause edges, for each of Whisper's own
    pauses in ``reference``: the same pairs of words whatever ``words`` has done to their times."""
    runs = _quiet_runs(active)
    ends, starts = [], []
    for k in range(len(reference) - 1):
        e, s = reference[k].end, reference[k + 1].start
        if s - e < 0.2:
            continue
        near = [r for r in runs if r[0] < s + 0.5 and r[1] > e - 0.5]
        if near:
            q0, q1 = min(near, key=lambda r: abs(r[0] - e) + abs(r[1] - s))
            ends.append(words[k].end - q0)
            starts.append(words[k + 1].start - q1)
    return np.array(ends), np.array(starts)


def _mask(seconds, *spans):
    active = np.zeros(int(round(seconds * 100)), dtype=bool)
    for a, b in spans:
        active[int(round(a * 100)):int(round(b * 100))] = True
    return active


# ---------- the recorded narrations ----------

def test_a_timeline_whisper_put_early_is_moved_onto_the_voice():
    words, active = _recorded("black_holes")
    ends, starts = _pause_edges(words, words, active)
    assert np.median(starts) < -0.25 and np.median(ends) < -0.18  # as recorded: captions ahead, word ends clipped
    assert whisper_stt.timing_offset(whisper_stt.in_order(words), active) == pytest.approx(0.22, abs=0.02)
    fitted, shift = whisper_stt.align_to_speech(words, active)
    assert shift == pytest.approx(0.22, abs=0.02)
    ends, starts = _pause_edges(fitted, words, active)
    assert abs(np.median(starts)) <= 0.06 and abs(np.median(ends)) <= 0.03
    assert int((np.abs(starts) > 0.25).sum()) <= 1 and int((np.abs(ends) > 0.25).sum()) == 0  # was 10 and 4
    assert [w.text for w in fitted] == [w.text for w in words]


def test_the_offset_holds_across_the_file_so_half_of_it_predicts_the_other_half():
    words, active = _recorded("black_holes")
    first = whisper_stt.timing_offset(whisper_stt.in_order([w for w in words if w.end < 62.5]), active)
    second = whisper_stt.timing_offset(whisper_stt.in_order([w for w in words if w.start >= 62.5]), active)
    assert first == pytest.approx(0.21, abs=0.02) and second == pytest.approx(0.24, abs=0.02)


def test_a_timeline_already_on_the_voice_is_left_where_it_is():
    words, active = _recorded("eye_on_neptune")
    assert whisper_stt.timing_offset(whisper_stt.in_order(words), active) == 0.0
    fitted, shift = whisper_stt.align_to_speech(words, active)
    assert shift == 0.0
    # This run was saved already fitted, so only its two overlapping words change: put in order, and one of them
    # ("but", pulled back over the pause after "Earth,") then trimmed onto its own sound.
    changed = [(a.text, b.start) for a, b in zip(words, fitted) if (a.start, a.end) != (b.start, b.end)]
    assert [text for text, _ in changed] == ["but", "of"]
    assert dict(changed)["but"] == pytest.approx(42.44)


def test_whisper_words_never_start_inside_the_word_before_them():
    words, _ = _recorded("black_holes")
    assert sum(1 for a, b in zip(words, words[1:]) if b.start < a.end) == 6  # "disk's" began 0.68s before "the" ended
    ordered = whisper_stt.in_order(words)
    assert all(b.start >= a.end for a, b in zip(ordered, ordered[1:]))
    disk = next(i for i, w in enumerate(ordered) if w.text == "disk's")
    assert ordered[disk - 1].text == "the" and ordered[disk].start == ordered[disk - 1].end


# ---------- the rules, on made-up audio ----------

def _early_words(lead):
    """Three sentences with pauses between them, timed ``lead`` seconds early as a whole."""
    spans = [(0.5, 2.0), (2.0, 3.0), (3.6, 4.6), (4.6, 6.0), (6.8, 7.9), (7.9, 9.0), (9.7, 11.0)]
    return [Word(f"w{i}", a - lead, b - lead) for i, (a, b) in enumerate(spans)], \
        _mask(12, (0.5, 3.0), (3.6, 6.0), (6.8, 9.0), (9.7, 11.0))


def test_the_offset_is_the_shift_that_lands_whispers_pauses_on_the_silence():
    words, active = _early_words(0.25)
    assert whisper_stt.timing_offset(words, active) == pytest.approx(0.25, abs=0.02)
    late, active = _early_words(-0.1)
    assert whisper_stt.timing_offset(late, active) == pytest.approx(-0.1, abs=0.02)
    on_time, active = _early_words(0.0)
    assert whisper_stt.timing_offset(on_time, active) == 0.0


def test_no_offset_is_guessed_from_too_little_evidence_or_beyond_the_range():
    words, active = _early_words(0.25)
    assert whisper_stt.timing_offset(words[:4], active) == 0.0  # one pause is not enough to judge a whole file
    assert whisper_stt.timing_offset(words, None) == 0.0
    gapless = [Word(f"w{i}", i * 0.5, i * 0.5 + 0.5) for i in range(20)]
    assert whisper_stt.timing_offset(gapless, _mask(12, (0.0, 4.0), (4.5, 10.0))) == 0.0
    far, active = _early_words(1.2)  # a second out is not a timing offset: leave it to the trim
    assert abs(whisper_stt.timing_offset(far, active)) <= whisper_stt._SHIFT_LATER_SEC


def test_a_shift_never_pushes_words_outside_the_window():
    words = [Word("a", 0.0, 0.4), Word("b", 11.8, 11.95)]
    moved = whisper_stt.shifted(words, 0.3, lowest=0.0, highest=12.0)
    assert moved[0].start == pytest.approx(0.3) and moved[1].end == pytest.approx(12.0)
    assert whisper_stt.shifted(words, 0.0) == words


def test_a_trimmed_word_leads_its_sound_by_a_frame_not_eighty_milliseconds():
    got = whisper_stt.fit_to_speech([Word("so", 1.0, 2.0)], _mask(3, (1.5, 2.0)))
    assert got[0].start == pytest.approx(1.5 - whisper_stt._ONSET_LEAD_SEC) and whisper_stt._ONSET_LEAD_SEC <= 0.04


def test_the_fit_says_what_it_did_so_a_silent_no_op_shows_in_the_log(monkeypatch, caplog):
    from app.clipper import sarvam
    words, active = _early_words(0.25)
    monkeypatch.setattr(sarvam, "speech_frames", lambda path: active)
    with caplog.at_level(logging.INFO, logger="app.clipper.whisper_stt"):
        whisper_stt._fitted(words, "part_0.mp3", 0.0)
    assert "timeline moved +0.25s" in caplog.text
    monkeypatch.setattr(sarvam, "speech_frames", lambda path: None)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="app.clipper.whisper_stt"):
        kept = whisper_stt._fitted([Word("b", 1.0, 2.0), Word("a", 0.5, 1.5)], "part_0.mp3", 0.0)
    assert "Whisper's own" in caplog.text and kept[1].start == 2.0  # still put in order
