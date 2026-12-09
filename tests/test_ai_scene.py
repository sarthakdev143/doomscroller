import numpy as np

from app.motion import ai_scene, lightning_mix

from tests.test_lightning_mix import WORDS


def test_chain_links_cover_the_scene_and_continue_each_strike_take():
    t = lightning_mix.plan(WORDS)
    used = round(t["lightning"] * ai_scene.FPS)
    tasks = ai_scene.chain(t, "C:/x/cast_f51.png", str(used))
    strikes = [x for x in tasks if x["name"].startswith("strike")]
    fires = [x for x in tasks if x["name"].startswith("fire")]
    assert all((x["frames"] - 1) % 4 == 0 for x in tasks)
    assert strikes[0]["image"] == "cast_f51.png"
    assert {f["image"] for f in fires} == {f"strike_s{s}_last.png" for s in ai_scene.SEEDS}  # each take continued
    assert all(f["avoid"] == ai_scene.NO_HAT for f in fires)
    total = round(t["end"] * ai_scene.FPS)  # each link's first frame repeats the one before
    assert used + (strikes[0]["frames"] - 1) + (fires[0]["frames"] - 1) >= total
    assert used + strikes[0]["frames"] - 1 >= round(t["hair"] * ai_scene.FPS)  # the fire starts on "hair"


def test_the_push_in_stays_inside_the_frame_and_only_moves_in():
    zooms = []
    for i in range(0, 175):
        z, left, top = ai_scene.camera(i / ai_scene.FPS)
        assert 0 <= left <= 1 - 1 / z + 1e-9 and 0 <= top <= 1 - 1 / z + 1e-9
        zooms.append(z)
    assert zooms == sorted(zooms) and zooms[0] == 1.0 and 1.1 <= zooms[-1] <= 1.15  # in, but the face clears the caption
    z, _, top = ai_scene.camera(6.0)
    assert (0.45 - top) * z < 0.44 and (0.08 - top) * z >= 0  # his chin above the caption line, the flames in frame


def test_colour_match_lands_the_join_then_fades_out():
    rng = np.random.default_rng(1)
    before = rng.integers(60, 120, (8, 8, 3), dtype=np.uint8)
    frames = np.stack([rng.integers(100, 200, (8, 8, 3), dtype=np.uint8)] * 30)
    got = ai_scene.match_colour(frames, before)
    assert abs(got[0].mean() - before.mean()) < 2  # no step at the join
    assert np.array_equal(got[-1], frames[-1])  # a second later, the clip's own colour
    assert ai_scene.diffs(np.stack([before, before])) == [0.0]
