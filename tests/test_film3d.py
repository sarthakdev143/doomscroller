import json
from pathlib import Path

import pytest

from app.motion import critic, film3d, story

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
        assert {s["focus"] for s in beat["shots"]} <= {a["who"] for a in beat["actors"]} | {"@setup"}
        assert all(beat["setup"] for s in beat["shots"] if s["focus"] == "@setup")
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


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.stem)
def test_no_shot_repeats_another_and_a_body_keeps_its_stance(path):
    script = json.loads(path.read_text(encoding="utf-8"))
    spans, words, duration = _timed(script)
    film = film3d.plan(script, spans, words, 24, duration=duration)
    assert critic.repeats(film) == []
    for beat in film["beats"]:
        for a in beat["actors"]:
            stances = {c if c in ("sit", "lie") else "stand" for c, _ in a["clips"]}
            assert len(stances) == 1, (a["who"], a["clips"])


def test_the_cues_are_only_the_twist_riser_and_hit():
    out = film3d.cues(12.0)
    assert [c.sound for c in out] == ["riser", "impact"] and out[-1].at == 12.0 and film3d.cues(None) == []


def test_the_critic_turns_each_problem_into_a_change():
    clean = {"size": "close", "azimuth": 28, "framing": {"bad_after": 0.0}, "exposure": {"problem": "", "lift": 0},
             "motion": [{"who": "a", "pops": [], "jumps": [], "slide": 0.1}]}
    assert critic.judge(clean, {"score": 8, "subject_visible": True, "broken": []}) == ([], {})
    problems, change = critic.judge(clean, {"skipped": "no vision model configured"})
    assert problems == ["vision: not judged (no vision model configured)"] and change == {}  # never a silent pass
    fine = {"score": 9, "subject_visible": True, "broken": []}
    framed = {**clean, "framing": {"bad_after": 0.6, "why_after": ["back to the camera"]}}
    problems, change = critic.judge(framed, fine)
    assert "back to the camera" in problems[0] and change == {"size": "medium", "azimuth": -28}
    popping = {**clean, "motion": [{"who": "a", "pops": [40], "jumps": [], "slide": 0.5}]}
    problems, change = critic.judge(popping, fine)
    assert len(problems) == 2 and change == {"blend": 24}
    problems, change = critic.judge(clean, {"score": 4, "subject_visible": True, "broken": ["face cut off"],
                                            "fix": "darker"})
    assert "face cut off" in problems[0] and change == {"exposure": -0.7}


def test_a_setup_grows_one_built_item_at_a_time_and_stays_on_its_table():
    script = json.loads(Path("app/motion/blender/samples/story3d_goldfish_en.json").read_text(encoding="utf-8"))
    spans, words, duration = _timed(script)
    film = film3d.plan(script, spans, words, 24, duration=duration)
    beats = film["beats"]
    assert {p for p, _ in beats[0]["setup"]} == {"fish_bowl", "goldfish"}
    tank = next(b for b in beats if any(p == "aquarium" for p, _ in b["setup"]))
    assert all(0 < f < 1 for p, f in tank["setup"] if p == "aquarium")  # built on screen, after the beat opens
    later = [b for b in beats if b is not tank and any(p == "aquarium" for p, _ in b["setup"])]
    assert later and all(f == 0.0 for b in later for p, f in b["setup"] if p == "aquarium")  # built once only
    assert {p for p, _ in beats[-1]["setup"]} >= {"aquarium", "filter"}  # still there for the person in the outro
    built = [f for b in beats for _, f in b["setup"] if f > 0]
    assert len(built) == len({p for b in beats for p, f in b["setup"] if f > 0})

def test_render_rerenders_only_the_worst_failing_shots_and_logs_every_round(monkeypatch, tmp_path):
    film = {"fps": 24, "cast": {}, "words": [], "beats": [
        {"place": "room", "start": 0, "end": 48, "say": "a", "actors": [], "setup": [],
         "shots": [{"start": 0, "end": 24, "size": "close", "focus": "x", "move": "static", "angle": "eye",
                    "azimuth": 28}, {"start": 24, "end": 48, "size": "wide", "focus": "x", "move": "static",
                                     "angle": "eye", "azimuth": -50}]}]}

    def entry(k, light=""):
        return {"beat": 0, "shot": k, "start": 24 * k, "end": 24 * k + 23, "size": "close" if k == 0 else "wide",
                "azimuth": 28, "framing": {"bad_after": 0.0}, "exposure": {"problem": light, "lift": 0},
                "motion": []}

    runs = []

    def blender(job, path):
        runs.append(job.get("only"))
        if job.get("only"):
            return {"critic": [entry(0)], "steps": [[0.5, 0, 1, "room"]]}
        return {"critic": [entry(0), entry(1)], "steps": [[0.2, 0, 1, "room"], [1.5, 0, 1, "room"]]}

    looks = iter([{"score": 3, "subject_visible": True, "broken": ["face cut off"], "fix": "wider"},
                  {"score": 9, "subject_visible": True, "broken": []},
                  {"score": 8, "subject_visible": True, "broken": []}])
    monkeypatch.setattr(film3d, "_blender", blender)
    monkeypatch.setattr(film3d, "fetch_assets", lambda cache: {})
    monkeypatch.setattr(film3d.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(critic, "strip", lambda frames, s, e, out: out)
    monkeypatch.setattr(critic, "look", lambda shot, beat, say, image: next(looks))
    report = film3d.render(film, tmp_path / "o.mp4", tmp_path)
    assert runs == [None, {"0": {"0": {"size": "medium"}}}]  # one round, only the failing shot, made wider
    log = report["critic_log"]
    assert len(log["shots"]["0:0"]) == 2 and log["shots"]["0:0"][-1]["problems"] == [] and log["passed"]
    assert log["rerendered"] == {"0:0": {"size": "medium"}}
    assert sorted(s[0] for s in report["steps"]) == [0.5, 1.5]  # the re-rendered shot's footsteps replace its old ones
