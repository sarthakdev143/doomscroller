"""The motion spike's pure logic: AI reply cleaning and the voice/caption timeline (no AI, no TTS, no browser)."""
from app.motion import audio, pipeline, script


def test_ranking_reply_is_cleaned_and_sorted():
    reply = {"title": "Tall", "unit": "height", "hook": "Guess the top.", "outro": "Your pick?",
             "items": [{"name": "B", "value": "828", "shown": "828 m", "say": "b"},
                       {"name": "A", "value": 443, "shown": "443 m", "say": "a"},
                       {"name": "bad", "value": "n/a", "say": "x"},
                       {"name": "C", "value": 508, "say": "c"}]}
    out = script.clean("ranking", reply)
    assert [it["name"] for it in out["items"]] == ["A", "C", "B"]
    assert out["items"][1]["shown"] == "508"
    assert script.lines(out) == ["Guess the top.", "a", "c", "b", "Your pick?"]
    assert script.clean("ranking", {**reply, "items": reply["items"][:2]}) is None


def test_facts_stat_without_number_becomes_fact():
    scenes = [{"kind": "hook", "say": "h"}, {"kind": "stat", "say": "s", "number": "lots"},
              {"kind": "stat", "say": "t", "number": "85", "suffix": "°"}, {"kind": "outro", "say": "o"}]
    out = script.clean("facts", {"title": "T", "scenes": scenes})
    assert [s["kind"] for s in out["scenes"]] == ["hook", "fact", "stat", "outro"]
    assert out["scenes"][2]["number"] == 85.0


def test_committed_sample_scripts_survive_cleaning():
    import json
    from pathlib import Path
    for path in (Path(script.__file__).parent / "samples").glob("*.json"):
        raw = json.loads(path.read_text(encoding="utf-8"))
        out = script.clean(raw["template"], raw)
        assert out is not None, path.name
        assert len(script.lines(out)) == len(script.lines(raw)), path.name


def test_timeline_and_words_cover_each_line():
    spans = pipeline.timeline([2.0, 3.0])
    assert spans[0][0] == 0 and spans[1][0] == spans[0][2]
    assert spans[1][2] > spans[1][1] + 3.0
    words = audio.estimate(["one", "two", "three"], 1.0, 3.0)
    assert [w.text for w in words] == ["one", "two", "three"]
    assert words[0].start == 1.0 and abs(words[-1].end - 4.0) < 1e-9
    assert all(a.end == b.start for a, b in zip(words, words[1:]))
