"""The cinematic "story" template: shot-list validation, cut planning, the image providers' balancing and checks, and
the reference breakdown's cut detection (docs/saas/motion-ai.md)."""
import importlib.util
from pathlib import Path

import numpy as np
from PIL import Image

from app import balance
from app.motion import cinema, images, review, script

STORY = {"title": "Blue whale", "characters": [{"id": "Diver!", "look": "a small diver in a yellow suit"}],
         "scenes": [{"kind": "hook", "say": f"line {i}", "shots": [{"prompt": f"[diver] shot {i}.{j}", "camera": cam}
                                                                     for j, cam in enumerate(("push_in", "zoomies"))]}
                    for i in range(5)]}


def test_story_is_cleaned_and_reviewable():
    out = script.clean("story", STORY)
    assert out["characters"] == [{"id": "diver", "look": "a small diver in a yellow suit"}]
    assert [s["camera"] for s in out["scenes"][0]["shots"]] == ["push_in", "push_in"]  # unknown move -> push_in
    assert script.lines(out) == [f"line {i}" for i in range(5)]
    assert script.clean("story", {**STORY, "scenes": STORY["scenes"][:3]}) is None
    assert script.clean("story", {**STORY, "scenes": [{**s, "shots": []} for s in STORY["scenes"]]}) is None
    beats = review.beats(out)
    edited = [{**b, "say": "new words"} if b["id"] == "scenes.1" else b for b in beats]
    again, moved = review.rebuild(out, edited)
    assert again["scenes"][1]["say"] == "new words" and again["scenes"][1]["shots"] == out["scenes"][1]["shots"]
    assert again["characters"] == out["characters"] and moved["scenes.1"] == "scenes.1"
    assert set(review.LIMITS) == set(script.TEMPLATES)


def test_prompt_and_seed_follow_the_character():
    out = script.clean("story", STORY)
    shot = out["scenes"][0]["shots"][0]
    text = cinema.prompt_for(shot, out["characters"])
    assert "a small diver in a yellow suit shot 0.0" in text and cinema.STYLE in text
    bare = cinema.prompt_for({"prompt": "close-up of Diver's eye, then the diver waves"}, out["characters"])
    assert "close-up of a small diver in a yellow suit's eye, then the a small diver in a waves" in bare
    assert cinema.seed_for(shot, out["characters"], "t") == cinema.seed_for(out["scenes"][3]["shots"][1],
                                                                            out["characters"], "other")


def test_cuts_cover_the_voice_every_one_to_two_seconds():
    out = script.clean("story", STORY)
    spans = [(0.0, 0.25, 4.1), (4.1, 4.2, 5.0), (5.0, 5.1, 7.6), (7.6, 7.7, 9.0), (9.0, 9.1, 14.0)]
    cuts, drawn = cinema.plan_cuts(out, spans, word_starts=[1.5, 2.9, 6.2, 10.4])
    assert cuts[0]["start"] == 0 and cuts[-1]["end"] == 14.0
    assert all(a["end"] == b["start"] for a, b in zip(cuts, cuts[1:]))
    assert all(0.4 <= c["end"] - c["start"] <= 2.2 for c in cuts), [c["end"] - c["start"] for c in cuts]
    assert 1.5 in [c["start"] for c in cuts] or 2.9 in [c["start"] for c in cuts]  # snapped to a word
    long = [c for c in cuts if c["scene"] == 4]
    assert len(long) == 4 and [c["punch"] for c in long] == [False, False, True, True]
    assert long[2]["still"] == long[1]["still"] and all(c["still"] < len(drawn) for c in cuts)
    assert [c["whip"] for c in cuts if c["start"] in (4.1, 5.0)] == [True, True]
    on_beat, _ = cinema.plan_cuts(out, spans, word_starts=[1.5], beat_times=[1.4, 3.3])
    assert [c["start"] for c in on_beat][:3] == [0.0, 1.4, 2.733]  # the beat wins; 3.3 is too far from 2.73
    cues = cinema.cues(cuts, reveal=4.1)
    assert sum(c.sound == "whoosh" for c in cues) == 4 and sum(c.sound == "impact" for c in cues) == 4  # 3 punch-ins + the reveal


def _picture(w, h):
    """A checkerboard over a gradient: detail a real still has."""
    y, x = np.mgrid[0:h, 0:w]
    g = ((x // 90 + y // 90) % 2) * 150 + y * 100 // h
    return Image.fromarray(np.stack([g, g // 2, 255 - g], -1).astype(np.uint8))


def test_usable_rejects_blank_blocked_and_flat_stills():
    assert images.usable(Image.new("RGB", (1080, 1920), (120, 130, 140))) == "blank"
    dark = np.zeros((1920, 1080, 3), np.uint8)
    dark[:200] = 255
    assert images.usable(Image.fromarray(dark)) == "blocked"
    assert images.usable(_picture(1080, 1920)) is None
    square = _picture(1024, 1024)
    import io
    buf = io.BytesIO()
    square.save(buf, "PNG")
    assert images.to_frame(buf.getvalue()).size == (1080, 1920)


def test_generate_waits_out_a_named_wait_then_fails_over(tmp_path, monkeypatch):
    balance.reset()
    import io
    buf = io.BytesIO()
    _picture(768, 1344).save(buf, "JPEG")
    calls = []

    def busy_then_ok(prompt, seed, key):
        calls.append("a")
        if calls.count("a") < 3:
            raise images.Refused(503, "Retry after 10s", 10.0)
        return buf.getvalue()

    def refused(prompt, seed, key):
        calls.append("b")
        raise images.Refused(401, "bad key")

    monkeypatch.setattr(images, "PROVIDERS", {"a": ("A_API_KEY", busy_then_ok, True), "b": ("B_API_KEY", refused, True)})
    slept = []
    monkeypatch.setattr(images.time, "sleep", slept.append)
    assert images.generate("p", 1, tmp_path / "x.jpg", ["b", "a"]) == "a"
    assert calls == ["b", "a", "a", "a"] and slept == [11.0, 11.0]
    assert Image.open(tmp_path / "x.jpg").size == (1080, 1920)
    assert images.available()[-1] == "b"  # the refusing provider rests; "a" is tried first next time
    balance.reset()


def test_reference_cuts_merge_flashes():
    spec = importlib.util.spec_from_file_location("motion_reference", Path("scripts/motion_reference.py"))
    ref = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ref)
    scores = [(0.0, 0.0), (1.0, 0.9), (1.1, 0.8), (2.5, 0.1), (3.0, 0.5)]
    assert ref.cuts_from(scores) == [1.0, 3.0]
    y, x = np.mgrid[0:ref.H, 0:ref.W]
    pan = [100 + 90 * np.sin(2 * np.pi * (x + i) / ref.W) for i in range(30)]  # a camera pan: changing, but steady
    other = [100 + 90 * np.sin(2 * np.pi * (y + 2 * i) / ref.H) for i in range(30)]
    assert ref.cuts_from(ref.cut_scores(np.array(pan + other, np.float32), 30.0)) == [1.0]
