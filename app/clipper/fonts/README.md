# Caption fonts for Indic, Arabic and CJK scripts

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

## Chinese, Japanese and Korean: `NotoSansCJK-Bold.otf` (5.8 MB)

One face for all three: Noto Sans CJK SC Bold (`https://github.com/notofonts/noto-cjk/raw/main/Sans/OTF/SimplifiedChinese/NotoSansCJKsc-Bold.otf`,
fetched 2026-12-03, 17.0 MB), licensed under the SIL Open Font License 1.1 (`OFL-NotoSansCJK.txt`);
copyright 2014-2021 Adobe, with Reserved Font Name "Source". Cut down with fontTools (`pyftsubset`, hinting dropped,
every name and OpenType layout feature kept) to:

- printable ASCII, General Punctuation (U+2010-205F), CJK Symbols and Punctuation (U+3000-303F) and the fullwidth
  forms (U+FF00-FFEF);
- every character of GB 2312 (Chinese: 6,763 hanzi) and of JIS X 0208 (Japanese: kana and 6,355 kanji), Python's
  `gb2312` and `shift_jis` codecs;
- every Hangul syllable (U+AC00-D7A3) and the compatibility jamo (U+3130-318F).

`fonts.cjk_covered` is the same rule: a caption line with a Han or kana letter outside GB 2312 and JIS X 0208 is not
drawn rather than drawn with an empty box (`tests/test_cjk_captions.py` checks every one against the face). The
face keeps the Japanese glyph forms its `locl` feature substitutes: `captions.build_ass` writes `Language: ja` when
the text has kana, and libass then draws kanji such as 直 and 骨 in their Japanese shapes. Three region-specific faces
(SC, JP, KR) cut to their own character sets came to about 7.7 MB.
