"""An edit never keeps a line that points back without the line it points to, and a hook is never shown cut off.

Release-acceptance run 46354031232, main clip 1 (the NASA Ames talk at 105.6-137.2s): the AI's edit kept
"One we call ultraviolet radiation." and cut the sentence it answers, "Now, the Sun's radiation, as it comes down, it
comes down in a couple of different forms.", so the clip said "...the ozone layer. One we call ultraviolet
radiation." Its hook read "Why UV never reaches": the AI wrote a whole phrase, and clean_hook popped its last word
("us"/"you") as if it were a dangling word.
"""
import pytest

from app.clipper import ai, edit, moments
from app.clipper.moments import Moment, build_sentences
from app.clipper.transcribe import Word
from app.config import settings

# The talk's own words for the stretch (its NASA caption file), one sentence per line as Whisper punctuated them.
_TALK = [
    "Most of the ozone in our atmosphere is found up here in the stratosphere.",
    "We call this the ozone layer.",
    "Now, the Sun's radiation, as it comes down, it comes down in a couple of different forms.",
    "One we call ultraviolet radiation.",
    "Now this is an invisible form of light.",
    "It can't be seen.",
    "And this is a very damaging form of light, it can cause skin cancer, for example.",
    "But it's mainly absorbed here by the ozone layer.",
]


def _words(sentences, start=105.6, step=0.35, pause=0.4):
    words, at = [], start
    for sentence in sentences:
        for token in sentence.split():
            words.append(Word(token, at, at + step - 0.05, 0.99))
            at += step
        at += pause
    return words


@pytest.mark.parametrize("text", [
    "One we call ultraviolet radiation.", "Now this is an invisible form of light.", "It can't be seen.",
    "That's why it gets cold.", "And so it gets pretty cold", "Another class is UV-C.", "One of them is UV-B.",
    "The other one is absorbed.", "They never reach the ground.",
])
def test_lines_that_point_back(text):
    assert edit.points_back(text)


@pytest.mark.parametrize("text", [
    "Now, the Sun's radiation, as it comes down, it comes down in a couple of different forms.",
    "So here, it's getting down to temperatures of about minus 110 degrees.", "It turns out the sun is hot.",
    "This layer is warm.", "One day I went home.", "One of the coldest places on Earth.",
    "But also some of the coldest temperatures are found in the tropics.", "There's almost no UV radiation here.",
    "So the atmosphere is a bit warmer down here.",
])
def test_lines_that_stand_alone(text):
    # "And", "So" and "But" alone open most spoken sentences: treating them as pointers would undo every edit.
    assert not edit.points_back(text)


def test_with_antecedents_follows_a_chain_and_adds_nothing_else():
    sentences = build_sentences(_words(_TALK))
    assert len(sentences) == len(_TALK)
    # "One we call..." counts the forms the Sun's line names: that line always stays.
    assert edit.with_antecedents([0, 1, 3, 4, 7], sentences) == [0, 1, 2, 3, 4, 7]
    # A pronoun after a kept line finds its thing there: no padding.
    assert edit.with_antecedents([0, 5, 7], sentences) == [0, 5, 7]
    # Opening the cut, a pronoun needs what came before it, and that one in turn: back to the Sun's line.
    assert edit.with_antecedents([5, 7], sentences) == [2, 3, 4, 5, 7]
    assert edit.with_antecedents([0, 1, 2, 7], sentences) == [0, 1, 2, 7]


def test_the_edit_keeps_the_setup_sentence_the_ai_cut(monkeypatch):
    words = _words(_TALK)
    monkeypatch.setattr(settings, "clip_edit_target_sec", 18)
    # What the release run's edit did: every sentence but the one "One we call..." depends on.
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"keep": [0, 1, 3, 4, 5, 6, 7]})
    plan = edit.build_edit(Moment(words[0].start, words[-1].end), words, title="talk")
    said = " ".join(w.text for w in plan.words)
    assert "a couple of different forms. One we call ultraviolet radiation." in said
    assert said.startswith("Most of the ozone")


def test_clean_hook_keeps_a_phrase_ending_on_its_object():
    assert moments.clean_hook("Why UV never reaches us") == "Why UV never reaches us"
    assert moments.clean_hook("Nobody saw this") == "Nobody saw this"
    # Still trims a tail that really dangles (the old behaviour these tests pinned).
    assert moments.clean_hook("Five minutes to cross into the most") == "Five minutes to cross"


@pytest.mark.parametrize("hook,complete", [
    ("Why UV never reaches us", True), ("Sun's heat trapped up high", True), ("Why UV never reaches the", False),
    ("How the ozone layer quietly blocks the harmful UV light", False), ("Wow", False), ("", False),
])
def test_hook_is_complete(hook, complete):
    assert moments.hook_is_complete(hook) is complete


def test_fallback_hook_never_shows_a_title_cut_off():
    assert moments.fallback_hook("Why the Stratosphere Gets Warm") == "Why the Stratosphere Gets Warm"
    # Its first five words used to be shown: "How the Ozone Layer Blocks".
    assert moments.fallback_hook("How the Ozone Layer Blocks Harmful UV Light Today") == ""
    assert moments.fallback_hook("Ozone, the shield above us, explained for everyone today") == "Ozone, the shield above us"


def _reply(hook):
    return {"clips": [{"first": 0, "last": len(_TALK) - 1, "title": "How the Ozone Layer Blocks Harmful UV Light",
                       "hook": hook, "score": 90}]}


def test_a_cut_off_hook_is_asked_for_again(monkeypatch):
    words = _words(_TALK)
    sentences = build_sentences(words)
    unfinished = []
    found = moments._moments_from_reply(_reply("Why UV never reaches the"), sentences, words, 400.0,
                                        unfinished_hooks=unfinished)
    assert len(found) == 1 and found[0].hook != "Why UV never reaches"
    assert unfinished == [(found[0], "Why UV never reaches the")]
    asked = []
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **k: asked.append(prompt) or {"hooks": ["Why UV never reaches us"]})
    moments._rewrite_hooks(unfinished)
    assert found[0].hook == "Why UV never reaches us"
    assert "Why UV never reaches the" in asked[0]


def test_a_rewrite_that_is_still_cut_off_is_not_shown(monkeypatch):
    words = _words(_TALK)
    unfinished = []
    found = moments._moments_from_reply(_reply("Why UV never reaches the"), build_sentences(words), words, 400.0,
                                        unfinished_hooks=unfinished)
    stand_in = found[0].hook
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"hooks": ["How the ozone layer blocks the"]})
    moments._rewrite_hooks(unfinished)
    assert found[0].hook == stand_in and not stand_in.endswith(("the", "Blocks"))


def test_a_whole_hook_is_kept_without_asking(monkeypatch):
    words = _words(_TALK)
    unfinished = []
    found = moments._moments_from_reply(_reply("Why UV never reaches us"), build_sentences(words), words, 400.0,
                                        unfinished_hooks=unfinished)
    assert found[0].hook == "Why UV never reaches us" and unfinished == []
