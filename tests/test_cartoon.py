import math

import pytest

skia = pytest.importorskip("skia")

from app.motion.cartoon import anim, fx, lightning, ranger  # noqa: E402
from app.motion.cartoon.rig import Pose  # noqa: E402

from tests.test_lightning_mix import WORDS  # noqa: E402


def _end(rig, root, pose, lower):
    m = rig.matrices(root, pose)[lower]
    p = m.mapXY(0, rig.bones[lower].length)
    return p.x(), p.y()


@pytest.mark.parametrize("bend", [1, -1])
def test_ik_puts_the_hand_on_the_target(bend):
    rig, _ = ranger.ranger()
    root = lightning._root()
    shoulder = rig.matrices(root, Pose())["arm_l"].mapXY(0, 0)
    for dx, dy in ((120, 160), (-60, 200), (180, -40)):
        target = (shoulder.x() + dx, shoulder.y() + dy)
        pose = Pose()
        rig.ik("arm_l", "fore_l", target, root, pose, bend=bend)
        x, y = _end(rig, root, pose, "fore_l")
        assert math.hypot(x - target[0], y - target[1]) < 1.0


def test_ik_straightens_towards_a_target_out_of_reach():
    rig, _ = ranger.ranger()
    root = lightning._root()
    shoulder = rig.matrices(root, Pose())["arm_r"].mapXY(0, 0)
    pose = Pose()
    rig.ik("arm_r", "fore_r", (shoulder.x() - 2000, shoulder.y()), root, pose)
    x, y = _end(rig, root, pose, "fore_r")
    assert abs(y - shoulder.y()) < 2 and x < shoulder.x()  # the arm points straight at it


def test_easing_overshoots_and_anticipates():
    assert max(anim.back_out(u / 50) for u in range(51)) > 1.05 and anim.back_out(1) == pytest.approx(1)
    assert min(anim.back_in(u / 50) for u in range(51)) < -0.05 and anim.back_in(1) == pytest.approx(1)
    track = anim.Track((0, (0.0, 0.0)), (1, (10.0, 20.0)))
    assert track(0.5) == pytest.approx((5.0, 10.0)) and track(-1) == (0.0, 0.0) and track(9) == (10.0, 20.0)


def test_lipsync_closes_the_lips_on_m_b_p_and_opens_on_vowels():
    assert ranger.lipsync(0.9, "m")["mouth_open"] == 0
    assert ranger.lipsync(0.9, "a")["mouth_open"] > ranger.lipsync(0.2, "a")["mouth_open"] > 0
    assert ranger.lipsync(0.8, "o")["mouth_round"] > 0.5


def test_thrown_props_land_on_the_bank_and_settle():
    scene = lightning.Scene(lightning.beats(WORDS))
    x, y, ang, _ = scene.hat_flight[-1]
    assert y == pytest.approx(lightning.GROUND, abs=2)
    assert min(abs(ang - k * 360) for k in range(-5, 6)) < 2  # flat on the grass, right way up
    assert min(p[1] for p in scene.hat_flight) < scene.hat_flight[0][1] - 300  # it flew up first


def test_the_xray_flickers_skeleton_and_him_three_times_on_the_strike():
    scene = lightning.Scene(lightning.beats(WORDS))
    frames = [scene.xray(scene.S + (k + 0.5) / lightning.FPS) for k in range(12)]
    assert frames == [True, True, False, False] * 2 + [True, True, False, False]
    assert not scene.xray(scene.S - 0.5 / lightning.FPS)


def test_crouching_legs_foreshorten_straight_down_to_the_planted_boots():
    scene = lightning.Scene(lightning.beats(WORDS))
    for t in (0.1, scene.S + 0.05, scene.S + 0.16):  # at rest, squashed by the jolt, stretched on the rebound
        pose, root = scene.pose(t)
        mats = scene.rig.matrices(root, pose)
        for side in "rl":
            hip, knee = mats[f"leg_{side}"].mapXY(0, 0), mats[f"shin_{side}"].mapXY(0, 0)
            ankle = mats[f"foot_{side}"].mapXY(0, 0)
            want = lightning._to_screen(ranger.ANKLES[side])
            if t < scene.S + 0.1:
                assert math.hypot(ankle.x() - want[0], ankle.y() - want[1]) < 2  # the boot stays planted
            else:  # the jolt's rebound stretches him off the ground: a hop, straight up
                assert ankle.y() < want[1] - 5 and abs(ankle.x() - want[0]) < 2
            # the knee on the hip-ankle line: no bowing out
            u = (knee.y() - hip.y()) / (ankle.y() - hip.y())
            assert abs(knee.x() - (hip.x() + (ankle.x() - hip.x()) * u)) < 1


def test_the_orbit_slides_the_set_round_him_and_leaves_him_put():
    def where(depth):
        c = skia.Surface(4, 4).getCanvas()
        fx.Camera(1.0, (0, 0), pan=(50.0, 0.0)).apply(c, depth)
        return c.getTotalMatrix().mapXY(0, 0).x()
    assert where(1.0) == 0 and where(0.1) == pytest.approx(-45) and where(1.6) == pytest.approx(30)


def test_the_strike_lights_the_frame_but_never_whites_it_out():
    surface = skia.Surface(8, 8)
    c = surface.getCanvas()
    c.clear(skia.ColorBLACK)
    fx.flash(c, 8, 8, 5.0)
    assert surface.makeImageSnapshot().toarray()[..., :3].max() < 0.5 * 255


def test_a_reused_blurred_layer_draws_the_same_pixels_and_leaves_no_ghost():
    from app.motion.cartoon import short

    cam = short.Camera(2.0, (short.O[0] + 300, short.O[1]), 1.0, short.SHARP["close"])
    red = skia.Paint()
    red.setColor(skia.ColorRED)

    def snap(draw):
        surface = skia.Surface(short.W, short.H)
        c = surface.getCanvas()
        c.clear(skia.ColorWHITE)
        cam.layer(c, 0.1, draw)  # far from the focus: drawn small, scaled back up
        return surface.makeImageSnapshot().toarray()

    cx = short.O[0] + (cam.center[0] - short.O[0]) * 0.1  # the plane point the camera maps to the centre
    cy = short.O[1] + (cam.center[1] - short.O[1]) * 0.1

    def circle(c):
        c.drawCircle(cx, cy, 60, red)

    first = snap(circle)
    empty = snap(lambda c: None)  # a layer in between: the surface is reused
    assert (first != empty).any()  # the circle did land
    assert (snap(circle) == first).all()  # same pixels as a fresh surface gave
    assert empty[..., :3].min() == 255  # nothing left over from the red circle


def test_a_static_set_layer_is_drawn_once_into_a_reused_picture():
    from app.motion.cartoon import sets

    sets._PICTURES.clear()
    surface = skia.Surface(sets.W, sets.H)
    c = surface.getCanvas()

    c.clear(skia.ColorTRANSPARENT)
    sets.far_ridge(c, 0.0, {})
    first = surface.makeImageSnapshot().toarray()
    assert first[..., 3].max() > 0  # it really drew something
    assert len(sets._PICTURES) == 1

    c.clear(skia.ColorTRANSPARENT)
    sets.far_ridge(c, 12.5, {})  # a later frame: this layer ignores the clock
    assert len(sets._PICTURES) == 1  # the same Picture replayed, not built again
    assert (surface.makeImageSnapshot().toarray() == first).all()

    plain = skia.Surface(sets.W, sets.H)  # the layer's own drawing, with no cache in the way
    pc = plain.getCanvas()
    pc.clear(skia.ColorTRANSPARENT)
    sets.far_ridge.__wrapped__(pc, y=1040, color=None, seed=7)
    assert (plain.makeImageSnapshot().toarray() == first).all()


def test_an_insert_target_is_worked_out_once_per_shot():
    from types import SimpleNamespace

    from app.motion.cartoon import short

    calls = []
    film = SimpleNamespace(cast={("lake", "roy"): object()}, _targets={},
                           _target=lambda actor, shot: calls.append(1) or (1.0, 2.0))
    shot = SimpleNamespace(scene="lake", subject="roy", focus="foot", start=1.0)
    assert short.Film.target(film, shot) == (1.0, 2.0)
    assert short.Film.target(film, shot) == (1.0, 2.0)
    assert len(calls) == 1


def test_a_story_board_the_review_saw_is_used_as_is():
    from app.motion.cartoon import product

    board = {"lines": []}
    assert product.board_for({"board": board, "scenes": [{"say": "x"}]}) is board


def test_a_film_catalog_script_fails_closed_before_tts_not_a_ranger_at_a_lake():
    """Regression (2026-12-27, job_784ca5f8): the zip script was written against the FILM catalog
    (office/woman_formal/laptop) and silently closest-matched into the cartoon (lake/ranger, props
    dropped) — narration right, pictures wrong. A film-catalog script must now fail in board_for,
    before any TTS/render spend, naming what the cartoon cannot draw."""
    import pytest

    from app.motion.cartoon import product

    script = {"title": "Zip", "cast": {"vesna": {"model": "mpfb:woman_formal", "look": "office worker"}},
              "scenes": [{"kind": "hook", "say": "She zipped the folder.", "place": "office",
                          "shots": [{"cut_on": "she", "subject": "vesna", "action": "type",
                                     "expression": "neutral", "props": ["laptop"]}]},
                         {"kind": "beat", "say": "It shrank.", "place": "office",
                          "shots": [{"cut_on": "it", "subject": "vesna", "action": "idle",
                                     "expression": "shock"}]},
                         {"kind": "beat", "say": "Again.", "place": "room",
                          "shots": [{"cut_on": "again", "subject": "vesna", "action": "idle",
                                     "expression": "shock"}]},
                         {"kind": "outro", "say": "Never one byte.", "place": "room",
                          "shots": [{"cut_on": "never", "subject": "vesna", "action": "idle",
                                     "expression": "neutral"}]}]}
    with pytest.raises(ValueError, match="cannot draw"):
        product.board_for(script)

    # The field/value is named (not a generic message) — office, the cast kind, the action, the prop:
    try:
        product.board_for(script)
    except ValueError as exc:
        msg = str(exc)
        assert "office" in msg and "woman_formal" in msg and "type" in msg and "laptop" in msg, msg
    else:
        raise AssertionError("board_for accepted a film-catalog script")

    # A carried board is validated too: unknown focus/size would KeyError mid-render after TTS.
    carried = {"cast": {"roy": {"model": "mpfb:ranger"}},
               "lines": [{"place": "lake", "phrases": [{"shots": [
                   {"place": "lake", "subject": "roy", "focus": "toenail", "size": "huge",
                    "camera": "zoom", "acts": {"roy": ["swing", "neutral"]}, "props": ["stick"],
                    "gags": ["explosion"]}]}]}]}
    with pytest.raises(ValueError, match="cannot draw"):
        product.board_for({"board": carried, "scenes": [{"say": "x"}]})

    bad = {"board": {"lines": [{"place": "office", "phrases": []}]}, "scenes": [{"say": "x"}]}
    with pytest.raises(ValueError, match="cannot draw"):
        product.board_for(bad)


def test_a_story_without_a_board_is_bridged_from_its_own_shots():
    from app.motion.cartoon import product

    script = {"title": "Struck", "cast": {"roy": {"model": "mpfb:ranger", "look": "a ranger"}},
              "scenes": [{"kind": "hook", "say": "His hair was on fire.", "place": "lake",
                          "shots": [{"cut_on": "his", "subject": "roy", "action": "slap_fire",
                                     "expression": "pain", "size": "medium", "strike": "fire",
                                     "shows": "he slaps the flames"}]},
                         {"kind": "beat", "say": "Then it hit him again.", "place": "tower",
                          "shots": [{"cut_on": "then", "subject": "roy", "action": "fall",
                                     "expression": "shock"}]},
                         {"kind": "beat", "say": "He got up.", "place": "tower",
                          "shots": [{"cut_on": "he", "subject": "roy", "action": "hop", "expression": "pain"}]},
                         {"kind": "outro", "say": "Untouched.", "place": "tower",
                          "shots": [{"cut_on": "untouched", "subject": "roy", "action": "sip",
                                     "expression": "deadpan"}]}]}
    board = product.board_for(script)
    assert [line["say"] for line in board["lines"]] == [s["say"] for s in script["scenes"]]
    first = board["lines"][0]["phrases"][0]["shots"][0]
    assert first["acts"]["roy"] == ["slap_fire", "pain"]
    assert "impact_frame" in first["gags"] and "smoke" in first["gags"]
    assert board["lines"][1]["phrases"][0]["shots"][0]["gags"] == ["stars"]


def test_the_cartoon_speaks_english_only(tmp_path):
    from app.motion.cartoon import product

    with pytest.raises(ValueError):
        product.render_script({"scenes": [{"say": "x"}]}, "hi", "funny", tmp_path)


def test_a_story_goes_to_the_cartoon(monkeypatch, tmp_path):
    from app.motion import pipeline
    from app.motion.cartoon import product

    monkeypatch.setattr(product, "render_script", lambda *a, **k: {"video": "sentinel"})
    assert pipeline.render_script({"template": "story3d", "scenes": [{"say": "a"}]}, "en", "funny",
                                  tmp_path) == {"video": "sentinel"}
