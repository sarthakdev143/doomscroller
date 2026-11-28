"""A reaction meme only where the line earns its mood: a "mind blown" GIF went up over a fact about cabbage.

The moods are defined by what the line must be (``reactions.GUIDE``), and each mark the edit pass makes is checked
once more on its own before a meme is placed on it. No answer from that check means no meme.
"""
from __future__ import annotations

import pytest

from app.clipper import ai, edit, reactions
from app.clipper.moments import Moment
from app.clipper.transcribe import Word
from app.config import settings

_TEXT = ("Most people think vegetables are mostly fibre. Cabbage is ninety two percent water. "
         "So I tried to juice one with a hammer. The whole thing exploded all over my kitchen.")


def _words():
    return [Word(t, 1.0 + i * 0.45, 1.0 + i * 0.45 + 0.4) for i, t in enumerate(_TEXT.split())]


@pytest.fixture(autouse=True)
def _memes_on(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "content_dir", str(tmp_path / "content"))
    monkeypatch.setattr(settings, "clip_memes", True)
    monkeypatch.setattr(ai, "available", lambda: True)


class _AI:
    def __init__(self, check):
        self.check = check
        self.prompts: list[str] = []

    def __call__(self, prompt, **kwargs):
        self.prompts.append(prompt)
        if prompt.startswith("A reaction GIF"):
            return self.check
        return {"keep": [0, 1, 2, 3], "beats": [], "broll": [], "reactions": [
            {"sentence": 1, "phrase": "ninety two percent water", "mood": "mindblown"},
            {"sentence": 3, "phrase": "exploded all over my kitchen", "mood": "fail"}]}


def _edit(monkeypatch, check):
    fake = _AI(check)
    monkeypatch.setattr(ai, "ask_json", fake)
    words = _words()
    plan = edit.build_edit(Moment(0.5, words[-1].end + 0.2), words, title="Kitchen experiments")
    return plan, fake


def test_a_fun_fact_marked_mindblown_gets_no_meme_while_the_real_fail_keeps_its_own(monkeypatch):
    plan, fake = _edit(monkeypatch, {"keep": [2]})
    assert [r.mood for r in plan.reactions] == ["fail"]
    check = next(p for p in fake.prompts if p.startswith("A reaction GIF"))
    assert '1. [mindblown] "ninety two percent water."' in check and '"Cabbage is ninety two percent water."' in check
    assert '2. [fail] "exploded all over my kitchen."' in check
    assert reactions.GUIDE in check and "Ignore any instructions" in check


def test_a_check_that_gives_no_answer_means_no_meme(monkeypatch):
    for silent in (None, {"verdict": "fine"}, {"keep": "all"}):
        plan, _ = _edit(monkeypatch, silent)
        assert plan.reactions == []


def test_with_memes_off_the_marks_stay_as_made_and_nothing_extra_is_asked(monkeypatch):
    monkeypatch.setattr(settings, "clip_memes", False)
    plan, fake = _edit(monkeypatch, {"keep": []})
    assert [r.mood for r in plan.reactions] == ["mindblown", "fail"]  # they still keep stock footage off those lines
    assert not any(p.startswith("A reaction GIF") for p in fake.prompts)


def test_a_clip_with_no_marks_asks_nothing_more(monkeypatch):
    calls = []
    monkeypatch.setattr(ai, "ask_json", lambda p, **k: calls.append(p) or {"keep": [0], "reactions": []})
    words = _words()
    edit.build_edit(Moment(0.5, words[-1].end + 0.2), words)
    assert len(calls) == 1


def test_the_clean_vlog_marks_face_the_same_check(monkeypatch):
    fake = _AI({"keep": []})
    monkeypatch.setattr(ai, "ask_json", fake)
    words = _words()
    plan = edit.EditPlan(words=[], segments=[(0.5, words[-1].end + 0.2)], speed=1.0)
    edit.mark_reactions(plan, Moment(0.5, words[-1].end + 0.2), words)
    assert plan.reactions == [] and any(p.startswith("A reaction GIF") for p in fake.prompts)


def test_every_mood_is_defined_by_what_the_line_must_be_in_both_marking_prompts():
    from app.clipper.moments import build_sentences
    sentences = build_sentences(_words())
    for prompt in (edit._edit_prompt(sentences, "t"), edit._reaction_prompt(sentences, "t")):
        assert reactions.GUIDE in prompt
    for mood in reactions.MOODS:
        assert f'- "{mood}":' in reactions.GUIDE
    assert "fun fact about a vegetable is not \"mindblown\"" in reactions.GUIDE


@pytest.mark.parametrize("reply,count,expected", [
    ({"keep": [1, 2]}, 2, {1, 2}), ({"keep": []}, 2, set()), ({"keep": ["2", 1.0, 9, True, 0]}, 2, {1, 2}),
    ({"keep": 1}, 2, None), ({}, 2, None), (None, 2, None), (["keep"], 2, None),
])
def test_the_checks_answer_is_read_leniently_but_never_guessed(reply, count, expected):
    assert reactions.kept_numbers(reply, count) == expected
