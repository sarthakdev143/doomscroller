"""Translated captions: a clip's on-screen words and its metadata in other languages of the registry
(app/clipper/languages.py), one AI call per clip for every language asked.

Timing stays honest. A translation cannot be timed word by word (its words were never spoken), so the clip's own
caption words are grouped into short lines (:func:`phrases`), each kept on the source clock of the speech it carries,
and each line is translated on its own. The renderer draws a translated line for exactly as long as its original is
spoken, in the same caption look, with the font of the translation's own script.

One failure rule: a language the AI did not translate completely (no reply, a missing or empty line, the wrong script,
or text left untranslated) is left out of that clip, and the clip says so in one plain note. A half-translated Short is
never made, and a translation never holds the job up.
"""
from __future__ import annotations

import logging
from dataclasses import replace
from typing import Optional, Sequence

from . import ai, languages
from .captions import _GROUP_STOPS, _drawable, join_words, visual_len
from .transcribe import Word

log = logging.getLogger(__name__)

# How many caption languages a job may add to the speech's own: each is another render of every format.
MAX_EXTRA = 3
# A caption line: what a viewer reads in one look while it is spoken.
_LINE_WORDS, _LINE_CHARS, _LINE_GAP_SEC = 7, 40, 0.5
# How the prompt names a script whose registry name would mislead: Japanese is never kana alone.
_SCRIPT_NAMES = {"han": "Simplified Chinese characters", "kana": "kanji and kana"}


def phrases(words: Sequence[Word]) -> list[tuple[float, float, str]]:
    """The clip's caption words as lines on the source clock: (start, end, text), ending at a sentence or clause mark,
    a pause, or a line's length."""
    out: list[tuple[float, float, str]] = []
    current: list[Word] = []

    def close() -> None:
        if current:
            out.append((current[0].start, current[-1].end, join_words([w.text.strip() for w in current])))
            current.clear()

    for word in words:
        if not word.text.strip():
            continue
        if current and (word.start - current[-1].end > _LINE_GAP_SEC or len(current) >= _LINE_WORDS
                        or sum(visual_len(w.text) + 1 for w in current) + visual_len(word.text) > _LINE_CHARS):
            close()
        current.append(word)
        if word.text.rstrip().endswith(_GROUP_STOPS):
            close()
    close()
    return out


def _prompt(spoken: str, targets: Sequence[languages.Language], lines: Sequence[str], text: dict) -> str:
    source = languages.get(spoken)
    named = ", ".join(f"{lang.name} ({lang.native}, \"{lang.code}\")" for lang in targets)
    numbered = "\n".join(f"[{i}] {line}" for i, line in enumerate(lines)) or "(none)"
    cards = "\n".join(f"[{i}] {card}" for i, card in enumerate(text["cards"])) or "(none)"
    shape = ('{"<code>": {"lines": ["<line 0>", ...], "hook": "...", "title": "...", "reveal": "...", '
             '"description": "...", "hashtags": ["...", ...], "cards": ["<card 0>", ...]}, ...}')
    # Titles follow the language's title style (languages.Language.title_style); on-screen text keeps its own script.
    styles = "".join(f"\n- Except the {lang.name} title, description and hashtags: write those in {lang.title_style}."
                     for lang in targets if lang.roman_titles)
    return f"""Translate the on-screen text of one short vertical video{f" from {source.name}" if source else ""} into {named}.

Caption lines, each shown while that part is spoken:
{numbered}

Hook (the opening line on screen): {text["hook"] or "(none)"}
Title: {text["title"] or "(none)"}
Reveal (a closing line on screen): {text["reveal"] or "(none)"}
Description: {text["description"] or "(none)"}
Hashtags: {", ".join(text["tags"]) or "(none)"}
Graphics (short words over the picture):
{cards}

Rules:
- Translate every caption line into exactly one line, in order: the same number of lines, never merged, split or
  skipped. Each line must read on its own, short enough to read at a glance.
- Write each language in its own script ({"; ".join(f"{lang.name} in {_SCRIPT_NAMES.get(lang.script, lang.script.capitalize() + ' script')}" for lang in targets)}).
  Keep names, brands and numbers (as digits) as they are.{styles}
- Keep the hook as short and punchy as the original. Title under 100 characters. A field given as (none) stays "".
- Hashtags: 3 to 5 single lowercase words in that language, without "#".
- Graphics: the same number as given, each as short as the original.

Answer with one JSON object keyed by language code:
{shape}"""


def _clean(value: object) -> Optional[str]:
    return " ".join(value.split()) if isinstance(value, str) else None


def _accepted(reply: object, lang: languages.Language, lines: Sequence[str], text: dict) -> Optional[dict]:
    """The reply's translation into ``lang`` when it is complete and drawable, else None."""
    if not isinstance(reply, dict):
        return None
    got_lines = reply.get("lines") if isinstance(reply.get("lines"), list) else None
    cards = reply.get("cards") if isinstance(reply.get("cards"), list) else ([] if not text["cards"] else None)
    if got_lines is None or len(got_lines) != len(lines) or cards is None or len(cards) != len(text["cards"]):
        return None
    out_lines = [_clean(x) for x in got_lines]
    out_cards = [_clean(x) for x in cards]
    fields = {k: _clean(reply.get(k, "")) for k in ("hook", "title", "reveal", "description")}
    if any(x is None for x in (*out_lines, *out_cards, *fields.values())):
        return None
    # Every piece the original shows must be there in the translation: empty only where the original is empty.
    shown = [(out_lines, lines), (out_cards, text["cards"])] + [([fields[k]], [text[k]]) for k in fields]
    if any(bool(t) != bool(o) for got, orig in shown for t, o in zip(got, orig)):
        return None
    on_screen = [t for t in (*out_lines, *out_cards, fields["hook"], fields["reveal"]) if t]
    if any(not _drawable(t.split()) for t in on_screen):
        return None
    if not lang.system_font:
        from app.transformers.fonts import dominant_script

        if on_screen and dominant_script(" ".join(on_screen)) != lang.script:
            return None
    if lines and [t.lower() for t in out_lines] == [t.lower() for t in lines]:
        return None  # left untranslated
    tags = [t for t in (_clean(x) for x in (reply.get("hashtags") or [])) if t] if isinstance(
        reply.get("hashtags"), list) else []
    return {**fields, "lines": out_lines, "cards": out_cards, "hashtags": tags}


def translate_clip(codes: Sequence[str], *, spoken: str, lines: Sequence[tuple[float, float, str]], hook: str,
                   title: str, reveal: str, description: str, tags: Sequence[str],
                   beats: Sequence[tuple[float, str, str]] = ()) -> dict[str, dict]:
    """Each language of ``codes`` (registry codes, other than ``spoken``) this clip was translated into completely:
    ``{code: {"lines": [(start, end, text)], "beats": [(at, text, label)], "hook", "title", "reveal", "description",
    "hashtags"}}``, on the clock ``lines`` and ``beats`` (the edit's graphics: time, text, label) came with. A language
    missing from it was not."""
    targets = [lang for lang in (languages.get(c) for c in codes) if lang is not None and lang.code != spoken]
    if not targets:
        return {}
    text = {"hook": hook or "", "title": title or "", "reveal": reveal or "", "description": description or "",
            "tags": [t.lstrip("#") for t in tags if t and t.lower() != "#shorts"],
            "cards": [piece for _, said, label in beats for piece in (said, label) if piece]}
    originals = [t for _, _, t in lines]
    try:
        reply = ai.ask_json(_prompt(spoken, targets, originals, text))
    except ai.AIUnavailable as exc:  # AIBusy included: the clip stands without its translations
        log.info("translate: no answer (%s)", exc)
        return {}
    if not isinstance(reply, dict):
        return {}
    out: dict[str, dict] = {}
    for lang in targets:
        done = _accepted(reply.get(lang.code), lang, originals, text)
        if done is None:
            log.info("translate: the %s reply was incomplete", lang.name)
            continue
        done["lines"] = [(start, end, said) for (start, end, _), said in zip(lines, done["lines"])]
        cards = iter(done.pop("cards"))
        done["beats"] = [(at, next(cards) if said else "", next(cards) if label else "") for at, said, label in beats]
        out[lang.code] = done
    return out


def missing_note(number: int, code: str) -> str:
    """The job note for a language a clip was not translated into."""
    return f"Clip {number} has no {languages.label(code)} version: the AI could not translate it."


def translated_beats(beats: Sequence, translated: Sequence[tuple[float, str, str]]) -> list:
    """``beats`` (edit.Beat) with each one's text and label from ``translated`` ((source time, text, label)), matched
    by time; a beat with words but no translation is dropped, never shown in the original language."""
    out = []
    for beat in beats:
        found = next((c for c in translated if abs(c[0] - beat.at) < 1e-3), None)
        if found is not None:
            out.append(replace(beat, text=found[1], label=found[2]))
        elif not beat.text and not beat.label:
            out.append(beat)  # a punch: nothing written to translate
    return out
