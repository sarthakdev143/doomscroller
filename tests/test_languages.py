"""The language registry (app/clipper/languages.py) and every surface that reads it: speech-to-text routing (with
fakes: no real Sarvam, Deepgram or Whisper call), the caption fonts and scripts, the AI's writing language, the job
API, the render capability, the site's facts, hashtags, and a libass render of each bundled script (slow tier)."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.clipper import languages, moments, transcribe as tr, whisper_stt
from app.clipper.media import MediaInfo
from app.clipper.transcribe import Transcript, Word
from app.config import settings
from app.transformers import fonts

ROOT = Path(__file__).resolve().parents[1]
INFO = MediaInfo(duration=120.0, width=1280, height=720, fps=30.0, has_audio=True)
TAMIL = "இது ஒரு சின்ன கதை"


# ---- the registry itself ---------------------------------------------------------------------------------------

def test_every_row_is_complete_and_consistent():
    codes = [lang.code for lang in languages.LANGUAGES]
    assert len(codes) == len(set(codes)) and all(re.fullmatch(r"[a-z]{2}", c) for c in codes)
    assert languages.CODES[:2] == ("en", "hi"), "English and Hindi first, as every surface lists them"
    for lang in languages.LANGUAGES:
        assert lang.stt and set(lang.stt) <= {"sarvam", "deepgram", "whisper"}, lang.code
        assert set(lang.proven) <= set(lang.stt), f"{lang.code}: a proven route is a route"
        assert bool(lang.sarvam) == ("sarvam" in lang.stt), lang.code
        assert lang.sarvam == "" or lang.stt[0] == "sarvam", f"{lang.code}: Sarvam leads where it transcribes"
        assert lang.fleurs, f"{lang.code}: the stt-eval workflow can measure it"
        assert lang.captions == ("word" if lang.proven else "line")
        assert lang.name and lang.native


def test_english_and_hindi_keep_their_routes_and_word_captions():
    en, hi = languages.BY_CODE["en"], languages.BY_CODE["hi"]
    assert en.stt == ("whisper", "deepgram") and en.proven == en.stt
    assert hi.stt == ("sarvam",) and hi.proven == ("sarvam",) and hi.sarvam == "hi-IN"
    assert [lang.code for lang in languages.LANGUAGES if lang.proven] == ["en", "hi"], \
        "no other route's word timings are measured yet: they caption line by line"


def test_each_script_has_a_bundled_font_that_draws_its_letters():
    from PIL import ImageFont

    for lang in languages.LANGUAGES:
        if lang.system_font:
            assert lang.font is None
            continue
        assert lang.script in fonts.SCRIPTS
        bundled = fonts.bundled_font(lang.script)
        assert bundled and Path(bundled).is_file(), f"{lang.code}: no bundled {lang.script} font"
        face = ImageFont.truetype(bundled, 48)
        blank = bytes(face.getmask("\ue000"))  # the face's missing-glyph box
        letters = [c for c in lang.native if c.isalpha()]
        assert letters and all(bytes(face.getmask(c)) != blank for c in letters), f"{lang.code}: tofu"
        assert fonts.dominant_script(lang.native) == lang.script
        assert fonts.resolve_font("", lang.native) == lang.font
    assert (ROOT / "app" / "clipper" / "fonts" / "OFL.txt").is_file(), "the fonts' licence ships with them"


def test_lookup_accepts_engine_spellings():
    assert languages.get("ta-IN").code == "ta" and languages.get("TA").code == "ta"
    assert languages.get("od-IN").code == "or", "Sarvam's own code for Odia"
    assert languages.get("ja") is None and languages.get("") is None
    assert languages.sarvam_code("ta") == "ta-IN" and languages.sarvam_code("es") == ""
    assert languages.label("bn") == "Bengali" and languages.label("xx") == ""
    for lang in languages.LANGUAGES:
        if "whisper" in lang.stt:
            assert whisper_stt.language_code(lang.name.lower()) == lang.code, "Whisper names it in English"


# ---- speech-to-text routing, with fakes ------------------------------------------------------------------------

@pytest.fixture
def keys(monkeypatch, tmp_path):
    for name, value in (("deepgram_api_key", ""), ("sarvam_api_key", ""), ("clip_stt_provider", ""),
                        ("clip_stt_base_url", ""), ("clip_stt_api_key", "")):
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(tr, "run_ffmpeg", lambda args, **k: Path(args[-1]).write_bytes(b"mp3"))
    monkeypatch.setattr(tr, "_write_cache", lambda *a, **k: None)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"video")

    def on(*names):
        for name in names:
            if name == "deepgram":
                monkeypatch.setattr(settings, "deepgram_api_key", "dg")
            elif name == "sarvam":
                monkeypatch.setattr(settings, "sarvam_api_key", "sv")
            else:
                monkeypatch.setattr(whisper_stt, "available", lambda: True)
        return str(video)

    return on


def _words(text, per=0.4, count=150):  # 150 words in a minute: speech, by Transcript._is_speech
    return [Word(t, i * per, i * per + 0.3) for i, t in enumerate((text.split() * count)[:count])]


def test_a_chosen_indian_language_goes_to_sarvam_in_that_language(keys, monkeypatch):
    from app.clipper import sarvam

    video = keys("sarvam", "deepgram")
    asked = []
    monkeypatch.setattr(sarvam, "transcribe", lambda path, duration, language_code: asked.append(language_code) or
                        Transcript(words=_words(TAMIL), language=languages.get(language_code).code,
                                   duration=duration, engine="sarvam", word_timed=True))
    monkeypatch.setattr(tr, "_request", lambda *a, **k: pytest.fail("Tamil was chosen: Deepgram is not asked"))
    got = tr.transcribe(video, INFO, sidecar=False, language_hint="ta")
    assert asked == ["ta-IN"] and got.language == "ta" and got.speech_language == "ta"


def test_when_sarvam_fails_deepgram_is_told_the_language(keys, monkeypatch):
    from app.clipper import sarvam

    video = keys("sarvam", "deepgram")
    monkeypatch.setattr(sarvam, "transcribe", lambda *a, **k: None)
    sent = []

    def deepgram(path, language=""):
        sent.append(language)
        return {"results": {"channels": [{"alternatives": [{"words": [
            {"word": w.text, "punctuated_word": w.text, "start": w.start, "end": w.end, "confidence": 0.95}
            for w in _words(TAMIL)]}]}]}}

    monkeypatch.setattr(tr, "_request", deepgram)
    got = tr.transcribe(video, INFO, sidecar=False, language_hint="ta")
    assert sent == ["ta"] and got.engine == "deepgram" and got.language == "ta", "its reply names no language"
    assert got.speech_language == "ta" and not languages.word_timed(got), "unproven: line by line"


def test_whisper_hearing_tamil_hands_it_to_sarvam(keys, monkeypatch):
    from app.clipper import sarvam

    video = keys("sarvam", "whisper")
    monkeypatch.setattr(whisper_stt, "transcribe", lambda path, duration, language="":
                        Transcript(words=_words(TAMIL), language="ta", duration=duration, engine="whisper"))
    better = Transcript(words=_words(TAMIL), language="ta", duration=120.0, engine="sarvam", word_timed=True)
    asked = []
    monkeypatch.setattr(sarvam, "transcribe", lambda path, duration, language_code: asked.append(language_code) or better)
    assert tr.transcribe(video, INFO, sidecar=False) is better and asked == ["ta-IN"]


def test_a_chosen_world_language_goes_to_whisper_with_the_language(keys, monkeypatch):
    video = keys("whisper", "sarvam")
    asked = []
    monkeypatch.setattr(whisper_stt, "transcribe", lambda path, duration, language="": asked.append(language) or
                        Transcript(words=_words("hola que tal"), language="es", duration=duration, engine="whisper"))
    from app.clipper import sarvam

    monkeypatch.setattr(sarvam, "transcribe", lambda *a, **k: pytest.fail("Spanish never goes to Sarvam"))
    got = tr.transcribe(video, INFO, sidecar=False, language_hint="es")
    assert asked == ["es"] and got.speech_language == "es"


def test_whisper_sends_the_language_it_is_given(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "clip_stt_base_url", "https://api.groq.com/openai/v1")
    monkeypatch.setattr(settings, "clip_stt_api_key", "gq")
    seen = []

    class _Reply:
        status_code = 200
        text = "{}"

        @staticmethod
        def json():
            return {"text": "", "words": []}

    def post(url, headers=None, data=None, files=None, timeout=None):
        seen.append(dict(data))
        return _Reply()

    monkeypatch.setattr(whisper_stt.httpx, "post", post)
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"mp3")
    whisper_stt._request(str(audio), "ta")
    whisper_stt._request(str(audio))
    assert seen[0]["language"] == "ta" and "language" not in seen[1], "no language: Whisper detects it"


def test_deepgram_spanish_without_whisper_stays_on_deepgram(keys, monkeypatch):
    from app.clipper import sarvam

    video = keys("deepgram", "sarvam")
    monkeypatch.setattr(tr, "_request", lambda path, language="": {"results": {"channels": [{
        "detected_language": "es", "alternatives": [{"words": [
            {"word": w.text, "start": w.start, "end": w.end, "confidence": 0.95} for w in _words("hola amigos")]}]}]}})
    monkeypatch.setattr(sarvam, "transcribe", lambda *a, **k: pytest.fail("no better route for Spanish"))
    got = tr.transcribe(video, INFO, sidecar=False)
    assert got.engine == "deepgram" and got.speech_language == "es"


# ---- what counts as captionable speech, and the one note a job gets -------------------------------------------

def test_speech_language_and_word_timing_per_route():
    hindi = Transcript(words=_words("यह सच है"), language="hi", duration=60.0, engine="sarvam", word_timed=True)
    assert hindi.speech_language == "hi" and languages.word_timed(hindi), "Hindi as before"
    tamil = Transcript(words=_words(TAMIL), language="ta", duration=60.0, engine="sarvam", word_timed=True)
    assert tamil.speech_language == "ta" and not languages.word_timed(tamil)
    english = Transcript(words=_words("this is fine"), language="en", duration=60.0, engine="deepgram")
    english.words = [Word(w.text, w.start, w.end, 0.95) for w in english.words]
    assert english.speech_language == "en" and languages.word_timed(english)
    # Whisper writing Punjabi in Shahmukhi (Arabic script) draws nothing: not captioned as Punjabi.
    shahmukhi = Transcript(words=_words("ایہہ سچ اے"), language="pa", duration=60.0, engine="whisper")
    assert shahmukhi.speech_language == ""
    # Hindi from Deepgram stays uncaptioned, as before: only Sarvam's Hindi is.
    assert Transcript(words=_words("यह सच है"), language="hi", duration=60.0, engine="deepgram").speech_language == ""
    assert languages.word_timed(None)


def test_one_plain_note_for_each_way_a_language_is_not_served():
    tamil = Transcript(words=_words(TAMIL), language="ta", duration=60.0, engine="sarvam", word_timed=True)
    assert "Tamil speech gets its hook and summary lines" in languages.caption_note("auto", tamil, False)
    assert "not yet proven" in languages.caption_note("auto", tamil, False)
    phrase = Transcript(words=_words("यह सच है"), language="hi", duration=60.0, engine="sarvam", word_timed=False)
    assert "did not time each word" in languages.caption_note("hi", phrase, False)
    assert languages.caption_note("ta", None, True).startswith("No speech-to-text service could transcribe Tamil")
    japanese = Transcript(words=_words("これは ペン です"), language="ja", duration=60.0, engine="whisper")
    assert "(ja)" in languages.caption_note("auto", japanese, True)
    hindi_deepgram = Transcript(words=_words("यह सच है"), language="hi", duration=60.0, engine="deepgram")
    hindi_deepgram.words = [Word(w.text, w.start, w.end, 0.95) for w in hindi_deepgram.words]
    assert "could transcribe Hindi" in languages.caption_note("auto", hindi_deepgram, True)
    english = Transcript(words=[Word(w.text, w.start, w.end, 0.95) for w in _words("fine words here")],
                         language="en", duration=60.0)
    assert languages.caption_note("auto", english, True) == ""


# ---- captions, prompts, hashtags --------------------------------------------------------------------------------

def test_indic_captions_are_drawable_and_keep_their_vowel_signs():
    from app.clipper import captions
    from app.transformers.ffmpeg_transformer import is_renderable

    assert is_renderable(TAMIL) and is_renderable("আমি ভাত খাই")
    assert captions._drawable(["iPhone", "இது", "சின்ன"]), "each script judged on its own"
    assert captions.visual_len("தமிழ்") < len("தமிழ்"), "vowel signs take no column"
    assert languages.hashtag("#தமிழ்!") == "தமிழ்" and languages.hashtag("My_Brand 2") == "My_Brand2"
    from app.clipper import standalone

    assert standalone.hashtags(["தமிழ் சினிமா", "Café"]) == ["#தமிழ்சினிமா", "#café", "#shorts"]


def test_the_ai_writes_in_the_videos_own_language():
    from app.clipper.moments import Sentence

    tamil = moments._speech_prompt([Sentence(0, 0.0, 2.0, TAMIL, 0, 3)], 2, "Title", language="ta")
    assert "Tamil (தமிழ்)" in tamil and "Hinglish" not in tamil
    marathi = moments._speech_prompt([Sentence(0, 0.0, 2.0, "हे खरे आहे", 0, 2)], 2, "Title", language="mr")
    assert "Marathi" in marathi and "Hinglish" not in marathi, "Devanagari is not Hindi when the language is known"
    hindi = moments._speech_prompt([Sentence(0, 0.0, 2.0, "यह सच है", 0, 2)], 2, "Title", language="hi")
    assert "Romanized Hinglish" in hindi, "Hindi as before"


def test_an_indic_subject_reaches_the_stock_library_through_its_gloss():
    from app.clipper import edit

    assert edit._native("பசு") and not edit._native("cow")
    assert edit.grounded_subject("பசு", "cow grazing", "அங்கே ஒரு பசு நின்றது", gloss="cow")
    assert not edit.grounded_subject("பசு", "பசு", "அங்கே ஒரு பசு நின்றது", gloss="cow"), "never searched in Tamil"


# ---- the SaaS surfaces -----------------------------------------------------------------------------------------

def test_the_api_takes_exactly_the_registry_codes():
    from saas.auth.errors import ApiError
    from saas.jobs import service

    assert service.parse_options({"language": "ta"}).language == "ta"
    assert service.parse_options({}).language == "auto"
    with pytest.raises(ApiError) as err:
        service.parse_options({"language": "ja"})
    assert err.value.code == "invalid_options" and "language" in err.value.message
    from saas.web import content

    assert content.job_limits()["language"] == ["auto", *languages.CODES]


def test_every_surface_reads_the_registry():
    """No second list: each surface names the registry, not its own copy."""
    read = {path: (ROOT / path).read_text(encoding="utf-8") for path in (
        "saas/jobs/service.py", "saas/mcp/server.py", "saas/web/app_pages.py", "saas/web/templates/app/new.html",
        "saas/jobs/editor.py", "saas/jobs/package.py", "saas/web/redesign.py", "app/clipper/standalone.py",
        "app/clipper/transcribe.py", "app/clipper/moments.py", "app/clipper/whisper_stt.py")}
    assert 'LanguageCode = Literal[("auto", *languages.CODES)]' in read["saas/jobs/service.py"]
    assert "service.LanguageCode" in read["saas/mcp/server.py"]
    assert "languages=languages.LANGUAGES" in read["saas/web/app_pages.py"]
    assert "{%- for lang in languages %}" in read["saas/web/templates/app/new.html"]
    assert "languages.caption_preview(" in read["saas/jobs/editor.py"]
    assert "languages.hashtag(" in read["saas/jobs/package.py"]
    assert "from app.clipper import languages" in read["saas/web/redesign.py"]
    assert "languages.CODES" in read["app/clipper/standalone.py"]
    assert "languages.BY_CODE[hint].stt" in read["app/clipper/transcribe.py"]
    assert "languages.get(language)" in read["app/clipper/moments.py"]
    assert "for lang in LANGUAGES" in read["app/clipper/whisper_stt.py"]
    for path, text in read.items():
        assert '"auto", "en", "hi"' not in text, f"{path} keeps its own language list"


def test_a_runner_needs_only_the_language_keys_a_job_can_use():
    from app.clipper import standalone
    from saas.render.dispatcher import needed_capabilities

    have = {k: v for k, v in standalone.capabilities().items() if k.startswith("language_")}
    assert set(have) == {f"language_{c}" for c in languages.CODES}
    assert not [k for k in needed_capabilities(have, {"language": "en"}) if k.startswith("language_")]
    assert not [k for k in needed_capabilities(have, {"language": "hi"}) if k.startswith("language_")]
    assert [k for k in needed_capabilities(have, {"language": "ta"}) if k.startswith("language_")] == ["language_ta"]
    assert len([k for k in needed_capabilities(have, {"language": "auto"}) if k.startswith("language_")]) == len(have)


def test_the_site_counts_the_registry():
    from saas.web import redesign

    facts = redesign.language_facts()
    assert facts["count"] == len(languages.LANGUAGES) and facts["names"][:2] == ["English", "Hindi"]
    assert "Tamil" in facts["line_text"] and "English" not in facts["line_text"]


# ---- libass draws each bundled script (slow) ------------------------------------------------------------------

@pytest.mark.slow
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not on PATH")
@pytest.mark.parametrize("code", ["ta", "bn", "ml", "pa", "te", "gu", "kn", "or"])
def test_libass_draws_each_script_and_tags_leave_its_shaping_alone(tmp_path, code):
    """The bundled font, through the real libass: the line draws (ink where a caption goes), and the per-word
    highlight tags of the karaoke look leave every letter shape as the plain line draws it."""
    import numpy as np

    from app.clipper import captions

    lang = languages.BY_CODE[code]
    font = lang.font
    family = captions.font_family(font)
    text = f"{lang.native} {lang.native}"
    words = [Word(t, 0.5 + i * 0.6, 0.9 + i * 0.6) for i, t in enumerate(text.split())]
    styled = captions.build_ass(words, "", 5.0, family, font, caption_style="karaoke")
    size = int(styled.split("\\fs", 1)[1].split("}", 1)[0].split("\\", 1)[0])
    head = "\n".join(line for line in styled.splitlines() if not line.startswith("Dialogue"))
    plain = f"{head}\nDialogue: 1,0:00:00.00,0:00:05.00,Caption,,0,0,0,,{{\\an5\\pos(540,1240)\\fs{size}}}{text}\n"

    def ink(ass: str, where: Path) -> "np.ndarray":
        where.mkdir(exist_ok=True)
        (where / "fonts").mkdir(exist_ok=True)
        shutil.copy(font, where / "fonts")
        (where / "c.ass").write_text(ass, encoding="utf-8")
        raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=1080x1920:r=25:d=5",
                              "-vf", "ass=c.ass:fontsdir=fonts", "-ss", "1.7", "-frames:v", "1", "-f", "rawvideo",
                              "-pix_fmt", "rgb24", "-"], cwd=where, stdin=subprocess.DEVNULL, capture_output=True,
                             check=True).stdout
        return np.frombuffer(raw, np.uint8).reshape(1920, 1080, 3).max(axis=2) > 40

    drawn, reference = ink(styled, tmp_path / "styled"), ink(plain, tmp_path / "plain")
    overlap = (drawn & reference).sum() / max(1, (drawn | reference).sum())
    assert reference.sum() > 2000 and overlap > 0.97, f"{code}: shapes changed under the tags (IoU {overlap:.3f})"
    rows = np.flatnonzero(reference.any(axis=1))
    assert 1100 <= rows.min() and rows.max() <= 1400, f"{code}: the line sits in the caption band"
