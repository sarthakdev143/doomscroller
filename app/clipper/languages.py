"""The languages the clipper captions: one row each, the only list of them. Stdlib only at import time, so the SaaS
loads it without the engine. Every surface reads it: speech-to-text routing (transcribe.py), the caption font and
script (fonts.SCRIPTS), the AI's writing language (moments.py), the job API/MCP ``language`` field and the new-job
picker (saas/jobs/service.py LanguageCode), the language shown on jobs, clips and in the editor, hashtags
(``hashtag``), and the site's language facts (saas/web/content.py). Captions and metadata are keyed by these codes,
and the renderer picks its font from the caption text's own script, so captions in a language other than the
speech's (translated captions) need no second list.

A language is listed only when a free speech-to-text route returns its words with timings and its script is drawn
correctly by libass with a font we ship or the system has (Indic, Arabic and CJK scripts: the bundled OFL Noto faces;
Latin, Cyrillic and Greek: the system font). Left out, with the reason: Thai (below), scripts with no bundled font
(Santali's Ol Chiki, Manipuri's Meetei Mayek), and Indian languages whose YouTube language tag and AI writing are
unchecked (Konkani, Maithili, Dogri, Bodo, Sanskrit, Kashmiri, Sindhi).

Chinese (Mandarin, Simplified), Japanese and Korean. OpenAI measures Whisper large-v3 on these by character error rate
(CER), not WER (the chart below; their words are not, or not reliably, spaced): Korean 3.1, Japanese 4.9, Mandarin
7.7, Thai 8.4. A word is wrong when any of its characters is, so a word error rate is at most the CER times the
characters per word: on the same FLEURS test sentences, split into words by ICU's dictionary segmenter, those average
1.69 (Chinese), 1.79 (Japanese), 2.99 (Korean) and 3.92 (Thai), which puts the word error rate at most 13.0, 8.8, 9.3
and 32.9. The first three are under the 15 below and are listed; Thai is left out until a word error rate under 15 is
measured for it (Deepgram nova-3 lists all four and publishes an error rate for none). Deepgram nova-3 transcribes each
(its ``zh`` is Mandarin in Simplified characters), and Whisper is prompted in Simplified Chinese
(``whisper_stt.PROMPTS``). One face draws all three, Noto Sans CJK Bold cut down to GB 2312, JIS X 0208 and every
Hangul syllable (fonts/README.md); Japanese text gets that face's Japanese glyph shapes (``captions.build_ass``).
Chinese and Japanese lines break only between the engine's words and after a clause mark, never inside a run of
characters (``captions.caption_tokens``). YouTube's tag for this Chinese is ``zh-Hans`` (``Language.youtube``).

Right to left: Urdu and Arabic. Urdu's Whisper large-v3 FLEURS WER is 20.6 (the chart below), so Whisper is no route
for it; Sarvam (``ur-IN``, one of its 22 languages) leads, Deepgram nova-3 (``ur``) behind it, as for Odia. Arabic's
is 9.6. Left out: Persian 29.4 and Hebrew 26.1 (Whisper writes too many wrong words; Deepgram nova-3 lists both but
publishes no error rate for either, and Sarvam has neither). libass orders a right-to-left line (fribidi) and joins
its letters (HarfBuzz); captions.py asks it to take each line's direction from its first letter. Speech detected as
Urdu is transcribed as Hindi (``heard``): Urdu captions are for jobs that ask for Urdu.

The 15 languages after Vietnamese are those whose Whisper large-v3 word error rate on FLEURS is under 15% (OpenAI's
large-v3 release, https://github.com/openai/whisper/discussions/1762, the FLEURS chart): Catalan 4.8, Malay 7.3,
Swedish 7.6, Finnish 7.7, Norwegian 7.8, Romanian 8.2, Slovak 9.2, Arabic 9.6, Czech 10.1, Croatian 10.8, Greek 10.9,
Danish 12.0, Bulgarian 12.5, Hungarian 12.9, Galician 13.1 (Vietnamese, already listed, is 8.6). Deepgram nova-3
transcribes each. Left out: Estonian 18.1, Slovenian 18.3, Latvian 19.4, Lithuanian 23.7, Welsh 28.6,
Icelandic 30.4, Afrikaans 32.4 and Swahili 34.1 (too many wrong words for captions), Basque (not on the FLEURS chart;
38.9 on Common Voice 15), Serbian (11.6 only after both sides were converted to Cyrillic: Whisper switches between
Latin and Cyrillic mid-transcript, so captions would mix scripts) and Filipino (13.0, but Whisper and Deepgram call it
Tagalog, ``tl``, and YouTube's tag for it is unchecked, as with the Indian languages above).

``stt``: the engines whose transcript of the language is used, best first (transcribe.py tries them in this order).
Each times every word itself: Sarvam saaras:v4 with ``timestamp_granularity=word`` (22 Indic languages,
https://docs.sarvam.ai/api-reference-docs/speech-to-text/transcribe), Deepgram nova-3 (60+ languages, a word list
with start and end, https://developers.deepgram.com/docs/models-languages-overview; free: a one-time $200 credit),
Groq's Whisper large-v3 (word timestamps, ~99 languages but no Odia; free daily quota). Sarvam leads for Indian
languages, then Deepgram, then Whisper; Whisper leads elsewhere (its free quota renews daily; Deepgram's credit does
not), Deepgram behind it. Hindi stays Sarvam-only, as it was (Whisper writes Hindi in Urdu script or romanised:
scripts/stt_eval.py). Gemini was considered and is not a route: its audio understanding returns text, with timestamps
only as MM:SS segments the model writes itself (https://ai.google.dev/gemini-api/docs/audio), never word timings,
and every language here already has a word-timed route. ``local_whisper`` (faster-whisper on the render machine's
CPU, app/clipper/whisper_stt.py) is the last route wherever Whisper is one: it spends no quota, so captions survive
every hosted service being out of quota or down. It is proven for no language: on FLEURS English its word starts came
out ~270ms early (median, .github/workflows/local-stt.yml), so its transcripts get line captions everywhere until
stt-eval proves its timings.

``proven``: the engines whose word timings have been measured right for the language (scripts/stt_eval.py, the
stt-eval workflow). Only those draw word-by-word captions; any other transcript of it is captioned line by line
(the hook and summary lines of the clean-vlog edit, as Hindi without word timings always was), and the job says so.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Language:
    code: str  # ISO 639-1: what a job asks for, what a clip records, YouTube's defaultLanguage
    name: str  # in English
    native: str
    script: str  # "latin", "cyrillic", "greek" (the system font draws them) or an app.transformers.fonts.SCRIPTS name
    # engines ("sarvam", "deepgram", "whisper", "local_whisper") whose transcript of it is used, best first
    stt: tuple[str, ...]
    proven: tuple[str, ...] = ()  # engines whose word timings are measured right for it: word-by-word captions
    sarvam: str = ""  # Sarvam's language_code, when Sarvam transcribes it
    fleurs: str = ""  # its FLEURS test set (scripts/stt_eval.py)

    @property
    def system_font(self) -> bool:
        return self.script in ("latin", "cyrillic", "greek")

    @property
    def font(self) -> Optional[str]:
        """The caption font for its script; None for the system font (or when its font is missing)."""
        from app.transformers.fonts import script_font

        return None if self.system_font else script_font(self.script)

    @property
    def caption_preview(self) -> str:
        """Which caption-look stills show it (static/media/caption-styles/*-{en,hi}-still.webp): Devanagari or Latin."""
        return "hi" if self.script == "devanagari" else "en"

    @property
    def youtube(self) -> str:
        """YouTube's tag for it (defaultLanguage): "zh-Hans" for Chinese, which is listed in Simplified characters."""
        return "zh-Hans" if self.code == "zh" else self.code

    @property
    def roman_titles(self) -> bool:
        """Whether its titles are Roman script mixed with English: how Indian creators (Sarvam's languages) title
        Shorts. Captions keep the speech's own script either way."""
        return bool(self.sarvam)

    @property
    def title_style(self) -> str:
        """How the AI writes a clip's title, hook, description and hashtags in it (moments.py, translate.py)."""
        if self.code == "en":
            return "plain English, like the speech"
        if self.code == "hi":
            return ("Hinglish (Hindi in Latin script mixed with everyday English words, the way Indian YouTubers title "
                    "their Shorts)")
        if self.roman_titles:
            return (f"{self.name} ({self.native}) written in Latin script, mixed with everyday English words, the way "
                    f"{self.name} YouTubers title their Shorts: not in {self.name} script, not pure English")
        return f"{self.name} ({self.native}), in the script the transcript uses, like the speech: never in English"

    @property
    def captions(self) -> str:
        """"word" when some route's word timings are proven for it, else "line"."""
        return "word" if self.proven else "line"


_INDIC = ("sarvam", "deepgram", "whisper", "local_whisper")
_WORLD = ("whisper", "deepgram", "local_whisper")

LANGUAGES: tuple[Language, ...] = (
    Language("en", "English", "English", "latin", _WORLD, ("whisper", "deepgram"), fleurs="en_us"),
    Language("hi", "Hindi", "हिन्दी", "devanagari", ("sarvam",), ("sarvam",), "hi-IN", "hi_in"),
    Language("bn", "Bengali", "বাংলা", "bengali", _INDIC, (), "bn-IN", "bn_in"),
    Language("ta", "Tamil", "தமிழ்", "tamil", _INDIC, (), "ta-IN", "ta_in"),
    Language("te", "Telugu", "తెలుగు", "telugu", _INDIC, (), "te-IN", "te_in"),
    Language("mr", "Marathi", "मराठी", "devanagari", _INDIC, (), "mr-IN", "mr_in"),
    Language("gu", "Gujarati", "ગુજરાતી", "gujarati", _INDIC, (), "gu-IN", "gu_in"),
    Language("kn", "Kannada", "ಕನ್ನಡ", "kannada", _INDIC, (), "kn-IN", "kn_in"),
    Language("ml", "Malayalam", "മലയാളം", "malayalam", _INDIC, (), "ml-IN", "ml_in"),
    Language("pa", "Punjabi", "ਪੰਜਾਬੀ", "gurmukhi", _INDIC, (), "pa-IN", "pa_in"),
    Language("or", "Odia", "ଓଡ଼ିଆ", "oriya", ("sarvam", "deepgram"), (), "od-IN", "or_in"),
    Language("as", "Assamese", "অসমীয়া", "bengali", _INDIC, (), "as-IN", "as_in"),
    Language("ne", "Nepali", "नेपाली", "devanagari", _INDIC, (), "ne-IN", "ne_np"),
    Language("ur", "Urdu", "اردو", "arabic", ("sarvam", "deepgram"), (), "ur-IN", "ur_pk"),
    Language("es", "Spanish", "Español", "latin", _WORLD, fleurs="es_419"),
    Language("pt", "Portuguese", "Português", "latin", _WORLD, fleurs="pt_br"),
    Language("fr", "French", "Français", "latin", _WORLD, fleurs="fr_fr"),
    Language("de", "German", "Deutsch", "latin", _WORLD, fleurs="de_de"),
    Language("it", "Italian", "Italiano", "latin", _WORLD, fleurs="it_it"),
    Language("nl", "Dutch", "Nederlands", "latin", _WORLD, fleurs="nl_nl"),
    Language("id", "Indonesian", "Bahasa Indonesia", "latin", _WORLD, fleurs="id_id"),
    Language("tr", "Turkish", "Türkçe", "latin", _WORLD, fleurs="tr_tr"),
    Language("pl", "Polish", "Polski", "latin", _WORLD, fleurs="pl_pl"),
    Language("ru", "Russian", "Русский", "cyrillic", _WORLD, fleurs="ru_ru"),
    Language("uk", "Ukrainian", "Українська", "cyrillic", _WORLD, fleurs="uk_ua"),
    Language("vi", "Vietnamese", "Tiếng Việt", "latin", _WORLD, fleurs="vi_vn"),
    # Whisper large-v3's FLEURS WER under 15%, best first (the module docstring has the source and the ones left out).
    Language("ca", "Catalan", "Català", "latin", _WORLD, fleurs="ca_es"),
    Language("ms", "Malay", "Bahasa Melayu", "latin", _WORLD, fleurs="ms_my"),
    Language("sv", "Swedish", "Svenska", "latin", _WORLD, fleurs="sv_se"),
    Language("fi", "Finnish", "Suomi", "latin", _WORLD, fleurs="fi_fi"),
    Language("no", "Norwegian", "Norsk", "latin", _WORLD, fleurs="nb_no"),
    Language("ro", "Romanian", "Română", "latin", _WORLD, fleurs="ro_ro"),
    Language("sk", "Slovak", "Slovenčina", "latin", _WORLD, fleurs="sk_sk"),
    Language("ar", "Arabic", "العربية", "arabic", _WORLD, fleurs="ar_eg"),
    Language("cs", "Czech", "Čeština", "latin", _WORLD, fleurs="cs_cz"),
    Language("hr", "Croatian", "Hrvatski", "latin", _WORLD, fleurs="hr_hr"),
    Language("el", "Greek", "Ελληνικά", "greek", _WORLD, fleurs="el_gr"),
    Language("da", "Danish", "Dansk", "latin", _WORLD, fleurs="da_dk"),
    Language("bg", "Bulgarian", "Български", "cyrillic", _WORLD, fleurs="bg_bg"),
    Language("hu", "Hungarian", "Magyar", "latin", _WORLD, fleurs="hu_hu"),
    Language("gl", "Galician", "Galego", "latin", _WORLD, fleurs="gl_es"),
    # Whisper large-v3's FLEURS character error rate, as a word error rate under 15 (the module docstring).
    Language("zh", "Chinese", "简体中文", "han", _WORLD, fleurs="cmn_hans_cn"),
    Language("ja", "Japanese", "日本語", "kana", _WORLD, fleurs="ja_jp"),
    Language("ko", "Korean", "한국어", "hangul", _WORLD, fleurs="ko_kr"),
)
BY_CODE = {lang.code: lang for lang in LANGUAGES}
CODES = tuple(BY_CODE)


def get(raw: object) -> Optional[Language]:
    """The row for a code as an engine writes it ("ta", "ta-IN", "TA"), or for Sarvam's own ("od-IN"); else None."""
    text = str(raw or "").strip()
    found = next((lang for lang in LANGUAGES if lang.sarvam and lang.sarvam.lower() == text.lower()), None)
    return found or BY_CODE.get(text.lower().replace("_", "-").split("-")[0])


def heard(raw: object) -> Optional[Language]:
    """The row for a language an engine detected in the audio. Spoken Hindi and Urdu are one language that only the
    script tells apart, and engines hear Hindi as Urdu (Whisper above all), so a detected Urdu is taken as Hindi:
    Urdu captions are drawn when the job asks for Urdu."""
    lang = get(raw)
    return BY_CODE["hi"] if lang is not None and lang.code == "ur" else lang


def sarvam_code(raw: object) -> str:
    """Sarvam's language_code for a language Sarvam transcribes first, else ""."""
    lang = get(raw)
    return lang.sarvam if lang and lang.stt[0] == "sarvam" else ""


def label(raw: object) -> str:
    """Its English name, or "" for a code not listed."""
    lang = get(raw)
    return lang.name if lang else ""


def youtube_code(raw: object) -> str:
    """YouTube's tag for a listed code (``Language.youtube``); any other code as given."""
    lang = BY_CODE.get(str(raw or "").strip().lower())
    return lang.youtube if lang else str(raw or "").strip()


def caption_preview(raw: object) -> str:
    lang = get(raw)
    return lang.caption_preview if lang else "en"


def hashtag(raw: object) -> str:
    """A hashtag's text in any listed script: letters, digits and "_", with the vowel signs that complete them
    (Unicode category M; dropping them turns "தமிழ்" into "தமழ"). Everything else goes."""
    import unicodedata

    return "".join(c for c in str(raw or "") if c.isalnum() or c == "_" or unicodedata.category(c).startswith("M"))


def speech_language(transcript) -> str:
    """The code of the listed language ``transcript`` is speech in, or "".

    English as before (``is_english_speech``). Sarvam's words are speech in the language it was asked for. Another
    engine's transcript counts when it is speech (``Transcript._is_speech``), the language lists that engine, and
    its words are mostly in the language's script: Whisper writing Punjabi in Shahmukhi would draw nothing."""
    if transcript is None:
        return ""
    if transcript.is_english_speech:
        return "en"
    lang = get(transcript.language)
    if lang is None or transcript.engine not in lang.stt or not transcript.words:
        return ""
    if transcript.engine == "sarvam":
        return lang.code
    if not transcript._is_speech:
        return ""
    if not lang.system_font:
        from app.transformers.fonts import dominant_script

        if dominant_script(" ".join(w.text for w in transcript.words[:200])) != lang.script:
            return ""
    return lang.code


def word_timed(transcript) -> bool:
    """Whether captions may be drawn word by word: the engine timed each word itself and its timings are proven for
    the language (``Language.proven``). A transcript that is not listed speech keeps its engine's own answer."""
    if transcript is None:
        return True
    if not transcript.word_timed:
        return False
    spoken = speech_language(transcript)
    return not spoken or transcript.engine in BY_CODE[spoken].proven


def caption_note(asked: str, transcript, timed: bool) -> str:
    """The one note a job gets when its speech is not captioned word by word for a language reason, in plain words;
    "" when there is none. ``asked``: the language the customer chose ("auto" or a code)."""
    spoken = speech_language(transcript)
    if spoken:
        if timed:
            return ""
        name = BY_CODE[spoken].name
        why = ("its word timings are not yet proven" if transcript.word_timed
               else "the speech-to-text service did not time each word")
        return f"{name} speech gets its hook and summary lines on screen, not word-by-word captions: {why}."
    asked_lang = get(asked)
    if transcript is None:
        if asked_lang is not None:
            return (f"No speech-to-text service could transcribe {asked_lang.name} for this video, so its clips have "
                    f"no captions.")
        return ""
    heard = transcript.spoken_language
    if heard and get(heard) is None:
        return (f"The speech sounds like a language we do not caption yet ({heard}), so the clips were cut on the "
                f"picture and sound.")
    if heard:
        return (f"No speech-to-text service could transcribe {get(heard).name} for this video, so its clips have no "
                f"captions.")
    return ""
