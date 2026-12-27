from app.clipper import ai
from app.motion import review, story


def _reply(say_prefix):
    return {"title": "t", "cast": [{"id": "ana", "kind": "woman", "look": "x"}],
            "scenes": [{"kind": "hook" if i == 0 else "beat", "say": f"{say_prefix} line {i} with words", "place": "room",
                        "shots": [{"cut_on": say_prefix, "subject": "ana", "action": "walk", "expression": "neutral",
                                   "props": [], "camera": "push_in", "size": "medium"}]} for i in range(5)]}


def test_write_picks_the_best_of_five_drafts_rewrites_it_once_then_fact_checks_it(monkeypatch):
    calls = []

    def ask_json(prompt, **kw):
        calls.append(prompt)
        if "Angle for this draft" in prompt:
            assert "HOOK" in prompt and "IRONY" in prompt and "cut_on" in prompt  # playbook, comment triggers, shots
            return _reply("Weak") if story.ANGLES["story"][2] in prompt else None if story.ANGLES["story"][0] in prompt else _reply("Meh")
        if "candidates" in prompt:
            assert prompt.count("Weak line 0") == 1 and prompt.count("Meh line 0") == 3  # the unusable draft is gone
            return {"scores": [{"hook": 6}, {"hook": 5, "irony": 9}, {"hook": 7}, {"hook": 4}], "best": 1,
                    "weak": "the hook", "rewrite": _reply("Strong")}
        return {"claims": [{"id": "scenes.0", "verdict": "wrong", "confidence": 95, "fix": {"say": "Fixed line 0"}}],
                "post": {"title": "T"}}

    monkeypatch.setattr(ai, "ask_json", ask_json)
    out = story.write("a topic")
    assert len(calls) == 7 and out["review"]["rewritten"] and out["review"]["scores"] == {"hook": 5, "irony": 9}
    assert out["review"]["drafts"] == 4 and out["review"]["best"] == 1
    assert out["scenes"][0]["say"] == "Fixed line 0" and out["scenes"][1]["say"] == "Strong line 1 with words"
    assert out["checks"]["scenes.0"]["corrected"] and out["scenes"][0]["shots"]  # the fix keeps the shot plan


def test_a_strong_story_is_kept_and_an_edit_changes_words_only():
    out = story.clean(_reply("Good"))
    edited = [{**b, "say": "New words"} if b["id"] == "scenes.2" else b for b in review.beats(out)]
    new, moved = review.rebuild(out, edited)
    assert new["scenes"][2]["say"] == "New words" and new["scenes"][2]["shots"] == out["scenes"][2]["shots"]
    assert moved == {b["id"]: b["id"] for b in review.beats(out)} and "id" not in new["scenes"][0]


def test_story_write_uses_the_cartoon_catalog_for_the_story_template(monkeypatch):
    """Regression (2026-12-27): script.write("story") must offer the AI the CARTOON's cast/places/props —
    the renderer it will actually draw with — not the film3d catalog. Offering office/woman_formal/laptop
    guaranteed the bridge silenced them into a ranger at a lake."""
    import pytest

    pytest.importorskip("skia", exc_type=ImportError)
    from app.motion import script as motion_script
    from app.motion.cartoon import short

    seen = []

    def fake_write(topic, seconds, style="story", catalog=None):
        seen.append(catalog)
        return {"template": "story3d"}

    monkeypatch.setattr(story, "write", fake_write)
    out = motion_script.write("story", "zip files", "en", "dramatic", 30)
    assert out["template"] == "story"
    assert seen == [short.CATALOG]
    # Strict clean: an exact cartoon reply passes with an empty plan_report; a film reply
    # (room/walk) is rejected outright, never closest-matched into lake/idle (2026-12-27).
    assert story.clean(_reply("Good"), short.CATALOG) is None
    got = story.clean(_reply("Good"), story.film_catalog())
    assert got["scenes"][0]["place"] == "room"  # the film default keeps its reported substitutions


def _cartoon():
    import pytest

    pytest.importorskip("skia", exc_type=ImportError)
    from app.motion.cartoon import short

    return short


def _cartoon_reply():
    _cartoon()
    return {"title": "t", "cast": [{"id": "roy", "kind": "ranger", "look": "x"},
                                   {"id": "chief", "kind": "ranger_chief", "look": "y"}],
            "scenes": [{"kind": "hook" if i == 0 else "beat", "say": f"Good line {i} with words.",
                        "place": "lake",
                        "shots": [{"cut_on": "Good", "subject": "roy", "action": "walk", "expression": "neutral",
                                   "props": ["stick"], "camera": "push_in", "size": "medium",
                                   "others": [{"who": "chief", "action": "point", "expression": "shock"}]}]}
                       for i in range(5)]}


def _script():
    return {"title": "T", "cast": {"roy": {"model": "mpfb:ranger"}},
            "scenes": [{"say": "He hit it.", "place": "lake", "kind": "hook"}]}


def _shot(**changes):
    shot = {"cut_on": "He", "place": "lake", "subject": "roy", "focus": "body", "size": "medium",
            "camera": "push_in", "acts": {"roy": ["swing", "neutral"]}, "props": [], "gags": []}
    shot.update(changes)
    return shot


def _board(*shots):
    return {"phrases": [{"phrase": "He hit it.", "sees": "Roy swings", "shots": list(shots)}]}


def test_a_board_with_missing_or_empty_direction_fails_closed():
    short = _cartoon()
    script = _script()
    for field in ("place", "focus", "size", "camera"):
        assert story.clean_board(_board(_shot(**{field: ""})), script, short.CATALOG) is None, field
        missing = _shot()
        missing.pop(field)
        assert story.clean_board(_board(missing), script, short.CATALOG) is None, field
    for acts in ({"roy": ["", "neutral"]}, {"roy": ["swing", ""]}, {"roy": ["", ""]}, {}):
        assert story.clean_board(_board(_shot(acts=acts)), script, short.CATALOG) is None, acts
    for acts in ([], "swing", None):
        assert story.clean_board(_board(_shot(acts=acts)), script, short.CATALOG) is None, acts


def test_a_board_with_malformed_props_gags_or_acts_fails_closed():
    short = _cartoon()
    script = _script()
    for field in ("props", "gags"):
        assert story.clean_board(_board(_shot(**{field: "stick"})), script, short.CATALOG) is None, field
        assert story.clean_board(_board(_shot(**{field: None})), script, short.CATALOG) is None, field
        assert story.clean_board(_board(_shot(**{field: [""]})), script, short.CATALOG) is None, field
    lane = _shot(place="", focus="", size="", camera="", acts={"roy": ["", ""]}, props=[""], gags=[""])
    assert story.clean_board(_board(lane), script, short.CATALOG) is None


def test_a_shot_needs_acts_for_its_subject_and_at_most_three_shots():
    short = _cartoon()
    script = _script()
    two = {"title": "T", "cast": {"roy": {"model": "mpfb:ranger"}, "chief": {"model": "mpfb:ranger_chief"}},
           "scenes": [{"say": "He hit it.", "place": "lake", "kind": "hook"}]}
    assert story.clean_board(_board(_shot(acts={"chief": ["walk", "neutral"]})), two, short.CATALOG) is None
    assert story.clean_board(_board(_shot(), _shot(), _shot(), _shot()), script, short.CATALOG) is None
    assert story.clean_board(_board(_shot(), _shot(), _shot()), script, short.CATALOG) is not None


def test_complete_boards_and_strict_replies_still_clean():
    short = _cartoon()
    board = story.clean_board(_board(_shot()), _script(), short.CATALOG)
    assert board is not None and board["plan_report"] == []
    assert board["lines"][0]["phrases"][0]["shots"][0]["place"] == "lake"
    got = story.clean(_cartoon_reply(), short.CATALOG)
    assert got is not None and got["plan_report"] == []
    assert got["scenes"][0]["shots"][0]["others"] == [{"who": "chief", "action": "point", "expression": "shock"}]


def test_strict_clean_rejects_malformed_props_and_unknown_others():
    short = _cartoon()
    assert story.clean(_cartoon_reply(), short.CATALOG) is not None
    for raw in ("stick", None):
        bad_props = _cartoon_reply()
        bad_props["scenes"][0]["shots"][0]["props"] = raw
        assert story.clean(bad_props, short.CATALOG) is None
    bad_item = _cartoon_reply()
    bad_item["scenes"][0]["shots"][0]["props"] = [""]
    assert story.clean(bad_item, short.CATALOG) is None
    ghost = _cartoon_reply()
    ghost["scenes"][0]["shots"][0]["others"] = [{"who": "ghost", "action": "walk", "expression": "neutral"}]
    assert story.clean(ghost, short.CATALOG) is None
    no_act = _cartoon_reply()
    no_act["scenes"][0]["shots"][0]["others"] = [{"who": "chief", "action": "", "expression": "neutral"}]
    assert story.clean(no_act, short.CATALOG) is None
    for raw in ("chief", None):
        bad_others = _cartoon_reply()
        bad_others["scenes"][0]["shots"][0]["others"] = raw
        assert story.clean(bad_others, short.CATALOG) is None


def test_strict_clean_rejects_every_silent_drop():
    """#110: strict clean must fail closed on anything it would drop or truncate silently."""
    short = _cartoon()
    good = _cartoon_reply()
    assert story.clean(good, short.CATALOG) is not None

    dup = _cartoon_reply()
    dup["cast"].append({"id": "roy", "kind": "ranger", "look": "x"})
    assert story.clean(dup, short.CATALOG) is None

    bad_cast = _cartoon_reply()
    bad_cast["cast"].append("junk")
    assert story.clean(bad_cast, short.CATALOG) is None

    bad_kind = _cartoon_reply()
    bad_kind["scenes"][1]["kind"] = "bogus_kind"
    assert story.clean(bad_kind, short.CATALOG) is None

    no_say = _cartoon_reply()
    no_say["scenes"][1]["say"] = ""
    assert story.clean(no_say, short.CATALOG) is None

    bad_scene = _cartoon_reply()
    bad_scene["scenes"][1] = "junk"
    assert story.clean(bad_scene, short.CATALOG) is None

    bad_shot = _cartoon_reply()
    bad_shot["scenes"][1]["shots"].append("junk")
    assert story.clean(bad_shot, short.CATALOG) is None

    many_props = _cartoon_reply()
    many_props["scenes"][0]["shots"][0]["props"] = ["stick", "rod", "mug", "laundry"]
    assert story.clean(many_props, short.CATALOG) is None

    many_shots = _cartoon_reply()
    shot = many_shots["scenes"][0]["shots"][0]
    many_shots["scenes"][0]["shots"] = [shot, shot, shot, shot]
    assert story.clean(many_shots, short.CATALOG) is None

    many_others = _cartoon_reply()
    other = {"who": "chief", "action": "point", "expression": "shock"}
    many_others["scenes"][0]["shots"][0]["others"] = [other, other, other, other]
    assert story.clean(many_others, short.CATALOG) is None

    for field, raw in (("cast", {}), ("scenes", {})):
        bad_list = _cartoon_reply()
        bad_list[field] = raw
        assert story.clean(bad_list, short.CATALOG) is None

    # the film default keeps its reported closest-match behaviour
    film = _reply("Film")
    film["scenes"][0]["shots"][0]["props"] = ["zzzz"]
    film["scenes"][1]["kind"] = "bogus_kind"
    got = story.clean(film)
    assert got is not None and got["scenes"][1]["kind"] == "beat"


def test_board_rejects_bool_count_bogus_later_cut_and_duplicate_props():
    """#115: bool counts, a bogus cut_on on a later shot, and duplicate props/gags are not silently accepted."""
    short = _cartoon()
    script = _script()

    assert story.clean_board(_board(_shot(count=True)), script, short.CATALOG) is None

    bad_cut = story.clean_board(_board(_shot(), _shot(cut_on="bogusword")), script, short.CATALOG)
    assert bad_cut is None
    first_cut = story.clean_board(_board(_shot(cut_on="bogusword")), script, short.CATALOG)
    assert first_cut is not None
    assert first_cut["lines"][0]["phrases"][0]["shots"][0]["cut_on"] == "he"

    dup = story.clean_board(_board(_shot(props=["stick", "stick"], gags=["dust_cloud", "dust_cloud"])), script,
                            short.CATALOG)
    assert dup is not None
    shot = dup["lines"][0]["phrases"][0]["shots"][0]
    assert shot["props"] == ["stick"] and shot["gags"] == ["dust_cloud"]
    assert dup["plan_report"] == []
