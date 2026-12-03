"""Right-to-left captions: Urdu and Arabic in the language registry (app/clipper/languages.py), with fakes for routing
(no real Sarvam, Deepgram or Whisper call) and the translation checks, and real libass renders (slow tier) proving the
letters join and the words run right to left with an English word and a number inside."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app.clipper import captions, languages, moments, translate, transcribe as tr, whisper_stt
from app.clipper.media import MediaInfo
from app.clipper.transcribe import Transcript, Word
from app.config import settings
from app.transformers import fonts

INFO = MediaInfo(duration=120.0, width=1280, height=720, fps=30.0, has_audio=True)
URDU = "یہ بات سچ ہے"
ARABIC = "هذا كلام صحيح"


def _words(text, per=0.4, count=150):  # 150 words in a minute: speech, by Transcript._is_speech
    return [Word(t, i * per, i * per + 0.3) for i, t in enumerate((text.split() * count)[:count])]


# ---- the registry ------------------------------------------------------------------------------------------------

def test_urdu_and_arabic_rows_and_the_ones_left_out():
    ur, ar = languages.BY_CODE["ur"], languages.BY_CODE["ar"]
    assert ur.stt == ("sarvam", "deepgram") and ur.sarvam == "ur-IN", "Whisper's Urdu WER (20.6) is over the bar"
    assert ar.stt == ("whisper", "deepgram", "local_whisper") and not ar.sarvam
    assert ur.captions == ar.captions == "line", "unproven word timings: line captions"
    assert ur.script == ar.script == "arabic" and ur.font == ar.font == fonts.bundled_font("arabic")
    assert Path(ur.font).name == "NotoSansArabic-Bold.ttf"
    for left_out in ("fa", "he", "iw", "ks", "sd"):
        assert languages.get(left_out) is None, left_out
    assert languages.get("ur-IN").code == "ur" and languages.sarvam_code("ur") == "ur-IN"


def test_the_arabic_font_draws_urdus_own_letters():
    from PIL import ImageFont

    face = ImageFont.truetype(fonts.bundled_font("arabic"), 48)
    blank = bytes(face.getmask("\ue000"))
    assert all(bytes(face.getmask(c)) != blank for c in "ٹڈڑںےہھۓپچژگ"), "Urdu letters Arabic does not use"
    assert fonts.dominant_script(f"{URDU} iPhone 2024") == "arabic"
    assert fonts.resolve_font("", URDU) == fonts.resolve_font("", ARABIC) == fonts.bundled_font("arabic")


# ---- speech-to-text routing, with fakes ----------------------------------------------------------------------------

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


def _sarvam(monkeypatch, asked, text=URDU):
    from app.clipper import sarvam

    monkeypatch.setattr(sarvam, "transcribe", lambda path, duration, language_code: asked.append(language_code) or
                        Transcript(words=_words(text), language=languages.get(language_code).code,
                                   duration=duration, engine="sarvam", word_timed=True))


def test_a_job_asking_for_urdu_goes_to_sarvam_in_urdu(keys, monkeypatch):
    video = keys("sarvam", "deepgram", "whisper")
    asked = []
    _sarvam(monkeypatch, asked)
    monkeypatch.setattr(whisper_stt, "transcribe", lambda *a, **k: pytest.fail("Whisper is no Urdu route"))
    got = tr.transcribe(video, INFO, sidecar=False, language_hint="ur")
    assert asked == ["ur-IN"] and got.speech_language == "ur"
    assert not languages.word_timed(got), "unproven: line by line"
    assert "Urdu speech gets its hook and summary lines" in languages.caption_note("ur", got, False)


def test_when_sarvam_fails_deepgram_is_told_urdu(keys, monkeypatch):
    from app.clipper import sarvam

    video = keys("sarvam", "deepgram")
    monkeypatch.setattr(sarvam, "transcribe", lambda *a, **k: None)
    sent = []

    def deepgram(path, language=""):
        sent.append(language)
        return {"results": {"channels": [{"alternatives": [{"words": [
            {"word": w.text, "punctuated_word": w.text, "start": w.start, "end": w.end, "confidence": 0.95}
            for w in _words(URDU)]}]}]}}

    monkeypatch.setattr(tr, "_request", deepgram)
    got = tr.transcribe(video, INFO, sidecar=False, language_hint="ur")
    assert sent == ["ur"] and got.engine == "deepgram" and got.speech_language == "ur"


def test_speech_whisper_hears_as_urdu_is_transcribed_as_hindi(keys, monkeypatch):
    """Whisper writes Hindi speech in Urdu script and calls it Urdu: on an "auto" job it goes to Sarvam as Hindi, never
    to Urdu captions nobody asked for."""
    video = keys("sarvam", "whisper")
    monkeypatch.setattr(whisper_stt, "transcribe", lambda path, duration, language="":
                        Transcript(words=_words(URDU), language="ur", duration=duration, engine="whisper"))
    asked = []
    _sarvam(monkeypatch, asked, text="यह बात सच है")
    got = tr.transcribe(video, INFO, sidecar=False)
    assert asked == ["hi-IN"] and got.speech_language == "hi"
    assert languages.heard("ur").code == "hi" and languages.heard("ta").code == "ta" and languages.heard("xx") is None


def test_arabic_goes_to_whisper_told_arabic(keys, monkeypatch):
    video = keys("whisper", "sarvam")
    asked = []
    monkeypatch.setattr(whisper_stt, "transcribe", lambda path, duration, language="": asked.append(language) or
                        Transcript(words=_words(ARABIC), language="ar", duration=duration, engine="whisper"))
    from app.clipper import sarvam

    monkeypatch.setattr(sarvam, "transcribe", lambda *a, **k: pytest.fail("Arabic never goes to Sarvam"))
    got = tr.transcribe(video, INFO, sidecar=False, language_hint="ar")
    assert asked == ["ar"] and got.speech_language == "ar" and not languages.word_timed(got)
    assert whisper_stt.language_code("arabic") == "ar" and whisper_stt.language_code("urdu") == "ur"


# ---- what the AI writes, translations, the job API -----------------------------------------------------------------

def test_the_ai_writes_urdu_and_arabic_titles():
    from app.clipper.moments import Sentence

    for code in ("ur", "ar"):
        lang = languages.BY_CODE[code]
        prompt = moments._speech_prompt([Sentence(0, 0.0, 2.0, URDU, 0, 3)], 2, "Title", language=code)
        assert f"{lang.name} ({lang.native})" in prompt and "Hinglish" not in prompt, code


def test_a_translation_into_urdu_or_arabic_must_be_in_arabic_script():
    text = {"hook": "", "title": "t", "reveal": "", "description": "", "tags": [], "cards": []}

    def reply(line):
        return {"lines": [line], "hook": "", "title": "t", "reveal": "", "description": "", "hashtags": [], "cards": []}

    for code, good in (("ur", "یہ بات سچ ہے"), ("ar", "هذا كلام صحيح")):
        lang = languages.BY_CODE[code]
        assert translate._accepted(reply(good), lang, ["this is true"], text) is not None, code
        assert translate._accepted(reply("this is true"), lang, ["this is true"], text) is None, f"{code}: untranslated"
        assert translate._accepted(reply("yeh baat sach hai"), lang, ["this is true"], text) is None, f"{code}: romanised"
    assert "Urdu in Arabic script" in translate._prompt("en", [languages.BY_CODE["ur"]], ["x"], {**text, "cards": []})


def test_the_job_api_takes_urdu_and_arabic():
    from pydantic import ValidationError

    from saas.jobs.service import JobOptions

    assert JobOptions(language="ur", caption_languages=["ar"]).language == "ur"
    for bad in ("fa", "he"):
        with pytest.raises(ValidationError):
            JobOptions(language=bad)


# ---- the ASS libass is given ----------------------------------------------------------------------------------------

def test_every_style_takes_its_direction_from_the_text():
    ass = captions.build_ass([Word("hello", 0.1, 0.4)], "hook", 3.0, "Font", creator="c", brand="b", watermark="w",
                             caption_style="boxed")
    styles = [line for line in ass.splitlines() if line.startswith("Style:")]
    assert len(styles) >= 6 and all(line.endswith(",-1") for line in styles), "Encoding -1: fribidi picks the direction"


def test_urdu_punctuation_ends_a_caption_line_and_never_stands_alone():
    words = [Word("یہ", 0.0, 0.2), Word("سچ", 0.2, 0.4), Word("ہے", 0.4, 0.6), Word("۔", 0.6, 0.65),
             Word("اور", 0.7, 0.9), Word("کیا؟", 0.9, 1.1)]
    groups = captions.group_words(captions._normalised_words(words))
    assert [[w.text for w in g] for g in groups] == [["یہ", "سچ", "ہے۔"], ["اور", "کیا؟"]]
    assert [line[2] for line in translate.phrases(words)] == ["یہ سچ ہے ۔", "اور کیا؟"]


# ---- real libass (slow) ---------------------------------------------------------------------------------------------

def _frame(ass: str, where: Path, at: float = 0.5):
    """The frame libass draws at ``at`` over black, as an RGB array."""
    import numpy as np

    where.mkdir(exist_ok=True)
    (where / "fonts").mkdir(exist_ok=True)
    shutil.copy(fonts.bundled_font("arabic"), where / "fonts")
    (where / "c.ass").write_text(ass, encoding="utf-8")
    raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=1080x1920:r=25:d=3",
                          "-vf", "ass=c.ass:fontsdir=fonts", "-ss", f"{at:.2f}", "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], cwd=where, stdin=subprocess.DEVNULL, capture_output=True,
                         check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(1920, 1080, 3).astype(int)


def _ink_runs(mask) -> int:
    """How many separate runs of inked columns: one for a joined word, one per letter when nothing joins."""
    cols = mask.any(axis=0)
    return int(cols[0]) + int(((cols[1:]) & ~cols[:-1]).sum())


@pytest.mark.slow
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not on PATH")
@pytest.mark.parametrize("word", ["مستقبل", "مشکل"])  # every letter joins the next (Arabic; Urdu, with its keheh)
def test_libass_joins_arabic_script_letters(tmp_path, word):
    """The same letters drawn shaped and with a zero-width non-joiner between each (their isolated forms): shaped, the
    word is one run of ink and narrower; unshaped, it falls apart letter by letter."""
    family = captions.font_family(fonts.bundled_font("arabic"))
    head = captions.build_ass([], "", 3.0, family).split("[Events]")[0]

    def drawn(text, name):
        ass = (f"{head}[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
               f"Dialogue: 1,0:00:00.00,0:00:03.00,Caption,,0,0,0,,{{\\an5\\pos(540,960)\\fs120\\bord0\\shad0}}{text}\n")
        return _frame(ass, tmp_path / name).max(axis=2) > 60

    joined, apart = drawn(word, "joined"), drawn("\u200c".join(word), "apart")
    def width(mask):
        cols = mask.any(axis=0).nonzero()[0]
        return int(cols.max() - cols.min())

    assert joined.sum() > 1500 and apart.sum() > 1500
    assert _ink_runs(joined) == 1, f"shaped {word!r} should be one connected run, got {_ink_runs(joined)}"
    assert _ink_runs(apart) >= 3 and width(apart) > width(joined) * 1.15, \
        f"isolated forms: {_ink_runs(apart)} runs, {width(apart)} px wide against {width(joined)} px joined"


@pytest.mark.slow
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not on PATH")
@pytest.mark.parametrize("first,middle,last", [("میں", "iPhone", "خریدا"), ("في", "2024", "اشتريت")])  # one line each
def test_libass_lays_a_caption_out_right_to_left(tmp_path, first, middle, last):
    """Word captions as the renderer writes them (the bold look's yellow spoken word): while the first word is said
    it is the rightmost ink, while the last is said the leftmost, and the English word or number sits between them
    the right way round. The line stays inside the frame and the caption band."""
    import numpy as np

    font = fonts.bundled_font("arabic")
    words = [Word(first, 0.2, 0.6), Word(middle, 1.0, 1.4), Word(last, 1.8, 2.2)]
    ass = captions.build_ass(words, "", 3.0, captions.font_family(font), font, caption_style="bold")

    def yellow_and_white(at, name):
        rgb = _frame(ass, tmp_path / name, at)
        yellow = (rgb[..., 0] > 180) & (rgb[..., 1] > 150) & (rgb[..., 2] < 90)
        white = (rgb.min(axis=2) > 180)
        return yellow, white

    centre = lambda m: float(np.nonzero(m.any(axis=0))[0].mean())  # noqa: E731
    yellow, white = yellow_and_white(0.4, "first")
    assert yellow.sum() > 500 and white.sum() > 500
    assert centre(yellow) > np.nonzero(white.any(axis=0))[0].max() - 5, "the first word said is the rightmost"
    yellow, white = yellow_and_white(2.0, "last")
    assert centre(yellow) < np.nonzero(white.any(axis=0))[0].min() + 5, "the last word said is the leftmost"
    yellow_mid, white_mid = yellow_and_white(1.2, "middle")
    left, right = np.nonzero((yellow_mid | white_mid).any(axis=0))[0][[0, -1]]
    assert left < centre(yellow_mid) < right and 0 < left and right < 1079, "in the middle, inside the frame"
    rows = np.nonzero((yellow_mid | white_mid).any(axis=1))[0]
    assert 1100 <= rows.min() and rows.max() <= 1400, "in the caption band"


@pytest.mark.slow
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not on PATH")
def test_an_urdu_hook_and_a_translated_arabic_line_draw(tmp_path):
    """The hook (top) and a translated caption line (the phrase path) in Arabic script both reach the screen, centred
    and inside the frame: the PIL measure that sizes them never lets a line run off an edge."""
    import numpy as np

    font = fonts.bundled_font("arabic")
    long_line = "اشتريت هاتفا جديدا في عام 2024 وكان رائعا"
    ass = captions.build_ass([], URDU + " اور یہ بہت اچھی بات ہے", 3.0, captions.font_family(font), font,
                             phrases=[(0.0, 2.5, long_line)])
    ink = _frame(ass, tmp_path / "both", 1.0).max(axis=2) > 60
    hook, caption = ink[:700], ink[1000:1500]
    for part in (hook, caption):
        cols = np.nonzero(part.any(axis=0))[0]
        assert part.sum() > 2000 and cols.min() > 0 and cols.max() < 1079
        assert abs((cols.min() + cols.max()) / 2 - 540) < 40, "centred"
