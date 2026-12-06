"""Caption and hook graphics, written as an ASS subtitle file.

ASS beats ``drawtext`` here for two reasons. The whole file is plain text outside
the filter graph, so an apostrophe in a transcript cannot break the graph. It can
also style and animate a single word, which is what word-by-word captions need.

The word captions come in several looks (``caption_styles.py``), all built the same way: words are grouped into
short lines, and every override tag sits *between* words, never inside one. A tag splits libass's shaping run, so
one inside a Devanagari word would break its conjuncts and draw an i-matra on the wrong side. Line length is counted
in visible characters (``visual_len``), because a Hindi word spends code points on vowel signs and viramas that take
no column of their own.

Every style's Encoding is -1: libass then takes each line's direction from its first letter, so an Urdu or Arabic line
reads right to left with its first word on the right, and an English word or a number inside it stays in place. With
Encoding 1 (left to right) libass laid such a line's words out backwards around any Latin word or highlight tag. Text
stays in spoken order everywhere here; libass alone orders it on screen.
"""
from __future__ import annotations

import logging
import math
import os
import re
import struct
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional, Sequence

from PIL import ImageFont

from app.transformers.ffmpeg_transformer import is_renderable
from app.transformers.fonts import script_of

from . import caption_styles
from .caption_styles import CaptionStyle
from .transcribe import Word

log = logging.getLogger(__name__)

_WIDTH, _HEIGHT = 1080, 1920
_HOOK_SECONDS = 2.5
_MAX_WORDS_PER_GROUP = 3
_MAX_CHARS_PER_LINE = 16
_MAX_GROUP_GAP_SEC = 0.5
_MAX_HOLD_SEC = 0.35
_CAPTION_SIZE, _CAPTION_PAD, _HIGHLIGHT_GROW = 92, 24, 1.12
_HOOK_SIZE, _HOOK_PAD = 72, 40
# How far the hook's yellow box reaches above its anchor (\an8: the text's top) and below its last line, measured
# on the 1:1 acceptance render (box 184-340 for two 72 px lines anchored at 200), and the least a hook kept inside a
# band is drawn at.
_HOOK_REACH_UP, _HOOK_REACH_DOWN = 18, 4
_MIN_HOOK_SIZE = 40
_MIN_FONT_SIZE = 24
_BEAT_SIZES = {"stat": 240, "card": 170}
_BEAT_PAD = 60
# Short lines let a graphic fill the width instead of shrinking to one long row.
_BEAT_LINE_CHARS = 10
_COUNT_STEPS = 10
_COUNT_SECONDS = 0.45
# Graphics never fill or dim the whole frame. A full-screen yellow card and a half-black dim behind
# every number read as random solid colour washes over the video (owner, Nov 2026), so beat text
# stands on its own thick outline instead, over the untouched picture.
# A whole quantity, so "40°C" and "$5 BILLION" count up. "B2B", "COVID-19", "24/7" and bare
# years stay still: counting them would show readings nobody said.
COUNTABLE = re.compile(r"^(?!(?:19|20)\d\d(?:\s|$))([$€£₹]?)(\d[\d,]*(?:\.\d+)?)((?:%|°[CF]?|[KMBX])?(?:\s+[^\d\s]+)*)$")
# ASS colours are &HBBGGRR.
_YELLOW = "&H00E5FF&"


_LOWEST_CAPTION_Y = 1440  # lower than this, a second line runs under the title Shorts draws
# Lower than this, the credit runs into the channel name and title Shorts draws over the bottom of the frame.
_LOWEST_CREDIT_Y = 1530
# How far a caption's ink reaches from its centre (\an5) when it runs to two lines: outline, shadow and the
# 112% highlighted word included. Measured through libass over Arial Bold and Nirmala UI Bold (Windows, where clips
# render) and DejaVu Sans Bold and Noto Sans Devanagari Bold 2.00x (Ubuntu, where CI renders); the slow render tier
# re-measures whatever the machine draws with. Devanagari's vowel signs reach highest (98 up, Ubuntu's Noto), a Latin
# comma and the shadow lowest (93 down, Arial), so each keeps a couple of pixels in hand.
_CAPTION_REACH_UP, _CAPTION_REACH_DOWN = 100, 96
# The same for the one-line credit at its own size (Devanagari 20 up, Latin descenders 19 down).
_CREDIT_REACH = 22
# Clear space from the picture's lower edge to a two-line caption, and from that caption to the credit.
_PICTURE_GAP, _CREDIT_GAP = 24, 16
# Centre to centre, so the credit sits just under the lowest a two-line caption reaches.
_CAPTION_TO_CREDIT = _CAPTION_REACH_DOWN + _CREDIT_GAP + _CREDIT_REACH
# A credit with no captions above it keeps its old place, just under the picture.
_CREDIT_ALONE_GAP = 34
_CREDIT_SIZE, _CREDIT_MIN_SIZE = 40, 30
# Centred steady text stays this far from each side, clear of the like/comment/share column Shorts draws on the right.
_STEADY_PAD = 140


@dataclass(frozen=True)
class Layout:
    """Where each kind of text sits on the canvas. Every y is the centre of that text."""

    caption_y: int = 1240
    hook_y: int = 250
    # Under the captions, above the title and buttons Shorts draws over the bottom of the frame.
    credit_y: int = 1480
    brand_y: int = 175
    beat_y: int = 720
    # Where the credit goes when the clip draws no captions; 0 means credit_y.
    credit_alone_y: int = 0
    # Where the captions go when the clip draws no credit under them (a SaaS clip never does: the customer owns the
    # footage); 0 means caption_y. Only feed canvases set it (app.clipper.canvas): there caption_y leaves room for a
    # credit, which in a 1:1 frame pushed the captions up over the picture's lower edge.
    caption_alone_y: int = 0
    # The band above a framed picture the hook must stay inside: the highest its box may start and the lowest it may
    # reach; 0 means no limit. Only feed canvases set it (app.clipper.canvas): a 16:9 picture across a 1:1 frame starts
    # at y=236, and the hook, top-anchored at 200, ran 120 px down over the picture for its first 2.5s.
    hook_top: int = 0
    hook_bottom: int = 0
    # The canvas the text is drawn on (app.clipper.canvas), and the highest a steady line (the watermark) may sit.
    width: int = _WIDTH
    height: int = _HEIGHT
    top_y: int = 110


def framed_layout(picture_height: int) -> Layout:
    """Text in the bands around a centred picture: captions directly under it, the credit under the captions.

    Below a 16:9 picture there is room for both. A taller one (3:2, 4:3, square) leaves too little, so the credit
    stays on its lowest safe line and the captions sit as low as a two-line caption can without touching it: only
    as much of the picture's lower edge is covered as that takes, never more than when the credit sat above them.
    """
    top = max(0, (_HEIGHT - picture_height) // 2)
    bottom = min(_HEIGHT, top + picture_height)
    caption_y = min(bottom + _PICTURE_GAP + _CAPTION_REACH_UP, _LOWEST_CAPTION_Y, _LOWEST_CREDIT_Y - _CAPTION_TO_CREDIT)
    return Layout(
        caption_y=caption_y,
        hook_y=max(200, top - 300),
        credit_y=caption_y + _CAPTION_TO_CREDIT,
        brand_y=max(160, top - 48),
        beat_y=_HEIGHT // 2 - 85,
        credit_alone_y=min(bottom + _CREDIT_ALONE_GAP, _LOWEST_CREDIT_Y),
    )


_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0e-\x1f\x7f-\x9f]")
_MAX_ASS_CENTIS = 9 * 360000 + 59 * 6000 + 59 * 100 + 99


def _clock(seconds: float) -> str:
    if not math.isfinite(seconds) or seconds <= 0:
        centis = 0
    else:
        centis = min(_MAX_ASS_CENTIS, int(round(seconds * 100)))
    return f"{centis // 360000}:{centis // 6000 % 60:02d}:{centis // 100 % 60:02d}.{centis % 100:02d}"


def _safe(text: str) -> str:
    """Strip what ASS would read as an override tag, control byte, or line break."""
    text = _CONTROL_CHARS.sub("", str(text or ""))
    text = text.replace("\\", "").replace("{", "(").replace("}", ")")
    return re.sub(r"[\s\u2028\u2029]+", " ", text).strip()


def _safe_style_token(raw: str, fallback: str = "Arial") -> str:
    """Keep Fontname and Style fields free of CSV delimiters, line breaks, and ASS tags."""
    first_line = re.split(r"[\r\n\u2028\u2029]", str(raw or ""), maxsplit=1)[0]
    cleaned = _safe(first_line).replace(",", "").replace(":", "").replace(";", "").strip()
    return cleaned or fallback


# Where a caption line ends with the sentence or clause: Latin marks, Devanagari's danda and double danda, the
# Arabic comma, question mark and Urdu full stop, and the Chinese and Japanese full stop, commas and marks.
_GROUP_STOPS = (".", "?", "!", ",", "।", "॥", "،", "؟", "۔", "。", "、", "，", "！", "？")
# Punctuation an engine can write as a token of its own (Whisper sometimes spaces a danda off its word). It belongs
# to the word before, so it never gets a caption, or a highlight, of its own.
_TRAILING_PUNCTUATION = frozenset(".,?!:;।॥…\"'”’)]،؛؟۔。、，！？：；」』）")
# Chinese and Japanese put no spaces between words: a line of theirs may break after one of these clause marks (never
# before a closing bracket), or between two of the speech-to-text engine's words.
_CLAUSE_BREAK = re.compile(r"(?<=[。、，！？：；])(?![」』）])")


def visual_len(text: str) -> int:
    """Columns ``text`` takes on a line: combining marks (a Devanagari vowel sign above or below, a virama, a nukta,
    an anusvara) and joiners take none, and a Chinese, Japanese or Korean character (East Asian wide) takes two. For
    Latin text this is just its length."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in str(text or "") if unicodedata.category(c) not in ("Mn", "Me", "Cf"))


def _unspaced(char: str) -> bool:
    """A Chinese or Japanese letter or mark: these scripts put no space between words."""
    return script_of(char) in ("han", "kana") or "\u3000" <= char <= "\u303f" or "\uff00" <= char <= "\uffef"


def join_words(tokens: Sequence[str]) -> str:
    """Words as one line: a space between them, except between two Chinese or Japanese ones. Override tags between
    words are skipped over when judging that."""
    line, last = "", ""
    for token in tokens:
        plain = re.sub(r"\{[^}]*\}", "", token)
        if line and not (last and plain and _unspaced(last) and _unspaced(plain[0])):
            line += " "
        line += token
        last = plain[-1] if plain else last
    return line


def caption_tokens(text: str) -> list[str]:
    """Where a line of text may break: between its space-separated words, and in Chinese or Japanese after a clause
    mark (``_CLAUSE_BREAK``). A run of Chinese or Japanese with no mark is never broken: that could split a word."""
    return [piece for word in str(text or "").split() for piece in _CLAUSE_BREAK.split(word) if piece]


def _normalised_words(words: Sequence[Word]) -> list[Word]:
    cleaned: list[Word] = []
    last_start = 0.0
    for word in words:
        if not _safe(word.text):
            continue
        stripped = str(word.text).strip()
        if cleaned and stripped and all(c in _TRAILING_PUNCTUATION for c in stripped):
            previous = cleaned[-1]
            end = word.end if math.isfinite(word.end) else previous.end
            cleaned[-1] = Word(previous.text + stripped, previous.start, max(previous.end, end), previous.confidence)
            continue
        raw_start = word.start if math.isfinite(word.start) and word.start > 0 else 0.0
        start = max(last_start, raw_start)
        raw_end = word.end if math.isfinite(word.end) else start
        end = max(start, raw_end)
        cleaned.append(Word(word.text, start, end, word.confidence))
        last_start = start
    return cleaned


def group_words(words: Sequence[Word], max_words: int = _MAX_WORDS_PER_GROUP,
                line_chars: int = _MAX_CHARS_PER_LINE) -> list[list[Word]]:
    groups: list[list[Word]] = []
    current: list[Word] = []
    for word in words:
        too_far = current and word.start - current[-1].end > _MAX_GROUP_GAP_SEC
        too_long = current and sum(visual_len(w.text) + 1 for w in current) + visual_len(word.text) > line_chars * 2
        if current and (too_far or too_long or len(current) >= max_words):
            groups.append(current)
            current = []
        current.append(word)
        if word.text.endswith(_GROUP_STOPS):
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return groups


def _line_breaks(tokens: list[str], line_chars: int = _MAX_CHARS_PER_LINE) -> list[str]:
    """Lay tokens onto at most two lines by inserting a hard break. Only ever between tokens: a word is never split."""
    plain = [re.sub(r"\{[^}]*\}", "", t) for t in tokens]
    if visual_len(join_words(plain)) <= line_chars:
        return [join_words(tokens)]
    best, best_diff = 1, 10 ** 6
    for split in range(1, len(tokens)):
        left = sum(visual_len(p) + 1 for p in plain[:split])
        right = sum(visual_len(p) + 1 for p in plain[split:])
        if abs(left - right) < best_diff:
            best, best_diff = split, abs(left - right)
    return [join_words(tokens[:best]), join_words(tokens[best:])]


@lru_cache(maxsize=4)
def _measuring_face(font_path: str):
    return ImageFont.truetype(font_path, 1000)


def _fitted_size(lines: Sequence[str], base: int, pad: int, grow: float, font_path: Optional[str]) -> int:
    """Largest size up to ``base`` at which the widest line stays inside the frame.

    Wrapping is off, so an over-long line would otherwise run off both edges. libass
    sizes a face by ascender plus descender, so that is the unit measured here.
    """
    if not font_path or not lines:
        return base
    try:
        face = _measuring_face(font_path)
    except OSError as exc:
        log.warning("could not measure font %s: %s", font_path, exc)
        return base
    height = sum(face.getmetrics())
    if height <= 0:
        return base
    widest = max(face.getlength(line) / height for line in lines)
    if widest <= 0:
        return base
    return max(min(base, _MIN_FONT_SIZE), min(base, int((_WIDTH - 2 * pad) / (widest * grow))))


# Words never given the accent in the ``accent`` style: they are long without carrying the line.
_PLAIN_WORDS = frozenset((
    "about", "actually", "already", "although", "another", "anything", "anyway", "basically", "because", "before",
    "between", "certainly", "different", "everybody", "everyone", "everything", "exactly", "honestly", "however",
    "literally", "obviously", "probably", "really", "somebody", "someone", "something", "sometimes", "through",
    "together", "whatever", "whenever", "without", "yourself", "themselves", "ourselves",
    "लेकिन", "क्योंकि", "इसलिए", "जैसे", "वैसे", "उन्होंने", "हमारे", "तुम्हारे", "आपका", "आपकी", "आपके", "मतलब",
))
_CURRENCY_OR_SHARE = frozenset("$€£₹%")


def _scale(grow: float) -> int:
    return int(round(grow * 100))


def _emphasised(texts: Sequence[str]) -> set[int]:
    """Which words of a caption line the ``accent`` style colours: every number, else the line's one strongest word
    (the longest, if it is long enough to be a real content word and not filler), else none."""
    marked = {i for i, text in enumerate(texts)
              if any(c.isdigit() for c in text) or any(c in _CURRENCY_OR_SHARE for c in text)}
    if marked or not texts:
        return marked
    bare = [text.strip(".,?!:;\"'()।॥…“”‘’،؛؟۔。、，！？：；「」『』（）") for text in texts]
    best = max(range(len(bare)), key=lambda i: visual_len(bare[i]))
    from app.transformers.fonts import dominant_script

    # A Devanagari (or other Indic) word packs more into fewer columns than a Latin one.
    shortest = 5 if dominant_script(bare[best]) != "default" else 7
    if visual_len(bare[best]) >= shortest and bare[best].lower() not in _PLAIN_WORDS:
        return {best}
    return set()


def _drawable(texts: Sequence[str]) -> bool:
    """Whether the fonts can draw a caption line. A line of only numbers is drawable; one in a script no installed
    font covers is not, and is left out rather than burned in as empty boxes.

    Each script on the line is judged on its own: spoken Hindi is full of English words ("iPhone ऐप बनाया"), and
    judged as one line its Devanagari read as foreign to a Latin font, so the whole line was dropped."""
    line = " ".join(texts)
    letters = [c for c in line if c.isalpha()]
    if not letters:
        return any(c.isdigit() for c in line)
    parts: dict[str, str] = {}
    for c in letters:
        parts[script_of(c)] = parts.get(script_of(c), "") + c
    return all(is_renderable(part) for part in parts.values())


def _word_tokens(plain: Sequence[str], index: int, size: int, style: CaptionStyle, reset: str,
                 accented: set[int], pop_in: bool = False) -> list[str]:
    """The line as it looks while word ``index`` is being said. Tags open and close only between words."""
    accent = style.line_ass_colour(style.accent)
    grow = _scale(style.grow)
    tokens: list[str] = []
    waiting = False
    for other, text in enumerate(plain):
        mode = style.highlight
        if mode == "story":
            # Every word carries its own colour and size, so no \\r and no reflow; on the line's first event each word
            # also lands from 80% with a small overshoot, all together: the line pops in as one.
            colour = accent if other == index else style.line_ass_colour(style.key if other in accented else
                                                                        style.primary)
            size_ = grow if other in accented else 100
            pop = (f"\\fscx{size_ * 4 // 5}\\fscy{size_ * 4 // 5}\\t(0,70,\\fscx{size_ * 27 // 25}"
                   f"\\fscy{size_ * 27 // 25})\\t(70,120,\\fscx{size_}\\fscy{size_})") if pop_in else \
                f"\\fscx{size_}\\fscy{size_}"
            tokens.append(f"{{\\c{colour}{pop}}}{text}")
            continue
        if mode == "color" and other == index:
            # \\r resets to the style, so the fitted size has to come back with it.
            text = f"{{\\c{accent}\\t(0,70,\\fscx{grow}\\fscy{grow})}}{text}{reset}"
        elif mode == "pop" and other == index:
            # Lands from 70% with a small overshoot, then settles at full size: the line keeps its final layout.
            text = (f"{{\\c{accent}\\fscx70\\fscy70\\t(0,80,\\fscx{grow}\\fscy{grow})"
                    f"\\t(80,150,\\fscx100\\fscy100)}}{text}{reset}")
        elif mode == "box" and other == index:
            text = f"{{\\rCaptionBox\\fs{size}}}{text}{reset}"
        elif mode == "accent":
            tags = f"\\c{accent}" if other in accented else ""
            if other == index and grow != 100:
                tags += f"\\t(0,70,\\fscx{grow}\\fscy{grow})"
            if tags:
                text = f"{{{tags}}}{text}{reset}"
        elif mode in ("reveal", "pop") and other > index and not waiting:
            # Words still to come keep their place on the line, so nothing reflows as they arrive.
            waiting = True
            alpha = style.waiting_alpha if mode == "reveal" else "&HFF&"
            text = f"{{\\alpha{alpha}}}{text}"
        tokens.append(text)
    return tokens


def _karaoke_text(group: Sequence[Word], plain: Sequence[str], start: float) -> list[str]:
    """One ``\\kf`` sweep per word over exactly the time it is spoken, with the silence before it as an empty ``\\k``,
    timed from ``start``. Boundaries are rounded once, on the running total, so rounding never drifts."""
    tokens: list[str] = []
    cursor = 0
    for word, text in zip(group, plain):
        lead = max(cursor, int(round((word.start - start) * 100)))
        stop = max(lead + 5, int(round((word.end - start) * 100)))
        gap = f"\\k{lead - cursor}" if lead > cursor else ""
        tokens.append(f"{{{gap}\\kf{stop - lead}}}{text}")
        cursor = stop
    return tokens


def _caption_events(words: Sequence[Word], font_path: Optional[str] = None, y: int = Layout.caption_y,
                    style: object = None, x: int = _WIDTH // 2, keys: frozenset = frozenset()) -> list[str]:
    """``keys``: the start times of the words the ``story`` look emphasises (the caller picks them per beat)."""
    style = caption_styles.get(style)
    blur = f"\\blur{style.blur}" if style.blur else ""
    events: list[str] = []
    if style.highlight == "story":  # phrases split at the narrator's pauses, a long one into even pieces
        def fits(group) -> bool:
            plain = [_safe(w.text) for w in group]
            return _fitted_size([join_words(plain)], style.size, _CAPTION_PAD, style.grow, font_path) >= style.size

        def split(group) -> list:  # never shrink: a phrase too wide at full size is halved until it fits
            if len(group) == 1 or fits(group):
                return [group]
            half = (len(group) + 1) // 2
            return split(group[:half]) + split(group[half:])

        groups = []
        for run in group_words(_normalised_words(words), 10 ** 6, 10 ** 6):
            pieces = -(-len(run) // style.max_words)
            size = -(-len(run) // pieces)
            groups += [piece for i in range(0, len(run), size) for piece in split(run[i:i + size])]
    else:
        groups = group_words(_normalised_words(words), style.max_words, style.line_chars)
    for group in groups:
        plain = [_safe(w.text).upper() if style.uppercase else _safe(w.text) for w in group]
        if not _drawable(plain):
            continue
        # One size per group, so the text does not jump as the highlight moves.
        size = _fitted_size(_line_breaks(plain, style.line_chars), style.size, _CAPTION_PAD + style.box_pad,
                            style.grow, font_path)
        head = f"{{\\an5\\pos({x},{y})\\fs{size}{blur}"
        if style.highlight == "karaoke":
            # Unsaid words wait in white (secondary) and fill with the accent (primary) as they are said.
            start = group[0].start
            line = "\\N".join(_line_breaks(_karaoke_text(group, plain, start), style.line_chars))
            end = group[-1].end + _MAX_HOLD_SEC
            colours = f"\\1c{style.line_ass_colour(style.accent)}\\2c{style.line_ass_colour(style.primary)}"
            events.append(f"Dialogue: 1,{_clock(start)},{_clock(max(end, start + 0.05))},Caption,,0,0,0,,"
                          f"{head}{colours}}}{line}")
            continue
        reset = f"{{\\r\\fs{size}{blur}}}"
        if style.highlight == "story":
            accented = {i for i, w in enumerate(group) if w.start in keys}
        else:
            accented = _emphasised(plain) if style.emphasis else set()
        for index, word in enumerate(group):
            tokens = _word_tokens(plain, index, size, style, reset, accented, pop_in=index == 0)
            line = "\\N".join(_line_breaks(tokens, style.line_chars))
            start = word.start
            if index + 1 < len(group):
                end = group[index + 1].start
            else:
                end = word.end + _MAX_HOLD_SEC
            # A group's entrance plays once, on its first word: each later word is its own event and would replay it.
            fade = f"\\fad({style.fade_in},0)" if style.fade_in and index == 0 else ""
            events.append(f"Dialogue: 1,{_clock(start)},{_clock(max(end, start + 0.05))},Caption,,0,0,0,,"
                          f"{head}{fade}}}{line}")
    # Later events must not sit on top of the next word when a hold runs long.
    return _trim_overlaps(events)


def _trim_overlaps(events: list[str]) -> list[str]:
    trimmed = []
    for index, event in enumerate(events):
        if index + 1 < len(events):
            parts = event.split(",", 3)
            next_start = events[index + 1].split(",", 2)[1]
            if _seconds(parts[2]) > _seconds(next_start):
                parts[2] = next_start if _seconds(next_start) >= _seconds(parts[1]) else parts[1]
                event = ",".join(parts)
        trimmed.append(event)
    return trimmed


def _seconds(clock: str) -> float:
    hours, minutes, seconds = clock.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _hook_in_band(tokens: list[str], broken: list[str], size: int, y: int, top: int, bottom: int,
                  font_path: Optional[str]) -> tuple[list[str], int, int]:
    """(lines, size, y) of a hook that fits the band [top, bottom]: as placed when it already fits, else its two lines
    or one, whichever can be drawn larger (two on a tie), centred in the band. A band too thin for the smallest hook gets it at that
    size against the band's lower edge, so it may cover the brand line above it but never the picture below."""
    if y + len(broken) * size + _HOOK_REACH_DOWN <= bottom:
        return broken, size, y
    room = bottom - max(0, top) - _HOOK_REACH_UP - _HOOK_REACH_DOWN
    one = [join_words(tokens)]
    one_wide = _fitted_size(one, _HOOK_SIZE, _HOOK_PAD, 1.0, font_path)
    # The hook's own two lines when they fit as large as one line would (the look it has everywhere else); one line
    # only when that lets it be drawn larger.
    options = [(min(size, room // 2), broken)] if len(broken) == 2 else []
    options.append((min(one_wide, room), one))
    fitted, lines = max(options, key=lambda option: option[0])  # the first wins a tie
    if fitted >= _MIN_HOOK_SIZE:
        return lines, fitted, max(0, top) + _HOOK_REACH_UP + (room - len(lines) * fitted) // 2
    lines = one if one_wide >= _MIN_HOOK_SIZE or len(broken) < 2 else broken
    fitted = min(_MIN_HOOK_SIZE, one_wide) if lines is one else min(_MIN_HOOK_SIZE, size)
    return lines, fitted, max(_HOOK_REACH_UP, bottom - _HOOK_REACH_DOWN - len(lines) * fitted)


def _hook_event(hook: str, duration: float, font_path: Optional[str] = None, y: int = Layout.hook_y,
                x: int = _WIDTH // 2, top: int = 0, bottom: int = 0) -> list[str]:
    """The opening hook, top-anchored at ``y``. With a ``bottom`` (a feed canvas's band above a framed picture), it
    is kept between ``top`` and ``bottom`` (``_hook_in_band``)."""
    if not math.isfinite(duration) or duration <= 0:
        return []
    text = _safe(hook)
    if not text or not is_renderable(text):
        return []
    end = min(_HOOK_SECONDS, duration)
    tokens = caption_tokens(text.upper())
    broken = _line_breaks(tokens)
    size = _fitted_size(broken, _HOOK_SIZE, _HOOK_PAD, 1.0, font_path)
    if bottom > 0:
        broken, size, y = _hook_in_band(tokens, broken, size, y, top, bottom, font_path)
    lines = "\\N".join(broken)
    return [f"Dialogue: 2,{_clock(0)},{_clock(end)},Hook,,0,0,0,,"
            f"{{\\an8\\pos({x},{y})\\fs{size}\\fad(60,180)\\fscx70\\fscy70"
            f"\\t(0,160,\\fscx100\\fscy100)}}{lines}"]


def beat_is_drawable(text: str) -> bool:
    """Whether a graphic can really be shown. is_renderable alone refuses plain numbers."""
    text = _safe(text)
    if any(c.isalpha() for c in text):
        return is_renderable(text)
    return any("0" <= c <= "9" for c in text)


def _count_frames(text: str) -> list[str]:
    """The readings a number passes through as it counts up, ending on itself."""
    match = COUNTABLE.match(text)
    if not match:
        return [text]
    prefix, number, suffix = match.groups()
    digits = number.replace(",", "")
    try:
        value = float(digits)
    except ValueError:
        return [text]
    decimals = len(digits.split(".")[1]) if "." in digits else 0
    grouped = "," in number
    frames = []
    for step in range(1, _COUNT_STEPS):
        current = value * step / _COUNT_STEPS
        shown = f"{current:,.{decimals}f}" if grouped else f"{current:.{decimals}f}"
        frames.append(f"{prefix}{shown}{suffix}")
    return frames + [text]


def _beat_lines(text: str) -> list[str]:
    lines: list[str] = []
    for word in text.split():
        if lines and len(lines[-1]) + 1 + len(word) <= _BEAT_LINE_CHARS:
            lines[-1] += f" {word}"
        else:
            lines.append(word)
    return lines


def _beat_events(beats: Sequence[tuple], font_path: Optional[str], y: int = Layout.beat_y,
                 x: int = _WIDTH // 2) -> list[str]:
    """Graphics for (output_time, text, style, label, seconds): outlined text only, never a fill."""
    events: list[str] = []
    centre = x
    for when, text, style, label, seconds in beats:
        if when is None or seconds is None or not math.isfinite(when) or not math.isfinite(seconds) or seconds <= 0:
            continue
        when = max(0.0, when)
        text = _safe(text)
        if style not in _BEAT_SIZES or not beat_is_drawable(text):
            continue
        start, end = _clock(when), _clock(when + seconds)
        broken = _beat_lines(text)
        size = _fitted_size(broken, _BEAT_SIZES[style], _BEAT_PAD, 1.0, font_path)
        lines = "\\N".join(broken)
        if style == "card":
            # The turning point pops up over the picture; the footage and the voice carry on behind it.
            events.append(f"Dialogue: 3,{start},{end},Beat,,0,0,0,,"
                          f"{{\\an5\\move({centre},{y + 90},{centre},{y},0,120)\\fs{size}"
                          f"\\1c{_YELLOW}\\fscx80\\fscy80\\t(0,120,\\fscx100\\fscy100)\\fad(40,120)}}{lines}")
            continue
        frames = _count_frames(text)
        step = _COUNT_SECONDS / len(frames)
        for index, reading in enumerate(frames):
            a = when + index * step
            b = when + (index + 1) * step if index + 1 < len(frames) else when + seconds
            reading_size = min(size, _fitted_size([reading], _BEAT_SIZES[style], _BEAT_PAD, 1.0, font_path))
            events.append(f"Dialogue: 3,{_clock(a)},{_clock(b)},Beat,,0,0,0,,"
                          f"{{\\an5\\pos({centre},{y})\\fs{reading_size}\\1c{_YELLOW}}}{reading}")
        label_text = _safe(label)
        if label_text and beat_is_drawable(label_text):
            label_size = _fitted_size([label_text], 76, _BEAT_PAD, 1.0, font_path)
            events.append(f"Dialogue: 3,{start},{end},Beat,,0,0,0,,"
                          f"{{\\an5\\pos({centre},{y + 170})\\fs{label_size}\\fad(120,80)}}{label_text}")
    return events


def font_family(path: str) -> str:
    """Read a font file's family name, which is how ASS has to refer to it."""
    fallback = _safe_style_token(os.path.splitext(os.path.basename(path))[0], "Arial")
    try:
        with open(path, "rb") as handle:
            data = handle.read()
        base = struct.unpack(">I", data[12:16])[0] if data[:4] == b"ttcf" else 0
        fallback_name = ""
        for index in range(struct.unpack(">H", data[base + 4:base + 6])[0]):
            record = base + 12 + index * 16
            if data[record:record + 4] != b"name":
                continue
            table = struct.unpack(">I", data[record + 8:record + 12])[0]
            count, strings = struct.unpack(">HH", data[table + 2:table + 6])
            for row in range(count):
                platform, _enc, lang, name_id, length, offset = struct.unpack(
                    ">6H", data[table + 6 + row * 12:table + 18 + row * 12])
                if name_id != 1 or platform not in (0, 3):
                    continue
                raw = data[table + strings + offset:table + strings + offset + length]
                try:
                    decoded = raw.decode("utf-16-be").strip()
                except UnicodeDecodeError:
                    continue
                cleaned = _safe_style_token(decoded, "")
                if not cleaned:
                    continue
                if platform == 3 and lang == 0x0409:
                    return cleaned
                if not fallback_name:
                    fallback_name = cleaned
        if fallback_name:
            return fallback_name
    except (OSError, struct.error, UnicodeDecodeError) as exc:
        log.debug("could not read font name from %s: %s", path, exc)
    return fallback


def _line_width(text: str, size: int, font_path: Optional[str]) -> Optional[float]:
    """Width in canvas pixels of one line at ``size``, in libass's units; None when it cannot be measured."""
    if not font_path:
        return None
    try:
        face = _measuring_face(font_path)
    except OSError:
        return None
    height = sum(face.getmetrics())
    return face.getlength(text) / height * size if height > 0 else None


def _fit_steady(text: str, base: int, smallest: int, font_path: Optional[str]) -> tuple[str, int]:
    """One line that fits between the Shorts buttons: shrunk first, and only past ``smallest`` cut short."""
    room = _WIDTH - 2 * _STEADY_PAD
    width = _line_width(text, base, font_path)
    if width is None or width <= room:
        return text, base
    size = max(smallest, int(base * room / width))
    if (_line_width(text, size, font_path) or 0) <= room:
        return text, size
    words = text.split(" ")
    while len(words) > 2:
        words.pop()
        while len(words) > 2 and len(words[-1]) <= 2:
            words.pop()  # never end on a dangling "Of A..."
        shorter = " ".join(words).rstrip(",.;:-") + "..."
        if (_line_width(shorter, size, font_path) or 0) <= room:
            return shorter, size
    # One unbroken word: cut by characters.
    for end in range(len(text) - 1, 0, -1):
        shorter = text[:end].rstrip() + "..."
        if (_line_width(shorter, size, font_path) or 0) <= room:
            return shorter, size
    return text, size


def _steady_text(style: str, text: str, duration: float, y: int,
                 font_path: Optional[str] = None, size: int = 0, smallest: int = 0, x: int = _WIDTH // 2) -> list[str]:
    """Small text on screen for the whole clip. A name in a script the font lacks is left out.

    With ``size`` (the style's own size) and a font to measure, a line too wide for the space between the Shorts
    buttons is drawn smaller, down to ``smallest``, and past that cut short, so a long name is never clipped.
    """
    if not math.isfinite(duration) or duration <= 0:
        return []
    style = _safe_style_token(style, "Default")
    text = _safe(text)
    if not text or not is_renderable(text):
        return []
    fitted = ""
    if size > 0:
        text, drawn = _fit_steady(text, size, smallest or size, font_path)
        fitted = f"\\fs{drawn}" if drawn != size else ""
    return [f"Dialogue: 0,{_clock(0)},{_clock(duration)},{style},,0,0,0,,"
            f"{{\\an5\\pos({x},{y}){fitted}}}{text}"]


def _summary_cue_events(
    cues: Sequence[tuple[float, float, str]],
    font_path: Optional[str] = None,
    y: int = Layout.caption_y,
    x: int = _WIDTH // 2,
) -> list[str]:
    """Crisp setup/reveal cues in the Caption band for clean_vlog clips without word captions."""
    events: list[str] = []
    for start, end, raw_text in cues:
        if not (math.isfinite(start) and math.isfinite(end)) or end <= max(0.0, start):
            continue
        text = _safe(raw_text)
        if not text or not is_renderable(text):
            continue
        start = max(0.0, start)
        broken = _line_breaks(caption_tokens(text.upper()))
        size = _fitted_size(broken, 76, _CAPTION_PAD, 1.0, font_path)
        line = "\\N".join(broken)
        events.append(
            f"Dialogue: 1,{_clock(start)},{_clock(end)},Caption,,0,0,0,,"
            f"{{\\an5\\pos({x},{y})\\fs{size}\\fad(120,140)\\fscx92\\fscy92"
            f"\\t(0,140,\\fscx100\\fscy100)}}{line}"
        )
    return _trim_overlaps(events)


def _phrase_events(phrases: Sequence[tuple[float, float, str]], font_path: Optional[str] = None,
                   y: int = Layout.caption_y, style: object = None, x: int = _WIDTH // 2) -> list[str]:
    """Translated caption lines (output time): each whole line in the caption look's own colours and case, for as long
    as its original is spoken. Nothing moves word by word: those words were never said."""
    style = caption_styles.get(style)
    blur = f"\\blur{style.blur}" if style.blur else ""
    fade = f"\\fad({style.fade_in},0)" if style.fade_in else ""
    events: list[str] = []
    for start, end, raw_text in phrases:
        if not (math.isfinite(start) and math.isfinite(end)) or end <= max(0.0, start):
            continue
        tokens = caption_tokens(_safe(raw_text).upper() if style.uppercase else _safe(raw_text))
        if not tokens or not _drawable(tokens):
            continue
        broken = _line_breaks(tokens, style.line_chars)
        size = _fitted_size(broken, style.size, _CAPTION_PAD + style.box_pad, 1.0, font_path)
        line = "\\N".join(broken)
        events.append(f"Dialogue: 1,{_clock(max(0.0, start))},{_clock(end + _MAX_HOLD_SEC)},Caption,,0,0,0,,"
                      f"{{\\an5\\pos({x},{y})\\fs{size}{blur}{fade}}}{line}")
    return _trim_overlaps(events)


def _caption_style_lines(font: str, style: CaptionStyle) -> list[str]:
    """The Caption style for this look, and for ``box`` the style its spoken word switches to: BorderStyle 3 draws an
    opaque box in the outline colour, ``box_pad`` past the letters, instead of an outline."""
    lines = [f"Style: Caption,{font},{style.size},{style.primary},{style.secondary},{style.outline_colour},"
             f"{style.back_colour},-1,0,0,0,100,100,0,0,1,{style.outline},{style.shadow},5,40,40,0,-1"]
    if style.highlight == "box":
        lines.append(f"Style: CaptionBox,{font},{style.size},{style.box_text},{style.secondary},{style.accent},"
                     f"{style.accent},-1,0,0,0,100,100,0,0,3,{style.box_pad},0,5,40,40,0,-1")
    return lines


def build_ass(words: Sequence[Word], hook: str, duration: float, font: str,
              font_path: Optional[str] = None, beats: Sequence[tuple] = (), creator: str = "", brand: str = "",
              layout: Layout = Layout(), summary_cues: Sequence[tuple[float, float, str]] = (),
              watermark: str = "", logo: bool = False, caption_style: object = None,
              phrases: Sequence[tuple[float, float, str]] = (), keys: frozenset = frozenset()) -> str:
    """Full ASS document. ``words``, ``beats`` and ``phrases`` must already be in output time.

    ``watermark`` is a small, semi-transparent line kept on screen above the brand, inside the safe band.
    ``caption_style`` names a look from ``caption_styles`` (unknown or empty: the default, ``bold``).
    ``phrases`` are translated caption lines, drawn where the word captions go when there are no words.
    """
    style = caption_styles.get(caption_style)
    font = _safe_style_token(font, "Arial")
    creator = _safe(creator)
    x = layout.width // 2
    mark = _steady_text("Watermark", _safe(watermark), duration,
                        max(layout.top_y, layout.brand_y - (62 if logo else 52 if _safe(brand) else 0)), x=x)
    # With no credit to make room for, a feed canvas puts the captions in the band under the picture, not over it.
    caption_y = layout.caption_y if creator else (layout.caption_alone_y or layout.caption_y)
    if words:
        caption_lines = _caption_events(words, font_path, caption_y, style, x=x, keys=keys)
    elif phrases:
        caption_lines = _phrase_events(phrases, font_path, caption_y, style, x=x)
    else:
        caption_lines = _summary_cue_events(summary_cues, font_path, caption_y, x=x)
    # The credit sits under the captions; with none drawn it keeps the layout's place for a credit alone.
    credit_y = layout.credit_y if caption_lines else (layout.credit_alone_y or layout.credit_y)
    events = (_steady_text("Credit", f"Credit: {creator}" if creator else "", duration, credit_y,
                           font_path, _CREDIT_SIZE, _CREDIT_MIN_SIZE, x=x)
              + _steady_text("Brand", _safe(brand), duration, layout.brand_y, x=x)
              + mark
              + _beat_events(beats, font_path, layout.beat_y, x=x)
              + _hook_event(hook, duration, font_path, layout.hook_y, x=x, top=layout.hook_top,
                            bottom=layout.hook_bottom)
              + caption_lines)
    # The CJK face draws Han letters in their Chinese shapes; told the text is Japanese (it has kana), libass has
    # HarfBuzz pick the face's Japanese ones (its locl feature).
    japanese = any(script_of(c) == "kana" for event in events for c in event)
    return "\n".join([
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {layout.width}",
        f"PlayResY: {layout.height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        *(["Language: ja"] if japanese else []),
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        *_caption_style_lines(font, style),
        f"Style: Hook,{font},72,&H00111111,&H000000FF,&H0000E5FF,&H0000E5FF,-1,0,0,0,100,100,0,0,3,20,0,8,60,60,0,-1",
        f"Style: Brand,{font},48,&H00FFFFFF,&H000000FF,&H66000000,&H00000000,-1,0,0,0,100,100,0,0,1,4,0,5,40,40,0,-1",
        f"Style: Credit,{font},{_CREDIT_SIZE},&H30FFFFFF,&H000000FF,&H99000000,&H00000000,-1,0,0,0,100,100,0,0,1,3,0,5,40,40,0,-1",
        # Only declared when a watermark is drawn, so every other clip's ASS stays exactly as it was.
        *([f"Style: Watermark,{font},36,&H50FFFFFF,&H000000FF,&HA0000000,&H00000000,-1,0,0,0,100,100,0,0,1,2,0,5,40,40,0,-1"]
          if mark else []),
        f"Style: Beat,{font},190,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,12,4,5,40,40,0,-1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events,
        "",
    ])
