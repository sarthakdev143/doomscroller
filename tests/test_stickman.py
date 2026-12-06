import json
from pathlib import Path

import numpy as np
import pytest

from app.motion import critic
from app.motion.stickman import draw, lightning, runtime

TIMING = json.loads(Path("app/motion/stickman/lightning/timing.json").read_text(encoding="utf-8"))


def test_captions_are_short_semantic_lines_that_never_overlap():
    cues = lightning.captions(TIMING)
    assert all(len(c["text"]) <= lightning.CAPTION_CHARS or " " not in c["text"] for c in cues)
    assert all(a["end"] <= b["start"] + 1e-6 for a, b in zip(cues, cues[1:]))
    said = " ".join(w[0] for ws in TIMING["words"] for w in ws)
    assert " ".join(c["text"] for c in cues) == said  # every spoken word, in order


def test_the_shots_cover_the_film_on_their_words_with_valid_keys_and_regions():
    shots = lightning.plan(TIMING)
    assert shots[0]["start"] == 0 and shots[-1]["end"] == round(TIMING["duration"], 3)
    assert all(a["end"] == b["start"] for a, b in zip(shots, shots[1:]))
    ids = [layer["id"] for s in shots for layer in s["layers"]]
    assert len(ids) == len(set(ids))
    for s in shots:
        length = s["end"] - s["start"]
        assert 1.0 < length < 6.0, s["id"]
        for layer in s["layers"]:
            ts = [k["t"] for k in layer.get("keys", [])]
            assert ts == sorted(set(ts)) and all(0 <= t <= length for t in ts), (s["id"], layer["id"])
            assert layer.get("type") == "text" or layer["id"].endswith("-bg") or "motion" in layer, layer["id"]
        covered = {i for r in s["portrait"]["regions"] for i in r["layer_ids"]}
        assert covered | set(s["portrait"]["background_ids"]) == {layer["id"] for layer in s["layers"]}
        for r in s["portrait"]["regions"]:  # clear of the caption band, above or below it
            box = r["region"]
            assert box["y"] + box["h"] <= lightning.SKY_BOTTOM or box["y"] >= lightning.GROUND_TOP


def test_the_word_a_shot_cuts_on_is_said_in_its_line():
    scene = lightning.Scene((0, 0.1, 3), [["Hello,", 0.2, 0.5], ["forty-two", 0.6, 1.0]])
    assert scene.at("forty-two") == 0.6 and scene.say == "Hello, forty-two"
    with pytest.raises(ValueError, match="not said"):
        scene.at("forty")


def test_runtime_patch_applies_once_and_refuses_a_changed_runtime(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    source = "\n".join(old for old, _ in runtime.PATCHES)
    (scripts / "b-style-portrait.mjs").write_text(source, encoding="utf-8")
    runtime.patch(tmp_path)
    patched = (scripts / "b-style-portrait.mjs").read_text(encoding="utf-8")
    assert "caption_center" in patched and "caption.center" in patched
    with pytest.raises(SystemExit, match="runtime changed"):
        runtime.patch(tmp_path)


def test_every_sprite_has_ink_and_the_truck_window_is_open():
    truck = draw.SPRITES["truck"]()
    assert truck.getpixel((740, 190))[3] == 0  # the driver behind shows through
    assert all(draw.SPRITES[n]().getbbox() for n in ("roy_fish_neutral", "bear_stand", "bolt", "wife_hang_neutral"))


def test_the_video_critic_finds_pops_inside_shots_and_repeated_shots():
    rng = np.random.default_rng(1)
    base = rng.uniform(0, 255, (192, 108)).astype(np.float32)
    other = rng.uniform(0, 255, (192, 108)).astype(np.float32)
    frames = np.stack([base + i * 0.5 for i in range(60)] + [other + i * 0.5 for i in range(60)])
    frames[30] += 60  # one frame jumps inside the first shot
    assert critic.pops(frames, [60], 30) == [1.0, 1.03]  # the jump in and back, not the cut at frame 60
    shots = [{"id": "a", "start": 0, "end": 2}, {"id": "b", "start": 2, "end": 4}, {"id": "c", "start": 0, "end": 1.5}]
    assert critic.same_shots(frames, shots, 30) == ["c repeats a"]
