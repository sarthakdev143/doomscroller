"""Translated captions (app/clipper/translate.py) end to end with fakes: lines on the speech's clock, one AI call per
clip, the one failure rule (a language not translated completely is left out with a note), the renderer drawing whole
translated lines in the caption look, the seam's renditions and manifest, and re-rendering a translated version. Also
the languages added to the registry on 2026-12-02. No real AI, speech-to-text or ffmpeg call."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pytest

from app.clipper import ai, captions, editor, languages, moments, render, standalone, translate
from app.clipper.edit import CARD, PUNCH, STAT, Beat, EditPlan
from app.clipper.media import MediaInfo
from app.clipper.moments import Moment
from app.clipper.render import ClipPlan
from app.clipper.transcribe import Word
from app.config import settings

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
SAID = "We moved to Lisbon. It cost half as much, and the food was better every single day"


def _words(text=SAID, start=10.0, step=0.4, pause_after=None):
    out, t = [], start
    for i, token in enumerate(text.split()):
        out.append(Word(token, t, t + step - 0.05, 0.95))
        t += step + (1.0 if pause_after is not None and i == pause_after else 0.0)
    return out


# ---- lines on the speech's clock --------------------------------------------------------------------------------

def test_lines_end_at_a_sentence_a_clause_a_pause_or_their_length():
    lines = translate.phrases(_words())
    assert [t for _, _, t in lines] == ["We moved to Lisbon.", "It cost half as much,",
                                        "and the food was better every single", "day"]
    assert lines[0][0] == 10.0 and lines[0][1] == pytest.approx(11.55), "each line keeps its own speech's times"
    paused = translate.phrases(_words("one two three four", pause_after=1))
    assert [t for _, _, t in paused] == ["one two", "three four"], "a pause ends a line"
    assert translate.phrases([]) == []


def test_a_line_maps_onto_the_cut_and_one_whose_speech_was_cut_is_gone():
    lines = [(10.0, 11.5, "uno"), (12.0, 13.0, "dos"), (20.0, 21.0, "tres")]
    cues = render.phrase_cues(lines, [(10.0, 11.0), (12.5, 14.0)], 1.0)
    assert cues == [(0.0, 1.0, "uno"), (1.0, 1.5, "dos")]  # "tres" was cut; "dos" keeps only what plays
    fast = render.phrase_cues(lines[:1], [(10.0, 11.0)], 1.25)
    assert fast == [(0.0, pytest.approx(0.8), "uno")]


# ---- one AI call per clip, and the one failure rule ---------------------------------------------------------------

def _reply(**langs):
    def ask_json(prompt, **kw):
        _reply.prompts.append(prompt)
        return langs
    _reply.prompts = []
    return ask_json


SPANISH = {"lines": ["Nos mudamos a Lisboa.", "Costaba la mitad,", "y la comida era mejor cada", "día"],
           "hook": "La mitad de precio", "title": "Por qué nos mudamos a Lisboa", "reveal": "Comida mejor",
           "description": "Una mudanza que salió bien.", "hashtags": ["lisboa", "mudanza"], "cards": ["MITAD", "40%"]}
TEXT = dict(hook="Half the price", title="Why we moved to Lisbon", reveal="Better food",
            description="A move that worked.", tags=["#lisbon", "#shorts"],
            beats=[(11.0, "HALF", ""), (12.0, "", ""), (13.0, "40%", "")])


def test_a_complete_translation_is_kept_on_the_speech_clock(monkeypatch):
    monkeypatch.setattr(translate.ai, "ask_json", _reply(es=SPANISH))
    lines = translate.phrases(_words())
    got = translate.translate_clip(["es"], spoken="en", lines=lines, **TEXT)
    assert len(_reply.prompts) == 1, "one call per clip"
    es = got["es"]
    assert [(s, e) for s, e, _ in es["lines"]] == [(s, e) for s, e, _ in lines]
    assert es["lines"][0][2] == "Nos mudamos a Lisboa." and es["title"] == "Por qué nos mudamos a Lisboa"
    assert es["beats"] == [(11.0, "MITAD", ""), (12.0, "", ""), (13.0, "40%", "")], "a punch has no words"
    assert "Spanish (Español" in _reply.prompts[0] and "[2] and the food" in _reply.prompts[0]


def test_every_language_asked_goes_in_the_same_call_and_each_stands_or_falls_alone(monkeypatch):
    short = {**SPANISH, "lines": SPANISH["lines"][:3]}  # one line missing: never half-translated
    latin_tamil = {**SPANISH}  # "Tamil" written in Latin letters: the wrong script
    untranslated = {**SPANISH, "lines": [t for _, _, t in translate.phrases(_words())]}
    monkeypatch.setattr(translate.ai, "ask_json", _reply(es=short, ta=latin_tamil, fr=untranslated, de=SPANISH))
    got = translate.translate_clip(["es", "ta", "fr", "de"], spoken="en", lines=translate.phrases(_words()), **TEXT)
    assert list(got) == ["de"] and len(_reply.prompts) == 1


def test_an_empty_field_must_stay_empty_and_a_shown_one_must_not(monkeypatch):
    no_hook = {**SPANISH, "hook": ""}
    monkeypatch.setattr(translate.ai, "ask_json", _reply(es=no_hook))
    assert translate.translate_clip(["es"], spoken="en", lines=translate.phrases(_words()), **TEXT) == {}


def test_no_answer_or_a_busy_ai_leaves_the_clip_as_it_is(monkeypatch):
    monkeypatch.setattr(translate.ai, "ask_json", lambda prompt, **kw: None)
    assert translate.translate_clip(["es"], spoken="en", lines=[], **TEXT) == {}

    def busy(prompt, **kw):
        raise ai.AIBusy(60)

    monkeypatch.setattr(translate.ai, "ask_json", busy)
    assert translate.translate_clip(["es"], spoken="en", lines=[], **TEXT) == {}
    asked = []
    monkeypatch.setattr(translate.ai, "ask_json", lambda prompt, **kw: asked.append(prompt))
    assert translate.translate_clip(["en", "xx"], spoken="en", lines=[], **TEXT) == {} and not asked, \
        "the speech's own language and unknown codes are never asked for"


def test_an_indic_translation_is_checked_against_its_own_script(monkeypatch):
    tamil = {"lines": ["நாங்கள் லிஸ்பனுக்கு சென்றோம்."], "hook": "பாதி விலை", "title": "லிஸ்பன்", "reveal": "",
             "description": "", "hashtags": ["லிஸ்பன்"], "cards": []}
    monkeypatch.setattr(translate.ai, "ask_json", _reply(ta=tamil))
    got = translate.translate_clip(["ta"], spoken="en", lines=[(1.0, 2.0, "We moved to Lisbon.")], hook="Half price",
                                   title="Lisbon", reveal="", description="", tags=[])
    assert got["ta"]["lines"] == [(1.0, 2.0, "நாங்கள் லிஸ்பனுக்கு சென்றோம்.")]
    assert translate.missing_note(2, "ta") == "Clip 2 has no Tamil version: the AI could not translate it."


def test_a_beat_without_its_translation_is_dropped_never_shown_in_the_original():
    beats = [Beat(11.0, "HALF", CARD), Beat(12.0, "", PUNCH), Beat(13.0, "40%", STAT, "cheaper")]
    out = translate.translated_beats(beats, [(13.0, "40%", "más barato")])
    assert [(b.at, b.text, b.label) for b in out] == [(12.0, "", ""), (13.0, "40%", "más barato")]


# ---- the renderer draws whole lines in the caption look ------------------------------------------------------------

def test_translated_lines_are_whole_lines_in_the_looks_colours_never_timed_word_by_word():
    ass = captions.build_ass([], "", 10.0, "Arial", None, phrases=[(0.5, 2.0, "Nos mudamos a Lisboa."),
                                                                   (2.0, 3.5, "Costaba la mitad,")],
                             caption_style="karaoke")
    lines = [line for line in ass.splitlines() if line.startswith("Dialogue: 1,")]
    assert len(lines) == 2, "one event per line, not one per word"
    assert not any("\\k" in line or "\\c" in line or "\\t(" in line for line in lines)
    assert "NOS MUDAMOS A LISBOA." not in ass, "karaoke is sentence case"
    bold = captions.build_ass([], "", 10.0, "Arial", None, phrases=[(0.5, 2.0, "Nos mudamos a Lisboa.")])
    assert "NOS MUDAMOS" in bold, "the bold look's capitals"
    words = [Word("hello", 0.5, 0.9)]
    assert "hello".upper() in captions.build_ass(words, "", 5.0, "Arial", None, phrases=[(0.5, 2.0, "hola")]), \
        "spoken words win: phrases are drawn only where there are none"


def _render_stubs(monkeypatch, tmp_path, captured):
    src = tmp_path / "src.mp4"
    src.write_bytes(b"0" * 20000)
    font = tmp_path / "font.ttf"
    font.write_bytes(b"ttf")
    info = MediaInfo(duration=40.0, width=1920, height=1080, fps=30.0, has_audio=True)
    from app.clipper.signals import Signals

    signals = Signals(duration=40.0, motion=np.zeros(40), loudness=np.zeros(40), brightness=np.full(40, 0.5),
                      centroid=np.full(40, 0.5), centroid_weight=np.ones(40), cuts=[])
    monkeypatch.setattr(render, "resolve_font", lambda configured, text: captured.setdefault("sample", text) and str(font))
    monkeypatch.setattr(render, "font_family", lambda *a, **k: "Arial")
    monkeypatch.setattr(render, "speaker_pieces", lambda *a, **k: [])
    monkeypatch.setattr(render, "_bright_sharp_opening_offset", lambda *a, **k: 0.0)
    monkeypatch.setattr(render, "hold_stops", lambda *a, **k: [])
    monkeypatch.setattr(render, "probe", lambda *a, **k: info)
    monkeypatch.setattr(render, "run_ffmpeg", lambda args, **k: Path(args[-1]).write_bytes(b"0" * 2048))

    def fake_build_ass(words, *a, **k):
        captured["words"], captured["phrases"] = list(words), list(k.get("phrases") or [])
        captured["summary"] = list(k.get("summary_cues") or [])
        return "[Script Info]\n"

    monkeypatch.setattr(render, "build_ass", fake_build_ass)
    return str(src), info, signals


def test_a_translated_render_draws_the_lines_on_the_cut_and_picks_the_translations_font(monkeypatch, tmp_path):
    captured = {}
    src, info, signals = _render_stubs(monkeypatch, tmp_path, captured)
    words = _words()
    edit = EditPlan(words=list(words), segments=[(10.0, 12.0), (13.0, 17.0)])
    render.render_moment(src, info, signals, Moment(10.0, 17.0, hook="பாதி விலை", kind="speech"), words,
                         str(tmp_path / "out.mp4"), edit=edit, captions=True, language="en",
                         phrases=[(10.0, 11.55, "நாங்கள் லிஸ்பனுக்கு சென்றோம்."), (12.4, 14.0, "பாதி")],
                         text_language="ta")
    assert captured["words"] == [] and captured["summary"] == []
    assert captured["phrases"] == [(0.0, pytest.approx(1.55), "நாங்கள் லிஸ்பனுக்கு சென்றோம்."),
                                   (pytest.approx(2.0), pytest.approx(3.0), "பாதி")]
    assert "We" not in captured["sample"] and "லிஸ்பனுக்கு" in captured["sample"], "the font follows what is drawn"


def test_captions_off_or_the_sources_own_captions_hide_translated_lines_too(monkeypatch, tmp_path):
    captured = {}
    src, info, signals = _render_stubs(monkeypatch, tmp_path, captured)
    edit = EditPlan(words=_words(), segments=[(10.0, 17.0)])
    render.render_moment(src, info, signals, Moment(10.0, 17.0, hook="Mira", kind="speech"), _words(), str(tmp_path / "o.mp4"),
                         edit=edit, captions=False, phrases=[(10.0, 11.0, "hola")], text_language="es")
    assert captured["phrases"] == []


def test_a_translated_line_captioned_clip_shows_only_translated_summary_lines(monkeypatch, tmp_path):
    """A clip captioned by its hook and summary lines (unproven word timings): its translated version's summary lines
    come from the translated title and description, and its font from them, never from the spoken Tamil words."""
    captured = {}
    src, info, signals = _render_stubs(monkeypatch, tmp_path, captured)
    tamil = [Word(t, 10.0 + i * 0.5, 10.4 + i * 0.5) for i, t in enumerate("இது ஒரு சின்ன கதை".split() * 4)]
    edit = EditPlan(words=[], segments=[(10.0, 22.0)], opening_words=tamil)
    moment = Moment(10.0, 22.0, kind="speech", hook="A small story", title="Why the village moved",
                    description="Everyone left in one night. Then they came back.")
    render.render_moment(src, info, signals, moment, [], str(tmp_path / "en.mp4"), edit=edit, captions=False,
                         language="ta", text_language="en")
    texts = [t for _, _, t in captured["summary"]]
    assert texts == ["Why the village moved", "Everyone left in one night"]
    assert "இது" not in captured["sample"]


def test_the_hinglish_closing_line_is_for_hindi_clips_only():
    moment = Moment(0.0, 20.0, kind="speech", title="Por qué nos mudamos")
    texts = [t for _, _, t in render._clean_vlog_summary_cues(moment, 20.0, "Mira esto", language="es")]
    assert "END TAK DEKHO" not in texts
    hindi = [t for _, _, t in render._clean_vlog_summary_cues(Moment(0.0, 20.0, kind="speech", title="Piyush Ka Surprise"),
                                                              20.0, "Kya Hua", language="hi")]
    assert "END TAK DEKHO" in hindi


# ---- the seam: each language rendered in every frame, kept in the manifest ----------------------------------------

def _speech_seam(monkeypatch, tmp_path):
    from app.clipper import produce
    from tests.test_clipper_saas import _Plan, _seam

    calls = _seam(monkeypatch, tmp_path, moments=[Moment(10.0, 30.0, title="Why we moved to Lisbon", hook="Half the price",
                                                         reveal="Better food", description="A move that worked.",
                                                         tags=("lisbon",), score=88.0, kind="speech")])
    edit = EditPlan(words=_words(), segments=[(10.0, 30.0)], beats=[Beat(11.0, "HALF", CARD)])

    def produce_clip(src_, info, signals, moment, words, out_path, **kw):
        Path(out_path).write_bytes(b"clip")
        return produce.Produced(plan=_Plan(20.0), edit=edit, credit="Stock video from Pixabay: Ana.")

    rendered = []

    def render_edit(src, info, signals, moment, words, out_path, own, **kw):
        rendered.append({"aspect": settings.clip_aspect, "out": Path(out_path).name, "hook": moment.hook,
                         "description": moment.description, "beats": [(b.at, b.text) for b in own.beats], **kw})
        Path(out_path).write_bytes(b"clip")
        return produce.Produced(plan=_Plan(20.0), edit=own)

    monkeypatch.setattr(standalone, "produce_clip", produce_clip)
    monkeypatch.setattr(standalone, "render_edit", render_edit)
    return calls, rendered


def test_each_clip_comes_in_each_language_in_every_frame_with_its_own_words(monkeypatch, tmp_path):
    calls, rendered = _speech_seam(monkeypatch, tmp_path)
    spanish = {**SPANISH, "cards": ["MITAD"]}
    monkeypatch.setattr(translate.ai, "ask_json", _reply(es=spanish, ta={"lines": []}))
    result = standalone.clip_to_directory("x", tmp_path / "job", count=1, aspects=["9:16", "1:1"],
                                          caption_languages=["es", "ta", "es", "xx"])
    clip = result["clips"][0]
    frames = [(r["aspect"], r.get("language", "")) for r in clip["renditions"]]
    assert frames == [("1:1", ""), ("9:16", "es"), ("1:1", "es")]
    es = clip["renditions"][1]
    assert es["title"] == "Por qué nos mudamos a Lisboa" and es["hashtags"] == ["#lisboa", "#mudanza", "#shorts"]
    assert es["description"] == "Una mudanza que salió bien. Stock video from Pixabay: Ana.", "credits stay"
    assert Path(es["path"]).name.endswith("_9x16_es.mp4") and Path(es["path"]).is_file()
    assert "Clip 1 has no Tamil version: the AI could not translate it." in result["warnings"]
    spoken = [r for r in rendered if r.get("text_language") == "es"]
    assert len(spoken) == 2 and spoken[0]["hook"] == "La mitad de precio" and spoken[0]["beats"] == [(11.0, "MITAD")]
    assert spoken[0]["phrases"][0] == (10.0, pytest.approx(11.55), "Nos mudamos a Lisboa.")
    assert [r for r in rendered if not r.get("text_language")][0].get("phrases") is None
    kept = calls["bundle"][0]["translations"]
    assert list(kept) == ["es"] and kept["es"]["lines"][0][2] == "Nos mudamos a Lisboa."
    assert kept["es"]["description"] == "Una mudanza que salió bien.", "the summary lines read it: no credits in it"
    assert spoken[0]["description"] == "Una mudanza que salió bien.", "the summary lines' fallback is translated too"
    assert len(_reply.prompts) == 1 and "Tamil" in _reply.prompts[0]


def test_without_caption_languages_nothing_is_asked_and_nothing_changes(monkeypatch, tmp_path):
    _speech_seam(monkeypatch, tmp_path)
    monkeypatch.setattr(translate.ai, "ask_json", lambda *a, **k: pytest.fail("no translation was asked for"))
    clip = standalone.clip_to_directory("x", tmp_path / "job", count=1)["clips"][0]
    assert clip["renditions"] == []
    assert standalone.capabilities()["translated_captions"] is True


# ---- re-rendering a translated version from the manifest ----------------------------------------------------------

def _translated_bundle(monkeypatch, tmp_path):
    from tests.test_clipper_editor import INFO, _edit, _fake_ffmpeg

    monkeypatch.setattr(editor, "run_ffmpeg", _fake_ffmpeg([]))
    words, plan = _edit()
    clip = tmp_path / "out" / "clip_01_100_120.mp4"
    clip.parent.mkdir(parents=True)
    clip.write_bytes(b"clip")
    rendered = ClipPlan(segments=[(100.0, 109.5), (111.0, 119.9)], duration=19.4, has_audio=True, crop_width=1280,
                        crop_x_expr="0", use_blur_fill=False, zoom_expr="1", has_graphics=True,
                        edit_segments=((100.0, 109.5), (111.0, 119.9)), moment_start=100.0, moment_end=119.9)
    signals = type("S", (), {"seconds": 600, "cuts": [], **{n: np.arange(600, dtype=float) for n in (
        "motion", "loudness", "brightness", "centroid", "centroid_weight")}})()
    es = {"lines": [(100.0, 101.9, "palabras uno"), (111.0, 112.9, "palabras dos")], "beats": [(113.0, "40%", "")],
          "hook": "El gancho", "title": "Título", "reveal": "", "description": "Descripción",
          "hashtags": ["#hola", "#shorts"]}
    manifest = editor.write_bundle(
        clip, src_path=str(tmp_path / "src.mp4"), info=INFO, signals=signals,
        moment=Moment(100.0, 119.9, title="T", hook="The hook", kind="speech"), edit=plan, plan=rendered,
        words=words, language="en", timed=True, burned_in=False, captions=True, track=None, sting=None, brand="",
        watermark="", logo="", options={"captions": True}, title="T", description="D", hashtags=["#shorts"],
        score=88.0, translations={"es": es})
    (manifest.parent / json.loads(manifest.read_text(encoding="utf-8"))["excerpt"]).write_bytes(b"x")
    return manifest


def test_a_translated_version_re_renders_with_the_edit_in_its_own_language(monkeypatch, tmp_path):
    from tests.test_clipper_editor import _no_network, _stub_render

    manifest = _translated_bundle(monkeypatch, tmp_path)
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    assert doc["translations"]["es"]["lines"][0] == [2.0, pytest.approx(3.9), "palabras uno"], "excerpt seconds"
    record = []
    _stub_render(monkeypatch, record)
    _no_network(monkeypatch)
    result = editor.rerender_clip(manifest, {"hook": {"text": "My own hook"}}, tmp_path / "v2.mp4",
                                  caption_language="es")
    call = record[0]
    assert call["phrases"] == [(2.0, pytest.approx(3.9), "palabras uno"), (13.0, pytest.approx(14.9), "palabras dos")]
    assert call["text_language"] == "es" and call["language"] == "en", "the sound stays the speech's"
    assert call["moment"].hook == "El gancho", "a typed hook is the original's; the version keeps its own"
    assert [(b.text) for b in call["edit"].beats] == ["", "40%"]
    assert (result["title"], result["language"], result["hashtags"]) == ("Título", "es", ["#hola", "#shorts"])
    editor.rerender_clip(manifest, {"hook": {"enabled": False}}, tmp_path / "v3.mp4", caption_language="es")
    assert record[1]["moment"].hook == "", "a hook turned off is off in every language"
    editor.rerender_clip(manifest, {}, tmp_path / "v4.mp4")
    assert "phrases" not in record[2] and record[2]["moment"].hook == "The hook"
    with pytest.raises(standalone.ClipError) as err:
        editor.rerender_clip(manifest, {}, tmp_path / "v5.mp4", caption_language="ta")
    assert err.value.code == "invalid_spec"


# ---- the languages added on 2026-12-02 ----------------------------------------------------------------------------

ADDED = ("ca", "ms", "sv", "fi", "no", "ro", "sk", "cs", "hr", "el", "da", "bg", "hu", "gl")
# Every letter these languages use that plain ASCII lacks, Greek's whole alphabet included.
LETTERS = "àèéíïòóúüçŀ åäöæøéőűáíóöúüșțâîăčďěňřšťůýžćđľĺŕôäαβγδεζηθικλμνξοπρσςτυφχψωάέήίόύώΑΒΓΔΩбвгджзийклпфцчшщъьюя"


def test_the_added_languages_are_whisper_and_deepgram_routes_with_line_captions():
    for code in ADDED:
        lang = languages.BY_CODE[code]
        assert lang.stt == ("whisper", "deepgram", "local_whisper") and lang.proven == () and lang.captions == "line", code
        assert lang.system_font and lang.font is None, code
    assert languages.BY_CODE["el"].script == "greek" and languages.BY_CODE["bg"].script == "cyrillic"
    for left_out in ("sr", "tl", "fil", "et", "sl", "lv", "lt", "cy", "is", "af", "sw", "eu"):
        assert languages.get(left_out) is None, left_out


def test_the_system_caption_font_draws_every_added_letter():
    from PIL import ImageFont

    from app.transformers import fonts
    from app.transformers.ffmpeg_transformer import is_renderable

    font = fonts.resolve_font("", LETTERS)
    if font is None:
        pytest.skip("no system font on this machine")
    face = ImageFont.truetype(font, 48)
    blank = bytes(face.getmask("\ue000"))
    missing = [c for c in LETTERS if c != " " and bytes(face.getmask(c)) == blank]
    assert not missing, f"{Path(font).name} has no glyph for {missing}"
    for code in ADDED:
        native = languages.BY_CODE[code].native
        assert is_renderable(native) and captions._drawable(native.split()), code


def test_the_ai_writes_titles_in_each_added_language():
    from app.clipper.moments import Sentence

    for code in ADDED:
        lang = languages.BY_CODE[code]
        prompt = moments._speech_prompt([Sentence(0, 0.0, 2.0, "x", 0, 1)], 2, "Title", language=code)
        assert f"{lang.name} ({lang.native})" in prompt and "never in English" in prompt, code


@pytest.mark.slow
@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not on PATH")
def test_one_translated_short_renders_through_real_ffmpeg(tmp_path, monkeypatch):
    """A Spanish-captioned version of a clip through the real renderer and libass: the translated lines are drawn in
    the caption band while their speech plays, and nothing is drawn there between lines."""
    import subprocess

    from app.clipper.media import probe
    from app.clipper.signals import Signals

    src = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=0x202020:s=1280x720:r=30:d=8",
                    "-f", "lavfi", "-i", "sine=frequency=220:duration=8", "-shortest", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(src)], check=True, stdin=subprocess.DEVNULL)
    info = probe(str(src))
    signals = Signals(duration=8.0, motion=np.zeros(8), loudness=np.zeros(8), brightness=np.full(8, 0.5),
                      centroid=np.full(8, 0.5), centroid_weight=np.ones(8), cuts=[])
    words = [Word(t, 0.5 + i * 0.5, 0.9 + i * 0.5, 0.95) for i, t in enumerate("we moved to lisbon it was cheap".split())]
    edit = EditPlan(words=list(words), segments=[(0.0, 7.5)])
    monkeypatch.setattr(settings, "clip_sfx", False)
    monkeypatch.setattr(settings, "clip_layout", "framed")
    out = tmp_path / "es.mp4"
    plan = render.render_moment(str(src), info, signals, Moment(0.0, 7.5, kind="speech"), words, str(out), edit=edit,
                                captions=True, language="en", skip_dark_opening=False,
                                phrases=[(0.5, 2.4, "Nos mudamos a Lisboa."), (2.5, 3.9, "Era barato.")],
                                text_language="es")
    assert out.is_file() and probe(str(out)).duration >= plan.duration - 0.3

    def caption_ink(at: float) -> int:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{at}", "-i", str(out), "-frames:v", "1", "-f", "rawvideo",
                              "-pix_fmt", "gray", "-"], capture_output=True, check=True, stdin=subprocess.DEVNULL).stdout
        frame = np.frombuffer(raw, np.uint8).reshape(1920, 1080)
        return int((frame[1180:1420] > 200).sum())  # white caption letters under the framed picture

    assert caption_ink(1.4) > 1500 and caption_ink(3.2) > 1500, "each line is drawn while its speech plays"
    assert caption_ink(5.5) < 200, "nothing after the last line's speech (and its short hold)"
