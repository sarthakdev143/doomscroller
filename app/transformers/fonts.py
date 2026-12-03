"""Locating a usable font for ffmpeg's ``drawtext`` filter.

``TRANSFORM_CAPTION_FONT`` historically defaulted to a Debian DejaVu path, which
does not exist on Windows or macOS. A missing font makes ffmpeg fail the whole
render, so the configured value is validated and a bold system font is found
instead when it does not resolve.

Bold faces are preferred: burned-in captions sit over arbitrary video and need
the weight to stay legible.
"""
from __future__ import annotations

import logging
import os
import platform
from functools import lru_cache

log = logging.getLogger(__name__)

# Bold-ish faces, best first, per platform.
_CANDIDATES: dict[str, tuple[str, ...]] = {
    "Windows": (
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\ariblk.ttf",
        r"C:\Windows\Fonts\impact.ttf",
        r"C:\Windows\Fonts\tahomabd.ttf",
        r"C:\Windows\Fonts\verdanab.ttf",
        r"C:\Windows\Fonts\calibrib.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ),
    "Darwin": (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/HelveticaNeue.ttc",
        "/Library/Fonts/Arial Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ),
    "Linux": (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
        "/system/fonts/DroidSans-Bold.ttf",       # Android / Termux
        "/system/fonts/Roboto-Bold.ttf",
        "/data/data/com.termux/files/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ),
}

# Devanagari (Hindi) needs its own font: the Latin faces above draw empty boxes for it. Bold first.
# Install one with e.g. `apt install fonts-noto-devanagari` (Debian) and it is picked up automatically.
_DEVANAGARI_CANDIDATES: dict[str, tuple[str, ...]] = {
    "Windows": (
        r"C:\Windows\Fonts\NirmalaB.ttf",
        r"C:\Windows\Fonts\Nirmala.ttf",
        r"C:\Windows\Fonts\mangalb.ttf",
        r"C:\Windows\Fonts\mangal.ttf",
    ),
    "Darwin": ("/System/Library/Fonts/Supplemental/Devanagari Sangam MN.ttc",
               "/Library/Fonts/Kohinoor.ttc"),
    "Linux": ("/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
              "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
              "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
              "/system/fonts/NotoSansDevanagari-Bold.ttf",
              "/system/fonts/NotoSansDevanagariUI-Bold.ttf"),
}
_DEVANAGARI_NAME_HINTS = ("devanagari", "mangal", "nirmala", "lohit-devanagari", "kohinoor")

# The non-Latin scripts captions are drawn in, by Unicode block, each with the free (SIL OFL) Noto Sans Bold face
# bundled for it in app/clipper/fonts/ (its README). Latin, Cyrillic and Greek are drawn by the system Latin font.
# Arabic script (Arabic and Urdu) is written right to left: libass orders and joins it (captions.py, Encoding -1).
# Chinese ("han"), Japanese ("kana": its kanji count with it, see dominant_script) and Korean ("hangul") share one
# face, Noto Sans CJK cut down to the characters in CJK_COVERED.
SCRIPTS: dict[str, tuple[int, int]] = {
    "devanagari": (0x0900, 0x097F), "bengali": (0x0980, 0x09FF), "gurmukhi": (0x0A00, 0x0A7F),
    "gujarati": (0x0A80, 0x0AFF), "oriya": (0x0B00, 0x0B7F), "tamil": (0x0B80, 0x0BFF),
    "telugu": (0x0C00, 0x0C7F), "kannada": (0x0C80, 0x0CFF), "malayalam": (0x0D00, 0x0D7F),
    "arabic": (0x0600, 0x06FF), "kana": (0x3040, 0x30FF), "han": (0x3400, 0x9FFF), "hangul": (0xAC00, 0xD7AF),
}
CJK = ("han", "kana", "hangul")
# The Han and kana the CJK face keeps (app/clipper/fonts/README.md): GB 2312 for Chinese, JIS X 0208 for Japanese.
CJK_COVERED = ("gb2312", "shift_jis")
BUNDLED_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "clipper", "fonts")


def bundled_font(script: str) -> str | None:
    name = "NotoSansCJK-Bold.otf" if script in CJK else f"NotoSans{script.capitalize()}-Bold.ttf"
    path = os.path.join(BUNDLED_DIR, name)
    return path if script in SCRIPTS and os.path.isfile(path) else None


def cjk_covered(text: str) -> bool:
    """Whether the CJK face holds every Han and kana letter of ``text`` (and every Hangul syllable, which it keeps
    whole). A rarer letter would be drawn as an empty box, so text holding one is not drawn at all."""
    for char in text:
        if script_of(char) in ("han", "kana") and not any(_encodes(char, codec) for codec in CJK_COVERED):
            return False
    return True


def _encodes(char: str, codec: str) -> bool:
    try:
        char.encode(codec)
    except UnicodeEncodeError:
        return False
    return True


def script_of(char: str) -> str:
    """The SCRIPTS name ``char`` belongs to, or "default"."""
    code = ord(char)
    return next((name for name, (low, high) in SCRIPTS.items() if low <= code <= high), "default")


def _font_roots() -> tuple[str, ...]:
    roots = [
        r"C:\Windows\Fonts",
        "/usr/share/fonts",
        "/system/fonts",
        "/Library/Fonts",
        "/System/Library/Fonts",
        os.path.expanduser("~/.fonts"),
    ]
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        roots.insert(1, os.path.join(local_app, "Microsoft", "Windows", "Fonts"))
    return tuple(roots)


_FONT_ROOTS = _font_roots()


def dominant_script(text: str) -> str:
    """The SCRIPTS name most of the letters are written in (e.g. 'devanagari', 'tamil'), else 'default'. Used to
    pick a font."""
    letters = [c for c in (text or "") if c.isalpha()]
    if not letters:
        return "default"
    counts: dict[str, int] = {}
    for c in letters:
        script = script_of(c)
        counts[script] = counts.get(script, 0) + 1
    if "kana" in counts:  # Japanese writes its kanji among its kana: they are Japanese letters too
        counts["kana"] += counts.pop("han", 0)
    best = max((s for s in counts if s != "default"), key=counts.get, default="default")
    return best if counts.get(best, 0) / len(letters) >= 0.5 else "default"


@lru_cache(maxsize=1)
def devanagari_font() -> str | None:
    """A Devanagari-capable font on this machine (the system's first, as before), else the bundled one."""
    for path in _DEVANAGARI_CANDIDATES.get(platform.system(), ()):
        if os.path.isfile(path):
            return path
    for root in _FONT_ROOTS:
        if not os.path.isdir(root):
            continue
        for dirpath, _dirs, filenames in os.walk(root):
            for name in sorted(filenames):
                low = name.lower()
                if low.endswith((".ttf", ".otf", ".ttc")) and any(h in low for h in _DEVANAGARI_NAME_HINTS):
                    return os.path.join(dirpath, name)
    return bundled_font("devanagari")


def has_devanagari_font() -> bool:
    return devanagari_font() is not None


def script_font(script: str) -> str | None:
    """The font captions in ``script`` are drawn with: Devanagari's as it always was, the others bundled."""
    return devanagari_font() if script == "devanagari" else bundled_font(script)


@lru_cache(maxsize=1)
def _discovered_font() -> str | None:
    """First existing candidate for this platform, else any font we can find."""
    system = platform.system()
    for path in _CANDIDATES.get(system, ()):
        if os.path.isfile(path):
            return path
    # Fall back to scanning the usual directories for anything usable.
    for root in _font_roots():
        if not os.path.isdir(root):
            continue
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in sorted(filenames):
                if name.lower().endswith((".ttf", ".otf", ".ttc")):
                    return os.path.join(dirpath, name)
    return None


def resolve_font(configured: str = "", text: str = "") -> str | None:
    """Return a usable font file path, or ``None`` if there is none.

    ``None`` means callers must skip text rendering rather than hand ffmpeg a
    path that does not exist. When ``text`` is predominantly in one of SCRIPTS (Devanagari, Tamil...) and a
    font for it exists, that font is returned so the overlays actually draw.
    """
    script = dominant_script(text) if text else "default"
    if script != "default":
        own = script_font(script)
        if own is not None:
            return own
        # No font for it: fall through to the Latin font (the caller's is_renderable check
        # will have already decided whether to draw this text at all).
    candidate = (configured or "").replace("\x00", "").strip().strip('"').strip("'").strip()
    if candidate and os.path.isfile(candidate):
        return candidate
    if candidate:
        log.warning(
            "configured font %r not found; falling back to a system font", candidate
        )
    found = _discovered_font()
    if found is None:
        log.warning("no usable font found; captions and watermarks are disabled")
    return found


def ffmpeg_path(path: str) -> str:
    r"""Escape a path for use inside an ffmpeg filter expression.

    ffmpeg parses filter graphs itself, so on Windows both the backslashes and
    the drive-letter colon have to be escaped or ``C:\Windows`` reads as a new
    filter argument. Single quotes are also escaped so paths such as
    ``C:\Users\O'Connor\...`` remain valid inside ``drawtext=fontfile='...'``.
    """
    clean = "".join(ch for ch in (path or "") if ch >= " " and ch != "\x7f")
    escaped = clean.replace("\\", "/").replace(":", r"\:")
    return escaped.replace("'", r"'\''")
