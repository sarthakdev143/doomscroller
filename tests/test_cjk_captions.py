"""Chinese (Simplified), Japanese and Korean captions: the language registry's rows (app/clipper/languages.py), with fakes
for routing (no real Whisper, Deepgram or AI call), the segmentation that never breaks a line inside a Chinese or
Japanese word, the translation checks, and real libass renders (slow tier) proving every glyph comes from the bundled
CJK face (no empty boxes), lines break where expected, and Japanese gets its own glyph shapes."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app.clipper import captions, languages, moments, render, translate, transcribe as tr, whisper_stt
from app.clipper.media import MediaInfo
from app.clipper.transcribe import Transcript, Word
from app.config import settings
from app.transformers import fonts
from app.transformers.ffmpeg_transformer import is_renderable

INFO = MediaInfo(duration=120.0, width=1280, height=720, fps=30.0, has_audio=True)
ZH = "我们今天去公园散步，天气非常好！"
JA = "今日は公園を散歩しました。天気がとても良いです！"
KO = "오늘 공원을 산책했어요. 날씨가 정말 좋아요!"
RARE = "龘"  # in neither GB 2312 nor JIS X 0208: not in the bundled face


def _words(tokens, per=0.4, count=150):  # 150 words in a minute: speech, by Transcript._is_speech
    return [Word(t, i * per, i * per + 0.3) for i, t in enumerate((list(tokens) * count)[:count])]


# ---- the registry ------------------------------------------------------------------------------------------------

def test_chinese_japanese_and_korean_rows_and_thai_left_out():
    for code, script in (("zh", "han"), ("ja", "kana"), ("ko", "hangul")):
        lang = languages.BY_CODE[code]
        assert lang.stt == ("whisper", "deepgram", "local_whisper") and not lang.sarvam, code
        assert lang.script == script and lang.captions == "line", f"{code}: unproven word timings: line captions"
        assert Path(lang.font).name == "NotoSansCJK-Bold.otf", "one face draws all three"
        assert whisper_stt.language_code(lang.name.lower()) == code, "Whisper names it in English"
    assert languages.get("th") is None, "Thai: its word error rate is not shown under the bar"
    assert [languages.BY_CODE[c].fleurs for c in ("zh", "ja", "ko")] == ["cmn_hans_cn", "ja_jp", "ko_kr"]


def test_youtube_gets_simplified_chinese_as_zh_hans():
    from saas.publish.providers import PublishContext
    from saas.publish.providers.youtube import YouTubeProvider

    assert languages.youtube_code("zh") == "zh-Hans" and languages.youtube_code("ja") == "ja"
    assert languages.youtube_code("xx") == "xx", "an unlisted code is passed on as it was"
    body = YouTubeProvider()._video_body(PublishContext(access_token="t", account_id="a", file=None, title="t",
                                                        language="zh", audio_language="en"))
    assert body["snippet"]["defaultLanguage"] == "zh-Hans" and body["snippet"]["defaultAudioLanguage"] == "en"
    spoken = YouTubeProvider()._video_body(PublishContext(access_token="t", account_id="a", file=None, language="zh"))
    assert spoken["snippet"]["defaultAudioLanguage"] == "zh-Hans"


def test_the_job_api_takes_chinese_japanese_and_korean():
    from pydantic import ValidationError

    from saas.jobs.service import JobOptions

    assert JobOptions(language="ja", caption_languages=["zh", "ko"]).caption_languages == ["zh", "ko"]
    with pytest.raises(ValidationError):
        JobOptions(language="th")


# ---- scripts and the face ------------------------------------------------------------------------------------------

def test_scripts_tell_chinese_japanese_and_korean_apart():
    assert fonts.dominant_script(ZH) == "han"
    assert fonts.dominant_script(JA) == "kana", "Japanese kanji count with its kana"
    assert fonts.dominant_script(KO) == "hangul"
    assert fonts.resolve_font("", ZH) == fonts.resolve_font("", JA) == fonts.resolve_font("", KO) == \
        fonts.bundled_font("han")


def test_the_face_has_every_letter_of_the_samples_and_text_it_lacks_is_never_drawn():
    from PIL import ImageFont

    face = ImageFont.truetype(fonts.bundled_font("han"), 48)
    blank = bytes(face.getmask("\ue000"))  # the face's missing-glyph box
    for text in (ZH, JA, KO, "简体中文", "日本語", "한국어", "ㅋㅋ"):
        assert all(bytes(face.getmask(c)) != blank for c in text if c.isalpha()), text
        assert is_renderable(text) and captions._drawable(text.split()), text
    assert bytes(face.getmask(RARE)) == blank, "the face really lacks it"
    assert not is_renderable(f"我们{RARE}") and not captions._drawable([f"我们{RARE}"]), "no empty box is drawn"
    assert not fonts.cjk_covered(RARE) and fonts.cjk_covered(ZH + JA + KO)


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
            else:
                monkeypatch.setattr(whisper_stt, "available", lambda: True)
        return str(video)

    return on


@pytest.mark.parametrize("code,tokens", [("zh", ["我们", "今天", "很好。"]), ("ja", ["今日", "は", "晴れ", "です。"]),
                                         ("ko", ["오늘", "날씨가", "좋아요."])])
def test_a_chosen_language_goes_to_whisper_told_that_language(keys, monkeypatch, code, tokens):
    video = keys("whisper", "deepgram")
    asked = []
    monkeypatch.setattr(whisper_stt, "transcribe", lambda path, duration, language="": asked.append(language) or
                        Transcript(words=_words(tokens), language=code, duration=duration, engine="whisper"))
    got = tr.transcribe(video, INFO, sidecar=False, language_hint=code)
    assert asked == [code] and got.speech_language == code
    assert not languages.word_timed(got), "unproven: line by line"
    assert f"{languages.BY_CODE[code].name} speech gets its hook and summary lines" in languages.caption_note(
        code, got, False)


def test_when_whisper_fails_deepgram_is_told_the_language(keys, monkeypatch):
    video = keys("whisper", "deepgram")
    monkeypatch.setattr(whisper_stt, "transcribe", lambda *a, **k: None)
    sent = []

    def deepgram(path, language=""):
        sent.append(language)
        return {"results": {"channels": [{"alternatives": [{"words": [
            {"word": w.text, "punctuated_word": w.text, "start": w.start, "end": w.end, "confidence": 0.95}
            for w in _words(["我们", "今天", "很好。"])]}]}]}}

    monkeypatch.setattr(tr, "_request", deepgram)
    got = tr.transcribe(video, INFO, sidecar=False, language_hint="zh")
    assert sent == ["zh"] and got.engine == "deepgram" and got.speech_language == "zh"


def test_a_transcript_in_the_wrong_script_is_not_captioned_as_the_language():
    japanese = Transcript(words=_words(["今日", "は", "晴れ。"]), language="zh", duration=60.0, engine="whisper")
    assert japanese.speech_language == "", "kana in speech heard as Chinese: not Chinese captions"
    chinese = Transcript(words=_words(["我们", "今天", "很好。"]), language="ja", duration=60.0, engine="whisper")
    assert chinese.speech_language == ""


def test_whisper_is_prompted_in_simplified_chinese(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "clip_stt_base_url", "https://api.groq.com/openai/v1")
    monkeypatch.setattr(settings, "clip_stt_api_key", "gq")
    seen = []

    class _Reply:
        status_code = 200
        text = "{}"

        @staticmethod
        def json():
            return {"text": "", "words": []}

    monkeypatch.setattr(whisper_stt.httpx, "post", lambda url, **k: seen.append(dict(k["data"])) or _Reply())
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"mp3")
    whisper_stt._request(str(audio), "zh")
    whisper_stt._request(str(audio), "ja")
    assert seen[0]["prompt"] == "以下是普通话的句子。" and "prompt" not in seen[1]


# ---- segmentation --------------------------------------------------------------------------------------------------

def test_whisper_words_take_their_punctuation_from_the_segment_text():
    data = {"segments": [{"text": "我们今天去公园。"}, {"text": "天气很好！"}], "words": [
        {"word": w, "start": i * 0.3, "end": i * 0.3 + 0.25}
        for i, w in enumerate(["我们", "今天", "去", "公园", "天气", "很好"])]}
    words = whisper_stt.punctuated_words(data, 0.0)
    assert [w.text for w in words] == ["我们", "今天", "去", "公园。", "天气", "很好！"]
    assert [s.text for s in moments.build_sentences(words)] == ["我们今天去公园。", "天气很好！"], \
        "sentences end on 。！？ and are written without spaces"
    english = whisper_stt.punctuated_words({"segments": [{"text": "Hello there."}], "words": [
        {"word": "Hello", "start": 0, "end": 0.3}, {"word": "there", "start": 0.3, "end": 0.6}]}, 0.0)
    assert [w.text for w in english] == ["Hello", "there."], "spaced languages as before"


def test_lines_are_measured_in_columns_and_break_only_between_words_or_after_a_clause():
    assert captions.visual_len("中文") == 4 and captions.visual_len("한국") == 4 and captions.visual_len("ab") == 2
    assert captions.caption_tokens(ZH) == ["我们今天去公园散步，", "天气非常好！"]
    assert captions.caption_tokens("他说「好。」然后走了") == ["他说「好。」然后走了"], "never before a closing bracket"
    assert captions.caption_tokens("没有标点的一整句话很长很长") == ["没有标点的一整句话很长很长"], "no mark: never broken"
    assert captions.join_words(["我们", "今天", "iPhone", "很好。"]) == "我们今天 iPhone 很好。"
    assert captions.join_words(["오늘", "날씨가"]) == "오늘 날씨가", "Korean keeps its spaces"
    assert captions._line_breaks(captions.caption_tokens(ZH)) == ["我们今天去公园散步，", "天气非常好！"]
    # The speech-to-text engine's own words are the other break points: a word is never split.
    words = [Word(t, i * 0.3, i * 0.3 + 0.25) for i, t in enumerate(["我们", "今天", "去", "公园。"])]
    groups = captions.group_words(captions._normalised_words(words), max_words=4, line_chars=16)
    assert [captions.join_words([w.text for w in g]) for g in groups] == ["我们今天去公园。"]
    assert translate.phrases(words) == [(0.0, 1.15, "我们今天去公园。")]


def test_chinese_and_japanese_hooks_and_cue_lines_are_never_cut_inside_a_word():
    assert moments.hook_is_complete("你绝对想不到") and moments.clean_hook("你绝对想不到，") == "你绝对想不到"
    assert not moments.hook_is_complete("你绝对想不到的秘密其实就在我们身边每天都能看到"), "past twelve characters"
    assert moments.complete_hook("你绝对想不到的秘密，其实就在我们身边每天都能看到") == "你绝对想不到的秘密"
    assert moments.complete_hook("你绝对想不到的秘密其实就在我们身边每天都能看到") == "", "no clause to stop at"
    assert moments.complete_hook("今日は晴れです") == "今日は晴れです"
    assert moments.hook_is_complete("오늘 날씨가 정말 좋아요"), "Korean counts its spaced words as before"
    assert render._short_cue_line("这是一个非常非常长的标题，用来测试中文的切分是否正确，不会断开") == "这是一个非常非常长的标题"
    whole = "这是一个非常非常长的标题用来测试中文的切分是否正确不会断开"
    assert render._short_cue_line(whole) == whole, "one clause is drawn smaller, never cut"
    assert render._short_cue_line("The quick brown fox jumps over the lazy dog and keeps on running") == \
        "The quick brown fox jumps over the lazy dog"


def test_japanese_text_asks_libass_for_japanese_glyph_shapes():
    head = lambda ass: ass.split("[V4+ Styles]")[0]  # noqa: E731
    assert "Language: ja" in head(captions.build_ass([], "今日は晴れ", 5.0, "Font"))
    assert "Language" not in head(captions.build_ass([], "今天天气很好", 5.0, "Font"))
    assert "Language" not in head(captions.build_ass([], "Hello there", 5.0, "Font"))


# ---- the AI's writing and translations -----------------------------------------------------------------------------

def test_the_ai_writes_titles_in_each_language():
    from app.clipper.moments import Sentence

    for code in ("zh", "ja", "ko"):
        lang = languages.BY_CODE[code]
        prompt = moments._speech_prompt([Sentence(0, 0.0, 2.0, ZH, 0, 3)], 2, "Title", language=code)
        assert f"{lang.name} ({lang.native})" in prompt and "Hinglish" not in prompt, code


def test_a_translation_must_be_in_the_languages_own_script():
    text = {"hook": "", "title": "t", "reveal": "", "description": "", "tags": [], "cards": []}

    def reply(line):
        return {"lines": [line], "hook": "", "title": "t", "reveal": "", "description": "", "hashtags": [], "cards": []}

    good = {"zh": "这是真的", "ja": "これは本当です", "ko": "이것은 사실입니다"}
    for code, line in good.items():
        lang = languages.BY_CODE[code]
        assert translate._accepted(reply(line), lang, ["this is true"], text) is not None, code
        assert translate._accepted(reply("this is true"), lang, ["this is true"], text) is None, f"{code}: untranslated"
        for other, wrong in good.items():
            if other != code:
                assert translate._accepted(reply(wrong), lang, ["this is true"], text) is None, f"{other} for {code}"
    assert translate._accepted(reply(f"这是{RARE}"), languages.BY_CODE["zh"], ["x"], text) is None, "no empty box"
    prompt = translate._prompt("en", [languages.BY_CODE[c] for c in ("zh", "ja", "ko")], ["x"], text)
    assert "Chinese in Simplified Chinese characters" in prompt and "Japanese in kanji and kana" in prompt
    assert "Korean in Hangul script" in prompt


# ---- real libass (slow) ---------------------------------------------------------------------------------------------

def _libass(ass: str, where: Path, at: float = 0.5):
    """(the frame libass draws at ``at`` over black as an RGB array, libass's own log)."""
    import numpy as np

    where.mkdir(exist_ok=True)
    (where / "fonts").mkdir(exist_ok=True)
    shutil.copy(fonts.bundled_font("han"), where / "fonts")
    (where / "c.ass").write_text(ass, encoding="utf-8")
    run = subprocess.run(["ffmpeg", "-v", "verbose", "-f", "lavfi", "-i", "color=c=black:s=1080x1920:r=25:d=3",
                          "-vf", "ass=c.ass:fontsdir=fonts", "-ss", f"{at:.2f}", "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], cwd=where, stdin=subprocess.DEVNULL, capture_output=True,
                         check=True)
    log = run.stderr.decode("utf-8", "replace")
    return np.frombuffer(run.stdout, np.uint8).reshape(1920, 1080, 3).astype(int), log


def _bands(mask) -> list[tuple[int, int]]:
    """The rows of each separate band of ink, top to bottom."""
    import numpy as np

    rows = mask.any(axis=1)
    edges = np.flatnonzero(np.diff(np.concatenate(([0], rows.astype(np.int8), [0]))))
    return [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2])]


@pytest.mark.slow
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not on PATH")
@pytest.mark.parametrize("code,line", [("zh", ZH), ("ja", JA), ("ko", KO)])
def test_libass_draws_every_glyph_from_the_bundled_face(tmp_path, code, line):
    """The hook and a caption line, as the renderer writes them: libass picks the bundled face and finds every glyph in
    it (it logs each glyph it has to look for in another font: on a machine without that font, an empty box)."""
    font = languages.BY_CODE[code].font
    hook = {"zh": "你绝对想不到", "ja": "まさかの結末", "ko": "절대 모를 비밀"}[code]
    ass = captions.build_ass([], hook, 3.0, captions.font_family(font), font, phrases=[(0.0, 2.5, line)])
    rgb, log = _libass(ass, tmp_path / code, 1.0)
    assert "-> NotoSansCJKsc-Bold" in log, "libass chose the bundled face"
    assert "not found" not in log, [ln for ln in log.splitlines() if "not found" in ln]
    ink = rgb.max(axis=2) > 60
    assert ink[:700].sum() > 2000 and ink[1000:1500].sum() > 2000, "the hook and the caption line both draw"


@pytest.mark.slow
def test_the_coverage_rule_is_exactly_the_faces_han_and_kana():
    """Every kana and Han letter the caption code would draw (fonts.cjk_covered) has a glyph in the face, so none can
    come out as an empty box; Hangul syllables (sampled) and the jamo of "ㅋㅋ" have one too."""
    from PIL import ImageFont

    face = ImageFont.truetype(fonts.bundled_font("han"), 16)
    blank = bytes(face.getmask("\ue000"))
    letters = [chr(c) for c in range(0x3040, 0xA000) if fonts.script_of(chr(c)) in ("han", "kana")]
    covered = [c for c in letters if fonts.cjk_covered(c)]
    assert len(covered) > 9000
    assert [c for c in covered if bytes(face.getmask(c)) == blank] == []
    hangul = [*range(0xAC00, 0xD7A4, 97), *range(0x3131, 0x318F)]
    assert all(bytes(face.getmask(chr(c))) != blank for c in hangul)


@pytest.mark.slow
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not on PATH")
def test_libass_reports_the_letter_the_face_lacks(tmp_path):
    """The check above can fail: a letter outside the face is logged (and the caption code never draws one)."""
    font = fonts.bundled_font("han")
    head = captions.build_ass([], "", 3.0, captions.font_family(font)).split("[Events]")[0]
    ass = (f"{head}[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
           f"Dialogue: 1,0:00:00.00,0:00:03.00,Caption,,0,0,0,,{{\\an5\\pos(540,960)}}我们{RARE}\n")
    assert f"Glyph 0x{ord(RARE):X} not found" in _libass(ass, tmp_path / "rare")[1]


@pytest.mark.slow
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not on PATH")
def test_libass_breaks_a_chinese_line_after_its_clause_mark(tmp_path):
    """A translated line too long for one row is drawn as two, split exactly after its "，": each row is as wide as
    its half drawn alone, and nothing is cut off."""
    import numpy as np

    font = fonts.bundled_font("han")
    family = captions.font_family(font)
    line = "我们今天下午一起去公园散步，天气非常好大家都很开心"
    first, second = "我们今天下午一起去公园散步，", "天气非常好大家都很开心"
    assert captions._line_breaks(captions.caption_tokens(line)) == [first, second]
    ass = captions.build_ass([], "", 3.0, family, font, phrases=[(0.0, 2.5, line)])
    event = next(ln for ln in ass.splitlines() if ln.startswith("Dialogue"))
    size = int(event.split("\\fs", 1)[1].split("\\", 1)[0].split("}", 1)[0])
    ink = _libass(ass, tmp_path / "both")[0].max(axis=2) > 60
    bands = _bands(ink)
    assert len(bands) == 2, f"two rows, got {bands}"

    def width(mask):
        cols = np.flatnonzero(mask.any(axis=0))
        return int(cols.max() - cols.min()), int(cols.min()), int(cols.max())

    head = ass.split("[Events]")[0]
    for (top, bottom), half in zip(bands, (first, second)):
        alone = (f"{head}[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                 f"Dialogue: 1,0:00:00.00,0:00:03.00,Caption,,0,0,0,,{{\\an5\\pos(540,960)\\fs{size}}}{half}\n")
        expected = width(_libass(alone, tmp_path / f"half{len(half)}")[0].max(axis=2) > 60)[0]
        drawn, left, right = width(ink[top:bottom])
        assert abs(drawn - expected) <= 0.03 * expected, f"{half!r}: {drawn}px drawn, {expected}px alone"
        assert left > 0 and right < 1079, "inside the frame"


@pytest.mark.slow
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not on PATH")
def test_libass_draws_japanese_kanji_in_their_japanese_shapes(tmp_path):
    """直, 骨 and 角 are drawn differently in Chinese and Japanese type. A Japanese hook (kana beside them) is written
    with the Language header, and with it libass draws the face's Japanese forms: the same file without the header
    (the Chinese forms) comes out differently, while kana alone, the same in both, does not."""
    font = fonts.bundled_font("han")
    family = captions.font_family(font)

    def letters(rgb):
        """The hook's dark letters inside its yellow box."""
        import numpy as np

        top = rgb[:700]
        yellow = (top[..., 0] > 180) & (top[..., 1] > 150) & (top[..., 2] < 90)
        rows, cols = np.flatnonzero(yellow.any(axis=1)), np.flatnonzero(yellow.any(axis=0))
        box = np.zeros_like(yellow)
        box[rows.min():rows.max() + 1, cols.min():cols.max() + 1] = True
        return box & (top.max(axis=2) < 80)

    def drawn(hook, name):
        ass = captions.build_ass([], hook, 3.0, family, font)
        assert "Language: ja" in ass
        with_header = letters(_libass(ass, tmp_path / name)[0])
        without = letters(_libass(ass.replace("Language: ja\n", ""), tmp_path / f"{name}-zh")[0])
        return with_header, without

    japanese, chinese = drawn("直骨角です", "kanji")
    assert chinese.sum() > 2000 and (japanese ^ chinese).sum() > 0.05 * chinese.sum(), "Japanese forms"
    japanese, chinese = drawn("ですます", "kana")
    assert (japanese ^ chinese).sum() == 0, "only the header differs"
