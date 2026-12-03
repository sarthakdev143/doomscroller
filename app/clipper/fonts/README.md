# Caption fonts for Indic and Arabic scripts

Noto Sans Bold, one static face per script, from the Noto project's builds
(`https://github.com/notofonts/notofonts.github.io/tree/main/fonts/NotoSans<Script>/hinted/ttf/`, fetched
2026-12-01, Arabic 2026-12-03, unmodified). Licensed under the SIL Open Font License 1.1 (`OFL.txt`); copyright The
Noto Project Authors. Not subset: about 1.7 MB together.

`app/transformers/fonts.py` (`SCRIPTS`, `bundled_font`) picks one by the caption text's script; the languages that use
each are in `app/clipper/languages.py`. Devanagari prefers the machine's own font first (as Hindi always did) and
falls back to this one. These faces carry no Latin letters: libass draws English words inside an Indic or Arabic line
from the system font.

Noto Sans Arabic draws Urdu as well as Arabic (it covers Urdu's own letters). Noto Nastaliq Urdu was tried: its tall
line metrics draw its letters about half the height of Noto Sans Arabic's at the same caption size, too small to read
at a glance on a phone.
