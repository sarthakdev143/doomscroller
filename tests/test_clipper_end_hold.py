"""The held ending never shows what comes after the clip.

A clip whose last kept stretch ends right where something was removed (a sponsor read cut out of a working copy, the
next scene) used to run its 0.45 s hold, and the frame held under the ending sting, into the next shot: a MrBeast
showcase Short closed on a frozen frame of the following scene (run 46242384501, clip_01_42_84: last word ends 84.56,
the removed span starts at 84.635, the kept segment ran to 84.667 and the hold to 85.117).
"""
import numpy as np
import pytest

from app.clipper import render
from app.clipper.edit import EditPlan
from app.clipper.media import MediaInfo
from app.clipper.moments import Moment
from app.clipper.signals import Signals
from app.clipper.timeline import FPS
from app.clipper.transcribe import Word

INFO = MediaInfo(duration=120.0, width=1280, height=720, fps=30.0, has_audio=True)


def _signals(seconds=120):
    return Signals(duration=float(seconds), motion=np.full(seconds, 0.01), loudness=np.full(seconds, -40.0),
                   brightness=np.full(seconds, 0.5), centroid=np.full(seconds, 0.5),
                   centroid_weight=np.ones(seconds), cuts=[])


def test_without_stops_the_last_segment_still_runs_on():
    held = render.with_end_hold([(1.0, 2.0)], 100.0)
    assert held[0][1] == pytest.approx(2.0 + render._END_HOLD, abs=1 / FPS)


def test_the_hold_stops_before_a_cut_that_follows_the_segment():
    held = render.with_end_hold([(1.0, 2.0)], 100.0, stops=[2.2], floor=1.9)
    assert held[0][1] == pytest.approx(2.2, abs=1e-9)


def test_the_reported_case_a_kept_span_ending_where_a_removed_span_begins():
    # The removed span (and the next shot) starts at 84.635; hold_stops puts the stop a frame earlier.
    cut = 84.635
    held = render.with_end_hold([(83.1, 84.667)], 120.0, stops=[cut - 1 / FPS], floor=84.56)
    end = held[0][1]
    assert end < cut, "no frame of the next shot is kept"
    assert end >= 84.56, "the last word is never cut into"
    assert abs(end * FPS - round(end * FPS)) < 1e-6, "the end sits on the frame grid"


def test_a_stop_before_the_last_word_is_ignored():
    held = render.with_end_hold([(1.0, 2.0)], 100.0, stops=[1.5], floor=1.9)
    assert held[0][1] == pytest.approx(2.0 + render._END_HOLD, abs=1 / FPS)


def test_hold_stops_are_the_next_word_and_the_frame_before_a_cut(monkeypatch):
    seen = {}

    def fake_cut(source, start, end):
        seen["window"] = (start, end)
        return 2.1

    monkeypatch.setattr(render, "_cut_after", fake_cut)
    words = [Word("last", 1.5, 1.9), Word("next", 2.3, 2.6)]
    stops = render.hold_stops("x.mp4", [(1.0, 2.0)], words, floor=1.9)
    assert stops == pytest.approx([2.1 - 1 / FPS, 2.3])
    assert seen["window"] == pytest.approx((1.9, 2.0 + render._END_HOLD))


def test_hold_stops_without_a_cut_or_a_next_word_leave_the_hold_alone(monkeypatch):
    monkeypatch.setattr(render, "_cut_after", lambda source, start, end: None)
    assert render.hold_stops("x.mp4", [(1.0, 2.0)], [Word("last", 1.5, 1.9)], floor=1.9) == []


def test_the_last_kept_word_comes_from_the_edit_when_there_is_one():
    edit = EditPlan(words=[Word("a", 83.17, 84.56)], segments=[(83.1, 84.667)], speed=1.12)
    assert render._last_kept_word_end([(83.1, 84.667)], edit, []) == pytest.approx(84.56)
    assert render._last_kept_word_end([(1.0, 2.0)], None, [Word("w", 1.2, 1.9), Word("x", 2.5, 2.8)]) == 1.9


def test_plan_clip_ends_the_reported_clip_before_the_removed_span():
    edit = EditPlan(words=[Word("$10,000!", 83.17, 84.56)], segments=[(81.13, 82.53), (83.1, 84.667)], speed=1.12)
    stops = [84.635 - 1 / FPS]
    plan = render.plan_clip(Moment(81.0, 84.66), [], _signals(), INFO, has_graphics=True, edit=edit, hold_end=True,
                            hold_at=stops, hold_floor=84.56)
    assert plan.segments[-1][1] < 84.635
    free = render.plan_clip(Moment(81.0, 84.66), [], _signals(), INFO, has_graphics=True, edit=edit, hold_end=True)
    assert free.segments[-1][1] > 84.635 + 0.4, "without a stop the old run-on is unchanged"


def test_a_failed_scan_never_stops_the_render(monkeypatch):
    def boom(args, **kwargs):
        raise render.MediaError("no video")

    monkeypatch.setattr(render, "read_ffmpeg", boom)
    assert render._cut_after("missing.mp4", 1.0, 1.5) is None


def test_a_clip_without_words_is_never_cut_at_its_first_shot_change(monkeypatch):
    """A visual clip has no last word: the scan starts at the segment's own end, and an earlier cut is the clip's."""
    seen = {}

    def fake_cut(source, start, end):
        seen["window"] = (start, end)
        return None

    monkeypatch.setattr(render, "_cut_after", fake_cut)
    assert render.hold_stops("x.mp4", [(5.0, 25.0)], [], floor=None) == []
    assert seen["window"][0] >= 25.0 - render._HOLD_TAIL_ROOM
    held = render.with_end_hold([(5.0, 25.0)], 100.0, stops=[7.97], floor=None)
    assert held[0][1] >= 25.0, "a cut inside the clip never shortens it"


def test_an_early_last_word_never_shortens_the_clip():
    held = render.with_end_hold([(5.0, 25.0)], 100.0, stops=[12.0], floor=10.0)
    assert held[0][1] == pytest.approx(25.0 + render._END_HOLD, abs=1 / FPS)
