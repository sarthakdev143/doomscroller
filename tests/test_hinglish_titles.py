"""Titles, hooks and descriptions follow the language's title style (languages.Language.title_style): Hindi in
Hinglish, other Indian languages in Roman script mixed with English, English plain. With fakes: no real AI call."""
from __future__ import annotations

import numpy as np

from app.clipper import ai, languages, moments, translate
from app.clipper.moments import Moment, Sentence
from app.clipper.signals import Signals
from app.clipper.transcribe import Word

ENGLISH = "This Robot Does All The Cleaning Now"
HINGLISH = "Kunali vs robot: pochha kaun laayega?"


def _signals(duration: float = 60.0) -> Signals:
    n = int(duration)
    return Signals(duration=duration, motion=np.full(n, 0.3), loudness=np.full(n, -28.0),
                   brightness=np.full(n, 0.5), centroid=np.full(n, 0.5), centroid_weight=np.ones(n), cuts=[])


def _words() -> list[Word]:
    return [Word(f"Shabd{i}." if i % 6 == 5 else f"Shabd{i}", i * 0.5, i * 0.5 + 0.4) for i in range(80)]


def test_the_prompt_asks_for_hinglish_for_hindi_and_english_for_english():
    sentence = [Sentence(0, 0.0, 2.0, "robot aaya", 0, 2)]
    hindi = moments._speech_prompt(sentence, 2, "New ROBOT for HOME", language="hi")
    assert "Hinglish" in hindi and "NEVER Devanagari" in hindi and HINGLISH in hindi, "the real case as a style example"
    assert "Robot aaya, phir bhi pochha main laaun?" in hindi
    english = moments._speech_prompt(sentence, 2, "Space food", language="en")
    assert "plain English" in english and "Hinglish" not in english and HINGLISH not in english
    tamil = moments._speech_prompt(sentence, 2, "Title", language="ta")
    assert "Tamil" in tamil and "Latin script, mixed with everyday English" in tamil and HINGLISH not in tamil
    spanish = moments._speech_prompt(sentence, 2, "Title", language="es")
    assert "Español" in spanish and "Latin script, mixed" not in spanish


def test_the_registry_says_which_languages_title_in_roman_script():
    assert languages.BY_CODE["hi"].roman_titles and languages.BY_CODE["ta"].roman_titles
    assert not languages.BY_CODE["en"].roman_titles and not languages.BY_CODE["ja"].roman_titles


def test_the_frames_prompt_carries_the_language_too(monkeypatch):
    seen = []
    monkeypatch.setattr(moments, "_frame_strip", lambda *a: None)
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **k: seen.append(prompt) or {"clips": []})
    moments._ai_rank_visual("v.mp4", [Moment(0.0, 20.0)], "New ROBOT for HOME", language="hi")
    moments._ai_rank_visual("v.mp4", [Moment(0.0, 20.0)], "Talk", language="en")
    moments._ai_rank_visual("v.mp4", [Moment(0.0, 20.0)], "Film")
    assert "Hinglish" in seen[0] and "plain English" in seen[1] and "Write the title, hook" not in seen[2]


def test_a_translation_into_hindi_titles_in_hinglish_and_captions_in_devanagari():
    prompt = translate._prompt("en", [languages.BY_CODE["hi"], languages.BY_CODE["es"]], ["hello"],
                               {"hook": "", "title": "t", "reveal": "", "description": "", "tags": [], "cards": []})
    assert "Except the Hindi title, description and hashtags: write those in Hinglish" in prompt
    assert "Hindi in Devanagari script" in prompt and "Except the Spanish" not in prompt


def _pick(monkeypatch, rewrite, language="hi"):
    """pick_speech with one English-titled clip, and ``rewrite`` as the answer to any second ask."""
    asks = []

    def fake(prompt, **kw):
        if prompt.startswith("You choose the moments"):
            asks.append(prompt)
            return {"clips": [{"first": 0, "last": 5, "title": ENGLISH, "hook": "Robot cleans the floor",
                               "description": "A new robot cleans the house.", "score": 90}]}
        if "not in Hinglish" not in prompt:
            return None  # the outcome check: every clip complete as picked
        asks.append(prompt)
        if isinstance(rewrite, Exception):
            raise rewrite
        return rewrite

    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(ai, "ask_json", fake)
    picked = moments.pick_speech(_words(), _signals(), count=1, min_sec=15, max_sec=30, target_sec=22,
                                 min_score=75.0, language=language)
    return picked, asks


def test_an_english_title_on_a_hindi_job_is_rewritten_in_hinglish_once(monkeypatch):
    picked, asks = _pick(monkeypatch, {"clips": [{"title": HINGLISH, "hook": "Robot aaya, phir bhi pochha main laaun?",
                                                  "description": "Robot aaya par pochha phir bhi Kunali ko lagana pada."}]})
    assert len(asks) == 2 and ENGLISH in asks[1] and "Hinglish" in asks[1]
    assert picked[0].title == HINGLISH and picked[0].hook == "Robot aaya, phir bhi pochha main laaun?"
    assert picked[0].description.startswith("Robot aaya par pochha")


def test_a_rewrite_still_off_style_or_no_answer_keeps_the_clip_as_it_was(monkeypatch):
    for answer in ({"clips": [{"title": "Robot Cleans House", "hook": "Wow", "description": "x"}]}, None,
                   ai.AIBusy(60.0), ai.AIUnavailable("down")):
        picked, asks = _pick(monkeypatch, answer)
        assert len(asks) == 2, "asked once more, never more"
        assert len(picked) == 1 and picked[0].title == ENGLISH, "the job never blocks on a title"


def test_a_hinglish_rewrite_with_an_english_hook_takes_the_titles_hook(monkeypatch):
    clip = Moment(0.0, 20.0, title=ENGLISH, ai_title=True, hook="Robot cleans the floor", description="English.")
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {
        "clips": [{"title": HINGLISH, "hook": "Who brings the mop", "description": "x"}]})
    moments._restyle([clip], "hi")
    assert clip.title == HINGLISH and clip.hook == moments.fallback_hook(HINGLISH) and clip.description == "English."


def test_hinglish_titles_and_other_languages_are_never_asked_again(monkeypatch):
    for title, language in ((HINGLISH, "hi"), (ENGLISH, "en"), (ENGLISH, "ta"), (ENGLISH, "")):
        clip = Moment(0.0, 20.0, title=title, ai_title=True)
        monkeypatch.setattr(ai, "ask_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked")))
        moments._restyle([clip], language)
        assert clip.title == title
    devanagari = Moment(0.0, 20.0, title="नया रोबोट आया", ai_title=True)
    rule_based = Moment(0.0, 20.0, title=ENGLISH, ai_title=False)
    asked = []
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **k: asked.append(prompt) or None)
    moments._restyle([devanagari, rule_based], "hi")
    assert len(asked) == 1 and "नया रोबोट आया" in asked[0] and ENGLISH not in asked[0]
