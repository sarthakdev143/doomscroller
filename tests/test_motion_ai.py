"""The cinematic "story" template: script validation, pictures and cut planning, puppets, the image providers'
balancing and checks, the motion-lab dispatch limits, and the reference cut detector (docs/saas/motion-ai.md)."""
import importlib.util
import io
import time
from pathlib import Path

import numpy as np
from PIL import Image

from app import balance
from app.motion import cinema, images, puppet, review, script

STORY = {"title": "Blue whale",
         "characters": [{"id": "Mia!", "look": "a small diver in a yellow suit"}, {"id": "whale", "look": "a blue whale"}],
         "places": [{"id": "reef", "prompt": "a sunlit coral reef, open sand below"}],
         "scenes": [{"kind": "hook" if i == 0 else "beat", "say": f"line {i}", "place": "reef" if i else "nowhere",
                     "who": "mia" if i % 2 else "ghost", "action": "walk" if i == 1 else "dance", "camera": "zoomies",
                     "insert": f"Mia's hand {i}" if i < 4 else ""} for i in range(5)]}


def _load(name):
    spec = importlib.util.spec_from_file_location(name, Path(f"scripts/{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_story_is_cleaned_and_reviewable():
    out = script.clean("story", STORY)
    assert [c["id"] for c in out["characters"]] == ["mia", "whale"]
    s0, s1 = out["scenes"][0], out["scenes"][1]
    assert (s0["place"], s0["who"], s0["action"], s0["camera"]) == ("reef", "", "idle", "push_in")  # unknowns fixed
    assert (s1["who"], s1["action"]) == ("mia", "walk")
    assert sum(bool(s["insert"]) for s in out["scenes"]) == 3  # at most three inserts
    assert script.lines(out) == [f"line {i}" for i in range(5)]
    assert script.clean("story", {**STORY, "scenes": STORY["scenes"][:3]}) is None
    assert script.clean("story", {**STORY, "places": []}) is None
    hindi = script.clean("story", {**STORY, "characters": [{"id": "आर्यन", "look": "a young man"}],
                                   "scenes": [{**s, "who": "आर्यन"} for s in STORY["scenes"]]})
    assert hindi["characters"][0]["id"] == "hero1" and {s["who"] for s in hindi["scenes"]} == {"hero1"}
    edited = [{**b, "say": "new words"} if b["id"] == "scenes.1" else b for b in review.beats(out)]
    again, moved = review.rebuild(out, edited)
    assert again["scenes"][1]["say"] == "new words" and again["places"] == out["places"] and moved["scenes.1"] == "scenes.1"
    assert set(review.LIMITS) == set(script.TEMPLATES)


def test_pictures_are_few_and_inserts_take_the_character_as_reference():
    out = script.clean("story", STORY)
    jobs = cinema.pictures(out)
    assert [j["key"] for j in jobs] == ["char_mia.png", "place_reef.jpg", "ins_00.jpg", "ins_01.jpg", "ins_02.jpg"]
    assert jobs[0]["size"] == images.SHEET and jobs[1]["size"] == images.FRAME  # the whale is in no scene: not drawn
    assert jobs[2]["ref"] == ["char_mia.png", "place_reef.jpg"] and "Setting: a sunlit coral reef" in jobs[2]["prompt"] and "a small diver in a yellow suit's hand 0" in jobs[2]["prompt"]
    assert "Empty scene" in jobs[1]["prompt"] and "fully clothed" in jobs[1]["prompt"]
    text, who = cinema.with_looks("Mia waves at mia", out["characters"])
    assert who == "mia" and text == "a small diver in a yellow suit waves at a small diver in a"


def test_cuts_cover_the_voice_about_every_second():
    out = script.clean("story", STORY)
    spans = [(0.0, 0.25, 4.1), (4.1, 4.2, 5.0), (5.0, 5.1, 7.6), (7.6, 7.7, 9.0), (9.0, 9.1, 14.0)]
    cuts = cinema.plan_cuts(out, spans, word_starts=[1.5, 2.9, 6.2, 10.4])
    assert cuts[0]["start"] == 0 and cuts[-1]["end"] == 14.0
    assert all(a["end"] == b["start"] for a, b in zip(cuts, cuts[1:]))
    assert all(0.4 <= c["end"] - c["start"] <= 1.6 for c in cuts), [c["end"] - c["start"] for c in cuts]
    assert 5.2 > len(cuts) / 14.0 * 5 > 3.5  # ~1.1 s a cut
    assert [c["whip"] for c in cuts if c["start"] in (4.1, 5.0, 7.6, 9.0)] == [True] * 4
    assert cuts[1]["frame"] == "insert" and any(c["punch"] for c in cuts)
    on_beat = cinema.plan_cuts(out, spans, word_starts=[1.05], beat_times=[1.2])
    assert 1.2 in [c["start"] for c in on_beat]  # the beat wins over a nearer word
    cues = cinema.cues(cuts, out, spans, reveal=4.1)
    walk = [c for c in cues if c.sound == "tick"]
    assert len(walk) == 3 and all(4.1 < c.at < 5.0 for c in walk)  # footsteps on scene 1's strides
    assert sum(c.sound == "riser" for c in cues) == 1


def _sheet(tmp_path, cells_with_figure=(0, 1, 2, 3)):
    img = np.full((512, 512, 3), 200, np.uint8)
    for k in cells_with_figure:
        y, x = (k // 2) * 256, (k % 2) * 256
        img[y + 60:y + 200, x + 100:x + 150] = (30, 60 + 40 * k, 160)  # a figure inside its cell
    path = tmp_path / "sheet.png"
    Image.fromarray(img[..., ::-1]).save(path)
    return path


def test_action_sheet_cuts_into_puppets_and_missing_cells_borrow(tmp_path):
    cells = puppet.cut_cells(_sheet(tmp_path, (0, 2)))
    assert cells[1] is None and cells[3] is None
    assert cells[0].shape[2] == 4 and 130 <= cells[0].shape[0] <= 150 and cells[0][..., 3].max() == 255
    full = puppet.usable_cells(cells)
    assert full[puppet.MOVE] is cells[puppet.REST] and full[puppet.REACT] is cells[puppet.GESTURE]
    try:
        puppet.usable_cells([None] * 4)
        raise AssertionError("an empty sheet must be refused")
    except ValueError:
        pass


def test_puppet_walks_and_composites_near_the_camera(tmp_path):
    a, b = puppet.pose("walk", 0.1, 2.0), puppet.pose("walk", 0.4, 2.0)
    assert a.cell != b.cell and a.x != b.x  # the stride alternates and the figure travels
    assert puppet.pose("fall", 1.9, 2.0).angle != 0 and not puppet.pose("swim", 0.5, 2.0).shadow
    cell = puppet.usable_cells(puppet.cut_cells(_sheet(tmp_path)))[0]
    plate = np.full((puppet.H, puppet.W, 3), 120, np.uint8)
    frame, depth, (bx, by, hy) = puppet.composite(plate, np.zeros((puppet.H, puppet.W), np.float32), cell, a)
    assert depth.max() >= 0.89 and hy < by < a.y and (frame != plate).any()
    job = {"ref": ["sheet.png", "plate.jpg"]}
    import cv2
    cv2.imwrite(str(tmp_path / "plate.jpg"), plate)
    ref = cinema.reference(job, tmp_path)
    assert ref and cv2.imdecode(np.frombuffer(ref, np.uint8), cv2.IMREAD_COLOR).shape == (puppet.H, puppet.W, 3)
    assert cinema.reference({"ref": ["missing.png", "plate.jpg"]}, tmp_path) is None


def _picture(w, h):
    """A checkerboard over a gradient: detail a real picture has."""
    y, x = np.mgrid[0:h, 0:w]
    g = ((x // 90 + y // 90) % 2) * 150 + y * 100 // h
    return Image.fromarray(np.stack([g, g // 2, 255 - g], -1).astype(np.uint8))


def test_usable_rejects_blank_blocked_and_flat_pictures():
    assert images.usable(Image.new("RGB", (1080, 1920), (120, 130, 140))) == "blank"
    dark = np.zeros((1920, 1080, 3), np.uint8)
    dark[:200] = 255
    assert images.usable(Image.fromarray(dark)) == "blocked"
    assert images.usable(_picture(1080, 1920)) is None
    buf = io.BytesIO()
    _picture(1024, 1024).save(buf, "PNG")
    assert images.to_frame(buf.getvalue()).size == (1080, 1920)


def test_generate_fails_over_and_rests_the_refusing_provider(tmp_path, monkeypatch):
    balance.reset()
    buf = io.BytesIO()
    _picture(720, 1280).save(buf, "JPEG")
    calls = []

    def ok(prompt, seed, key, size, ref):
        calls.append(("a", size, ref))
        return buf.getvalue()

    def refused(prompt, seed, key, size, ref):
        calls.append(("b", size, ref))
        raise images.Refused(401, "bad key")

    monkeypatch.setattr(images, "PROVIDERS", {"a": ("A_API_KEY", ok), "b": ("B_API_KEY", refused)})
    monkeypatch.setenv("A_API_KEY", "ka")
    monkeypatch.setenv("B_API_KEY", "kb")
    assert images.generate("p", 1, tmp_path / "x.jpg", ["b", "a"], ref=b"R") == "a"
    assert calls == [("b", images.FRAME, b"R"), ("a", images.FRAME, b"R")]
    assert Image.open(tmp_path / "x.jpg").size == (1080, 1920)
    assert images.available() == ["a", "b"]  # the refusing provider rests and goes last
    images.generate("p", 1, tmp_path / "s.png", ["a"], size=images.SHEET)
    assert Image.open(tmp_path / "s.png").size == (720, 1280)  # a sheet is kept as drawn
    balance.reset()


def test_no_keyless_provider():
    assert all(len(v) == 2 for v in images.PROVIDERS.values())
    assert "pollinations" not in images.available() or images._keys("pollinations")


def test_motion_lab_limits():
    lab = _load("motion_lab")
    now = time.time()
    idle = {r: 0 for r in lab.REPOS}
    assert lab.blocked([], idle, now) == ""
    assert "active" in lab.blocked([], {**idle, lab.REPOS[0]: 1, lab.REPOS[1]: 1}, now)
    assert "apart" in lab.blocked([[now - 60, "probe"]], idle, now)
    assert "last hour" in lab.blocked([[now - 300 * k - 200, "probe"] for k in range(6)], idle, now)
    day = [[now - 200, "story"], [now - 400, "story"], [now - 600, "story"], [now - 800, "rerender"]]
    assert "today" in lab.blocked(day, idle, now, "story") and lab.blocked(day, idle, now, "rerender") == ""
    flow = Path("render/gha/motion-lab.yml").read_text(encoding="utf-8")
    assert "concurrency: {group: motion-lab, cancel-in-progress: false}" in flow and "push:" not in flow
    assert "yt-dlp" not in flow and "tor" not in flow.lower().split()


def test_reference_cuts_merge_flashes():
    ref = _load("motion_reference")
    scores = [(0.0, 0.0), (1.0, 0.9), (1.1, 0.8), (2.5, 0.1), (3.0, 0.5)]
    assert ref.cuts_from(scores) == [1.0, 3.0]
    y, x = np.mgrid[0:ref.H, 0:ref.W]
    pan = [100 + 90 * np.sin(2 * np.pi * (x + i) / ref.W) for i in range(30)]  # a camera pan: changing, but steady
    other = [100 + 90 * np.sin(2 * np.pi * (y + 2 * i) / ref.H) for i in range(30)]
    assert ref.cuts_from(ref.cut_scores(np.array(pan + other, np.float32), 30.0)) == [1.0]


def test_review_drops_a_rejected_insert_for_good(tmp_path, monkeypatch):
    from app.clipper import ai

    _picture(720, 1280).save(tmp_path / "ins_01.jpg")
    _picture(720, 1280).save(tmp_path / "place_reef.jpg")
    jobs = [{"key": "place_reef.jpg", "kind": "place", "wanted": "reef", "prompt": "p", "seed": 1, "size": images.FRAME,
             "ref": None},
            {"key": "ins_01.jpg", "kind": "insert", "wanted": "a chest", "prompt": "p", "seed": 2, "size": images.FRAME,
             "ref": None}]
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"bad": [{"picture": 1, "why": "bare chest"}]})
    bad = cinema.review(jobs, tmp_path, "T")
    assert bad[0]["dropped"] and not (tmp_path / "ins_01.jpg").exists()
    monkeypatch.setattr(images, "available", lambda: ["x"])
    assert cinema.draw(jobs, tmp_path) == ["cached", "dropped"]  # a re-render does not draw it again
