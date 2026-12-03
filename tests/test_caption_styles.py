"""Caption styles as data, turned into ASS: fast checks that need no ffmpeg and no installed font.

The slow tier (tests/test_caption_styles_render.py) draws each style through the real libass.
"""
import re

import pytest

from app.clipper import caption_styles, captions, editor
from app.clipper.transcribe import Word

_TAG = re.compile(r"\{[^}]*\}")


def _words(text, start=0.5, step=0.4, length=0.3):
    return [Word(token, start + i * step, start + i * step + length, 0.95) for i, token in enumerate(text.split())]


def _caption_lines(ass):
    return [line for line in ass.splitlines() if line.startswith("Dialogue: 1,")]


def _body(event):
    """The text of a caption event after its leading position/size block."""
    return event.split(",,", 1)[1].split("}", 1)[1]


@pytest.fixture
def any_script(monkeypatch):
    # CI's fast job has no Devanagari font, so drawability is decided by the test, not the machine.
    monkeypatch.setattr(captions, "is_renderable", lambda text: True)


def test_every_style_is_a_named_data_entry_and_unknown_names_get_the_default():
    assert caption_styles.DEFAULT == "bold"
    assert set(caption_styles.NAMES) == {"bold", "minimal", "karaoke", "pop", "boxed", "twotone"}
    assert caption_styles.get("nope") is caption_styles.BOLD
    assert caption_styles.get(None) is caption_styles.BOLD
    assert caption_styles.get(" Karaoke ") is caption_styles.KARAOKE
    assert [s["name"] for s in caption_styles.catalogue()] == list(caption_styles.NAMES)
    assert all(s["label"] and s["blurb"] for s in caption_styles.catalogue())


def test_the_default_style_writes_exactly_the_original_caption_style_line():
    ass = captions.build_ass(_words("one two"), "", 5.0, "Font")
    assert "Style: Caption,Font,92,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,8,3,5,40,40,0,-1" in ass
    assert ass == captions.build_ass(_words("one two"), "", 5.0, "Font", caption_style="bold")
    assert ass == captions.build_ass(_words("one two"), "", 5.0, "Font", caption_style="no-such-style")
    assert "CaptionBox" not in ass


@pytest.mark.parametrize("name", caption_styles.NAMES)
def test_every_style_stays_inside_the_measured_caption_envelope(name):
    """The framed layout reserves room for two lines of the default at its 112% highlight plus outline and shadow.
    No style may reach further, or its captions would run into the credit or the picture."""
    style = caption_styles.STYLES[name]
    bold = caption_styles.BOLD

    def ink(s):
        return s.size * max(1.0, s.grow) + max(s.outline + s.shadow + s.blur, s.box_pad)

    assert ink(style) <= ink(bold) + 1e-9
    assert style.max_words >= 1 and style.line_chars >= 12


@pytest.mark.parametrize("name", caption_styles.NAMES)
@pytest.mark.parametrize("text", ["Why's this so hard? It's 100% about the first line, isn't it?",
                                  "प्रधानमंत्री ने कहा कि हमें 2026 तक iPhone जैसी चीज़ें बनानी हैं। बहुत बहुत धन्यवाद।"])
def test_tags_only_ever_sit_between_words(name, text, any_script):
    """A tag splits libass's shaping run: inside a Devanagari word it would break a conjunct or an i-matra."""
    words = _words(text)
    events = _caption_lines(captions.build_ass(words, "", 30.0, "Font", caption_style=name))
    assert events
    spoken = {captions._safe(w.text) for w in words}
    spoken |= {t.upper() for t in spoken}
    for event in events:
        body = _body(event).replace("\\N", " ")
        for tag in _TAG.finditer(body):
            before = body[tag.start() - 1] if tag.start() else " "
            after = body[tag.end()] if tag.end() < len(body) else " "
            assert before in " }" or after in " {", f"{name}: a tag inside a word in {event}"
        for token in _TAG.sub("", body).split():
            assert token in spoken, f"{name}: {token!r} is not a whole word of the line"


def test_karaoke_fills_each_word_over_exactly_its_spoken_time():
    words = [Word("one", 1.00, 1.30), Word("two", 1.50, 1.62), Word("three", 1.90, 2.40)]
    events = _caption_lines(captions.build_ass(words, "", 10.0, "Font", caption_style="karaoke"))
    assert len(events) == 1, "one event per line: the fill moves, the line does not"
    event = events[0]
    assert event.startswith("Dialogue: 1,0:00:01.00,")
    assert "\\1c&H00E5FF&\\2c&HFFFFFF&" in event
    steps = re.findall(r"\{(\\k(\d+))?\\kf(\d+)\}(\w+)", _body(event))
    assert [(gap, fill, word) for _, gap, fill, word in steps] == [("", "30", "ONE"), ("20", "12", "TWO"),
                                                                   ("28", "50", "THREE")]


def test_karaoke_rounding_never_drifts_over_a_long_line():
    words = [Word(f"w{i}", 0.333 * i, 0.333 * i + 0.21) for i in range(3)]
    body = _body(_caption_lines(captions.build_ass(words, "", 10.0, "Font", caption_style="karaoke"))[0])
    total = sum(int(n) for n in re.findall(r"\\kf?(\d+)", body))
    assert total == round((words[-1].end - words[0].start) * 100)


def test_pop_shows_words_as_they_arrive_and_keeps_the_rest_in_place():
    words = _words("one two three")
    events = _caption_lines(captions.build_ass(words, "", 10.0, "Font", caption_style="pop"))
    assert len(events) == 3
    first, second, third = (_body(e) for e in events)
    assert "\\fscx70\\fscy70\\t(0,80,\\fscx107\\fscy107)\\t(80,150,\\fscx100\\fscy100)" in first
    # Words not yet said are drawn fully transparent rather than left out, so the line never reflows.
    assert first.index("ONE") < first.index("\\alpha&HFF&") < first.index("TWO")
    assert "\\alpha&HFF&" in second and second.index("\\alpha&HFF&") < second.index("THREE")
    assert "\\alpha" not in third


def test_minimal_dims_what_is_still_to_come_and_fades_each_line_in_once():
    events = _caption_lines(captions.build_ass(_words("One two three four"), "", 10.0, "Font",
                                               caption_style="minimal"))
    assert len(events) == 4
    assert all("\\blur4" in e for e in events)
    assert "\\fad(90,0)" in events[0] and not any("\\fad" in e for e in events[1:])
    assert "One" in _body(events[0]) and "ONE" not in _body(events[0]), "minimal keeps the speaker's case"
    assert "\\alpha&H9A&" in events[0] and "\\alpha" not in events[-1]


def test_boxed_switches_the_spoken_word_to_an_opaque_box_style():
    ass = captions.build_ass(_words("one two"), "", 10.0, "Font", caption_style="boxed")
    box = next(line for line in ass.splitlines() if line.startswith("Style: CaptionBox,"))
    fields = box.split(",")
    assert fields[15] == "3", "BorderStyle 3 draws a box in the outline colour"
    assert fields[5] == "&H0000E5FF" and fields[16] == "8"
    first = _body(_caption_lines(ass)[0])
    assert first.startswith("{\\rCaptionBox\\fs") and "{\\r\\fs" in first


def test_twotone_keeps_numbers_and_the_key_word_in_the_accent():
    assert captions._emphasised(["IT'S", "100%", "REAL"]) == {1}
    assert captions._emphasised(["the", "incredible", "part"]) == {1}
    assert captions._emphasised(["it", "is", "everything"]) == set(), "long filler is not a key word"
    assert captions._emphasised(["we", "go", "now"]) == set()
    assert captions._emphasised(["प्रधानमंत्री", "ने", "कहा"]) == {0}
    assert captions._emphasised(["२०२६", "तक"]) == {0}, "Devanagari digits are numbers too"
    events = _caption_lines(captions.build_ass(_words("we made 500"), "", 10.0, "Font", caption_style="twotone"))
    assert len(events) == 3
    for event in events:
        tags_before_number = re.findall(r"\{([^}]*)\}500", _body(event))
        assert tags_before_number and "\\c&H00E5FF&" in tags_before_number[0], "the number stays yellow throughout"
        assert "we" in _body(event), "two-tone keeps the speaker's case"


def test_devanagari_lines_are_measured_in_visible_columns_and_never_split_a_word(any_script):
    assert captions.visual_len("प्रधानमंत्री") == 9  # 12 code points; the viramas and the anusvara take no column
    assert captions.visual_len("कि") == 2 and captions.visual_len("कु") == 1
    assert captions.visual_len("Hello") == 5
    line = "प्रधानमंत्री ने समझाया".split()
    broken = captions._line_breaks(line)
    assert len(broken) == 2 and " ".join(broken).split() == line
    # Counted in code points the three words would not fit a 16-column line; counted as drawn, two of them do.
    assert captions._line_breaks("वह बहुत अच्छा है".split()) == ["वह बहुत अच्छा है"]


def test_a_danda_ends_a_caption_line_and_a_spaced_off_danda_joins_its_word(any_script):
    words = [Word("यह", 0.0, 0.2), Word("सच", 0.25, 0.5), Word("है", 0.55, 0.7), Word("।", 0.7, 0.72),
             Word("अब", 0.9, 1.1), Word("चलो", 1.15, 1.4)]
    normalised = captions._normalised_words(words)
    assert [w.text for w in normalised] == ["यह", "सच", "है।", "अब", "चलो"]
    groups = captions.group_words(normalised)
    assert [[w.text for w in g] for g in groups] == [["यह", "सच", "है।"], ["अब", "चलो"]]


def test_a_line_no_installed_font_can_draw_is_left_out(monkeypatch):
    monkeypatch.setattr(captions, "is_renderable", lambda text: False)
    assert not _caption_lines(captions.build_ass(_words("नमस्ते दुनिया"), "", 10.0, "Font"))
    # A line of numbers alone needs no script coverage.
    assert _caption_lines(captions.build_ass(_words("2026 100"), "", 10.0, "Font"))


@pytest.mark.parametrize("name", caption_styles.NAMES)
def test_caption_events_never_overlap_in_any_style(name):
    words = _words("this is a much longer line of words that runs across several groups of captions", step=0.2,
                   length=0.5)
    rows = [line.split(",") for line in _caption_lines(captions.build_ass(words, "", 30.0, "Font",
                                                                        caption_style=name))]
    for current, following in zip(rows, rows[1:]):
        assert captions._seconds(current[2]) <= captions._seconds(following[1])


def test_the_editor_spec_takes_a_caption_style():
    manifest = {"duration_s": 10.0, "captions": [], "edit": None}
    assert editor.validate_spec({"captions": {"style": "karaoke"}}, manifest, []) == {"captions": {"style": "karaoke"}}
    with pytest.raises(editor.SpecError, match="captions.style"):
        editor.validate_spec({"captions": {"style": "comic-sans"}}, manifest, [])
    assert "clip_caption_style" in editor._RENDER_SETTINGS, "a re-render keeps the clip's look"


def test_a_hinglish_line_is_drawn_when_both_scripts_have_a_font(monkeypatch):
    """Spoken Hindi is full of English words. Judged as one line, the Devanagari read as foreign to the Latin font and
    the whole line was dropped from the clip."""
    from app.transformers import fonts

    monkeypatch.setattr(fonts, "has_devanagari_font", lambda: True)
    words = _words("हमने सिर्फ़ 30 दिनों में यह iPhone ऐप बनाया")
    events = _caption_lines(captions.build_ass(words, "", 30.0, "Font"))
    assert any("IPHONE" in e and "बनाया" in e for e in events)
    monkeypatch.setattr(fonts, "has_devanagari_font", lambda: False)
    assert not _caption_lines(captions.build_ass(words, "", 30.0, "Font")), "no Devanagari font: no boxes"
    assert _caption_lines(captions.build_ass(_words("only latin words here"), "", 30.0, "Font"))
    assert not _caption_lines(captions.build_ass(_words("שלום עולם"), "", 30.0, "Font")), "Hebrew: no font, no boxes"
