"""Every caption style drawn by the real libass, in Latin and in Devanagari.

What only a render can show: that each look stays inside the band the framed layout gives captions, that karaoke
fills each word while it is said, that a box sits behind the spoken word alone, that words popping in never reflow
the line, and that the tags around a highlighted Devanagari word leave its shaping alone.
"""
import shutil
import subprocess

import numpy as np
import pytest

from app.clipper import caption_styles, captions
from app.clipper.media import probe, read_ffmpeg
from app.clipper.moments import Moment
from app.clipper.render import render_moment
from app.clipper.signals import analyse
from app.clipper.transcribe import Word
from app.config import settings

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg/ffprobe not on PATH"),
]

_LATIN = {3: "Everybody wants something,", 4: "Everybody wants something good,"}
_DEVANAGARI = {3: "प्रधानमंत्री ने समझाया", 4: "प्रधानमंत्री ने सबको समझाया"}


def _font(script):
    from app.transformers.fonts import devanagari_font, resolve_font

    font = devanagari_font() if script == "devanagari" else resolve_font()
    if not font:
        pytest.skip(f"no {script} font installed")
    return font


def _frames(tmp_path, ass_text, font, times, *, background="black"):
    """RGB frames of a 1080x1920 ``background`` with ``ass_text`` drawn by libass, one per time in ``times``."""
    fonts = tmp_path / "fonts"
    fonts.mkdir(exist_ok=True)
    shutil.copy(font, fonts)
    (tmp_path / "graphics.ass").write_text(ass_text, encoding="utf-8")
    out = []
    for when in times:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=c={background}:s=1080x1920:r=50:d=6",
                              "-vf", "ass=graphics.ass:fontsdir=fonts", "-ss", f"{when:.3f}", "-frames:v", "1",
                              "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, check=True).stdout
        out.append(np.frombuffer(raw, np.uint8).reshape(1920, 1080, 3).astype(int))
    return out


def _ink(frame, threshold=40):
    return frame.max(axis=2) > threshold


def _yellow(frame):
    r, g, b = frame[..., 0], frame[..., 1], frame[..., 2]
    return (r > 190) & (g > 160) & (b < 110)


def _white(frame):
    return frame.min(axis=2) > 190


def _clusters(columns, gap=6):
    """Runs of inked columns (words, on one line), as (first, last) pairs, separated by at least ``gap`` blank ones."""
    xs = np.flatnonzero(columns)
    if not len(xs):
        return []
    runs, start = [], xs[0]
    for a, b in zip(xs, xs[1:]):
        if b - a > gap:
            runs.append((start, a))
            start = b
    runs.append((start, xs[-1]))
    return runs


def _two_line_words(style, script):
    """A group of the style's own size that really runs to two lines, timed half a second a word."""
    pool = _DEVANAGARI if script == "devanagari" else _LATIN
    text = pool[min(4, max(3, style.max_words))]
    tokens = text.split()[:style.max_words]
    shown = [t.upper() if style.uppercase else t for t in tokens]
    assert len(captions._line_breaks(shown, style.line_chars)) == 2, f"{style.name}: the sample must take two lines"
    return [Word(t, 0.5 + i * 0.5, 0.95 + i * 0.5, 0.99) for i, t in enumerate(tokens)]


@pytest.mark.parametrize("script", ["latin", "devanagari"])
@pytest.mark.parametrize("name", caption_styles.NAMES)
def test_every_style_stays_inside_the_framed_caption_band(tmp_path, name, script):
    """The reach measured for the default holds for every look, at the peak of its animation, over the fonts this
    machine renders with: captions never touch the picture above (16:9) or the credit below."""
    style = caption_styles.STYLES[name]
    font = _font(script)
    words = _two_line_words(style, script)
    layout = captions.framed_layout(608)
    family = captions.font_family(font)
    creator = "प्रधानमंत्री कार्यालय" if script == "devanagari" else "Jaypee gQy"
    # Every word at its pop peak (80ms in) and settled; the last word sits on the second line.
    times = [t for w in words for t in (w.start + 0.08, w.start + 0.3)]
    caption = _frames(tmp_path, captions.build_ass(words, "", 5.0, family, font, layout=layout, caption_style=name),
                      font, times)
    both = _frames(tmp_path, captions.build_ass(words, "", 5.0, family, font, creator=creator, layout=layout,
                                                caption_style=name), font, times[-1:])[0]
    rows = np.flatnonzero(np.any([_ink(f, 12).any(axis=1) for f in caption], axis=0))
    credit_rows = np.flatnonzero((np.abs(both - caption[-1]).max(axis=2) > 12).any(axis=1))
    assert len(rows) and len(credit_rows)
    assert rows.min() >= layout.caption_y - captions._CAPTION_REACH_UP, f"{name} reaches above its band"
    assert rows.max() <= layout.caption_y + captions._CAPTION_REACH_DOWN, f"{name} reaches below its band"
    assert credit_rows.min() >= rows.max() + 12, "the credit sits under the captions, clear of them"
    assert rows.min() >= (1920 - 608) // 2 + 608 + 16, "on a 16:9 picture the captions sit under it, not on it"
    columns = np.flatnonzero(np.any([_ink(f, 12).any(axis=0) for f in caption], axis=0))
    assert columns.min() >= 16 and columns.max() <= 1080 - 16, f"{name} runs off the side of the frame"


@pytest.mark.parametrize("script", ["latin", "devanagari"])
def test_karaoke_fills_each_word_while_it_is_said(tmp_path, script):
    font = _font(script)
    tokens = ["यह", "सच", "है"] if script == "devanagari" else ["ONE", "TWO", "SIX"]
    words = [Word(tokens[0], 0.5, 0.9), Word(tokens[1], 1.2, 1.6), Word(tokens[2], 1.9, 2.3)]
    ass = captions.build_ass(words, "", 5.0, captions.font_family(font), font, caption_style="karaoke")
    before, during, after = _frames(tmp_path, ass, font, [0.6, 1.8, 2.5])
    band = slice(1100, 1400)
    words_at = _clusters(_ink(after[band]).any(axis=0))
    assert len(words_at) == 3, f"three words on one line, got {words_at}"

    def share(frame, mask, word):
        a, b = words_at[word]
        region = frame[band, a:b + 1]
        inked = _ink(region)
        return (mask(region) & inked).sum() / max(1, inked.sum())

    assert share(before, _white, 0) > share(before, _yellow, 0), "a word is white until it is said"
    assert share(during, _yellow, 0) > 0.5 and share(during, _yellow, 1) > 0.5, "said words are filled"
    assert share(during, _white, 2) > 0.5 and share(during, _yellow, 2) < 0.05, "the next word waits in white"
    assert all(share(after, _yellow, i) > 0.5 for i in range(3))


@pytest.mark.parametrize("script", ["latin", "devanagari"])
def test_the_box_sits_behind_the_spoken_word_alone(tmp_path, script):
    font = _font(script)
    tokens = ["यह", "सच", "है"] if script == "devanagari" else ["ONE", "TWO", "SIX"]
    words = [Word(t, 0.5 + i * 0.6, 0.9 + i * 0.6) for i, t in enumerate(tokens)]
    ass = captions.build_ass(words, "", 5.0, captions.font_family(font), font, caption_style="boxed")
    frame = _frames(tmp_path, ass, font, [1.3])[0]
    line = _ink(frame).any(axis=0)
    yellow = _yellow(frame)
    box_cols = np.flatnonzero(yellow.sum(axis=0) > 20)
    assert len(box_cols), "the spoken word has a box"
    line_cols = np.flatnonzero(line)
    assert box_cols.max() - box_cols.min() < 0.6 * (line_cols.max() - line_cols.min()), "the box covers one word"
    rows = np.flatnonzero(yellow.sum(axis=1) > 20)
    box = frame[rows.min():rows.max() + 1, box_cols.min():box_cols.max() + 1]
    dark = box.max(axis=2) < 90
    assert dark.sum() > 200, "the spoken word is drawn in dark type on the box"
    # Opaque: every column of the box is solid yellow or dark type, no lighter seam where the runs meet.
    assert ((_yellow(box) | dark).mean(axis=0) > 0.85).all()


@pytest.mark.parametrize("script", ["latin", "devanagari"])
def test_pop_words_land_in_place_without_reflowing_the_line(tmp_path, script):
    font = _font(script)
    tokens = ["यह", "सच", "है"] if script == "devanagari" else ["ONE", "TWO", "SIX"]
    words = [Word(t, 0.5 + i * 0.6, 0.9 + i * 0.6) for i, t in enumerate(tokens)]
    ass = captions.build_ass(words, "", 5.0, captions.font_family(font), font, caption_style="pop")
    first, last = _frames(tmp_path, ass, font, [0.85, 2.05])
    first_words = _clusters(_ink(first).any(axis=0))
    last_words = _clusters(_ink(last).any(axis=0))
    assert len(first_words) == 1 and len(last_words) == 3, "words appear as they are said"
    assert abs(first_words[0][0] - last_words[0][0]) <= 2, "the first word does not move as the others arrive"


def _word_shapes(mask, gap=12):
    """Each word's ink, cropped to its own box, left to right."""
    shapes = []
    for a, b in _clusters(mask.any(axis=0), gap):
        part = mask[:, a:b + 1]
        rows = np.flatnonzero(part.any(axis=1))
        shapes.append(part[rows.min():rows.max() + 1])
    return shapes


def _iou(x, y):
    h, w = max(x.shape[0], y.shape[0]), max(x.shape[1], y.shape[1])
    a, b = np.zeros((h, w), bool), np.zeros((h, w), bool)
    a[:x.shape[0], :x.shape[1]] = x
    b[:y.shape[0], :y.shape[1]] = y
    return (a & b).sum() / max(1, (a | b).sum())


@pytest.mark.parametrize("name", caption_styles.NAMES)
def test_highlight_tags_leave_devanagari_shaping_intact(tmp_path, name):
    """While the second word is being said, the first word, drawn through the style's tags, has exactly the letter
    shapes of the same word drawn as plain text. A tag inside a word would split a conjunct or move an i-matra."""
    font = _font("devanagari")
    text = "प्रधानमंत्री किताब"  # conjuncts (प्र, न्त्र) and an i-matra (कि) either side of the highlight boundary
    words = [Word(t, 0.5 + i * 0.6, 0.9 + i * 0.6) for i, t in enumerate(text.split())]
    family = captions.font_family(font)
    styled = captions.build_ass(words, "", 5.0, family, font, caption_style=name)
    size = int(styled.split("\\fs", 1)[1].split("}", 1)[0].split("\\", 1)[0])
    head = "\n".join(line for line in styled.splitlines() if not line.startswith("Dialogue"))
    plain = f"{head}\nDialogue: 1,0:00:00.00,0:00:05.00,Caption,,0,0,0,,{{\\an5\\pos(540,1240)\\fs{size}}}{text}\n"
    when = words[1].start + 0.3  # the second word is spoken and settled
    drawn = _word_shapes(_ink(_frames(tmp_path, styled, font, [when])[0]))
    (tmp_path / "plain").mkdir()
    reference = _word_shapes(_ink(_frames(tmp_path / "plain", plain, font, [when])[0]))
    assert len(drawn) == len(reference) == 2
    overlap = _iou(drawn[0], reference[0])
    assert overlap > 0.95, f"{name}: the first word's shapes changed under the tags (IoU {overlap:.3f})"


def _speech_source(path, seconds=12):
    # A dark, even picture: anything bright in the caption band is the caption.
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=0x282c30:s=1280x720:r=25:d={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=220:duration={seconds}", "-c:v", "libx264", "-preset",
                    "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)], check=True, capture_output=True)
    return str(path)


@pytest.mark.parametrize("script", ["latin", "devanagari"])
@pytest.mark.parametrize("name", caption_styles.NAMES)
def test_a_clip_renders_in_every_caption_style(tmp_path, monkeypatch, name, script):
    if script == "devanagari":
        _font("devanagari")
    monkeypatch.setattr(settings, "clip_caption_style", name)
    monkeypatch.setattr(settings, "clip_layout", "framed")
    source = _speech_source(tmp_path / "talk.mp4")
    info = probe(source)
    text = ("हमने सिर्फ़ 30 दिनों में यह iPhone ऐप बनाया। सब ने कहा कि यह मुमकिन नहीं है।" if script == "devanagari"
            else "We built this in 30 days. Everybody said it couldn't be done.")
    words = [Word(t, 2.0 + i * 0.42, 2.0 + i * 0.42 + 0.34, 0.98) for i, t in enumerate(text.split())]
    moment = Moment(words[0].start, words[-1].end, kind="speech")
    out = tmp_path / "clip.mp4"
    plan = render_moment(source, info, analyse(source, info), moment, words, str(out), language="hi"
                         if script == "devanagari" else "en")
    assert probe(str(out)).duration > 3
    when = min(plan.duration - 0.2, 1.5)
    raw = read_ffmpeg(["-ss", f"{when:.2f}", "-i", str(out), "-frames:v", "1", "-vf",
                       f"crop=1080:240:0:{plan.picture_height and captions.framed_layout(plan.picture_height).caption_y - 120 or 1120}",
                       "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
    band = np.frombuffer(raw, np.uint8).reshape(240, 1080, 3).astype(int)
    assert (band.max(axis=2) > 200).sum() > 400, f"{name}: no caption drawn in the caption band"
