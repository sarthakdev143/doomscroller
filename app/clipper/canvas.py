"""The frame a clip is rendered into: its size, and where text and overlays may sit on it.

9:16 is the Shorts / Reels / TikTok frame every clip used to be, and its numbers are the ones render.py and
captions.py always used: they keep text clear of the title, buttons and top bar those apps draw over the video, so
they are kept exactly (a 9:16 render is byte-for-byte what it was). The other three are feed frames: 1:1 and 4:5 for
the Instagram, Facebook and LinkedIn feeds, 16:9 for YouTube, X and LinkedIn landscape. A feed draws nothing over the
video itself (a player's controls sit along the bottom edge at most), so on those everything keeps to a title-safe
margin of 5% of the short side, and the top holds the brand slot and then the hook.

The canvas is read from ``settings.clip_aspect`` at call time, like every clipper option: a caller (the SaaS seam, a
re-render) applies it as an override around the render.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from app.config import settings

ASPECTS = ("9:16", "1:1", "4:5", "16:9")
DEFAULT_ASPECT = "9:16"
_ALIASES = {"9x16": "9:16", "916": "9:16", "vertical": "9:16", "portrait": "9:16",
            "1x1": "1:1", "square": "1:1", "4x5": "4:5", "16x9": "16:9", "landscape": "16:9", "wide": "16:9"}

# Feed frames: a title-safe margin, and the top stack (watermark line, brand slot, hook) laid out under it.
_FEED_MARGIN = 54
_FEED_WATERMARK_Y = 72      # a 36px line just inside the margin
_FEED_BRAND_Y = 134         # the logo box (88 tall) sits under the watermark line
_FEED_HOOK_Y = 200          # the hook's top edge, under the brand slot
_FEED_CAPTION_SHARE = 0.80  # captions centre on the lower fifth's top edge, clear of a player's controls
# How far a two-line caption and a one-line credit reach from their centres (captions._CAPTION_REACH_*).
_CAPTION_REACH_UP, _CAPTION_REACH_DOWN, _CREDIT_REACH = 100, 96, 22
_CAPTION_TO_CREDIT = _CAPTION_REACH_DOWN + 16 + _CREDIT_REACH
_PICTURE_GAP, _CREDIT_ALONE_GAP = 24, 34
# Clear space kept between the hook's box and the top edge of a framed picture.
_HOOK_GAP = 12
# A centred picture narrower than this share of a wider canvas is framed between side bands; a wider one fills the
# canvas instead (thin bars read as a mistake, and filling then loses less than a fifth of the picture's height).
PILLARBOX_BELOW = 0.80


@dataclass(frozen=True)
class Canvas:
    aspect: str
    width: int
    height: int

    @property
    def ratio(self) -> float:
        return self.width / self.height

    @property
    def shorts(self) -> bool:
        """The Shorts frame, with an app's title, buttons and top bar drawn over the video."""
        return self.aspect == "9:16"

    @property
    def landscape(self) -> bool:
        return self.width > self.height

    @property
    def short_side(self) -> int:
        return min(self.width, self.height)

    @property
    def margin(self) -> int:
        return 0 if self.shorts else _FEED_MARGIN

    # ---- render overlays (pixels on the canvas) -----------------------------------------------------

    @property
    def meme_width(self) -> int:
        if self.shorts:
            return 300
        return 340 if self.landscape else 260

    def meme_y(self, top: int, framed: bool, band_gap: int) -> str:
        """The y of a meme overlay as a filter expression (``h`` is the meme's own height)."""
        if self.shorts:
            return f"'max(120,{top - band_gap}-h)'" if framed else "230"
        if framed:
            return f"'max({self.margin},{top - _PICTURE_GAP}-h)'"
        return str(self.margin + 66)

    def brand_y(self, top: int, framed: bool) -> int:
        """Centre of the brand slot (the logo, or the handle), where the watermark line sits above."""
        if self.shorts:
            return max(160, top - 48) if framed else 175
        return _FEED_BRAND_Y

    @property
    def logo_top_y(self) -> int:
        return 120 if self.shorts else self.margin

    def logo_bottom_y(self, picture_bottom: Optional[int], inset: int) -> int:
        """The lower edge of a logo in a bottom corner: the picture's own corner when framed, else above what the app
        draws along the bottom (Shorts' title) or inside the margin."""
        if picture_bottom is not None:
            return picture_bottom - inset
        return 1530 if self.shorts else self.height - self.margin

    @property
    def logo_margin_x(self) -> int:
        return 40 if self.shorts else self.margin

    @property
    def logo_right_bottom_margin_x(self) -> int:
        """Bottom-right keeps clear of the like/comment/share column on Shorts; a feed has none."""
        return 140 if self.shorts else self.margin

    # ---- text layout (captions.Layout) --------------------------------------------------------------

    def text_layout(self, picture_top: int = 0, picture_bottom: int = 0, framed: bool = False):
        """Where captions, hook, credit, brand and beats go: around a picture letterboxed across the canvas when
        ``framed``, else over the full canvas (which is also where a picture framed between side bands puts them)."""
        from .captions import Layout, framed_layout

        if self.shorts:
            return framed_layout(picture_bottom - picture_top) if framed else Layout()
        lowest_credit = self.height - self.margin - _CREDIT_REACH
        lowest_caption = self.height - self.margin - _CAPTION_REACH_DOWN
        common = dict(width=self.width, height=self.height, top_y=_FEED_WATERMARK_Y, hook_y=_FEED_HOOK_Y,
                      brand_y=_FEED_BRAND_Y)
        if framed:
            caption_y = min(picture_bottom + _PICTURE_GAP + _CAPTION_REACH_UP, lowest_caption,
                            lowest_credit - _CAPTION_TO_CREDIT)
            # With no credit under them, captions only need their own room: as low as the band under the picture
            # allows, with a two-line caption's ink kept off the picture and inside half the title-safe margin (a feed
            # draws nothing over the bottom of the video). A band too thin for that (a 4:3 source in 1:1) keeps
            # caption_y.
            off_picture = picture_bottom + _CAPTION_REACH_UP
            lowest_alone = self.height - 1 - self.margin // 2 - _CAPTION_REACH_DOWN
            alone = (max(off_picture, min(picture_bottom + _PICTURE_GAP + _CAPTION_REACH_UP, lowest_alone))
                     if off_picture <= lowest_alone else 0)
            # The hook stays in the band above the picture, as the captions stay in the one below it: where its usual
            # place would reach the picture (a 16:9 source in 1:1), it is fitted into the band, over the brand line
            # for its 2.5s if it must (captions._hook_in_band). Where it already fits (4:5), it is drawn as before.
            return Layout(caption_y=caption_y, credit_y=caption_y + _CAPTION_TO_CREDIT,
                          beat_y=round(self.height * 0.4557),
                          credit_alone_y=min(picture_bottom + _CREDIT_ALONE_GAP, lowest_credit),
                          caption_alone_y=alone, hook_top=self.margin,
                          hook_bottom=max(0, picture_top - _HOOK_GAP), **common)
        caption_y = min(round(self.height * _FEED_CAPTION_SHARE), lowest_credit - _CAPTION_TO_CREDIT)
        return Layout(caption_y=caption_y, credit_y=caption_y + _CAPTION_TO_CREDIT,
                      beat_y=round(self.height * 0.375), **common)

    # ---- the shape a cutaway has on screen ----------------------------------------------------------

    def cutaway_shape(self, layout: str, source_ratio: float = 0.0) -> tuple[int, int]:
        """(across, down) of a stock shot as it plays: a full canvas is the canvas's own shape; the framed picture is
        the source's, which without ``source_ratio`` is taken to be a wide source (about 16:9). Framed, a source
        shaped like the canvas fills it, and one much taller sits between side bands in its own shape."""
        own = tuple(int(part) for part in self.aspect.split(":"))
        if layout != "framed":
            return own
        if not source_ratio or source_ratio <= 0:
            return (16, 9)
        if source_ratio > self.ratio + 0.03:
            return (16, 9) if source_ratio >= 1.5 else (round(source_ratio * 100), 100)
        if source_ratio < self.ratio - 0.03 and self.height * source_ratio < self.width * PILLARBOX_BELOW:
            return (9, 16) if abs(source_ratio - 0.5625) < 0.03 else (round(source_ratio * 100), 100)
        return own


CANVASES = {
    "9:16": Canvas("9:16", 1080, 1920),
    "1:1": Canvas("1:1", 1080, 1080),
    "4:5": Canvas("4:5", 1080, 1350),
    "16:9": Canvas("16:9", 1920, 1080),
}


def normalise(aspect: object) -> Optional[str]:
    """``aspect`` as one of :data:`ASPECTS`, or None when it is none of them."""
    text = str(aspect or "").strip().lower().replace(" ", "").replace("/", ":")
    text = _ALIASES.get(text, text)
    return text if text in CANVASES else None


def aspects(raw: object) -> tuple[str, ...]:
    """A caller's aspect choice (one value or several) as a tuple of known aspects without repeats, in the order
    given except that 9:16, when asked for, comes first: the first is the clip itself, the one the editor opens and
    the edit is made on, and the editor draws the 9:16 frame. Unknown values are dropped; nothing known means 9:16."""
    items: Iterable = [raw] if isinstance(raw, str) or raw is None else raw
    out: list[str] = []
    for item in items:
        known = normalise(item)
        if known and known not in out:
            out.append(known)
    if DEFAULT_ASPECT in out:
        out.remove(DEFAULT_ASPECT)
        out.insert(0, DEFAULT_ASPECT)
    return tuple(out) or (DEFAULT_ASPECT,)


def get(aspect: object) -> Canvas:
    return CANVASES[normalise(aspect) or DEFAULT_ASPECT]


def current() -> Canvas:
    """The canvas this render draws on (``settings.clip_aspect``)."""
    return get(getattr(settings, "clip_aspect", DEFAULT_ASPECT))


def stock_orientation(layout: Optional[str] = None) -> str:
    """The Pexels orientation that fits a cutaway on the current canvas: landscape, portrait or square.

    9:16 keeps asking for portrait clips in either layout, as it always has (its framed picture crops them to its
    own 16:9 shape, and the judge sees that crop); a feed canvas asks for the shape it will show."""
    if current().shorts:
        return "portrait"
    across, down = current().cutaway_shape(settings.clip_layout if layout is None else layout,
                                           float(getattr(settings, "clip_source_ratio", 0.0) or 0.0))
    if across > down:
        return "landscape"
    return "portrait" if across < down else "square"
