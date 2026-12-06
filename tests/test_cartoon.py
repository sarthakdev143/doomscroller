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


def test_the_strike_lights_the_frame_but_never_whites_it_out():
    surface = skia.Surface(8, 8)
    c = surface.getCanvas()
    c.clear(skia.ColorBLACK)
    fx.flash(c, 8, 8, 5.0)
    assert surface.makeImageSnapshot().toarray()[..., :3].max() < 0.5 * 255
