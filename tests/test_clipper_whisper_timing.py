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

def _speech_cut(words, active):
    """Seconds of speech frames that the clip's cuts (``keep_segments`` at the default pause) would drop."""
    from app.clipper.timeline import keep_segments
    kept = np.zeros(len(active), dtype=bool)
    for a, b in keep_segments(0.0, len(active) * 0.01, words, 0.35):
        kept[int(round(a * 100)):int(round(b * 100))] = True
    return float((active & ~kept).sum()) * 0.01


def test_a_timeline_whisper_put_early_is_moved_onto_the_voice():
    words, active = _recorded("black_holes")
    ends, starts = _pause_edges(words, words, active)
    assert np.median(starts) < -0.25 and np.median(ends) < -0.18  # as recorded: captions ahead, word ends clipped
    assert _speech_cut(words, active) > 2.0  # 2.33s of speech in 15 places, cut at word ends Whisper put early
    assert whisper_stt.timing_offset(whisper_stt.in_order(words), active) == pytest.approx(0.24, abs=0.02)
    fitted, shift = whisper_stt.align_to_speech(words, active)
    assert shift == pytest.approx(0.24, abs=0.02)
    ends, starts = _pause_edges(fitted, words, active)
    assert abs(np.median(starts)) <= 0.06
    assert not [e for e in ends if e < -0.10], "a word still ends before its sound does"
    assert int((np.abs(ends) > 0.25).sum()) == 0 and int((np.abs(starts) > 0.25).sum()) == 1  # were 4 and 10
    # The one start after the mask's onset is "Myth 3": the first 0.24s of that run is the narrator's breath (-40dB,
    # noise-like) and the voice comes in at 65.10s, where Whisper's own time plus the shift puts it. The shift did
    # not make it late, so it is not pulled back over the breath, and the cut drops only that breath.
    myth = next(w for w in fitted if w.text == "Myth" and w.start > 60)
    late = [s for s in starts if s > 0.06]
    assert len(late) == 1 and late[0] == pytest.approx(0.3, abs=0.03) and 65.10 <= myth.start <= 65.16
    assert _speech_cut(fitted, active) == pytest.approx(0.23, abs=0.02)
    assert [w.text for w in fitted] == [w.text for w in words]


def test_the_offset_holds_across_the_file_so_half_of_it_predicts_the_other_half():
    words, active = _recorded("black_holes")
    first = whisper_stt.timing_offset(whisper_stt.in_order([w for w in words if w.end < 62.5]), active)
    second = whisper_stt.timing_offset(whisper_stt.in_order([w for w in words if w.start >= 62.5]), active)
    assert first == pytest.approx(0.21, abs=0.03) and second == pytest.approx(0.25, abs=0.03)


def test_a_timeline_already_on_the_voice_is_not_shifted_and_its_edges_only_move_outward():
    # This run was saved after the old fit, so a zero shift here is weak evidence; what it shows is that nothing
    # moves a word that is already right, while the edges left short of a pause are moved out to it.
    words, active = _recorded("eye_on_neptune")
    assert whisper_stt.timing_offset(whisper_stt.in_order(words), active) == 0.0
    fitted, shift = whisper_stt.align_to_speech(words, active)
    assert shift == 0.0
    ends, starts = _pause_edges(fitted, words, active)
    assert not [e for e in ends if e < -0.10]
    # Unshifted, no start is pulled back: the one after its run's onset ("The", +0.16s) follows a breath-like hiss.
    assert [round(s, 2) for s in starts if s > 0.06] == [0.16]
    assert _speech_cut(words, active) > 0.4 and _speech_cut(fitted, active) < 0.1  # "Neptune," lost 0.3s at a cut
    moved = [(a, b) for a, b in zip(whisper_stt.in_order(words), fitted) if (a.start, a.end) != (b.start, b.end)]
    inward = [b.text for a, b in moved if not (b.start <= a.start and b.end >= a.end)]
    # Ends move out to the pauses ("Neptune," now ends with its sound, 0.48s later), and "but" moves in: putting it in
    # order pulled its start back over the pause after "Earth,", and the trim then put it on its own sound.
    assert [b.text for _, b in moved] == ["seen.", "Neptune,", "pole.", "but"] and inward == ["but"]
    assert all(b.start >= a.end - 1e-9 for a, b in zip(fitted, fitted[1:]))


def test_whisper_words_never_start_inside_the_word_before_them():
    words, _ = _recorded("black_holes")
    assert sum(1 for a, b in zip(words, words[1:]) if b.start < a.end) == 6  # "disk's" began 0.68s before "the" ended
    ordered = whisper_stt.in_order(words)
    assert all(b.start >= a.end for a, b in zip(ordered, ordered[1:]))
    disk = next(i for i, w in enumerate(ordered) if w.text == "disk's")
    assert ordered[disk - 1].text == "the" and ordered[disk].start == ordered[disk - 1].end


# ---------- the rules, on made-up audio ----------

def _early_words(lead, phrases=9):
    """Two-word phrases of 1.6s with 0.6s pauses between them, timed ``lead`` seconds early as a whole."""
    words, spans = [], []
    for n in range(phrases):
        a = 0.5 + n * 2.2
        spans.append((a, a + 1.6))
        words += [Word(f"w{2 * n}", a - lead, a + 0.8 - lead), Word(f"w{2 * n + 1}", a + 0.8 - lead, a + 1.6 - lead)]
    return words, _mask(0.5 + phrases * 2.2 + 1.0, *spans)


def test_the_offset_is_the_shift_that_lands_whispers_pauses_on_the_silence():
    words, active = _early_words(0.25)
    assert whisper_stt.timing_offset(words, active) == pytest.approx(0.25, abs=0.02)
    late, active = _early_words(-0.1)
    assert whisper_stt.timing_offset(late, active) == pytest.approx(-0.1, abs=0.02)
    on_time, active = _early_words(0.0)
    assert whisper_stt.timing_offset(on_time, active) == 0.0


def test_no_offset_is_guessed_from_too_little_evidence_or_halves_that_disagree():
    words, active = _early_words(0.25)
    assert whisper_stt.timing_offset(words[:10], active) == 0.0  # four pauses cannot be split into two judgements
    assert whisper_stt.timing_offset(words, None) == 0.0
    gapless = [Word(f"w{i}", i * 0.5, i * 0.5 + 0.5) for i in range(20)]
    assert whisper_stt.timing_offset(gapless, _mask(12, (0.0, 4.0), (4.5, 10.0))) == 0.0
    # The first half of the file 0.3s early and the second half on time is no single offset: leave it alone.
    early, active = _early_words(0.3)
    on_time, _ = _early_words(0.0)
    assert whisper_stt.timing_offset(early[:10] + on_time[10:], active) == 0.0
    far, active = _early_words(1.2)  # a second out is not a timing offset: leave it to the trim
    assert abs(whisper_stt.timing_offset(far, active)) <= whisper_stt._SHIFT_LATER_SEC


@pytest.mark.parametrize("early_end,stretch", [(0.05, 0.3), (0.05, 0.4), (0.08, 0.35), (0.0, 0.45)])
def test_words_stretched_back_over_a_pause_are_no_offset_so_an_on_time_transcript_stays_on_time(early_end, stretch):
    """Whisper often starts the word after a pause early, over the pause, while every other word is on time. Only the
    start edges move, so the edges disagree and there is no shift: shifting made every on-time word late (review)."""
    words, spans = [], []
    for n in range(10):
        a = 0.5 + n * 2.2
        spans.append((a, a + 1.6))
        for k in range(4):
            start, end = a + k * 0.4, a + (k + 1) * 0.4
            words.append(Word(f"w{n}_{k}", start - (stretch if k == 0 and n else 0.0),
                              end - (early_end if k == 3 else 0.0)))
    active = _mask(0.5 + 10 * 2.2 + 1.0, *spans)
    assert whisper_stt.timing_offset(whisper_stt.in_order(words), active) == 0.0
    fitted, shift = whisper_stt.align_to_speech(words, active)
    middle = [(a.start, b.start) for a, b in zip(words, fitted) if a.text.endswith(("_1", "_2"))]
    assert shift == 0.0 and all(abs(a - b) < 1e-6 for a, b in middle)


def test_long_runs_of_speech_are_fitted_in_well_under_a_second():
    """Finding the run around each word used to walk along it: ~12s a window on 60s runs, ~58s on 300s runs."""
    import time
    active = np.ones(60000, dtype=bool)
    for k in range(1, 10):
        active[k * 6000:k * 6000 + 30] = False
    words = [Word(f"w{i}", i * 0.4, i * 0.4 + 0.4) for i in range(1500)]
    began = time.perf_counter()
    whisper_stt.snap_to_pauses(words, active, shift=0.2)
    whisper_stt.align_to_speech(words, active)
    assert time.perf_counter() - began < 2.0


def test_no_word_is_squeezed_to_nothing_against_the_end_of_the_window():
    moved = whisper_stt.shifted([Word("a", 9.0, 9.5), Word("b", 9.9, 10.2), Word("c", 10.3, 10.6)], 0.3, 0.0, 10.0)
    assert all(w.end - w.start >= whisper_stt._MIN_WORD_SEC - 1e-9 for w in moved[:2])
    assert moved[-1].end <= 10.0 and all(b.start >= a.end - 1e-9 for a, b in zip(moved, moved[1:]))
    fitted, _ = whisper_stt.align_to_speech([Word("x", 0.5, 1.0), Word("y", 5.9, 6.4)], _mask(6, (0.5, 1.0)), end=6.0)
    assert fitted[-1].end <= 6.0 and fitted[-1].end - fitted[-1].start >= whisper_stt._MIN_WORD_SEC - 1e-9


def test_a_word_whisper_timed_short_stays_short_and_never_runs_into_the_next():
    """Review: the edge clamp gave every word under 50ms its minimum, even with no shift and no edge near it, so "a"
    grew into "cat"."""
    words = [Word("so", 1.00, 1.20), Word("a", 1.20, 1.23), Word("cat", 1.23, 1.50)]
    assert whisper_stt.shifted(words, 0.0, lowest=0.0, highest=10.0) == words
    fitted, shift = whisper_stt.align_to_speech(words, _mask(3, (1.0, 1.5)), end=3.0)
    assert shift == 0.0 and fitted[1] == Word("a", 1.20, 1.23)
    assert all(b.start >= a.end - 1e-9 for a, b in zip(fitted, fitted[1:]))
    # Squeezed by the edge, a word gets its length back only up to the next word's start.
    squeezed = whisper_stt.shifted([Word("x", 0.0, 0.2), Word("y", 0.21, 0.5)], -0.18, lowest=0.0, highest=5.0)
    assert squeezed[0].end <= squeezed[1].start


def test_an_edge_left_short_of_a_pause_moves_out_to_it_and_never_past_a_neighbour():
    active = _mask(6, (1.0, 2.0), (3.0, 4.0))
    # After a 0.25s shift: "one" ends 0.3s early, and "two" starts 0.2s late although Whisper had it 0.05s early.
    words = [Word("one", 1.0, 1.7), Word("two", 3.2, 4.0)]
    snapped = whisper_stt.snap_to_pauses(words, active, shift=0.25)
    assert snapped[0].end == pytest.approx(2.0 + whisper_stt._DECAY_SEC)
    assert snapped[1].start == pytest.approx(3.0 - whisper_stt._ONSET_LEAD_SEC)
    # A start Whisper itself put after the speech began is left alone: the speech there is often a breath.
    assert whisper_stt.snap_to_pauses(words, active, shift=0.1)[1].start == 3.2
    assert whisper_stt.snap_to_pauses(words, active)[1].start == 3.2
    # Inside one run of speech there is no pause edge to move to.
    joined = [Word("one", 1.0, 1.5), Word("two", 1.5, 2.0)]
    assert whisper_stt.snap_to_pauses(joined, _mask(3, (1.0, 2.0)), shift=0.25) == joined
    # Never past the neighbour on the other side of the pause.
    close = [Word("one", 1.0, 1.7), Word("two", 1.9, 2.0)]
    assert whisper_stt.snap_to_pauses(close, active)[0].end <= 1.9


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
