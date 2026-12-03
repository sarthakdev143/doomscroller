"""How well each speech-to-text engine we hold a key for writes and times one language of app/clipper/languages.py.
Runs on GitHub Actions by hand (.github/workflows/stt-eval.yml), never on the owner's laptop: it spends the shared
free quotas.

The audio is real read speech with gold transcripts: utterances from Google's FLEURS test set (the language's
``Language.fleurs`` config, CC BY 4.0, https://huggingface.co/datasets/google/fleurs), joined end to end with 1.2s of
silence between them. That gives two kinds of ground truth without hand-labelling a single word:

- text: the gold transcript, so character and word error rates (CER, WER) after removing punctuation, and the share of
  letters in the language's own script (Whisper is known to write Hindi in Urdu script or romanised when left to guess);
- time: where each utterance's speech really starts and stops (the first and last speaking frame inside its span, by the
  same activity mask the clipper fits words with), and the inserted silences, where no word may sit.

Engines (each only when its key is in the environment and the language lists it in ``Language.stt``; keys are never
printed):

- ``sarvam``: the clipper's own path, ``app.clipper.sarvam.transcribe`` (saaras:v4 word timestamps, fitted to speech);
- ``deepgram-nova-3``: ``model=nova-3&language=<code>``;
- ``groq-whisper-large-v3`` and ``groq-whisper-large-v3-turbo``: ``language=<code>``, word timestamps, fitted to speech
  as the clipper fits Whisper's;
- ``local-whisper-<model>``: the clipper's own last route, faster-whisper on this machine's CPU
  (``whisper_stt.transcribe(..., local=True)``), when ``CLIP_LOCAL_STT_MODEL`` is set and requirements-local-stt.txt is
  installed. No key, no quota: .github/workflows/local-stt.yml scores it on every change to it.

Each row also says how long the engine took (``seconds``) and how many seconds of audio it got through per second
(``speed``), which is what decides the local model: it must get through a long source inside the runner's budget.

The report's first line says whether the clipper captions the language word by word today (an engine in
``Language.proven``) or line by line; a route whose timing errors here match English's earns a place in ``proven``.

    python scripts/stt_eval.py OUT_DIR --language ta [--utterances 14]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import unicodedata
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DOOMSCROLLER_ENV_FILE", "")

import httpx  # noqa: E402
import numpy as np  # noqa: E402

from app.clipper import languages, sarvam, whisper_stt  # noqa: E402
from app.clipper import transcribe as tr  # noqa: E402
from app.clipper.transcribe import Word  # noqa: E402
from app.config import settings  # noqa: E402
from app.logging_config import scrub_secrets  # noqa: E402
from app.transformers.fonts import script_of  # noqa: E402

FLEURS = "https://huggingface.co/datasets/google/fleurs/resolve/main/data"
RATE = 16000
GAP_SEC, LEAD_SEC = 1.2, 1.0
FRAME = 0.01


def _download(url: str, path: Path) -> Path:
    if not path.exists():
        with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(600, connect=30)) as r:
            r.raise_for_status()
            with open(path, "wb") as out:
                for chunk in r.iter_bytes(1 << 20):
                    out.write(chunk)
    return path


def _utterances(cache: Path, count: int, fleurs: str) -> list[dict]:
    base = f"{FLEURS}/{fleurs}"
    rows = []
    for line in _download(f"{base}/test.tsv", cache / "test.tsv").read_text(encoding="utf-8").splitlines():
        parts = line.split("\t")
        if len(parts) >= 6:
            seconds = int(parts[5]) / RATE if parts[5].isdigit() else 0
            if 6.0 <= seconds <= 13.0:
                rows.append({"id": parts[0], "file": parts[1], "text": parts[2], "seconds": seconds})
    seen, chosen = set(), []
    for row in sorted(rows, key=lambda r: (int(r["id"]), r["file"])):
        if row["id"] not in seen:  # FLEURS reads each sentence several times; one reading each
            seen.add(row["id"])
            chosen.append(row)
        if len(chosen) == count:
            break
    wanted = {r["file"]: r for r in chosen}
    with tarfile.open(_download(f"{base}/audio/test.tar.gz", cache / "test.tar.gz"), "r|gz") as tar:
        for member in tar:
            name = member.name.rsplit("/", 1)[-1]
            if name in wanted:
                wanted[name]["wav"] = tar.extractfile(member).read()
    return [r for r in chosen if "wav" in r]


def _pcm(data: bytes) -> np.ndarray:
    """16 kHz mono 16-bit samples of one FLEURS file (they ship as 32-bit float WAV, which ``wave`` cannot read)."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"],
                         input=data, capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype="<i2")


def _speech(pcm: np.ndarray, work: Path) -> np.ndarray:
    """Speaking frames of one recording, judged on its own (``sarvam.speech_frames``). Judged across the joined file,
    the level split falls between the inserted digital silence and everything else, so each recording's noise floor
    would count as speech."""
    path = work / "one.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(pcm.tobytes())
    mask = sarvam.speech_frames(str(path))
    return mask if mask is not None else np.ones(len(pcm) // int(RATE * FRAME), bool)


def _build(rows: list[dict], out: Path) -> tuple[Path, list[tuple[float, float]], float, np.ndarray]:
    pieces, spans, now = [np.zeros(int(LEAD_SEC * RATE), np.int16)], [], LEAD_SEC
    masks = []
    for row in rows:
        pcm = _pcm(row["wav"])
        spans.append((now, now + len(pcm) / RATE))
        masks.append((now, _speech(pcm, out)))
        pieces += [pcm, np.zeros(int(GAP_SEC * RATE), np.int16)]
        now += len(pcm) / RATE + GAP_SEC
    active = np.zeros(int(now / FRAME) + 1, bool)
    for start, mask in masks:
        first = int(round(start / FRAME))
        active[first:first + len(mask)] = mask[:len(active) - first]
    wav = out / "fleurs.wav"
    with wave.open(str(wav), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(np.concatenate(pieces).tobytes())
    mp3 = out / "fleurs.mp3"  # what transcribe() sends: mono 16 kHz MP3
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-ac", "1", "-ar", "16000", "-b:a", "48k", str(mp3)],
                   check=True, stdin=subprocess.DEVNULL)
    return mp3, spans, now, active


def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    text = "".join(" " if unicodedata.category(c)[0] in "PS" else c for c in text)
    return re.sub(r"\s+", " ", text).strip().lower()


def _edits(a: list, b: list) -> int:
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (x != y))
    return row[-1]


def _script_shares(text: str, lang: languages.Language) -> dict:
    """Share of letters in the language's own script (for a system-font language: not in any Indic script), in
    Arabic script, and ASCII."""
    letters = [c for c in text if c.isalpha()]
    n = max(1, len(letters))
    scripts = ("kana", "han") if lang.script == "kana" else (lang.script,)  # Japanese writes kanji among its kana
    own = (sum(script_of(c) == "default" for c in letters) if lang.system_font
           else sum(script_of(c) in scripts for c in letters))
    return {"own": round(own / n, 4),
            "arabic": round(sum("؀" <= c <= "ۿ" for c in letters) / n, 4),
            "latin": round(sum(c.isascii() for c in letters) / n, 4)}


def _timing(words: list[Word], spans: list[tuple[float, float]], active: np.ndarray) -> dict:
    """Signed errors are word time minus speech time (positive: the caption comes late). Speech starts at the first
    run of at least 120ms of speaking frames in the utterance, so a breath or a click does not count."""
    onsets, offsets, in_gaps = [], [], 0
    for start, end in spans:
        a, b = int(start / FRAME), min(len(active), int(end / FRAME))
        edges = np.flatnonzero(np.diff(np.concatenate(([0], active[a:b].astype(np.int8), [0]))))
        runs = [(x, y) for x, y in zip(edges[::2], edges[1::2]) if y - x >= 12]
        inside = [w for w in words if start - 0.3 <= (w.start + w.end) / 2 <= end + 0.3]
        if not runs or not inside:
            continue
        onsets.append(inside[0].start - (a + runs[0][0]) * FRAME)
        offsets.append(inside[-1].end - (a + runs[-1][1]) * FRAME)
    for w in words:
        middle = (w.start + w.end) / 2
        if not any(start - 0.3 <= middle <= end + 0.3 for start, end in spans):
            in_gaps += 1
    total = sum(max(0.0, w.end - w.start) for w in words) or 1.0
    on_speech = sum(active[int(w.start / FRAME):max(int(w.start / FRAME) + 1, int(w.end / FRAME))].mean()
                    * (w.end - w.start) for w in words if int(w.start / FRAME) < len(active)) / total

    def ms(values, q, signed=False):
        values = values if signed else [abs(v) for v in values]
        return round(1000 * float(np.quantile(values, q)), 0) if values else None

    return {"onset_median_ms": ms(onsets, 0.5), "onset_p90_ms": ms(onsets, 0.9), "onset_bias_ms": ms(onsets, 0.5, True),
            "offset_median_ms": ms(offsets, 0.5), "offset_p90_ms": ms(offsets, 0.9),
            "offset_bias_ms": ms(offsets, 0.5, True),
            "words_in_silence": in_gaps, "word_time_on_speech": round(float(on_speech), 3)}


def _groq(mp3: Path, model: str, duration: float, active: np.ndarray, code: str) -> list[Word]:
    key = os.environ["CLIP_STT_API_KEY"].split(",")[0].strip()
    with open(mp3, "rb") as audio:
        response = httpx.post("https://api.groq.com/openai/v1/audio/transcriptions",
                              headers={"authorization": f"Bearer {key}"},
                              data={"model": model, "language": code, "response_format": "verbose_json",
                                    "timestamp_granularities[]": ["word", "segment"],
                                    **({"prompt": whisper_stt.PROMPTS[code]} if code in whisper_stt.PROMPTS else {})},
                              files={"file": (mp3.name, audio, "audio/mpeg")}, timeout=300)
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}: {scrub_secrets(response.text[:200])}")
    words = whisper_stt.punctuated_words(response.json(), 0.0)
    return whisper_stt.align_to_speech(words, active, 0.0, duration)[0]


def _deepgram(mp3: Path, duration: float, code: str) -> list[Word]:
    key = os.environ["DEEPGRAM_API_KEY"].split(",")[0].strip()
    with open(mp3, "rb") as audio:
        response = httpx.post("https://api.deepgram.com/v1/listen",
                              params={"model": "nova-3", "language": code, "smart_format": "true", "punctuate": "true"},
                              headers={"Authorization": f"Token {key}", "Content-Type": "audio/mpeg"},
                              content=audio.read(), timeout=300)
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}: {scrub_secrets(response.text[:200])}")
    return tr.parse_response(response.json(), duration).words


def _local(mp3: Path, duration: float, code: str) -> tuple[list[Word], bool]:
    transcript = whisper_stt.transcribe(str(mp3), duration, language=code, local=True)
    if transcript is None:
        raise RuntimeError("no transcript (the log says why)")
    return transcript.words, transcript.word_timed


def _sarvam(mp3: Path, duration: float, sarvam_code: str) -> tuple[list[Word], bool]:
    settings.sarvam_api_key = os.environ["SARVAM_API_KEY"]
    transcript = sarvam.transcribe(str(mp3), duration, language_code=sarvam_code)
    if transcript is None:
        raise RuntimeError("no transcript")
    return transcript.words, transcript.word_timed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--language", default="hi", choices=languages.CODES)
    parser.add_argument("--utterances", type=int, default=14)
    args = parser.parse_args()
    lang = languages.BY_CODE[args.language]
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    cache = Path(os.environ.get("FLEURS_CACHE", out / "fleurs")) / lang.fleurs
    cache.mkdir(parents=True, exist_ok=True)
    rows = _utterances(cache, args.utterances, lang.fleurs)
    mp3, spans, duration, active = _build(rows, out)
    gold = _normalise(" ".join(r["text"] for r in rows))
    engines = {}
    if os.environ.get("SARVAM_API_KEY") and "sarvam" in lang.stt:
        engines["sarvam"] = lambda: _sarvam(mp3, duration, lang.sarvam)
    if os.environ.get("DEEPGRAM_API_KEY") and "deepgram" in lang.stt:
        engines["deepgram-nova-3"] = lambda: (_deepgram(mp3, duration, lang.code), True)
    if os.environ.get("CLIP_STT_API_KEY") and "whisper" in lang.stt:
        for model in ("whisper-large-v3", "whisper-large-v3-turbo"):
            engines[f"groq-{model}"] = (lambda m=model: (_groq(mp3, m, duration, active, lang.code), True))
    if whisper_stt.local_available() and "local_whisper" in lang.stt:
        engines[f"local-whisper-{settings.clip_local_stt_model}"] = lambda: _local(mp3, duration, lang.code)
    results = {"language": lang.code, "captions": lang.captions, "proven": list(lang.proven),
               "audio": {"utterances": len(rows), "seconds": round(duration, 1), "source": f"FLEURS {lang.fleurs} test",
                         "ids": [r["id"] for r in rows]}, "engines": {}}
    for name, run in engines.items():
        began = time.monotonic()
        try:
            words, word_timed = run()
        except Exception as exc:  # one engine failing costs only its row
            results["engines"][name] = {"error": scrub_secrets(str(exc))[:200]}
            continue
        took = time.monotonic() - began
        text = _normalise(" ".join(w.text for w in words))
        # Chinese and Japanese are scored by characters, as OpenAI scores them: spaces between words are not letters.
        chars, gold_chars = ((text.replace(" ", ""), gold.replace(" ", "")) if lang.script in ("han", "kana")
                             else (text, gold))
        results["engines"][name] = {
            "seconds": round(took, 1), "speed": round(duration / max(took, 0.001), 2),
            "words": len(words), "word_timed": word_timed,
            "cer": round(_edits(list(chars), list(gold_chars)) / max(1, len(gold_chars)), 4),
            "wer": round(_edits(text.split(), gold.split()) / max(1, len(gold.split())), 4),
            "script": _script_shares(" ".join(w.text for w in words), lang),
            **_timing(words, spans, active),
            "sample": " ".join(w.text for w in words[:24]),
        }
    (out / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    head = (f"| engine | CER | WER | {lang.script} | Arabic | onset med/p90/bias ms | offset med/p90/bias ms |"
            " words in silence | word time on speech | seconds (x realtime) |\n|---|---|---|---|---|---|---|---|---|---|")
    mode = (f"word by word ({', '.join(lang.proven)} proven)" if lang.proven
            else "line by line (no route's word timings proven yet)")
    lines = [f"{lang.name} ({lang.code}) STT on {len(rows)} FLEURS utterances ({duration:.0f}s), "
             f"{len(gold.split())} gold words. The clipper captions {lang.name} {mode}.", "", head]
    for name, r in results["engines"].items():
        if "error" in r:
            lines.append(f"| {name} | error: {r['error']} ||||||||| ")
            continue
        lines.append(f"| {name} | {r['cer']:.3f} | {r['wer']:.3f} | {r['script']['own']:.2f} | "
                     f"{r['script']['arabic']:.2f} | {r['onset_median_ms']}/{r['onset_p90_ms']}/{r['onset_bias_ms']} | "
                     f"{r['offset_median_ms']}/{r['offset_p90_ms']}/{r['offset_bias_ms']} | {r['words_in_silence']} | "
                     f"{r['word_time_on_speech']} | {r['seconds']} ({r['speed']}x) |")
    report = "\n".join(lines)
    print(report)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(report + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
