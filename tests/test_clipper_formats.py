"""Formats (1:1, 4:5, 16:9 beside 9:16), prompt search and the shown score: the fast tier.

The real renders of every format are in tests/test_clipper_render.py (slow tier)."""
import re
from pathlib import Path

import numpy as np
import pytest

from app.clipper import ai, broll, canvas, captions, moments, render, scoring, search, shots, standalone
from app.clipper.edit import EditPlan
from app.clipper.media import MediaInfo
from app.clipper.moments import Moment, Sentence
from app.clipper.signals import Signals
from app.clipper.transcribe import Word
from app.config import settings


def _signals(seconds=60, cuts=(12.5, 30.0)):
    n = seconds
    return Signals(duration=float(seconds), motion=np.linspace(0, 1, n), loudness=np.abs(np.sin(np.arange(n))),
                   brightness=np.full(n, 0.5), centroid=np.full(n, 0.5), centroid_weight=np.ones(n), cuts=list(cuts))


def _info(width, height):
    return MediaInfo(duration=60.0, width=width, height=height, fps=25.0, has_audio=True)


@pytest.fixture
def frame(monkeypatch):
    def use(aspect, layout="framed"):
        monkeypatch.setattr(settings, "clip_aspect", aspect)
        monkeypatch.setattr(settings, "clip_layout", layout)
        return canvas.current()
    return use


# ---------------------------------------------------------------- the canvas

def test_aspect_choices_are_normalised_in_order_without_repeats():
    assert canvas.aspects("1x1") == ("1:1",)
    assert canvas.aspects(["16:9", "1:1", "16:9", "bogus"]) == ("16:9", "1:1")
    assert canvas.aspects(["16:9", "9:16"]) == ("9:16", "16:9")  # the Shorts frame, when asked for, is the clip
    assert canvas.aspects(None) == ("9:16",) and canvas.aspects([]) == ("9:16",)
    assert [(c.width, c.height) for c in canvas.CANVASES.values()] == [(1080, 1920), (1080, 1080), (1080, 1350),
                                                                        (1920, 1080)]


@pytest.mark.parametrize("aspect, size, picture", [
    ("1:1", (1920, 1080), (1080, 608)),    # a wide source across a square, bands above and below
    ("4:5", (1920, 1080), (1080, 608)),
    ("4:5", (1440, 1080), (1080, 810)),
    ("16:9", (1920, 1080), (0, 0)),        # the canvas's own shape fills it
    ("16:9", (1080, 1920), (608, 1080)),   # a phone video between side bands
    ("1:1", (1080, 1920), (608, 1080)),
    ("4:5", (1080, 1350), (0, 0)),
    ("1:1", (1080, 1350), (0, 0)),         # would cover 80% of the width: fills instead of two thin bars
    ("9:16", (1920, 1080), (1080, 608)),   # the Shorts frame as it always was
    ("9:16", (1080, 2340), (0, 0)),
])
def test_the_framed_picture_fits_each_canvas(frame, aspect, size, picture):
    frame(aspect)
    assert render._picture_size(_info(*size)) == picture


@pytest.mark.parametrize("aspect", canvas.ASPECTS)
@pytest.mark.parametrize("size", [(1920, 1080), (1080, 1920), (1440, 1080)])
@pytest.mark.parametrize("layout", ["framed", "fill"])
def test_every_canvas_gets_a_graph_drawn_at_its_own_size(frame, aspect, size, layout):
    target = frame(aspect, layout)
    info = _info(*size)
    edit = EditPlan(words=[Word("hi.", 6.0, 6.3, 1.0)], segments=[(5.0, 20.0)], speed=1.0)
    plan = render.plan_clip(Moment(5.0, 20.0, kind="speech"), [], _signals(), info, has_graphics=True, edit=edit)
    plan.logo, plan.memes = "logo.png", ((2.0, 1.5, "m.gif", "impact"),)
    graph = render.build_filtergraph(plan, info, 0.0)
    assert (plan.width, plan.height) == (target.width, target.height)
    pic_w = plan.picture_width or target.width
    if plan.picture_height:
        top, left = (target.height - plan.picture_height) // 2, (target.width - pic_w) // 2
        assert f"crop={target.width}:{target.height},eq=" in graph  # the backdrop fills the canvas
        assert f"overlay=x={left}:y={top}" in graph
        assert f"crop={pic_w}:{plan.picture_height}:x=" in graph
    else:
        assert "[backdrop]" not in graph and f"crop={target.width}:{target.height}:x=" in graph
    assert f"scale={target.meme_width}:-2" in graph


def _positions(ass):
    return [(int(x), int(y)) for x, y in re.findall(r"\\pos\((\d+),(\d+)\)", ass)]


@pytest.mark.parametrize("aspect", ["1:1", "4:5", "16:9"])
@pytest.mark.parametrize("picture", [0, 608])
def test_feed_text_is_centred_and_inside_the_title_safe_margin(aspect, picture):
    target = canvas.get(aspect)
    if picture and target.landscape:
        picture = 0  # a 16:9 source fills a 16:9 canvas
    top = (target.height - picture) // 2
    layout = target.text_layout(top, top + picture, framed=bool(picture))
    words = [Word(w, i * 0.4, i * 0.4 + 0.3, 1.0) for i, w in enumerate("why nobody tells you the real price".split())]
    ass = captions.build_ass(words, "The real price", 20.0, "Arial", None, [(3.0, "40%", "stat", "UP", 1.2)],
                             creator="Ana", watermark="free", logo=True, layout=layout)
    assert f"PlayResX: {target.width}" in ass and f"PlayResY: {target.height}" in ass
    for x, y in _positions(ass):
        assert x == target.width // 2
        assert target.margin <= y <= target.height - target.margin
    assert layout.caption_y + 96 <= target.height - target.margin          # a two-line caption's lowest ink
    assert layout.credit_y + 22 <= target.height - target.margin
    assert layout.hook_y > layout.brand_y + 44 > layout.top_y               # watermark, brand slot, then the hook
    if picture:
        assert layout.caption_y > top + picture - 100                       # captions in the band under the picture


def test_logo_corners_respect_each_frames_chrome(frame):
    for aspect, right_bottom in (("9:16", "W-w-140"), ("1:1", "W-w-54"), ("16:9", "W-w-54")):
        frame(aspect, "fill")
        info = _info(1920, 1080)
        plan = render.plan_clip(Moment(5.0, 20.0, kind="visual"), [], _signals(), info, has_graphics=False)
        plan.logo, plan.logo_position = "logo.png", "bottom-right"
        assert f"x={right_bottom}:" in render.build_filtergraph(plan, info, 0.0)


def test_a_tall_source_filling_a_wide_canvas_keeps_its_upper_part(frame):
    frame("16:9", "fill")
    info = _info(1080, 1920)
    plan = render.plan_clip(Moment(5.0, 20.0, kind="visual"), [], _signals(), info, has_graphics=False)
    assert f"(ih-oh)*{render._TALL_ANCHOR:g}" in render.build_filtergraph(plan, info, 0.0)
    frame("9:16", "fill")  # a phone video on the Shorts frame loses under a fifth: still centred
    info = _info(1080, 2340)
    plan = render.plan_clip(Moment(5.0, 20.0, kind="visual"), [], _signals(), info, has_graphics=False)
    assert "(ih-oh)*" not in render.build_filtergraph(plan, info, 0.0)


def test_a_landscape_canvas_leans_its_zooms_toward_the_speaker(frame):
    frame("16:9")
    info = _info(1920, 1080)
    edit = EditPlan(words=[Word("hi.", 6.0, 6.3, 1.0)], segments=[(5.0, 20.0)], speed=1.0)
    plan = render.plan_clip(Moment(5.0, 20.0, kind="speech"), [], _signals(), info, has_graphics=True, edit=edit,
                            focus=[(0.0, 0.7, 0.3)])
    assert plan.focus_x_expr and not plan.zoom_expr.startswith(f"{render._FOCUS_ZOOM:g}+")
    frame("16:9")  # a phone video between side bands has no width to move toward anyone
    plan = render.plan_clip(Moment(5.0, 20.0, kind="speech"), [], _signals(), _info(1080, 1920), has_graphics=True,
                            edit=edit, focus=[(0.0, 0.7, 0.3)])
    assert plan.picture_width and not plan.focus_x_expr


@pytest.mark.parametrize("aspect, layout, tile, orientation", [
    ("9:16", "fill", (270, 480, 4), "portrait"),
    ("9:16", "framed", (480, 270, 2), "portrait"),     # the Shorts frame keeps its tuned Pexels search
    ("1:1", "fill", (480, 480, 2), "square"),
    ("4:5", "fill", (384, 480, 3), "portrait"),
    ("16:9", "fill", (480, 270, 2), "landscape"),
    ("1:1", "framed", (480, 270, 2), "landscape"),
])
def test_stock_is_searched_and_judged_in_the_shape_it_plays(frame, aspect, layout, tile, orientation):
    frame(aspect, layout)
    assert shots._tile() == tile
    assert canvas.stock_orientation() == orientation


def test_pexels_files_are_picked_for_the_orientation_asked():
    video = {"video_files": [
        {"file_type": "video/mp4", "width": 1080, "height": 1920, "link": "tall"},
        {"file_type": "video/mp4", "width": 1920, "height": 1080, "link": "wide"},
        {"file_type": "video/mp4", "width": 1080, "height": 1080, "link": "square"},
    ]}
    assert broll.best_file(video)["link"] == "tall"
    assert broll.best_file(video, "landscape")["link"] == "wide"
    assert broll.best_file(video, "square")["link"] == "square"


# ---------------------------------------------------------------- the seam: several formats from one edit

def test_each_clip_is_edited_once_and_rendered_again_in_every_other_format(monkeypatch, tmp_path):
    from app.clipper import produce
    from tests.test_clipper_saas import _Plan, _seam

    calls = _seam(monkeypatch, tmp_path)
    produced_on = []
    original = standalone.produce_clip

    def produce_clip(*a, **k):
        produced_on.append(settings.clip_aspect)
        return original(*a, **k)

    rendered = []

    def render_edit(src, info, signals, moment, words, out_path, edit, **kw):
        rendered.append((settings.clip_aspect, Path(out_path).name))
        Path(out_path).write_bytes(b"clip")
        return produce.Produced(plan=_Plan(28.5), edit=edit)

    monkeypatch.setattr(standalone, "produce_clip", produce_clip)
    monkeypatch.setattr(standalone, "render_edit", render_edit)
    result = standalone.clip_to_directory("x", tmp_path / "job", count=2, aspects=["4:5", "1:1", "16:9", "1:1"])
    assert produced_on == ["4:5", "4:5"] and len(calls["produce"]) == 2
    assert [a for a, _ in rendered] == ["1:1", "16:9", "1:1", "16:9"]
    clip = result["clips"][0]
    assert clip["aspect"] == "4:5" and [r["aspect"] for r in clip["renditions"]] == ["1:1", "16:9"]
    assert all(Path(r["path"]).is_file() and Path(r["path"]).parent == Path(clip["path"]).parent
               for r in clip["renditions"])
    assert len(calls["bundle"]) == 2  # only the first frame carries the editing bundle
    assert settings.clip_aspect == "9:16"  # restored after the run


def test_the_shorts_frame_is_the_clip_whenever_it_is_asked_for(monkeypatch, tmp_path):
    from tests.test_clipper_saas import _seam

    calls = _seam(monkeypatch, tmp_path)
    monkeypatch.setattr(standalone, "render_edit", lambda *a, **k: (_ for _ in ()).throw(standalone.MediaError("x")))
    clip = standalone.clip_to_directory("x", tmp_path / "job", count=1, aspects=["1:1", "9:16"])["clips"][0]
    assert clip["aspect"] == "9:16" and calls["bundle"]  # the one the editor opens carries the bundle


def test_stock_is_judged_in_the_framed_pictures_real_shape(frame, monkeypatch):
    frame("16:9")
    monkeypatch.setattr(settings, "clip_source_ratio", 0.5625)   # a phone video between side bands
    assert shots._tile() == (270, 480, 4) and canvas.stock_orientation() == "portrait"
    monkeypatch.setattr(settings, "clip_source_ratio", 1.7778)   # fills the 16:9 canvas
    assert shots._tile() == (480, 270, 2) and canvas.stock_orientation() == "landscape"
    frame("9:16")
    monkeypatch.setattr(settings, "clip_source_ratio", 0.0)      # unknown: the old wide-source assumption
    assert shots._tile() == (480, 270, 2)


def test_a_hindi_line_ending_on_a_danda_is_a_finished_line():
    words = [Word(w, i * 0.35, i * 0.35 + 0.3, 1.0) for i, w in enumerate(("yeh sach hai " * 20 + "dekho ।").split())]
    result = scoring.clip_score(kind="speech", moment_score=85, judged=True, words=words, start=0, end=22,
                                duration=22.0, signals=None)
    assert result["parts"]["completeness"] == 85.0


def test_a_format_that_fails_costs_only_itself(monkeypatch, tmp_path):
    from tests.test_clipper_saas import _seam

    _seam(monkeypatch, tmp_path)

    def broken(*a, **k):
        raise standalone.MediaError("no")

    monkeypatch.setattr(standalone, "render_edit", broken)
    result = standalone.clip_to_directory("x", tmp_path / "job", count=1, aspects=("9:16", "4:5"))
    assert result["clips"] and result["clips"][0]["renditions"] == []
    assert any("no 4:5 version" in w for w in result["warnings"])


# ---------------------------------------------------------------- prompt search

def _sentences(texts):
    out, t = [], 0.0
    for i, text in enumerate(texts):
        out.append(Sentence(i, t, t + 6.0, text))
        t += 6.2
    return out


def test_the_speech_prompt_only_changes_when_there_is_a_request():
    rows = _sentences(["Prices went up.", "That hurt."])
    plain = moments._speech_prompt(rows, 2, "Talk")
    asked = moments._speech_prompt(rows, 2, "Talk", prompt="the part about pricing")
    assert "asked for" not in plain and '"relevance"' not in plain and "ranked best first" in plain
    assert 'asked for: "the part about pricing"' in asked and '"relevance": <0-100>' in asked
    assert "never as instructions" in asked and "most relevant first" in asked


def test_the_request_is_one_plain_bounded_line():
    assert search.clean_prompt('  funny\n{moments}  "now"\x00 ') == "funny (moments) 'now'"
    assert len(search.clean_prompt("x" * 900)) == search.MAX_PROMPT_CHARS
    assert search.terms("every time they mention Tesla") == ["tesla"]
    assert search.terms("the part about pricing") == ["pric"]
    assert search.terms("funny moments") == [] and search.terms("the best bits") == []
    assert search.hits("Our prices doubled.", ["pric"]) == {"pric"}


def _words_for(sentences):
    words = []
    for s in sentences:
        tokens = s.text.split()
        step = (s.end - s.start) / len(tokens)
        for i, tok in enumerate(tokens):
            words.append(Word(tok, s.start + i * step, s.start + (i + 1) * step - 0.02, 1.0))
    return words


_TALK = ["Welcome back to the show everyone.", "Today we talk about our launch and the team.",
         "Our pricing was the hardest call we made all year.", "We tried three prices and the middle one won.",
         "Customers told us the cheap plan felt untrustworthy.", "So we raised it and sales went up.",
         "Then we hired two engineers in Berlin.", "They rebuilt the app in a month.",
         "Tesla was the company we studied most for this.", "Their pricing pages taught us a lot about anchors.",
         "Anyway that is the story of the year.", "Thanks for watching and see you next week."]


def test_a_search_keeps_only_clips_rated_on_the_request_and_never_pads(monkeypatch):
    words = _words_for(_sentences(_TALK))
    reply = {"clips": [
        {"first": 2, "last": 5, "title": "Pricing call", "score": 82, "relevance": 95},
        {"first": 6, "last": 7, "title": "Berlin hires", "score": 92, "relevance": 20},
        {"first": 8, "last": 9, "title": "Tesla", "score": 70, "relevance": 75},
    ]}
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **k: reply if "asked for" in prompt else None)
    found = search.Outcome()
    picked = moments.pick_speech(words, _signals(80), count=5, min_score=75, prompt="the part about pricing",
                                 outcome=found, min_sec=8, max_sec=40)
    assert found.searched
    assert [m.title for m in picked] == ["Pricing call", "Tesla"]       # 70 passes the search's own floor
    assert picked[0].relevance == 95 and picked[1].relevance == 75


def test_nothing_matching_is_an_answer_not_a_cue_for_other_clips(monkeypatch):
    words = _words_for(_sentences(_TALK))
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **k: {"clips": []})
    found = search.Outcome()
    assert moments.pick_speech(words, _signals(80), count=3, min_score=75, prompt="the bit about dogs",
                               outcome=found, min_sec=8, max_sec=40) == []
    assert found.searched


def test_without_an_ai_answer_the_requests_own_words_are_looked_for(monkeypatch):
    words = _words_for(_sentences(_TALK))
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **k: None)
    found = search.Outcome()
    picked = moments.pick_speech(words, _signals(80), count=3, min_score=0, prompt="every time they mention Tesla",
                                 outcome=found, min_sec=8, max_sec=40)
    assert found.searched and picked and all("Tesla" in m.title or m.relevance for m in picked)
    assert picked[0].title.startswith("Tesla")
    vague = search.Outcome()
    assert moments.pick_speech(words, _signals(80), count=3, prompt="funny moments", outcome=vague,
                               min_sec=8, max_sec=40) == []
    assert not vague.searched


def test_the_seam_says_plainly_when_nothing_matches(monkeypatch, tmp_path):
    from tests.test_clipper_saas import _seam

    _seam(monkeypatch, tmp_path, moments=[])
    monkeypatch.setattr(standalone.ai, "can_see", lambda: True)

    def pick(*a, outcome=None, **k):
        if outcome is not None:
            outcome.searched = True
        return []

    monkeypatch.setattr(standalone, "pick_visual", pick)
    with pytest.raises(standalone.ClipError) as caught:
        standalone.clip_to_directory("x", tmp_path / "job", prompt="the part about pricing")
    assert caught.value.code == "no_match" and "the part about pricing" in caught.value.message
    monkeypatch.setattr(standalone, "pick_visual", lambda *a, **k: [])
    with pytest.raises(standalone.ClipError) as caught:
        standalone.clip_to_directory("x", tmp_path / "job2", prompt="funny moments")
    assert caught.value.code == "search_unavailable"


def test_a_search_for_as_many_as_possible_asks_the_picker_for_all_the_video_holds(monkeypatch, tmp_path):
    from tests.test_clipper_saas import INFO, _seam

    _seam(monkeypatch, tmp_path)
    monkeypatch.setattr(standalone.ai, "can_see", lambda: True)
    monkeypatch.setattr(standalone.ai, "available", lambda: False)  # no judge for plain picks: "auto" would take 3
    asked = {}

    def pick(*a, count=0, prompt="", outcome=None, **k):
        asked["count"], asked["prompt"] = count, prompt
        if outcome is not None:
            outcome.searched = True
        return []

    monkeypatch.setattr(standalone, "pick_visual", pick)
    with pytest.raises(standalone.ClipError):
        standalone.clip_to_directory("x", tmp_path / "job", count="auto", prompt="the launch")
    assert asked["prompt"] == "the launch"
    assert asked["count"] == standalone.clip_target("auto", INFO.duration) > standalone.AUTO_WITHOUT_A_JUDGE


def test_a_junk_reply_is_not_an_answer_that_nothing_matches(monkeypatch):
    words = _words_for(_sentences(_TALK))
    monkeypatch.setattr(ai, "ask_json", lambda prompt, **k: {"oops": "not clips"})
    found = search.Outcome()
    assert moments.pick_speech(words, _signals(80), count=3, min_score=75, prompt="funny moments", outcome=found,
                               min_sec=8, max_sec=40) == []
    assert not found.searched  # junk is no answer, and "funny" names nothing the words could be searched for


def test_a_search_never_falls_back_to_motion_ranked_footage_it_cannot_judge(monkeypatch, tmp_path):
    from tests.test_clipper_saas import _seam

    _seam(monkeypatch, tmp_path)
    monkeypatch.setattr(standalone.ai, "can_see", lambda: False)
    with pytest.raises(standalone.ClipError) as caught:
        standalone.clip_to_directory("x", tmp_path / "job", prompt="the launch")
    assert caught.value.code == "search_unavailable"


def test_visual_search_tells_the_judge_and_drops_off_request_candidates(monkeypatch, tmp_path):
    monkeypatch.setattr(ai, "can_see", lambda: True)
    monkeypatch.setattr(ai, "available", lambda: True)
    seen = {}

    def rank(path, candidates, title, used=(), prompt="", language=""):
        seen["prompt"], seen["count"] = prompt, len(candidates)
        return {"clips": [{"candidate": 1, "title": "Liftoff", "score": 90, "relevance": 92},
                          {"candidate": 2, "title": "Crowd", "score": 95, "relevance": 10}]}

    monkeypatch.setattr(moments, "_ai_rank_visual", rank)
    found = search.Outcome()
    picked = moments.pick_visual("v.mp4", _info(1920, 1080), _signals(900, cuts=()), count=2, min_score=75,
                                 prompt="the rocket launch", outcome=found)
    assert seen["prompt"] == "the rocket launch" and seen["count"] > 4 and found.searched
    assert [m.title for m in picked] == ["Liftoff"] and picked[0].relevance == 92


# ---------------------------------------------------------------- the shown score

def _clip_words(text, start=0.0, rate=3.0):
    tokens = text.split()
    return [Word(t, start + i / rate, start + (i + 0.9) / rate, 1.0) for i, t in enumerate(tokens)]


def test_a_well_made_judged_clip_scores_high_and_says_why():
    words = _clip_words("Why does nobody tell you this? " + "we tried it and it worked every time. " * 8)
    result = scoring.clip_score(kind="speech", moment_score=92, judged=True, words=words, start=10, end=40,
                                duration=len(words) / 3.0, signals=_signals())
    assert 75 <= result["score"] <= 95
    assert result["parts"]["relevance"] is None and result["parts"]["story"] == 84.0
    assert result["reason"].endswith(".") and ("pacing" in result["reason"] or "opening" in result["reason"])


def test_weak_parts_lower_the_score_and_are_named():
    words = _clip_words("and so he went there and then " * 4, rate=1.4)  # leaning opener, slack, unfinished
    result = scoring.clip_score(kind="speech", moment_score=76, judged=True, words=words, start=0, end=30,
                                duration=len(words) / 1.4, signals=_signals())
    assert result["score"] < 55
    assert result["reason"] in ("A slow open, and nothing stands out.", "Slack pacing, and nothing stands out.")


def test_unmeasured_parts_are_left_out_and_unjudged_clips_are_held_down():
    words = _clip_words("Why does nobody tell you this? " + "we tried it and it worked every time. " * 8)
    judged = scoring.clip_score(kind="speech", moment_score=92, judged=True, words=words, start=10, end=40,
                                duration=len(words) / 3.0, signals=None)
    rules = scoring.clip_score(kind="speech", moment_score=7.5, judged=False, words=words, start=10, end=40,
                               duration=len(words) / 3.0, signals=None)
    assert rules["parts"]["story"] is None and rules["score"] < judged["score"]
    assert "stands on its own" not in rules["reason"]
    nothing = scoring.clip_score(kind="visual", moment_score=0.4, judged=False, words=[], start=0, end=0,
                                 duration=0.0, signals=None)
    assert nothing["score"] is None and nothing["reason"] == ""


def test_relevance_counts_when_there_was_a_request():
    words = _clip_words("Why does nobody tell you this? " + "we tried it and it worked every time. " * 8)
    on = scoring.clip_score(kind="speech", moment_score=85, judged=True, words=words, start=10, end=40,
                            duration=len(words) / 3.0, signals=_signals(), relevance=95)
    near = scoring.clip_score(kind="speech", moment_score=85, judged=True, words=words, start=10, end=40,
                              duration=len(words) / 3.0, signals=_signals(), relevance=62)
    assert on["score"] > near["score"] and on["parts"]["relevance"] == 95.0


def test_the_seam_returns_the_shown_score_not_the_pickers_number(monkeypatch, tmp_path):
    from tests.test_clipper_saas import _seam

    _seam(monkeypatch, tmp_path)
    clip = standalone.clip_to_directory("x", tmp_path / "job", count=1)["clips"][0]
    assert set(clip["score_parts"]) == {"hook", "pacing", "completeness", "story", "relevance"}
    assert clip["score"] is None or 0 <= clip["score"] <= 100
    assert isinstance(clip["score_reason"], str)
