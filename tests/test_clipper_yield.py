"""Finding every good whole-sentence moment, not just the AI's first list.

On "Eye on Neptune" (59s, six sentences, four clips asked for) one showcase run cut one clip and the next run two:
the first run's two picks both started in the first two sentences (the payoff log for both named sentence 5, which
only fits a clip starting there), the dedupe kept one, and the second story (sentences 3-5, which the other run did
pick) was never offered. The words here are that run's real Whisper words.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import numpy as np

from app.clipper import ai, moments
from app.clipper.moments import Moment, build_sentences
from app.clipper.signals import Signals
from app.clipper.transcribe import Word

_FIXTURE = Path(__file__).parent / "fixtures" / "clipper" / "whisper_nasa_narrations.json"
_LIMITS = dict(min_sec=15, max_sec=45, target_sec=26)


def _neptune() -> list[Word]:
    doc = json.loads(_FIXTURE.read_text(encoding="utf-8"))["eye_on_neptune"]
    return [Word(text, start, end) for text, start, end in doc["words"]]


def _signals(seconds=59.37):
    n = int(seconds)
    return Signals(duration=seconds, motion=np.zeros(n), loudness=np.full(n, -30.0), brightness=np.zeros(n),
                   centroid=np.full(n, 0.5), centroid_weight=np.ones(n), cuts=[])


def _clip(first, last, score, title):
    return {"first": first, "last": last, "title": title, "hook": "A storm the size of Earth", "score": score,
            "description": "d", "tags": ["space"]}


class _AI:
    """Answers the moment prompt in turns, and says every clip already holds its outcome."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.prompts: list[str] = []

    def __call__(self, prompt, **kwargs):
        self.prompts.append(prompt)
        if prompt.startswith("Each clip below"):
            return {"clips": []}
        return {"clips": self.turns.pop(0) if self.turns else []}


def test_a_second_story_the_first_list_overlapped_away_is_asked_for_and_cut(monkeypatch):
    words = _neptune()
    assert len(build_sentences(words)) == 6
    fake = _AI([_clip(0, 2, 92, "Neptune's Monster Storms"), _clip(1, 4, 85, "Voyager 2 at Neptune")],
               [_clip(3, 5, 88, "Neptune Has Seasons Too")])
    monkeypatch.setattr(ai, "ask_json", fake)
    got = moments.pick_speech(words, _signals(), count=4, title="Eye on Neptune", min_score=75.0, **_LIMITS)
    assert [m.title for m in got] == ["Neptune's Monster Storms", "Neptune Has Seasons Too"]
    assert not moments.clashes(got[0], got[1])
    asks = [p for p in fake.prompts if p.startswith("You choose")]
    assert len(asks) == 2 and "already in other clips" in asks[1] and "0-2" in asks[1]


def test_no_second_ask_when_the_count_is_met_or_nothing_unused_could_hold_a_clip(monkeypatch):
    words = _neptune()
    fake = _AI([_clip(0, 2, 92, "Storms"), _clip(3, 5, 88, "Seasons")])
    monkeypatch.setattr(ai, "ask_json", fake)
    assert len(moments.pick_speech(words, _signals(), count=2, min_score=75.0, **_LIMITS)) == 2
    assert len([p for p in fake.prompts if p.startswith("You choose")]) == 1
    # Asked for four, but the two clips leave nothing unused: no ask could find a third.
    fake = _AI([_clip(0, 2, 92, "Storms"), _clip(3, 5, 88, "Seasons")])
    monkeypatch.setattr(ai, "ask_json", fake)
    assert len(moments.pick_speech(words, _signals(), count=4, min_score=75.0, **_LIMITS)) == 2
    assert len([p for p in fake.prompts if p.startswith("You choose")]) == 1


def test_asking_again_keeps_every_rule_the_first_ask_had(monkeypatch):
    words = _neptune()
    # The second answer is under the score floor, then repeats used footage: neither is cut.
    fake = _AI([_clip(0, 2, 92, "Storms")], [_clip(3, 5, 60, "Weak")], [_clip(2, 4, 90, "Repeat")])
    monkeypatch.setattr(ai, "ask_json", fake)
    got = moments.pick_speech(words, _signals(), count=4, min_score=75.0, **_LIMITS)
    assert [m.title for m in got] == ["Storms"]
    # An ask that adds nothing ends the asking: the third answer was never requested.
    assert len([p for p in fake.prompts if p.startswith("You choose")]) == 2


def test_a_pick_whose_outcome_another_clip_already_tells_is_dropped_as_unfinished(monkeypatch, caplog):
    """Extended, it would repeat the other clip; as picked, it would end before its outcome. Neither ships."""
    words = _neptune()
    prompts = []

    def fake(prompt, **kwargs):
        prompts.append(prompt)
        if prompt.startswith("Each clip below"):
            # The first ask's clip (0-1) is complete; the second ask's (3-4) "needs" sentence 5... which is taken.
            return {"clips": [{"clip": 0, "last": 1 if "already in other clips" not in prompts[-2] else 5}]}
        if "already in other clips" in prompt:
            return {"clips": [_clip(3, 4, 85, "Hubble Watches Neptune")]}
        return {"clips": [_clip(0, 2, 92, "Storms"), _clip(5, 5, 80, "Seasons")]}

    monkeypatch.setattr(ai, "ask_json", fake)
    with caplog.at_level(logging.INFO, logger="app.clipper.moments"):
        got = moments.pick_speech(words, _signals(), count=4, min_score=75.0, min_sec=12, max_sec=45, target_sec=26)
    assert [m.title for m in got] == ["Storms", "Seasons"]
    assert any("1 unfinished: its outcome is in another clip" in r.getMessage() for r in caplog.records)


def test_the_asks_stop_after_two_more(monkeypatch):
    sentences = " ".join(f"Sentence number {i} says one complete thing about the planet here." for i in range(40))
    words = [Word(t, i * 0.4, i * 0.4 + 0.35) for i, t in enumerate(sentences.split())]
    turns = [[_clip(i * 5, i * 5 + 4, 90, f"Clip {i}")] for i in range(6)]
    fake = _AI(*turns)
    monkeypatch.setattr(ai, "ask_json", fake)
    got = moments.pick_speech(words, _signals(words[-1].end + 1), count=6, min_score=75.0, **_LIMITS)
    assert [m.title for m in got] == ["Clip 0", "Clip 1", "Clip 2"]


def test_each_ask_logs_why_its_clips_were_not_cut(monkeypatch, caplog):
    words = _neptune()
    fake = _AI([_clip(0, 2, 92, "Storms"), _clip(1, 4, 85, "Overlap"), _clip(3, 5, 50, "Weak"),
                _clip(9, 12, 90, "Past the end")], [])
    monkeypatch.setattr(ai, "ask_json", fake)
    with caplog.at_level(logging.INFO, logger="app.clipper.moments"):
        moments.pick_speech(words, _signals(), count=4, min_score=75.0, **_LIMITS)
    line = next(r.getMessage() for r in caplog.records if "the AI proposed 4 clips" in r.getMessage())
    assert "1 kept" in line and "1 under the score floor" in line and "1 not real sentence numbers" in line
    assert "1 repeat footage already in a clip" in line


def test_room_is_counted_inside_one_passage_only():
    words = _neptune()
    sentences = build_sentences(words)
    taken = [Moment(sentences[0].start, sentences[2].end)]
    assert moments._room_left(sentences, taken, 15)  # sentences 3-5 hold about 28s
    assert not moments._room_left(sentences, [*taken, Moment(sentences[3].start, sentences[5].end)], 15)
    # Sentences 3 and 4 together hold about 16s, so with 0-2 and 5 used there is room for one more clip...
    rest = [*taken, Moment(sentences[5].start, sentences[5].end)]
    assert moments._room_left(sentences, rest, 15)
    # ...unless a long silence between them makes them two passages, which no clip may join.
    cut = sentences[4].first_word
    apart = [Word(w.text, w.start + 30.0 * (i >= cut), w.end + 30.0 * (i >= cut)) for i, w in enumerate(words)]
    split = build_sentences(apart)
    assert len(split) == 6
    assert not moments._room_left(split, [Moment(split[0].start, split[2].end), Moment(split[5].start, split[5].end)],
                                  15)


def test_as_many_as_a_long_video_holds_takes_more_rounds_of_replies_a_model_writes_whole(monkeypatch):
    """No cap on Shorts: a caller can want 60. Each ask still names at most 20 (asking for up to 40, the reply size it
    always had), and the asking goes on in rounds over the unused sentences while each round finds something."""
    sentences = " ".join(f"Sentence number {i} says one complete thing about the planet here." for i in range(60))
    words = [Word(t, i * 0.4, i * 0.4 + 0.35) for i, t in enumerate(sentences.split())]
    turns = [[_clip(i * 5, i * 5 + 4, 90, f"Clip {i}")] for i in range(12)]
    fake = _AI(*turns)
    monkeypatch.setattr(ai, "ask_json", fake)
    got = moments.pick_speech(words, _signals(words[-1].end + 1), count=60, min_score=75.0, **_LIMITS)
    asks = [p for p in fake.prompts if p.startswith("You choose")]
    assert len(asks) == 5 and [m.title for m in got] == [f"Clip {i}" for i in range(5)]  # 1 + 2 + (3 - 1) rounds
    assert all("Give up to 40 clips" in p for p in asks)
