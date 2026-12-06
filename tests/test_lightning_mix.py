import re

from app.motion import lightning_mix as lm

WORDS = [["The", 0.0, 0.14], ["ranger", 0.14, 0.56], ["was", 0.56, 0.92], ["fishing", 0.92, 1.38], ["when", 1.38, 1.82],
         ["lightning", 1.82, 2.36], ["hit", 2.36, 2.7], ["him,", 2.7, 3.08], ["and", 3.08, 3.42], ["set", 3.42, 3.7],
         ["his", 3.7, 3.9], ["hair", 3.9, 4.14], ["on", 4.14, 4.3], ["fire.", 4.3, 4.7]]


def test_plan_puts_the_strike_and_flames_on_their_words():
    t = lm.plan(WORDS)
    assert t["lightning"] == 1.82 + lm.LEAD and t["hair"] == 3.9 + lm.LEAD
    assert t["lightning"] < t["cut1"] < t["cut2"] < t["hair"] < t["fire_end"] < t["end"]
    assert 6 <= t["end"] <= 8


def _captions(keys=frozenset({1.82})):
    """The caption events of the story look: (start, the ASS text) per event."""
    ass = lm.caption_ass(WORDS, keys, 0.41)
    rows = [line.split(",", 9) for line in ass.splitlines() if line.startswith("Dialogue:") and ",Caption," in line]
    return [(row[1], row[9]) for row in rows]


def test_spoken_numbers_become_digits_in_the_captions_small_ones_stay_words():
    from app.motion.audio import spoken_digits
    cases = {"sixty-seventh": "67th", "seventh,": "7th,", "nineteen forty-two,": "1942,", "twenty-two": "22",
             "seven hundred and twenty": "720", "two thousand five": "2005", "twenty-first": "21st",
             "twelfth": "12th", "three": "3", "one": None, "first": None, "second": None, "time": None, "with": None}
    for said, shown in cases.items():
        assert spoken_digits(said.split()) == shown, said
    words = [["Later", 0.0, 0.3], ["it", 0.3, 0.4], ["was", 0.4, 0.5], ["the", 0.5, 0.6], ["sixty-seventh", 0.6, 1.2],
             ["bear.", 1.2, 1.5], ["In", 1.6, 1.7], ["nineteen", 1.7, 2.0], ["forty-two,", 2.0, 2.5], ["the", 2.5, 2.6],
             ["first", 2.6, 2.9], ["one.", 2.9, 3.1]]
    shown = lm.digits(words)
    assert [w[0] for w in shown] == ["Later", "it", "was", "the", "67th", "bear.", "In", "1942,", "the", "first",
                                     "one."]
    assert shown[7][1:] == [1.7, 2.5]  # the whole spoken span, from its first word (keys name words by start)
    got = lm.caption_ass(words, {0.6}, 0.41)
    assert "67th" in got and "sixty" not in got and "\\c&H3B5BFF&\\fscx" in got.split("67th")[0].rsplit("{", 1)[1]


def test_story_captions_are_one_line_phrases_of_two_to_four_words_on_the_words_times():
    got = _captions()
    assert len(got) == len(WORDS)  # one event per spoken word: the highlight moves on the word's own time
    plain = [re.sub(r"\{[^}]*\}", "", text) for _, text in got]
    phrases = [plain[k] for k in (0, 2, 4, 6, 8, 11)]  # a phrase too wide at full size is split, never shrunk
    assert phrases == ["The ranger", "was fishing", "when lightning", "hit him,", "and set his", "hair on fire."]
    assert all("\\N" not in text for _, text in got)  # never a second line
    assert all(f"\\pos(540,{round(1920 * 0.41)})" in text for _, text in got)  # one fixed line


def test_each_phrase_pops_in_once_and_the_spoken_word_turns_yellow_without_resizing():
    got = _captions()
    pops = [k for k, (_, text) in enumerate(got) if "\\t(0,70," in text]
    assert pops == [0, 2, 4, 6, 8, 11]  # the overshoot plays on a phrase's first word only, and settles by 120 ms
    assert all("\\t(70,120," in got[k][1] for k in pops)
    for k, (_, text) in enumerate(got):
        tokens = re.findall(r"\{([^}]*)\}([^{]+)", text)
        spoken = [w.strip() for tags, w in tokens if "\\c&H00E5FF&" in tags]
        assert spoken == [WORDS[k][0]]  # exactly the word being said is yellow
    # sizes never change between the words of a phrase (no reflow): only colours do
    sizes = lambda text: re.findall(r"\\fscx(\d+)\\fscy\d+\}", text)  # noqa: E731
    assert sizes(got[9][1]) == sizes(got[10][1]) and sizes(got[9][1])  # "and set his" after its first word


def test_the_beats_key_words_stay_red_and_larger_and_every_phrase_fits_the_width_at_full_size():
    from PIL import ImageFont
    got = _captions()
    assert {re.search(r"\\fs(\d+)", text).group(1) for _, text in got} == {"128"}  # never shrunk
    for _, text in got[4:6]:  # "when lightning": "lightning" is the key word
        tags = dict((w.strip(), t) for t, w in re.findall(r"\{([^}]*)\}([^{]+)", text))
        assert "\\fscx112\\fscy112" in tags["lightning"] and "\\fscx100" in tags["when"]
    assert "\\c&H3B5BFF&" in dict((w.strip(), t) for t, w in re.findall(r"\{([^}]*)\}([^{]+)", got[4][1]))["lightning"]
    face = ImageFont.truetype(str(lm.FONT), 1000)
    for _, text in got:
        size = int(re.search(r"\\fs(\d+)", text).group(1))
        width = face.getlength(re.sub(r"\{[^}]*\}", "", text)) / sum(face.getmetrics()) * size * 1.12
        assert width <= 1080 - 2 * 24
