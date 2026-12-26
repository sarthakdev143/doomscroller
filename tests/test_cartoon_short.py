import json
from pathlib import Path

import pytest

skia = pytest.importorskip("skia")

from app.motion import story  # noqa: E402
from app.motion.cartoon import gags, sets, short  # noqa: E402

BOARD = Path(__file__).resolve().parents[1] / "app" / "motion" / "cartoon" / "samples" / "lightning_storyboard.json"


def _film():
    board = json.loads(BOARD.read_text(encoding="utf-8"))
    plan = short._voice(board, Path("unused"), estimate=True)
    words = [{"text": w.text, "start": w.start, "end": w.end} for ws in plan["line_words"] for w in ws]
    return short.Film(board, short.timeline(board, plan["spans"], plan["line_words"], plan["duration"]), words,
                      plan["duration"]), plan


def test_the_planner_checks_a_plan_against_the_2d_catalog_and_keeps_its_timing_fields():
    # Explicit catalogs clean exact-only (2026-12-27): props are the catalog's own names and places
    # its own sets; the film default below keeps its reported closest-match behaviour.
    reply = {"title": "T", "cast": [{"id": "roy", "kind": "ranger"}, {"id": "bear", "kind": "Bear"}],
             "scenes": [{"kind": "hook", "say": f"Line {i} where lightning hit him.", "place": "lake",
                         "year": 1977 if i else "soon",
                         "shots": [{"cut_on": "Line", "subject": "roy", "action": "slap_fire", "camera": "dolly",
                                    "size": "close", "expression": "pain", "props": ["rod"], "place": "cab",
                                    "strike": "hit" if i else "nope"}]} for i in range(4)]}
    got = story.clean(reply, short.CATALOG)
    shot = got["scenes"][1]["shots"][0]
    assert got["cast"]["bear"]["model"] == "bear" and got["scenes"][1]["place"] == "lake"
    assert shot["props"] == ["rod"] and shot["camera"] == "dolly" and shot["place"] == "cab"
    assert shot["strike"] == "hit" and got["scenes"][1]["year"] == 1977
    assert "strike" not in got["scenes"][0]["shots"][0] and "year" not in got["scenes"][0]  # not a word / a year
    assert got["plan_report"] == []
    assert story.clean(reply)["scenes"][1]["place"] in story.film3d.PLACES  # the 3D route keeps its own catalog


def test_a_line_splits_into_the_phrases_a_storyboard_draws():
    assert story.phrases("His boss saw lightning far away, and said, I'll see you later.") == [
        "His boss saw lightning far away,", "and said, I'll see you later."]  # "and said," is too short alone
    assert story.phrases("Even his wife got struck, hanging laundry. He was right beside her. Untouched.") == [
        "Even his wife got struck, hanging laundry.", "He was right beside her.", "Untouched."]
    assert story.phrases("So, with his hair still burning... he hit the bear with a stick.") == [
        "So, with his hair still burning...", "he hit the bear with a stick."]


def test_a_storyboard_reply_is_cleaned_to_the_catalog_one_entry_per_phrase():
    script = {"title": "T", "cast": {"roy": {"model": "mpfb:ranger"}},
              "scenes": [{"say": "He hit it. Twice.", "place": "lake", "kind": "hook"}]}
    reply = {"phrases": [
        {"phrase": "He hit it.", "sees": "Roy swings", "shots": [
            {"cut_on": "He", "place": "lake", "subject": "roy", "focus": "toenail", "size": "ecu", "camera": "crash_zoom",
             "acts": {"roy": ["swing", "angry"], "nobody": ["idle", "calm"]}, "props": ["club"],
             "gags": ["speed lines", "explosion"], "strike": "hit", "count": 2},
            {"cut_on": "it", "place": "lake", "subject": "ghost"}]},
        {"phrase": "Twice.", "shots": [{"cut_on": "Twice", "place": "lake", "subject": "roy", "acts": {}}]}]}
    # Fail-closed (2026-12-27): synonym/difflib rescues ("club"->stick, "zoom"->crash_zoom, "angry"->neutral)
    # and dropped shots now return None instead of silently changing the beat; only exact catalog
    # names pass, and an off-cast shot alone also fails the board (reported, never drawn silently).
    got = story.clean_board(reply, script, short.CATALOG)
    assert got is None

    exact = {"phrases": [
        {"phrase": "He hit it.", "sees": "Roy swings", "shots": [
            {"cut_on": "He", "place": "lake", "subject": "roy", "focus": "foot", "size": "ecu", "camera": "crash_zoom",
             "acts": {"roy": ["swing", "neutral"]}, "props": ["stick"],
             "gags": ["speed_lines"], "strike": "hit", "count": 2}]},
        {"phrase": "Twice.", "shots": [{"cut_on": "Twice", "place": "lake", "subject": "roy", "focus": "body",
                                          "size": "medium", "camera": "push_in", "acts": {"roy": ["idle", "neutral"]},
                                          "props": [], "gags": []}]}]}
    got = story.clean_board(exact, script, short.CATALOG)
    first = got["lines"][0]["phrases"][0]["shots"]
    assert len(first) == 1
    assert first[0]["acts"] == {"roy": ["swing", "neutral"]} and first[0]["props"] == ["stick"]
    assert first[0]["gags"] == ["speed_lines"] and first[0]["strike"] == "hit" and first[0]["count"] == 2
    assert got["lines"][0]["phrases"][1]["shots"][0]["acts"] == {"roy": ["idle", "neutral"]}
    assert got["plan_report"] == []
    assert story.clean_board({"phrases": [reply["phrases"][0]]}, script, short.CATALOG) is None  # a phrase undrawn


def test_the_committed_lightning_script_and_storyboard_clean_through_the_cartoon_catalog():
    from app.motion.cartoon import product

    script = json.loads((Path(__file__).resolve().parents[1] / "app" / "motion" / "cartoon" / "samples" /
                         "lightning_short.json").read_text(encoding="utf-8"))
    board = json.loads(BOARD.read_text(encoding="utf-8"))
    bridged = product.board_for(script)
    assert [ln["say"] for ln in bridged["lines"]] == [sc["say"] for sc in script["scenes"]]
    reply = {"phrases": [ph for ln in board["lines"] for ph in ln["phrases"]]}
    cleaned = story.clean_board(reply, script, short.CATALOG)
    assert cleaned is not None and cleaned["plan_report"] == []


def test_every_phrase_of_the_storyboard_gets_its_shots_on_its_words():
    film, plan = _film()
    board = film.board
    for beat, line in zip(film.beats, board["lines"]):  # a cut too soon after the last is dropped, never added
        assert 0 < len(beat.shots) <= sum(len(p["shots"]) for p in line["phrases"])
    for beat, words in zip(film.beats, plan["line_words"]):
        starts = [w.start for w in words]
        for sh in beat.shots[1:]:
            assert any(abs(sh.start - s) < 1e-6 for s in starts)  # every cut lands on a spoken word
    assert 36 <= plan["duration"] <= 44  # the tight timeline: about 40 s at 3.2 words a second


def test_lightning_lands_where_the_storyboard_says_and_a_runner_is_spared_for_the_tower():
    film, _ = _film()
    by_place = {}
    for sh in film.shots:
        for when, target in film._strikes(sh):
            by_place.setdefault(sh.place, []).append(target.who if target else "set")
    assert by_place["tower"] == ["set", "roy"]  # the bolt chases him out, then takes his toenail
    assert by_place["backyard"] == ["wife"] and by_place["cab"] == ["roy"]
    swing = next(sh for sh in film.shots if sh.acts[sh.subject][0] == "swing" and sh.strike is not None)
    assert not film._strikes(swing)  # the stick's blow is not lightning
    boss = next(sh for sh in film.shots if sh.subject == "chief")
    assert film._far_bolts(boss)  # "saw lightning far away": a bolt on the horizon, nobody hit


def test_bodies_keep_the_head_under_the_captions_and_inserts_frame_their_thing_big():
    film, _ = _film()
    band_bottom = short.H * short.CAPTION_LINE + 80
    for sh in film.shots:
        t = (sh.start + sh.end) / 2
        cam = film.camera(t, sh)
        actor = film.cast[(sh.scene, sh.subject)]
        actor.stand(sets.SETS[sh.place])
        thing = film.target(sh)
        if thing is not None:  # an insert: the thing under the caption line, zoomed in
            x, y = cam(*thing)
            assert y > band_bottom and 0 < x < short.W, (sh.start, sh.focus)
            assert cam.z > 1.5 or sh.size not in ("close", "ecu"), (sh.start, sh.focus)
        elif "truck" not in sh.props and sh.focus != "face":
            x, y = film.head_top(actor, sh)
            assert cam(x, y, actor.depth)[1] >= band_bottom - 40, (sh.start, sh.place, sh.subject)
            if sh.size == "wide":  # a wide only establishes: its subject is at least a third of the frame
                feet = cam(actor.x, actor.y, actor.depth)[1]
                assert feet - cam(x, y, actor.depth)[1] >= 0.35 * short.H - 1, (sh.start, sh.place)
            for w in sh.acts:  # and nobody else's face sits under the caption line
                other = film.cast[(sh.scene, w)]
                if other is not actor:
                    other.stand(sets.SETS[sh.place])
                    ox, oy = film.head_top(other, sh)
                    assert cam(ox, oy, other.depth)[1] >= band_bottom - 40, (sh.start, w)
    assert short.critic(film, [], [], {}, film.words)["repeats"] == []


def test_the_multiplane_camera_moves_far_planes_less_and_blurs_by_distance_from_focus():
    cam = short.Camera(2.0, (short.O[0] + 300, short.O[1]), 1.0, short.SHARP["close"])
    near, far = cam(540, 960, 1.0), cam(540, 960, 0.1)
    assert abs(near[0] - 540) > 5 * abs(far[0] - 540)  # the camera's travel: the far plane barely moves
    assert cam.shrink(1.0) == 1 and cam.shrink(0.1) > cam.shrink(0.8) > 1 and cam.shrink(1.7) > 1


def test_the_toenail_lands_when_its_ping_says_and_slow_motion_slows_only_the_gag():
    land = gags.toenail_lands(1000.0, 1100.0, 1.0)
    surface = skia.Surface(8, 8)
    assert gags.toenail(surface.getCanvas(), 0, 1000.0, land + 0.01, 1.0, 1100.0)[1]
    assert not gags.toenail(surface.getCanvas(), 0, 1000.0, land - 0.05, 1.0, 1100.0)[1]
    film, _ = _film()
    shot = next(sh for sh in film.shots if "slowmo" in sh.gags and sh.strike is not None)
    assert film.slow(shot.strike + 0.2, shot) == shot.strike + 0.2  # the bolt itself at full speed
    assert film.slow(shot.strike + 1.3, shot) == pytest.approx(shot.strike + 0.3 + short.SLOW)  # then slow
