import json
from pathlib import Path

import pytest

from app.motion import film3d

SAMPLES = sorted(Path("app/motion/blender/samples").glob("story3d_*.json"))


def _spans(n, sec=5.0):
    return [(i * sec, i * sec + 0.1, (i + 1) * sec) for i in range(n)]


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.stem)
def test_samples_plan_into_contiguous_shots_cut_like_the_reference(path):
    script = json.loads(path.read_text(encoding="utf-8"))
    film3d.check(script)
    n = len(script["scenes"])
    words = [{"text": "w", "start": i * 0.37, "end": i * 0.37 + 0.3} for i in range(int(n * 5 / 0.37))]
    film = film3d.plan(script, _spans(n), words, 30, duration=n * 5.0)
    edge = 0
    for beat, scene in zip(film["beats"], script["scenes"]):
        assert beat["start"] == edge and beat["shots"][0]["start"] == beat["start"]
        for a, b in zip(beat["shots"], beat["shots"][1:]):
            assert a["end"] == b["start"]
        assert beat["shots"][-1]["end"] == beat["end"]
        lengths = [(s["end"] - s["start"]) / 30 for s in beat["shots"]]
        hold = film3d.REVEAL_HOLD if scene["kind"] == "reveal" else film3d.CUT_SEC
        assert all(film3d.MIN_SHOT <= x for x in lengths)
        assert lengths[0] <= hold + film3d.SNAP + 0.05 and all(x <= 1.9 for x in lengths[1:-1])
        assert {s["focus"] for s in beat["shots"]} <= {a["who"] for a in beat["actors"]}
        if scene.get("near"):  # the scale reveal: off the small figure's face, then the big one side on
            biggest = max(beat["actors"], key=lambda a: script["cast"][a["who"]]["size"])["who"]
            first, second = beat["shots"][:2]
            assert (first["move"], first["focus"], first["behind"]) == ("pull_reveal", scene["near"], biggest)
            assert (second["size"], second["focus"]) == ("scale", biggest)
        edge = beat["end"]
    assert edge == n * 5 * 30
    places = [s["place"] for s in script["scenes"]]
    for i in range(1, n):
        if places[i] != places[i - 1] and script["scenes"][i]["kind"] != "reveal":
            assert film["beats"][i]["shots"][0]["move"] == "whip"


def test_actors_walk_their_speed_and_stop_when_they_then_stand():
    cast = {"m": {"model": "man", "size": 1.7, "dim": "h"}}
    walk = film3d._actor({"who": "m", "do": "walk", "at": [1, 2]}, cast, 4.0)
    assert walk["from"] == [1, 2, 0] and walk["to"] == pytest.approx([1 + 1.3 * 4, 2, 0])
    stop = film3d._actor({"who": "m", "do": "walk", "face": 90, "then": "idle"}, cast, 4.0)
    assert stop["stop"] == 0.55 and stop["to"] == pytest.approx([0, 1.3 * 4 * 0.55, 0], abs=1e-9)
    assert stop["clips"] == [["walk", 0.0], ["idle", 0.55]]


def test_check_names_the_bad_field():
    bad = {"cast": {"m": {"model": "man", "size": 1.7, "dim": "h"}},
           "scenes": [{"say": "x", "place": "moon", "actors": [{"who": "m"}]}]}
    with pytest.raises(ValueError, match="place"):
        film3d.check(bad)
    bad["scenes"][0].update(place="room", actors=[{"who": "m", "do": "fly"}])
    with pytest.raises(ValueError, match="action"):
        film3d.check(bad)


def test_cues_whoosh_into_beats_and_hit_the_reveal():
    script = json.loads(SAMPLES[-1].read_text(encoding="utf-8"))  # the whale: has a reveal
    n = len(script["scenes"])
    film = film3d.plan(script, _spans(n), [], 30, duration=n * 5.0)
    out = film3d.cues(film, 27.0)
    kinds = [c.sound for c in out]
    assert kinds.count("whoosh") >= n - 1 and "riser" in kinds and out[-1].at == 27.0
