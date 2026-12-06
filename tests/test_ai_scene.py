from app.motion import ai_scene, lightning_mix

from tests.test_lightning_mix import WORDS


def test_each_shot_is_wan_length_and_long_enough_for_its_words():
    t = lightning_mix.plan(WORDS)
    tasks = ai_scene.first_shots(t, "C:/x/key1.png", "100,200,900,1600") + ai_scene.close_shot(t, "strike_last.png",
                                                                                                "0,0,500,900")
    videos = [v for v in tasks if v["kind"] == "video"]
    assert [v["name"] for v in videos] == ["cast_s11", "strike_s11", "strike_s23", "fire_s11"]
    assert "hat" not in ai_scene.SHOTS["fire"].split("no hat")[0]  # the close-up never describes the hat back on
    need = {"cast": t["lightning"], "strike": t["cut2"] - t["lightning"], "fire": t["end"] - t["cut2"]}
    for v in videos:
        assert (v["frames"] - 1) % 4 == 0
        assert v["frames"] >= round(need[v["name"].split("_")[0]] * ai_scene.FPS) + 2
    assert tasks[0]["src"] == "key1.png" and tasks[0]["crop"] == [100, 200, 900, 1600]
