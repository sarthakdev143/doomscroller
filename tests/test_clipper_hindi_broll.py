"""B-roll for Hindi clips: subjects named in the speaker's own Devanagari words, searched in English through the
model's gloss, which a blind second reading must agree with, then judged and confirmed against both. Every test
stubs the AI and the stock library: no network, no ffmpeg."""
from __future__ import annotations

import re

import pytest

from app.clipper import ai, broll, edit, produce, shots
from app.clipper.broll import Candidate, StockClip, StockSession
from app.clipper.edit import Cutaway, EditPlan
from app.clipper.ingest import SourceVideo
from app.clipper.media import MediaInfo
from app.clipper.memes import MemeSession
from app.clipper.moments import Moment, build_sentences
from app.clipper.transcribe import Word
from app.config import settings

INFO = MediaInfo(duration=600.0, width=1280, height=720, fps=30.0, has_audio=True)

SENTENCES = [
    "आज मैं आपको अपने गाँव की कहानी सुनाता हूँ।",   # 0
    "मेरे घर के पास एक गाय रहती है।",              # 1: a cow, and the gloss says so
    "उसकी बात सुनकर सब हँसने लगे।",                # 2: "बात" names nothing filmable
    "हम सब आम आदमी हैं, कोई बड़ा नहीं।",            # 3: "आम" is the common man here, not a mango
    "बस यही मेरी ज़िंदगी है।",                       # 4: the payoff, which stays on the speaker
]


def _words():
    words, t = [], 0.0
    for sentence in SENTENCES:
        for w in sentence.split():
            words.append(Word(w, round(t, 2), round(t + 0.35, 2), 1.0))
            t += 0.45
        t += 0.3
    return words


EDIT_REPLY = {"keep": [0, 1, 2, 3, 4], "beats": [], "reactions": [], "broll": [
    {"sentence": 1, "phrase": "एक गाय", "subject": "गाय", "gloss": "cow", "query": "cow grazing", "seconds": 2.5},
    {"sentence": 2, "phrase": "उसकी बात", "subject": "बात", "gloss": "talk", "query": "people talking", "seconds": 2},
    {"sentence": 3, "phrase": "आम आदमी", "subject": "आम", "gloss": "mango", "query": "mango fruit", "seconds": 2},
    {"sentence": 0, "phrase": "अपने गाँव", "subject": "शहर", "gloss": "city", "query": "city skyline", "seconds": 2},
]}
# What a blind reader says each Hindi subject means in its own line.
BLIND = {"गाय": ("a cow", True), "आम": ("common man", False), "बात": ("talk", False), "शहर": ("city", True)}


class World:
    """The stubbed AI and stock library, recording what was asked."""

    def __init__(self, monkeypatch, *, blind=BLIND, judge_fits=True, edit_reply=EDIT_REPLY):
        self.searched: list[str] = []
        self.judged: list[tuple[str, str]] = []
        self.confirmed: list[str] = []
        self.gloss_prompts: list[str] = []
        self.blind, self.judge_fits, self.edit_reply = blind, judge_fits, edit_reply
        monkeypatch.setattr(settings, "pixabay_api_key", "k")
        monkeypatch.setattr(settings, "pexels_api_key", "")
        monkeypatch.setattr(settings, "clip_broll", True)
        monkeypatch.setattr(ai, "available", lambda: True)
        monkeypatch.setattr(ai, "can_see", lambda: True)
        monkeypatch.setattr(ai, "backend", lambda: "api")
        monkeypatch.setattr(ai, "ask_json", self.ask_json)
        monkeypatch.setattr(shots, "judge", self.judge)
        monkeypatch.setattr(shots, "confirm", self.confirm)
        monkeypatch.setattr(broll, "fetch", self.fetch)

    def ask_json(self, prompt, *, files=(), model=""):
        if prompt.startswith("You are a short-form video editor cutting one clip"):
            return self.edit_reply
        if "what those words refer to in that line" in prompt:
            self.gloss_prompts.append(prompt)
            if self.blind is None:
                return None
            items = []
            for n, words in re.findall(r'\[(\d+)\] Line: ".*?"\n    Words: "(.*?)"', prompt):
                english, physical = self.blind[words]
                items.append({"n": int(n), "english": english, "physical": physical})
            return {"items": items}
        return None  # the reaction check and anything else: no answer

    def judge(self, found, spoken, subject=""):
        self.judged.append((spoken, subject))
        return shots.Verdict(list(found[:1]) if self.judge_fits else [], "", tuple(c.video_id for c in found))

    def confirm(self, path, offset, seconds, spoken, subject=""):
        self.confirmed.append(subject)
        return True

    def fetch(self, query, seconds, *, exclude=(), choose=None, verify=None):
        self.searched.append(query)
        found = [Candidate(video_id=f"v-{query}", link="https://cdn.example/v.mp4", duration=12.0,
                           thumbnail="https://cdn.example/t.jpg", provider=broll.PIXABAY)]
        picked = choose(found) if choose else found
        if not picked or not choose.verify("/stock/v.mp4", 0.5, seconds):
            return None
        return StockClip(video_id=picked[0].video_id, path="/stock/v.mp4", duration=12.0, author="A. Shooter",
                         offset=0.5, provider=broll.PIXABAY)


def _prepare(world_warnings=None):
    words = _words()
    moment = Moment(0.0, words[-1].end + 0.4, kind="speech")
    warnings = world_warnings if world_warnings is not None else []
    return produce.prepare_edit(SourceVideo(path="s.mp4", title="गाँव"), INFO, moment, words, timed=True,
                                language="hi", stings={}, stock=StockSession(), mstock=MemeSession(),
                                warn=warnings.append)


# ---- the grounding check, in Hindi -------------------------------------------------------------------------------

@pytest.mark.parametrize("subject, gloss, query, sentence, ok", [
    ("गाय", "cow", "cow grazing", "मेरे घर के पास एक गाय रहती है।", True),
    ("पानी की बोतल", "water bottle", "water bottle", "उसने पानी की बोतल उठाई।", True),
    ("ज़मीन", "farmland", "farmland", "हमारी जमीन बहुत बड़ी है।", True),          # nukta spelled two ways
    ("गाँव", "village", "indian village", "मैं गांव गया था।", True),              # chandrabindu against anusvara
    ("भैंस", "buffalo", "buffalo", "मेरे घर के पास एक गाय रहती है।", False),     # not in the sentence
    ("गाय भैंस", "cow buffalo", "cow", "मेरे घर के पास एक गाय रहती है।", False),  # half of it not said
    ("बात", "talk", "people talking", "उसकी बात सुनकर सब हँसे।", False),         # names nothing filmable
    ("गाय", "thing", "thing", "मेरे घर के पास एक गाय रहती है।", False),          # an abstract gloss
    ("गाय", "", "cow", "मेरे घर के पास एक गाय रहती है।", False),                 # no gloss at all
    ("गाय", "cow", "गाय", "मेरे घर के पास एक गाय रहती है।", False),             # a Devanagari search
    ("गाय", "cow", "farm animal", "मेरे घर के पास एक गाय रहती है।", False),     # the search drops the gloss
    ("गाय", "गाय", "cow", "मेरे घर के पास एक गाय रहती है।", False),              # a gloss that is not English
    ("गाय", "a big brown dairy cow", "cow", "मेरे घर के पास एक गाय रहती है।", False),  # a description, not a word
    ("की", "of", "of", "उसने पानी की बोतल उठाई।", False),                          # a postposition alone
])
def test_a_hindi_subject_must_be_the_speakers_words_and_its_gloss_the_search(subject, gloss, query, sentence, ok):
    assert edit.grounded_subject(subject, query, sentence, gloss) is ok


def test_english_grounding_is_unchanged_and_ignores_a_gloss():
    assert edit.grounded_subject("flooded street", "flooded street", "The flooded street outside was deep.")
    assert not edit.grounded_subject("game", "chess game", "Bro, you've literally ruined the game.", "game")
    assert not edit.grounded_subject("wet ball", "duck pond", "if you make the ball wet you win", "ball")


def test_the_hindi_prompt_asks_for_a_gloss_and_the_english_prompt_does_not():
    english = edit._edit_prompt(build_sentences([Word(t, i, i + 0.5) for i, t in
                                                 enumerate("It has a big airport. We flew.".split())]), "x")
    hindi = edit._edit_prompt(build_sentences(_words()), "x")
    assert '"gloss"' not in english and '"query" is a 2-3 word stock video search that contains the subject.' in english
    assert '"gloss"' in hindi and "searched in English" in hindi and "copied in the script the sentence uses" in hindi
    for rule in ("Never for an abstract idea", "or the final sentence", "When in doubt whether the thing is concrete"):
        assert rule in hindi and rule in english, "every never-rule holds for Hindi too"


# ---- through the real edit pass and attach_stock -------------------------------------------------------------------

def test_a_hindi_clip_gets_the_cutaway_the_speaker_named_searched_in_english(monkeypatch):
    world = World(monkeypatch)
    plan = _prepare()
    assert [(c.subject, c.query) for c in plan.cutaways] == [("गाय", "cow grazing")]
    assert plan.cutaways[0].clip is not None and plan.cutaways[0].clip.author == "A. Shooter"
    assert world.searched == ["cow grazing"], "the mango was never searched; nothing in Devanagari ever is"
    spoken, subject = world.judged[0]
    assert subject == "cow (गाय)" and "गाय" in spoken, "the judge sees the English thing and the speaker's word"
    assert world.confirmed == ["cow (गाय)"], "the seconds that play are checked against the same"
    gloss_prompt = world.gloss_prompts[0]
    assert '"गाय"' in gloss_prompt and '"आम"' in gloss_prompt and "mango" not in gloss_prompt and "cow" not in gloss_prompt, \
        "the blind reading never sees the edit pass's gloss"
    assert '"बात"' not in gloss_prompt and '"शहर"' not in gloss_prompt, "ungrounded subjects never got that far"
    assert len(world.gloss_prompts) == 1, "one blind reading per clip"


def test_no_answer_from_the_blind_reading_means_no_hindi_b_roll(monkeypatch):
    world = World(monkeypatch, blind=None)
    plan = _prepare()
    assert plan.cutaways == [] and world.searched == [] and world.judged == []


def test_a_blind_reading_that_names_another_thing_drops_the_cutaway(monkeypatch):
    world = World(monkeypatch, blind={**BLIND, "गाय": ("buffalo", True)})
    plan = _prepare()
    assert plan.cutaways == [] and world.searched == []


def test_a_thing_read_as_not_physical_is_dropped(monkeypatch):
    world = World(monkeypatch, blind={**BLIND, "गाय": ("cow", False)})
    assert _prepare().cutaways == [] and world.searched == []


def test_when_the_judge_rejects_every_shot_the_retry_searches_the_gloss_not_devanagari(monkeypatch):
    world = World(monkeypatch, judge_fits=False)
    plan = _prepare()
    assert plan.cutaways == []
    assert world.searched == ["cow grazing", "cow"], "the subject-only retry is the English of the speaker's word"
    assert not any(edit._devanagari(q) for q in world.searched)


def test_no_judge_means_no_cutaway_for_hindi_too(monkeypatch):
    world = World(monkeypatch)
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": None)
    assert _prepare().cutaways == []
    assert world.searched == ["cow grazing"]


def test_a_hindi_cutaway_without_a_confirmed_gloss_is_never_searched(monkeypatch):
    world = World(monkeypatch, blind={**BLIND, "चाय": ("tea", True)})
    plan = EditPlan(words=_words(), segments=[(0.0, 17.0)], speed=1.0,
                    cutaways=[Cutaway(6.0, 2.5, "tea cup", subject="चाय"),              # from before glosses
                              Cutaway(9.0, 2.5, "चाय का कप", subject="चाय", gloss="tea")])  # a Devanagari search
    assert edit.attach_stock(plan) == [] and plan.cutaways == [] and world.searched == []
    assert world.gloss_prompts and "चाय का कप" not in "".join(world.searched)


def test_english_clips_never_pay_for_a_gloss_check(monkeypatch):
    world = World(monkeypatch)
    plan = EditPlan(words=[Word(t, i * 0.5, i * 0.5 + 0.4) for i, t in enumerate(
        "We went to the beach and saw a big airport near the sea today".split())],
        segments=[(0.0, 20.0)], speed=1.0, cutaways=[Cutaway(5.0, 2.0, "busy airport", subject="airport")])
    edit.attach_stock(plan)
    assert world.gloss_prompts == [] and world.searched == ["busy airport"] and len(plan.cutaways) == 1
    assert world.judged[0][1] == "airport"


def test_the_seam_hands_hindi_clips_to_attach_stock(monkeypatch):
    attached = []
    plan = EditPlan(words=[Word("यह", 1.0, 1.3)], segments=[(1.0, 10.0)])
    steps = produce.Steps(build_edit=lambda *a, **k: plan, attach_stock=lambda e, s: attached.append(e) or [],
                          attach_memes=lambda *a, **k: [])
    produce.prepare_edit(SourceVideo(path="s.mp4", title="t"), INFO, Moment(1.0, 10.0, kind="speech"),
                         [Word("यह", 1.0, 1.3)], timed=True, language="hi", stings={}, stock=None,
                         mstock=MemeSession(), warn=lambda m: None, steps=steps)
    assert attached == [plan]


def test_a_phrase_spelled_with_a_nukta_still_lands_on_the_transcripts_word():
    """Sarvam wrote "जमीन"; the model copied "ज़मीन". The cutaway still lands on that word."""
    words = [Word(w, i * 0.5, i * 0.5 + 0.4) for i, w in enumerate("हमारी जमीन बहुत बड़ी है। हम खुश हैं।".split())]
    sentences = build_sentences(words)
    reply = {"broll": [{"sentence": 0, "phrase": "हमारी ज़मीन", "subject": "ज़मीन", "gloss": "farmland",
                        "query": "green farmland", "seconds": 2}]}
    found = edit._reply_cutaways(reply, sentences, words, set(range(len(words))))
    assert [(c.at, c.subject, c.gloss, c.said) for c in found] == [(0.0, "ज़मीन", "farmland", sentences[0].text)]
    beats = edit._reply_beats({"beats": [{"sentence": 0, "phrase": "ज़मीन", "style": "punch"}]}, sentences, words,
                              set(range(len(words))))
    assert beats == [], "beats and reactions keep exact matching"
