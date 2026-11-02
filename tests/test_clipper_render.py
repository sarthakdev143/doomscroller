"""End-to-end clipper renders through the real ffmpeg binary.

Filter graphs only fail at ffmpeg's parser, so these exist for the same reason as
test_render_integration.py. Skipped automatically when ffmpeg is unavailable.
"""
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from app.clipper import ai, job, moments, timeline
from app.clipper.broll import StockClip
from app.clipper.edit import CARD, PUNCH, STAT, Beat, Cutaway, EditPlan, build_edit
from app.clipper.ingest import SourceVideo
from app.clipper.media import MediaError, probe, read_ffmpeg
from app.clipper.moments import Moment
from app.clipper.render import render_moment
from app.clipper.signals import analyse
from app.clipper.transcribe import Transcript, Word
from app.config import settings
from app.db import init_db

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(
        not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
        reason="ffmpeg/ffprobe not on PATH",
    ),
]


def setup_module(module):
    init_db()


def _make(path, size="1280x720", seconds=40, audio=True):
    args = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25:duration={seconds}"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=300:duration={seconds}",
                 "-filter_complex", "[1:a]volume='if(between(t,20,30),1.0,0.05)':eval=frame[a]",
                 "-map", "0:v", "-map", "[a]", "-c:a", "aac"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(args, check=True, capture_output=True)
    return str(path)


@pytest.fixture(scope="module")
def landscape(tmp_path_factory):
    return _make(tmp_path_factory.mktemp("clip") / "landscape.mp4")


def _speech_words(start=5.0, repeat=4):
    text = ("Why's this hard? It's 100% about the {first} line, isn't it? "
            "Here's what \"nobody\" tells you: 50% off isn't a hook. "
            "Say the payoff first, then explain why it's true. ") * repeat
    words, now = [], start
    for index, token in enumerate(text.split()):
        words.append(Word(token, now, now + 0.28, 0.98))
        # Every so often a long pause that must get cut out.
        now += 0.28 + (0.8 if index % 7 == 6 else 0.04)
    return words


def _assert_valid(path, expected_seconds, *, audio=True):
    info = probe(path)
    assert (info.width, info.height) == (1080, 1920)
    assert info.has_audio is audio
    assert abs(info.duration - expected_seconds) < 0.5


def test_tightened_speech_clip_with_awkward_text(landscape, tmp_path):
    info = probe(landscape)
    signals = analyse(landscape, info)
    words = _speech_words(repeat=2)
    moment = Moment(words[0].start, words[-1].end, hook="It's 100% about {this}", kind="speech")
    out = tmp_path / "speech.mp4"
    plan = render_moment(landscape, info, signals, moment, words, str(out))
    assert len(plan.segments) > 3
    assert plan.duration < moment.duration
    _assert_valid(str(out), plan.duration)


def test_no_speech_clip_from_silent_source(tmp_path):
    source = _make(tmp_path / "silent.mp4", audio=False)
    info = probe(source)
    signals = analyse(source, info)
    out = tmp_path / "out.mp4"
    plan = render_moment(source, info, signals, Moment(5, 25, kind="visual"), [], str(out))
    _assert_valid(str(out), plan.duration, audio=False)


@pytest.mark.parametrize("size", ["720x1280", "720x720", "480x1280"])
def test_every_source_shape_fills_the_canvas(tmp_path, size):
    source = _make(tmp_path / "shape.mp4", size=size, seconds=20)
    info = probe(source)
    out = tmp_path / "out.mp4"
    plan = render_moment(source, info, analyse(source, info), Moment(2, 15, hook="Look", kind="visual"), [], str(out))
    _assert_valid(str(out), plan.duration)


def test_blur_fill_renders(landscape, tmp_path):
    info = probe(landscape)
    signals = analyse(landscape, info)
    signals.centroid[:] = [0.05 + 0.9 * (i % 2) for i in range(len(signals.centroid))]
    out = tmp_path / "wide.mp4"
    plan = render_moment(landscape, info, signals, Moment(2, 15, kind="visual"), [], str(out))
    assert plan.use_blur_fill
    _assert_valid(str(out), plan.duration)


def test_chosen_window_contains_the_loud_stretch(landscape):
    picked = moments.rank_windows(analyse(landscape, probe(landscape)), 1)
    assert picked[0].start <= 20 and picked[0].end >= 30


def test_full_run_with_a_transcript(landscape, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "content_dir", str(tmp_path))
    monkeypatch.setattr(settings, "clip_source_min_sec", 1)
    monkeypatch.setattr(ai, "ask", lambda *a, **k: None)
    monkeypatch.setattr(job, "transcribe", lambda path, info: Transcript(words=_speech_words(start=1.0, repeat=2), language="en", duration=40.0))
    result = job.clip_source(SourceVideo(path=landscape, title="Lesson", source="local", source_id="e2e-speech", url="x"), count=1)
    assert result["ok"] and result["kind"] == "speech"
    _assert_valid(result["clips"][0]["path"], result["clips"][0]["duration"])


def test_full_run_with_no_key_falls_back_to_visual(landscape, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "content_dir", str(tmp_path))
    monkeypatch.setattr(settings, "clip_source_min_sec", 1)
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    monkeypatch.setattr(ai, "ask", lambda *a, **k: None)
    result = job.clip_source(SourceVideo(path=landscape, title="Film", source="local", source_id="e2e-visual", url="x"), count=2)
    assert result["ok"] and result["kind"] == "visual"
    assert len(result["clips"]) >= 1
    assert any("DEEPGRAM" in w for w in result["warnings"])
    _assert_valid(result["clips"][0]["path"], result["clips"][0]["duration"])


def _still_frames(path, *, every=1):
    raw = read_ffmpeg(["-i", str(path), "-map", "0:v:0", "-vf", f"select='not(mod(n,{every}))',format=gray",
                       "-vsync", "0", "-f", "rawvideo", "-"])
    return np.frombuffer(raw, np.uint8).reshape(-1, 1920, 1080)


def test_zoom_stays_centred_and_pixels_stay_square(tmp_path):
    """A white dot at exact centre must not drift during the snap or a punch."""
    source = tmp_path / "dot.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", "color=c=black:s=1080x1920:r=30:d=14", "-f", "lavfi", "-i", "sine=frequency=300:duration=14",
         "-vf", "drawbox=x=520:y=940:w=40:h=40:color=white:t=fill", "-c:v", "libx264", "-preset", "ultrafast",
         "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)],
        check=True, capture_output=True,
    )
    info = probe(str(source))
    words = [Word("word", 1.0 + i * 0.6, 1.5 + i * 0.6, 0.99) for i in range(5)]
    words += [Word("word", 5.0 + i * 0.6, 5.5 + i * 0.6, 0.99) for i in range(5)]
    words += [Word("word", 9.0 + i * 0.6, 9.5 + i * 0.6, 0.99) for i in range(5)]
    out = tmp_path / "out.mp4"
    plan = render_moment(str(source), info, analyse(str(source), info), Moment(1.0, 12.0, kind="speech"),
                         [], str(out))
    speech_out = tmp_path / "speech.mp4"
    speech_plan = render_moment(str(source), info, analyse(str(source), info), Moment(1.0, 12.0, kind="speech"),
                                words, str(speech_out))
    assert len(speech_plan.segments) >= 3 and plan.duration > 0
    for path in (out, speech_out):
        for frame in _still_frames(path, every=3)[:60]:
            # Only the band around the dot: captions and the progress bar are elsewhere.
            ys, xs = np.nonzero(frame[700:1150] > 128)
            assert abs(xs.mean() - 539.5) <= 2
            assert abs(ys.mean() + 700 - 959.5) <= 2
        sar = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                              "stream=sample_aspect_ratio", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True).stdout.strip()
        assert sar in ("1:1", "N/A", "")


def test_long_hook_and_caption_stay_inside_the_frame(tmp_path):
    source = tmp_path / "black.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=black:s=1080x1920:r=30:d=8", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(source)], check=True, capture_output=True)
    info = probe(str(source))
    words = [Word("Internationalization", 0.5, 2.0, 0.99), Word("Telecommunications", 2.0, 4.0, 0.99)]
    out = tmp_path / "out.mp4"
    render_moment(str(source), info, analyse(str(source), info),
                  Moment(0.0, 6.0, hook="Most people completely misunderstand how compound interest works", kind="visual"),
                  words, str(out))
    for frame in _still_frames(out, every=15):
        frame = frame[20:]
        assert frame[:, :2].max() < 40 and frame[:, -2:].max() < 40


def test_captions_keep_left_of_the_shorts_buttons(tmp_path):
    """Measured on the drawn ink, which includes the outline and shadow the font metrics leave out."""
    source = tmp_path / "black.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=black:s=1080x1920:r=30:d=10", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(source)], check=True, capture_output=True)
    info = probe(str(source))
    text = "Internationalization Telecommunications WORD18 WORD19. Governments quietly stopped writing policies"
    words = [Word(token, 0.5 + i * 0.7, 1.1 + i * 0.7, 0.99) for i, token in enumerate(text.split())]
    out = tmp_path / "out.mp4"
    render_moment(str(source), info, analyse(str(source), info), Moment(0.0, 8.0, kind="visual"), words, str(out))
    band = _still_frames(out)[:, 1100:1400]
    assert band.max() > 200, "there are captions to measure"
    assert int(np.nonzero(band.max(axis=(0, 1)) > 60)[0].max()) <= 971


def test_render_past_the_end_of_the_picture_fails_fast(tmp_path):
    source = tmp_path / "short_picture.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "testsrc2=size=640x360:rate=25:duration=10", "-f", "lavfi", "-i", "sine=frequency=300:duration=40",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)],
                   check=True, capture_output=True)
    info = probe(str(source))
    assert info.duration == pytest.approx(10.0, abs=0.2), "the picture sets the length, not the audio"
    out = tmp_path / "out.mp4"
    with pytest.raises(MediaError):
        render_moment(str(source), info, analyse(str(source), info), Moment(20.0, 35.0, kind="visual"), [], str(out))
    assert not out.exists()


def test_failed_rerender_leaves_the_existing_clip_alone(tmp_path):
    source = _make(tmp_path / "src.mp4", seconds=12)
    info = probe(source)
    signals = analyse(source, info)
    out = tmp_path / "clip.mp4"
    render_moment(source, info, signals, Moment(1, 8, kind="visual"), [], str(out))
    before = out.read_bytes()
    with pytest.raises(MediaError):
        render_moment(source, info, signals, Moment(40, 50, kind="visual"), [], str(out))
    assert out.read_bytes() == before
    assert not (tmp_path / "clip.mp4.tmp.mp4").exists()


def test_stray_keypress_on_stdin_does_not_end_a_render(tmp_path):
    """Run from a child with a stdin pipe holding q, as a piped shell loop would."""
    source = _make(tmp_path / "src.mp4", seconds=20, audio=False)
    out = tmp_path / "copy.mp4"
    code = ("import sys;from app.clipper.media import run_ffmpeg;"
            f"run_ffmpeg(['-i',{source!r},'-c:v','libx264','-preset','ultrafast',{str(out)!r}])")
    subprocess.run([sys.executable, "-c", code], input=b"q\nq\nq\n", check=True, capture_output=True,
                   env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)})
    assert probe(str(out)).duration == pytest.approx(20.0, abs=0.2)


def test_non_square_pixels_are_not_squeezed(tmp_path):
    source = tmp_path / "anamorphic.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=black:s=1440x1080:r=30:d=8",
                    # 300x400 stored pixels at SAR 4:3 is a 400x400 square on display.
                    "-vf", "drawbox=x=570:y=340:w=300:h=400:color=white:t=fill,setsar=4/3",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(source)],
                   check=True, capture_output=True)
    info = probe(str(source))
    assert info.width == 1920
    out = tmp_path / "out.mp4"
    render_moment(str(source), info, analyse(str(source), info), Moment(1, 7, kind="speech"), [], str(out))
    frame = _still_frames(out, every=60)[-1][20:]
    ys, xs = np.nonzero(frame > 128)
    assert (xs.max() - xs.min()) / (ys.max() - ys.min()) == pytest.approx(1.0, abs=0.05)


def test_crop_switches_on_the_exact_frame_of_a_cut(tmp_path):
    """The subject jumps sides at a hard cut, and must never be out of frame."""
    source = tmp_path / "two_shots.mp4"
    box = "drawbox=x='{x}+40*sin(t*6)':y=300:w=120:h=120:color=white:t=fill"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", "color=c=gray:s=1280x720:r=30:d=8", "-f", "lavfi", "-i", "color=c=black:s=1280x720:r=30:d=8",
         "-filter_complex",
         "[0:v]geq=lum='128+64*sin((X+80*T)/40)':cb=128:cr=128,drawbox=x=120:y=300:w=120:h=120:color=white:t=fill[a];"
         "[1:v]geq=lum='40+30*sin((Y+90*T)/30)':cb=128:cr=128,drawbox=x=1040:y=300:w=120:h=120:color=white:t=fill[b];"
         "[a][b]concat=n=2:v=1[v]",
         "-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(source)],
        check=True, capture_output=True,
    )
    info = probe(str(source))
    signals = analyse(str(source), info)
    signals.centroid[:8] = 0.14
    signals.centroid[8:] = 0.86
    signals.centroid_weight[:] = 1
    assert any(7 <= c <= 9 for c in signals.cuts)
    out = tmp_path / "out.mp4"
    render_moment(str(source), info, signals, Moment(5.0, 11.0, kind="speech"), [], str(out))
    visible = [(frame[20:] > 235).sum() for frame in _still_frames(out)]
    assert sum(1 for pixels in visible if pixels < 2000) == 0


def _flash_and_beep_source(path, seconds=45):
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", f"color=c=black:s=1280x720:r=25:d={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=1000:sample_rate=48000:duration={seconds}",
         "-filter_complex",
         "[0:v]drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='lt(mod(t,2),0.2)'[v];"
         "[1:a]volume='if(lt(mod(t,2),0.2),1,0)':eval=frame[a]",
         "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast",
         "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)],
        check=True, capture_output=True,
    )


def test_full_edit_renders_with_graphics_speed_and_sound_in_sync(tmp_path):
    source = tmp_path / "flash.mp4"
    _flash_and_beep_source(source)
    info = probe(str(source))
    words, now = [], 4.05
    while now < 36:
        words.append(Word("it's" if len(words) % 9 else "word,", now, now + 0.5, 0.99))
        now += 0.6
        if len(words) % 5 == 0:
            now += 1.1
    segments = timeline.edit_segments(words, list(range(len(words))), 0.12)
    edit = EditPlan(words=words, segments=segments, speed=1.12, beats=[
        Beat(words[10].start, "40°C", STAT, "RECORD"), Beat(words[20].start, "", PUNCH),
        Beat(words[30].start, "BIG TURN", CARD),
    ])
    out = tmp_path / "out.mp4"
    plan = render_moment(str(source), info, analyse(str(source), info), Moment(4.0, 36.0, hook="Heat kills", kind="speech"),
                         words, str(out), edit=edit)
    assert plan.speed == 1.12 and plan.has_sfx
    _assert_valid(str(out), plan.duration)


def test_broll_shows_at_the_right_time_under_the_captions(tmp_path):
    """A black talk with a white stock clip: white must appear only during the cutaway."""
    source = tmp_path / "talk.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=black:s=1280x720:r=30:d=20", "-f", "lavfi", "-i", "sine=frequency=300:duration=20",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)],
                   check=True, capture_output=True)
    stock = tmp_path / "stock.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=white:s=720x1280:r=25:d=6", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(stock)], check=True, capture_output=True)
    info = probe(str(source))
    words = [Word("word", 1.0 + i * 0.4, 1.35 + i * 0.4, 0.99) for i in range(40)]
    clip = StockClip("1", str(stock), 6.0, offset=0.4)
    edit = EditPlan(words=words, segments=timeline.edit_segments(words, list(range(40)), 0.12), speed=1.0,
                    cutaways=[Cutaway(words[10].start, 2.0, "rain", clip)])
    out = tmp_path / "out.mp4"
    plan = render_moment(str(source), info, analyse(str(source), info), Moment(1.0, 17.0, kind="speech"),
                         words, str(out), edit=edit)
    _assert_valid(str(out), plan.duration)
    frames = _still_frames(out)
    top_band = frames[:, 200:600, 400:680].mean(axis=(1, 2))
    white = np.flatnonzero(top_band > 200)
    assert len(white) == pytest.approx(60, abs=3), "two seconds at 30 fps"
    assert white[0] == pytest.approx(edit.to_output(words[10].start) * 30, abs=2)
    assert frames[white[30], 1200:1280, 200:880].min() < 60, "captions must stay on top of the footage"


def _yellow_graphic_pixels(frame_rgb):
    r, g, b = frame_rgb[..., 0].astype(int), frame_rgb[..., 1].astype(int), frame_rgb[..., 2].astype(int)
    return int(((r > 200) & (g > 170) & (b < 90))[500:950].sum())


def test_plain_number_graphic_is_really_on_screen(tmp_path):
    source = tmp_path / "gray.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=gray:s=540x960:r=30:d=14", "-f", "lavfi", "-i", "sine=frequency=300:duration=14",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)],
                   check=True, capture_output=True)
    info = probe(str(source))
    words = [Word("word", 1.0 + i * 0.4, 1.35 + i * 0.4, 0.99) for i in range(28)]
    edit = EditPlan(words=words, segments=timeline.edit_segments(words, list(range(28)), 0.12), speed=1.0,
                    beats=[Beat(words[10].start, "100%", STAT, "RECORD")])
    out = tmp_path / "out.mp4"
    render_moment(str(source), info, analyse(str(source), info), Moment(1.0, 12.5, kind="speech"), words, str(out), edit=edit)
    when = edit.to_output(words[10].start) + 0.8
    raw = read_ffmpeg(["-ss", f"{when:.3f}", "-i", str(out), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
    assert _yellow_graphic_pixels(np.frombuffer(raw, np.uint8).reshape(1920, 1080, 3)) > 3000


@pytest.mark.parametrize("text", ["BIG TURN", "ABOUT THREE TIMES WORSE"])
def test_a_card_has_no_caption_on_it(tmp_path, text):
    """White caption text, or its black outline, must not show on the yellow card."""
    source = tmp_path / "gray.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=gray:s=540x960:r=30:d=14", "-f", "lavfi", "-i", "sine=frequency=300:duration=14",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)],
                   check=True, capture_output=True)
    info = probe(str(source))
    words = [Word("word", 1.0 + i * 0.4, 1.35 + i * 0.4, 0.99) for i in range(28)]
    edit = EditPlan(words=words, segments=timeline.edit_segments(words, list(range(28)), 0.12), speed=1.0,
                    beats=[Beat(words[10].start, text, CARD)])
    out = tmp_path / "out.mp4"
    render_moment(str(source), info, analyse(str(source), info), Moment(1.0, 12.5, kind="speech"), words, str(out), edit=edit)
    when = edit.to_output(words[10].start)
    for offset in (0.04, 0.2, 0.5, 0.85):
        raw = read_ffmpeg(["-ss", f"{when + offset:.3f}", "-i", str(out), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
        frame = np.frombuffer(raw, np.uint8).reshape(1920, 1080, 3).astype(int)
        assert int(((frame[..., 0] > 200) & (frame[..., 1] > 200) & (frame[..., 2] > 150)).sum()) == 0, offset
        if len(text) < 10 and offset >= 0.2:
            # Short cards settle well above the caption band, so nothing at all belongs there.
            assert frame[1149:1330, :, 0].min() > 200, offset
    raw = read_ffmpeg(["-ss", f"{when + 1.0:.3f}", "-i", str(out), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"])
    assert np.frombuffer(raw, np.uint8).reshape(1920, 1080)[1149:1330].max() > 200, "captions come back after it"


def test_bad_cached_stock_clip_is_replaced_by_a_playable_one(tmp_path, monkeypatch):
    from app.clipper import broll
    good = tmp_path / "good.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=white:s=720x1280:r=25:d=6", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(good)], check=True, capture_output=True)
    monkeypatch.setattr(settings, "content_dir", str(tmp_path / "content"))
    monkeypatch.setattr(settings, "pexels_api_key", "key")
    files = [{"file_type": "video/mp4", "width": 720, "height": 1280, "link": "https://cdn/x.mp4"}]
    monkeypatch.setattr(broll, "search", lambda query: broll._pexels_candidates([
        {"id": 1, "duration": 6, "video_files": files}, {"id": 2, "duration": 6, "video_files": files}]))

    def deliver(link, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(good.read_bytes() if path.stem == "2" else b"<html>sorry</html>")

    monkeypatch.setattr(broll, "_download", deliver)
    bad = settings.content_path / "broll" / "1.mp4"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"<html>sorry</html>")
    clip = broll.fetch("rain", 3.0)
    assert clip.video_id == "2" and not bad.exists()


def test_quiet_recording_keeps_its_voice_above_the_effects(tmp_path):
    source = tmp_path / "quiet.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=gray:s=540x960:r=30:d=14", "-f", "lavfi", "-i", "sine=frequency=1000:duration=14",
                    "-filter_complex", "[1:a]volume=-38dB[a]", "-map", "0:v", "-map", "[a]",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)],
                   check=True, capture_output=True)
    info = probe(str(source))
    words = [Word("word", 1.0 + i * 0.4, 1.35 + i * 0.4, 0.99) for i in range(28)]
    edit = EditPlan(words=words, segments=timeline.edit_segments(words, list(range(28)), 0.12), speed=1.12,
                    beats=[Beat(words[10].start, "", PUNCH)])
    out = tmp_path / "out.mp4"
    render_moment(str(source), info, analyse(str(source), info), Moment(1.0, 12.5, kind="speech"), words, str(out), edit=edit)
    when = edit.to_output(words[10].start)
    audio = np.frombuffer(read_ffmpeg(["-ss", f"{when:.3f}", "-t", "0.25", "-i", str(out), "-ac", "1", "-ar", "48000",
                                       "-f", "f32le", "-"]), np.float32)
    spectrum = np.abs(np.fft.rfft(audio))
    freqs = np.fft.rfftfreq(len(audio), 1 / 48000)
    impact = np.sqrt((spectrum[(freqs > 30) & (freqs < 200)] ** 2).sum())
    voice = np.sqrt((spectrum[(freqs > 800) & (freqs < 1200)] ** 2).sum())
    assert voice > impact


def test_punch_leaves_the_picture_undimmed_and_free_of_text(tmp_path):
    source = tmp_path / "gray.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=gray:s=540x960:r=30:d=14", "-f", "lavfi", "-i", "sine=frequency=300:duration=14",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)],
                   check=True, capture_output=True)
    info = probe(str(source))
    words = [Word("word", 1.0 + i * 0.4, 1.35 + i * 0.4, 0.99) for i in range(28)]
    edit = EditPlan(words=words, segments=timeline.edit_segments(words, list(range(28)), 0.12), speed=1.12,
                    beats=[Beat(words[12].start, "", PUNCH)])
    out = tmp_path / "out.mp4"
    render_moment(str(source), info, analyse(str(source), info), Moment(1.0, 12.5, kind="speech"), words, str(out), edit=edit)
    when = edit.to_output(words[12].start)

    def frame_at(seconds):
        raw = read_ffmpeg(["-ss", f"{seconds:.3f}", "-i", str(out), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
        return np.frombuffer(raw, np.uint8).reshape(1920, 1080, 3)

    # The middle of the frame, where the big word and its dimming used to be.
    during, before = frame_at(when + 0.5), frame_at(when - 0.5)
    assert _yellow_graphic_pixels(during) == 0
    assert abs(float(during[500:950].mean()) - float(before[500:950].mean())) < 3
    assert frame_at(when + 0.02)[500:950].mean() > before[500:950].mean() + 20, "the flash is still there"


def test_landscape_stock_clip_is_cropped_to_fill_the_frame(tmp_path):
    """Pixabay's footage is mostly landscape, so it must fill the canvas with no bars."""
    source = tmp_path / "talk.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=black:s=1280x720:r=30:d=14", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(source)], check=True, capture_output=True)
    stock = tmp_path / "wide.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=white:s=1920x1080:r=25:d=6", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(stock)], check=True, capture_output=True)
    info = probe(str(source))
    words = [Word("word", 1.0 + i * 0.4, 1.35 + i * 0.4, 0.99) for i in range(25)]
    clip = StockClip("pixabay-1", str(stock), 6.0, offset=0.4, provider="Pixabay")
    edit = EditPlan(words=words, segments=timeline.edit_segments(words, list(range(25)), 0.12), speed=1.0,
                    cutaways=[Cutaway(words[8].start, 2.0, "rain", clip)])
    out = tmp_path / "out.mp4"
    render_moment(str(source), info, analyse(str(source), info), Moment(1.0, 11.0, kind="speech"), words, str(out), edit=edit)
    index = int((edit.to_output(words[8].start) + 1.0) * 30)
    frame = _still_frames(out)[index]
    assert frame[40:200, :].mean() > 200 and frame[1700:1900, :].mean() > 200, "no bars at top or bottom"
    assert frame[900:1000, :10].mean() > 200 and frame[900:1000, -10:].mean() > 200, "no bars at the sides"


# (r, g, b) of each patch, as drawn on the SDR picture the HDR source is graded from.
_COLOUR_PATCHES = {"red": (0xC0, 0x20, 0x20), "green": (0x20, 0xA0, 0x20), "blue": (0x20, 0x40, 0xC0), "skin": (0xC8, 0xA0, 0x78)}
_GRAY_PATCHES = {"light": 0xB4, "mid": 0x60, "dark": 0x30}


def _patch_filter():
    boxes = [f"drawbox=x={i * 270}:y=0:w=270:h=480:color=0x{r:02X}{g:02X}{b:02X}:t=fill"
             for i, (r, g, b) in enumerate(_COLOUR_PATCHES.values())]
    boxes += [f"drawbox=x={i * 270}:y=480:w=270:h=480:color=0x{v:02X}{v:02X}{v:02X}:t=fill" for i, v in enumerate(_GRAY_PATCHES.values())]
    return ",".join(boxes)


def _patch_source(path, seconds=8):
    """A still picture of patches, in plain SDR."""
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", f"color=c=0x808080:s=1080x1920:r=30:d={seconds}", "-f", "lavfi", "-i", f"sine=frequency=300:duration={seconds}",
                    "-vf", _patch_filter() + ",format=yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-qp", "4",
                    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
                    "-c:a", "aac", str(path)], check=True, capture_output=True)


def _graded_to_hdr(sdr, path, transfer, primaries="bt2020", matrix="bt2020nc"):
    """The SDR picture graded as BT.2408 says to, with SDR white at the 203 nit HDR reference white."""
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(sdr), "-vf",
                    "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv,zscale=t=linear:npl=203,"
                    f"format=gbrpf32le,zscale=p={primaries}:t={transfer}:m={matrix}:r=limited:npl=203,format=yuv420p10le",
                    "-c:v", "libx264", "-profile:v", "high10", "-preset", "ultrafast", "-qp", "4", "-c:a", "copy",
                    "-colorspace", matrix, "-color_primaries", primaries, "-color_trc", transfer, "-color_range", "tv", str(path)],
                   check=True, capture_output=True)


def _patch_colours(path, at):
    raw = read_ffmpeg(["-ss", f"{at:.3f}", "-i", str(path), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
    frame = np.frombuffer(raw, np.uint8).reshape(1920, 1080, 3).astype(float)
    colours = {}
    for index, name in enumerate(list(_COLOUR_PATCHES) + list(_GRAY_PATCHES)):
        row, column = divmod(index, 4)
        colours[name] = frame[row * 480 + 140:row * 480 + 340, column * 270 + 70:column * 270 + 200].reshape(-1, 3).mean(axis=0)
    return colours


def _hdr_filters_present():
    """Asked of ffmpeg one filter at a time, so a broken check in the app fails these tests rather than skipping them."""
    def has(name):
        return subprocess.run(["ffmpeg", "-hide_banner", "-h", f"filter={name}"], capture_output=True, text=True).stdout.startswith(f"Filter {name}")
    return has("zscale") and has("tonemap")


def test_the_apps_filter_check_agrees_with_this_ffmpeg():
    """If a future ffmpeg changes its listing, HDR must not quietly start rendering washed out."""
    from app.clipper.media import available_filters
    available_filters.cache_clear()
    assert ({"zscale", "tonemap"} <= available_filters()) == _hdr_filters_present()
    assert {"scale", "overlay", "drawbox"} <= available_filters()


@pytest.mark.parametrize("transfer", ["arib-std-b67", "smpte2084"])
def test_hdr_footage_comes_out_looking_like_its_sdr_grade(tmp_path, transfer):
    """The audit's complaint: flat and washed out, with no error. Without the map red came out as (136, 58, 37)."""
    if not _hdr_filters_present():
        pytest.skip("this ffmpeg has no zscale or tonemap")
    sdr, hdr = tmp_path / "sdr.mp4", tmp_path / "hdr.mp4"
    _patch_source(sdr)
    _graded_to_hdr(sdr, hdr, transfer)
    info = probe(str(hdr))
    assert info.is_hdr and info.color_transfer == transfer
    out = tmp_path / "out.mp4"
    plan = render_moment(str(hdr), info, analyse(str(hdr), info), Moment(1.0, 7.0, kind="visual"), [], str(out))
    _assert_valid(str(out), plan.duration)
    tags = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=pix_fmt,color_space,color_transfer,color_primaries", "-of", "csv=p=0", str(out)],
                          capture_output=True, text=True).stdout.strip()
    assert tags == "yuv420p,bt709,bt709,bt709"
    # A render of the plain SDR picture is the fair comparison: the same zoom and encode, nothing else.
    sdr_out = tmp_path / "sdr_out.mp4"
    sdr_info = probe(str(sdr))
    assert not sdr_info.is_hdr
    render_moment(str(sdr), sdr_info, analyse(str(sdr), sdr_info), Moment(1.0, 7.0, kind="visual"), [], str(sdr_out))
    got, want = _patch_colours(out, 3.0), _patch_colours(sdr_out, 3.0)
    for name in want:
        assert np.abs(got[name] - want[name]).max() < 8, f"{name}: {got[name]} against {want[name]}"


@pytest.mark.parametrize("transfer,primaries,matrix", [("arib-std-b67", "bt709", "bt709"), ("smpte2084", "smpte432", "bt2020nc")])
def test_hdr_footage_outside_bt2020_keeps_its_colours(tmp_path, transfer, primaries, matrix):
    """Assuming BT.2020 for these made red (216, 0, 0) and (211, 0, 30) against (188, 31, 29), with no error."""
    if not _hdr_filters_present():
        pytest.skip("this ffmpeg has no zscale or tonemap")
    sdr, hdr = tmp_path / "sdr.mp4", tmp_path / "hdr.mp4"
    _patch_source(sdr)
    _graded_to_hdr(sdr, hdr, transfer, primaries, matrix)
    info = probe(str(hdr))
    assert (info.color_transfer, info.color_primaries, info.color_space) == (transfer, primaries, matrix)
    out, sdr_out = tmp_path / "out.mp4", tmp_path / "sdr_out.mp4"
    render_moment(str(hdr), info, analyse(str(hdr), info), Moment(1.0, 7.0, kind="visual"), [], str(out))
    sdr_info = probe(str(sdr))
    render_moment(str(sdr), sdr_info, analyse(str(sdr), sdr_info), Moment(1.0, 7.0, kind="visual"), [], str(sdr_out))
    got, want = _patch_colours(out, 3.0), _patch_colours(sdr_out, 3.0)
    for name in want:
        assert np.abs(got[name] - want[name]).max() < 8, f"{name}: {got[name]} against {want[name]}"


def test_hdr_source_on_an_ffmpeg_without_the_filters_still_renders(tmp_path, monkeypatch):
    """Washed out, and the job warns, but a clip beats no clip."""
    from app.clipper import render as render_module
    if not _hdr_filters_present():
        pytest.skip("this ffmpeg cannot grade the source")
    sdr, hdr = tmp_path / "sdr.mp4", tmp_path / "hdr.mp4"
    _patch_source(sdr)
    _graded_to_hdr(sdr, hdr, "arib-std-b67")
    info = probe(str(hdr))
    assert info.is_hdr
    monkeypatch.setattr(render_module, "available_filters", lambda: frozenset())
    out = tmp_path / "out.mp4"
    plan = render_moment(str(hdr), info, analyse(str(hdr), info), Moment(1.0, 7.0, kind="visual"), [], str(out))
    assert not plan.tone_map
    _assert_valid(str(out), plan.duration)


def test_tone_map_ffmpeg_refuses_costs_the_colours_and_not_the_clip(tmp_path, monkeypatch):
    """A real refusal from the real zscale, through the whole job. bt2020c is on the list only for this test."""
    from app.clipper import render as render_module
    if not _hdr_filters_present():
        pytest.skip("this ffmpeg cannot grade the source")
    sdr, hdr = tmp_path / "sdr.mp4", tmp_path / "hdr.mp4"
    _patch_source(sdr, seconds=20)
    _graded_to_hdr(sdr, hdr, "arib-std-b67")
    monkeypatch.setattr(settings, "content_dir", str(tmp_path))
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    monkeypatch.setattr(ai, "ask", lambda *a, **k: None)
    monkeypatch.setattr(render_module, "_HDR_MATRICES", {"bt2020c"})
    monkeypatch.setattr(job, "probe", lambda path: replace(probe(path), color_space="bt2020c"))
    result = job.clip_source(SourceVideo(path=str(hdr), title="Film", source="local", source_id="e2e-refused-map", url="x"), count=1)
    assert result["ok"] and any("washed out" in w for w in result["warnings"]), result
    _assert_valid(result["clips"][0]["path"], result["clips"][0]["duration"])


def test_hdr_speech_clip_with_captions_and_stock_matches_the_same_edit_in_sdr(tmp_path):
    """The full graph, not just framing: the map must leave captions, the stock shot, the shake and the sound alone."""
    if not _hdr_filters_present():
        pytest.skip("this ffmpeg has no zscale or tonemap")
    sdr, hdr = tmp_path / "sdr.mp4", tmp_path / "hdr.mp4"
    _patch_source(sdr, seconds=14)
    _graded_to_hdr(sdr, hdr, "arib-std-b67")
    stock = tmp_path / "stock.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x3070B0:s=1920x1080:r=25:d=6",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(stock)], check=True, capture_output=True)
    words = [Word("word", 1.0 + i * 0.4, 1.35 + i * 0.4, 0.99) for i in range(25)]

    def rendered(path):
        info = probe(str(path))
        edit = EditPlan(words=words, segments=timeline.edit_segments(words, list(range(25)), 0.12), speed=1.12,
                        cutaways=[Cutaway(words[8].start, 2.0, "rain", StockClip("1", str(stock), 6.0, offset=0.4))],
                        beats=[Beat(words[16].start, "", PUNCH)])
        out = tmp_path / f"{path.stem}_out.mp4"
        plan = render_moment(str(path), info, analyse(str(path), info), Moment(1.0, 11.0, kind="speech"), words, str(out), edit=edit)
        _assert_valid(str(out), plan.duration)
        assert plan.has_graphics and plan.has_sfx
        return edit, plan, out

    edit, plan, out = rendered(hdr)
    assert plan.tone_map
    _edit, sdr_plan, sdr_out = rendered(sdr)
    assert not sdr_plan.tone_map and plan.duration == sdr_plan.duration

    def still(path, at):
        raw = read_ffmpeg(["-ss", f"{at:.3f}", "-i", str(path), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
        return np.frombuffer(raw, np.uint8).reshape(1920, 1080, 3).astype(float)

    shot_at = edit.to_output(words[8].start) + 1.0
    shot = still(out, shot_at)
    assert np.abs(shot[300:900].mean(axis=(0, 1)) - (0x30, 0x70, 0xB0)).max() < 12, "the stock shot, which was never HDR, keeps its colour"
    for at in (shot_at, edit.to_output(words[3].start), edit.to_output(words[16].start) + 0.1, edit.to_output(words[22].start)):
        difference = np.abs(still(out, at) - still(sdr_out, at))
        assert difference.mean() < 1.5 and np.percentile(difference, 99) < 10, f"at {at:.2f}s: {difference.mean():.2f}, {np.percentile(difference, 99):.0f}"
    # Below the patches the picture is plain mid gray, so white here can only be a caption.
    assert (still(out, edit.to_output(words[22].start))[1000:1500].min(axis=2) > 235).sum() > 500


# 10-bit VP9, which can store an odd height in 4:2:0, where H.264 and HEVC cannot.
_VP9 = ["-c:v", "libvpx-vp9", "-profile:v", "2", "-crf", "12", "-b:v", "0", "-cpu-used", "8", "-deadline", "realtime", "-c:a", "libopus"]


def _hdr_tags(transfer):
    return f"setparams=color_primaries=bt2020:color_trc={transfer}:colorspace=bt2020nc:range=tv"


@pytest.mark.parametrize("transfer", ["arib-std-b67", "smpte2084"])
def test_hdr_footage_with_an_odd_height_is_still_mapped(tmp_path, transfer):
    """zscale refuses an odd height in 4:2:0, which lost every clip of the file, after the AI and the stock search were paid for."""
    if not _hdr_filters_present():
        pytest.skip("this ffmpeg has no zscale or tonemap")
    sdr, hdr = tmp_path / "sdr.mp4", tmp_path / "hdr.webm"
    _patch_source(sdr)
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(sdr), "-vf",
                    "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv,zscale=t=linear:npl=203,"
                    f"format=gbrpf32le,zscale=p=bt2020:t={transfer}:m=bt2020nc:r=limited:npl=203,format=yuv444p10le,"
                    f"crop=iw:ih-1:0:0,format=yuv420p10le,{_hdr_tags(transfer)}", *_VP9, str(hdr)], check=True, capture_output=True)
    stream = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=height", "-of", "csv=p=0", str(hdr)],
                            capture_output=True, text=True).stdout.strip()
    assert stream == "1919"
    info = probe(str(hdr))
    assert info.is_hdr
    out, sdr_out = tmp_path / "out.mp4", tmp_path / "sdr_out.mp4"
    plan = render_moment(str(hdr), info, analyse(str(hdr), info), Moment(1.0, 7.0, kind="visual"), [], str(out))
    assert plan.tone_map
    _assert_valid(str(out), plan.duration)
    sdr_info = probe(str(sdr))
    render_moment(str(sdr), sdr_info, analyse(str(sdr), sdr_info), Moment(1.0, 7.0, kind="visual"), [], str(sdr_out))
    got, want = _patch_colours(out, 3.0), _patch_colours(sdr_out, 3.0)
    for name in want:
        assert np.abs(got[name] - want[name]).max() < 8, f"{name}: {got[name]} against {want[name]}"


@pytest.mark.parametrize("hdr", [True, False], ids=["hdr", "sdr"])
def test_odd_height_fits_the_side_crop(tmp_path, hdr):
    """The crop takes its height from probe, so probe and the graph must agree on the even one."""
    source = tmp_path / "wide.webm"
    tags = f",{_hdr_tags('arib-std-b67')}" if hdr else ""
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x808080:s=2000x1000:r=30:d=8",
                    "-f", "lavfi", "-i", "sine=frequency=300:duration=8", "-vf", f"scale=1920:803,setsar=1,format=yuv420p10le{tags}",
                    *_VP9, str(source)], check=True, capture_output=True)
    stream = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=height", "-of", "csv=p=0", str(source)],
                            capture_output=True, text=True).stdout.strip()
    assert stream == "803"
    info = probe(str(source))
    assert info.is_hdr is hdr
    if hdr and not _hdr_filters_present():
        pytest.skip("this ffmpeg has no zscale or tonemap")
    out = tmp_path / "out.mp4"
    plan = render_moment(str(source), info, analyse(str(source), info), Moment(1.0, 7.0, kind="visual"), [], str(out))
    assert plan.crop_width < info.width and not plan.use_blur_fill
    _assert_valid(str(out), plan.duration)


def test_highlights_above_sdr_white_keep_their_detail(tmp_path):
    """The reason to map rather than clip: three highlights must stay three different brightnesses."""
    if not _hdr_filters_present():
        pytest.skip("this ffmpeg has no zscale or tonemap")
    source = tmp_path / "bright.mp4"
    # 10-bit HLG code values for about 1000, 500 and 203 nits, the last being reference white.
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=black:s=1080x1920:r=30:d=6",
                    "-vf", "format=yuv420p10le,geq=lum='if(lt(Y,640),940,if(lt(Y,1280),852,721))':cb=512:cr=512,"
                           "setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc:range=tv",
                    "-c:v", "libx264", "-profile:v", "high10", "-preset", "ultrafast", "-qp", "4", str(source)],
                   check=True, capture_output=True)
    info = probe(str(source))
    assert info.is_hdr
    out = tmp_path / "out.mp4"
    render_moment(str(source), info, analyse(str(source), info), Moment(1.0, 5.0, kind="visual"), [], str(out))
    raw = read_ffmpeg(["-ss", "3", "-i", str(out), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"])
    frame = np.frombuffer(raw, np.uint8).reshape(1920, 1080)
    peak, bright, white = frame[100:500, 300:800].mean(), frame[760:1160, 300:800].mean(), frame[1400:1800, 300:800].mean()
    assert peak >= 252 and 240 < bright < peak - 2 and 215 < white < bright - 5, (peak, bright, white)


def _end_levels(path):
    """dBFS of each of the last five 20ms windows, oldest first, and of the seconds before them."""
    audio = np.frombuffer(read_ffmpeg(["-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", "48000", "-f", "f32le", "-"]), np.float32)
    def level(piece):
        return 20 * np.log10(np.sqrt((piece ** 2).mean()) + 1e-9)
    return [level(audio[-960 * i: -960 * (i - 1) or None]) for i in range(5, 0, -1)], level(audio[-48000 * 3:-48000])


def _tone_source(path, seconds=20):
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", f"color=c=gray:s=540x960:r=30:d={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)],
                   check=True, capture_output=True)


def _assert_fades_out(path):
    levels, body = _end_levels(path)
    assert all(later < earlier for earlier, later in zip(levels, levels[1:])), levels
    assert levels[-1] < body - 20, f"{levels} against {body}"


def test_visual_clip_fades_out_at_the_end(tmp_path):
    source = tmp_path / "tone.mp4"
    _tone_source(source)
    info = probe(str(source))
    out = tmp_path / "out.mp4"
    plan = render_moment(str(source), info, analyse(str(source), info), Moment(2.0, 18.0, kind="visual"), [], str(out))
    _assert_valid(str(out), plan.duration)
    _assert_fades_out(out)
    audio = np.frombuffer(read_ffmpeg(["-i", str(out), "-map", "0:a:0", "-ac", "1", "-ar", "48000", "-f", "f32le", "-"]), np.float32)
    half = audio[-int(48000 * 0.27):-int(48000 * 0.23)]
    _levels, body = _end_levels(out)
    assert 20 * np.log10(np.sqrt((half ** 2).mean())) > body - 12, "half way through a long fade it is still audible"


def test_speech_clip_ends_on_a_finished_word_and_fades(tmp_path, monkeypatch):
    monkeypatch.setattr(ai, "ask", lambda *a, **k: None)
    source = tmp_path / "tone.mp4"
    _tone_source(source)
    info = probe(str(source))
    words = [Word("word.", 1.0 + i * 0.4, 1.35 + i * 0.4, 0.99) for i in range(30)]
    moment = Moment(1.0, words[-1].end + 0.1, kind="speech")
    edit = build_edit(moment, words, source_end=info.duration)
    out = tmp_path / "out.mp4"
    plan = render_moment(str(source), info, analyse(str(source), info), moment, words, str(out), edit=edit)
    _assert_valid(str(out), plan.duration)
    _assert_fades_out(out)
    after_last_word = plan.duration - edit.to_output(words[-1].end)
    assert 0.2 < after_last_word < 0.3, "room to ring out, with the fade after the word has finished"


def test_last_word_with_no_room_after_it_keeps_its_level_until_it_ends(tmp_path, monkeypatch):
    """Real transcripts: over half of sentence ends have the next word starting right as the last one stops."""
    monkeypatch.setattr(ai, "ask", lambda *a, **k: None)
    monkeypatch.setattr(settings, "clip_sfx", False)
    source = tmp_path / "tone.mp4"
    _tone_source(source)
    info = probe(str(source))
    words = [Word("word.", round(1.0 + i * 0.4, 2), round(1.4 + i * 0.4, 2), 0.99) for i in range(31)]
    moment = Moment(1.0, words[29].end, kind="speech")
    edit = build_edit(moment, words, source_end=info.duration)
    assert edit.words[-1] is words[29] and edit.segments[-1][1] == pytest.approx(words[30].start, abs=1 / 30)
    out = tmp_path / "out.mp4"
    plan = render_moment(str(source), info, analyse(str(source), info), moment, words, str(out), edit=edit)
    _assert_valid(str(out), plan.duration)
    levels, body = _end_levels(out)
    assert all(abs(level - body) < 1 for level in levels[:3]), f"{levels} against {body}: the word is at full level"
    assert levels[-1] < body - 4, f"{levels} against {body}: the edge is still taken off"


def test_the_next_sentence_is_not_heard_at_the_end_of_a_clip(tmp_path, monkeypatch):
    """Its first sound comes before its reported start: the last word ends at 12.94, and the tone returns at 13.0."""
    monkeypatch.setattr(ai, "ask", lambda *a, **k: None)
    monkeypatch.setattr(settings, "clip_sfx", False)
    source = tmp_path / "tone.mov"  # PCM, as AAC would smear sound into the silence being measured
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=gray:s=540x960:r=30:d=16",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=16",
                    "-af", "volume='if(between(t,12.94,13.0),0,1)':eval=frame",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", str(source)],
                   check=True, capture_output=True)
    info = probe(str(source))
    words = [Word("word.", round(1.0 + i * 0.4, 2), round(1.34 + i * 0.4, 2), 0.99) for i in range(30)]
    words[-1] = Word("end.", words[-1].start, 12.94, 0.99)
    words.append(Word("next", 13.06, 13.4, 0.99))
    moment = Moment(1.0, 13.04, kind="speech")
    edit = build_edit(moment, words, source_end=info.duration)
    assert edit.words[-1].text == "end."
    out = tmp_path / "out.mp4"
    plan = render_moment(str(source), info, analyse(str(source), info), moment, words, str(out), edit=edit)
    _assert_valid(str(out), plan.duration)
    levels, body = _end_levels(out)
    assert max(levels[-2:]) < body - 25, f"{levels} against {body}"


def _source_with_a_cut(path, cut_at):
    """A dark shot that cuts to a bright one, so a frame of the next shot cannot be missed."""
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=0x202020:s=1080x1920:r=30:d={cut_at:.3f}",
                    "-f", "lavfi", "-i", "color=c=0xE0E0E0:s=1080x1920:r=30:d=8", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=40",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v]", "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)], check=True, capture_output=True)


@pytest.mark.parametrize("after_word", [0.11, 0.15, 0.22, 0.28])
def test_room_after_the_last_word_shows_no_frame_of_the_next_shot(tmp_path, monkeypatch, after_word):
    """Just before a Short loops, a few frames of another shot read as a mistake. Offsets span the scan's 4 fps grid."""
    monkeypatch.setattr(ai, "ask", lambda *a, **k: None)
    source = tmp_path / "cut.mp4"
    words = [Word("word.", round(1.0 + i * 0.4, 2), round(1.35 + i * 0.4, 2), 0.99) for i in range(30)]
    last_end = words[-1].end
    _source_with_a_cut(source, last_end + after_word)
    info = probe(str(source))
    signals = analyse(str(source), info)
    moment = Moment(1.0, last_end + 0.1, kind="speech")
    edit = build_edit(moment, words + [Word("next", last_end + 0.9, last_end + 1.2, 0.99)], source_end=info.duration,
                      next_shot_after=signals.next_shot_after)
    out = tmp_path / "out.mp4"
    plan = render_moment(str(source), info, signals, moment, words, str(out), edit=edit)
    _assert_valid(str(out), plan.duration)
    frames = _still_frames(out)
    assert frames[:, 300:500].mean(axis=(1, 2)).max() < 100, "the talk's own dark shot, right up to the last frame"


@pytest.mark.parametrize("after_word", [0.11, 0.15, 0.20, 0.26])
def test_room_after_the_last_kept_word_shows_no_frame_of_the_next_shot(tmp_path, monkeypatch, after_word):
    """The prompt asks for about 28s, so the AI often drops closing sentences, and a cut can sit in the pause before them."""
    monkeypatch.setattr(settings, "clip_sfx", False)
    source = tmp_path / "cut.mp4"
    words = []
    now = 1.0
    for sentence in range(7):
        words += [Word(text, round(now + i * 0.4, 2), round(now + i * 0.4 + 0.3, 2), 0.99)
                  for i, text in enumerate(("Start", "alpha", "bravo", "charlie", "delta", "end."))]
        now += 2.4 + (0.5 if sentence == 5 else 0.0)
    last_kept = words[35].end
    assert words[36].start - last_kept == pytest.approx(0.6, abs=0.01)
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"keep": list(range(6)), "beats": [], "broll": []})
    _source_with_a_cut(source, last_kept + after_word)
    info = probe(str(source))
    signals = analyse(str(source), info)
    moment = Moment(0.94, words[-1].end + 0.1, kind="speech")
    edit = build_edit(moment, words, source_end=info.duration, next_shot_after=signals.next_shot_after)
    assert edit.words[-1].end == last_kept
    out = tmp_path / "out.mp4"
    plan = render_moment(str(source), info, signals, moment, words, str(out), edit=edit)
    _assert_valid(str(out), plan.duration)
    frames = _still_frames(out)
    assert frames[:, 300:500].mean(axis=(1, 2)).max() < 100, "the talk's own dark shot, right up to the last frame"


def test_black_bars_baked_into_stock_footage_do_not_reach_the_frame(tmp_path, monkeypatch):
    """A letterboxed file, through the real check and the real render."""
    from app.clipper import broll
    source = tmp_path / "talk.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=white:s=1280x720:r=30:d=14", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(source)], check=True, capture_output=True)
    stock = tmp_path / "letterboxed.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=0xB0B0B0:s=1920x1080:r=25:d=6",
                    "-vf", "drawbox=x=0:y=0:w=iw:h=40:color=black:t=fill,drawbox=x=0:y=1040:w=iw:h=40:color=black:t=fill",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(stock)], check=True, capture_output=True)
    top, bottom = broll._black_bars(str(stock), 2.0)
    assert top == pytest.approx(40 / 1080, abs=0.006) and bottom == pytest.approx(40 / 1080, abs=0.006)
    info = probe(str(source))
    words = [Word("word", 1.0 + i * 0.4, 1.35 + i * 0.4, 0.99) for i in range(25)]
    clip = StockClip("pixabay-1", str(stock), 6.0, offset=0.4, provider="Pixabay", bars=(top, bottom))
    edit = EditPlan(words=words, segments=timeline.edit_segments(words, list(range(25)), 0.12), speed=1.0,
                    cutaways=[Cutaway(words[8].start, 2.0, "rain", clip)])
    out = tmp_path / "out.mp4"
    render_moment(str(source), info, analyse(str(source), info), Moment(1.0, 11.0, kind="speech"), words, str(out), edit=edit)
    frame = _still_frames(out)[int((edit.to_output(words[8].start) + 1.0) * 30)]
    assert frame[12:60].mean(axis=1).min() > 150, "no bar at the top, below the progress bar"
    assert frame[-60:].mean(axis=1).min() > 150, "no bar at the bottom"


_TINY_STARS = ",".join(f"drawbox=x={x}:y={y}:w=3:h=3:color=white:t=fill" for x, y in [(100, 20), (500, 90), (900, 40), (300, 180), (700, 240)])


@pytest.mark.parametrize("size,sky", [
    ("1920x1080", _TINY_STARS),
    ("1080x1920", _TINY_STARS),
    ("3840x2160", _TINY_STARS),
    ("1080x1920", "drawbox=x=0:y=0:w=iw:h=268:color=0x141414:t=fill"),
], ids=["stars", "portrait-stars", "4k-stars", "dim-sky"])
def test_stock_footage_that_is_dark_at_the_top_keeps_all_of_it(tmp_path, size, sky):
    """A night sky is picture. It has a few small stars, or a dim glow, so it is not black right across."""
    from app.clipper import broll
    stock = tmp_path / "night.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=0x909090:s={size}:r=25:d=6",
                    "-vf", f"drawbox=x=0:y=0:w=iw:h=268:color=black:t=fill,{sky}", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(stock)], check=True, capture_output=True)
    assert broll._black_bars(str(stock), 2.0)[0] < 0.03


def test_a_band_that_stays_black_throughout_cannot_be_told_from_a_bar(tmp_path):
    """The check's known limit, kept visible. It costs a slightly tighter shot, and only below the share limit."""
    from app.clipper import broll
    stock = tmp_path / "band.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x909090:s=1080x1920:r=25:d=6",
                    "-vf", "drawbox=x=0:y=0:w=iw:h=192:color=black:t=fill", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(stock)], check=True, capture_output=True)
    assert broll._black_bars(str(stock), 2.0)[0] == pytest.approx(0.1, abs=0.006)


def test_a_punch_on_stock_footage_shakes_it_and_shows_no_edge(tmp_path):
    """A black talk under a light stock clip: any black at the edge is the talk showing through."""
    source = tmp_path / "talk.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=black:s=1280x720:r=30:d=14", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(source)], check=True, capture_output=True)
    stock = tmp_path / "stock.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=0xC8C8C8:s=1080x1920:r=30:d=6",
                    "-vf", "drawbox=x=500:y=920:w=80:h=80:color=black:t=fill", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(stock)], check=True, capture_output=True)
    info = probe(str(source))
    words = [Word("word", 1.0 + i * 0.4, 1.35 + i * 0.4, 0.99) for i in range(25)]
    clip = StockClip("1", str(stock), 6.0, offset=0.4)
    edit = EditPlan(words=words, segments=timeline.edit_segments(words, list(range(25)), 0.12), speed=1.0,
                    cutaways=[Cutaway(words[8].start, 3.0, "rain", clip)], beats=[Beat(words[10].start, "", PUNCH)])
    out = tmp_path / "out.mp4"
    render_moment(str(source), info, analyse(str(source), info), Moment(1.0, 11.0, kind="speech"), words, str(out), edit=edit)
    frames = _still_frames(out)
    when = round(edit.to_output(words[10].start) * 30)

    def box_centre(frame):
        ys, xs = np.nonzero(frame[700:1140] < 80)
        return xs.mean(), ys.mean() + 700

    # Past the flash, which lasts about three frames, and inside the 0.25s shake.
    shaken = [box_centre(frame) for frame in frames[when + 3:when + 7]]
    still = box_centre(frames[when - 6])
    assert max(abs(x - still[0]) for x, _y in shaken) > 4, "the shot moves with the punch"
    assert box_centre(frames[when + 20]) == pytest.approx(still, abs=1), "and settles again"
    assert still == pytest.approx((539.5, 959.5), abs=2), "centred, and not visibly reframed by the margin"
    for frame in frames[when:when + 8]:
        assert frame[20:, :2].min() > 100 and frame[20:, -2:].min() > 100, "no edge at the sides"
        assert frame[12:14].min() > 100 and frame[-2:].min() > 100, "no edge at top or bottom"


def test_edit_works_without_any_audio(tmp_path):
    source = _make(tmp_path / "silent.mp4", audio=False)
    info = probe(source)
    words = [Word("word", 2.0 + i * 0.5, 2.4 + i * 0.5, 0.99) for i in range(30)]
    edit = EditPlan(words=words, segments=timeline.edit_segments(words, list(range(30)), 0.12), speed=1.12)
    out = tmp_path / "out.mp4"
    plan = render_moment(source, info, analyse(source, info), Moment(2.0, 17.0, kind="speech"), words, str(out), edit=edit)
    assert not plan.has_sfx
    _assert_valid(str(out), plan.duration, audio=False)


def test_audio_stays_locked_to_video_after_jump_cuts(tmp_path):
    """A white flash and a beep at the same instant must still coincide afterwards."""
    source = tmp_path / "flash.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "color=c=black:s=1280x720:r=25:d=45",
         "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=45",
         "-filter_complex",
         "[0:v]drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='lt(mod(t,2),0.2)'[v];"
         "[1:a]volume='if(lt(mod(t,2),0.2),1,0)':eval=frame[a]",
         "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast",
         "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)],
        check=True, capture_output=True,
    )
    info = probe(str(source))
    words, now = [], 4.05
    while now < 36:
        words.append(Word("word", now, now + 0.5, 0.99))
        now += 0.6
        if len(words) % 5 == 0:
            now += 1.1  # a pause long enough to be cut out
    out = tmp_path / "out.mp4"
    plan = render_moment(str(source), info, analyse(str(source), info),
                         Moment(4.0, 36.0, kind="speech"), words, str(out))
    assert len(plan.segments) > 4

    video = np.frombuffer(read_ffmpeg(["-i", str(out), "-map", "0:v:0", "-vf", "scale=32:18,format=gray",
                                       "-f", "rawvideo", "-"]), np.uint8).reshape(-1, 18, 32).mean((1, 2))
    audio = np.frombuffer(read_ffmpeg(["-i", str(out), "-map", "0:a:0", "-ac", "1", "-ar", "8000",
                                       "-f", "s16le", "-"]), np.int16).astype(float)
    loud = np.sqrt(np.convolve(audio ** 2, np.ones(80) / 80, mode="same"))

    def onsets(values, threshold, rate):
        above = values > threshold
        return (np.flatnonzero(above[1:] & ~above[:-1]) + 1) / rate

    flashes, beeps = onsets(video, 128, 30), onsets(loud, loud.max() * 0.25, 8000)
    offsets = [beeps[np.argmin(np.abs(beeps - flash))] - flash for flash in flashes]
    close = [abs(offset) for offset in offsets if abs(offset) < 0.5]
    assert len(close) >= 5
    assert max(close) < 0.06
