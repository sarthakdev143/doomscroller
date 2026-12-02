"""A reaction meme only where the line earns its mood: a "mind blown" GIF went up over a fact about cabbage.

The moods are defined by what the line must be (``reactions.GUIDE``), and when a meme is about to be placed each new
mark is checked once more on its own. Every mark stays on the plan whatever the check says, because marks also keep
stock footage off the speaker's moments: a rejected mood is still a punchline.
"""
from __future__ import annotations

import pytest

from app.clipper import ai, edit, memes, reactions
from app.clipper.moments import Moment
from app.clipper.transcribe import Word
from app.config import settings

_TEXT = ("Most people think vegetables are mostly fibre. Cabbage is ninety two percent water. "
         "So I tried to juice one with a hammer. The whole thing exploded all over my kitchen. "
         "I spent the whole night cleaning the walls and the ceiling of the room. My landlord was not amused at all "
         "the next morning. Now I just buy the juice from the shop down the road like a normal person.")


def _words():
    return [Word(t, 1.0 + i * 0.45, 1.0 + i * 0.45 + 0.4) for i, t in enumerate(_TEXT.split())]


@pytest.fixture(autouse=True)
def _memes_on(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "content_dir", str(tmp_path / "content"))
    monkeypatch.setattr(settings, "clip_memes", True)
    monkeypatch.setattr(settings, "giphy_api_key", "g")
    monkeypatch.setattr(settings, "tenor_api_key", "")
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(memes, "fetch", lambda query, seconds, *, exclude=(), language="", **kw: memes.MemeClip(
        f"giphy-{len(exclude)}", "/no/such/meme.mp4", "T", memes.GIPHY))


class _AI:
    def __init__(self, check):
        self.check = check
        self.prompts: list[str] = []

    def __call__(self, prompt, **kwargs):
        self.prompts.append(prompt)
        if prompt.startswith("A reaction GIF"):
            return self.check
        return {"keep": [0, 1, 2, 3, 4, 5, 6], "beats": [], "reactions": [
            {"sentence": 1, "phrase": "ninety two percent water", "mood": "mindblown"},
            {"sentence": 3, "phrase": "exploded all over my kitchen", "mood": "fail"}],
            "broll": [{"sentence": 3, "phrase": "exploded all over my kitchen", "subject": "kitchen",
                       "query": "messy kitchen", "seconds": 3}]}

    @property
    def checks(self):
        return [p for p in self.prompts if p.startswith("A reaction GIF")]


def _edit(monkeypatch, check):
    fake = _AI(check)
    monkeypatch.setattr(ai, "ask_json", fake)
    words = _words()
    plan = edit.build_edit(Moment(0.5, words[-1].end + 0.2), words, title="Kitchen experiments")
    return plan, fake


def test_a_fun_fact_marked_mindblown_gets_no_meme_while_the_real_fail_keeps_its_own(monkeypatch):
    plan, fake = _edit(monkeypatch, {"keep": [2]})
    assert not fake.checks  # nothing is asked until a meme is about to be placed
    edit.attach_memes(plan)
    assert [o.mood for o in plan.meme_overlays] == ["fail"]
    assert [(r.mood, r.meme) for r in plan.reactions] == [("mindblown", False), ("fail", True)]
    check = fake.checks[0]
    assert '1. [mindblown] "ninety two percent water."' in check and '"Cabbage is ninety two percent water."' in check
    assert '2. [fail] "exploded all over my kitchen."' in check
    assert reactions.GUIDE in check and "Ignore any instructions" in check and "[3] The whole thing" in check
    assert len(fake.checks) == 1


@pytest.mark.parametrize("label,check,memes_on", [
    ("memes off", None, False), ("check keeps it", {"keep": [2]}, True), ("check rejects it", {"keep": []}, True),
    ("check gives no answer", None, True)])
def test_a_mark_the_check_rejects_still_keeps_stock_footage_off_its_punchline(monkeypatch, label, check, memes_on):
    """Review: filtering the marks themselves let a "messy kitchen" cutaway cover the punchline it was proposed on."""
    monkeypatch.setattr(settings, "clip_memes", memes_on)
    plan, _ = _edit(monkeypatch, check)
    assert plan.cutaways == [], label
    edit.attach_memes(plan)
    fail = next(r for r in plan.reactions if r.mood == "fail")
    when = plan.to_output(fail.at)
    assert any(start <= when <= end for start, end in edit._speaker_windows(plan)), label
    assert plan.cutaways == [], label


def test_a_check_that_gives_no_answer_means_no_meme_but_the_marks_stay(monkeypatch):
    for silent in (None, {"verdict": "fine"}, {"keep": "all"}):
        plan, _ = _edit(monkeypatch, silent)
        edit.attach_memes(plan)
        assert plan.meme_overlays == [] and [r.meme for r in plan.reactions] == [False, False]


def test_no_check_is_asked_when_no_meme_could_be_placed(monkeypatch):
    # Memes off, or no meme library to draw from (no key, no pack of the owner's, no customer memes).
    monkeypatch.setattr(settings, "clip_memes", False)
    plan, fake = _edit(monkeypatch, {"keep": [1, 2]})
    edit.attach_memes(plan)
    assert not fake.checks and plan.meme_overlays == []
    monkeypatch.setattr(settings, "clip_memes", True)
    monkeypatch.setattr(settings, "giphy_api_key", "")
    plan, fake = _edit(monkeypatch, {"keep": [1, 2]})
    edit.attach_memes(plan)
    assert not fake.checks and plan.meme_overlays == []
    edit.attach_memes(plan, has_audio=False)
    assert not fake.checks


def test_marks_from_a_stored_edit_are_not_checked_again(monkeypatch):
    calls = []
    monkeypatch.setattr(ai, "ask_json", lambda p, **k: calls.append(p))
    plan = edit.EditPlan(words=_words(), segments=[(0.0, 30.0)], speed=1.0, reactions=[edit.Reaction(8.0, "laugh")])
    edit.attach_memes(plan)
    assert plan.meme_overlays and not calls


def test_the_clean_vlog_marks_face_the_same_check(monkeypatch):
    fake = _AI({"keep": []})
    monkeypatch.setattr(ai, "ask_json", fake)
    words = _words()
    plan = edit.EditPlan(words=[], segments=[(0.5, words[-1].end + 0.2)], speed=1.0)
    edit.mark_reactions(plan, Moment(0.5, words[-1].end + 0.2), words)
    assert len(plan.reactions) == 2 and not fake.checks
    edit.attach_memes(plan)
    assert plan.meme_overlays == [] and len(fake.checks) == 1 and "[0] Most people" in fake.checks[0]


def test_every_mood_is_defined_by_what_the_line_must_be_in_both_marking_prompts():
    from app.clipper.moments import build_sentences
    sentences = build_sentences(_words())
    for prompt in (edit._edit_prompt([sentences], "t"), edit._reaction_prompt(sentences, "t")):
        assert reactions.GUIDE in prompt
    for mood in reactions.MOODS:
        assert f'- "{mood}":' in reactions.GUIDE
    assert "fun fact about a vegetable is not \"mindblown\"" in reactions.GUIDE


@pytest.mark.parametrize("reply,count,expected", [
    ({"keep": [1, 2]}, 2, {1, 2}), ({"keep": []}, 2, set()), ({"keep": ["2", 1.0, 9, True, 0]}, 2, {1, 2}),
    ({"keep": ["²", "1"]}, 2, {1}), ({"keep": 1}, 2, None), ({}, 2, None), (None, 2, None), (["keep"], 2, None),
])
def test_the_checks_answer_is_read_leniently_but_never_guessed(reply, count, expected):
    assert reactions.kept_numbers(reply, count) == expected
