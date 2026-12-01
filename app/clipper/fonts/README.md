# Caption fonts for Indic scripts

Noto Sans Bold, one static face per script, from the Noto project's builds
(`https://github.com/notofonts/notofonts.github.io/tree/main/fonts/NotoSans<Script>/hinted/ttf/`, fetched
2026-12-01, unmodified). Licensed under the SIL Open Font License 1.1 (`OFL.txt`); copyright The Noto Project
Authors. Not subset: about 1.4 MB together.

`app/transformers/fonts.py` (`SCRIPTS`, `bundled_font`) picks one by the caption text's script; the languages that use
each are in `app/clipper/languages.py`. Devanagari prefers the machine's own font first (as Hindi always did) and
falls back to this one. These faces carry no Latin letters: libass draws English words inside an Indic line from the
system font.
