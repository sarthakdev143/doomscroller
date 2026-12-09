"""The caption looks a clip can be rendered in, as data. ``captions.py`` turns one of these into ASS.

Every preset is a few numbers and a highlight mode, so a new look is a new entry here, not new render code. Each one
is held to the same envelope the default was measured in (``captions._CAPTION_REACH_UP/DOWN``): two lines at
``size * grow`` with ``outline + shadow`` of ink around them may reach no further than ``bold`` does, so every style
sits in the same safe band under the picture and above the credit, in Latin and in Devanagari. The slow render tier
re-measures that through libass for each style (``tests/test_caption_styles_render.py``).

Weight is never varied: the renderer copies one bold font file per script into libass's fonts folder and measures with
it, so ``Bold=0`` would pick some other face that nothing measured. The looks differ in case, size, colour, outline
and motion instead.

Highlight modes (how the word being spoken is shown):

- ``color``   the word turns the accent colour and grows (the original house look);
- ``reveal``  words already said are bright, the rest of the line waits dimmed;
- ``karaoke`` each word fills with the accent colour left to right over exactly the time it is spoken;
- ``pop``     words appear in place as they are said, each landing with a small overshoot;
- ``box``     the spoken word sits on a solid accent box, in dark type;
- ``accent``  numbers and the line's key word stay in the accent colour; the spoken word only grows a little.
- ``story``   (``STORY``, the motion Shorts' own) the line pops in, the spoken word turns the accent colour, the key
  words the caller names stay in ``key`` at ``grow``; sizes never change between words, so nothing reflows.

Colours are ASS ``&HAABBGGRR`` (alpha first, 00 opaque), as the Style line takes them.
"""
from __future__ import annotations

from dataclasses import dataclass

# ASS colours are blue-green-red. #FFE500, the brand yellow.
ACCENT = "&H0000E5FF"
WHITE = "&H00FFFFFF"
INK = "&H00111111"
BLACK = "&H00000000"


@dataclass(frozen=True)
class CaptionStyle:
    name: str
    label: str
    blurb: str
    highlight: str = "color"
    uppercase: bool = True
    size: int = 92
    # How the active word changes size: its peak scale (``pop`` overshoots to it and settles at 1.0).
    grow: float = 1.12
    max_words: int = 3
    # Per line, in visible characters (a Devanagari vowel sign or virama takes no column of its own).
    line_chars: int = 16
    primary: str = WHITE
    secondary: str = "&H000000FF"
    outline_colour: str = BLACK
    back_colour: str = "&H80000000"
    outline: int = 8
    shadow: int = 3
    accent: str = ACCENT
    # Soft edge on the outline (``\\blur``), 0 for a hard one.
    blur: int = 0
    # How dim words not yet said are drawn (``reveal``): an ASS alpha, 00 opaque, FF gone.
    waiting_alpha: str = "&HFF&"
    # ``box``: the type on the box, and how far the box reaches past the letters.
    box_text: str = INK
    box_pad: int = 0
    # Numbers and the line's strongest word drawn in the accent colour (``accent``).
    emphasis: bool = False
    # Milliseconds a caption group fades in on its first word; 0 for a hard cut.
    fade_in: int = 0
    # ``story``: the colour of the beat's key words (numbers, the punchline), drawn ``grow`` times larger.
    key: str = "&H003B5BFF"

    def line_ass_colour(self, colour: str) -> str:
        """A Style-line colour (``&HAABBGGRR``) as an inline override (``&HBBGGRR&``)."""
        return f"&H{colour[-6:]}&"


BOLD = CaptionStyle(
    name="bold", label="Bold", blurb="Heavy white capitals; the word being said turns yellow.",
)

MINIMAL = CaptionStyle(
    name="minimal", label="Minimal", blurb="Clean sentence case; each word brightens as it is said.",
    highlight="reveal", uppercase=False, size=80, grow=1.0, max_words=4, line_chars=20,
    outline=4, shadow=0, outline_colour="&H50000000", blur=4, waiting_alpha="&H9A&", fade_in=90,
)

KARAOKE = CaptionStyle(
    name="karaoke", label="Karaoke", blurb="Each word fills with yellow over exactly the time it is spoken.",
    highlight="karaoke", size=90, grow=1.0, outline=7, shadow=3,
)

POP = CaptionStyle(
    name="pop", label="Pop", blurb="Words land one at a time, each with a small bounce.",
    highlight="pop", size=96, grow=1.07, line_chars=14, outline=8, shadow=3,
)

BOXED = CaptionStyle(
    name="boxed", label="Boxed", blurb="The word being said sits on a solid yellow box.",
    highlight="box", size=86, grow=1.0, outline=7, shadow=2, box_pad=8,
)

TWOTONE = CaptionStyle(
    name="twotone", label="Two-tone", blurb="White sentence case; numbers and key words stay yellow.",
    highlight="accent", uppercase=False, size=88, grow=1.06, max_words=3, line_chars=17,
    outline=7, shadow=3, emphasis=True,
)

STYLES: dict[str, CaptionStyle] = {s.name: s for s in (BOLD, MINIMAL, KARAOKE, POP, BOXED, TWOTONE)}
# The animated story Shorts' look (app/motion), not a clipper option: one line of up to four words that pops in
# (a <=120 ms overshoot), the word being said in yellow, the beat's key words in a hot red-orange and a little larger.
STORY = CaptionStyle(
    name="story", label="Story", blurb="One popping line; the spoken word yellow, the key words red and larger.",
    highlight="story", uppercase=False, size=128, grow=1.12, max_words=4, line_chars=40, outline=9, shadow=5,
    back_colour="&H70000000", blur=1,
)
DEFAULT = BOLD.name
NAMES: tuple[str, ...] = tuple(STYLES)


def get(name: object) -> CaptionStyle:
    """The style called ``name``, or the default for anything unknown (an old manifest, a typo in a setting)."""
    if isinstance(name, CaptionStyle):
        return name
    return STYLES.get(str(name or "").strip().lower(), BOLD)


def catalogue() -> list[dict]:
    """What a picker shows: name, label and one line on the look, in display order."""
    return [{"name": s.name, "label": s.label, "blurb": s.blurb} for s in STYLES.values()]
