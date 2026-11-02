"""Fast tests for the clipper: everything except real rendering."""
import json
import os
import re
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

from app import scheduler
from app.clipper import ai, captions, ingest, job, media, moments, render, timeline, transcribe
from app.clipper.media import Interrupted, MediaError, MediaInfo
from app.clipper.moments import Moment, build_sentences
from app.clipper.signals import Signals, _find_cuts
from app.clipper.transcribe import Transcript, Word
from app.config import settings
from app.db import init_db, session_scope
from app.models import ClipJob, Video, VideoStatus


def setup_module(module):
    init_db()


@pytest.fixture(autouse=True)
def isolated_content(tmp_path, monkeypatch):
    """Keep test clips and transcripts out of the real content directory."""
    monkeypatch.setattr(settings, "content_dir", str(tmp_path / "content"))


def _words(text, start=0.0, gap=0.05, length=0.3):
    out, now = [], start
    for token in text.split():
        out.append(Word(token, now, now + length, 0.99))
        now += length + gap
    return out


def _signals(seconds=120, loud_at=None, cuts=()):
    loudness = np.full(seconds, -40.0)
    motion = np.full(seconds, 0.01)
    if loud_at:
        loudness[loud_at[0]:loud_at[1]] = -10.0
        motion[loud_at[0]:loud_at[1]] = 0.2
    return Signals(
        duration=float(seconds), motion=motion, loudness=loudness,
        brightness=np.full(seconds, 0.5), centroid=np.full(seconds, 0.5),
        centroid_weight=np.ones(seconds), cuts=list(cuts),
    )


INFO = MediaInfo(duration=120.0, width=1280, height=720, fps=30.0, has_audio=True)


# ---------- Timeline ----------
def test_pauses_are_removed_and_short_gaps_kept():
    words = [Word("a", 10.0, 10.5), Word("b", 10.6, 11.0), Word("c", 14.0, 14.5)]
    segments = timeline.keep_segments(10.0, 14.5, words, max_gap=0.35)
    assert len(segments) == 2
    assert segments[0][1] < 12 and segments[1][0] > 13


def test_no_words_keeps_the_whole_span():
    assert timeline.keep_segments(5.0, 10.0, [], 0.35) == [(5.0, 10.0)]


def test_segments_sit_on_the_frame_grid():
    for a, b in timeline.keep_segments(1.013, 4.777, _words("one two three", start=1.1), 0.35):
        assert abs(a * timeline.FPS - round(a * timeline.FPS)) < 1e-6
        assert abs(b * timeline.FPS - round(b * timeline.FPS)) < 1e-6


def test_output_time_maps_across_a_removed_gap():
    segments = [(10.0, 12.0), (20.0, 23.0)]
    assert timeline.output_time(segments, 11.0) == 1.0
    assert timeline.output_time(segments, 15.0) == 2.0  # inside the gap: snaps forward
    assert timeline.output_time(segments, 21.0) == 3.0
    assert timeline.output_time(segments, 99.0) is None


# ---------- Picking moments ----------
def test_sentences_split_on_punctuation_and_long_gaps():
    words = _words("One two. Three four?") + [Word("Later", 50.0, 50.3)]
    assert [s.text for s in build_sentences(words)] == ["One two.", "Three four?", "Later"]


def _long_transcript(sentence_count=30):
    words = []
    now = 10.0
    for index in range(sentence_count):
        batch = _words(f"Sentence number {index} says something rather useful right here.", start=now)
        words += batch
        now = batch[-1].end + 0.2
    return words


def test_ai_sentence_numbers_become_clean_boundaries(monkeypatch):
    words = _long_transcript()
    reply = {"clips": [{"first": 2, "last": 8, "title": "Title #shorts", "hook": "A hook", "score": 90, "why": "good"}]}
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: reply)
    picked = moments.pick_speech(words, _signals(300), count=1)
    sentences = build_sentences(words)
    assert sentences[2].start - 0.1 <= picked[0].start <= sentences[2].start
    assert picked[0].title == "Title"
    assert any(s.end <= picked[0].end <= s.end + 0.1 for s in sentences)


@pytest.mark.parametrize("bad", [
    {"clips": [{"first": 999, "last": 1000}]},
    {"clips": [{"first": "x", "last": 2}]},
    {"clips": "not a list"},
    {"clips": 5},
    {"clips": [{"first": 1e999, "last": 2}]},
    {},
    None,
])
def test_bad_ai_replies_fall_back_to_rules(monkeypatch, bad):
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: bad)
    picked = moments.pick_speech(_long_transcript(), _signals(300), count=2)
    assert picked and all(m.kind == "speech" for m in picked)
    assert all(settings.clip_min_sec <= m.duration for m in picked)


def test_ai_description_and_tags_reach_the_moment(monkeypatch):
    reply = {"clips": [{"first": 2, "last": 8, "title": "T", "hook": "H", "score": 90,
                        "description": "What this is about. #viral", "tags": ["#heat", "climate", ""]}]}
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: reply)
    moment = moments.pick_speech(_long_transcript(), _signals(300), count=1)[0]
    assert moment.description == "What this is about."
    assert moment.tags == ("heat", "climate")


@pytest.mark.parametrize("tags", ["heat", 5, None, {"a": 1}])
def test_bad_tags_are_ignored(tags):
    assert moments.clean_tags(tags) == ()


def test_ai_picks_are_marked_and_rule_based_ones_are_not(monkeypatch):
    words = _long_transcript()
    reply = {"clips": [{"first": 2, "last": 8, "score": 90}]}
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: reply)
    assert moments.pick_speech(words, _signals(300), count=1)[0].by_ai is True
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: None)
    assert moments.pick_speech(words, _signals(300), count=1)[0].by_ai is False


def test_overlong_ai_range_shrinks_to_the_limit(monkeypatch):
    words = _long_transcript(60)
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"clips": [{"first": 0, "last": 59, "score": 50}]})
    picked = moments.pick_speech(words, _signals(600), count=1)
    segments = timeline.keep_segments(picked[0].start, picked[0].end, words, settings.clip_silence_gap_sec)
    assert timeline.total_duration(segments) <= settings.clip_max_sec


def test_overlapping_moments_are_deduped():
    kept = moments._dedupe([Moment(0, 30, score=9), Moment(5, 35, score=8), Moment(40, 70, score=7)], 5)
    assert [m.start for m in kept] == [0, 40]


def test_clips_may_touch_but_not_share_footage():
    assert len(moments._dedupe([Moment(0, 30, score=2), Moment(30, 60, score=1)], 5)) == 2
    assert len(moments._dedupe([Moment(0, 30, score=2), Moment(29, 60, score=1)], 5)) == 1


def test_rule_based_clips_never_repeat_footage(monkeypatch):
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: None)
    picked = moments.pick_speech(_long_transcript(60), _signals(600), count=8)
    assert len(picked) >= 4
    for index, a in enumerate(picked):
        assert not any(moments.clashes(a, b) for b in picked[index + 1:])


def _used_span(words, first, last):
    """An earlier clip of these sentences, with the padding a real one has."""
    sentences = build_sentences(words)
    start, end = moments._bounds(first, last, sentences, 300.0)
    return Moment(start, end, kind="speech")


def _ai_clip(first, last):
    return {"first": first, "last": last, "title": "T", "hook": "H", "score": 80, "why": "good"}


def test_ai_pick_of_used_sentences_is_dropped(monkeypatch):
    words = _long_transcript()
    used = _used_span(words, 2, 8)
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"clips": [_ai_clip(2, 8), _ai_clip(12, 18)]})
    picked = moments.pick_speech(words, _signals(300), count=2, exclude=[used])
    assert len(picked) == 1
    assert not moments.clashes(picked[0], used)


def test_ai_range_stops_short_of_a_used_sentence(monkeypatch):
    words = _long_transcript()
    sentences = build_sentences(words)
    used = _used_span(words, 16, 22)
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"clips": [_ai_clip(8, 20)]})
    picked = moments.pick_speech(words, _signals(300), count=1, exclude=[used])
    assert len(picked) == 1
    assert picked[0].start < sentences[9].start and picked[0].end <= used.start
    assert not moments.clashes(picked[0], used)


def test_short_range_does_not_grow_into_a_used_sentence():
    words = _long_transcript()
    sentences = build_sentences(words)
    used = {s.index for s in sentences if s.index >= 3}
    assert moments._fit_range(0, 0, sentences, words, 300.0, used) is None
    assert moments._fit_range(0, 0, sentences, words, 300.0) is not None


def test_sentence_right_after_an_earlier_clip_is_not_a_clash(monkeypatch):
    words = _long_transcript()
    used = _used_span(words, 2, 8)
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"clips": [_ai_clip(9, 15)]})
    picked = moments.pick_speech(words, _signals(300), count=1, exclude=[used])
    assert len(picked) == 1
    assert not moments.clashes(picked[0], used)


def test_prompt_leaves_out_used_sentences_and_keeps_the_numbers():
    words = _long_transcript()
    sentences = build_sentences(words)
    prompt = moments._speech_prompt(sentences, 2, "x", used={4, 5, 6})
    assert sentences[5].text not in prompt
    assert prompt.count("Already used") == 1
    assert f"[3] {sentences[3].text}" in prompt and f"[7] {sentences[7].text}" in prompt


def test_rule_based_picks_skip_used_sentences(monkeypatch):
    words = _long_transcript()
    used = _used_span(words, 0, 8)
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: None)
    picked = moments.pick_speech(words, _signals(300), count=3, exclude=[used])
    assert picked and all(not moments.clashes(m, used) for m in picked)


def test_all_speech_used_gives_nothing_and_does_not_ask_the_ai(monkeypatch):
    words = _long_transcript()
    used = Moment(0.0, 300.0, kind="speech")
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: pytest.fail("asked the AI with nothing left"))
    assert moments.pick_speech(words, _signals(300), count=3, exclude=[used]) == []


def test_abbreviations_do_not_split_sentences():
    words = _words('We met Dr. Smith at the U.S. embassy on Tuesday and it went well. '
                   'So did I. Did he? She said "stop." J. Smith agreed.')
    assert [s.text for s in build_sentences(words)] == [
        "We met Dr. Smith at the U.S. embassy on Tuesday and it went well.",
        "So did I.", "Did he?", 'She said "stop."', "J. Smith agreed.",
    ]


def _gapped_transcript(gap=40.0):
    """Two passages separated by a long wordless stretch."""
    first = _long_transcript(12)
    second = _long_transcript(12)
    shift = first[-1].end + gap - second[0].start
    return first + [Word(w.text, w.start + shift, w.end + shift, w.confidence) for w in second]


def test_ai_range_cannot_cross_a_long_silence(monkeypatch):
    words = _gapped_transcript()
    sentences = build_sentences(words)
    break_at = next(i for i in range(len(sentences) - 1) if sentences[i + 1].start - sentences[i].end > 30)
    reply = {"clips": [{"first": break_at - 6, "last": break_at + 3, "score": 90}]}
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: reply)
    picked = moments.pick_speech(words, _signals(300), count=1)
    assert picked[0].end <= sentences[break_at].end + 0.2


def test_growing_a_short_range_stops_at_a_long_silence():
    words = _gapped_transcript()
    sentences = build_sentences(words)
    break_at = next(i for i in range(len(sentences) - 1) if sentences[i + 1].start - sentences[i].end > 30)
    assert moments._fit_range(break_at, break_at, sentences, words, 300.0) is None


def test_prompt_marks_long_silences():
    sentences = build_sentences(_gapped_transcript())
    assert "seconds without speech" in moments._speech_prompt(sentences, 2, "x")


def test_non_finite_ai_scores_do_not_corrupt_ranking(monkeypatch):
    words = _long_transcript(40)
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"clips": [
        {"first": 0, "last": 5, "score": 10}, {"first": 10, "last": 15, "score": "NaN"},
        {"first": 20, "last": 25, "score": 95},
    ]})
    picked = moments.pick_speech(words, _signals(300), count=1)
    assert picked[0].score == 95


def test_tiny_island_does_not_keep_a_long_pause():
    words = _words("word " * 40, start=0.0) + [Word("Yes.", 44.4, 44.5)]
    segments = timeline.keep_segments(0.0, 44.6, words, 0.35)
    assert timeline.total_duration(segments) < 16
    first_word_alone = [Word("So", 0.0, 0.05)] + _words("word " * 30, start=40.0)
    assert timeline.total_duration(timeline.keep_segments(0.0, 51.0, first_word_alone, 0.35)) < 13


def test_no_speech_ranking_follows_activity_not_position():
    picked = moments.rank_windows(_signals(300, loud_at=(150, 180)), 1)
    assert 140 <= picked[0].start <= 160


def test_no_speech_windows_do_not_overlap():
    picked = moments.rank_windows(_signals(300, loud_at=(150, 180)), 5)
    assert len(picked) == 5
    assert len(moments._dedupe(picked, 5)) == 5


def test_short_video_becomes_one_clip():
    picked = moments.rank_windows(_signals(10), 3)
    assert len(picked) == 1 and picked[0].end == 10.0


@pytest.mark.parametrize("duration,cuts", [(10.5, [2.25]), (2.5, [2.25]), (16.5, [2.5]), (15.7, [])])
def test_short_fractional_sources_stay_whole(duration, cuts):
    signals = _signals(int(np.ceil(duration)), cuts=cuts)
    signals.duration = duration
    picked = moments.rank_windows(signals, 3)
    assert [(m.start, m.end) for m in picked] == [(0.0, duration)]


@pytest.mark.parametrize("visual_sec,expected", [(58, 58), (90, 59)])
def test_visual_clips_stay_inside_the_length_limits(monkeypatch, visual_sec, expected):
    monkeypatch.setattr(settings, "clip_visual_sec", visual_sec)
    picked = moments.rank_windows(_signals(300, cuts=[100.0, 150.0]), 3)
    assert picked
    assert all(settings.clip_min_sec <= m.duration <= settings.clip_max_sec for m in picked)


def test_no_speech_windows_avoid_earlier_clips():
    used = Moment(140.0, 190.0, kind="visual")
    picked = moments.rank_windows(_signals(300, loud_at=(150, 180)), 3, [used])
    assert len(picked) == 3
    assert all(not moments.clashes(m, used) for m in picked)


def test_snapping_to_a_cut_cannot_pull_a_window_into_an_earlier_clip():
    used = Moment(100.0, 130.0, kind="visual")
    # Everything worth watching sits right after the earlier clip, with a cut just inside it.
    signals = _signals(300, loud_at=(130, 160), cuts=[129.0, 161.0])
    picked = moments.rank_windows(signals, 1, [used])
    assert len(picked) == 1 and not moments.clashes(picked[0], used)
    assert picked[0].start == 130.0


def test_no_speech_runs_out_once_the_whole_video_is_used():
    assert moments.rank_windows(_signals(300), 3, [Moment(0.0, 300.0, kind="visual")]) == []
    assert moments.rank_windows(_signals(10), 3, [Moment(0.0, 10.0, kind="visual")]) == []


def test_new_visual_clips_continue_the_part_numbers(monkeypatch):
    monkeypatch.setattr(ai, "available", lambda: False)
    earlier = [Moment(0.0, 30.0, kind="visual"), Moment(40.0, 70.0, kind="visual")]
    picked = moments.pick_visual("x.mp4", INFO, _signals(300), count=1, title="Film", exclude=earlier)
    assert picked[0].title == "Film - part 3"


def _blank(seconds=7200, brightness=0.0, motion=0.0, loudness=-90.0):
    return Signals(
        duration=float(seconds), motion=np.full(seconds, motion), loudness=np.full(seconds, loudness),
        brightness=np.full(seconds, brightness), centroid=np.full(seconds, 0.5),
        centroid_weight=np.zeros(seconds), cuts=[],
    )


@pytest.mark.parametrize("blank", [
    {"brightness": 0.0},  # black, silent, motionless
    {"brightness": 0.0, "motion": 0.1, "loudness": -10.0},  # a black screen, loud and flickering
    {"brightness": 0.5},  # a frozen slide with no sound
    {"brightness": 0.5, "motion": 0.0002},  # the same, with compression noise
])
def test_nothing_on_screen_gives_no_moments(blank):
    assert moments.rank_windows(_blank(**blank), 5) == []
    assert moments.rank_windows(_blank(10, **blank), 5) == []


@pytest.mark.parametrize("alive", [
    {"brightness": 0.5, "loudness": -20.0},  # a static slide with a voice over it
    {"brightness": 0.5, "motion": 0.05},  # a silent film
])
def test_still_or_silent_alone_is_not_nothing(alive):
    assert moments.rank_windows(_blank(600, **alive), 2)


def test_a_silent_slideshow_is_not_a_frozen_picture():
    slides = _blank(180, brightness=0.5)
    slides.cuts = [float(second) for second in range(5, 180, 5)]
    assert not slides.nothing_to_show(30).any()
    assert len(moments.rank_windows(slides, 3)) == 3


def test_a_scene_change_only_saves_the_windows_it_is_in():
    picture = _blank(300, brightness=0.5)
    picture.cuts = [150.0, 299.9]
    dead = picture.nothing_to_show(30)
    assert dead[0] and dead[120] and not dead[121] and not dead[150] and dead[151]
    assert not dead[-1]


def test_dead_stretches_are_skipped_but_the_rest_still_counts():
    signals = _blank(600, brightness=0.5, motion=0.05, loudness=-20.0)
    signals.brightness[:400] = 0.0
    signals.loudness[:400] = -10.0  # louder than the part worth watching
    picked = moments.rank_windows(signals, 5)
    assert picked and all(m.start >= 370 for m in picked)


def test_ai_is_not_asked_about_a_blank_video(monkeypatch):
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(moments, "_ai_rank_visual", lambda *a, **k: pytest.fail("asked the AI about nothing"))
    assert moments.pick_visual("x.mp4", INFO, _blank(), count=5, title="Dead air") == []


def test_vision_reply_with_bad_candidate_number_is_ignored(monkeypatch):
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(moments, "_ai_rank_visual", lambda *a, **k: {"clips": [
        {"candidate": 99, "title": "x"}, {"candidate": -1, "title": "y"}, {"candidate": 1, "title": "Good", "hook": "Look", "score": 70},
    ]})
    picked = moments.pick_visual("x.mp4", INFO, _signals(120, loud_at=(50, 80)), count=2, title="Film")
    assert picked[0].title == "Good"
    assert all(m.title != "x" and m.title != "y" for m in picked)


def test_vision_picks_are_marked_and_measured_ones_are_not(monkeypatch):
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(moments, "_ai_rank_visual", lambda *a, **k: {"clips": [{"candidate": 1, "title": "Good", "score": 70}]})
    assert moments.pick_visual("x.mp4", INFO, _signals(120), count=1, title="Film")[0].by_ai is True
    monkeypatch.setattr(moments, "_ai_rank_visual", lambda *a, **k: None)
    assert moments.pick_visual("x.mp4", INFO, _signals(120), count=1, title="Film")[0].by_ai is False


def test_visual_path_titles_itself_without_ai(monkeypatch):
    monkeypatch.setattr(ai, "available", lambda: False)
    picked = moments.pick_visual("x.mp4", INFO, _signals(120), count=2, title="Film")
    assert picked[0].title == "Film - part 1"


# ---------- Signals ----------
def test_hard_cut_is_detected_but_steady_motion_is_not():
    diffs = np.full(100, 0.02)
    diffs[50] = 0.5
    assert _find_cuts(diffs) == [12.5]
    assert _find_cuts(np.full(100, 0.2)) == []


def test_dark_seconds_lose_interest():
    signals = _signals(60, loud_at=(10, 20))
    signals.brightness[10:20] = 0.0
    assert signals.interest()[15] < signals.interest()[30]


def test_centre_falls_back_to_middle_without_motion():
    signals = _signals(30)
    signals.centroid_weight[:] = 0
    assert signals.centre_between(0, 10) == 0.5


# ---------- Captions ----------
def test_scraped_text_cannot_inject_ass_tags_or_break_lines():
    ass = captions.build_ass([Word("{\\pos(0,0)}it's", 0.0, 0.5), Word("line\\Nbreak", 0.5, 1.0)], "Bad {tag}", 5.0, "Font")
    events = [line for line in ass.splitlines() if line.startswith("Dialogue")]
    assert not any("pos(0,0)" in event for event in events)
    assert not any("LINE\\NBREAK" in event for event in events)
    assert "IT'S" in ass


def test_every_word_gets_highlighted_once():
    words = _words("one two three four five six")
    ass = captions.build_ass(words, "", 5.0, "Font")
    assert sum(line.startswith("Dialogue: 1") for line in ass.splitlines()) == 6


def test_caption_events_never_overlap():
    words = [Word("End.", 0.0, 0.3), Word("Next", 0.4, 0.8), Word("one.", 0.9, 1.2), Word("Go", 1.3, 1.5)]
    rows = [line.split(",") for line in captions.build_ass(words, "", 5.0, "Font").splitlines() if line.startswith("Dialogue: 1")]
    for current, following in zip(rows, rows[1:]):
        assert captions._seconds(current[2]) <= captions._seconds(following[1])


_BOLD_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
_SAMPLE_TALK = ("Most people completely misunderstand how compound interest works. Governments were warned about "
                "the flooding years ago, and insurance companies quietly stopped writing policies. Temperatures "
                "reached 40 degrees across the Mediterranean. Nobody expected the infrastructure to collapse "
                "so quickly, but internationalization of supply chains made everything fragile. Telecommunications "
                "went first. Then the refrigeration failed.")


def _caption_right_edges(words):
    """Where each highlighted line ends on the 1080 wide canvas, measured with the real font."""
    from PIL import ImageFont
    face = ImageFont.truetype(_BOLD_FONT, 1000)
    height = sum(face.getmetrics())
    edges = []
    for line in captions._caption_events(words, _BOLD_FONT):
        size = int(line.split("\\fs")[1].split("}")[0])
        text = line.split("}", 1)[1]
        for row in text.split("\\N"):
            parts = re.split(r"\{[^}]*\}", row)
            # The highlighted word grows by 12%, so measure it that way.
            plain = "".join(parts)
            grown = 0.0
            if "\\c" in row:
                grown = face.getlength(parts[1]) * 0.12
            width = (face.getlength(plain) + grown) * size / height
            edges.append(540 + width / 2)
    return edges


def test_captions_stay_left_of_the_shorts_buttons():
    if not os.path.exists(_BOLD_FONT):
        pytest.skip("DejaVu not installed")
    edges = _caption_right_edges(_words(_SAMPLE_TALK))
    assert edges and max(edges) <= 960


def test_a_single_very_long_word_also_stays_left_of_the_buttons():
    if not os.path.exists(_BOLD_FONT):
        pytest.skip("DejaVu not installed")
    assert max(_caption_right_edges([Word("Internationalization", 0.0, 1.0)])) <= 960


def test_one_long_word_stays_on_one_line_so_it_does_not_sit_high():
    line = captions._caption_events([Word("Internationalization", 0.0, 1.0)])[0]
    assert "\\N" not in line


def test_hook_keeps_its_own_line_length():
    """Captions moved in from the buttons. The hook sits above them and keeps its layout."""
    ass = captions.build_ass([], "ONE TWO THREE AB", 5.0, "Font")
    assert "\\N" not in next(line for line in ass.splitlines() if line.startswith("Dialogue: 2")), "16 characters fit"


def test_hook_skips_text_the_font_cannot_draw():
    assert "Dialogue: 2" not in captions.build_ass([], "हिंदी हुक", 5.0, "Font")
    assert "Dialogue: 2" in captions.build_ass([], "English hook", 5.0, "Font")


def test_font_family_is_read_from_the_file():
    path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    if not os.path.exists(path):
        pytest.skip("DejaVu not installed")
    assert captions.font_family(path) == "DejaVu Sans"


def test_unreadable_font_falls_back_to_its_file_name(tmp_path):
    bad = tmp_path / "MyFont.ttf"
    bad.write_bytes(b"nope")
    assert captions.font_family(str(bad)) == "MyFont"


def test_long_text_shrinks_to_fit_and_stays_shrunk_after_the_highlight():
    path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    if not os.path.exists(path):
        pytest.skip("DejaVu not installed")
    hook = "Most people completely misunderstand how compound interest works"
    ass = captions.build_ass([Word("A", 0.0, 0.3), Word("Internationalization", 0.3, 1.0)], hook, 5.0, "Font", path)
    hook_line = next(line for line in ass.splitlines() if line.startswith("Dialogue: 2"))
    assert int(hook_line.split("\\fs")[1].split("\\")[0]) < 72
    first_caption = next(line for line in ass.splitlines() if line.startswith("Dialogue: 1"))
    size = first_caption.split("\\fs")[1].split("}")[0]
    assert int(size) < 92
    assert f"{{\\r\\fs{size}}}" in first_caption


def test_missing_font_file_keeps_the_default_size():
    assert captions._fitted_size(["ANY TEXT"], 92, 24, 1.12, "/nope/font.ttf") == 92


# ---------- Render planning ----------
def test_landscape_speech_crops_to_vertical():
    plan = render.plan_clip(Moment(10, 40), _words("a b c", start=11), _signals(), INFO, has_graphics=True)
    assert plan.crop_width == 404 and not plan.use_blur_fill


def test_wide_action_keeps_the_whole_picture():
    signals = _signals()
    signals.centroid[10:40] = np.linspace(0.05, 0.95, 30)
    plan = render.plan_clip(Moment(10, 40, kind="visual"), [], signals, INFO, has_graphics=False)
    assert plan.use_blur_fill


def test_crop_follows_the_subject_per_shot():
    signals = _signals(cuts=[25.0])
    signals.centroid[10:25] = 0.1
    signals.centroid[25:40] = 0.9
    pieces = render._crop_pieces(Moment(10, 40), [(10.0, 40.0)], signals, INFO, 404)
    assert len(pieces) == 2
    assert pieces[0][1] < pieces[1][1]
    assert all(0 <= x <= 1280 - 404 for _, x in pieces)


def test_vertical_source_is_not_cropped():
    vertical = MediaInfo(120.0, 720, 1280, 30.0, True)
    plan = render.plan_clip(Moment(10, 40), [], _signals(), vertical, has_graphics=False)
    assert plan.crop_width == 720
    assert "crop=720" not in render._framing(plan, vertical)


def test_audio_chain_is_absent_when_the_source_is_silent():
    silent = MediaInfo(120.0, 1280, 720, 30.0, False)
    plan = render.plan_clip(Moment(10, 40), [], _signals(), silent, has_graphics=False)
    graph = render.build_filtergraph(plan, silent, 9.0)
    assert "[0:a]" not in graph and "aout" not in graph


def test_graph_has_no_paths_in_it():
    plan = render.plan_clip(Moment(10, 40), [], _signals(), INFO, has_graphics=True)
    assert "ass=clip.ass:fontsdir=fonts" in render.build_filtergraph(plan, INFO, 9.0)


def test_words_at_the_edges_stay_out_of_the_clip():
    words = [Word("tango", 14.10, 14.41), Word("why", 14.41, 14.80), Word("end", 20.0, 20.42), Word("next", 20.42, 20.9)]
    segments = timeline.keep_segments(14.41, 20.42, words, 0.35)
    shifted = render._shift_words(words, segments, 14.41, 20.42)
    assert [w.text for w in shifted] == ["why", "end"]


def test_zoom_and_crop_boundaries_sit_between_frames():
    assert "between(t,0.983,2.983)" in render._zoom_expression([(1.0, 3.0)])
    assert "gte(t,0.983)" in render._piecewise([(0.0, 10.0), (1.0, 20.0)])
    assert "lt(t,0.983)" in render._piecewise([(0.0, 10.0), (1.0, 20.0)])


def test_crop_uses_the_refined_cut_time():
    signals = _signals(cuts=[25.0])
    pieces = render._crop_pieces(Moment(10, 40), [(10.0, 40.0)], signals, INFO, 404, {25.0: 25.133})
    signals.centroid[25:40] = 0.9
    pieces = render._crop_pieces(Moment(10, 40), [(10.0, 40.0)], signals, INFO, 404, {25.0: 25.133})
    assert abs(pieces[1][0] - 15.133) < 1e-6


def test_crop_prefers_the_face_over_the_motion():
    signals = _signals(cuts=[25.0])
    signals.centroid[:] = 0.5
    pieces = render._crop_pieces(Moment(10, 40), [(10.0, 40.0)], signals, INFO, 404, None, {25.0: 0.9})
    assert pieces[0][1] != pieces[1][1]
    assert pieces[1][1] == 876.0  # right edge limit: 1280 - 404
    assert pieces[0][1] == 438.0  # no face in the first shot, so the motion decides


def test_a_found_face_keeps_a_wide_shot_cropped_rather_than_blurred():
    signals = _signals()
    signals.centroid[10:40] = np.linspace(0.05, 0.95, 30)
    assert render.plan_clip(Moment(10, 40, kind="visual"), [], signals, INFO, has_graphics=False).use_blur_fill
    plan = render.plan_clip(Moment(10, 40, kind="visual"), [], signals, INFO, has_graphics=False, faces={10: 0.3})
    assert not plan.use_blur_fill


def test_no_face_in_a_blank_frame():
    from app.clipper import faces
    blank = np.zeros((360, 640), dtype=np.uint8)
    assert faces.speaker_in_pair(blank, blank) is None


def test_unreadable_frames_mean_no_face(monkeypatch):
    from app.clipper import faces

    def broken(*a, **k):
        raise MediaError("no frame")

    monkeypatch.setattr(faces, "read_ffmpeg", broken)
    assert faces.face_centre("x.mp4", 0.0, 5.0, INFO) is None


def test_two_people_are_never_averaged_into_the_gap_between_them(monkeypatch):
    from app.clipper import faces
    picks = iter([(0.2, 5.0), (0.8, 9.0), (0.2, 4.0)])
    monkeypatch.setattr(faces, "_frames_at", lambda *a: (None, None))
    monkeypatch.setattr(faces, "speaker_in_pair", lambda a, b: next(picks))
    assert faces.face_centre("x.mp4", 0.0, 5.0, INFO) == 0.8


def test_the_face_that_moves_is_the_speaker(monkeypatch):
    from app.clipper import faces

    class Boxes:
        def detectMultiScale(self, *a, **k):
            return [(100, 100, 100, 100), (900, 100, 100, 100)]

    monkeypatch.setattr(faces, "_detector", lambda: Boxes())
    first = np.zeros((720, 1280), dtype=np.uint8)
    second = first.copy()
    second[100:230, 900:1000] = 200  # the right-hand person moved
    assert faces.speaker_in_pair(first, second)[0] == pytest.approx(950 / 1280)


def test_a_moving_blur_cannot_beat_a_real_size_difference_at_rest(monkeypatch):
    from app.clipper import faces

    class Boxes:
        def detectMultiScale(self, *a, **k):
            return [(100, 100, 36, 36), (900, 100, 256, 256)]

    monkeypatch.setattr(faces, "_detector", lambda: Boxes())
    still = np.zeros((720, 1280), dtype=np.uint8)
    assert faces.speaker_in_pair(still, still)[0] == pytest.approx(1028 / 1280)


def test_stutters_and_filler_are_marked_for_removal():
    from app.clipper.edit import droppable_indices
    words = _words("so we we don't um know, you know, what it means. You know that it matters.")
    drop = {words[i].text for i in droppable_indices(words)}
    assert "um" in drop and "we" in drop and "know," in drop
    kept = [w.text for i, w in enumerate(words) if i not in droppable_indices(words)]
    assert kept.count("we") == 1
    assert "that" in kept and kept[kept.index("that") - 1] == "know", "'you know that' carries meaning"


def _after_tidying(text):
    from app.clipper.edit import droppable_indices
    words = _words(text)
    drop = droppable_indices(words)
    return " ".join(w.text for i, w in enumerate(words) if i not in drop)


@pytest.mark.parametrize("text", [
    "We need to talk about money. Money is the whole problem.",
    "Fear leads to anger. Anger leads to hate.",
    "It's its own problem.",
    "It was a 50 50 chance.",
    "We flew to Bora Bora today.",
    "Never, never, never give up.",
    "She had had enough of it.",
    "I knew that that was it.",
    "Go! Go! Go!",
    "As you know, the sun is hot.",
    "If you know, you know.",
    "Do you know, John?",
    "Look, I mean it.",
    "Honestly, you know the answer.",
    "That is what I mean, right?",
    "First, kind of blue is my favourite album.",
    "Kind of, yes.",
    "He rushed to the ER. Nobody came.",
    "The bolt is 5 mm wide.",
    "Did you do it? Mhm.",
])
def test_real_words_survive_the_tidy(text):
    assert _after_tidying(text) == text


@pytest.mark.parametrize("text,expected", [
    ("So we we left today.", "So we left today."),
    ("I I think so.", "I think so."),
    ("we were, you know, tired.", "we were, tired."),
    ("it was, I mean, huge.", "it was, huge."),
    ("You know, it matters.", "it matters."),
    ("Um, so we left.", "so we left."),
    ("So um we left.", "So we left."),
    ("Well, mm, maybe not.", "Well, maybe not."),
])
def test_stutters_and_filler_do_go(text, expected):
    assert _after_tidying(text) == expected


def test_cutting_the_next_sentence_does_not_lose_a_word_from_this_one(monkeypatch):
    from app.clipper.edit import build_edit
    text = "We need to talk about money. Money is the whole problem here today. " + " ".join(
        f"Sentence {i} has plenty of useful words about the thing we care about." for i in range(8))
    words = _words(text, start=10.0)
    _edit_reply(monkeypatch, {"keep": [0, 2, 3, 4, 5, 6, 7, 8, 9], "beats": []})
    kept = [w.text for w in build_edit(Moment(10.0, words[-1].end), words).words]
    assert "money." in kept


def test_a_chant_is_not_edited_down_to_nothing(monkeypatch):
    from app.clipper.edit import build_edit
    words = _words("go " * 60, start=10.0)
    _edit_reply(monkeypatch, None)
    edit = build_edit(Moment(10.0, words[-1].end), words)
    assert timeline.total_duration(edit.segments) >= 12


def test_short_tightened_clip_keeps_the_ais_graphics_and_broll(monkeypatch):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, {"keep": [0], "beats": [
        {"sentence": 5, "phrase": "useful words", "text": "USEFUL", "style": "card"}],
        "broll": [{"sentence": 8, "phrase": "useful words", "query": "rain", "seconds": 2.5}]})
    words = _talk()
    edit = build_edit(Moment(10.0, words[-1].end), words)
    assert len(edit.words) == len(words)
    assert [b.text for b in edit.beats] == ["USEFUL"] and [c.query for c in edit.cutaways] == ["rain"]


def test_padding_stays_inside_the_moment():
    words = [Word("why", 14.41, 14.80), Word("end", 20.0, 20.42)]
    segments = timeline.edit_segments(words, [0, 1], 0.12, start=14.41, end=20.42)
    assert segments[0][0] >= 14.40 and segments[-1][1] <= 20.44


def test_the_last_word_gets_room_to_ring_out():
    words = [Word("one", 1.0, 1.3), Word("two", 1.35, 1.7)]
    assert timeline.edit_segments(words, [0, 1], 0.12)[-1][1] == pytest.approx(2.0, abs=1 / 30)


def test_room_after_the_last_word_never_reaches_the_next_one():
    words = [Word("one", 1.0, 1.3), Word("two", 1.45, 1.7)]
    assert timeline.edit_segments(words, [0], 0.12)[-1][1] <= 1.45 + 1 / 30


def test_edit_ends_on_the_last_kept_word_with_room_after_it(monkeypatch):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, None)
    words = _talk()
    last = words[-1]
    edit = build_edit(Moment(10.0, last.end + 0.1), words)
    assert edit.segments[-1][1] == pytest.approx(last.end + 0.3, abs=1 / 30)


def test_room_after_a_moment_stops_short_of_the_next_clips_first_word(monkeypatch):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, None)
    words = _talk()
    next_word = Word("Next", words[-1].end + 0.15, words[-1].end + 0.4, 0.99)
    edit = build_edit(Moment(10.0, words[-1].end + 0.1), words + [next_word])
    assert edit.segments[-1][1] <= next_word.start + 1 / 30
    assert next_word not in edit.words


def test_room_after_a_moment_stops_before_the_next_words_lead_in(monkeypatch):
    """Transcribed word starts run late, so the next word is audible before the time it is given."""
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, None)
    words = _talk()
    next_word = Word("Next", words[-1].end + 0.15, words[-1].end + 0.4, 0.99)
    edit = build_edit(Moment(10.0, words[-1].end + 0.1), words + [next_word])
    assert edit.segments[-1][1] == pytest.approx(next_word.start - timeline.LEAD_IN_SEC, abs=1 / 60)


def test_room_stops_at_the_last_word_when_the_next_ones_lead_in_reaches_it(monkeypatch):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, None)
    words = _talk()
    next_word = Word("Next", words[-1].end + 0.05, words[-1].end + 0.4, 0.99)
    edit = build_edit(Moment(10.0, words[-1].end + 0.05), words + [next_word])
    assert edit.segments[-1][1] == pytest.approx(words[-1].end, abs=1 / 60)


def test_an_edit_that_drops_the_last_sentence_also_stops_before_its_lead_in():
    words = [Word("one", 1.0, 1.3), Word("two", 1.45, 1.7)]
    assert timeline.edit_segments(words, [0], 0.12)[-1][1] == pytest.approx(1.39, abs=1 / 60)


def test_room_after_a_moment_stops_before_the_next_shot(monkeypatch):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, None)
    words = _talk()
    end = words[-1].end + 0.1
    edit = build_edit(Moment(10.0, end), words, next_shot_after=lambda when: end + 0.1)
    assert edit.segments[-1][1] == pytest.approx(end + 0.1, abs=1 / 60)


def test_a_shot_about_to_change_costs_the_room_and_nothing_more(monkeypatch):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, None)
    words = _talk()
    end = words[-1].end + 0.1
    edit = build_edit(Moment(10.0, end), words, next_shot_after=lambda when: end - 2.0)
    assert edit.segments[-1][1] == pytest.approx(end, abs=1 / 60)


def test_a_shot_that_changed_before_the_last_word_ended_costs_no_room(monkeypatch):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, None)
    words = _talk()
    last = words[-1].end
    edit = build_edit(Moment(10.0, last + 0.1), words, next_shot_after=_signals(cuts=[last - 0.2]).next_shot_after)
    assert edit.segments[-1][1] == pytest.approx(last + 0.3, abs=1 / 60)


def _talk_with_its_closing_sentence_dropped(monkeypatch):
    """The AI keeps all but the closing sentence, which starts late enough to leave the room in full."""
    _edit_reply(monkeypatch, {"keep": list(range(11)), "beats": []})
    words = _talk()
    first_dropped = -13
    last_kept = words[first_dropped - 1]
    assert last_kept.text == "today."
    closing = [Word(w.text, w.start + 1.0, w.end + 1.0, w.confidence) for w in words[first_dropped:]]
    return words[:first_dropped] + closing, last_kept.end


def test_room_stops_before_the_next_shot_when_the_closing_sentence_is_dropped(monkeypatch):
    from app.clipper.edit import build_edit
    words, last = _talk_with_its_closing_sentence_dropped(monkeypatch)
    edit = build_edit(Moment(10.0, words[-1].end + 0.1), words, next_shot_after=lambda when: last + 0.2)
    assert edit.words[-1].end == last
    assert edit.segments[-1][1] == pytest.approx(last + 0.2, abs=1 / 60)


def test_a_cut_right_after_the_last_kept_word_leaves_it_the_tail_every_word_gets(monkeypatch):
    from app.clipper.edit import build_edit
    words, last = _talk_with_its_closing_sentence_dropped(monkeypatch)
    edit = build_edit(Moment(10.0, words[-1].end + 0.1), words, next_shot_after=_signals(cuts=[last + 0.05]).next_shot_after)
    assert edit.segments[-1][1] == pytest.approx(last + timeline.TAIL_SEC, abs=1 / 60)


def test_room_is_unchanged_when_the_next_shot_is_past_it(monkeypatch):
    from app.clipper.edit import build_edit
    words, last = _talk_with_its_closing_sentence_dropped(monkeypatch)
    edit = build_edit(Moment(10.0, words[-1].end + 0.1), words, next_shot_after=_signals(cuts=[last + 0.6]).next_shot_after)
    assert edit.segments[-1][1] == pytest.approx(last + timeline.END_TAIL_SEC, abs=1 / 60)


def test_room_goes_by_the_sentences_really_kept_when_the_ai_kept_too_little(monkeypatch):
    """An edit too short to use takes every sentence back, so the shot limit must come from the new last word."""
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, {"keep": [0], "beats": []})
    words = _talk()
    last = words[-1].end
    edit = build_edit(Moment(10.0, last + 0.1), words, next_shot_after=_signals(cuts=[words[20].end, last + 0.35]).next_shot_after)
    assert edit.words[-1].end == last
    assert edit.segments[-1][1] == pytest.approx(last + 0.1, abs=1 / 60)


@pytest.mark.parametrize("when,shot", [(19.0, 19.75), (20.1, 19.75), (20.24, 19.75), (20.26, 29.75), (31.0, float("inf"))])
def test_next_shot_allows_for_the_scan_reporting_a_cut_late_or_early(when, shot):
    assert _signals(cuts=[20.0, 30.0]).next_shot_after(when) == shot


def test_job_keeps_the_room_inside_the_shot_the_moment_ends_on(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    seen = {}

    def fake_edit(moment, words, *, title="", source_end=None, next_shot_after=None):
        seen.update(source_end=source_end, next_shot=next_shot_after(moment.end))
        return None

    monkeypatch.setattr(job, "build_edit", fake_edit)
    monkeypatch.setattr(job, "analyse", lambda path, info: _signals(cuts=[50.0, 90.0]))
    monkeypatch.setattr(job, "pick_visual", lambda *a, **k: [Moment(60, 80, title="Clip", kind="speech")])
    job.clip_source(_source(tmp_path, "next-shot"))
    assert seen == {"source_end": INFO.duration, "next_shot": 89.75}


def test_room_after_a_moment_stops_at_the_end_of_the_source(monkeypatch):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, None)
    words = _talk()
    end = words[-1].end + 0.1
    assert build_edit(Moment(10.0, end), words, source_end=end).segments[-1][1] == pytest.approx(end, abs=1 / 30)


def test_removed_word_always_cuts_even_with_no_pause_around_it():
    words = [Word("one", 1.0, 1.3), Word("um", 1.3, 1.5), Word("two", 1.5, 1.8)]
    segments = timeline.edit_segments(words, [0, 2], 0.12)
    assert len(segments) == 2
    assert segments[0][1] <= 1.3 + 1 / 30 and segments[1][0] >= 1.5 - 1 / 30


def test_nearby_kept_words_stay_joined():
    words = [Word("one", 1.0, 1.3), Word("two", 1.35, 1.7), Word("three", 3.0, 3.3)]
    assert len(timeline.edit_segments(words, [0, 1, 2], 0.12)) == 2


def _edit_reply(monkeypatch, reply):
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: reply)


def _talk():
    text = " ".join(f"Sentence {i} has 40 useful words about the thing we care about today." for i in range(12))
    return _words(text, start=10.0)


def test_edit_keeps_the_chosen_sentences_and_speeds_up(monkeypatch):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, {"keep": [0, 2, 4, 6, 8, 10], "beats": []})
    words = _talk()
    edit = build_edit(Moment(10.0, words[-1].end), words)
    assert len(edit.words) < len(words)
    assert edit.speed == settings.clip_speed
    assert edit.duration < timeline.total_duration(edit.segments)
    assert "Sentence 1 has" not in " ".join(w.text for w in edit.words)


def test_edit_that_guts_the_clip_is_refused(monkeypatch):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, {"keep": [0], "beats": []})
    words = _talk()
    edit = build_edit(Moment(10.0, words[-1].end), words)
    assert len(edit.words) == len(words)


@pytest.mark.parametrize("reply", [None, {}, {"keep": "all"}, {"keep": [999]}, {"keep": [1e999]}, {"beats": 5}])
def test_bad_edit_replies_still_give_a_usable_plan(monkeypatch, reply):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, reply)
    words = _talk()
    edit = build_edit(Moment(10.0, words[-1].end), words)
    assert edit.words and edit.segments and edit.duration > 0


@pytest.mark.parametrize("reply,expected", [
    ({"keep": [0, 1]}, True),
    (None, False),
    ({}, False),
    ({"keep": "all"}, False),
    ({"keep": []}, False),
    ({"keep": [9999]}, False),
    ({"keep": ["x"]}, False),
    ({"keep": [9999, 1]}, True),
])
def test_edit_records_whether_the_ai_really_wrote_it(monkeypatch, reply, expected):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, reply)
    words = _talk()
    assert build_edit(Moment(10.0, words[-1].end), words).ai_used is expected


def test_an_unusable_keep_list_makes_the_whole_edit_plain(monkeypatch):
    from app.clipper.edit import build_edit
    words = _talk()
    _edit_reply(monkeypatch, {"keep": [9999], "broll": [
        {"sentence": 4, "phrase": "useful words", "seconds": 3, "query": "rain"},
    ]})
    edit = build_edit(Moment(10.0, words[-1].end), words)
    assert edit.ai_used is False and edit.cutaways == [] and len(edit.words) == len(words)


def test_graphics_land_on_exact_phrases_and_bad_ones_are_dropped(monkeypatch):
    from app.clipper.edit import STAT, build_edit
    _edit_reply(monkeypatch, {"keep": list(range(12)), "beats": [
        {"sentence": 3, "phrase": "40 useful words", "text": "40", "label": "words", "style": "stat"},
        {"sentence": 6, "phrase": "not in this sentence", "text": "NOPE", "style": "punch"},
        {"sentence": 7, "phrase": "the thing", "text": "x" * 99, "style": "card"},
        {"sentence": 8, "phrase": "the thing", "text": "THING", "style": "explode"},
        {"sentence": "x", "phrase": "the thing", "text": "THING", "style": "punch"},
        "not a dict",
    ]})
    words = _talk()
    edit = build_edit(Moment(10.0, words[-1].end), words)
    assert [(b.text, b.style, b.label) for b in edit.beats] == [("40", STAT, "WORDS")]
    spoken = next(w for w in edit.words if w.start == edit.beats[0].at)
    assert spoken.text == "40"


def test_a_stat_without_a_number_becomes_a_punch(monkeypatch):
    from app.clipper.edit import PUNCH, build_edit
    _edit_reply(monkeypatch, {"keep": list(range(12)), "beats": [
        {"sentence": 3, "phrase": "useful words", "text": "USEFUL", "style": "stat"}]})
    words = _talk()
    beat = build_edit(Moment(10.0, words[-1].end), words).beats[0]
    assert beat.style == PUNCH and beat.text == ""


@pytest.mark.parametrize("text", ["", "BIG WORD", "x" * 99, "🔥"])
def test_a_punch_has_no_text_whatever_the_ai_wrote(monkeypatch, text):
    from app.clipper.edit import PUNCH, build_edit
    _edit_reply(monkeypatch, {"keep": list(range(12)), "beats": [
        {"sentence": 3, "phrase": "useful words", "text": text, "style": "punch"}]})
    words = _talk()
    edit = build_edit(Moment(10.0, words[-1].end), words)
    assert [(b.text, b.style) for b in edit.beats] == [("", PUNCH)]


def test_big_word_text_is_gone_for_good(monkeypatch):
    from app.clipper.edit import _edit_prompt, build_edit
    words = _talk()
    _edit_reply(monkeypatch, {"keep": list(range(12)), "beats": [
        {"sentence": 3, "phrase": "useful words", "text": "BIG", "style": "slam"}]})
    assert "BIG" not in [b.text for b in build_edit(Moment(10.0, words[-1].end), words).beats]
    assert "slam" not in _edit_prompt([], "x")
    assert "Dialogue" not in captions.build_ass([], "", 20.0, "Font", None, [(4.0, "BIG", "slam", "", 1.2)])


@pytest.mark.parametrize("text", ["", "BIG"])
def test_a_punch_draws_nothing_at_all(text):
    ass = captions.build_ass([], "", 20.0, "Font", None, [(4.0, text, "punch", "", 1.2)])
    assert "Dialogue" not in ass, "no text and no dimming"


def test_a_punch_still_flashes_shakes_thuds_and_changes_the_framing():
    from app.clipper.edit import Beat, EditPlan, PUNCH
    edit = EditPlan(words=_words("a b c d", start=11.0), segments=[(11.0, 19.0)], beats=[Beat(15.0, "", PUNCH)])
    shake, flash = render._edit_effects(edit)
    assert "between(t,4.000" in shake and "between(t,3.983" in flash
    assert 4.0 in render.rhythm_points(edit)
    assert any(c.at == 4.0 and c.sound is render.IMPACT for c in render.sound_cues(edit, [0.0]))


def test_graphics_keep_clear_of_the_hook_and_each_other(monkeypatch):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, {"keep": list(range(12)), "beats": [
        {"sentence": s, "phrase": "useful words", "text": "CARD" if s % 2 else "", "style": "card" if s % 2 else "punch"}
        for s in range(12)
    ]})
    words = _talk()
    edit = build_edit(Moment(10.0, words[-1].end), words)
    times = [edit.to_output(b.at) for b in edit.beats]
    assert times and times[0] >= 3.0
    assert all(b - a >= 2.5 for a, b in zip(times, times[1:]))
    assert sum(1 for b in edit.beats if b.style == "card") <= 1


def test_a_punch_never_costs_a_stat_or_the_card():
    from app.clipper.edit import CARD, PUNCH, STAT, Beat, EditPlan, _spaced
    plan = EditPlan(words=[], segments=[(0.0, 25.06)], speed=1.0)
    beats = [Beat(7.14, "", PUNCH), Beat(8.21, "40%", STAT), Beat(14.29, "", PUNCH), Beat(15.36, "BIG TURN", CARD)]
    assert [b.style for b in _spaced(beats, plan)] == [STAT, CARD]


def test_punches_fill_in_around_the_graphics_in_time_order():
    from app.clipper.edit import CARD, PUNCH, STAT, Beat, EditPlan, _spaced
    plan = EditPlan(words=[], segments=[(0.0, 30.0)], speed=1.0)
    # Clear of the stat either side: 3.5 ends with 2.5s to spare, 12.4 starts 2.5s after it ends.
    beats = [Beat(3.5, "", PUNCH), Beat(8.3, "40%", STAT), Beat(12.4, "", PUNCH), Beat(20.0, "BIG TURN", CARD), Beat(21.0, "", PUNCH)]
    kept = _spaced(beats, plan)
    assert [b.at for b in kept] == [3.5, 8.3, 12.4, 20.0]
    assert [b.style for b in kept] == [PUNCH, STAT, PUNCH, CARD]


def test_two_cards_still_mean_one_and_the_hook_still_comes_first():
    from app.clipper.edit import CARD, PUNCH, STAT, Beat, EditPlan, _spaced
    plan = EditPlan(words=[], segments=[(0.0, 30.0)], speed=1.0)
    beats = [Beat(2.9, "40%", STAT), Beat(2.9, "", PUNCH), Beat(8.0, "ONE", CARD), Beat(20.0, "TWO", CARD), Beat(28.5, "40%", STAT)]
    assert [b.text for b in _spaced(beats, plan)] == ["ONE"]


def test_without_ai_numbers_still_get_graphics(monkeypatch):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, None)
    words = _talk()
    assert build_edit(Moment(10.0, words[-1].end), words).beats


def _video(video_id=1, duration=10, files=None, name="Ana"):
    return {"id": video_id, "duration": duration, "url": f"https://pexels.com/video/{video_id}", "user": {"name": name},
            "video_files": files if files is not None else [
                {"file_type": "video/mp4", "width": 1080, "height": 1920, "link": "https://cdn/1080.mp4"},
                {"file_type": "video/mp4", "width": 360, "height": 640, "link": "https://cdn/360.mp4"},
            ]}


def test_stock_file_choice_wants_portrait_mp4_near_full_hd():
    from app.clipper import broll
    assert broll.best_file(_video())["link"] == "https://cdn/1080.mp4"
    landscape = _video(files=[{"file_type": "video/mp4", "width": 1920, "height": 1080, "link": "x"}])
    assert broll.best_file(landscape) is None
    hls = _video(files=[{"file_type": "application/x-mpegURL", "width": 1080, "height": 1920, "link": "x"}])
    assert broll.best_file(hls) is None
    tiny = _video(files=[{"file_type": "video/mp4", "width": 360, "height": 640, "link": "x"}])
    assert broll.best_file(tiny) is None
    assert broll.best_file({"video_files": ["junk", {"file_type": "video/mp4"}]}) is None


def _stock(monkeypatch, videos):
    from app.clipper import broll
    monkeypatch.setattr(settings, "pexels_api_key", "key")
    monkeypatch.setattr(broll, "search", lambda query: broll._pexels_candidates(videos))
    monkeypatch.setattr(broll, "_playable", lambda path, seconds: True)
    downloads = []

    def fake_download(link, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"v" * 2000)
        downloads.append(link)

    monkeypatch.setattr(broll, "_download", fake_download)
    return downloads


def test_stock_clip_is_long_enough_and_not_a_repeat(monkeypatch):
    from app.clipper import broll
    _stock(monkeypatch, [_video(1, duration=1), _video(2, duration=10), _video(3, duration=10)])
    clip = broll.fetch("rain", 3.0, exclude={"2"})
    assert clip.video_id == "3" and clip.author == "Ana" and os.path.exists(clip.path)


def test_stock_clip_is_only_downloaded_once(monkeypatch):
    from app.clipper import broll
    downloads = _stock(monkeypatch, [_video(7)])
    broll.fetch("rain", 3.0)
    broll.fetch("rain", 3.0)
    assert len(downloads) == 1


def test_bad_cached_clip_is_thrown_away_and_replaced(monkeypatch):
    from app.clipper import broll
    downloads = _stock(monkeypatch, [_video(11)])
    bad = settings.content_path / "broll" / "11.mp4"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"<html>")
    os.utime(bad, (1000, 1000))
    verdicts = iter([False, True])
    monkeypatch.setattr(broll, "_playable", lambda path, seconds: next(verdicts))
    assert broll.fetch("rain", 3.0).video_id == "11"
    assert len(downloads) == 1


def test_bad_cached_file_does_not_renew_its_own_expiry(monkeypatch):
    from app.clipper import broll
    _stock(monkeypatch, [_video(12, duration=10)])
    bad = settings.content_path / "broll" / "12.mp4"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"<html>")
    monkeypatch.setattr(broll, "_playable", lambda path, seconds: False)
    with pytest.raises(broll.DownloadsFailed):
        broll.fetch("rain", 3.0)
    assert not bad.exists()


def test_download_that_will_not_play_moves_on_to_the_next(monkeypatch):
    from app.clipper import broll
    _stock(monkeypatch, [_video(13), _video(14)])
    verdicts = iter([False, True])
    monkeypatch.setattr(broll, "_playable", lambda path, seconds: next(verdicts))
    assert broll.fetch("rain", 3.0).video_id == "14"
    assert not (settings.content_path / "broll" / "13.mp4").exists()


def test_dead_cdn_gives_up_quickly(monkeypatch):
    from app.clipper import broll
    _stock(monkeypatch, [_video(i) for i in range(20, 35)])
    attempts = []

    def dead(link, path):
        attempts.append(link)
        raise broll.StockError("503")

    monkeypatch.setattr(broll, "_download", dead)
    with pytest.raises(broll.DownloadsFailed):
        broll.fetch("rain", 3.0)
    assert len(attempts) == 2


def test_odd_values_in_a_stock_reply_only_cost_that_result(monkeypatch):
    from app.clipper import broll
    assert broll.best_file({"video_files": 5}) is None
    assert broll.best_file({"video_files": [{"file_type": "video/mp4", "width": "1080", "height": "1920", "link": "x"}]}) is None


def test_failed_download_tries_the_next_result(monkeypatch):
    from app.clipper import broll
    downloads = _stock(monkeypatch, [_video(8), _video(9)])
    good = broll._download

    def flaky(link, path):
        if "/8" in str(path):
            raise broll.StockError("dropped")
        good(link, path)

    monkeypatch.setattr(broll, "_download", flaky)
    assert broll.fetch("rain", 3.0).video_id == "9"
    assert downloads


@pytest.mark.parametrize("videos", [[], ["junk"], [{"id": 1, "duration": "x"}], [_video(1, files=[])], [_video(0)]])
def test_unusable_results_mean_no_clip(monkeypatch, videos):
    from app.clipper import broll
    _stock(monkeypatch, videos)
    assert broll.fetch("rain", 3.0) is None


class _Reply:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


@pytest.mark.parametrize("reply,error", [
    (_Reply(429), "RateLimited"), (_Reply(401), "StockError"), (_Reply(200), "StockError"), (_Reply(200, []), "StockError"),
])
def test_search_failures_are_typed(monkeypatch, reply, error):
    from app.clipper import broll
    monkeypatch.setattr(settings, "pexels_api_key", "key")
    monkeypatch.setattr(broll.httpx, "get", lambda *a, **k: reply)
    with pytest.raises(getattr(broll, error)):
        broll.search("rain")


@pytest.mark.parametrize("status", [401, 403])
def test_refused_key_is_reported_as_such(monkeypatch, status):
    from app.clipper import broll
    monkeypatch.setattr(settings, "pexels_api_key", "key")
    monkeypatch.setattr(broll.httpx, "get", lambda *a, **k: _Reply(status))
    with pytest.raises(broll.BadKey):
        broll.search("rain")


def test_pasted_curly_quote_in_the_key_gets_a_clear_message(monkeypatch):
    from app.clipper import broll
    monkeypatch.setattr(settings, "pexels_api_key", "key")

    def encode_error(*a, **k):
        "\u201ckey".encode("ascii")

    monkeypatch.setattr(broll.httpx, "get", encode_error)
    with pytest.raises(broll.BadKey, match="paste it again"):
        broll.search("rain")


def test_search_asks_for_portrait_with_the_key(monkeypatch):
    from app.clipper import broll
    seen = {}

    def fake(url, params, headers, timeout):
        seen.update(url=url, params=params, headers=headers)
        return _Reply(200, {"videos": [_video()]})

    monkeypatch.setattr(settings, "pexels_api_key", "secret")
    monkeypatch.setattr(broll.httpx, "get", fake)
    assert broll.search("flooded street")[0].video_id == "1"
    assert seen["params"]["orientation"] == "portrait" and seen["headers"]["Authorization"] == "secret"


def _pixabay_hit(hit_id=7, large_size=50_000_000, duration=12):
    return {"id": hit_id, "pageURL": f"https://pixabay.com/videos/x-{hit_id}/", "duration": duration, "user": "Bea",
            "videos": {
                "large": {"url": "https://cdn.pixabay.com/large.mp4", "width": 3840, "height": 2160, "size": large_size},
                "medium": {"url": "https://cdn.pixabay.com/medium.mp4", "width": 1920, "height": 1080, "size": 9_000_000},
                "small": {"url": "https://cdn.pixabay.com/small.mp4", "width": 1280, "height": 720, "size": 4_000_000},
                "tiny": {"url": "https://cdn.pixabay.com/tiny.mp4", "width": 960, "height": 540, "size": 1_000_000},
            }}


def test_pixabay_prefers_4k_unless_it_is_huge():
    from app.clipper import broll
    assert broll.best_rendition(_pixabay_hit())["height"] == 2160
    assert broll.best_rendition(_pixabay_hit(large_size=900_000_000))["height"] == 1080
    empty_large = _pixabay_hit()
    empty_large["videos"]["large"] = {"url": "", "width": 0, "height": 0, "size": 0}
    assert broll.best_rendition(empty_large)["height"] == 1080


def test_pixabay_skips_files_too_small_to_crop():
    from app.clipper import broll
    assert broll.best_rendition({"videos": {"tiny": {"url": "x", "height": 540, "size": 1}}}) is None
    assert broll.best_rendition({"videos": "junk"}) is None
    assert broll.best_rendition({}) is None


def test_pixabay_results_become_candidates_with_the_download_flag(monkeypatch):
    from app.clipper import broll
    found = broll._pixabay_candidates([_pixabay_hit(), "junk", {"id": 2}, {"videos": {}}])
    assert len(found) == 1
    assert found[0].video_id == "pixabay-7" and found[0].provider == "Pixabay" and found[0].author == "Bea"
    assert found[0].link == "https://cdn.pixabay.com/large.mp4?download=1"
    assert broll._with_download_flag("https://x/a.mp4?token=1") == "https://x/a.mp4?token=1&download=1"


def test_pixabay_search_sends_the_key_and_asks_for_real_footage(monkeypatch):
    from app.clipper import broll
    seen = {}

    def fake(url, params, headers, timeout):
        seen.update(url=url, params=params)
        return _Reply(200, {"hits": [_pixabay_hit()]})

    monkeypatch.setattr(settings, "pexels_api_key", "")
    monkeypatch.setattr(settings, "pixabay_api_key", "secret")
    monkeypatch.setattr(broll.httpx, "get", fake)
    assert broll.search("flooded street")[0].provider == "Pixabay"
    assert seen["url"].startswith("https://pixabay.com/api/videos")
    assert seen["params"]["key"] == "secret" and seen["params"]["video_type"] == "film"


def test_pexels_key_wins_when_both_are_set(monkeypatch):
    from app.clipper import broll
    monkeypatch.setattr(settings, "pixabay_api_key", "b")
    monkeypatch.setattr(settings, "pexels_api_key", "a")
    assert broll.provider() == "Pexels"
    monkeypatch.setattr(settings, "pexels_api_key", "")
    assert broll.provider() == "Pixabay"
    monkeypatch.setattr(settings, "pixabay_api_key", "")
    assert broll.provider() is None and not broll.available()


def test_searches_are_cached_for_a_day_as_pixabay_requires(monkeypatch):
    from app.clipper import broll
    calls = []

    def fake(url, params, headers, timeout):
        calls.append(params["q"])
        return _Reply(200, {"hits": [_pixabay_hit()]})

    monkeypatch.setattr(settings, "pexels_api_key", "")
    monkeypatch.setattr(settings, "pixabay_api_key", "secret")
    monkeypatch.setattr(broll.httpx, "get", fake)
    broll.search("rain")
    broll.search("RAIN")
    assert calls == ["rain"]
    broll.search("snow")
    assert calls == ["rain", "snow"]
    later = broll.time.time() + 25 * 3600
    monkeypatch.setattr(broll.time, "time", lambda: later)
    broll.search("rain")
    assert calls == ["rain", "snow", "rain"]


def test_failed_search_is_not_cached(monkeypatch):
    from app.clipper import broll
    replies = iter([_Reply(500), _Reply(200, {"hits": [_pixabay_hit()]})])
    monkeypatch.setattr(settings, "pexels_api_key", "")
    monkeypatch.setattr(settings, "pixabay_api_key", "secret")
    monkeypatch.setattr(broll.httpx, "get", lambda *a, **k: next(replies))
    with pytest.raises(broll.StockError):
        broll.search("rain")
    assert broll.search("rain")


@pytest.mark.parametrize("failure", [
    "reply", "connection",
])
def test_pixabay_key_never_reaches_an_error_message(monkeypatch, failure):
    from app.clipper import broll
    monkeypatch.setattr(settings, "pexels_api_key", "")
    monkeypatch.setattr(settings, "pixabay_api_key", "topsecret")

    def fake(*a, **k):
        if failure == "connection":
            raise broll.httpx.ConnectError("failed https://pixabay.com/api/videos/?key=topsecret")
        return _Reply(400)

    monkeypatch.setattr(broll.httpx, "get", fake)
    with pytest.raises(broll.StockError) as caught:
        broll.search("rain")
    assert "topsecret" not in str(caught.value)


def test_request_urls_with_the_key_are_kept_out_of_the_logs(monkeypatch):
    """Over a real connection, because httpx writes the whole URL, key included, at INFO."""
    import http.server
    import json
    import logging
    import threading

    from app.clipper import broll

    class Library(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = json.dumps({"hits": []}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class Collect(logging.Handler):
        def __init__(self):
            super().__init__(logging.DEBUG)
            self.lines = []

        def emit(self, record):
            self.lines.append(record.getMessage())

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Library)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    collect = Collect()
    root, client = logging.getLogger(), logging.getLogger("httpx")
    level_root, level_client = root.level, client.level
    root.addHandler(collect)
    root.setLevel(logging.DEBUG)
    try:
        monkeypatch.setattr(settings, "pexels_api_key", "")
        monkeypatch.setattr(settings, "pixabay_api_key", "topsecret")
        monkeypatch.setattr(broll, "_PIXABAY_URL", f"http://127.0.0.1:{server.server_address[1]}/api/videos/")
        broll.search("rain")
        assert not [line for line in collect.lines if "topsecret" in line]

        # Without the guard the key really is written, so the check above means something.
        client.setLevel(logging.INFO)
        broll.search("snow")
        assert [line for line in collect.lines if "topsecret" in line]
    finally:
        root.removeHandler(collect)
        root.setLevel(level_root)
        client.setLevel(level_client)
        server.shutdown()
        server.server_close()


def test_wrong_pixabay_key_stops_the_job_with_a_clear_message(monkeypatch):
    from app.clipper import broll
    monkeypatch.setattr(settings, "pexels_api_key", "")
    monkeypatch.setattr(settings, "pixabay_api_key", "wrong")
    monkeypatch.setattr(broll.httpx, "get", lambda *a, **k: _Reply(400))
    with pytest.raises(broll.BadKey, match="Pixabay refused"):
        broll.search("rain")


def test_pixabay_footage_is_fetched_and_credited(monkeypatch):
    from app.clipper import broll
    monkeypatch.setattr(settings, "pexels_api_key", "")
    monkeypatch.setattr(settings, "pixabay_api_key", "secret")
    monkeypatch.setattr(broll.httpx, "get", lambda *a, **k: _Reply(200, {"hits": [_pixabay_hit()]}))
    monkeypatch.setattr(broll, "_playable", lambda path, seconds: True)
    links = []

    def deliver(link, path):
        links.append(link)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"v" * 2000)

    monkeypatch.setattr(broll, "_download", deliver)
    clip = broll.fetch("rain", 3.0)
    assert clip.provider == "Pixabay" and clip.path.endswith("pixabay-7.mp4")
    assert links == ["https://cdn.pixabay.com/large.mp4?download=1"]
    assert broll.credit_line([clip.author], clip.provider) == "Stock video from Pixabay: Bea."


def test_interrupted_download_leaves_nothing_in_the_cache(tmp_path, monkeypatch):
    from app.clipper import broll

    class Stream:
        status_code = 200
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            return False
        def iter_bytes(self):
            yield b"partial"
            raise broll.httpx.ReadError("dropped")

    monkeypatch.setattr(broll.httpx, "stream", lambda *a, **k: Stream())
    target = tmp_path / "broll" / "1.mp4"
    with pytest.raises(broll.StockError):
        broll._download("https://cdn/x.mp4", target)
    assert not target.exists() and not list(target.parent.iterdir())


def _broll_reply(*shots):
    return {"keep": list(range(12)), "beats": [], "broll": [
        {"sentence": s, "phrase": "useful words", "query": q, "seconds": 2.5} for s, q in shots]}


def test_ai_broll_lands_on_kept_words_inside_the_limits(monkeypatch):
    from app.clipper.edit import attach_stock, build_edit
    _all_stock_found(monkeypatch)
    _edit_reply(monkeypatch, _broll_reply((2, "flooded street"), (2, "too close"), (5, "dry earth"), (11, "too late")))
    words = _talk()
    edit = build_edit(Moment(10.0, words[-1].end), words)
    attach_stock(edit)
    assert edit.cutaways
    times = [edit.to_output(c.at) for c in edit.cutaways]
    assert times[0] >= 2.5
    for cutaway, when in zip(edit.cutaways, times):
        assert 1.5 <= cutaway.seconds <= 3.2
        assert when + cutaway.seconds <= edit.duration - 1.5
    assert sum(c.seconds for c in edit.cutaways) <= edit.duration * 0.45
    assert "too close" not in [c.query for c in edit.cutaways]


def _lookups(monkeypatch, *missing):
    """Stock that has everything but the named searches, and a record of what was asked for."""
    from app.clipper import broll
    monkeypatch.setattr(settings, "pexels_api_key", "key")
    asked = []

    def fetch(query, seconds, exclude=(), choose=None):
        asked.append(query)
        return None if query in missing else broll.StockClip(query, f"/x/{query}.mp4", 10.0, offset=0.4)

    monkeypatch.setattr(broll, "fetch", fetch)
    return asked


def _shots(*shots, seconds=2.5, duration=30.0):
    from app.clipper.edit import Cutaway, EditPlan
    return EditPlan(words=[], segments=[(0.0, duration)], speed=1.0, cutaways=[Cutaway(at, seconds, q) for at, q in shots])


def test_a_shot_with_no_footage_frees_its_slot(monkeypatch):
    from app.clipper.edit import attach_stock
    asked = _lookups(monkeypatch, "a")
    plan = _shots((4.0, "a"), (5.0, "b"))
    attach_stock(plan)
    assert asked == ["a", "b"] and [c.query for c in plan.cutaways] == ["b"]


def test_a_shot_too_close_to_real_footage_costs_no_search(monkeypatch):
    from app.clipper.edit import attach_stock
    asked = _lookups(monkeypatch)
    plan = _shots((4.0, "a"), (5.0, "b"), (7.7, "c"))
    attach_stock(plan)
    assert asked == ["a", "c"] and [c.query for c in plan.cutaways] == ["a", "c"]


def test_a_shot_over_the_allowance_costs_no_search(monkeypatch):
    from app.clipper.edit import attach_stock
    asked = _lookups(monkeypatch)
    plan = _shots((4.0, "a"), (9.0, "b"), (14.0, "c"), (19.0, "d"), duration=20.0, seconds=3.2)
    attach_stock(plan)
    assert asked == ["a", "b"] and sum(c.seconds for c in plan.cutaways) <= 20.0 * 0.45


def test_missing_footage_does_not_use_up_the_allowance(monkeypatch):
    from app.clipper.edit import attach_stock
    _lookups(monkeypatch, "a", "b")
    plan = _shots((4.0, "a"), (9.0, "b"), (14.0, "c"), (19.0, "d"), duration=30.0, seconds=3.2)
    attach_stock(plan)
    assert [c.query for c in plan.cutaways] == ["c", "d"]


def test_a_plan_keeps_candidates_for_the_lookup_to_choose_from(monkeypatch):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, _broll_reply((2, "first"), (2, "second"), (3, "third")))
    words = _talk()
    assert [c.query for c in build_edit(Moment(10.0, words[-1].end), words).cutaways] == ["first", "second", "third"]


def test_a_runaway_reply_cannot_run_up_endless_lookups(monkeypatch):
    from app.clipper import edit as edit_module
    from app.clipper.edit import attach_stock
    asked = _lookups(monkeypatch, *[f"q{i}" for i in range(40)])
    plan = _shots(*[(4.0 + i * 0.5, f"q{i}") for i in range(40)])
    attach_stock(plan)
    assert len(asked) == edit_module._MAX_SHOT_LOOKUPS and plan.cutaways == []


def test_ai_can_name_a_backup_search_for_a_shot(monkeypatch):
    from app.clipper.edit import _edit_prompt, build_edit
    assert '"backup"' in _edit_prompt([], "x")
    _edit_reply(monkeypatch, {"keep": list(range(12)), "beats": [], "broll": [
        {"sentence": 2, "phrase": "useful words", "query": "rain", "backup": "  wet   street ", "seconds": 2.5},
        {"sentence": 5, "phrase": "useful words", "query": "sun", "backup": "x" * 99, "seconds": 2.5},
        {"sentence": 8, "phrase": "useful words", "query": "sea", "seconds": 2.5},
    ]})
    words = _talk()
    assert [c.backup for c in build_edit(Moment(10.0, words[-1].end), words).cutaways] == ["wet street", "", ""]


def test_prompt_asks_for_enough_shots_to_survive_some_going_missing():
    from app.clipper.edit import _edit_prompt
    assert "for every 3 seconds of kept speech" in _edit_prompt([], "x")


@pytest.mark.parametrize("item", [
    "junk", {"sentence": 99, "phrase": "useful words", "query": "x"}, {"sentence": 3, "phrase": "not here", "query": "x"},
    {"sentence": 3, "phrase": "useful words", "query": ""}, {"sentence": 3, "phrase": "useful words", "query": "x" * 99},
    {"sentence": 3, "phrase": "useful words", "query": "x", "seconds": "NaN"},
])
def test_bad_broll_items_are_dropped(monkeypatch, item):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, {"keep": list(range(12)), "beats": [], "broll": [item]})
    words = _talk()
    assert build_edit(Moment(10.0, words[-1].end), words).cutaways == []


def _planned(monkeypatch, *shots):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, _broll_reply(*shots))
    words = _talk()
    return build_edit(Moment(10.0, words[-1].end), words)


def _even_shots(seconds, every=5.0):
    """A 25s clip of 28s of speech at the render's speed, with a shot every so often."""
    from app.clipper.edit import Cutaway, EditPlan, _spaced_cutaways
    plan = EditPlan(words=[], segments=[(0.0, 28.06)], speed=1.12)
    wanted, at = [], 3.0
    while at < 26.0:
        wanted.append(Cutaway(at, seconds, f"shot {at}"))
        at += every
    plan.cutaways = _spaced_cutaways(wanted, plan)
    return plan


def _all_stock_found(monkeypatch):
    from app.clipper import broll
    monkeypatch.setattr(settings, "pexels_api_key", "key")
    monkeypatch.setattr(broll, "fetch", lambda query, seconds, exclude=(), choose=None: broll.StockClip(query, f"/x/{query}.mp4", 10.0, offset=0.4))


@pytest.mark.parametrize("seconds", [2.5, 3.0])
def test_shots_5s_of_speech_apart_all_fit(monkeypatch, seconds):
    """That is 4.46s of output, so the gap has to leave room for it."""
    from app.clipper.edit import attach_stock
    _all_stock_found(monkeypatch)
    plan = _even_shots(seconds)
    attach_stock(plan)
    assert sum(c.seconds for c in plan.cutaways) / plan.duration == pytest.approx(0.4 if seconds == 2.5 else 0.36, abs=0.01)
    assert len(plan.cutaways) == (4 if seconds == 2.5 else 3)


def test_the_prompts_density_is_an_oversupply_that_keeps_every_other_shot(monkeypatch):
    """One shot per 3s of speech is 2.68s of output, so each kept shot rules out the next, as intended."""
    from app.clipper.edit import attach_stock
    _all_stock_found(monkeypatch)
    plan = _even_shots(2.5, every=3.0)
    asked = [c.at for c in plan.cutaways]
    assert len(asked) == 8
    attach_stock(plan)
    assert [c.at for c in plan.cutaways] == asked[::2]


def test_the_longest_shot_and_the_gap_fit_inside_5s_of_speech():
    from app.clipper import edit
    assert edit._MAX_CUTAWAY_SEC + edit._MIN_CUTAWAY_GAP_SEC <= 5.0 / settings.clip_speed


def test_no_key_means_no_broll_and_one_clear_warning(monkeypatch):
    from app.clipper.edit import attach_stock
    monkeypatch.setattr(settings, "pexels_api_key", "")
    monkeypatch.setattr(settings, "pixabay_api_key", "")
    edit = _planned(monkeypatch, (3, "rain"))
    assert edit.cutaways
    assert "PIXABAY_API_KEY" in attach_stock(edit)[0]
    assert edit.cutaways == []


def test_rate_limit_stops_searching(monkeypatch):
    from app.clipper import broll
    from app.clipper.edit import attach_stock
    monkeypatch.setattr(settings, "pexels_api_key", "key")
    edit = _planned(monkeypatch, (3, "rain"), (6, "sun"))
    assert len(edit.cutaways) == 2
    calls = []

    def limited(query, seconds, exclude=(), choose=None):
        calls.append(query)
        raise broll.RateLimited("Pexels rate limit reached")

    monkeypatch.setattr(broll, "fetch", limited)
    warnings = attach_stock(edit)
    assert len(calls) == 1 and edit.cutaways == [] and "rate limit" in warnings[0]


def test_blocked_search_stops_every_later_clip_in_the_job(monkeypatch):
    from app.clipper import broll
    from app.clipper.edit import attach_stock
    monkeypatch.setattr(settings, "pexels_api_key", "key")
    calls = []

    def limited(query, seconds, exclude=(), choose=None):
        calls.append(query)
        raise broll.RateLimited("Pexels rate limit reached")

    monkeypatch.setattr(broll, "fetch", limited)
    session = broll.StockSession()
    first = attach_stock(_planned(monkeypatch, (3, "rain"), (6, "sun")), session)
    second = attach_stock(_planned(monkeypatch, (3, "rain"), (6, "sun")), session)
    assert len(calls) == 1 and first and second == []


def test_dead_cdn_stops_after_two_cutaways(monkeypatch):
    from app.clipper import broll
    from app.clipper.edit import attach_stock
    monkeypatch.setattr(settings, "pexels_api_key", "key")
    calls = []

    def dead(query, seconds, exclude=(), choose=None):
        calls.append(query)
        raise broll.DownloadsFailed("2 stock downloads failed")

    monkeypatch.setattr(broll, "fetch", dead)
    plan = _planned(monkeypatch, (2, "a"), (5, "b"), (8, "c"))
    assert len(plan.cutaways) == 3
    warnings = attach_stock(plan, broll.StockSession())
    assert len(calls) == 2 and plan.cutaways == [] and len(set(warnings)) == 1


@pytest.mark.parametrize("error", [TypeError("bad"), UnicodeEncodeError("ascii", "x", 0, 1, "bad"), RuntimeError("bad")])
def test_any_stock_error_costs_only_the_broll(monkeypatch, error):
    from app.clipper import broll
    from app.clipper.edit import attach_stock
    monkeypatch.setattr(settings, "pexels_api_key", "key")

    def broken(query, seconds, exclude=(), choose=None):
        raise error

    monkeypatch.setattr(broll, "fetch", broken)
    plan = _planned(monkeypatch, (3, "rain"))
    assert attach_stock(plan) and plan.cutaways == []


def test_shutdown_still_gets_through_the_stock_code(monkeypatch):
    from app.clipper import broll
    from app.clipper.edit import attach_stock
    monkeypatch.setattr(settings, "pexels_api_key", "key")

    def stopped(query, seconds, exclude=(), choose=None):
        raise Interrupted("ffmpeg was stopped")

    monkeypatch.setattr(broll, "fetch", stopped)
    with pytest.raises(Interrupted):
        attach_stock(_planned(monkeypatch, (3, "rain")))


def test_one_failed_search_keeps_the_other_shots(monkeypatch):
    from app.clipper import broll
    from app.clipper.edit import attach_stock
    monkeypatch.setattr(settings, "pexels_api_key", "key")
    edit = _planned(monkeypatch, (3, "rain"), (6, "sun"))

    def mixed(query, seconds, exclude=(), choose=None):
        if query == "rain":
            raise broll.StockError("Pexels returned 500")
        return broll.StockClip("5", "/x/5.mp4", 10.0, "Ana", offset=0.4)

    monkeypatch.setattr(broll, "fetch", mixed)
    warnings = attach_stock(edit)
    assert [c.query for c in edit.cutaways] == ["sun"] and "500" in warnings[0]


def test_same_stock_clip_is_not_used_twice_in_a_clip(monkeypatch):
    from app.clipper import broll
    from app.clipper.edit import attach_stock
    monkeypatch.setattr(settings, "pexels_api_key", "key")
    edit = _planned(monkeypatch, (3, "rain"), (6, "sun"))
    seen = []

    def fetch(query, seconds, exclude=(), choose=None):
        seen.append(set(exclude))
        return broll.StockClip(query, f"/x/{query}.mp4", 10.0, offset=0.4)

    monkeypatch.setattr(broll, "fetch", fetch)
    attach_stock(edit)
    assert seen == [set(), {"rain"}]


def test_broll_goes_into_the_graph_under_the_graphics(monkeypatch):
    from app.clipper.edit import Cutaway, EditPlan
    from app.clipper.broll import StockClip
    clip = StockClip("1", "/x/1.mp4", 10.0, offset=0.4)
    edit = EditPlan(words=_words("a b c d", start=11.0), segments=[(11.0, 20.0)], speed=1.0,
                    cutaways=[Cutaway(14.0, 2.0, "rain", clip), Cutaway(17.0, 1.5, "sun", clip)])
    plan = render.plan_clip(Moment(10, 40), [], _signals(), INFO, has_graphics=True, edit=edit)
    graph = render.build_filtergraph(plan, INFO, 1.0)
    assert "[3:v]scale=1080:1920" in graph and "[4:v]scale=1080:1920" in graph
    assert graph.index("overlay=eof_action=pass") < graph.index("ass=clip.ass")
    assert "between(t,2.983,4.983)" in graph
    points = render.rhythm_points(edit)
    assert any(abs(p - 3.0) < 0.01 for p in points) and any(abs(p - 5.0) < 0.01 for p in points)
    whooshes = [c for c in render.sound_cues(edit, points) if c.sound == "whoosh"]
    assert len(whooshes) >= 4


def test_stock_inputs_shift_when_there_is_no_sound_track(monkeypatch):
    from app.clipper.edit import Cutaway, EditPlan
    from app.clipper.broll import StockClip
    edit = EditPlan(words=_words("a b", start=11.0), segments=[(11.0, 20.0)],
                    cutaways=[Cutaway(14.0, 2.0, "rain", StockClip("1", "/x/1.mp4", 10.0))])
    silent = MediaInfo(120.0, 1280, 720, 30.0, False)
    plan = render.plan_clip(Moment(10, 40), [], _signals(), silent, has_graphics=True, edit=edit)
    assert "[2:v]scale=1080:1920" in render.build_filtergraph(plan, silent, 1.0)


def test_credit_line_names_each_videographer_once():
    from app.clipper import broll
    assert broll.credit_line(["Ana", "Ben", "Ana", ""]) == "Stock video from Pexels: Ana, Ben."
    assert broll.credit_line([""]) == "Stock video from Pexels."


def test_stock_credit_reaches_the_upload_copy(tmp_path, monkeypatch):
    from app.clipper import broll
    from app.clipper.edit import Cutaway, EditPlan
    moment = Moment(10, 40, title="T", kind="speech", description="About heat.")
    _stub_pipeline(monkeypatch, [moment])
    speech = Transcript(words=_words("word " * 400, start=1.0), language="en", duration=120.0)
    monkeypatch.setattr(job, "transcribe", lambda path, info: speech)
    monkeypatch.setattr(job, "pick_speech", lambda *a, **k: [moment])
    clip = broll.StockClip("1", "/x/1.mp4", 10.0, "Ana")
    plan = EditPlan(words=speech.words[:50], segments=[(10.0, 40.0)], cutaways=[Cutaway(12.0, 2.0, "rain", clip)])
    monkeypatch.setattr(job, "build_edit", lambda *a, **k: plan)
    monkeypatch.setattr(job, "attach_stock", lambda edit, stock=None: [])
    _, description, _ = _draft(job.clip_source(_source(tmp_path, "credit"))["clips"][0]["id"])
    assert "Stock video from Pexels: Ana." in description


def _with_stock(monkeypatch, moment, author="Ana"):
    from app.clipper import broll
    from app.clipper.edit import Cutaway, EditPlan
    _stub_pipeline(monkeypatch, [moment])
    speech = Transcript(words=_words("word " * 400, start=1.0), language="en", duration=120.0)
    monkeypatch.setattr(job, "transcribe", lambda path, info: speech)
    monkeypatch.setattr(job, "pick_speech", lambda *a, **k: [moment])
    clip = broll.StockClip("1", "/x/1.mp4", 10.0, author)
    plan = EditPlan(words=speech.words[:50], segments=[(10.0, 40.0)], cutaways=[Cutaway(12.0, 2.0, "rain", clip)])
    monkeypatch.setattr(job, "build_edit", lambda *a, **k: plan)
    monkeypatch.setattr(job, "attach_stock", lambda edit, stock=None: [])
    return plan


def test_stock_credit_does_not_replace_the_source_description(tmp_path, monkeypatch):
    _with_stock(monkeypatch, Moment(10, 40, title="T", kind="speech"))
    source = _source(tmp_path, "keepdesc")
    source.description = "The source video's own description."
    _, description, _ = _draft(job.clip_source(source)["clips"][0]["id"])
    assert "The source video's own description." in description and "Stock video from Pexels: Ana." in description


def test_broll_that_will_not_render_costs_only_the_broll(tmp_path, monkeypatch):
    plan = _with_stock(monkeypatch, Moment(10, 40, title="T", kind="speech", description="About heat."))
    original = job.render_moment
    calls = []

    def fussy(src, info, signals, moment, words, out_path, edit=None):
        calls.append(bool(edit.cutaways))
        if edit.cutaways:
            raise job.MediaError("moov atom not found")
        return original(src, info, signals, moment, words, out_path, edit=edit)

    monkeypatch.setattr(job, "render_moment", fussy)
    result = job.clip_source(_source(tmp_path, "fallbackbroll"))
    assert result["ok"] and calls == [True, False] and plan.cutaways == []
    assert any("lost its B-roll" in w for w in result["warnings"])
    _, description, _ = _draft(result["clips"][0]["id"])
    assert "About heat." in description and "Pexels" not in description


_HLG = MediaInfo(120.0, 1280, 720, 30.0, True, color_transfer="arib-std-b67")


def _render_failing_when(monkeypatch, refused):
    """Stubs the render to refuse some attempts, and returns the list of attempts as (mapped, with stock)."""
    original = job.render_moment
    attempts = []

    def fussy(src, info, signals, moment, words, out_path, edit=None):
        attempt = (info.is_hdr, bool(edit and edit.cutaways))
        attempts.append(attempt)
        if refused(*attempt):
            raise job.MediaError("zimg refused")
        return original(src, info, signals, moment, words, out_path, edit=edit)

    monkeypatch.setattr(job, "render_moment", fussy)
    return attempts


def _hdr_job(monkeypatch, filters=("zscale", "tonemap")):
    monkeypatch.setattr(job, "probe", lambda path: _HLG)
    monkeypatch.setattr(render, "available_filters", lambda: frozenset(filters))


def test_tone_map_that_will_not_render_costs_only_the_colours(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    _hdr_job(monkeypatch)
    attempts = _render_failing_when(monkeypatch, lambda mapped, stock: mapped)
    result = job.clip_source(_source(tmp_path, "hdr-refused"))
    assert result["ok"] and len(result["clips"]) == 1 and attempts == [(True, False), (False, False)]
    assert len([w for w in result["warnings"] if "washed out" in w]) == 1


def test_tone_map_is_tried_before_the_broll_is_blamed(tmp_path, monkeypatch):
    plan = _with_stock(monkeypatch, Moment(10, 40, title="T", kind="speech"))
    _hdr_job(monkeypatch)
    attempts = _render_failing_when(monkeypatch, lambda mapped, stock: mapped)
    result = job.clip_source(_source(tmp_path, "hdr-refused-stock"))
    assert result["ok"] and attempts == [(True, True), (False, True)] and plan.cutaways
    assert not [w for w in result["warnings"] if "B-roll" in w]
    assert len([w for w in result["warnings"] if "washed out" in w]) == 1


def test_broll_that_will_not_render_does_not_cost_the_tone_map(tmp_path, monkeypatch):
    plan = _with_stock(monkeypatch, Moment(10, 40, title="T", kind="speech"))
    _hdr_job(monkeypatch)
    attempts = _render_failing_when(monkeypatch, lambda mapped, stock: stock)
    result = job.clip_source(_source(tmp_path, "hdr-bad-stock"))
    assert result["ok"] and attempts == [(True, True), (False, True), (True, False)] and plan.cutaways == []
    assert any("lost its B-roll" in w for w in result["warnings"])
    assert not [w for w in result["warnings"] if "washed out" in w]


def test_hdr_source_that_will_not_render_at_all_fails_without_blaming_the_map(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    _hdr_job(monkeypatch)
    attempts = _render_failing_when(monkeypatch, lambda mapped, stock: True)
    result = job.clip_source(_source(tmp_path, "hdr-dead"))
    assert not result["ok"] and attempts == [(True, False), (False, False)]
    assert not [w for w in result["warnings"] if "washed out" in w]


@pytest.mark.parametrize("info,filters", [(INFO, ("zscale", "tonemap")), (_HLG, ())], ids=["sdr", "no-filters"])
def test_no_second_render_when_there_was_no_tone_map_to_take_out(tmp_path, monkeypatch, info, filters):
    _stub_pipeline(monkeypatch)
    _hdr_job(monkeypatch, filters)
    monkeypatch.setattr(job, "probe", lambda path: info)
    attempts = _render_failing_when(monkeypatch, lambda mapped, stock: True)
    assert not job.clip_source(_source(tmp_path, "no-map"))["ok"] and len(attempts) == 1


def test_rerendering_a_lost_file_updates_its_credit_and_length(tmp_path, monkeypatch):
    moment = Moment(10, 40, title="T", kind="speech", description="About heat.")
    _with_stock(monkeypatch, moment, author="First Author")
    first = job.clip_source(_source(tmp_path, "newcredit"))["clips"][0]
    _approve(first["id"])
    os.unlink(first["path"])
    _with_stock(monkeypatch, moment, author="Second Author")
    job.clip_source(_source(tmp_path, "newcredit"))
    _, description, _ = _draft(first["id"])
    assert "Second Author" in description and "First Author" not in description
    with session_scope() as db:
        assert db.get(Video, first["id"]).status == VideoStatus.APPROVED


def test_framing_never_sits_still_for_long(monkeypatch):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, {"keep": list(range(12)), "beats": []})
    words = _talk()
    edit = build_edit(Moment(10.0, words[-1].end), words)
    points = render.rhythm_points(edit) + [edit.duration]
    gaps = [b - a for a, b in zip(points, points[1:])]
    assert max(gaps) <= 3.0
    assert min(gaps[:-1]) >= 0.5


def test_count_up_ends_on_the_real_value():
    assert captions._count_frames("40°C")[-1] == "40°C"
    assert captions._count_frames("40°C")[0] == "4°C"
    assert captions._count_frames("$1,200")[4] == "$600"
    assert captions._count_frames("2.5M")[-2].endswith("M")
    assert captions._count_frames("NONE") == ["NONE"]


@pytest.mark.parametrize("text", ["40", "100%", "$1,000", "2024", "1,000,000", "3.5", "40°C", "5K", "THOUSANDS DIED"])
def test_plain_numbers_are_really_drawn(text):
    ass = captions.build_ass([], "", 20.0, "Font", None, [(4.0, text, "stat" if text[0] in "$1234" else "card", "", 1.6)])
    assert any(line.startswith("Dialogue: 3") for line in ass.splitlines())


@pytest.mark.parametrize("text", ["४०", "भूमि", "!!!", "🔥"])
def test_text_the_font_cannot_draw_is_refused(text):
    assert not captions.beat_is_drawable(text)
    assert not captions.build_ass([], "", 20.0, "Font", None, [(4.0, text, "card", "", 0.9)]).count("Dialogue")


@pytest.mark.parametrize("text", ["भूमि", "!!!", "४०"])
def test_undrawable_graphic_gets_no_flash_or_thud(monkeypatch, text):
    from app.clipper.edit import build_edit
    _edit_reply(monkeypatch, {"keep": list(range(12)), "beats": [
        {"sentence": 3, "phrase": "useful words", "text": text, "style": "card"}]})
    # No digits in the talk, so the rule-based fallback has nothing to show either.
    words = _words(" ".join(f"Sentence {chr(97 + i)} has plenty of useful words about things." for i in range(12)), start=10.0)
    assert build_edit(Moment(10.0, words[-1].end), words).beats == []


@pytest.mark.parametrize("text", ["B2B", "COVID-19", "5G", "3D", "1ST", "1990S", "MP4", "24/7", "9/11", "1990", "2024 ELECTION"])
def test_things_that_are_not_quantities_do_not_count_up(text):
    assert captions._count_frames(text) == [text]


@pytest.mark.parametrize("text", ["$2M", "40°C", "40%", "5K", "10X", "3.5M", "2,000 PEOPLE", "$5 BILLION"])
def test_real_quantities_count_up(text):
    frames = captions._count_frames(text)
    assert len(frames) > 1 and frames[-1] == text


def test_no_ai_graphics_land_only_on_real_quantities(monkeypatch):
    from app.clipper.edit import _rule_beats
    words = [Word(t, i * 6.0, i * 6.0 + 0.3) for i, t in enumerate(["B2B", "40°C,", "COVID-19", "$2M.", "5k"])]
    assert [b.text for b in _rule_beats(words, range(5))] == ["40°C", "$2M", "5K"]


def test_graphics_are_written_under_captions_and_stay_escaped():
    beats = [(4.0, "THOUSANDS {DIED}", "card", "", 0.9), (8.0, "40°C", "stat", "RECORD", 1.6), (12.0, "BIG TURN", "card", "", 0.9)]
    ass = captions.build_ass(_words("a b c"), "", 20.0, "Font", None, beats)
    events = [line for line in ass.splitlines() if line.startswith("Dialogue")]
    assert any("THOUSANDS" in e and e.startswith("Dialogue: 3") for e in events)
    assert any("RECORD" in e for e in events)
    assert sum(1 for e in events if "\\p1" in e) == 3
    assert not any("{DIED}" in e for e in events)


def _caption_times(ass):
    rows = [line.split(",") for line in ass.splitlines() if line.startswith("Dialogue: 1")]
    return [(captions._seconds(row[1]), captions._seconds(row[2])) for row in rows]


def test_captions_step_aside_while_a_card_is_up():
    words = _words("one two three four five six seven eight nine ten", gap=0.05)
    card_at = words[3].start
    ass = captions.build_ass(words, "", 20.0, "Font", None, [(card_at, "BIG TURN", "card", "", 0.9)])
    times = _caption_times(ass)
    assert times
    for start, end in times:
        assert end <= round(card_at, 2) or start >= round(card_at + 0.9, 2)
    assert any(end == pytest.approx(card_at, abs=0.01) for _start, end in times), "up until the card"
    assert any(start == pytest.approx(card_at + 0.9, abs=0.01) for start, _end in times), "and back straight after it"


def test_a_caption_spanning_a_card_comes_back_after_it():
    ass = captions.build_ass([Word("long", 1.0, 3.0)], "", 20.0, "Font", None, [(1.5, "BIG TURN", "card", "", 0.9)])
    assert _caption_times(ass) == [pytest.approx((1.0, 1.5)), pytest.approx((2.4, 3.35))]


def test_a_tiny_scrap_of_caption_is_not_left_beside_a_card():
    ass = captions.build_ass([Word("long", 1.0, 1.51)], "", 20.0, "Font", None, [(1.02, "BIG TURN", "card", "", 0.9)])
    assert _caption_times(ass) == []


@pytest.mark.parametrize("beat", [(1.0, "40%", "stat", "RECORD", 1.6), (1.0, "", "punch", "", 1.2), (1.0, "भूमि", "card", "", 0.9)])
def test_only_a_card_really_on_screen_hides_captions(beat):
    words = _words("one two three four five six seven eight")
    plain = captions.build_ass(words, "", 20.0, "Font")
    assert _caption_times(captions.build_ass(words, "", 20.0, "Font", None, [beat])) == _caption_times(plain)


def test_long_graphic_text_breaks_into_short_lines():
    assert captions._beat_lines("THOUSANDS DIED") == ["THOUSANDS", "DIED"]
    assert captions._beat_lines("A BIG WIN") == ["A BIG WIN"]


def test_sound_track_has_the_right_length_and_is_not_clipped(tmp_path):
    import wave
    from app.clipper import sfx
    path = tmp_path / "sfx.wav"
    sfx.build_track(str(path), 10.0, [sfx.Cue(0.0, sfx.IMPACT), sfx.Cue(3.0, sfx.WHOOSH), sfx.Cue(9.9, sfx.POP), sfx.Cue(99.0, sfx.POP)])
    with wave.open(str(path)) as handle:
        assert handle.getnframes() == 11 * sfx.RATE
        samples = np.frombuffer(handle.readframes(handle.getnframes()), np.int16)
    assert np.abs(samples).max() > 1000 and np.abs(samples).max() < 32767


def _shot_plan(beats):
    from app.clipper.broll import StockClip
    from app.clipper.edit import Cutaway, EditPlan
    clip = StockClip("1", "/x/1.mp4", 10.0, offset=0.4)
    edit = EditPlan(words=_words("a b c d", start=11.0), segments=[(11.0, 30.0)], speed=1.0,
                    cutaways=[Cutaway(14.0, 2.0, "rain", clip)], beats=beats)
    return render.plan_clip(Moment(10, 40), [], _signals(), INFO, has_graphics=True, edit=edit)


def test_stock_shot_shakes_with_the_picture_it_covers():
    from app.clipper.edit import Beat, PUNCH
    plan = _shot_plan([Beat(14.5, "", PUNCH)])
    graph = render.build_filtergraph(plan, INFO, 1.0)
    assert f"scale={render.WIDTH + 24}:{render.HEIGHT + 24}:force_original_aspect_ratio=increase" in graph
    assert f"crop={render.WIDTH + 24}:{render.HEIGHT + 24}" in graph
    assert f"x='-12-({plan.shake_expr})':y='-12-({plan.shake_expr})'" in graph


def test_stock_shot_keeps_its_exact_framing_when_nothing_shakes():
    plan = _shot_plan([])
    graph = render.build_filtergraph(plan, INFO, 1.0)
    assert plan.shake_expr == "0"
    assert f"scale={render.WIDTH}:{render.HEIGHT}:force_original_aspect_ratio=increase" in graph
    assert "x='-12" not in graph


@pytest.mark.parametrize("transfer", ["smpte2084", "arib-std-b67"])
def test_hdr_source_is_tone_mapped_once_on_the_way_in(monkeypatch, transfer):
    monkeypatch.setattr(render, "available_filters", lambda: frozenset({"zscale", "tonemap", "scale"}))
    info = MediaInfo(120.0, 1280, 720, 30.0, True, color_transfer=transfer)
    plan = render.plan_clip(Moment(10, 40, kind="visual"), [], _signals(), info, has_graphics=False)
    graph = render.build_filtergraph(plan, info, 1.0)
    assert graph.count("tonemap=") == 1 and f"zscale=tin={transfer}:" in graph
    head = graph.split(";")[0]
    assert head.startswith("[0:v]") and "tonemap=" in head, "before anything else touches the picture"
    assert head.index("fps=") < head.index("zscale"), "a 60 fps phone clip should not map frames it will throw away"
    assert head.endswith("format=yuv420p[vs0]")


@pytest.mark.parametrize("primaries,matrix,stated", [
    ("bt2020", "bt2020nc", "pin=bt2020:min=bt2020nc"),
    ("bt709", "bt709", "pin=bt709:min=bt709"),
    ("smpte432", "bt2020nc", "pin=smpte432:min=bt2020nc"),
    ("smpte431", "smpte170m", "pin=smpte431:min=smpte170m"),
    ("", "", "pin=2020:min=2020_ncl"),
    ("smpte432", "", "pin=smpte432:min=2020_ncl"),
    # All of these stop the whole filter graph if they reach zscale.
    ("unknown", "unknown", "pin=2020:min=2020_ncl"),
    ("reserved", "bt2020c", "pin=2020:min=2020_ncl"),
    ("bt2020", "smpte2085", "pin=bt2020:min=2020_ncl"),
])
def test_tone_map_goes_by_the_primaries_and_matrix_the_file_states(monkeypatch, primaries, matrix, stated):
    monkeypatch.setattr(render, "available_filters", lambda: frozenset({"zscale", "tonemap"}))
    info = MediaInfo(120.0, 1280, 720, 30.0, True, color_transfer="smpte2084", color_primaries=primaries, color_space=matrix)
    assert f"zscale=tin=smpte2084:{stated}:t=linear" in render._tone_map(info)


@pytest.mark.parametrize("transfer", ["", "bt709", "bt2020-10", "smpte170m", "unknown"])
def test_sdr_source_is_left_alone(monkeypatch, transfer):
    monkeypatch.setattr(render, "available_filters", lambda: frozenset({"zscale", "tonemap"}))
    info = MediaInfo(120.0, 1280, 720, 30.0, True, color_transfer=transfer)
    plan = render.plan_clip(Moment(10, 40, kind="visual"), [], _signals(), info, has_graphics=False)
    graph = render.build_filtergraph(plan, info, 1.0)
    assert "zscale" not in graph and "tonemap" not in graph


@pytest.mark.parametrize("filters", [frozenset(), frozenset({"zscale"}), frozenset({"tonemap"})])
def test_ffmpeg_without_the_filters_leaves_the_map_out_of_the_graph(monkeypatch, filters):
    monkeypatch.setattr(render, "available_filters", lambda: filters)
    info = MediaInfo(120.0, 1280, 720, 30.0, True, color_transfer="arib-std-b67")
    plan = render.plan_clip(Moment(10, 40, kind="visual"), [], _signals(), info, has_graphics=False)
    assert "tonemap" not in render.build_filtergraph(plan, info, 1.0)


def _picked_format(formats):
    """Formats worst first, the order yt-dlp sorts them into before selecting."""
    import yt_dlp
    spec = ingest._ydl_options(Path("."))["format"]
    with yt_dlp.YoutubeDL({"quiet": True}) as ydl:
        chosen = next(iter(ydl.build_format_selector(spec)({"formats": formats, "has_merged_format": True, "incomplete_formats": False})))
    return chosen["requested_formats"][0]["format_id"] if "requested_formats" in chosen else chosen["format_id"]


_AUDIO = {"format_id": "audio", "ext": "m4a", "vcodec": "none", "acodec": "mp4a", "url": "x"}


def _video_format(name, dynamic_range, height=1080):
    return {"format_id": name, "ext": "mp4", "vcodec": "avc1", "acodec": "none", "height": height, "url": "x", "dynamic_range": dynamic_range}


def test_download_prefers_an_sdr_copy_over_mapping_hdr_itself():
    assert _picked_format([_AUDIO, _video_format("sdr", "SDR"), _video_format("hdr", "HDR10")]) == "sdr"


def test_download_still_takes_hdr_when_nothing_else_exists():
    assert _picked_format([_AUDIO, _video_format("hdr", "HLG")]) == "hdr"


@pytest.mark.parametrize("sdr_height", [144, 360, 480])
def test_download_will_not_take_a_poor_sdr_copy_over_a_sharp_hdr_one(sdr_height):
    """With CLIP_AUTO_QUEUE, an upscaled 144p clip would go out with no warning."""
    assert _picked_format([_AUDIO, _video_format("sdr", "SDR", sdr_height), _video_format("hdr", "HDR10")]) == "hdr"


def test_download_takes_a_decent_sdr_copy_at_the_floor():
    assert _picked_format([_AUDIO, _video_format("sdr", "SDR", 720), _video_format("hdr", "HDR10")]) == "sdr"


def test_download_takes_a_small_sdr_video_when_that_is_all_there_is():
    assert _picked_format([_AUDIO, _video_format("low", "SDR", 240), _video_format("sdr", "SDR", 480)]) == "sdr"


def test_download_floor_never_rises_above_the_height_limit(monkeypatch):
    monkeypatch.setattr(settings, "clip_source_max_height", 480)
    assert _picked_format([_AUDIO, _video_format("hdr", "HDR10", 480), _video_format("sdr", "SDR", 480)]) == "sdr"


def test_download_height_limit_still_applies_to_the_sdr_copy():
    formats = [_AUDIO, _video_format("small", "SDR", 720), _video_format("big", "SDR", 4320), _video_format("hdr", "HDR10")]
    assert _picked_format(formats) == "small"


def test_filter_list_is_read_from_this_ffmpeg(monkeypatch):
    listing = (" T.. = Timeline support\n ------\n .S tonemap           V->V       Conversion to/from different dynamic ranges.\n"
               " .S zscale            V->V       Apply resizing.\n .. null              V->V       Pass.\n")

    class Done:
        returncode, stdout = 0, listing

    media.available_filters.cache_clear()
    monkeypatch.setattr(media.subprocess, "run", lambda *a, **k: Done())
    assert {"tonemap", "zscale", "null"} <= media.available_filters()
    media.available_filters.cache_clear()


@pytest.mark.parametrize("error", [FileNotFoundError("ffmpeg"), subprocess.TimeoutExpired("ffmpeg", 30)])
def test_filter_list_is_empty_when_ffmpeg_cannot_say(monkeypatch, error):
    def fail(*a, **k):
        raise error

    media.available_filters.cache_clear()
    monkeypatch.setattr(media.subprocess, "run", fail)
    assert media.available_filters() == frozenset()
    media.available_filters.cache_clear()


def test_baked_in_bars_are_cropped_off_before_a_shot_is_framed():
    from app.clipper.broll import StockClip
    from app.clipper.edit import Cutaway, EditPlan
    clip = StockClip("1", "/x/1.mp4", 10.0, offset=0.4, bars=(0.02, 0.05))
    edit = EditPlan(words=_words("a b c d", start=11.0), segments=[(11.0, 30.0)], speed=1.0, cutaways=[Cutaway(14.0, 2.0, "rain", clip)])
    plan = render.plan_clip(Moment(10, 40), [], _signals(), INFO, has_graphics=True, edit=edit)
    graph = render.build_filtergraph(plan, INFO, 1.0)
    crop = "crop=iw:trunc(ih*0.9300/2)*2:0:trunc(ih*0.0200/2)*2"
    assert crop in graph and graph.index(crop) < graph.index("force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,fps=30,setpts")


def test_a_shot_with_no_bars_has_no_extra_crop():
    plan = _shot_plan([])
    assert "crop=iw:" not in render.build_filtergraph(plan, INFO, 1.0)


def test_voice_is_levelled_before_the_effects_go_on():
    from app.clipper.edit import EditPlan
    edit = EditPlan(words=_words("a b", start=11.0), segments=[(11.0, 16.0)], speed=1.12)
    plan = render.plan_clip(Moment(10, 40), [], _signals(), INFO, has_graphics=True, edit=edit)
    graph = render.build_filtergraph(plan, INFO, 1.0)
    assert graph.index("loudnorm") < graph.index("amix") < graph.index("alimiter")
    assert "level=0" in graph


def test_edit_plan_changes_the_graph(monkeypatch):
    from app.clipper.edit import Beat, EditPlan
    edit = EditPlan(words=_words("a b c d", start=11.0), segments=[(11.0, 13.0), (14.0, 16.0)],
                    beats=[Beat(14.5, "", "punch")], speed=1.12)
    plan = render.plan_clip(Moment(10, 40), [], _signals(), INFO, has_graphics=True, edit=edit)
    graph = render.build_filtergraph(plan, INFO, 1.0)
    assert plan.duration == pytest.approx(4.0 / 1.12)
    assert "setpts=PTS/1.12" in graph and "atempo=1.12" in graph
    assert "[2:a]amix" in graph and "drawbox=x=0:y=0" in graph and "sin(t*75)" in graph


def _end_fade(graph):
    fades = [piece for piece in graph.replace("[", ",").split(",") if piece.startswith("afade=t=out:st=") and ":d=0.008" not in piece]
    assert len(fades) == 1
    start, seconds = fades[0].removeprefix("afade=t=out:st=").split(":d=")
    return float(start), float(seconds)


def test_speech_clip_fades_out_over_the_voice_and_the_effects():
    from app.clipper.edit import EditPlan
    edit = EditPlan(words=_words("a b", start=11.0), segments=[(11.0, 16.0)], speed=1.12)
    plan = render.plan_clip(Moment(10, 40), [], _signals(), INFO, has_graphics=True, edit=edit)
    graph = render.build_filtergraph(plan, INFO, 1.0)
    assert plan.has_sfx
    start, seconds = _end_fade(graph)
    assert seconds == pytest.approx(0.15) and start + seconds == pytest.approx(plan.duration, abs=0.001)
    assert graph.index("alimiter") < graph.index(f"afade=t=out:st={start:.4f}") < graph.index("[aout]")


@pytest.mark.parametrize("room,fade", [(0.0, 0.03), (0.01, 0.03), (0.08, 0.08), (0.15, 0.15), (0.3, 0.15)])
def test_end_fade_stays_in_the_room_after_the_last_word(room, fade):
    """Most real sentence ends run straight into the next word, so there is often no room at all."""
    from app.clipper.edit import EditPlan
    edit = EditPlan(words=[Word("end.", 11.0, 12.0)], segments=[(11.0, 12.0 + room)], speed=1.0)
    plan = render.plan_clip(Moment(10, 40), [], _signals(), INFO, has_graphics=False, edit=edit)
    assert plan.end_fade == pytest.approx(fade)


def test_end_fade_room_is_measured_on_the_clips_own_clock():
    from app.clipper.edit import EditPlan
    edit = EditPlan(words=[Word("end.", 11.0, 12.0)], segments=[(11.0, 12.112)], speed=1.12)
    plan = render.plan_clip(Moment(10, 40), [], _signals(), INFO, has_graphics=False, edit=edit)
    assert plan.end_fade == pytest.approx(0.1)


def test_end_fade_when_the_frame_grid_rounds_the_clip_short_of_the_last_word():
    from app.clipper.edit import EditPlan
    edit = EditPlan(words=[Word("end.", 11.0, 12.01)], segments=[(11.0, 12.0)], speed=1.0)
    assert edit.to_output(12.01) is None
    plan = render.plan_clip(Moment(10, 40), [], _signals(), INFO, has_graphics=False, edit=edit)
    assert plan.end_fade == pytest.approx(0.03)


def test_visual_clip_gets_a_longer_fade_as_no_sentence_ends_it():
    plan = render.plan_clip(Moment(10, 40, kind="visual"), [], _signals(), INFO, has_graphics=False)
    graph = render.build_filtergraph(plan, INFO, 1.0)
    start, seconds = _end_fade(graph)
    assert seconds == pytest.approx(0.5) and start + seconds == pytest.approx(plan.duration, abs=0.001)
    assert graph.index("loudnorm") < graph.index(f"afade=t=out:st={start:.4f}") < graph.index("[aout]")


def test_clip_shorter_than_its_fade_does_not_start_before_zero():
    plan = render.plan_clip(Moment(10, 10.3, kind="visual"), [], _signals(), INFO, has_graphics=False)
    start, seconds = _end_fade(render.build_filtergraph(plan, INFO, 1.0))
    assert start == 0.0 and seconds == pytest.approx(plan.duration, abs=0.04)


def test_silent_clip_has_no_end_fade():
    silent = MediaInfo(120.0, 1280, 720, 30.0, False)
    plan = render.plan_clip(Moment(10, 40, kind="visual"), [], _signals(), silent, has_graphics=False)
    assert "afade" not in render.build_filtergraph(plan, silent, 1.0)


def test_crop_position_is_held_inside_each_frame():
    """A shake with no margin to move into made ffmpeg read outside the image and crash."""
    from app.clipper.edit import Beat, EditPlan
    edit = EditPlan(words=_words("a b c d", start=11.0), segments=[(11.0, 16.0)], beats=[Beat(14.0, "", "punch")], speed=1.12)
    plan = render.plan_clip(Moment(10, 40), [], _signals(), INFO, has_graphics=True, edit=edit)
    assert plan.shake_expr != "0"
    graph = render.build_filtergraph(plan, INFO, 1.0)
    assert "x='clip(" in graph and "y='clip(" in graph


def test_zoom_windows_cannot_double_up_or_drop_below_full_frame():
    expression = render._edit_zoom_expression([0.0, 2.0, 4.0], 6.0)
    assert "between" not in expression
    assert "max(1,min(1.5," in expression


def test_sfx_can_be_switched_off(monkeypatch):
    from app.clipper.edit import EditPlan
    monkeypatch.setattr(settings, "clip_sfx", False)
    edit = EditPlan(words=_words("a b", start=11.0), segments=[(11.0, 16.0)], speed=1.12)
    plan = render.plan_clip(Moment(10, 40), [], _signals(), INFO, has_graphics=True, edit=edit)
    assert "amix" not in render.build_filtergraph(plan, INFO, 1.0)


def test_centre_ignores_a_second_that_straddles_a_cut():
    signals = _signals(30)
    signals.centroid[:] = 0.1
    signals.centroid[10] = 0.9  # the second holding the cut at 10.5
    signals.centroid_weight[10] = 100
    assert signals.centre_between(10.5, 20) == pytest.approx(0.1)


# ---------- Media ----------
def _stub_run(monkeypatch, returncode=0, stdout="", stderr=""):
    def fake(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], returncode, stdout, stderr)
    monkeypatch.setattr(media.subprocess, "run", fake)


@pytest.mark.parametrize("code", [255, -15, -2, -1])
def test_a_stopped_ffmpeg_is_an_interruption_not_a_failure(monkeypatch, code):
    _stub_run(monkeypatch, returncode=code, stderr="h264 errors")
    with pytest.raises(Interrupted):
        media.run_ffmpeg(["-i", "x"])


@pytest.mark.parametrize("code", [1, -9, 234])
def test_a_real_ffmpeg_failure_stays_a_failure(monkeypatch, code):
    _stub_run(monkeypatch, returncode=code, stderr="bad")
    with pytest.raises(MediaError):
        media.run_ffmpeg(["-i", "x"])


def test_ffmpeg_timeouts_become_media_errors(monkeypatch):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 1)
    monkeypatch.setattr(media.subprocess, "run", slow)
    with pytest.raises(MediaError, match="timed out"):
        media.run_ffmpeg(["-i", "x"])
    with pytest.raises(MediaError, match="timed out"):
        media.read_ffmpeg(["-i", "x"])
    with pytest.raises(MediaError, match="timed out"):
        media.probe("x")


def test_ffmpeg_cannot_read_stdin(monkeypatch):
    seen = {}

    def fake(command, **kwargs):
        seen.update(command=command, **kwargs)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(media.subprocess, "run", fake)
    media.read_ffmpeg(["-i", "x"])
    assert seen["stdin"] == subprocess.DEVNULL and "-nostdin" in seen["command"]
    media.run_ffmpeg(["-i", "x"])
    assert seen["stdin"] == subprocess.DEVNULL and "-nostdin" in seen["command"]


def _probe_json(video=None, audio=True, duration="60.0", **extra):
    stream = {"codec_type": "video", "width": 1280, "height": 720, "avg_frame_rate": "30/1", **(video or {})}
    streams = [stream] + ([{"codec_type": "audio"}] if audio else [])
    return json.dumps({"format": {"duration": duration}, "streams": streams, **extra})


def test_cover_art_is_not_a_video(monkeypatch):
    _stub_run(monkeypatch, stdout=_probe_json(video={"disposition": {"attached_pic": 1}}))
    with pytest.raises(MediaError, match="no video stream"):
        media.probe("song.mp3")


@pytest.mark.parametrize("transfer,hdr", [("smpte2084", True), ("arib-std-b67", True), ("bt709", False), ("unknown", False)])
def test_probe_reports_the_transfer_of_the_picture(monkeypatch, transfer, hdr):
    _stub_run(monkeypatch, stdout=_probe_json(video={"color_transfer": transfer}))
    info = media.probe("x.mp4")
    assert info.color_transfer == transfer and info.is_hdr is hdr


def test_probe_reports_the_primaries_and_matrix_of_the_picture(monkeypatch):
    _stub_run(monkeypatch, stdout=_probe_json(video={"color_transfer": "smpte2084", "color_primaries": "smpte432", "color_space": "bt2020nc"}))
    info = media.probe("x.mp4")
    assert info.color_primaries == "smpte432" and info.color_space == "bt2020nc"


def test_probe_of_an_untagged_file_is_not_hdr(monkeypatch):
    _stub_run(monkeypatch, stdout=_probe_json())
    assert media.probe("x.mp4").is_hdr is False


def test_duration_is_the_pictures_not_the_longer_audio(monkeypatch):
    _stub_run(monkeypatch, stdout=_probe_json(video={"duration": "20.0"}))
    assert media.probe("x.mp4").duration == 20.0


def test_container_duration_is_used_when_the_stream_has_none(monkeypatch):
    _stub_run(monkeypatch, stdout=_probe_json())
    assert media.probe("x.mkv").duration == 60.0


def test_tiny_video_is_refused(monkeypatch):
    _stub_run(monkeypatch, stdout=_probe_json(video={"duration": "0.2"}))
    with pytest.raises(MediaError, match="too short"):
        media.probe("x.mp4")


@pytest.mark.parametrize("sar,expected", [("4:3", 1920), ("0:1", 1440), ("N/A", 1440), (None, 1440)])
def test_width_is_the_display_width(monkeypatch, sar, expected):
    _stub_run(monkeypatch, stdout=_probe_json(video={"width": 1440, "height": 1080, "sample_aspect_ratio": sar}))
    assert media.probe("x.mp4").width == expected


def test_rotated_non_square_pixels_are_swapped_too(monkeypatch):
    video = {"width": 1920, "height": 1080, "sample_aspect_ratio": "4:3", "side_data_list": [{"rotation": -90}]}
    _stub_run(monkeypatch, stdout=_probe_json(video=video))
    info = media.probe("x.mp4")
    assert (info.width, info.height) == (810, 1920)


@pytest.mark.parametrize("video,expected", [
    ({"width": 1920, "height": 803}, (1920, 802)),
    ({"width": 1920, "height": 1080}, (1920, 1080)),
    ({"width": 1081, "height": 1920, "side_data_list": [{"rotation": -90}]}, (1920, 1080)),
], ids=["odd", "even", "rotated"])
def test_height_is_the_even_one_the_render_graph_makes(monkeypatch, video, expected):
    _stub_run(monkeypatch, stdout=_probe_json(video=video))
    info = media.probe("x.mp4")
    assert (info.width, info.height) == expected


# ---------- Transcript ----------
PAYLOAD = {"results": {"channels": [{"detected_language": "en", "alternatives": [{"words": [
    {"word": "hello", "punctuated_word": "Hello,", "start": 1.0, "end": 1.4, "confidence": 0.98},
    {"word": "there", "start": 1.5, "end": 1.9, "confidence": 0.9},
]}]}]}}


def test_deepgram_response_is_parsed():
    parsed = transcribe.parse_response(PAYLOAD, 60.0)
    assert [w.text for w in parsed.words] == ["Hello,", "there"]
    assert parsed.language == "en"


@pytest.mark.parametrize("payload", [{}, {"results": {}}, {"results": {"channels": []}}])
def test_empty_deepgram_response_is_harmless(payload):
    assert transcribe.parse_response(payload, 60.0).words == []


def _speech(language="en", per_minute=150, confidence=0.95):
    return Transcript(
        words=[Word("w", i * 0.4, i * 0.4 + 0.3, confidence) for i in range(per_minute)],
        language=language, duration=60.0,
    )


def test_english_speech_is_recognised():
    assert _speech().is_english_speech


@pytest.mark.parametrize("transcript", [
    _speech(language="hi"),
    _speech(per_minute=10),
    _speech(confidence=0.2),
    Transcript(),
])
def test_other_audio_takes_the_no_speech_path(transcript):
    assert not transcript.is_english_speech


def test_fifty_words_may_be_someone_talking_and_fewer_are_stray():
    assert Transcript(words=[Word("w", 0.0, 0.3, 0.1)] * 50).may_be_talk
    assert not Transcript(words=[Word("w", 0.0, 0.3, 0.1)] * 49).may_be_talk


def test_foreign_speech_is_still_speech_but_not_english():
    assert _speech(language="hi").is_speech and not _speech(language="hi").is_english_speech
    assert _speech(language="").is_english_speech


def _talk_in_a_long_video(words, duration=7200.0):
    """Words at 150 a minute from the start of the video, then nothing."""
    return Transcript(words=[Word("w", i * 0.4, i * 0.4 + 0.3, 0.95) for i in range(words)], language="en", duration=duration)


def test_twenty_minutes_of_talk_in_a_two_hour_video_is_speech():
    assert _talk_in_a_long_video(3000).is_english_speech


def test_a_stray_announcement_in_a_long_video_is_not_speech():
    assert not _talk_in_a_long_video(75).is_speech


def test_scattered_words_across_a_long_video_are_not_speech():
    words = [Word("w", i * 10.0, i * 10.0 + 0.3, 0.95) for i in range(700)]
    assert not Transcript(words=words, language="en", duration=7200.0).is_speech


def test_transcript_cache_avoids_a_second_paid_call(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(settings, "deepgram_api_key", "key")
    monkeypatch.setattr(transcribe, "run_ffmpeg", lambda args: Path(args[-1]).write_bytes(b"a"))
    calls = []
    monkeypatch.setattr(transcribe, "_request", lambda path: calls.append(path) or PAYLOAD)
    info = MediaInfo(60.0, 1280, 720, 30.0, True)
    first = transcribe.transcribe(str(video), info)
    second = transcribe.transcribe(str(video), info)
    assert len(calls) == 1
    assert first.words == second.words


def test_refreshing_a_downloads_age_does_not_pay_again(tmp_path, monkeypatch):
    """ingest touches a reused download so cleanup keeps it, and that must not lose the transcript."""
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x" * 5000)
    monkeypatch.setattr(settings, "deepgram_api_key", "key")
    monkeypatch.setattr(transcribe, "run_ffmpeg", lambda args: Path(args[-1]).write_bytes(b"a"))
    calls = []
    monkeypatch.setattr(transcribe, "_request", lambda path: calls.append(path) or PAYLOAD)
    info = MediaInfo(60.0, 1280, 720, 30.0, True)
    transcribe.transcribe(str(video), info)
    os.utime(video, (1000, 1000))
    transcribe.transcribe(str(video), info)
    assert len(calls) == 1


def test_the_same_bytes_at_another_path_do_not_pay_again(tmp_path, monkeypatch):
    paths = [tmp_path / "Downloads" / "v.mp4", tmp_path / "Videos" / "copy.mp4"]
    for video in paths:
        video.parent.mkdir()
        video.write_bytes(b"x" * 5000)
    monkeypatch.setattr(settings, "deepgram_api_key", "key")
    monkeypatch.setattr(transcribe, "run_ffmpeg", lambda args: Path(args[-1]).write_bytes(b"a"))
    calls = []
    monkeypatch.setattr(transcribe, "_request", lambda path: calls.append(path) or PAYLOAD)
    info = MediaInfo(60.0, 1280, 720, 30.0, True)
    first = transcribe.transcribe(str(paths[0]), info)
    second = transcribe.transcribe(str(paths[1]), info)
    assert len(calls) == 1 and first.words == second.words


def test_more_clips_after_cleanup_do_not_pay_again_for_the_same_bytes(tmp_path, monkeypatch):
    _clear_jobs()
    video = settings.content_path / "long" / "Youtube_abc.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"x" * 5000)
    monkeypatch.setattr(settings, "deepgram_api_key", "key")
    monkeypatch.setattr(transcribe, "run_ffmpeg", lambda args: Path(args[-1]).write_bytes(b"a"))
    calls = []
    monkeypatch.setattr(transcribe, "_request", lambda path: calls.append(path) or PAYLOAD)
    info = MediaInfo(60.0, 1280, 720, 30.0, True)
    transcribe.transcribe(str(video), info)
    long_ago = time.time() - 8 * 24 * 3600
    for path in settings.content_path.rglob("*"):
        if path.is_file():
            os.utime(path, (long_ago, long_ago))
    scheduler.cleanup_job()
    assert not video.exists()
    video.write_bytes(b"x" * 5000)
    transcribe.transcribe(str(video), info)
    assert len(calls) == 1


def test_read_only_folder_cache_also_survives_a_refreshed_age(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x" * 5000)
    first = transcribe._cache_paths(str(video), transcribe._fingerprint(str(video)))
    os.utime(video, (1000, 1000))
    assert transcribe._cache_paths(str(video), transcribe._fingerprint(str(video))) == first


def test_same_sized_replacement_is_transcribed_again(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x" * 5000)
    monkeypatch.setattr(settings, "deepgram_api_key", "key")
    monkeypatch.setattr(transcribe, "run_ffmpeg", lambda args: Path(args[-1]).write_bytes(b"a"))
    calls = []
    monkeypatch.setattr(transcribe, "_request", lambda path: calls.append(path) or PAYLOAD)
    info = MediaInfo(60.0, 1280, 720, 30.0, True)
    transcribe.transcribe(str(video), info)
    video.write_bytes(b"y" * 5000)
    transcribe.transcribe(str(video), info)
    assert len(calls) == 2


def test_fingerprint_reads_only_the_ends_of_a_big_file(tmp_path):
    """Only the ends are hashed, so a 2-hour file costs milliseconds to fingerprint."""
    video = tmp_path / "big.mp4"
    size = transcribe._FINGERPRINT_BYTES * 3
    video.write_bytes(b"a" * size)
    before = transcribe._fingerprint(str(video))
    with open(video, "r+b") as handle:
        handle.seek(size // 2)
        handle.write(b"b")
    assert transcribe._fingerprint(str(video)) == before
    with open(video, "r+b") as handle:
        handle.seek(size - 1)
        handle.write(b"b")
    assert transcribe._fingerprint(str(video)) != before


def test_replaced_file_is_transcribed_again(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(settings, "deepgram_api_key", "key")
    monkeypatch.setattr(transcribe, "run_ffmpeg", lambda args: Path(args[-1]).write_bytes(b"a"))
    calls = []
    monkeypatch.setattr(transcribe, "_request", lambda path: calls.append(path) or PAYLOAD)
    info = MediaInfo(60.0, 1280, 720, 30.0, True)
    transcribe.transcribe(str(video), info)
    video.write_bytes(b"different and longer")
    transcribe.transcribe(str(video), info)
    assert len(calls) == 2


def test_old_cache_without_a_fingerprint_is_not_trusted(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    Path(f"{video}.transcript.json").write_text(json.dumps({"language": "en", "words": []}))
    monkeypatch.setattr(settings, "deepgram_api_key", "key")
    monkeypatch.setattr(transcribe, "run_ffmpeg", lambda args: Path(args[-1]).write_bytes(b"a"))
    calls = []
    monkeypatch.setattr(transcribe, "_request", lambda path: calls.append(path) or PAYLOAD)
    transcribe.transcribe(str(video), MediaInfo(60.0, 1280, 720, 30.0, True))
    assert calls


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_read_only_folder_still_keeps_the_paid_transcript(tmp_path, monkeypatch):
    folder = tmp_path / "ro"
    folder.mkdir()
    video = folder / "v.mp4"
    video.write_bytes(b"x")
    folder.chmod(0o555)
    monkeypatch.setattr(settings, "deepgram_api_key", "key")
    monkeypatch.setattr(transcribe, "run_ffmpeg", lambda args: Path(args[-1]).write_bytes(b"a"))
    calls = []
    monkeypatch.setattr(transcribe, "_request", lambda path: calls.append(path) or PAYLOAD)
    info = MediaInfo(60.0, 1280, 720, 30.0, True)
    try:
        assert transcribe.transcribe(str(video), info).words
        transcribe.transcribe(str(video), info)
    finally:
        folder.chmod(0o755)
    assert len(calls) == 1


@pytest.mark.parametrize("payload", [
    {"results": {"channels": [{"alternatives": [{"words": [{"word": "x", "start": "oops"}]}]}]}},
    {"results": [1]},
    [],
])
def test_strange_deepgram_replies_become_transcribe_errors(tmp_path, monkeypatch, payload):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(settings, "deepgram_api_key", "key")
    monkeypatch.setattr(transcribe, "run_ffmpeg", lambda args: Path(args[-1]).write_bytes(b"a"))
    monkeypatch.setattr(transcribe, "_request", lambda path: payload)
    with pytest.raises(transcribe.TranscribeError):
        transcribe.transcribe(str(video), MediaInfo(60.0, 1280, 720, 30.0, True))


class _DeepgramReply:
    def __init__(self, status_code):
        self.status_code = status_code
        self.text = "nope"


@pytest.mark.parametrize("status", [401, 402, 403])
def test_refused_key_or_no_credit_is_its_own_error(tmp_path, monkeypatch, status):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"x")
    monkeypatch.setattr(transcribe.httpx, "post", lambda *a, **k: _DeepgramReply(status))
    with pytest.raises(transcribe.DeepgramRefused, match=str(status)):
        transcribe._request(str(audio))


@pytest.mark.parametrize("status", [400, 429, 500, 503])
def test_other_deepgram_errors_are_not_called_a_refusal(tmp_path, monkeypatch, status):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"x")
    monkeypatch.setattr(transcribe.httpx, "post", lambda *a, **k: _DeepgramReply(status))
    with pytest.raises(transcribe.TranscribeError) as failed:
        transcribe._request(str(audio))
    assert not isinstance(failed.value, transcribe.DeepgramRefused)


def test_unreadable_deepgram_body_is_a_transcribe_error(tmp_path, monkeypatch):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"x")

    class Reply:
        status_code = 200
        text = "<html>"

        def json(self):
            raise ValueError("not json")

    monkeypatch.setattr(transcribe.httpx, "post", lambda *a, **k: Reply())
    with pytest.raises(transcribe.TranscribeError):
        transcribe._request(str(audio))


def test_no_key_and_no_audio_cost_nothing(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    monkeypatch.setattr(transcribe, "_request", lambda path: pytest.fail("should not call Deepgram"))
    assert transcribe.transcribe(str(video), MediaInfo(60.0, 1280, 720, 30.0, True)) is None
    monkeypatch.setattr(settings, "deepgram_api_key", "key")
    assert transcribe.transcribe(str(video), MediaInfo(60.0, 1280, 720, 30.0, False)) is None


# ---------- OpenCode ----------
def _fake_opencode(tmp_path, reply='{"answer": 1}', code=0):
    """A stand-in CLI that records how it was called."""
    record = tmp_path / "call.json"
    script = tmp_path / "opencode"
    script.write_text(f"""#!{sys.executable}
import json, os, sys
stdin = "" if "--file" in sys.argv else sys.stdin.read()
json.dump({{"argv": sys.argv[1:], "stdin": stdin, "cwd": os.getcwd(), "pwd": os.environ.get("PWD"),
            "no_project": os.environ.get("OPENCODE_DISABLE_PROJECT_CONFIG"),
            "config": os.environ.get("OPENCODE_CONFIG_CONTENT")}}, open({str(record)!r}, "w"))
print(json.dumps({{"type": "step_start"}}))
print(json.dumps({{"type": "text", "part": {{"text": {reply!r}}}}}))
sys.exit({code})
""")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script), record


def test_opencode_runs_locked_down(tmp_path, monkeypatch):
    binary, record = _fake_opencode(tmp_path)
    monkeypatch.setattr(settings, "opencode_bin", binary)
    monkeypatch.setenv("PWD", str(tmp_path))
    assert ai.ask_json("transcript text") == {"answer": 1}
    call = json.loads(record.read_text())
    config = json.loads(call["config"])
    assert config["permission"] == {"*": "deny"}
    assert "--standalone" in call["argv"]
    assert "--auto" not in call["argv"]
    assert call["stdin"] == "transcript text"
    assert "transcript text" not in call["argv"]
    assert Path(call["cwd"]).resolve() != Path.cwd().resolve()
    # OpenCode roots its session in $PWD, not the real working directory.
    assert Path(call["pwd"]).resolve() == Path(call["cwd"]).resolve()
    assert call["no_project"] == "1"


def test_opencode_attachments_are_passed_as_files(tmp_path, monkeypatch):
    binary, record = _fake_opencode(tmp_path)
    monkeypatch.setattr(settings, "opencode_bin", binary)
    ai.ask("look", files=["/x/a.jpg"], model="vision/model")
    argv = json.loads(record.read_text())["argv"]
    assert argv[argv.index("--file") + 1] == "/x/a.jpg"
    assert argv[argv.index("--model") + 1] == "vision/model"


def test_opencode_failure_returns_none(tmp_path, monkeypatch):
    binary, _ = _fake_opencode(tmp_path, code=3)
    monkeypatch.setattr(settings, "opencode_bin", binary)
    assert ai.ask("x") is None


def test_opencode_prose_reply_returns_none(tmp_path, monkeypatch):
    binary, _ = _fake_opencode(tmp_path, reply="sorry, I cannot")
    monkeypatch.setattr(settings, "opencode_bin", binary)
    assert ai.ask_json("x") is None


@pytest.mark.parametrize("stdout", [
    'null\n{"type":"text","part":{"text":"{\\"answer\\": 1}"}}\n',
    '{"type":"text","part":"oops"}\n{"type":"text","part":{"text":"{\\"answer\\": 1}"}}\n',
    '{"type":"text","part":{"text":5}}\n{"type":"text","part":{"text":"{\\"answer\\": 1}"}}\n',
])
def test_malformed_events_are_skipped(stdout):
    assert ai._text_from_events(stdout) == '{"answer": 1}'


def test_opencode_output_is_decoded_as_utf8_whatever_the_locale(tmp_path, monkeypatch):
    seen = {}

    def fake(command, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(command, 0, "", "")

    binary, _ = _fake_opencode(tmp_path)
    monkeypatch.setattr(settings, "opencode_bin", binary)
    monkeypatch.setattr(ai.subprocess, "run", fake)
    ai.ask("x")
    assert seen["encoding"] == "utf-8" and seen["errors"] == "replace"


def test_a_job_learns_why_the_ai_gave_nothing(tmp_path, monkeypatch):
    with ai.job_scope() as state:
        monkeypatch.setattr(settings, "opencode_bin", "definitely-not-installed")
        ai.ask("x")
        assert state.problem == "OpenCode is not installed"
        binary, _ = _fake_opencode(tmp_path, code=3)
        monkeypatch.setattr(settings, "opencode_bin", binary)
        ai.ask("x")
        assert state.problem.startswith("OpenCode failed")
        binary, _ = _fake_opencode(tmp_path, reply="not json at all")
        monkeypatch.setattr(settings, "opencode_bin", binary)
        assert ai.ask_json("x") is None
        assert "not valid JSON" in state.problem
        binary, _ = _fake_opencode(tmp_path)
        monkeypatch.setattr(settings, "opencode_bin", binary)
        assert ai.ask_json("x") == {"answer": 1}
        assert state.problem == ""


def test_opencode_failing_with_nothing_on_stderr_still_reads_well(tmp_path, monkeypatch):
    binary, _ = _fake_opencode(tmp_path, code=3)
    monkeypatch.setattr(settings, "opencode_bin", binary)
    with ai.job_scope() as state:
        ai.ask("x")
    assert state.problem == "OpenCode failed"


def test_an_error_event_from_opencode_is_named(monkeypatch):
    with ai.job_scope() as state:
        assert ai._text_from_events(json.dumps({"type": "error", "error": "login expired"})) == ""
        assert "login expired" in state.problem


def test_each_job_starts_with_a_clean_slate():
    with ai.job_scope() as first:
        first.problem = "something"
    with ai.job_scope() as second:
        assert second.problem == ""


def _opencode_hangs(monkeypatch, *replies):
    """OpenCode answers these replies in turn, and after them never answers at all."""
    from types import SimpleNamespace
    timeouts = []
    answers = iter(replies)

    def run(command, **kwargs):
        timeouts.append(kwargs["timeout"])
        answer = next(answers, None)
        if answer is None:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        text = json.dumps({"type": "text", "part": {"text": json.dumps(answer)}})
        return SimpleNamespace(returncode=0, stdout=text, stderr="")

    monkeypatch.setattr(ai, "opencode_path", lambda: "/usr/bin/opencode")
    monkeypatch.setattr(ai.subprocess, "run", run)
    return timeouts


def test_a_timeout_stops_the_ai_for_the_rest_of_the_job(monkeypatch):
    timeouts = _opencode_hangs(monkeypatch)
    with ai.job_scope() as state:
        assert ai.can_ask()
        assert ai.ask("first") is None
        assert state.stopped and "timed out" in state.problem and not ai.can_ask()
        assert ai.ask("second") is None and ai.ask_json("third") is None
    assert len(timeouts) == 1


def test_the_next_job_tries_the_ai_again(monkeypatch):
    timeouts = _opencode_hangs(monkeypatch)
    with ai.job_scope():
        ai.ask("x")
    with ai.job_scope():
        assert ai.can_ask()
        ai.ask("y")
    assert len(timeouts) == 2


def test_outside_a_job_every_call_is_tried(monkeypatch):
    timeouts = _opencode_hangs(monkeypatch)
    ai.ask("x")
    ai.ask("y")
    assert len(timeouts) == 2 and ai.can_ask()


def test_a_failed_call_does_not_stop_the_ai(tmp_path, monkeypatch):
    binary, _ = _fake_opencode(tmp_path, code=3)
    monkeypatch.setattr(settings, "opencode_bin", binary)
    with ai.job_scope() as state:
        ai.ask("x")
        assert not state.stopped and ai.can_ask()


def test_can_ask_is_false_without_opencode(monkeypatch):
    monkeypatch.setattr(ai, "opencode_path", lambda: None)
    assert not ai.can_ask()


def test_missing_opencode_is_not_an_error(monkeypatch):
    monkeypatch.setattr(settings, "opencode_bin", "definitely-not-installed")
    assert not ai.available()
    assert ai.ask("x") is None


# ---------- Ingest ----------
def test_links_and_paths_are_told_apart():
    assert ingest.is_url("https://youtu.be/x") and ingest.is_url("  HTTP://x.com/y")
    assert not ingest.is_url("/home/me/video.mp4")


@pytest.mark.parametrize("pasted", [
    "youtu.be/aqz-KE-bpKQ",
    "www.youtube.com/watch?v=abc",
    "instagram.com/reel/abc123",
    "  youtu.be/abc  ",
    '"youtu.be/abc"',
])
def test_links_without_a_scheme_are_still_links(monkeypatch, pasted):
    seen = []
    monkeypatch.setattr(ingest, "_from_url", lambda url: seen.append(url))
    ingest.fetch(pasted)
    assert seen and seen[0].startswith("https://") and seen[0].endswith(pasted.strip().strip('"'))


@pytest.mark.parametrize("quote", ['"{}"', "'{}'", "\u201c{}\u201d", '  "{}"  '])
def test_quotes_around_a_pasted_path_are_ignored(tmp_path, quote):
    video = tmp_path / "my talk.mp4"
    video.write_bytes(b"x")
    assert ingest.fetch(quote.format(video)).path == str(video)


def test_a_real_file_that_looks_like_a_link_stays_a_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "talks.com").mkdir()
    (tmp_path / "talks.com" / "v.mp4").write_bytes(b"x")
    assert ingest.fetch("talks.com/v.mp4").source == "local"


@pytest.mark.parametrize("path", ["clips/talk.mp4", "v1.2/talk.mp4", "talk.mp4"])
def test_a_missing_relative_path_is_not_taken_for_a_link(tmp_path, monkeypatch, path):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ingest.IngestError, match="file not found"):
        ingest.fetch(path)


def test_a_long_link_without_a_scheme_is_still_a_link(monkeypatch):
    long_link = "youtube.com/watch?v=abc&si=" + "x" * 5000
    seen = []
    monkeypatch.setattr(ingest, "_from_url", lambda url: seen.append(url))
    ingest.fetch(long_link)
    assert seen == [f"https://{long_link}"]


def test_missing_file_is_reported(tmp_path):
    with pytest.raises(ingest.IngestError):
        ingest.fetch(str(tmp_path / "nope.mp4"))


def test_local_file_id_is_stable(tmp_path):
    video = tmp_path / "my_long-talk.mp4"
    video.write_bytes(b"x")
    assert ingest.fetch(str(video)).source_id == ingest.fetch(str(video)).source_id
    assert ingest.fetch(str(video)).title == "my long talk"


def test_a_moved_or_touched_file_is_the_same_video(tmp_path):
    video = tmp_path / "Downloads" / "talk.mp4"
    video.parent.mkdir()
    video.write_bytes(b"talk" * 1000)
    original = ingest.fetch(str(video)).source_id
    os.utime(video, (1000, 1000))
    assert ingest.fetch(str(video)).source_id == original
    moved = tmp_path / "Videos" / "renamed.mp4"
    moved.parent.mkdir()
    video.rename(moved)
    assert ingest.fetch(str(moved)).source_id == original


def test_a_different_file_with_the_same_name_and_size_is_a_different_video(tmp_path):
    video = tmp_path / "talk.mp4"
    video.write_bytes(b"a" * 4000)
    first = ingest.fetch(str(video)).source_id
    video.write_bytes(b"b" * 4000)
    assert ingest.fetch(str(video)).source_id != first


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_a_file_that_cannot_be_read_is_reported(tmp_path):
    video = tmp_path / "locked.mp4"
    video.write_bytes(b"x")
    video.chmod(0)
    with pytest.raises(ingest.IngestError, match="could not read"):
        ingest.fetch(str(video))


def _fake_ydl(monkeypatch, probe_info, downloaded=None):
    calls = []

    class FakeDL:
        def __init__(self, options):
            assert options["noplaylist"] is True
            assert options["extract_flat"] == "in_playlist"
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            return False
        def extract_info(self, url, download):
            calls.append(("extract", download))
            return probe_info
        def process_ie_result(self, info, download):
            calls.append(("download", download))
            return downloaded
    import yt_dlp
    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeDL)
    return calls


@pytest.mark.parametrize("info,message", [
    ({"entries": [{}, {}]}, "playlist"),
    ({"id": "x", "is_live": True}, "live"),
])
def test_playlists_and_live_streams_are_refused_before_any_download(monkeypatch, info, message):
    calls = _fake_ydl(monkeypatch, info)
    with pytest.raises(ingest.IngestError, match=message):
        ingest.fetch("https://youtube.com/x")
    assert calls == [("extract", False)]


def test_short_links_are_refused_before_any_download(monkeypatch):
    calls = _fake_ydl(monkeypatch, {"id": "x", "duration": 28})
    with pytest.raises(ingest.IngestError, match="only 28s"):
        ingest.fetch("https://www.instagram.com/reel/x/")
    assert calls == [("extract", False)]


def test_single_video_is_downloaded_and_its_age_refreshed(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    os.utime(video, (1000, 1000))
    done = {"id": "abc", "title": "Talk", "extractor_key": "Youtube", "requested_downloads": [{"filepath": str(video)}]}
    calls = _fake_ydl(monkeypatch, {"id": "abc"}, done)
    source = ingest.fetch("https://youtube.com/watch?v=abc")
    assert calls == [("extract", False), ("download", True)]
    assert source.path == str(video) and source.source == "youtube"
    assert video.stat().st_mtime > 1000


def test_download_enables_the_js_runtimes_this_machine_has(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest.shutil, "which", lambda name: "/bin/node" if name == "node" else None)
    options = ingest._ydl_options(tmp_path)
    assert options["js_runtimes"] == {"node": {}}
    assert options["logger"] is ingest.log


def test_download_leaves_yt_dlps_default_when_no_runtime_is_installed(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest.shutil, "which", lambda name: None)
    assert "js_runtimes" not in ingest._ydl_options(tmp_path)


def _refusing_ydl(monkeypatch, message):
    class Refused:
        def __init__(self, options):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            return False
        def extract_info(self, url, download):
            raise RuntimeError(message)
    import yt_dlp
    monkeypatch.setattr(yt_dlp, "YoutubeDL", Refused)


@pytest.mark.parametrize("message", [
    "ERROR: [youtube] x: Sign in to confirm you're not a bot. Use --cookies-from-browser",
    "ERROR: [youtube] x: Unable to download webpage: HTTP Error 429: Too Many Requests",
])
def test_youtube_refusal_says_so_and_points_at_the_file(monkeypatch, message):
    _refusing_ydl(monkeypatch, message)
    with pytest.raises(ingest.IngestError) as refused:
        ingest.fetch("https://www.youtube.com/watch?v=x")
    assert "YouTube refused" in str(refused.value) and "file" in str(refused.value)
    assert "no credit" in str(refused.value)
    assert "COOKIES_FROM_BROWSER" not in str(refused.value)


@pytest.mark.parametrize("url,message,expected", [
    ("https://example.com/gone", "ERROR: [generic] Unable to download webpage: HTTP Error 404: Not Found", "HTTP Error 404"),
    ("https://youtu.be/x", "ERROR: [youtube] x: Video unavailable", "Video unavailable"),
    ("https://example.com/youtube", "ERROR: [generic] HTTP Error 429: Too Many Requests", "HTTP Error 429"),
])
def test_other_download_failures_report_the_real_reason(monkeypatch, url, message, expected):
    _refusing_ydl(monkeypatch, message)
    with pytest.raises(ingest.IngestError) as failed:
        ingest.fetch(url)
    assert expected in str(failed.value) and "file" in str(failed.value)
    assert "refused" not in str(failed.value) and "signed-in" not in str(failed.value)


def test_a_login_wall_on_another_site_does_not_blame_youtube(monkeypatch):
    _refusing_ydl(monkeypatch, "ERROR: [Instagram] x: You need to log in. Use --cookies-from-browser or --cookies")
    with pytest.raises(ingest.IngestError, match="This site refused"):
        ingest.fetch("https://www.instagram.com/reel/x/")


def test_a_full_disk_during_download_says_so(monkeypatch):
    _refusing_ydl(monkeypatch, "ERROR: unable to write data: [Errno 28] No space left on device")
    with pytest.raises(ingest.IngestError, match="disk filled up"):
        ingest.fetch("https://example.com/v.mp4")


# ---------- Job and queue ----------
def _source(tmp_path, source_id):
    path = tmp_path / f"{source_id}.mp4"
    path.write_bytes(b"x" * 2000)
    return ingest.SourceVideo(path=str(path), title="Talk", url="https://example.com/v", author="me",
                              source="local", source_id=source_id)


def _stub_pipeline(monkeypatch, moment_list=None):
    monkeypatch.setattr(job, "require_tools", lambda: None)
    monkeypatch.setattr(job, "probe", lambda path: INFO)
    monkeypatch.setattr(job, "transcribe", lambda path, info: None)
    monkeypatch.setattr(job, "analyse", lambda path, info: _signals())
    monkeypatch.setattr(job, "pick_visual", lambda *a, **k: list(moment_list or [Moment(10, 40, title="Clip one", kind="visual")]))

    def fake_render(src, info, signals, moment, words, out_path, edit=None):
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(b"v" * 2000)
        return render.ClipPlan([(moment.start, moment.end)], moment.duration, True, 404, "0", False, "1", False)

    monkeypatch.setattr(job, "render_moment", fake_render)


def test_job_says_when_an_hdr_source_cannot_be_mapped(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    hdr = MediaInfo(120.0, 1280, 720, 30.0, True, color_transfer="arib-std-b67")
    monkeypatch.setattr(job, "probe", lambda path: hdr)
    monkeypatch.setattr(render, "available_filters", lambda: frozenset())
    result = job.clip_source(_source(tmp_path, "hdr-no-filters"))
    assert result["ok"] and len([w for w in result["warnings"] if "HDR" in w]) == 1


@pytest.mark.parametrize("transfer,filters", [("arib-std-b67", {"zscale", "tonemap"}), ("bt709", set())])
def test_job_stays_quiet_when_there_is_nothing_to_map_or_it_can_be_mapped(tmp_path, monkeypatch, transfer, filters):
    _stub_pipeline(monkeypatch)
    source = MediaInfo(120.0, 1280, 720, 30.0, True, color_transfer=transfer)
    monkeypatch.setattr(job, "probe", lambda path: source)
    monkeypatch.setattr(render, "available_filters", lambda: frozenset(filters))
    result = job.clip_source(_source(tmp_path, f"quiet-{transfer}"))
    assert not [w for w in result["warnings"] if "HDR" in w]


def test_clips_wait_for_review_by_default(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(settings, "clip_auto_queue", False)
    result = job.clip_source(_source(tmp_path, "review"))
    assert result["ok"] and result["kind"] == "visual"
    with session_scope() as db:
        video = db.get(Video, result["clips"][0]["id"])
        assert video.status == VideoStatus.PENDING
        assert video.meta["clip_rendered"] is True
        assert video.transformed_path == video.local_path


def test_auto_queue_skips_review(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    result = job.clip_source(_source(tmp_path, "auto"), auto_queue=True)
    with session_scope() as db:
        video = db.get(Video, result["clips"][0]["id"])
        assert video.status == VideoStatus.TRANSFORMED
        assert video.transformed_at is not None


def test_approving_a_clip_does_not_render_it_again(tmp_path, monkeypatch):
    from tasks import pipeline
    _stub_pipeline(monkeypatch)
    result = job.clip_source(_source(tmp_path, "approve"))
    video_id = result["clips"][0]["id"]
    monkeypatch.setattr(pipeline, "get_transformer", lambda: pytest.fail("clip was re-rendered"))
    monkeypatch.setattr(settings, "use_mock", False)
    outcome = pipeline.transform_task(video_id)
    assert outcome["ok"] and outcome["action"] == "already rendered"
    with session_scope() as db:
        assert db.get(Video, video_id).status == VideoStatus.TRANSFORMED


def _a_file(tmp_path, name):
    path = tmp_path / f"{name}.mp4"
    path.write_bytes(name.encode() * 500)
    return str(path)


def test_a_file_with_no_link_or_creator_says_it_has_no_credit_and_waits_for_review(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    result = job.clip_source(_a_file(tmp_path, "nocredit"), auto_queue=True)
    assert result["ok"] and result["queued"] is False
    assert any("no credit" in w and "review" in w for w in result["warnings"])
    video_id = result["clips"][0]["id"]
    assert "Credit" not in _draft(video_id)[1]
    with session_scope() as db:
        assert db.get(Video, video_id).status == VideoStatus.PENDING


def test_a_row_whose_source_url_is_only_a_file_name_has_no_credit_either(tmp_path, monkeypatch):
    # _save_clip falls back to the file's name, and the metadata step only credits a real link.
    _stub_pipeline(monkeypatch)
    src = ingest.SourceVideo(path=_a_file(tmp_path, "byname"), title="Talk", url="talk.mp4", source="local", source_id="byname")
    result = job.clip_source(src, auto_queue=True)
    assert result["queued"] is False and any("no credit" in w for w in result["warnings"])
    assert "talk.mp4" not in _draft(result["clips"][0]["id"])[1]


def test_a_file_whose_creator_is_known_gets_its_credit_and_can_queue(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    src = ingest.SourceVideo(path=_a_file(tmp_path, "named"), title="Talk", author="ana", author_name="Ana",
                             source="local", source_id="named")
    result = job.clip_source(src, auto_queue=True)
    assert result["queued"] is True and not any("no credit" in w for w in result["warnings"])
    assert "Credit: Ana (@ana)" in _draft(result["clips"][0]["id"])[1]


def test_a_link_gets_its_credit_and_can_queue(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    src = ingest.SourceVideo(path=_a_file(tmp_path, "linked"), title="Talk", url="https://example.com/v",
                             source="generic", source_id="linked")
    result = job.clip_source(src, auto_queue=True)
    assert result["queued"] is True and not any("no credit" in w for w in result["warnings"])
    assert "https://example.com/v" in _draft(result["clips"][0]["id"])[1]


def test_a_file_that_makes_nothing_does_not_talk_about_credit(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(job, "pick_visual", lambda *a, **k: [])
    result = job.clip_source(_a_file(tmp_path, "nothing"))
    assert result["ok"] is False and not any("no credit" in w for w in result["warnings"])


def test_a_file_with_only_repeats_to_cut_does_not_talk_about_credit(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    path = _a_file(tmp_path, "onlyrepeats")
    assert job.clip_source(path)["made"] == 1
    monkeypatch.setattr(job, "pick_visual", lambda *a, **k: [Moment(15, 45, title="Again", kind="visual")])
    result = job.clip_source(path)
    assert result["ok"] is False and any("repeats" in w for w in result["warnings"])
    assert not any("no credit" in w for w in result["warnings"])


def test_clip_title_reaches_the_metadata_draft(tmp_path, monkeypatch):
    from app.models import MetadataDraft
    from sqlalchemy import select
    _stub_pipeline(monkeypatch)
    result = job.clip_source(_source(tmp_path, "meta"))
    with session_scope() as db:
        draft = db.execute(select(MetadataDraft).where(MetadataDraft.video_id == result["clips"][0]["id"])).scalar_one()
        assert "Clip one" in draft.title


def _approve(video_id):
    with session_scope() as db:
        video = db.get(Video, video_id)
        video.status = VideoStatus.APPROVED
        video.curated_at = datetime.now(timezone.utc)


def test_scheduler_moves_an_approved_clip_to_ready_without_rendering(tmp_path, monkeypatch):
    from tasks import pipeline
    with session_scope() as db:
        db.query(Video).filter(Video.status == VideoStatus.APPROVED).delete()
    _stub_pipeline(monkeypatch)
    result = job.clip_source(_source(tmp_path, "sched"))
    video_id, path = result["clips"][0]["id"], result["clips"][0]["path"]
    _approve(video_id)
    monkeypatch.setattr(pipeline, "get_transformer", lambda: pytest.fail("clip was re-rendered"))
    monkeypatch.setattr(settings, "use_mock", False)
    scheduler.transform_job()
    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == VideoStatus.TRANSFORMED and video.transformed_path == path


def test_finished_clips_do_not_count_as_the_scrapers_backlog(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    with session_scope() as db:
        before = scheduler._scraper_pending(db)
    job.clip_source(_source(tmp_path, "backlog"))
    with session_scope() as db:
        assert scheduler._scraper_pending(db) == before
        db.add(Video(source="mock", source_id="plain-pending", source_url="x", status=VideoStatus.PENDING))
        db.flush()
        assert scheduler._scraper_pending(db) == before + 1


def test_auto_approve_leaves_clips_for_review(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    result = job.clip_source(_source(tmp_path, "autoapprove"))
    monkeypatch.setattr(settings, "auto_approve", True)
    monkeypatch.setattr(settings, "auto_approve_veto_hours", 0)
    outcome = scheduler.auto_approve_job()
    assert outcome["reasons"].get("clip awaits review", 0) >= 1
    with session_scope() as db:
        assert db.get(Video, result["clips"][0]["id"]).status == VideoStatus.PENDING


def _auto_approve_runs(monkeypatch):
    monkeypatch.setattr(settings, "auto_approve", True)
    monkeypatch.setattr(settings, "auto_approve_veto_hours", 0)
    monkeypatch.setattr(settings, "target_languages", '["en"]')
    return scheduler.auto_approve_job()


def _still_waiting(result):
    with session_scope() as db:
        video = db.get(Video, result["clips"][0]["id"])
        assert video.status == VideoStatus.PENDING
        assert "auto_rejected" not in video.meta


@pytest.mark.parametrize("transcript", [
    _speech(language="hi"),
    Transcript(words=[Word("la", 10.0 + i, 10.3 + i, 0.4) for i in range(6)], language="hi", duration=120.0),
], ids=["speech", "a-few-stray-words"])
def test_auto_approve_does_not_reject_a_clip_the_job_said_waits_for_review(tmp_path, monkeypatch, transcript):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(job, "transcribe", lambda path, info: transcript)
    result = job.clip_source(_source(tmp_path, f"held-{len(transcript.words)}"), auto_queue=True)
    assert result["language"] == "hi" and any("review" in w for w in result["warnings"])
    outcome = _auto_approve_runs(monkeypatch)
    assert outcome["reasons"].get("clip awaits review", 0) >= 1
    _still_waiting(result)


def test_auto_approve_does_not_reject_a_clip_with_no_known_language(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    _transcription_fails(monkeypatch, transcribe.TranscribeError("Deepgram returned 503"))
    result = job.clip_source(_source(tmp_path, "unknownlang"), auto_queue=True)
    monkeypatch.setattr(settings, "allow_unknown_language", False)
    _auto_approve_runs(monkeypatch)
    _still_waiting(result)


def test_auto_approve_leaves_even_a_flagged_clip_to_a_person(tmp_path, monkeypatch):
    # Only a person can send it on, and a rejected clip takes its footage out of later runs.
    _stub_pipeline(monkeypatch, [Moment(10, 40, title="Why casino math beats you", kind="visual")])
    result = job.clip_source(_source(tmp_path, "flagged"))
    _auto_approve_runs(monkeypatch)
    _still_waiting(result)


@pytest.mark.parametrize("status", [
    VideoStatus.REJECTED, VideoStatus.APPROVED, VideoStatus.TRANSFORMED,
    VideoStatus.PUBLISHING, VideoStatus.PUBLISHED,
])
@pytest.mark.parametrize("auto_queue", [True, False])
def test_rerun_never_undoes_a_decision_or_renders_again(tmp_path, monkeypatch, status, auto_queue):
    _stub_pipeline(monkeypatch)
    source_id = f"keep-{status.value}-{auto_queue}"
    first = job.clip_source(_source(tmp_path, source_id))
    video_id = first["clips"][0]["id"]
    with session_scope() as db:
        db.get(Video, video_id).status = status
    monkeypatch.setattr(job, "render_moment", lambda *a: pytest.fail("rendered again"))
    result = job.clip_source(_source(tmp_path, source_id), auto_queue=auto_queue)
    assert result["ok"] == (status not in (VideoStatus.REJECTED, VideoStatus.PUBLISHED))
    with session_scope() as db:
        assert db.get(Video, video_id).status == status


def test_rejected_and_published_clips_are_not_shown_as_new_output(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    first = job.clip_source(_source(tmp_path, "shown"))
    with session_scope() as db:
        db.get(Video, first["clips"][0]["id"]).status = VideoStatus.REJECTED
    result = job.clip_source(_source(tmp_path, "shown"))
    assert result["ok"] is False and result["clips"] == []
    assert "nothing new" in result["error"]
    assert any("already rejected" in w for w in result["warnings"])


def test_job_that_made_nothing_is_not_a_success_in_the_queue(tmp_path, monkeypatch):
    _clear_jobs()
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(job, "fetch", lambda source: _source(tmp_path, "nothing"))
    first = job.clip_source(_source(tmp_path, "nothing"))
    with session_scope() as db:
        db.get(Video, first["clips"][0]["id"]).status = VideoStatus.REJECTED
    again = job.enqueue("paste it again")
    job.clip_queue_job()
    with session_scope() as db:
        row = db.get(ClipJob, again)
        assert row.status == "failed" and "nothing new" in row.error


def _reject(*clips):
    with session_scope() as db:
        for clip in clips:
            db.get(Video, clip["id"]).status = VideoStatus.REJECTED


def _overlaps(clip, others):
    return any(min(clip["end"], other["end"]) - max(clip["start"], other["start"]) > 0 for other in others)


def _ai_picks(monkeypatch, *picks):
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **k: (
        {"clips": list(picks)} if "choose the moments" in prompt else {"keep": [0, 1, 2]}))


def test_rejected_motion_clip_does_not_block_a_speech_clip_of_that_footage(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    spoken = job.transcribe
    _transcription_fails(monkeypatch, transcribe.TranscribeError("Deepgram returned 503"))
    first = job.clip_source(_source(tmp_path, "outage"), count=2)
    assert first["kind"] == "visual"
    _reject(*first["clips"])
    monkeypatch.setattr(job, "transcribe", spoken)
    result = job.clip_source(_source(tmp_path, "outage"), count=2)
    assert result["ok"] and result["kind"] == "speech" and result["made"] == 2
    assert all(_overlaps(clip, first["clips"]) for clip in result["clips"])
    with session_scope() as db:
        assert db.get(Video, first["clips"][0]["id"]).status == VideoStatus.REJECTED


def test_rejected_rule_based_clip_does_not_block_an_ai_pick(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    first = job.clip_source(_source(tmp_path, "rules"), count=1)
    assert first["clips"][0]["reason"].startswith(moments.RULE_BASED)
    _reject(*first["clips"])
    _ai_picks(monkeypatch, {"first": 1, "last": 7, "title": "AI", "score": 90, "why": "payoff"})
    result = job.clip_source(_source(tmp_path, "rules"), count=1)
    assert [c["title"] for c in result["clips"]] == ["AI"]
    assert _overlaps(result["clips"][0], first["clips"])


def test_rejecting_a_whole_batch_of_rule_based_clips_still_gives_new_ones(tmp_path, monkeypatch):
    renders = _speech_job(monkeypatch)
    first = job.clip_source(_source(tmp_path, "ruleall"), count=3)
    _reject(*first["clips"])
    second = job.clip_source(_source(tmp_path, "ruleall"), count=3)
    assert second["ok"] and second["made"] == 3 and len(renders) == 6
    assert _overlap_free(first["clips"] + second["clips"])
    assert not any("already rejected" in w for w in second["warnings"])


def test_rejecting_one_rule_based_clip_does_not_use_up_a_slot(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    first = job.clip_source(_source(tmp_path, "ruleone"), count=3)
    _reject(first["clips"][0])
    second = job.clip_source(_source(tmp_path, "ruleone"), count=3)
    assert second["made"] == 3 and _overlap_free(first["clips"] + second["clips"])


def test_a_failing_ai_does_not_bring_rejected_rule_based_clips_back(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    first = job.clip_source(_source(tmp_path, "rulefail"), count=2)
    _reject(*first["clips"])
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **k: None)
    second = job.clip_source(_source(tmp_path, "rulefail"), count=2)
    assert second["made"] == 2 and _overlap_free(first["clips"] + second["clips"])


def test_the_ai_picking_the_exact_clip_rejected_gets_a_new_one_instead(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    words = _long_transcript(120)
    first = job.clip_source(_source(tmp_path, "ruleagain"), count=1)
    _reject(*first["clips"])
    sentences = build_sentences(words)
    start, end = moments._fit_range(0, 0, sentences, words, 600.0)
    _ai_picks(monkeypatch, {"first": start, "last": end, "title": "Same", "score": 90})
    second = job.clip_source(_source(tmp_path, "ruleagain"), count=1)
    assert second["made"] == 1 and second["clips"][0]["title"] != "Same"
    assert not any("already rejected" in w for w in second["warnings"])


def test_rejected_speech_clip_rules_out_a_motion_cut_of_its_footage(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    first = job.clip_source(_source(tmp_path, "worse"), count=1)
    _reject(*first["clips"])
    _transcription_fails(monkeypatch, transcribe.TranscribeError("Deepgram returned 503"))
    second = job.clip_source(_source(tmp_path, "worse"), count=2)
    assert second["kind"] == "visual" and second["made"] == 2
    assert _overlap_free(first["clips"] + second["clips"])


def test_used_up_and_rejected_rule_based_speech_does_not_fall_back_to_motion(tmp_path, monkeypatch):
    _real_picking(monkeypatch, seconds=130)
    words = _long_transcript(30)
    monkeypatch.setattr(job, "transcribe", lambda path, info: Transcript(words=words, language="en", duration=130.0))
    first = job.clip_source(_source(tmp_path, "gonetoo"), count=20)
    _reject(*first["clips"])
    monkeypatch.setattr(job, "pick_visual", lambda *a, **k: pytest.fail("fell back to motion cuts"))
    result = job.clip_source(_source(tmp_path, "gonetoo"), count=5)
    assert result["ok"] is False and "nothing new" in result["error"]


def test_a_new_cut_of_rejected_footage_waits_for_review_even_with_auto_queue(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    spoken = job.transcribe
    _transcription_fails(monkeypatch, transcribe.TranscribeError("Deepgram returned 503"))
    first = job.clip_source(_source(tmp_path, "heldrej"), count=1)
    _reject(*first["clips"])
    monkeypatch.setattr(job, "transcribe", spoken)
    result = job.clip_source(_source(tmp_path, "heldrej"), count=6, auto_queue=True)
    over, clear = [], []
    for clip in result["clips"]:
        (over if _overlaps(clip, first["clips"]) else clear).append(clip)
    assert over and clear
    with session_scope() as db:
        assert all(db.get(Video, c["id"]).status == VideoStatus.PENDING for c in over)
        assert all(db.get(Video, c["id"]).status == VideoStatus.TRANSFORMED for c in clear)
    assert any("rejected" in w and "review" in w for w in result["warnings"])


def _opencode_for_edits(monkeypatch, pick, edits_answer):
    """The real ai.ask with a fake CLI, which picks ``pick`` and answers edits only while ``edits_answer()``."""
    from types import SimpleNamespace
    prompts = []

    def run(command, **kwargs):
        prompts.append(kwargs["input"])
        if "choose the moments" in kwargs["input"]:
            answer = {"clips": [_ai_clip(*pick())]}
        elif edits_answer():
            answer = {"keep": [0, 1, 2, 3, 4, 5, 6]}
        else:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return SimpleNamespace(returncode=0, stdout=json.dumps({"type": "text", "part": {"text": json.dumps(answer)}}), stderr="")

    monkeypatch.setattr(ai, "opencode_path", lambda: "/usr/bin/opencode")
    monkeypatch.setattr(ai.subprocess, "run", run)
    return prompts


def test_a_rejected_clip_whose_edit_fell_back_does_not_block_a_real_edit_of_that_footage(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    picks, edits = iter([(6, 12), (7, 13)]), iter([False, True])
    prompts = _opencode_for_edits(monkeypatch, lambda: next(picks), lambda: next(edits))
    first = job.clip_source(_source(tmp_path, "plainedit"), count=1)
    assert first["ai_used"] is False and any("timed out" in w for w in first["warnings"])
    _reject(*first["clips"])
    prompts.clear()
    second = job.clip_source(_source(tmp_path, "plainedit"), count=1, auto_queue=True)
    assert "[6] " in prompts[0], "the footage should be offered to the AI again"
    assert second["made"] == 1 and second["ai_used"] is True and second["clips"][0]["reason"] == "good"
    assert _overlaps(second["clips"][0], first["clips"])
    with session_scope() as db:
        assert db.get(Video, first["clips"][0]["id"]).status == VideoStatus.REJECTED
        assert db.get(Video, second["clips"][0]["id"]).status == VideoStatus.PENDING


def test_the_rules_stay_off_footage_of_a_rejected_clip_whose_edit_fell_back(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    _opencode_for_edits(monkeypatch, lambda: (6, 12), lambda: False)
    first = job.clip_source(_source(tmp_path, "plainrules"), count=1)
    assert first["ai_used"] is False
    _reject(*first["clips"])
    monkeypatch.setattr(ai, "opencode_path", lambda: None)
    second = job.clip_source(_source(tmp_path, "plainrules"), count=2)
    assert second["made"] == 2 and _overlap_free(first["clips"] + second["clips"])


def test_the_ai_picking_the_exact_clip_it_lost_the_edit_of_leaves_the_rejection_standing(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    edits = iter([False, True, True])
    _opencode_for_edits(monkeypatch, lambda: (6, 12), lambda: next(edits))
    first = job.clip_source(_source(tmp_path, "plainsame"), count=1)
    _reject(*first["clips"])
    second = job.clip_source(_source(tmp_path, "plainsame"), count=1)
    assert second["made"] == 1 and second["clips"][0]["id"] != first["clips"][0]["id"]
    assert not any("already rejected" in w for w in second["warnings"])
    with session_scope() as db:
        assert db.get(Video, first["clips"][0]["id"]).status == VideoStatus.REJECTED


def test_a_rejected_clip_the_ai_really_edited_keeps_its_footage_from_the_ai(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    picks = iter([(6, 12), (7, 13), (40, 46)])
    prompts = _opencode_for_edits(monkeypatch, lambda: next(picks), lambda: True)
    first = job.clip_source(_source(tmp_path, "realedit"), count=1)
    assert first["ai_used"] is True
    _reject(*first["clips"])
    prompts.clear()
    second = job.clip_source(_source(tmp_path, "realedit"), count=1)
    assert "[6] " not in prompts[0] and "[40] " in prompts[0]
    assert not any(_overlaps(clip, first["clips"]) for clip in second["clips"])


def test_rejecting_a_good_clip_still_rules_out_its_footage(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(job, "transcribe", lambda path, info: _speech())
    monkeypatch.setattr(job, "pick_speech", lambda *a, **k: [Moment(10, 40, title="First", kind="speech", reason="payoff")])
    first = job.clip_source(_source(tmp_path, "seen"))
    with session_scope() as db:
        db.get(Video, first["clips"][0]["id"]).status = VideoStatus.REJECTED
    monkeypatch.setattr(job, "pick_speech", lambda *a, **k: [Moment(15, 45, title="Second", kind="speech", reason="payoff")])
    result = job.clip_source(_source(tmp_path, "seen"))
    assert result["clips"] == [] and any("repeats clip" in w for w in result["warnings"])


def test_unreviewed_motion_clip_still_blocks_until_someone_rejects_it(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch, [Moment(100, 118, title="Motion", kind="visual")])
    job.clip_source(_source(tmp_path, "unseen"))
    monkeypatch.setattr(job, "transcribe", lambda path, info: _speech())
    monkeypatch.setattr(job, "pick_speech", lambda *a, **k: [Moment(105, 119, title="Talk", kind="speech")])
    result = job.clip_source(_source(tmp_path, "unseen"))
    assert result["clips"] == [] and any("repeats clip" in w for w in result["warnings"])


def test_failed_clip_renders_again(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    first = job.clip_source(_source(tmp_path, "refail"))
    video_id = first["clips"][0]["id"]
    with session_scope() as db:
        db.get(Video, video_id).status = VideoStatus.FAILED
    assert job.clip_source(_source(tmp_path, "refail"))["clips"][0]["id"] == video_id
    with session_scope() as db:
        assert db.get(Video, video_id).status == VideoStatus.PENDING


def test_skipping_review_on_a_second_paste_leaves_the_unreviewed_clip_waiting(tmp_path, monkeypatch):
    _real_picking(monkeypatch)
    first = job.clip_source(_source(tmp_path, "promote"), count=1)
    clip = first["clips"][0]
    before = os.stat(clip["path"]).st_mtime_ns
    result = job.clip_source(_source(tmp_path, "promote"), count=1, auto_queue=True)
    assert result["made"] == 1 and result["clips"][0]["id"] != clip["id"]
    assert os.stat(clip["path"]).st_mtime_ns == before
    with session_scope() as db:
        assert db.get(Video, clip["id"]).status == VideoStatus.PENDING
        assert db.get(Video, result["clips"][0]["id"]).status == VideoStatus.TRANSFORMED


def test_picking_an_unreviewed_clip_again_keeps_its_file_and_its_place(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    clip = job.clip_source(_source(tmp_path, "samepick"))["clips"][0]
    monkeypatch.setattr(job, "render_moment", lambda *a, **k: pytest.fail("rendered again"))
    result = job.clip_source(_source(tmp_path, "samepick"), auto_queue=True)
    assert result["queued"] is False and result["made"] == 0
    with session_scope() as db:
        assert db.get(Video, clip["id"]).status == VideoStatus.PENDING


def test_lost_clip_waiting_for_review_keeps_waiting_when_review_is_skipped(tmp_path, monkeypatch):
    _real_picking(monkeypatch)
    _transcription_fails(monkeypatch, transcribe.TranscribeError("Deepgram returned 503"))
    clip = job.clip_source(_source(tmp_path, "heldlost"), count=1, auto_queue=True)["clips"][0]
    os.unlink(clip["path"])
    monkeypatch.setattr(job, "transcribe", lambda path, info: None)
    result = job.clip_source(_source(tmp_path, "heldlost"), count=1, auto_queue=True)
    assert os.path.exists(clip["path"])
    with session_scope() as db:
        video = db.get(Video, clip["id"])
        assert video.status == VideoStatus.PENDING and video.transformed_at is None
    assert clip["id"] in [c["id"] for c in result["clips"]]
    assert result["made"] == 1


def test_restoring_an_approved_clip_over_rejected_footage_does_not_claim_it_waits(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    spoken = job.transcribe
    _transcription_fails(monkeypatch, transcribe.TranscribeError("Deepgram returned 503"))
    _reject(*job.clip_source(_source(tmp_path, "keepsplace"), count=1)["clips"])
    monkeypatch.setattr(job, "transcribe", spoken)
    clip = job.clip_source(_source(tmp_path, "keepsplace"), count=1)["clips"][0]
    _approve(clip["id"])
    os.unlink(clip["path"])
    result = job.clip_source(_source(tmp_path, "keepsplace"), count=1, auto_queue=True)
    assert os.path.exists(clip["path"])
    assert not any("clip 1 covers" in w for w in result["warnings"])  # the restored one comes first
    with session_scope() as db:
        assert db.get(Video, clip["id"]).status == VideoStatus.APPROVED


def test_lost_file_renders_again_and_keeps_its_status(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    first = job.clip_source(_source(tmp_path, "lost"))
    clip = first["clips"][0]
    _approve(clip["id"])
    os.unlink(clip["path"])
    job.clip_source(_source(tmp_path, "lost"))
    assert os.path.exists(clip["path"])
    with session_scope() as db:
        assert db.get(Video, clip["id"]).status == VideoStatus.APPROVED


def test_slightly_different_moment_does_not_make_a_second_clip(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch, [Moment(11.3, 40.0, title="Same idea", kind="visual")])
    job.clip_source(_source(tmp_path, "repeat"), auto_queue=True)
    _stub_pipeline(monkeypatch, [Moment(14.9, 40.0, title="Same idea again", kind="visual")])
    result = job.clip_source(_source(tmp_path, "repeat"), auto_queue=True)
    assert result["ok"] is False and result["clips"] == []
    assert any("repeats clip" in w for w in result["warnings"])


def test_too_little_speech_falls_back_to_visual_with_captions(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    speech = Transcript(words=_words("short words only " * 40, start=1.0), language="en", duration=60.0)
    monkeypatch.setattr(job, "transcribe", lambda path, info: speech)
    monkeypatch.setattr(job, "pick_speech", lambda *a, **k: [])
    used = {}
    original = job.render_moment

    def spy(src, info, signals, moment, words, out_path, edit=None):
        used["words"] = len(words)
        return original(src, info, signals, moment, words, out_path, edit=edit)

    monkeypatch.setattr(job, "render_moment", spy)
    result = job.clip_source(_source(tmp_path, "fallback"))
    assert result["ok"] and result["kind"] == "visual"
    assert any("too little continuous speech" in w for w in result["warnings"])
    assert used["words"] > 0


def test_words_past_the_end_of_the_picture_are_dropped(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    words = _words("word " * 100, start=1.0) + [Word("late", 500.0, 500.5)]
    monkeypatch.setattr(job, "transcribe", lambda path, info: Transcript(words=words, language="en", duration=120.0))
    seen = {}
    monkeypatch.setattr(job, "pick_speech", lambda w, *a, **k: seen.setdefault("words", w) and [Moment(1, 30, kind="speech")])
    job.clip_source(_source(tmp_path, "pastend"))
    assert all(w.end <= INFO.duration for w in seen["words"])


def test_unexpected_error_on_one_clip_keeps_the_others(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch, [Moment(0, 30, title="A", kind="visual"), Moment(40, 70, title="B", kind="visual"),
                                 Moment(80, 110, title="C", kind="visual")])
    original = job.render_moment

    def flaky(src, info, signals, moment, words, out_path, edit=None):
        if moment.title == "B":
            raise OSError("disk trouble")
        return original(src, info, signals, moment, words, out_path, edit=edit)

    monkeypatch.setattr(job, "render_moment", flaky)
    result = job.clip_source(_source(tmp_path, "oserror"))
    assert result["ok"] and [c["title"] for c in result["clips"]] == ["A", "C"]
    assert any("disk trouble" in w for w in result["warnings"])


def test_crash_after_some_clips_still_reports_them(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    from tasks import pipeline
    real = job._existing_row
    calls = []

    def boom(src, moment):
        calls.append(moment)
        if len(calls) > 1:
            raise RuntimeError("late crash")
        return real(src, moment)

    monkeypatch.setattr(job, "pick_visual", lambda *a, **k: [Moment(0, 30, title="A", kind="visual"), Moment(40, 70, title="B", kind="visual")])
    monkeypatch.setattr(job, "_existing_row", boom)
    result = job.clip_source(_source(tmp_path, "latecrash"))
    assert result["ok"] and [c["title"] for c in result["clips"]] == ["A"]
    assert result["error"] == "late crash"
    # The job card shows warnings on a finished job, and a job with clips finishes as done.
    assert any("late crash" in w for w in result["warnings"])


def test_interrupt_passes_through_clip_source(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)

    def stopped(*a, **k):
        raise Interrupted("ffmpeg was stopped")

    monkeypatch.setattr(job, "render_moment", stopped)
    with pytest.raises(Interrupted):
        job.clip_source(_source(tmp_path, "stopped"))


def _stages_of(*args, **kwargs):
    stages = []
    result = job.clip_source(*args, progress=stages.append, **kwargs)
    return stages, result


def test_stages_name_the_slow_step_of_a_speech_clip(tmp_path, monkeypatch):
    from app.clipper.edit import Cutaway, EditPlan
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(settings, "deepgram_api_key", "key")
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(job, "transcribe", lambda path, info: _speech())
    monkeypatch.setattr(job, "pick_speech", lambda *a, **k: [Moment(10, 40, title="T", kind="speech", by_ai=True)])
    plan = EditPlan(words=[], segments=[(10.0, 30.0)], cutaways=[Cutaway(11.0, 2.0, "rain")], ai_used=True)
    monkeypatch.setattr(job, "build_edit", lambda *a, **k: plan)
    monkeypatch.setattr(job, "attach_stock", lambda edit, session: edit.cutaways.clear() or [])
    stages, result = _stages_of(_source(tmp_path, "stages"))
    assert result["ok"]
    assert stages == [
        "transcribing with Deepgram", "measuring motion and sound", "AI picking moments",
        "AI editing clip 1 of 1", "finding B-roll for clip 1 of 1", "rendering clip 1 of 1",
    ]


def test_stages_do_not_promise_steps_that_will_not_happen(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    stages, _ = _stages_of(_source(tmp_path, "plainstages"))
    assert stages == ["measuring motion and sound", "picking moments", "rendering clip 1 of 1"]


@pytest.mark.parametrize("pasted", ["https://youtu.be/abc", ' "https://youtu.be/abc" ', "youtu.be/abc"])
def test_a_link_says_it_is_downloading(tmp_path, monkeypatch, pasted):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(job, "fetch", lambda source: _source(tmp_path, f"linkstage{len(pasted)}"))
    stages, _ = _stages_of(pasted)
    assert stages[0] == "downloading the video"


@pytest.mark.parametrize("quote", ["{}", '"{}"'])
def test_a_local_file_does_not_say_it_is_downloading(tmp_path, monkeypatch, quote):
    _stub_pipeline(monkeypatch)
    video = tmp_path / "talk.mp4"
    video.write_bytes(quote.encode() * 500)  # different bytes, or the second run would be asking for more of the first
    stages, result = _stages_of(quote.format(video))
    assert result["ok"] and "downloading the video" not in stages


def test_a_speech_clip_edited_without_the_ai_does_not_say_ai(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(job, "transcribe", lambda path, info: _speech())
    monkeypatch.setattr(job, "pick_speech", lambda *a, **k: [Moment(10, 40, title="T", kind="speech")])
    stages, _ = _stages_of(_source(tmp_path, "rulestages"))
    assert "editing clip 1 of 1" in stages and not any("AI" in stage for stage in stages)


def test_longest_stage_fits_its_column(tmp_path, monkeypatch):
    from app.clipper.edit import Cutaway, EditPlan
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(settings, "deepgram_api_key", "key")
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(job, "fetch", lambda source: _source(tmp_path, "longstage"))
    monkeypatch.setattr(job, "transcribe", lambda path, info: _speech())
    monkeypatch.setattr(job, "pick_speech", lambda *a, **k: [
        Moment(i * 40, i * 40 + 30, title="T", kind="speech", by_ai=True) for i in range(20)])
    monkeypatch.setattr(job, "build_edit", lambda *a, **k: EditPlan(
        words=[], segments=[(10.0, 30.0)], cutaways=[Cutaway(11.0, 2.0, "rain")], ai_used=True))
    monkeypatch.setattr(job, "attach_stock", lambda edit, session: edit.cutaways.clear() or [])
    stages, result = _stages_of("https://youtu.be/abc", count=20)
    assert len(result["clips"]) == 20 and "finding B-roll for clip 20 of 20" in stages
    assert max(map(len, stages)) <= ClipJob.__table__.c.stage.type.length


# ---------- More clips from the same video ----------
def _real_picking(monkeypatch, seconds=600):
    """Everything stubbed except the choosing."""
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(job, "pick_speech", moments.pick_speech)
    monkeypatch.setattr(job, "pick_visual", moments.pick_visual)
    monkeypatch.setattr(job, "probe", lambda path: MediaInfo(float(seconds), 1280, 720, 30.0, True))
    monkeypatch.setattr(job, "analyse", lambda path, info: _signals(seconds))
    renders = []
    original = job.render_moment

    def counting(src, info, signals, moment, words, out_path, edit=None):
        renders.append(moment)
        return original(src, info, signals, moment, words, out_path, edit=edit)

    monkeypatch.setattr(job, "render_moment", counting)
    return renders


def _overlap_free(clips):
    spans = sorted((c["start"], c["end"]) for c in clips)
    return all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))


def test_pasting_a_video_again_gives_the_next_clips(tmp_path, monkeypatch):
    renders = _real_picking(monkeypatch)
    first = job.clip_source(_source(tmp_path, "next"), count=2)
    second = job.clip_source(_source(tmp_path, "next"), count=2)
    assert len(first["clips"]) == 2 and len(second["clips"]) == 2 and len(renders) == 4
    assert _overlap_free(first["clips"] + second["clips"])
    assert second["clips"][0]["title"] == "Talk - part 3"
    assert second["made"] == 2 and second["earlier"] == 2 and second["asked"] == 2
    assert second["more_possible"] is True


def _talk_with_no_pauses(monkeypatch):
    """Sentences this close let a clip's tail padding reach past where the next sentence's lead-in starts."""
    words, now = [], 10.0
    for index in range(120):
        batch = _words(f"Sentence number {index} says something rather useful right here.", start=now)
        words += batch
        now = batch[-1].end + 0.05
    monkeypatch.setattr(job, "transcribe", lambda path, info: Transcript(words=words, language="en", duration=600.0))
    first, second = build_sentences(words)[:2]
    assert second.start - first.end < moments.LEAD_IN_SEC < moments.TAIL_SEC


def _spans_touch(clip, other):
    return clip["end"] == other["start"] or other["end"] == clip["start"]


def test_the_rules_can_cut_up_to_the_edge_of_an_earlier_clip(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    _talk_with_no_pauses(monkeypatch)
    source = _source(tmp_path, "touchrules")
    made, earlier = [], []
    for _paste in range(3):
        result = job.clip_source(source, count=2)
        made.append(result["made"])
        assert not any("repeats" in w for w in result["warnings"])
        assert any(_spans_touch(clip, old) for clip in result["clips"] for old in earlier) or not earlier
        earlier += result["clips"]
    assert made == [2, 2, 2] and _overlap_free(earlier)


@pytest.mark.parametrize("first_pick,next_pick", [((2, 8), (9, 15)), ((9, 15), (2, 8))], ids=["right-after", "right-before"])
def test_the_ai_can_cut_up_to_the_edge_of_an_earlier_clip(tmp_path, monkeypatch, first_pick, next_pick):
    _speech_job(monkeypatch)
    _talk_with_no_pauses(monkeypatch)
    source = _source(tmp_path, f"touchai-{first_pick[0]}")
    _ai_picks(monkeypatch, _ai_clip(*first_pick))
    first = job.clip_source(source, count=1)
    _ai_picks(monkeypatch, _ai_clip(*next_pick))
    second = job.clip_source(source, count=1)
    assert first["made"] == 1 and second["made"] == 1 and second["ai_used"] is True
    assert not any("repeats" in w for w in second["warnings"])
    assert _spans_touch(first["clips"][0], second["clips"][0])
    assert _overlap_free(first["clips"] + second["clips"])


def test_asking_again_leaves_earlier_clips_exactly_as_they_were(tmp_path, monkeypatch):
    _real_picking(monkeypatch)
    first = job.clip_source(_source(tmp_path, "asis"), count=1)
    clip = first["clips"][0]
    before = os.stat(clip["path"]).st_mtime_ns
    second = job.clip_source(_source(tmp_path, "asis"), count=1)
    assert os.stat(clip["path"]).st_mtime_ns == before
    assert clip["id"] not in [c["id"] for c in second["clips"]]
    with session_scope() as db:
        assert db.get(Video, clip["id"]).status == VideoStatus.PENDING


def test_more_speech_clips_avoid_the_sentences_already_used(tmp_path, monkeypatch):
    _real_picking(monkeypatch)
    words = _long_transcript(120)
    monkeypatch.setattr(job, "transcribe", lambda path, info: Transcript(words=words, language="en", duration=600.0))
    first = job.clip_source(_source(tmp_path, "morespeech"), count=2)
    second = job.clip_source(_source(tmp_path, "morespeech"), count=2)
    assert first["kind"] == "speech" and second["kind"] == "speech"
    assert len(second["clips"]) == 2 and _overlap_free(first["clips"] + second["clips"])


def test_a_video_that_runs_out_says_so(tmp_path, monkeypatch):
    _real_picking(monkeypatch, seconds=130)
    first = job.clip_source(_source(tmp_path, "runsout"), count=20)
    assert first["ok"] and first["more_possible"] is False
    assert any("rather than the 20 asked for" in w for w in first["warnings"])
    second = job.clip_source(_source(tmp_path, "runsout"), count=1)
    assert second["ok"] is False and second["clips"] == []
    assert "nothing new" in second["error"] and second["more_possible"] is False


def test_the_ai_picking_few_speech_clips_is_not_the_video_running_out(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    _good_ai_replies(monkeypatch)
    result = job.clip_source(_source(tmp_path, "aifew"), count=5)
    assert result["ok"] and result["made"] == 2 and result["more_possible"] is True
    assert any("the AI only found" in w and "asking again" in w for w in result["warnings"])
    assert not any("already used" in w for w in result["warnings"])
    again = job.clip_source(_source(tmp_path, "aifew"), count=5)
    assert again["made"] > 0 and _overlap_free(result["clips"] + again["clips"])


def test_the_ai_rating_few_frames_is_not_the_video_running_out(tmp_path, monkeypatch):
    _real_picking(monkeypatch, 1200)
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(moments, "_ai_rank_visual", lambda *a, **k: {"clips": [{"candidate": 1, "title": "Good", "score": 70}]})
    result = job.clip_source(_source(tmp_path, "aifewframes"), count=5)
    assert result["made"] == 1 and result["more_possible"] is True
    assert not any("already used" in w for w in result["warnings"])


def test_speech_used_up_by_this_batch_says_so(tmp_path, monkeypatch):
    _real_picking(monkeypatch, seconds=130)
    words = _long_transcript(30)
    monkeypatch.setattr(job, "transcribe", lambda path, info: Transcript(words=words, language="en", duration=130.0))
    result = job.clip_source(_source(tmp_path, "usedbatch"), count=20)
    assert result["ok"] and result["made"] < 20 and result["more_possible"] is False
    assert any("already used" in w for w in result["warnings"])


def test_rejected_rule_based_speech_leaves_nothing_for_more_clips_without_the_ai(tmp_path, monkeypatch):
    _real_picking(monkeypatch, seconds=130)
    words = _long_transcript(30)
    monkeypatch.setattr(job, "transcribe", lambda path, info: Transcript(words=words, language="en", duration=130.0))
    first = job.clip_source(_source(tmp_path, "nomore"), count=20)
    _reject(*first["clips"])
    result = job.clip_source(_source(tmp_path, "nomore"), count=5)
    assert "nothing new" in result["error"] and result["more_possible"] is False


def test_a_clip_that_failed_to_render_leaves_its_footage_for_later(tmp_path, monkeypatch):
    _real_picking(monkeypatch, seconds=130)

    def broken(*args, **kwargs):
        raise MediaError("ffmpeg failed")

    monkeypatch.setattr(job, "render_moment", broken)
    result = job.clip_source(_source(tmp_path, "failedleft"), count=20)
    assert result["ok"] is False and result["more_possible"] is True


def test_a_job_stopped_early_still_has_more_to_give(tmp_path, monkeypatch):
    _real_picking(monkeypatch, seconds=130)
    _free_space(monkeypatch, 10**12, 10**12, 0)
    monkeypatch.setattr(settings, "clip_min_free_mb", 1)
    result = job.clip_source(_source(tmp_path, "stopleft"), count=20)
    assert len(result["clips"]) < 4 and result["more_possible"] is True


def test_pasting_a_moved_file_again_gives_the_next_clips(tmp_path, monkeypatch):
    _real_picking(monkeypatch)
    video = tmp_path / "Downloads" / "talk.mp4"
    video.parent.mkdir()
    video.write_bytes(b"moved talk" * 500)
    first = job.clip_source(str(video), count=2)
    moved = tmp_path / "Videos" / "talk.mp4"
    moved.parent.mkdir()
    video.rename(moved)
    second = job.clip_source(str(moved), count=2)
    os.utime(moved, (1000, 1000))
    third = job.clip_source(str(moved), count=2)
    assert second["earlier"] == 2 and third["earlier"] == 4
    assert _overlap_free(first["clips"] + second["clips"] + third["clips"])


def test_used_up_speech_does_not_fall_back_to_cutting_through_sentences(tmp_path, monkeypatch):
    _real_picking(monkeypatch, seconds=130)
    words = _long_transcript(30)
    monkeypatch.setattr(job, "transcribe", lambda path, info: Transcript(words=words, language="en", duration=130.0))
    job.clip_source(_source(tmp_path, "usedup"), count=20)
    monkeypatch.setattr(job, "pick_visual", lambda *a, **k: pytest.fail("fell back to motion cuts"))
    result = job.clip_source(_source(tmp_path, "usedup"), count=5)
    assert result["ok"] is False and "nothing new" in result["error"]


def test_motion_clips_do_not_stop_a_video_with_no_usable_speech_giving_more(tmp_path, monkeypatch):
    _real_picking(monkeypatch)
    monkeypatch.setattr(job, "transcribe", lambda path, info: _speech())
    monkeypatch.setattr(job, "pick_speech", lambda *a, **k: [])
    first = job.clip_source(_source(tmp_path, "motionmore"), count=1)
    second = job.clip_source(_source(tmp_path, "motionmore"), count=1)
    assert first["kind"] == "visual" and second["ok"] and second["kind"] == "visual"
    assert len(second["clips"]) == 1 and _overlap_free(first["clips"] + second["clips"])


def test_restoring_another_jobs_clip_does_not_count_towards_this_job(tmp_path, monkeypatch):
    _real_picking(monkeypatch)
    lost = job.clip_source(_source(tmp_path, "notmine"), count=1, job_id="one")["clips"][0]
    os.unlink(lost["path"])
    real_render = job.render_moment
    _stopped_after(monkeypatch, 2)  # the restored clip and one new one
    with pytest.raises(Interrupted):
        job.clip_source(_source(tmp_path, "notmine"), count=2, job_id="two")
    monkeypatch.setattr(job, "render_moment", real_render)
    resumed = job.clip_source(_source(tmp_path, "notmine"), count=2, job_id="two")
    assert resumed["made"] == 1 and resumed["earlier"] == 1
    assert lost["id"] not in [c["id"] for c in resumed["clips"]] and len(resumed["clips"]) == 2
    with session_scope() as db:
        assert db.get(Video, lost["id"]).meta["clip_job"] == "one"


def test_lost_speech_clip_waits_for_words_to_cut_it_from(tmp_path, monkeypatch):
    renders = _speech_job(monkeypatch)
    clip = job.clip_source(_source(tmp_path, "lostwords"), count=1)["clips"][0]
    _approve(clip["id"])
    os.unlink(clip["path"])
    del renders[:]
    _transcription_fails(monkeypatch, transcribe.TranscribeError("Deepgram returned 503"))
    result = job.clip_source(_source(tmp_path, "lostwords"), count=1)
    assert not os.path.exists(clip["path"]) and clip["id"] not in [c["id"] for c in result["clips"]]
    assert all(moment.kind == "visual" for moment in renders)
    with session_scope() as db:
        assert db.get(Video, clip["id"]).status == VideoStatus.APPROVED


def test_lost_file_is_restored_as_well_as_making_new_clips(tmp_path, monkeypatch):
    _real_picking(monkeypatch)
    first = job.clip_source(_source(tmp_path, "restore"), count=1)
    clip = first["clips"][0]
    _approve(clip["id"])
    os.unlink(clip["path"])
    second = job.clip_source(_source(tmp_path, "restore"), count=1)
    assert os.path.exists(clip["path"])
    assert second["made"] == 1 and len(second["clips"]) == 2
    assert _overlap_free(second["clips"])
    with session_scope() as db:
        assert db.get(Video, clip["id"]).status == VideoStatus.APPROVED


def _stopped_after(monkeypatch, renders_allowed):
    """Stop the app partway through the job, the way ffmpeg reports it."""
    original = job.render_moment
    done = []

    def stops(src, info, signals, moment, words, out_path, edit=None):
        if len(done) >= renders_allowed:
            raise Interrupted("ffmpeg was stopped")
        done.append(moment)
        return original(src, info, signals, moment, words, out_path, edit=edit)

    monkeypatch.setattr(job, "render_moment", stops)


def test_stopped_job_only_makes_what_it_still_owes(tmp_path, monkeypatch):
    _clear_jobs()
    renders = _real_picking(monkeypatch)
    monkeypatch.setattr(job, "fetch", lambda source: _source(tmp_path, "resume"))
    real_render = job.render_moment
    _stopped_after(monkeypatch, 2)
    stopped = job.enqueue("x", count=3)
    job.clip_queue_job()
    with session_scope() as db:
        assert db.get(ClipJob, stopped).status == "queued"
    monkeypatch.setattr(job, "render_moment", real_render)
    job.clip_queue_job()
    with session_scope() as db:
        row = db.get(ClipJob, stopped)
        assert row.status == "done" and row.attempts == 2
        result = row.result
    assert len(renders) == 3
    assert len(result["clips"]) == 3 and _overlap_free(result["clips"])
    assert result["made"] == 1 and result["earlier"] == 0


def test_job_stopped_after_its_last_clip_does_no_more_work(tmp_path, monkeypatch):
    _clear_jobs()
    _real_picking(monkeypatch)
    monkeypatch.setattr(job, "fetch", lambda source: _source(tmp_path, "alldone"))
    made = job.enqueue("x", count=2)
    first = job.clip_source("x", count=2, job_id=made)
    assert len(first["clips"]) == 2
    monkeypatch.setattr(job, "transcribe", lambda *a: pytest.fail("paid to transcribe again"))
    monkeypatch.setattr(job, "analyse", lambda *a: pytest.fail("analysed again"))
    second = job.clip_source("x", count=2, job_id=made)
    assert second["ok"] and second["made"] == 0
    assert [c["id"] for c in second["clips"]] == [c["id"] for c in first["clips"]]


def test_rerun_with_nothing_owed_and_every_clip_rejected_is_not_done(tmp_path, monkeypatch):
    _clear_jobs()
    _real_picking(monkeypatch)
    monkeypatch.setattr(job, "fetch", lambda source: _source(tmp_path, "allrejected"))
    made = job.enqueue("x", count=2)
    first = job.clip_source("x", count=2, job_id=made)
    _reject(*first["clips"])
    monkeypatch.setattr(job, "render_moment", lambda *a, **k: pytest.fail("made more than the job owed"))
    second = job.clip_source("x", count=2, job_id=made)
    assert second["ok"] is False and second["clips"] == [] and second["made"] == 0
    assert "rejected" in second["error"] and second["more_possible"] is True


def test_rerun_with_nothing_owed_and_one_clip_left_is_done(tmp_path, monkeypatch):
    _clear_jobs()
    _real_picking(monkeypatch)
    monkeypatch.setattr(job, "fetch", lambda source: _source(tmp_path, "onerejected"))
    made = job.enqueue("x", count=2)
    first = job.clip_source("x", count=2, job_id=made)
    _reject(first["clips"][0])
    second = job.clip_source("x", count=2, job_id=made)
    assert second["ok"] and [c["id"] for c in second["clips"]] == [first["clips"][1]["id"]]


def test_clips_from_another_job_do_not_count_towards_this_one(tmp_path, monkeypatch):
    _real_picking(monkeypatch)
    job.clip_source(_source(tmp_path, "twojobs"), count=2, job_id="one")
    result = job.clip_source(_source(tmp_path, "twojobs"), count=2, job_id="two")
    assert result["made"] == 2 and result["earlier"] == 2 and len(result["clips"]) == 2


# ---------- Telling the owner about the AI ----------
def _speech_job(monkeypatch, seconds=600):
    """Real picking and editing of real sentences, with only rendering and Deepgram stubbed."""
    renders = _real_picking(monkeypatch, seconds)
    words = _long_transcript(120)
    monkeypatch.setattr(job, "transcribe", lambda path, info: Transcript(words=words, language="en", duration=float(seconds)))
    return renders


def _good_ai_replies(monkeypatch):
    monkeypatch.setattr(ai, "available", lambda: True)

    def reply(prompt, **kwargs):
        if "choose the moments" in prompt:
            return {"clips": [{"first": 2, "last": 8, "title": "One", "score": 90, "why": "good"},
                              {"first": 20, "last": 26, "title": "Two", "score": 80, "why": "good"}]}
        return {"keep": [0, 1, 2, 3, 4, 5, 6]}

    monkeypatch.setattr(ai, "ask_json", reply)


def _mentions_ai(warnings):
    return [w for w in warnings if "AI" in w or "OpenCode" in w or "rules" in w]


def test_a_job_the_ai_worked_on_says_nothing_about_it(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    _good_ai_replies(monkeypatch)
    result = job.clip_source(_source(tmp_path, "aiworked"), count=2)
    assert result["ok"] and result["ai_used"] is True
    assert all(clip["ai_used"] for clip in result["clips"])
    assert _mentions_ai(result["warnings"]) == []
    with session_scope() as db:
        assert db.get(Video, result["clips"][0]["id"]).meta["clip_ai_used"] is True


def test_opencode_failing_is_named_for_picks_and_edits(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    binary, _ = _fake_opencode(tmp_path, code=3)
    monkeypatch.setattr(settings, "opencode_bin", binary)
    result = job.clip_source(_source(tmp_path, "aifailed"), count=2)
    assert result["ok"] and result["ai_used"] is False
    assert not any(clip["ai_used"] for clip in result["clips"])
    assert any("picked by rules" in w and "OpenCode failed" in w for w in result["warnings"])
    assert any("plain edit" in w and "OpenCode failed" in w for w in result["warnings"])
    assert len(result["warnings"]) == len(set(result["warnings"]))


def test_missing_opencode_is_one_warning_and_says_so(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    result = job.clip_source(_source(tmp_path, "noai"), count=2)
    assert result["ok"] and result["ai_used"] is False
    assert len([w for w in result["warnings"] if "OpenCode is not installed" in w]) == 1


def test_missing_opencode_is_named_on_the_no_speech_path_too(tmp_path, monkeypatch):
    _real_picking(monkeypatch)
    result = job.clip_source(_source(tmp_path, "noaivisual"), count=2)
    assert result["ai_used"] is False
    assert any("OpenCode is not installed" in w for w in result["warnings"])


def test_an_unusable_ai_answer_is_a_fallback_too(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **k: {"clips": [{"first": 9999, "last": 10000}]})
    result = job.clip_source(_source(tmp_path, "aibad"), count=1)
    assert any("picked by rules" in w and "could not be used" in w for w in result["warnings"])


def test_an_unusable_keep_list_is_said_out_loud(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    monkeypatch.setattr(ai, "available", lambda: True)
    picks = {"clips": [{"first": 2, "last": 8, "title": "One", "score": 90, "why": "good"}]}
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **k: picks if "choose the moments" in prompt else {"keep": []})
    result = job.clip_source(_source(tmp_path, "aiempty"), count=1)
    assert result["ai_used"] is False
    assert any("plain edit" in w and "could not be used" in w for w in result["warnings"])


def test_a_good_edit_on_a_rule_based_pick_is_still_not_ai_used(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **k: None if "choose the moments" in prompt else {"keep": [0, 1, 2]})
    result = job.clip_source(_source(tmp_path, "aihalf"), count=1)
    assert result["ai_used"] is False
    assert not any("plain edit" in w for w in result["warnings"])


def test_an_ai_outage_costs_one_timeout_and_one_warning(tmp_path, monkeypatch):
    renders = _speech_job(monkeypatch)
    timeouts = _opencode_hangs(monkeypatch)
    result = job.clip_source(_source(tmp_path, "outage-ai"), count=3)
    assert len(timeouts) == 1
    assert result["ok"] and len(result["clips"]) == 3 and len(renders) == 3
    assert result["ai_used"] is False
    assert len(_mentions_ai(result["warnings"])) == 1
    assert "timed out" in _mentions_ai(result["warnings"])[0]


def test_timeout_on_an_edit_stops_the_rest_of_the_edits(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    picks = {"clips": [{"first": 2, "last": 8, "score": 90}, {"first": 20, "last": 26, "score": 80}]}
    timeouts = _opencode_hangs(monkeypatch, picks)
    result = job.clip_source(_source(tmp_path, "editoutage"), count=2)
    assert len(timeouts) == 2
    assert len(result["clips"]) == 2 and not result["ai_used"]
    assert len([w for w in result["warnings"] if "timed out" in w]) == 1


def test_picking_from_a_whole_transcript_gets_longer_than_one_edit(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    monkeypatch.setattr(settings, "clip_ai_timeout_sec", 240)
    monkeypatch.setattr(settings, "clip_ai_pick_timeout_sec", 900)
    picks = {"clips": [{"first": 2, "last": 8, "score": 90}]}
    timeouts = _opencode_hangs(monkeypatch, picks)
    job.clip_source(_source(tmp_path, "longpick"), count=1)
    assert timeouts == [900, 240]


def test_frames_are_not_built_for_an_ai_that_has_stopped(monkeypatch):
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(moments, "_frame_strip", lambda *a, **k: pytest.fail("built frame strips"))
    with ai.job_scope() as state:
        state.stopped = True
        picked = moments.pick_visual("x.mp4", INFO, _signals(120), count=1, title="Film")
    assert picked and picked[0].by_ai is False


def test_a_timeout_late_in_the_job_is_still_reported(tmp_path, monkeypatch):
    _real_picking(monkeypatch)
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(moments, "_frame_strip", lambda path, moment, out_path: Path(out_path).write_bytes(b"x"))
    _opencode_hangs(monkeypatch)
    result = job.clip_source(_source(tmp_path, "lateoutage"), count=1)
    assert len([w for w in result["warnings"] if "timed out" in w]) == 1


def test_a_kept_clip_reports_whether_the_ai_made_it(tmp_path, monkeypatch):
    _speech_job(monkeypatch)
    _good_ai_replies(monkeypatch)
    made = job.enqueue("x", count=1)
    monkeypatch.setattr(job, "fetch", lambda source: _source(tmp_path, "aikept"))
    first = job.clip_source("x", count=1, job_id=made)
    second = job.clip_source("x", count=1, job_id=made)
    assert first["ai_used"] is True and second["ai_used"] is True


def _draft(video_id):
    from app.models import MetadataDraft
    from sqlalchemy import select
    with session_scope() as db:
        draft = db.execute(select(MetadataDraft).where(MetadataDraft.video_id == video_id)).scalar_one()
        return draft.title, draft.description, list(draft.tags)


def test_upload_copy_has_a_real_description_tags_and_credit(tmp_path, monkeypatch):
    moment = Moment(10, 40, title="Heat Is a Silent Killer", kind="speech",
                    description="Why heat is deadlier than floods.", tags=("heat", "climate"))
    _stub_pipeline(monkeypatch, [moment])
    monkeypatch.setattr(job, "pick_visual", lambda *a, **k: [moment])
    source = _source(tmp_path, "copy")
    source.source, source.author = "generic", ""
    source.url = "https://example.com/talk.webm"
    title, description, tags = _draft(job.clip_source(source)["clips"][0]["id"])
    assert "Heat Is a Silent Killer" in title
    assert "Why heat is deadlier than floods." in description
    assert "Source\nhttps://example.com/talk.webm" in description
    assert "Generic" not in description
    assert tags[:2] == ["heat", "climate"]


def test_local_file_gets_no_credit_line(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    source = _source(tmp_path, "mine")
    source.url, source.author = "", ""
    _, description, _ = _draft(job.clip_source(source)["clips"][0]["id"])
    assert "Source" not in description and "mine.mp4" not in description


def test_rerun_updates_instead_of_duplicating(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    first = job.clip_source(_source(tmp_path, "rerun"))
    second = job.clip_source(_source(tmp_path, "rerun"))
    assert first["clips"][0]["id"] == second["clips"][0]["id"]


def test_published_clip_is_not_pulled_back_by_a_rerun(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    first = job.clip_source(_source(tmp_path, "published"))
    with session_scope() as db:
        db.get(Video, first["clips"][0]["id"]).status = VideoStatus.PUBLISHED
    job.clip_source(_source(tmp_path, "published"))
    with session_scope() as db:
        assert db.get(Video, first["clips"][0]["id"]).status == VideoStatus.PUBLISHED


def test_one_bad_clip_does_not_lose_the_rest(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch, [Moment(10, 40, title="Bad", kind="visual"), Moment(50, 80, title="Good", kind="visual")])
    original = job.render_moment

    def flaky(src, info, signals, moment, words, out_path, edit=None):
        if moment.title == "Bad":
            raise job.MediaError("boom")
        return original(src, info, signals, moment, words, out_path, edit=edit)

    monkeypatch.setattr(job, "render_moment", flaky)
    result = job.clip_source(_source(tmp_path, "flaky"))
    assert [c["title"] for c in result["clips"]] == ["Good"]
    assert any("clip 1 failed" in w for w in result["warnings"])


def _transcription_fails(monkeypatch, error):
    def broken(path, info):
        raise error

    monkeypatch.setattr(job, "transcribe", broken)


def test_failed_transcription_still_makes_clips_and_warns(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    _transcription_fails(monkeypatch, transcribe.TranscribeError("Deepgram returned 503"))
    result = job.clip_source(_source(tmp_path, "nokey"))
    assert result["ok"]
    assert any("503" in w for w in result["warnings"])


def test_failed_transcription_never_skips_review(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    _transcription_fails(monkeypatch, transcribe.TranscribeError("Deepgram returned 503"))
    result = job.clip_source(_source(tmp_path, "hold"), auto_queue=True)
    assert result["ok"] and result["queued"] is False
    with session_scope() as db:
        assert db.get(Video, result["clips"][0]["id"]).status == VideoStatus.PENDING


@pytest.mark.parametrize("status", [401, 402, 403])
def test_refused_deepgram_key_fails_the_job_and_cuts_nothing(tmp_path, monkeypatch, status):
    _stub_pipeline(monkeypatch)
    _transcription_fails(monkeypatch, transcribe.DeepgramRefused(status))
    monkeypatch.setattr(job, "render_moment", lambda *a, **k: pytest.fail("cut clips without a transcript"))
    monkeypatch.setattr(job, "analyse", lambda *a, **k: pytest.fail("kept going after the refusal"))
    result = job.clip_source(_source(tmp_path, f"refused-{status}"), auto_queue=True)
    assert result["ok"] is False and result["clips"] == []
    assert "Deepgram" in result["error"] and str(status) in result["error"]
    assert "Nothing was cut" in result["error"]


def _spy_on_words(monkeypatch):
    used = {}
    original = job.render_moment

    def spy(src, info, signals, moment, words, out_path, edit=None):
        used["words"] = len(words)
        return original(src, info, signals, moment, words, out_path, edit=edit)

    monkeypatch.setattr(job, "render_moment", spy)
    return used


def test_foreign_speech_is_warned_about_recorded_and_held_for_review(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    used = _spy_on_words(monkeypatch)
    monkeypatch.setattr(job, "transcribe", lambda path, info: _speech(language="hi"))
    result = job.clip_source(_source(tmp_path, "hindi"), auto_queue=True)
    assert result["ok"] and result["kind"] == "visual" and result["language"] == "hi"
    assert used["words"] == 0
    assert any("hi" in w and "English" in w and "review" in w for w in result["warnings"])
    with session_scope() as db:
        video = db.get(Video, result["clips"][0]["id"])
        assert video.language == "hi" and video.status == VideoStatus.PENDING


@pytest.mark.parametrize("transcript", [
    _speech(confidence=0.2),
    _speech(language="", confidence=0.2),
    Transcript(words=[Word("w", i * 5.0, i * 5.0 + 0.3, 0.95) for i in range(60)], language="en", duration=300.0),
], ids=["unclear", "unclear-no-language", "sparse"])
def test_a_talk_too_unclear_for_captions_is_cut_on_motion_and_waits_for_review(tmp_path, monkeypatch, transcript):
    _stub_pipeline(monkeypatch)
    used = _spy_on_words(monkeypatch)
    monkeypatch.setattr(job, "transcribe", lambda path, info: transcript)
    result = job.clip_source(_source(tmp_path, f"mumble-{transcript.language}-{len(transcript.words)}"), auto_queue=True)
    assert result["ok"] and result["kind"] == "visual" and used["words"] == 0
    assert result["language"] == transcript.language and result["queued"] is False
    assert any("too few or too unclear" in w and "review" in w for w in result["warnings"])
    with session_scope() as db:
        assert db.get(Video, result["clips"][0]["id"]).status == VideoStatus.PENDING


@pytest.mark.parametrize("transcript", [
    _speech(language="hi", confidence=0.3),
    Transcript(words=[Word("x", i * 10.0, i * 10.0 + 0.3, 0.95) for i in range(300)], language="hi", duration=7200.0),
], ids=["unclear", "sparse"])
def test_foreign_words_too_few_for_captions_still_record_the_language_and_wait(tmp_path, monkeypatch, transcript):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(job, "transcribe", lambda path, info: transcript)
    result = job.clip_source(_source(tmp_path, f"foreign-{transcript.duration}"), auto_queue=True)
    assert result["ok"] and result["language"] == "hi" and result["queued"] is False
    assert any("hi" in w and "too few or too unclear" in w and "review" in w for w in result["warnings"])
    with session_scope() as db:
        video = db.get(Video, result["clips"][0]["id"])
        assert video.language == "hi" and video.status == VideoStatus.PENDING


@pytest.mark.parametrize("language", ["en", ""])
def test_a_few_stray_words_over_music_do_not_hold_a_clip_back(tmp_path, monkeypatch, language):
    stray = Transcript(words=[Word("la", i * 2.0, i * 2.0 + 0.3, 0.4) for i in range(49)], language=language, duration=120.0)
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(job, "transcribe", lambda path, info: stray)
    result = job.clip_source(_source(tmp_path, f"stray-{language}"), auto_queue=True)
    assert result["language"] == language and result["queued"] is True
    assert any("too few or too unclear" in w and "review" not in w for w in result["warnings"])


def test_a_video_with_no_words_needs_no_explanation(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(job, "transcribe", lambda path, info: Transcript(duration=120.0))
    result = job.clip_source(_source(tmp_path, "ambience"))
    assert result["ok"]
    assert not any("too few" in w or "English" in w for w in result["warnings"])


def test_english_speech_records_its_language(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(job, "transcribe", lambda path, info: _speech())
    monkeypatch.setattr(job, "pick_speech", lambda *a, **k: [Moment(1, 20, kind="speech")])
    assert job.clip_source(_source(tmp_path, "english"))["language"] == "en"


def test_blank_video_is_a_failure_rather_than_clips(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(job, "pick_visual", moments.pick_visual)
    monkeypatch.setattr(job, "analyse", lambda path, info: _blank(120))
    monkeypatch.setattr(job, "render_moment", lambda *a, **k: pytest.fail("rendered dead air"))
    result = job.clip_source(_source(tmp_path, "deadair"), auto_queue=True)
    assert result["ok"] is False and result["clips"] == []
    assert "no usable moments" in result["error"]


def _free_space(monkeypatch, *free):
    """The disk reports these amounts in turn, then the last one for good."""
    from types import SimpleNamespace
    amounts = list(free)
    monkeypatch.setattr(media.shutil, "disk_usage", lambda path: SimpleNamespace(free=amounts.pop(0) if len(amounts) > 1 else amounts[0]))


MB = 1024 * 1024


def test_a_full_disk_stops_before_the_download(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(settings, "clip_min_free_mb", 1024)
    _free_space(monkeypatch, 300 * MB)
    monkeypatch.setattr(job, "fetch", lambda source: pytest.fail("started the download"))
    result = job.clip_source("https://example.com/v")
    assert result["ok"] is False and result["clips"] == []
    assert "0.3 GB free" in result["error"] and "1.0 GB" in result["error"]


def test_a_disk_filling_up_stops_before_the_next_clip_and_keeps_the_rest(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch, [Moment(0, 30, title="A", kind="speech"), Moment(40, 70, title="B", kind="speech"),
                                 Moment(80, 110, title="C", kind="speech")])
    monkeypatch.setattr(job, "transcribe", lambda path, info: _speech())
    monkeypatch.setattr(job, "pick_speech", job.pick_visual)
    monkeypatch.setattr(settings, "clip_min_free_mb", 1024)
    _free_space(monkeypatch, 5000 * MB, 5000 * MB, 300 * MB)
    edits = []
    monkeypatch.setattr(job, "build_edit", lambda moment, *a, **k: edits.append(moment.title))
    result = job.clip_source(_source(tmp_path, "filling"), count=3)
    assert [c["title"] for c in result["clips"]] == ["A"]
    assert edits == ["A"]
    assert result["ok"] and "GB free" in result["error"]
    assert any("GB free" in w for w in result["warnings"])


def test_plenty_of_space_changes_nothing(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    _free_space(monkeypatch, 50000 * MB)
    assert job.clip_source(_source(tmp_path, "roomy"))["ok"]


def test_short_source_is_refused_rather_than_re_rendered_whole(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(job, "probe", lambda path: MediaInfo(28.0, 1080, 1920, 30.0, True))
    monkeypatch.setattr(job, "transcribe", lambda *a: pytest.fail("paid to transcribe a short source"))
    monkeypatch.setattr(job, "render_moment", lambda *a, **k: pytest.fail("rendered a short source"))
    result = job.clip_source(_source(tmp_path, "reel"), auto_queue=True)
    assert result["ok"] is False and result["clips"] == []
    assert "only 28s" in result["error"]


def test_source_length_limit_is_a_setting(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(job, "probe", lambda path: MediaInfo(60.0, 1080, 1920, 30.0, True))
    monkeypatch.setattr(settings, "clip_source_min_sec", 30)
    assert job.clip_source(_source(tmp_path, "lowered"))["ok"]


def test_missing_ffmpeg_is_a_clear_failure(monkeypatch):
    def missing():
        raise job.MediaError("ffmpeg not found on PATH")

    monkeypatch.setattr(job, "require_tools", missing)
    result = job.clip_source("/any/path.mp4")
    assert not result["ok"] and "ffmpeg" in result["error"]


def _clear_jobs():
    with session_scope() as db:
        db.query(ClipJob).delete()


def test_queue_records_success_and_failure(monkeypatch):
    _clear_jobs()
    monkeypatch.setattr(job, "clip_source", lambda source, **k: {"ok": source == "good", "error": None if source == "good" else "bad link"})
    good, bad = job.enqueue("good"), job.enqueue("bad")
    assert job.clip_queue_job() == {"processed": 2, "failed": 1}
    with session_scope() as db:
        assert db.get(ClipJob, good).status == "done"
        assert db.get(ClipJob, bad).status == "failed"
        assert db.get(ClipJob, bad).error == "bad link"


def test_queue_survives_a_crashing_job(monkeypatch):
    _clear_jobs()

    def explode(source, **k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(job, "clip_source", explode)
    crashed = job.enqueue("x")
    assert job.clip_queue_job()["failed"] == 1
    with session_scope() as db:
        assert "kaboom" in db.get(ClipJob, crashed).error


def test_queue_restarts_a_job_left_running_by_a_crash(monkeypatch):
    _clear_jobs()
    monkeypatch.setattr(job, "clip_source", lambda source, **k: {"ok": True})
    orphan = job.enqueue("x")
    with session_scope() as db:
        db.get(ClipJob, orphan).status = "running"
    assert job.clip_queue_job()["processed"] == 1
    with session_scope() as db:
        assert db.get(ClipJob, orphan).status == "done"


def test_interrupted_job_goes_back_in_the_queue(monkeypatch):
    _clear_jobs()

    def stopped(source, **k):
        raise Interrupted("ffmpeg was stopped")

    monkeypatch.setattr(job, "clip_source", stopped)
    stopped_id = job.enqueue("x")
    assert job.clip_queue_job()["processed"] == 0
    with session_scope() as db:
        row = db.get(ClipJob, stopped_id)
        assert row.status == "queued" and not row.result


def test_job_that_keeps_getting_stopped_eventually_fails(monkeypatch):
    _clear_jobs()

    def stopped(source, **k):
        raise Interrupted("ffmpeg was stopped")

    monkeypatch.setattr(job, "clip_source", stopped)
    stuck = job.enqueue("x")
    for _ in range(job._MAX_ATTEMPTS):
        job.clip_queue_job()
    with session_scope() as db:
        assert db.get(ClipJob, stuck).status == "queued"
    job.clip_queue_job()
    with session_scope() as db:
        row = db.get(ClipJob, stuck)
        assert row.status == "failed" and "stopped" in row.error


def test_failed_job_can_be_put_back_in_the_queue(monkeypatch):
    _clear_jobs()
    outcomes = iter([{"ok": False, "error": "Deepgram refused the key"}, {"ok": True, "clips": []}])
    monkeypatch.setattr(job, "clip_source", lambda source, **k: next(outcomes))
    failed = job.enqueue("x")
    job.clip_queue_job()
    assert job.retry_job(failed) is True
    with session_scope() as db:
        row = db.get(ClipJob, failed)
        assert row.status == "queued" and row.error is None and row.finished_at is None and not row.result
    job.clip_queue_job()
    with session_scope() as db:
        assert db.get(ClipJob, failed).status == "done"


def test_job_stopped_too_many_times_gets_a_fresh_set_of_attempts(monkeypatch):
    _clear_jobs()

    def stopped(source, **k):
        raise Interrupted("ffmpeg was stopped")

    monkeypatch.setattr(job, "clip_source", stopped)
    stuck = job.enqueue("x")
    for _ in range(job._MAX_ATTEMPTS + 1):
        job.clip_queue_job()
    assert job.retry_job(stuck) is True
    monkeypatch.setattr(job, "clip_source", lambda source, **k: {"ok": True})
    job.clip_queue_job()
    with session_scope() as db:
        assert db.get(ClipJob, stuck).status == "done"


@pytest.mark.parametrize("status", ["queued", "running", "done"])
def test_a_job_that_did_not_go_wrong_cannot_be_retried(status):
    _clear_jobs()
    fine = job.enqueue("x")
    with session_scope() as db:
        db.get(ClipJob, fine).status = status
    assert job.retry_job(fine) is False
    with session_scope() as db:
        assert db.get(ClipJob, fine).status == status


def test_retrying_an_unknown_job_is_not_an_error():
    assert job.retry_job("nope") is False


def test_retry_after_an_early_stop_keeps_what_was_made_and_makes_the_rest(tmp_path, monkeypatch):
    _clear_jobs()
    renders = _real_picking(monkeypatch)
    monkeypatch.setattr(job, "fetch", lambda source: _source(tmp_path, "retryrest"))
    monkeypatch.setattr(settings, "clip_min_free_mb", 1024)
    _free_space(monkeypatch, 5000 * MB, 5000 * MB, 5000 * MB, 300 * MB)
    interrupted = job.enqueue("x", count=3)
    job.clip_queue_job()
    with session_scope() as db:
        row = db.get(ClipJob, interrupted)
        assert row.status == "done" and "GB free" in row.error and len(row.result["clips"]) == 2
    _free_space(monkeypatch, 5000 * MB)
    assert job.retry_job(interrupted) is True
    job.clip_queue_job()
    with session_scope() as db:
        row = db.get(ClipJob, interrupted)
        assert row.status == "done" and row.error is None
        assert len(row.result["clips"]) == 3 and row.result["made"] == 1
    assert len(renders) == 3


def test_locked_database_does_not_fail_on_a_progress_label(monkeypatch):
    from sqlalchemy.exc import OperationalError

    def locked():
        raise OperationalError("UPDATE", {}, Exception("database is locked"))

    monkeypatch.setattr(job, "session_scope", locked)
    job._set_stage("any", "rendering")


def _locked():
    from sqlalchemy.exc import OperationalError
    raise OperationalError("UPDATE", {}, Exception("database or disk is full"))


def test_database_trouble_while_claiming_a_job_does_not_crash_the_scheduler(monkeypatch):
    monkeypatch.setattr(job, "_next_job", _locked)
    outcome = job.clip_queue_job()
    assert "disk is full" in outcome["error"]
    assert not job._queue_lock.locked()


def test_database_trouble_while_finishing_leaves_the_job_for_the_next_run(monkeypatch):
    _clear_jobs()
    monkeypatch.setattr(job, "clip_source", lambda source, **k: {"ok": True})
    real_finish = job._finish_job
    monkeypatch.setattr(job, "_finish_job", lambda job_id, result: _locked())
    stuck = job.enqueue("x")
    outcome = job.clip_queue_job()
    assert "disk is full" in outcome["error"]
    assert not job._queue_lock.locked()
    monkeypatch.setattr(job, "_finish_job", real_finish)
    assert job.clip_queue_job()["processed"] == 1
    with session_scope() as db:
        assert db.get(ClipJob, stuck).status == "done"


def test_queue_runs_one_at_a_time():
    assert job._queue_lock.acquire(blocking=False)
    try:
        assert job.clip_queue_job() == {"skipped": "already running"}
    finally:
        job._queue_lock.release()


# ---------- API ----------
def test_clip_endpoints(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    _clear_jobs()
    monkeypatch.setattr(job, "clip_source", lambda source, **k: {"ok": True, "clips": [], "source": source})
    client = TestClient(app)
    created = client.post("/clip", json={"source": "https://youtu.be/abc", "count": 2})
    assert created.status_code == 200
    job_id = created.json()["job_id"]
    fetched = client.get(f"/clip/jobs/{job_id}").json()
    assert fetched["status"] == "done"
    assert fetched["result"]["source"] == "https://youtu.be/abc"
    assert any(row["id"] == job_id for row in client.get("/clip/jobs").json())
    assert client.get("/clip/jobs/nope").status_code == 404
    assert client.post("/clip", json={"source": "   "}).status_code == 400
    assert client.post("/clip", json={"source": "x", "count": 99}).status_code == 422
