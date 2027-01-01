"""The motion spike's pure logic: AI reply cleaning and the voice/caption timeline (no AI, no TTS, no browser)."""
from app.motion import audio, pipeline, script


def test_ready_requires_skia_because_the_cartoon_needs_it(monkeypatch):
    """Regression (2026-12-26): every production motion job failed on the runners — the story template draws
    with skia (app/motion/cartoon), but ready() never checked for it, so runners without skia claimed the
    capability and died at the first frame."""
    import importlib.util
    import shutil
    from pathlib import Path

    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object() if name == "skia" else None)
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/node")
    monkeypatch.setattr(pipeline, "REMOTION", Path(pipeline.__file__).parent / "remotion")
    assert pipeline.ready() is False  # the other stack members are missing in this test env
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    assert pipeline.ready() is False  # node_modules absent here; the spec gate itself is proven below
    src = Path(pipeline.__file__).read_text(encoding="utf-8")
    body = src.split("def ready()")[1].split("def _cache")[0]
    assert '"skia"' in body  # the gate names every module the render path imports


def test_runner_setup_installs_what_ready_requires():
    """The runner's install list and pipeline.ready()'s stack must name the same packages."""
    from pathlib import Path

    root = Path(pipeline.__file__).resolve().parent.parent.parent
    setup = (root / "app/motion/runner_setup.sh").read_text(encoding="utf-8")
    assert "skia-python" in setup and "kokoro-onnx" in setup and "requirements-local-stt.txt" in setup


def test_ranking_reply_is_cleaned_and_sorted():
    reply = {"title": "Tall", "unit": "height", "hook": "Guess the top.", "outro": "Your pick?",
             "items": [{"name": "B", "value": "828", "shown": "828 m", "say": "b"},
                       {"name": "A", "value": 443, "shown": "443 m", "say": "a"},
                       {"name": "bad", "value": "n/a", "say": "x"},
                       {"name": "C", "value": 508, "say": "c"}]}
    out = script.clean("ranking", reply)
    assert [it["name"] for it in out["items"]] == ["A", "C", "B"]
    assert out["items"][1]["shown"] == "508"
    assert script.lines(out) == ["Guess the top.", "a", "c", "b", "Your pick?"]
    assert script.clean("ranking", {**reply, "items": reply["items"][:2]}) is None


def test_facts_stat_without_number_becomes_fact():
    scenes = [{"kind": "hook", "say": "h"}, {"kind": "stat", "say": "s", "number": "lots"},
              {"kind": "stat", "say": "t", "number": "85", "suffix": "°"}, {"kind": "outro", "say": "o"}]
    out = script.clean("facts", {"title": "T", "scenes": scenes})
    assert [s["kind"] for s in out["scenes"]] == ["hook", "fact", "stat", "outro"]
    assert out["scenes"][2]["number"] == 85.0 and out["scenes"][2]["suffix"] == "°"
    spaced = script.clean("facts", {"title": "T", "scenes": [*scenes[:2], {**scenes[2], "suffix": " mo"}, scenes[3]]})
    assert spaced["scenes"][2]["suffix"] == " mo"  # the space before a word unit survives cleaning


def test_committed_sample_scripts_survive_cleaning():
    import json
    from pathlib import Path
    for path in (Path(script.__file__).parent / "samples").glob("*.json"):
        raw = json.loads(path.read_text(encoding="utf-8"))
        out = script.clean(raw["template"], raw)
        assert out is not None, path.name
        assert len(script.lines(out)) == len(script.lines(raw)), path.name


def test_new_templates_validate_their_scene_data():
    race = {"title": "T", "unit": "u", "hook": "h", "outro": "o",
            "series": [{"name": "A"}, {"name": "B"}, {"name": "C"}, {"emoji": "x"}],
            "frames": [{"label": "1950", "values": [1, 2, 3]}, {"label": "2000", "values": [3, "n/a"]},
                       {"label": "2020", "values": ["4", 5, 6, 9]}],
            "beats": [{"say": "b1"}, {"say": ""}]}
    out = script.clean("barrace", race)
    assert [s["name"] for s in out["series"]] == ["A", "B", "C"]
    assert [f["label"] for f in out["frames"]] == ["1950", "2020"] and out["frames"][1]["values"] == [4.0, 5.0, 6.0]
    assert script.lines(out) == ["h", "b1", "o"] and out["schema"] == script.SCHEMA
    places = [{"name": "A", "lat": 10, "lon": 20, "say": "a"}, {"name": "B", "lat": 95, "lon": 0, "say": "b"},
              {"name": "C", "lat": "-5", "lon": "170", "say": "c"}]
    globe = script.clean("globe", {"title": "T", "hook": "h", "outro": "o", "places": places})
    assert [p["name"] for p in globe["places"]] == ["A", "C"]                    # latitude 95 is dropped
    assert script.clean("globe", {"title": "T", "hook": "h", "outro": "o", "places": places[:1]}) is None
    sizes = script.clean("sizes", {"title": "T", "hook": "h", "outro": "o", "items": [
        {"name": "Whale", "value": 30, "say": "w"}, {"name": "Cat", "value": 0.5, "say": "c"}, {"name": "Car", "value": 4.5, "say": "r"}]})
    assert [i["name"] for i in sizes["items"]] == ["Cat", "Car", "Whale"]
    assert script.clean("timeline", {"title": "T", "hook": "h", "outro": "o", "events": [{"year": "1", "say": "a"}]}) is None
    assert script.clean("nope", {"title": "T"}) is None


def test_barrace_junk_frames_blank_emoji_and_ranking_measure_do_not_persist():
    """#328: invisible barrace values (junk/negative/blank label) must drop the whole frame — a frame's
    values align by index to series, so dropping one value would shift every later bar; a provider 0 stays
    0.0. A blank series emoji drops the key, not the row (the row's values sit in every frame by index)."""
    race = {"title": "T", "unit": "u", "hook": "h", "outro": "o",
            "series": [{"name": "A", "emoji": "🙂"}, {"name": "B", "emoji": "   "}, {"name": "C", "emoji": "#"}],
            "frames": [{"label": "1950", "values": [0, 2, 3]},
                       {"label": "1960", "values": ["n/a", 2, 3]},
                       {"label": "1970", "values": [-5, 2, 3]},
                       {"label": "   ", "values": [1, 2, 3]},
                       {"label": "1980", "values": [None, 2, 3]},
                       {"label": "1990", "values": ["4", "5x", 6, "junk-extra"]},
                       {"label": "2000", "values": [7, 8, 9]}],
            "beats": [{"say": "b1"}]}
    out = script.clean("barrace", race)
    assert [f["label"] for f in out["frames"]] == ["1950", "1990", "2000"]
    assert [f["values"] for f in out["frames"]] == [[0.0, 2.0, 3.0], [4.0, 5.0, 6.0], [7.0, 8.0, 9.0]]
    assert [s["name"] for s in out["series"]] == ["A", "B", "C"]
    assert out["series"][0]["emoji"] == "🙂" and "emoji" not in out["series"][1] and "emoji" not in out["series"][2]
    thin = {**race, "frames": race["frames"][:2]}  # the junk frame drops, leaving <2 frames
    assert script.clean("barrace", thin) is None
    items = [{"name": n, "value": v, "say": n} for n, v in (("A", 1), ("B", 2), ("C", 3))]
    base = {"title": "T", "unit": "u", "hook": "h", "outro": "o", "items": items}
    assert "measure" not in script.clean("ranking", {**base, "measure": "   "})
    long = script.clean("ranking", {**base, "measure": "x" * 5000})
    assert len(long["measure"]) == 24 and set(long["measure"]) == {"x"}  # bounded like unit/model; still non-"volume"
    assert script.clean("ranking", {**base, "measure": "  volume  "})["measure"] == "volume"
    assert script.clean("ranking", {**base, "measure": "linear"})["measure"] == "linear"
    assert script.clean("ranking", {**base, "measure": "bogus"})["measure"] == "bogus"  # truthy non-volume -> linear
    assert "measure" not in script.clean("ranking", {**base, "measure": 123})
    assert "measure" not in script.clean("ranking", base)


def test_overlap_gate_catches_band_safe_area_and_collisions():
    from app.motion import quality
    band = quality.LAYOUT["band"]
    cap = {"id": "caption", "text": "AWAY.", "x": 300, "y": band["y0"] + 10, "w": 400, "h": 180}
    value = {"id": "value", "text": "$310B", "x": 300, "y": 400, "w": 400, "h": 150}
    assert quality.text_problems([cap, value]) == []
    assert any("caption band" in p for p in quality.text_problems([cap, {**value, "y": band["y0"] - 40}]))
    assert any("platform-safe" in p for p in quality.text_problems([{**value, "x": 700}]))      # into the button rail
    assert any("platform-safe" in p for p in quality.text_problems([{**value, "y": 1500}]))     # into the bottom 20%
    assert any("overlaps" in p for p in quality.text_problems([value, {**value, "id": "name", "x": 350}]))
    assert any("leaves the caption band" in p for p in quality.text_problems([{**cap, "y": band["y1"] - 20}]))
    report = quality.overlap_report({"0": [value], "1": [value, {**value, "id": "name"}], "2": [value, {**value, "id": "name"}]}, 30)
    assert len(report) == 1 and report[0]["t"] == round(1 / 30, 2)


def test_flash_gate_flags_strobes_not_cuts():
    from app.motion import quality
    assert quality.flashes([50] * 10 + [200] * 3 + [50] * 10, 30) == [round(10 / 30, 2)]   # out and back: a flash
    assert quality.flashes([50] * 10 + [200] * 20, 30) == []                               # a cut to a bright shot
    assert quality.flashes([50, 70, 90, 110, 130, 150], 30) == []                          # a fade
    assert quality.first_frame_ok({"YAVG": 60, "YMIN": 5, "YMAX": 230})
    assert not quality.first_frame_ok({"YAVG": 3, "YMIN": 0, "YMAX": 20})


def test_timeline_and_words_cover_each_line():
    spans = pipeline.timeline([2.0, 3.0])
    assert spans[0][0] == 0 and spans[1][0] == spans[0][2]
    assert spans[1][2] > spans[1][1] + 3.0
    words = audio.estimate(["one", "two", "three"], 1.0, 3.0)
    assert [w.text for w in words] == ["one", "two", "three"]
    assert words[0].start == 1.0 and abs(words[-1].end - 4.0) < 1e-9
    assert all(a.end == b.start for a, b in zip(words, words[1:]))
