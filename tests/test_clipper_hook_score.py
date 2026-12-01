"""The hook part measures a talking head's opening by what is said and how it is said, not by its hands.

Release-acceptance run 46354031232 scored every hook 41-53 ("a slow open"). Decomposed: none of the four openings
matched a single cue of the opening-line rules, so each score was 50 (or 35 after "But") plus (p - 0.5) x 30, where p
was the percentile of the first three seconds' motion-heavy activity in a static one-shot talk: the NASA speaker's arm
movements. After the fix the line decides and the voice adjusts it by half as much; the openings are still honestly
middling (an expository "Most of the ozone..." stays a slow open).
"""
import numpy as np

from app.clipper import scoring
from app.clipper.signals import Signals
from app.clipper.transcribe import Word

MAIN_1 = "Most of the ozone in our atmosphere is found up here in the stratosphere. We call this the ozone layer."
MAIN_2 = ("The interesting thing is the reason that stratosphere begins to warm up is because all of this radiation "
          "from the sun is being absorbed in the ozone layer up here.")
FREE_1 = ("But also some of the coldest temperatures that we see in the world are found about 50,000 feet above the "
          "ground in the tropics.")


def _signals(motion, loudness):
    n = len(motion)
    return Signals(duration=float(n), motion=np.asarray(motion, float), loudness=np.asarray(loudness, float),
                   brightness=np.full(n, 0.5), centroid=np.full(n, 0.5), centroid_weight=np.ones(n), cuts=[])


def _words(text, rate=2.8):
    return [Word(t, i / rate, (i + 0.9) / rate, 1.0) for i, t in enumerate(text.split())]


def _hook(text, signals):
    words = _words(text + " " + "and that is how it works in the end. " * 6)
    return scoring.clip_score(kind="speech", moment_score=85, judged=True, words=words, start=10, end=35,
                              duration=len(words) / 2.8, signals=signals)["parts"]["hook"]


def test_a_talking_heads_hands_do_not_move_its_hook():
    rng = np.random.default_rng(7)
    loudness = rng.uniform(0.4, 0.6, 120)
    still = np.zeros(120)
    waving = still.copy()
    waving[10:13] = 5.0  # the speaker gestures through the opening
    assert _hook(MAIN_1, _signals(still, loudness)) == _hook(MAIN_1, _signals(waving, loudness))


def test_a_lively_voice_lifts_the_opening_by_at_most_half_as_much():
    quiet, loud = np.full(120, 0.5), np.full(120, 0.5)
    quiet[10:13], loud[10:13] = 0.1, 0.9
    low, high = _hook(MAIN_1, _signals(np.zeros(120), quiet)), _hook(MAIN_1, _signals(np.zeros(120), loud))
    assert high > low and high - low <= 15


def test_the_run_openings_are_scored_on_their_words():
    neutral = None  # no signals: the line alone
    assert scoring.hook_part(MAIN_1, neutral) == 50.0  # an expository statement: still a slow open
    assert scoring.hook_part(MAIN_2, neutral) == 55.0  # promises a reason
    # An extreme and a number past the old 14-word window, after a "But also" that still costs.
    assert scoring.hook_part(FREE_1, neutral) == 48.0
    assert scoring.hook_part("Why does nobody tell you this?", neutral) > 70


def test_footage_without_speech_still_scores_its_activity():
    assert scoring.hook_part("", 0.9) == round(25 + 65 * 0.9, 1)
