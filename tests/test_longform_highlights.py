"""Long highlights in the engine (app/longform/highlights.py): choosing and ordering the cut, grounded chapter titles,
refusing a source that holds too little, the chapter edit's check (all with fakes, no AI or network), and one real
render of a short highlights cut from a generated test video (slow tier)."""
from __future__ import annotations

import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from app.clipper import ai, standalone
from app.clipper.moments import Moment
from app.longform import highlights, render
from app.longform.planner import SegmentPlan

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _seg(start, length, score, src="0", title=""):
    return SegmentPlan(source_path="x.mp4", source_url="", source_id=src, creator="", creator_name="", video_title="",
                       start=float(start), end=float(start + length), score=float(score),
                       moment_title=title or f"at {start}", language="en")


def test_fit_takes_the_best_moments_that_fit_and_keeps_their_order():
    segs = [_seg(0, 50, 60), _seg(100, 50, 90), _seg(200, 50, 70), _seg(300, 50, 80)]
    kept = highlights.fit(segs, 160)  # three of 50 s (+ transitions) fit, four do not
    assert [s.start for s in kept] == [100, 200, 300]


def test_one_source_plays_in_order_and_several_follow_the_story_arc():
    segs = [_seg(i * 100, 35, score) for i, score in enumerate([70, 95, 60, 88, 75, 80])]
    one = highlights.arrange(segs, minutes=3, several=False)
    assert [s.start for s in one] == sorted(s.start for s in one) and sum(s.duration for s in one) <= 178
    mixed = [_seg(0, 35, 70, "0"), _seg(100, 35, 95, "0"), _seg(0, 35, 60, "1"), _seg(50, 35, 88, "1"),
             _seg(0, 35, 80, "2")]
    story = highlights.arrange(mixed, minutes=3, several=True)
    assert len(story) == 5
    for src in "012":  # each source's own moments stay in the order they happened
        starts = [s.start for s in story if s.source_id == src]
        assert starts == sorted(starts)


def test_too_little_is_refused_never_padded():
    with pytest.raises(standalone.ClipError) as err:
        highlights.arrange([_seg(0, 40, 90), _seg(100, 40, 80)], minutes=3, several=False)  # two chapters
    assert err.value.code == "no_highlights"
    with pytest.raises(standalone.ClipError):
        highlights.arrange([_seg(0, 10, 90), _seg(50, 10, 80), _seg(90, 10, 70)], minutes=10, several=False)


def test_the_chapter_edit_is_checked_by_the_engine():
    manifest = {"chapters": [{"title": "One", "excerpt": "a"}, {"title": "Two", "excerpt": "b"}]}
    kept = highlights.check_spec(manifest, {"chapters": [{"keep": False}, {"keep": True, "title": "  New  two "}]})
    assert kept == [{"title": "New two", "excerpt": "b"}]
    for bad in ({"chapters": [{"keep": True}]}, {"chapters": [{"keep": False}, {"keep": False}]},
                {"chapters": [{"keep": "yes"}, {}]}, {"chapters": [{"title": "x" * 81}, {}]}, {}):
        with pytest.raises(standalone.ClipError) as err:
            highlights.check_spec(manifest, bad)
        assert err.value.code == "invalid_spec"


def _fake_stages(monkeypatch, tmp_path, *, moments, words=()):
    """Every stage that would fetch, listen, ask an AI or render, replaced; returns what the renderer was given."""
    seen: dict = {}

    def fetch(link):
        return SimpleNamespace(path=str(tmp_path / f"{link[-1]}.mp4"), title=f"Match {link[-1]}", author="ch",
                               author_name="Channel", keywords=["cricket"], description="", url=link, source="x",
                               source_id=link[-1])

    def rendered(plan, out, **kw):
        seen["plan"], seen["kw"] = plan, kw
        open(out, "wb").write(b"video")
        at, chapters = 0.0, []
        for seg in plan.segments:
            at += 0.16
            chapters.append((at, seg.moment_title))
            at += seg.duration
        return render.RenderResult(output_path=out, duration=at, chapters=tuple(chapters), chapter_text="",
                                   timestamps_for_thumbs=(1.0,))

    monkeypatch.setattr(standalone, "resolve_sfx_pack", lambda explicit, cache: cache / "sfx_none")
    monkeypatch.setattr(highlights, "require_tools", lambda: None)
    monkeypatch.setattr(ai, "require_capacity", lambda: None)
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(highlights, "fetch", fetch)
    monkeypatch.setattr(highlights, "probe", lambda path: SimpleNamespace(duration=3600.0))
    monkeypatch.setattr(highlights, "transcribe", lambda *a, **k: SimpleNamespace(
        speech_language="en", words=list(words)))
    monkeypatch.setattr(highlights, "analyse", lambda path, info: None)
    monkeypatch.setattr(highlights, "pick_speech", lambda *a, **k: list(moments))
    monkeypatch.setattr(highlights, "pick_visual", lambda *a, **k: seen.setdefault("visual", k) and [])
    monkeypatch.setattr(highlights, "_excerpts", lambda chosen, assets: [f"{assets.name}/ch_{i:02d}.mp4"
                                                                         for i in range(1, len(chosen) + 1)])
    monkeypatch.setattr(highlights, "_thumbnail", lambda *a, **k: None)
    monkeypatch.setattr(render, "render_compilation", rendered)
    return seen


def test_a_match_is_planned_in_order_with_grounded_titles(monkeypatch, tmp_path):
    word = SimpleNamespace(text="Six!", start=1201.0, end=1201.5)
    moments = [Moment(1200, 1240, title="A huge six over long on", score=90, ai_title=True),
               Moment(300, 335, title="Early wicket falls", score=80, ai_title=True),
               Moment(2500, 2530, title="", score=70, kind="visual"),
               Moment(3000, 3050, title="The winning run", score=95, ai_title=True)]
    seen = _fake_stages(monkeypatch, tmp_path, moments=moments, words=[word])
    result = highlights.highlights_to_directory(["https://x/a"], tmp_path / "out", minutes=3, cache_dir=tmp_path / "c",
                                                watermark_text="doomscroller")
    plan = seen["plan"]
    assert plan.format_kind == "highlights" and [s.start for s in plan.segments] == [300, 1200, 2500, 3000]
    assert seen["kw"] == {"brand_name": "doomscroller", "include_end_screen": False, "include_voiceover": False}
    clip = result["clips"][0]
    # the judge's titles; a window nobody titled is named by where it is in the source
    assert [c["title"] for c in clip["chapters"]] == ["Early wicket falls", "A huge six over long on", "At 41:40",
                                                      "The winning run"]
    assert clip["chapters"][0]["start_s"] == 0.0 and clip["aspect"] == "16:9" and clip["duration_s"] <= 180
    assert clip["title"] == "Match a | Highlights" and "#highlights" in clip["hashtags"]
    assert plan.segments[1].transcript_excerpt == "Six!"
    assert seen["visual"]["words"] == [word]  # the top-up's windows keep to whole sentences
    manifest = json.loads((tmp_path / "out" / "highlights_manifest.json").read_text(encoding="utf-8"))
    assert manifest["kind"] == "highlights" and manifest["chapters"][0]["excerpt"] == "highlights_assets/ch_01.mp4"


def test_a_thin_source_fails_as_no_highlights(monkeypatch, tmp_path):
    _fake_stages(monkeypatch, tmp_path, moments=[Moment(10, 40, title="Only one", score=90, ai_title=True)])
    with pytest.raises(standalone.ClipError) as err:
        highlights.highlights_to_directory(["https://x/a"], tmp_path / "out", minutes=5, cache_dir=tmp_path / "c")
    assert err.value.code == "no_highlights"


def test_the_ai_at_capacity_is_a_wait_not_a_failure(monkeypatch, tmp_path):
    _fake_stages(monkeypatch, tmp_path, moments=[])

    def busy():
        raise ai.AIBusy(90.0)

    monkeypatch.setattr(ai, "require_capacity", busy)
    with pytest.raises(standalone.ClipError) as err:
        highlights.highlights_to_directory(["https://x/a"], tmp_path / "out", cache_dir=tmp_path / "c")
    assert err.value.code == "ai_busy" and err.value.retry_after_s == 90.0


# ---------------------------------------------------------------- a real render (slow tier)

def _probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, stdin=subprocess.DEVNULL, check=True)
    data = json.loads(out.stdout)
    video = next(s for s in data["streams"] if s.get("width"))
    return video["width"], video["height"], float(data["format"]["duration"])


@pytest.mark.slow
@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not on PATH")
def test_a_short_highlights_cut_renders_and_its_chapters_edit(monkeypatch, tmp_path):
    from app.config import settings

    source = tmp_path / "match.mp4"
    # 150 s: a moving test card under a tone whose loudness swells every 30 s, like a crowd.
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:d=150",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=150",
                    "-af", "volume='0.2+0.8*gt(mod(t,30),20)':eval=frame", "-shortest",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(source)],
                   check=True, stdin=subprocess.DEVNULL)
    monkeypatch.setattr(ai, "available", lambda: False)  # no AI: rules rank the windows, titles say where they are
    monkeypatch.setattr(ai, "can_see", lambda: False)
    monkeypatch.setattr(ai, "require_capacity", lambda: None)
    monkeypatch.setattr(highlights, "transcribe", lambda *a, **k: None)
    monkeypatch.setattr(settings, "clip_font", settings.clip_font)
    result = highlights.highlights_to_directory([str(source)], tmp_path / "out", minutes=3, sfx=False,
                                                watermark_text="doomscroller", cache_dir=tmp_path / "cache")
    clip = result["clips"][0]
    width, height, duration = _probe(clip["path"])
    assert (width, height) == (1920, 1080) and duration <= 180
    chapters = clip["chapters"]
    assert len(chapters) >= 3 and chapters[0]["start_s"] == 0.0
    assert all(a["start_s"] < b["start_s"] for a, b in zip(chapters, chapters[1:]))
    assert all(c["title"].startswith("At ") for c in chapters)
    assert clip["thumbnail_path"] and _probe(clip["thumbnail_path"])[:2] == (1280, 720)
    spec = {"chapters": [{"keep": i != 1, "title": f"Part {i + 1}"} for i in range(len(chapters))],
            "watermark_text": ""}
    edited = standalone.rerender_clip(clip["manifest_path"], spec, tmp_path / "out" / "highlights_v2.mp4")
    assert [c["title"] for c in edited["chapters"]] == [f"Part {i + 1}" for i in range(len(chapters)) if i != 1]
    assert _probe(edited["path"])[2] < duration
