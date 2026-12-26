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
