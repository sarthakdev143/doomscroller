"""The score a customer sees on each clip: 0-100, with one line saying why, built only from what was measured.

``Moment.score`` is the picker's own number and stays as it is: a speech clip's is the AI's 0-100, floored at 75 for
the clips it keeps; a rule-picked one is a few points of opening strength; a rule-ranked visual one is a 0-1 activity
mean. None of those means the same thing as another, so the shown score is computed apart, from parts that do:

- **hook**: the opening line (a question, a number, a direct "you", hook words, an extreme, a promise of a reason;
  an opener that leans on what came before, like "And so he...", costs) and how lively the first three seconds are
  against the rest of the source. For speech that is the voice (its loudness), at half weight: the line carries a
  talking head's hook, and the picture's motion there is only gesturing. In release-acceptance run 46354031232 every
  hook (41-53, "a slow open") was the motion percentile alone: none of the four openings matched a single cue, so
  the score ranked a NASA speaker's arm movements. For footage without speech, only the activity counts.
- **pacing**: words per second in the finished cut (about 2.6-3.6 is a tight edit), or, without speech, how busy the
  clip is against the rest of the source.
- **completeness**: whether the clip ends on a finished line (its last word closes a sentence) and runs a Short's
  length (about 18-50 s). It does not judge whether the story pays off: that is the judge's ``story``.
- **story**: the AI judge's own rating of the clip as a standalone short, when a judge picked it. Kept clips all
  rate 75 or more, so its range is stretched: 75 shows as 50, 90 as 80, 100 as 100.
- **relevance**: how directly it answers the customer's request, when they made one.

A part that was not measured is left out (None), never filled with a guess, and the line names only measured parts.
Without a judge's rating the score is held to 80% of the parts' blend: rules can tell a tight cut from a slack one,
not whether anyone will care. Nothing here predicts views; it says how well-made the clip is on these counts.
"""
from __future__ import annotations

import math
import re
from typing import Optional, Sequence

import numpy as np

from .transcribe import Word

_HOOK_SECONDS = 3.0
_CONJUNCTION_OPENERS = frozenset({"and", "so", "but", "or", "because", "then", "also", "plus", "um", "uh", "like",
                                  "well", "anyway", "which", "cause"})
_LEANING_OPENERS = frozenset({"he", "she", "they", "it", "this", "that", "these", "those", "him", "her", "them"})
_HOOK_WORDS = frozenset({"why", "how", "never", "always", "secret", "mistake", "truth", "worst", "best", "stop",
                         "wrong", "nobody", "everyone", "actually", "imagine", "biggest", "first", "only", "nobody's"})
# Extremes: the most of something is what makes a fact worth stopping for ("the coldest temperatures in the world").
_EXTREMES = frozenset({"coldest", "hottest", "largest", "smallest", "fastest", "slowest", "highest", "lowest",
                       "strongest", "weakest", "deadliest", "deepest", "longest", "oldest", "rarest", "richest",
                       "loudest", "darkest", "brightest", "heaviest", "craziest", "weirdest", "strangest"})
# A line that promises a reason or a surprise before giving it.
_CURIOSITY = (("interesting", "thing"), ("the", "reason"), ("here's", "why"), ("turns", "out"), ("what", "happens"),
              ("the", "problem"), ("did", "you", "know"), ("the", "trick"))
# The opening line is read up to the end of its first sentence, at most this many words.
_FIRST_LINE_WORDS = 25
# For speech the voice's liveliness moves the hook half as far as activity moves a clip without speech.
_SPEECH_ENERGY_SHARE = 0.5
_WEIGHTS = {"story": 0.35, "hook": 0.25, "completeness": 0.2, "pacing": 0.2}
_RELEVANCE_SHARE = 0.3
_UNJUDGED_CAP = 0.8
_SENTENCE_END = (".", "?", "!", "\u0964", "\u0965", "。", "！", "？")  # Hindi: a danda; Chinese, Japanese: 。！？
_CLOSERS = "\"')]}”’」』）"


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def _percentile(values: np.ndarray, value: float) -> Optional[float]:
    """Where ``value`` sits among the source's seconds, 0-1."""
    if values.size < 5 or not math.isfinite(value):
        return None
    return float(np.mean(values <= value))


def _interest(signals) -> np.ndarray:
    try:
        values = np.asarray(signals.interest(), dtype=float)
    except (AttributeError, TypeError, ValueError):
        return np.zeros(0)
    return np.nan_to_num(values, nan=0.0, posinf=0.0, neginf=0.0)


def _voice(signals) -> np.ndarray:
    try:
        values = np.asarray(signals.loudness, dtype=float)
    except (AttributeError, TypeError, ValueError):
        return np.zeros(0)
    return np.nan_to_num(values, nan=0.0, posinf=0.0, neginf=0.0)


def _window_mean(values: np.ndarray, start: float, end: float) -> Optional[float]:
    lo, hi = max(0, int(start)), max(int(start) + 1, int(math.ceil(end)))
    band = values[lo:hi]
    return float(band.mean()) if band.size else None


def _bare(word: str) -> str:
    return re.sub(r"[^\w']", "", word.lower())


def _has_phrase(tokens: Sequence[str], phrase: tuple[str, ...]) -> bool:
    return any(tuple(tokens[i:i + len(phrase)]) == phrase for i in range(len(tokens) - len(phrase) + 1))


def hook_part(opening: str, energy: Optional[float]) -> Optional[float]:
    """0-100 for how a clip opens: its first line (when it speaks) and how lively its first seconds are, a percentile
    (for speech, of the voice; else of everything happening)."""
    first_sentence = re.split(r"(?<=[.?!])\s", opening.strip(), maxsplit=1)[0]
    tokens = [t for t in (_bare(w) for w in first_sentence.split()) if t][:_FIRST_LINE_WORDS]
    if not tokens and energy is None:
        return None
    if not tokens:
        return round(_clamp(25 + 65 * energy), 1)
    score = 50.0
    if first_sentence.rstrip().rstrip(_CLOSERS).endswith("?"):
        score += 12
    if any(any(ch.isdigit() for ch in t) for t in tokens):
        score += 8
    if any(t in ("you", "your", "you're", "yourself") for t in tokens[:8]):
        score += 6
    cues = sum(1 for t in tokens if t in _HOOK_WORDS or t in _EXTREMES)
    cues += any(_has_phrase(tokens[:10], phrase) for phrase in _CURIOSITY)  # one promise, however worded
    score += 5 * min(3, cues)
    if tokens[0] in _CONJUNCTION_OPENERS:
        score -= 15
    elif tokens[0] in _LEANING_OPENERS:
        score -= 8
    if energy is not None:
        score += (energy - 0.5) * 30 * _SPEECH_ENERGY_SHARE
    return round(_clamp(score, 5, 95), 1)


def pacing_part(words_per_second: Optional[float], busy: Optional[float]) -> Optional[float]:
    """0-100 for the clip's pace: speech rate in the cut when it speaks, else its activity percentile."""
    if words_per_second is not None and words_per_second > 0:
        wps = words_per_second
        if 2.6 <= wps <= 3.6:
            return 90.0
        if wps < 2.6:  # slack: 40 at 1.6 words a second, less below
            return round(_clamp(40 + (wps - 1.6) * 50, 10, 90), 1)
        return round(_clamp(90 - (wps - 3.6) * 20, 60, 90), 1)  # dense talk is a smaller fault than dead air
    if busy is not None:
        return round(_clamp(30 + 60 * busy), 1)
    return None


def completeness_part(last_text: str, duration: float, speech: bool) -> Optional[float]:
    """0-100 for whether the clip is a whole thing: it ends on a finished sentence, at a Short's length."""
    if not math.isfinite(duration) or duration <= 0:
        return None
    score = 60.0
    if speech:
        ended = last_text.rstrip().rstrip(_CLOSERS).endswith(_SENTENCE_END)
        score = 85.0 if ended else 45.0
    if duration < 12:
        score -= 25
    elif duration < 18:
        score -= 10
    elif duration > 60:
        score -= 10
    return round(_clamp(score), 1)


def story_part(moment_score: float, judged: bool) -> Optional[float]:
    """The judge's own rating, stretched over the range kept clips use (see the module notes)."""
    if not judged or not math.isfinite(moment_score):
        return None
    return round(_clamp((moment_score - 50.0) * 2.0), 1)


_PHRASES = {
    "hook": ("a strong opening line", "a slow open"),
    "hook_visual": ("opens on action", "a slow open"),
    "pacing": ("tight pacing", "slack pacing"),
    "pacing_visual": ("keeps moving", "a quiet stretch"),
    "completeness": ("ends on a finished line", "ends mid-thought"),
    "story": ("stands on its own", "a thin story"),
    "relevance": ("right on what you asked", "only near what you asked"),
}


def reason(parts: dict, speech: bool) -> str:
    """One line from the strongest measured parts and, when one is weak, the weakest."""
    measured = {k: v for k, v in parts.items() if v is not None}
    if not measured:
        return ""

    def phrase(key: str, good: bool) -> str:
        variant = f"{key}_visual" if not speech and f"{key}_visual" in _PHRASES else key
        return _PHRASES[variant][0 if good else 1]

    strong = [k for k, v in sorted(measured.items(), key=lambda kv: -kv[1]) if v >= 70][:2]
    weakest = min(measured, key=lambda k: measured[k])
    weak = weakest if measured[weakest] < 55 and weakest not in strong else None
    if strong:
        text = " and ".join(phrase(k, True) for k in strong)
        text = text[0].upper() + text[1:]
        return f"{text}, but {phrase(weak, False)}." if weak else f"{text}."
    if weak:
        text = phrase(weak, False)
        return f"{text[0].upper()}{text[1:]}, and nothing stands out."
    return "Steady, but nothing stands out."


def clip_score(*, kind: str, moment_score: float, judged: bool, words: Sequence[Word], start: float, end: float,
               duration: float, signals=None, relevance: Optional[float] = None) -> dict:
    """``{"score", "reason", "parts"}`` for one clip. ``words`` are the clip's own, on the clip's clock (the cut as
    rendered); ``start``/``end`` are where it was cut from in the source, for the activity measures; ``duration`` is
    the finished length; ``judged`` says the picker was an AI judge (so ``moment_score`` is its 0-100)."""
    speech = kind == "speech" and bool(words)
    values = _interest(signals) if signals is not None else np.zeros(0)
    # A talking head's opening is judged on the voice: its motion is the speaker's hands.
    lively = _voice(signals) if speech and signals is not None else values
    opening_energy = _window_mean(lively, start, min(end, start + _HOOK_SECONDS)) if lively.size else None
    clip_energy = _window_mean(values, start, end) if values.size else None
    energy = _percentile(lively, opening_energy) if opening_energy is not None else None
    busy = _percentile(values, clip_energy) if clip_energy is not None else None
    opening = " ".join(w.text for w in words[:14]) if speech else ""
    spoken = len([w for w in words if w.text.strip()]) if speech else 0
    parts = {
        "hook": hook_part(opening, energy),
        "pacing": pacing_part(spoken / duration if speech and duration > 0 else None, None if speech else busy),
        "completeness": completeness_part(words[-1].text if speech else "", duration, speech),
        "story": story_part(moment_score, judged),
        "relevance": None if relevance is None else round(_clamp(float(relevance)), 1),
    }
    measured = {k: v for k, v in parts.items() if v is not None and k != "relevance"}
    if not measured:
        return {"score": None, "reason": "", "parts": parts}
    total = sum(_WEIGHTS[k] for k in measured)
    blend = sum(_WEIGHTS[k] * v for k, v in measured.items()) / total
    if parts["relevance"] is not None:
        blend = (1 - _RELEVANCE_SHARE) * blend + _RELEVANCE_SHARE * parts["relevance"]
    if parts["story"] is None:
        blend *= _UNJUDGED_CAP
    return {"score": int(round(_clamp(blend))), "reason": reason(parts, speech), "parts": parts}
