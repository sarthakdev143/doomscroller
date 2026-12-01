"""Captions in a 1:1 frame sit in the band under the picture, not on its edge, when there is no credit to make room for.

Found by the release acceptance run (karaoke Shorts of a 16:9 talk in 9:16 + 1:1): every 1:1 caption straddled the
picture's lower edge, because the feed layout keeps room under the captions for a "Credit:" line, and a SaaS clip never
draws one (the customer owns the footage). 9:16 is untouched: its layout must stay byte-for-byte what it was.
"""
import re

from app.clipper import canvas, captions
from app.clipper.transcribe import Word

REACH_UP, REACH_DOWN = captions._CAPTION_REACH_UP, captions._CAPTION_REACH_DOWN


def _framed(aspect: str, picture: int):
    target = canvas.get(aspect)
    top = (target.height - picture) // 2
    return target, top, top + picture, target.text_layout(top, top + picture, framed=True)


def _caption_ys(ass: str) -> set[int]:
    return {int(y) for y in re.findall(r"Dialogue: \d+,[^,]*,[^,]*,Caption,,0,0,0,,\{\\an5\\pos\(\d+,(\d+)\)", ass)}


def _words():
    return [Word(w, i * 0.4, i * 0.4 + 0.3, 1.0) for i, w in enumerate("why nobody tells you the real price".split())]


def test_a_1x1_frame_keeps_two_line_captions_off_a_wide_picture():
    target, top, bottom, layout = _framed("1:1", 608)  # a 16:9 talk across a square frame: y=236 to y=844
    y = layout.caption_alone_y
    assert y, "a 16:9 picture leaves room under it in 1:1"
    assert y - REACH_UP >= bottom, "a two-line caption's ink stays off the picture"
    assert y + REACH_DOWN <= target.height - 1 - target.margin // 2, "and inside half the title-safe margin"
    assert y > layout.caption_y  # lower than the place kept for captions with a credit under them


def test_build_ass_uses_the_band_only_without_a_credit():
    _target, _top, _bottom, layout = _framed("1:1", 608)
    alone = captions.build_ass(_words(), "", 4.0, "Arial", layout=layout)
    credited = captions.build_ass(_words(), "", 4.0, "Arial", layout=layout, creator="Ana")
    assert _caption_ys(alone) == {layout.caption_alone_y}
    assert _caption_ys(credited) == {layout.caption_y}
    assert f"\\pos(540,{layout.credit_y})" in credited  # the credit keeps its line under the captions


def test_a_band_too_thin_keeps_the_old_rule():
    _target, _top, _bottom, layout = _framed("1:1", 810)  # a 4:3 source in 1:1: a 135 px band
    assert layout.caption_alone_y == 0
    ass = captions.build_ass(_words(), "", 4.0, "Arial", layout=layout)
    assert _caption_ys(ass) == {layout.caption_y}


def test_9x16_is_unchanged():
    for picture in (608, 810, 1080):
        layout = captions.framed_layout(picture)
        assert layout.caption_alone_y == 0
        assert canvas.get("9:16").text_layout(0, picture, framed=True).caption_alone_y == 0
    plain = captions.build_ass(_words(), "", 4.0, "Arial", layout=captions.framed_layout(608))
    assert _caption_ys(plain) == {captions.framed_layout(608).caption_y}


def test_4x5_and_16x9_keep_their_places():
    _target, _top, _bottom, layout = _framed("4:5", 608)
    assert layout.caption_alone_y in (0, layout.caption_y)  # already in the band under the picture
    whole = canvas.get("16:9").text_layout()
    assert whole.caption_alone_y == 0
