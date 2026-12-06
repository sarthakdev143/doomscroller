import json
from pathlib import Path

import pytest

skia = pytest.importorskip("skia")

from app.motion import story  # noqa: E402
from app.motion.cartoon import sets, short  # noqa: E402

PLAN = Path(__file__).resolve().parents[1] / "app" / "motion" / "cartoon" / "samples" / "lightning_short.json"


def _film():
    script = json.loads(PLAN.read_text(encoding="utf-8"))
    plan = short._voice(script, Path("unused"), estimate=True)
    words = [{"text": w.text, "start": w.start, "end": w.end} for ws in plan["line_words"] for w in ws]
    return short.Film(script, short.timeline(script, plan["spans"], words, plan["duration"]), words,
                      plan["duration"])


def test_the_planner_checks_a_plan_against_the_2d_catalog_and_keeps_its_timing_fields():
    reply = {"title": "T", "cast": [{"id": "roy", "kind": "ranger"}, {"id": "bear", "kind": "Bear"}],
             "scenes": [{"kind": "hook", "say": f"Line {i} where lightning hit him.", "place": "lakeside",
                         "year": 1977 if i else "soon",
                         "shots": [{"cut_on": "Line", "subject": "roy", "action": "slap_fire", "camera": "dolly",
                                    "size": "close", "props": ["fishing rod", "laser"], "place": "cab",
                                    "strike": "hit" if i else "nope"}]} for i in range(4)]}
    got = story.clean(reply, short.CATALOG)
    shot = got["scenes"][1]["shots"][0]
    assert got["cast"]["bear"]["model"] == "bear" and got["scenes"][1]["place"] == "lake"
    assert shot["props"] == ["rod"] and shot["camera"] == "dolly" and shot["place"] == "cab"
    assert shot["strike"] == "hit" and got["scenes"][1]["year"] == 1977
    assert "strike" not in got["scenes"][0]["shots"][0] and "year" not in got["scenes"][0]  # not a word / a year
    assert story.clean(reply)["scenes"][1]["place"] in story.film3d.PLACES  # the 3D route keeps its own catalog


def test_lightning_lands_where_the_plan_says_and_a_runner_is_spared_for_the_tower():
    film = _film()
    by_place = {}
    for sh in film.shots:
        for when, target in film._strikes(sh):
            by_place.setdefault(sh.place, []).append(target.who if target else "set")
    assert by_place["tower"] == ["set", "roy"]  # the bolt sets the tower alight, then takes his toenail
    assert by_place["backyard"] == ["wife"] and by_place["cab"] == ["roy"]
    swing = next(sh for sh in film.shots if sh.acts[sh.subject][0] == "swing")
    assert swing.strike is not None and not film._strikes(swing)  # the stick's blow is not lightning
    boss = next(sh for sh in film.shots if sh.subject == "chief")
    assert film._far_bolts(boss)  # "saw lightning far away": a bolt on the horizon, nobody hit


def test_every_shot_keeps_the_focus_face_under_the_caption_line_and_none_repeats():
    film = _film()
    band_bottom = short.H * short.CAPTION_LINE + 80
    for sh in film.shots:
        t = (sh.start + sh.end) / 2
        cam = film.camera(t, sh)
        actor = film.cast[(sh.scene, sh.subject)]
        actor.stand(sets.SETS[sh.place])
        x, y = film.head_top(actor, sh)
        if "truck" in sh.props:
            continue  # a face in a truck's window, framed by the truck
        assert cam(x, y, actor.depth)[1] >= band_bottom - 40, (sh.start, sh.place, sh.subject)
    assert short.critic(film, [], [], {}, film.words)["repeats"] == []


def test_the_multiplane_camera_moves_far_planes_less_and_blurs_by_distance_from_focus():
    cam = short.Camera(2.0, (short.O[0] + 300, short.O[1]), 1.0, short.SHARP["close"])
    near, far = cam(540, 960, 1.0), cam(540, 960, 0.1)
    assert abs(near[0] - 540) > 5 * abs(far[0] - 540)  # the camera's travel: the far plane barely moves
    assert cam.shrink(1.0) == 1 and cam.shrink(0.1) > cam.shrink(0.8) > 1 and cam.shrink(1.7) > 1
