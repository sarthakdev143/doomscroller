"""The hook in a 1:1 frame stays in the band above the picture, the way the captions stay in the band under it.

Found by release-acceptance run 46354031232 (main_01_1x1): a 16:9 talk across a square frame starts at y=236, and the
hook, top-anchored at y=200 as on every feed canvas, ran two 72 px lines down to y=340, over the picture's top edge,
for the clip's first 2.5s. 9:16 is untouched (its layout must stay byte-for-byte what it was), and so is 4:5, where
the hook already fits above the picture.
"""
import re

import pytest

from app.clipper import canvas, captions
from app.transformers.fonts import resolve_font

GAP = canvas._HOOK_GAP
HOOK = "Why UV never reaches us"


def _framed(aspect: str, picture: int):
    target = canvas.get(aspect)
    top = (target.height - picture) // 2
    return target, top, target.text_layout(top, top + picture, framed=True)


def _hook(ass: str) -> tuple[int, int, int]:
    """(y, font size, lines) of the hook event."""
    match = re.search(r"Dialogue: 2,[^,]*,[^,]*,Hook,,0,0,0,,\{\\an8\\pos\(\d+,(\d+)\)\\fs(\d+)[^}]*\}(.*)", ass)
    assert match, ass
    return int(match.group(1)), int(match.group(2)), match.group(3).count("\\N") + 1


def _font() -> str:
    path = resolve_font("", HOOK)
    if not path:
        pytest.skip("no font to measure with")
    return path


@pytest.mark.parametrize("font", [None, "measured"])
@pytest.mark.parametrize("watermark,logo", [("", False), ("made with doomscroller", False), ("", True)])
def test_a_1x1_hook_stays_above_a_wide_picture(font, watermark, logo):
    target, top, layout = _framed("1:1", 608)  # the picture runs from y=236 to y=844
    font_path = _font() if font else None
    ass = captions.build_ass([], HOOK, 4.0, "Arial", font_path=font_path, layout=layout, watermark=watermark,
                             logo=logo)
    y, size, lines = _hook(ass)
    assert y - captions._HOOK_REACH_UP >= target.margin, "inside the title-safe margin"
    assert y + lines * size + captions._HOOK_REACH_DOWN <= top - GAP, "its box ends above the picture"
    assert size >= captions._MIN_HOOK_SIZE


def test_the_shipped_hook_no_longer_reaches_the_picture():
    # Before: anchored at 200, two lines of 72 px, so the box reached about y=344, 108 px into a picture at 236.
    _target, top, layout = _framed("1:1", 608)
    assert layout.hook_y + 2 * captions._HOOK_SIZE + captions._HOOK_REACH_DOWN > top
    y, size, lines = _hook(captions.build_ass([], "Why UV never reaches", 4.0, "Arial", layout=layout))
    assert y + lines * size + captions._HOOK_REACH_DOWN <= top - GAP


def test_a_thin_band_gets_one_smaller_line():
    target, top, layout = _framed("1:1", 810)  # a 4:3 source in 1:1: a 135 px band
    y, size, lines = _hook(captions.build_ass([], HOOK, 4.0, "Arial", font_path=_font(), layout=layout))
    assert lines == 1
    assert y + size + captions._HOOK_REACH_DOWN <= top - GAP


def test_4x5_keeps_the_hook_where_it_was():
    _target, _top, layout = _framed("4:5", 608)  # the picture starts at y=371: the hook already fits
    y, size, lines = _hook(captions.build_ass([], HOOK, 4.0, "Arial", layout=layout))
    assert (y, size) == (layout.hook_y, captions._HOOK_SIZE) and lines == 2


def test_9x16_is_unchanged():
    for picture in (608, 810, 1080):
        layout = captions.framed_layout(picture)
        assert layout.hook_bottom == 0 and layout.hook_top == 0
        assert canvas.get("9:16").text_layout(0, picture, framed=True).hook_bottom == 0
        before = captions._hook_event(HOOK, 4.0, None, layout.hook_y)
        assert before[0] in captions.build_ass([], HOOK, 4.0, "Arial", layout=layout)
    assert captions.Layout().hook_bottom == 0
    assert canvas.get("1:1").text_layout().hook_bottom == 0  # a feed canvas filled by the picture: no band
