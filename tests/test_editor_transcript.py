"""Editing a clip by its transcript: the excerpt's context sentences, the `cut` spec, and re-rendering a recut.

A cut keeps words by their number in the manifest's transcript. It is rebuilt exactly as the pipeline cuts speech
(timeline.edit_segments: boundaries on word edges, on the 30 fps grid), every spec time is on the cut's own timeline,
and what was anchored on deleted words goes with them. Phrase-timed speech (Hindi without word timing) is cut only at
whole sentences, its edges moved into the nearest pause.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from app.clipper import cc0_sfx, editor, reactions, sfx, standalone, timeline
from app.clipper.broll import StockClip
from app.clipper.edit import PUNCH, STAT, Beat, Cutaway, EditPlan, MemeOverlay, Reaction
from app.clipper.media import MediaInfo
from app.clipper.memes import MemeClip
from app.clipper.moments import Moment
from app.clipper.render import ClipPlan
from app.clipper.transcribe import Word
from app.config import settings

INFO = MediaInfo(duration=600.0, width=1280, height=720, fps=25.0, has_audio=True)
GAP = 0.12


def _transcript():
    """12 sentences of five words, 0.4 s each, 0.1 s apart, 0.6 s between sentences: sentence s starts at 80 + 3 s."""
    words, t = [], 80.0
    for s in range(12):
        for k in range(5):
            words.append(Word(f"s{s}w{k}" + ("." if k == 4 else ""), round(t, 3), round(t + 0.4, 3)))
            t += 0.5
        t += 0.5
    return words


def _fake_ffmpeg(calls):
    def run(args, **kw):
        calls.append(list(args))
        Path(args[-1]).write_bytes(b"x")
    return run


def _bundle(monkeypatch, tmp_path, *, timed=True, sting=False, max_clip_seconds=60):
    """A clip cut from sentences 4-8 (92 s to 106.4 s), with the filler word s6w2 removed by its edit."""
    monkeypatch.setattr(editor, "run_ffmpeg", _fake_ffmpeg([]))
    words = _transcript()
    inside = [w for w in words if 92.0 <= w.start < 106.5]
    kept = [i for i, w in enumerate(inside) if w.text != "s6w2"] if timed else list(range(len(inside)))
    segments = timeline.edit_segments(inside, kept, GAP, start=92.0, end=106.5) if timed else [(92.0, 106.5)]
    meme_file = tmp_path / "in" / "lol.mp4"
    stock_file = tmp_path / "in" / "car.mp4"
    for f in (meme_file, stock_file):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"data")
    edit = EditPlan(words=[inside[i] for i in kept] if timed else [], segments=segments, speed=1.0)
    by_text = {w.text: w for w in words}
    edit.beats = [Beat(by_text["s5w1"].start, "", PUNCH), Beat(by_text["s7w3"].start, "40%", STAT)]
    edit.reactions = [Reaction(by_text["s5w4."].end, reactions.LAUGH)]
    edit.meme_overlays = [MemeOverlay(by_text["s5w4."].end, 1.5, MemeClip("giphy-abc", str(meme_file), "lol", "Giphy"),
                                      mood=reactions.LAUGH, sound=sfx.IMPACT)]
    edit.cutaways = [Cutaway(by_text["s7w0"].start, 2.0, "red car",
                             StockClip("pexels-9", str(stock_file), 12.0, "Ana", "https://p/9", 1.5, "Pexels"),
                             subject="car")]
    edit.payoff_at = by_text["s8w0"].start
    if sting:
        edit.tail_room = 1.2
    sting_file = tmp_path / "in" / "boom.wav"
    sting_file.write_bytes(b"RIFF")
    clip = tmp_path / "out" / "clip_01_92_106.mp4"
    clip.parent.mkdir(parents=True)
    clip.write_bytes(b"clip")
    cut_seconds = timeline.total_duration(segments)
    rendered = ClipPlan(segments=list(segments), duration=round(cut_seconds + 0.45 + (1.2 if sting else 0.0), 3),
                        has_audio=True, crop_width=1280, crop_x_expr="0", use_blur_fill=False, zoom_expr="1",
                        has_graphics=True, edit_segments=tuple(segments), moment_start=92.0, moment_end=106.5,
                        speed=1.0, tail=1.2 if sting else 0.0)
    signals = type("S", (), {"seconds": 600, "cuts": [],
                             **{n: np.arange(600, dtype=float) for n in ("motion", "loudness", "brightness",
                                                                         "centroid", "centroid_weight")}})()
    monkeypatch.setattr(settings, "clip_edit_gap_sec", GAP)
    path = editor.write_bundle(
        clip, src_path=str(tmp_path / "src.mp4"), info=INFO, signals=signals,
        moment=Moment(92.0, 106.5, title="T", hook="The hook", kind="speech", sound="boom" if sting else ""),
        edit=edit, plan=rendered, words=words, language="en", timed=timed, burned_in=False, captions=True,
        track=None, sting=str(sting_file) if sting else None, brand="", watermark="", logo="",
        options={"captions": True, "max_clip_seconds": max_clip_seconds}, title="T", description="D",
        hashtags=["#shorts"], score=80.0)
    (path.parent / json.loads(path.read_text(encoding="utf-8"))["excerpt"]).write_bytes(b"x")
    return path, json.loads(path.read_text(encoding="utf-8"))


def _stub_render(monkeypatch, record):
    from app.clipper import render as render_mod

    def fake(source, info, signals, moment, words, out_path, **kw):
        record.append({"moment": moment, "words": words, "aspect": settings.clip_aspect, **kw})
        Path(out_path).write_bytes(b"new")
        cut = tuple(kw["edit"].segments) if kw.get("edit") else ((moment.start, moment.end),)
        return ClipPlan(segments=list(cut), duration=sum(e - s for s, e in cut), has_audio=True, crop_width=1,
                        crop_x_expr="0", use_blur_fill=False, zoom_expr="1", has_graphics=True, edit_segments=cut)

    monkeypatch.setattr(render_mod, "render_moment", fake)
    monkeypatch.setattr(editor, "probe", lambda p: INFO)
    monkeypatch.setattr(standalone, "make_thumbnail", lambda path, d: None)
    monkeypatch.setattr(cc0_sfx, "ensure_pack", lambda folder=None: Path("cc0"))


def _index(doc, text):
    return next(n for n, w in enumerate(doc["words"]) if w["text"] == text)


def _sentence(doc, s):
    return [_index(doc, f"s{s}w0"), _index(doc, f"s{s}w4.")]


def _rerender(path, spec, tmp_path, monkeypatch, **kw):
    record = []
    _stub_render(monkeypatch, record)
    editor.rerender_clip(path, spec, tmp_path / "v2.mp4", **kw)
    return record[0]


# ---------------------------------------------------------------- the bundle

def test_the_excerpt_keeps_whole_sentences_either_side_of_the_cut(monkeypatch, tmp_path):
    path, doc = _bundle(monkeypatch, tmp_path)
    texts = [w["text"] for w in doc["words"]]
    # Two whole sentences before (2 and 3, from 86 s) and after (9 and 10, to 112.4 s), plus the 2 s pad.
    assert doc["excerpt_offset_s"] == 84
    for s in (2, 3, 9, 10):
        assert f"s{s}w0" in texts and f"s{s}w4." in texts
    assert "s12w0" not in texts
    # Sentences are listed by word number, and the cut's pause setting is kept for the page and the engine.
    first, last = _sentence(doc, 4)
    assert [first, last] in doc["sentences"]
    assert doc["edit_gap_s"] == GAP
    # A light copy for the editor's preview, kept with the clip's assets (so it is deleted with them).
    assert doc["preview"].endswith("_assets/preview.mp4") and (path.parent / doc["preview"]).is_file()


def test_context_never_reaches_past_its_cap():
    words = [Word("Start.", 0.0, 0.4), Word("Far", 30.0, 30.4), Word("away.", 30.5, 30.9),
             Word("Near", 39.0, 39.4), Word("one.", 39.5, 39.9), Word("Cut", 41.0, 41.4), Word("here.", 41.5, 41.9)]
    lo, hi = editor.context_bounds(words, 41.0, 41.9)
    assert lo == 30.0 and hi == 41.9  # two sentences before, the third (0 s) is past both the count and the cap
    lo, _ = editor.context_bounds(words[1:], 41.0, 41.9)
    assert lo == 30.0
    lo, _ = editor.context_bounds([Word("Way", 10.0, 10.4), Word("back.", 10.5, 10.9), *words[5:]], 41.0, 41.9)
    assert lo == 41.0, "a sentence more than 15 s from the cut is not kept"


# ---------------------------------------------------------------- the spec

@pytest.mark.parametrize("cut, message", [
    ({"keep": []}, "must list the words"),
    ({"keep": [[5, 3]]}, "ends before it starts"),
    ({"keep": [[3, 8], [6, 10]]}, "in order without overlaps"),
    ({"keep": [[3, 9999]]}, "is not a word of this clip"),
    ({"keep": [[True, 4]]}, "is not a word of this clip"),
    ({"keep": [3, 4]}, "first word, last word"),
    ({"keep": [[3, 8]], "drop": []}, "unknown field"),
])
def test_a_bad_cut_is_refused(monkeypatch, tmp_path, cut, message):
    _, doc = _bundle(monkeypatch, tmp_path)
    with pytest.raises(editor.SpecError, match=message):
        editor.validate_spec({"cut": cut}, doc, [])


def test_touching_ranges_merge_and_a_visual_clip_has_no_transcript_to_cut(monkeypatch, tmp_path):
    _, doc = _bundle(monkeypatch, tmp_path)
    a, b = _sentence(doc, 4)
    assert editor.validate_spec({"cut": {"keep": [[a, a + 2], [a + 3, b]]}}, doc, [])["cut"] == {"keep": [[a, b]]}
    with pytest.raises(editor.SpecError, match="no transcript"):
        editor.validate_spec({"cut": {"keep": [[a, b]]}}, {**doc, "edit": None}, [])


def test_phrase_timed_speech_is_cut_only_at_whole_sentences(monkeypatch, tmp_path):
    _, doc = _bundle(monkeypatch, tmp_path, timed=False)
    a, b = _sentence(doc, 4)
    with pytest.raises(editor.SpecError, match="whole sentences"):
        editor.validate_spec({"cut": {"keep": [[a, b - 1]]}}, doc, [])
    assert editor.validate_spec({"cut": {"keep": [[a, b]]}}, doc, [])["cut"] == {"keep": [[a, b]]}


def test_a_fix_names_its_word_by_caption_or_by_transcript_number(monkeypatch, tmp_path):
    _, doc = _bundle(monkeypatch, tmp_path)
    w = _index(doc, "s3w1")
    out = editor.validate_spec({"captions": {"edits": [{"i": 0, "text": "Zebra"}, {"w": w, "text": "Yak"}]}}, doc, [])
    assert out["captions"] == {"edits": {0: "Zebra"}, "word_edits": {w: "Yak"}}
    with pytest.raises(editor.SpecError, match="not a word"):
        editor.validate_spec({"captions": {"edits": [{"w": 10 ** 6, "text": "x"}]}}, doc, [])
    with pytest.raises(editor.SpecError, match="not a caption word"):
        editor.validate_spec({"captions": {"edits": [{"i": 0, "w": w, "text": "x"}]}}, doc, [])


# ---------------------------------------------------------------- re-rendering a recut

def _on_grid(t):
    return abs(t * 30 - round(t * 30)) < 1e-6


def test_deleting_words_cuts_at_word_edges_on_the_frame_grid(monkeypatch, tmp_path):
    path, doc = _bundle(monkeypatch, tmp_path)
    a, b = _sentence(doc, 4)
    _, e = _sentence(doc, 8)
    gone = [_index(doc, "s5w2"), _index(doc, "s5w3")]
    keep = [[a, gone[0] - 1], [gone[1] + 1, e]]
    call = _rerender(path, {"cut": {"keep": keep}}, tmp_path, monkeypatch)
    edit = call["edit"]
    words = [w for w in editor._words(doc["words"])]
    kept = [i for x, y in keep for i in range(x, y + 1)]
    # Exactly the pipeline's cut of those words, and every boundary on the 30 fps grid.
    assert edit.segments == timeline.edit_segments(words, kept, GAP, start=0.0, end=editor._excerpt_seconds(doc, words))
    assert all(_on_grid(t) for seg in edit.segments for t in seg)
    for n in gone:  # the deleted words are not played, not even their edges
        mid = (words[n].start + words[n].end) / 2
        assert not any(s <= mid <= t for s, t in edit.segments)
        assert words[n].text not in [w.text for w in edit.words]
    # The filler the first edit dropped comes back because the cut keeps it now.
    assert "s6w2" in [w.text for w in edit.words]
    assert call["moment"].start == edit.segments[0][0] and call["moment"].end == edit.segments[-1][1]


def test_extending_takes_in_the_sentence_before_and_after(monkeypatch, tmp_path):
    path, doc = _bundle(monkeypatch, tmp_path)
    a, _ = _sentence(doc, 3)
    _, e = _sentence(doc, 9)
    call = _rerender(path, {"cut": {"keep": [[a, e]]}}, tmp_path, monkeypatch)
    edit = call["edit"]
    offset = doc["excerpt_offset_s"]
    assert edit.segments[0][0] == pytest.approx(89.0 - offset - 0.06, abs=1 / 30)
    assert edit.segments[-1][1] == pytest.approx(109.4 - offset + 0.1, abs=1 / 30)
    assert [w.text for w in edit.words][:2] == ["s3w0", "s3w1"] and edit.words[-1].text == "s9w4."
    # The clip ends on another line now, so the ending sting goes.
    assert call["moment"].sound == ""


def test_overlays_on_deleted_words_go_with_them(monkeypatch, tmp_path):
    path, doc = _bundle(monkeypatch, tmp_path)
    a, _ = _sentence(doc, 4)
    s5a, s5b = _sentence(doc, 5)
    s7a, _ = _sentence(doc, 7)
    _, e = _sentence(doc, 8)
    # Without sentence 5 (its punch, reaction and meme) and the first half of sentence 7 (the cutaway's anchor).
    call = _rerender(path, {"cut": {"keep": [[a, s5a - 1], [s5b + 1, s7a - 1], [s7a + 2, e]]}}, tmp_path, monkeypatch)
    edit = call["edit"]
    assert [b.style for b in edit.beats] == [STAT]
    assert edit.reactions == [] and edit.meme_overlays == [] and edit.cutaways == []
    # The payoff (sentence 8) is still played, so it still holds the speaker.
    assert edit.payoff_at == pytest.approx(104.0 - doc["excerpt_offset_s"])


def test_spec_times_are_on_the_cuts_own_timeline(monkeypatch, tmp_path):
    path, doc = _bundle(monkeypatch, tmp_path)
    a, _ = _sentence(doc, 2)  # two sentences earlier: everything after moves 6 s later on the timeline
    _, e = _sentence(doc, 8)
    spec = {"cut": {"keep": [[a, e]]}, "memes": [{"id": "giphy-abc", "start_s": 1.0, "duration_s": 1.5}],
            "trim": {"start_s": 0.5, "end_s": 30.0}}
    edit = _rerender(path, spec, tmp_path, monkeypatch)["edit"]
    offset = doc["excerpt_offset_s"]
    # 1 s into the new cut is inside sentence 2, which the first clip never had.
    assert edit.meme_overlays[0].at == pytest.approx(86.0 - offset - 0.06 + 1.0, abs=0.05)
    assert edit.segments[0][0] == pytest.approx(86.0 - offset - 0.06 + 0.5, abs=1 / 30)


def test_a_cut_too_long_or_too_short_is_refused_in_output_seconds(monkeypatch, tmp_path):
    path, doc = _bundle(monkeypatch, tmp_path, max_clip_seconds=20)
    a, _ = _sentence(doc, 2)
    _, e = _sentence(doc, 10)
    _stub_render(monkeypatch, [])
    with pytest.raises(standalone.ClipError, match="at most 20") as err:
        editor.rerender_clip(path, {"cut": {"keep": [[a, e]]}}, tmp_path / "v2.mp4")
    assert err.value.code == "invalid_spec"
    s, t = _sentence(doc, 4)
    with pytest.raises(standalone.ClipError, match="at least 3 seconds"):
        editor.rerender_clip(path, {"cut": {"keep": [[s, s + 1]]}}, tmp_path / "v2.mp4")


def test_the_sting_stays_while_the_clip_ends_on_its_first_ending(monkeypatch, tmp_path):
    path, doc = _bundle(monkeypatch, tmp_path, sting=True)
    a, _ = _sentence(doc, 4)
    s5a, s5b = _sentence(doc, 5)
    _, e = _sentence(doc, 8)
    call = _rerender(path, {"cut": {"keep": [[a, s5a - 1], [s5b + 1, e]]}}, tmp_path, monkeypatch)
    assert call["moment"].sound == "boom" and call["edit"].tail_room == pytest.approx(1.2)
    call = _rerender(path, {"cut": {"keep": [[a, e - 5]]}}, tmp_path, monkeypatch)
    assert call["moment"].sound == "" and call["edit"].tail_room == 0.0


def test_fixes_stay_on_their_words_through_a_recut(monkeypatch, tmp_path):
    path, doc = _bundle(monkeypatch, tmp_path)
    a, _ = _sentence(doc, 3)
    _, e = _sentence(doc, 8)
    first_caption = doc["captions"][0]  # s4w0, caption number 0
    extended = _index(doc, "s3w2")
    spec = {"cut": {"keep": [[a, e]]},
            "captions": {"edits": [{"i": first_caption["i"], "text": "Zebra"}, {"w": extended, "text": "Yak"}]}}
    edit = _rerender(path, spec, tmp_path, monkeypatch)["edit"]
    texts = [w.text for w in edit.words]
    assert texts[2] == "Yak" and texts[5] == "Zebra"
    # Without a cut, a caption-number fix works as it always has.
    edit = _rerender(path, {"captions": {"edits": [{"i": 1, "text": "Zebra"}]}}, tmp_path, monkeypatch)["edit"]
    assert edit.words[1].text == "Zebra"


def test_no_cut_or_the_clips_own_cut_leaves_its_segments_alone(monkeypatch, tmp_path):
    path, doc = _bundle(monkeypatch, tmp_path)
    original = [tuple(s) for s in doc["edit"]["segments"]]
    assert _rerender(path, {}, tmp_path, monkeypatch)["edit"].segments == original
    own = editor.original_keep(doc)
    assert own == [[_index(doc, "s4w0"), _index(doc, "s6w1")], [_index(doc, "s6w3"), _index(doc, "s8w4.")]]
    assert "cut" not in editor.validate_spec({"cut": {"keep": own}}, doc, [])
    assert _rerender(path, {"cut": {"keep": own}}, tmp_path, monkeypatch)["edit"].segments == original


def test_any_format_renders_from_the_same_edit(monkeypatch, tmp_path):
    path, doc = _bundle(monkeypatch, tmp_path)
    before = settings.clip_aspect
    call = _rerender(path, {"trim": {"start_s": 1.0, "end_s": 12.0}}, tmp_path, monkeypatch, aspect="1:1")
    assert call["aspect"] == "1:1" and settings.clip_aspect == before
    assert _rerender(path, {}, tmp_path, monkeypatch)["aspect"] == "9:16"
    _stub_render(monkeypatch, [])
    with pytest.raises(standalone.ClipError, match="not one of"):
        editor.rerender_clip(path, {}, tmp_path / "v9.mp4", aspect="3:2")


def test_phrase_timed_edges_move_into_the_nearest_pause(monkeypatch, tmp_path):
    path, doc = _bundle(monkeypatch, tmp_path, timed=False)
    a, _ = _sentence(doc, 4)
    _, e = _sentence(doc, 6)
    offset = doc["excerpt_offset_s"]
    # The estimated words say 92.0-100.4; the audio's pauses say the phrase really runs 91.7-100.9.
    silences = [(90.9 - offset, 91.85 - offset), (101.05 - offset, 101.6 - offset)]
    seen = []

    def detect(path_, lo, hi, **kw):
        seen.append((lo, hi))
        return silences

    monkeypatch.setattr(editor, "detect_silences", detect)
    edit = _rerender(path, {"cut": {"keep": [[a, e]]}}, tmp_path, monkeypatch)["edit"]
    assert edit.segments[0][0] == pytest.approx(91.7 - offset, abs=1 / 30)
    assert edit.segments[-1][1] == pytest.approx(101.2 - offset, abs=1 / 30)
    assert edit.words == [] and len(edit.opening_words) == 15
    assert seen, "the pauses are read from the excerpt"


# ---------------------------------------------------------------- through the real renderer (slow tier)

import shutil  # noqa: E402
import subprocess  # noqa: E402

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
slow = [pytest.mark.slow, pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not on PATH")]


def _sentences_from(t0, count, per=4):
    """`count` sentences of `per` words from t0: 0.4 s words, 0.1 s apart, 0.6 s between sentences (2.6 s each)."""
    words, t = [], t0
    for s in range(count):
        for k in range(per):
            words.append(Word(("S" if k == 0 else "w") + f"{s}x{k}" + ("." if k == per - 1 else ""), round(t, 3),
                              round(t + 0.4, 3)))
            t += 0.5
        t += 0.5
    return words


@pytest.fixture(scope="module")
def real(tmp_path_factory):
    if not HAS_FFMPEG:
        pytest.skip("ffmpeg/ffprobe not on PATH")
    from app.clipper.media import probe
    from app.clipper.render import render_moment
    from app.clipper.signals import analyse

    root = tmp_path_factory.mktemp("transcript")
    src = root / "src.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "testsrc2=size=1280x720:rate=30:duration=40", "-f", "lavfi", "-i", "sine=frequency=300:duration=40",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(src)],
                   check=True, capture_output=True)
    words = _sentences_from(2.0, 13)
    inside = [w for w in words if 15.0 <= w.start < 22.6]  # sentences 5, 6 and 7
    segments = timeline.edit_segments(inside, list(range(len(inside))), 0.12, start=15.0, end=22.6)
    edit = EditPlan(words=list(inside), segments=segments, speed=1.0)
    moment = Moment(15.0, 22.6, title="Title", hook="A hook", kind="speech")
    info = probe(str(src))
    signals = analyse(str(src), info)
    out = root / "out" / "clip_01_15_22.mp4"
    mp = pytest.MonkeyPatch()
    mp.setattr(settings, "clip_edit_gap_sec", 0.12)
    try:
        plan = render_moment(str(src), info, signals, moment, words, str(out), edit=edit, captions=True,
                             language="en", brand="")
        manifest = editor.write_bundle(out, src_path=str(src), info=info, signals=signals, moment=moment, edit=edit,
                                       plan=plan, words=words, language="en", timed=True, burned_in=False,
                                       captions=True, track=None, sting=None, brand="", watermark="", logo="",
                                       options={"captions": True, "max_clip_seconds": 60}, title="Title",
                                       description="D", hashtags=["#shorts"], score=80.0)
    finally:
        mp.undo()
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    return {"root": root, "out": out, "plan": plan, "manifest": manifest, "doc": doc, "probe": probe}


def _real_rerender(real, spec, name, **kw):
    return editor.rerender_clip(real["manifest"], spec, real["root"] / "edits" / f"{name}.mp4",
                                sfx_pack_dir=real["root"] / "no_pack", **kw)


def _span(doc, s):
    return [_index(doc, f"S{s}x0"), _index(doc, f"w{s}x3.")]


@pytest.mark.slow
@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not on PATH")
def test_a_recut_without_a_sentence_renders_that_much_shorter(real):
    doc = real["doc"]
    a, _ = _span(doc, 5)
    s6a, s6b = _span(doc, 6)
    _, e = _span(doc, 7)
    made = _real_rerender(real, {"cut": {"keep": [[a, s6a - 1], [s6b + 1, e]]}}, "recut")
    before = real["probe"](str(real["out"])).duration
    after = real["probe"](made["path"]).duration
    # A sentence plays 2.06 s: its words, the lead-in before the first and the tail after the last.
    assert before - after == pytest.approx(2.06, abs=0.35)


@pytest.mark.slow
@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not on PATH")
def test_an_extended_cut_takes_in_the_sentences_around_it(real):
    doc = real["doc"]
    a, _ = _span(doc, 4)
    _, e = _span(doc, 8)
    made = _real_rerender(real, {"cut": {"keep": [[a, e]]}}, "extended")
    before = real["probe"](str(real["out"])).duration
    assert real["probe"](made["path"]).duration - before == pytest.approx(2 * 2.06, abs=0.5)
    assert made["start_s"] < 15.0 - 2.0 and made["end_s"] > 22.6 + 1.0


@pytest.mark.slow
@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not on PATH")
def test_every_format_renders_from_the_same_edit(real):
    doc = real["doc"]
    a, _ = _span(doc, 5)
    _, e = _span(doc, 6)
    tall = _real_rerender(real, {"cut": {"keep": [[a, e]]}}, "tall")
    for aspect, size in (("1:1", (1080, 1080)), ("16:9", (1920, 1080))):
        made = _real_rerender(real, {"cut": {"keep": [[a, e]]}}, f"wide_{aspect.replace(':', 'x')}", aspect=aspect)
        info = real["probe"](made["path"])
        assert (info.width, info.height) == size
        assert info.duration == pytest.approx(real["probe"](tall["path"]).duration, abs=0.1)
