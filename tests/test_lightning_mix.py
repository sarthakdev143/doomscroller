from app.motion import lightning_mix as lm

WORDS = [["The", 0.0, 0.14], ["ranger", 0.14, 0.56], ["was", 0.56, 0.92], ["fishing", 0.92, 1.38], ["when", 1.38, 1.82],
         ["lightning", 1.82, 2.36], ["hit", 2.36, 2.7], ["him,", 2.7, 3.08], ["and", 3.08, 3.42], ["set", 3.42, 3.7],
         ["his", 3.7, 3.9], ["hair", 3.9, 4.14], ["on", 4.14, 4.3], ["fire.", 4.3, 4.7]]


def test_plan_puts_the_strike_and_flames_on_their_words():
    t = lm.plan(WORDS)
    assert t["lightning"] == 1.82 + lm.LEAD and t["hair"] == 3.9 + lm.LEAD
    assert t["lightning"] < t["cut1"] < t["cut2"] < t["hair"] < t["fire_end"] < t["end"]
    assert 6 <= t["end"] <= 8


def test_a_long_phrase_shrinks_to_fit_the_frame_a_short_one_keeps_the_full_size():
    from PIL import ImageFont
    assert lm.caption_size("on fire") == lm.CAPTION_SIZE
    for text in ("The ranger was fishing", "when lightning hit him"):
        size = lm.caption_size(text)
        assert size < lm.CAPTION_SIZE
        assert ImageFont.truetype(str(lm.FONT), size).getlength(text) <= lm.CAPTION_FIT * 1080 + 1


def test_captions_are_short_phrases_on_the_words_times():
    got = lm.phrases(WORDS)
    assert [p[0] for p in got] == ["The ranger was fishing", "when lightning hit him", "and set his", "hair on fire"]
    assert all(2 <= len(p[0].split()) <= 4 for p in got)
    assert got[1][1] == 1.38 and got[0][2] == got[1][1]  # on screen from its first word until the next phrase
    assert got[-1][2] == 4.7 + 0.6
    assert all(s < e for _, s, e in got)
