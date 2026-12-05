import json
from pathlib import Path

import pytest

from app.motion import film3d, story

SAMPLES = sorted(Path("app/motion/blender/samples").glob("story3d_*.json"))


def _timed(script, wps=2.7):
    """Spans and words as the voice would give them: each line spoken at ``wps`` after a short lead."""
    spans, words, t = [], [], 0.0
    for scene in script["scenes"]:
        said = scene["say"].split()
        voice = t + 0.25
        for j, w in enumerate(said):
            words.append({"text": w, "start": voice + j / wps, "end": voice + (j + 0.8) / wps})
        end = voice + len(said) / wps + 0.35
        spans.append((t, voice, end))
        t = end
    return spans, words, t


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.stem)
def test_samples_cut_only_on_their_planned_words_and_hold_two_to_four_seconds(path):
    script = json.loads(path.read_text(encoding="utf-8"))
    film3d.check(script)
    spans, words, duration = _timed(script)
    film = film3d.plan(script, spans, words, 24, duration=duration)
    edge, lengths = 0, []
    for beat, scene in zip(film["beats"], script["scenes"]):
        assert beat["start"] == edge and beat["shots"][0]["start"] == beat["start"]
        for a, b in zip(beat["shots"], beat["shots"][1:]):
            assert a["end"] == b["start"]
        assert beat["shots"][-1]["end"] == beat["end"]
        least = film3d.MIN_SHOT_REVEAL if scene["kind"] == "reveal" else film3d.MIN_SHOT
        lengths += [(s["end"] - s["start"]) / 24 for s in beat["shots"]]
        assert all((s["end"] - s["start"]) / 24 >= least - 0.05 for s in beat["shots"])
        assert all(s["move"] in story.MOVES + ("pull_out",) for s in beat["shots"])
        assert {s["focus"] for s in beat["shots"]} <= {a["who"] for a in beat["actors"]}
        edge = beat["end"]
    assert 2.0 <= sum(lengths) / len(lengths) <= 4.0 and max(lengths) <= film3d.MAX_SHOT + 1.0


def test_an_actors_clips_expressions_and_props_follow_the_shots():
    script = json.loads(SAMPLES[0].read_text(encoding="utf-8"))
    script["scenes"] = [{"kind": "hook", "place": "room", "say": "She picked up the phone, and then she screamed so loudly that the whole street heard her.",
                         "shots": [{"cut_on": "She", "subject": next(iter(script["cast"])), "action": "pickup",
                                    "expression": "neutral", "props": ["phone"], "camera": "push_in", "size": "medium",
                                    "others": []},
                                   {"cut_on": "screamed", "subject": next(iter(script["cast"])), "action": "shock",
                                    "expression": "fear", "props": [], "camera": "static", "size": "close",
                                    "others": []}]}]
    spans, words, duration = _timed(script, wps=2.0)
    beat = film3d.plan(script, spans, words, 24, duration=duration)["beats"][0]
    lead = beat["actors"][0]
    assert [c for c, _ in lead["clips"]] == ["pickup", "shock"] and 0.4 < lead["clips"][1][1] < 0.6  # cut on "screamed"
    assert [x for x, _ in lead["expressions"]] == ["neutral", "fear"] and lead["props"] == ["phone"]
    assert [s["size"] for s in beat["shots"]] == ["medium", "close"]


def test_clean_maps_to_real_assets_and_reports_every_substitution():
    reply = {"title": "t", "cast": [{"id": "Ana", "kind": "woman", "look": "x"}],
             "scenes": [{"kind": "hook", "say": f"line {i} words here", "place": "airplane",
                         "shots": [{"subject": "ana", "action": "sleeping", "expression": "terrified",
                                    "props": ["smartphone", "parachute"], "camera": "orbit", "size": "close"}]}
                        for i in range(4)]}
    out = story.clean(reply)
    shot = out["scenes"][0]["shots"][0]
    assert out["scenes"][0]["place"] == "cabin" and shot["action"] == "lie" and shot["expression"] == "fear"
    assert shot["props"] == ["phone"]
    asked = {(r["field"], r["asked"], r["used"]) for r in out["plan_report"]}
    assert ("prop", "parachute", None) in asked and ("place", "airplane", "cabin") in asked
    with pytest.raises(ValueError, match="no asset"):
        film3d.check({**out, "scenes": [{**out["scenes"][0], "shots": [{**shot, "props": ["parachute"]}]}]})


def test_cues_whoosh_only_where_the_place_changes():
    script = json.loads(SAMPLES[0].read_text(encoding="utf-8"))
    spans, words, duration = _timed(script)
    film = film3d.plan(script, spans, words, 24, duration=duration)
    out = film3d.cues(film, 12.0)
    places = [b["place"] for b in film["beats"]]
    changes = sum(1 for a, b in zip(places, places[1:]) if a != b)
    assert sum(c.sound == "whoosh" for c in out) == changes and out[-1].at == 12.0
