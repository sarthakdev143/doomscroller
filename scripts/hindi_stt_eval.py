"""How well each speech-to-text engine we hold a key for writes and times Hindi. Runs on GitHub Actions
(.github/workflows/hindi-stt-eval.yml), never on the owner's laptop.

The audio is real read Hindi with gold transcripts: utterances from Google's FLEURS test set (hi_in, CC BY 4.0,
https://huggingface.co/datasets/google/fleurs), joined end to end with 1.2s of silence between them. That gives two
kinds of ground truth without hand-labelling a single word:

- text: the gold transcript, so character and word error rates (CER, WER) after removing punctuation, and the share of
  letters in Devanagari (Whisper is known to write Hindi in Urdu script or romanised when left to guess);
- time: where each utterance's speech really starts and stops (the first and last speaking frame inside its span, by the
  same activity mask the clipper fits words with), and the inserted silences, where no word may sit.

Engines (each only when its key is in the environment; keys are never printed):

- ``sarvam``: the clipper's own path, ``app.clipper.sarvam.transcribe`` (saaras:v4 word timestamps, fitted to speech);
- ``deepgram-nova-3``: ``model=nova-3&language=hi``;
- ``groq-whisper-large-v3`` and ``groq-whisper-large-v3-turbo``: ``language=hi``, word timestamps, fitted to speech as
  the clipper fits Whisper's.

    python scripts/hindi_stt_eval.py OUT_DIR [--utterances 14]
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import unicodedata
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DOOMSCROLLER_ENV_FILE", "")

import httpx  # noqa: E402
import numpy as np  # noqa: E402

from app.clipper import sarvam, whisper_stt  # noqa: E402
from app.clipper import transcribe as tr  # noqa: E402
from app.clipper.transcribe import Word  # noqa: E402
from app.config import settings  # noqa: E402
from app.logging_config import scrub_secrets  # noqa: E402

FLEURS = "https://huggingface.co/datasets/google/fleurs/resolve/main/data/hi_in"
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


def _utterances(cache: Path, count: int) -> list[dict]:
    rows = []
    for line in _download(f"{FLEURS}/test.tsv", cache / "test.tsv").read_text(encoding="utf-8").splitlines():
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
    with tarfile.open(_download(f"{FLEURS}/audio/test.tar.gz", cache / "test.tar.gz"), "r|gz") as tar:
        for member in tar:
            name = member.name.rsplit("/", 1)[-1]
            if name in wanted:
                wanted[name]["wav"] = tar.extractfile(member).read()
    return [r for r in chosen if "wav" in r]


def _pcm(data: bytes) -> np.ndarray:
    with wave.open(io.BytesIO(data), "rb") as handle:
        assert handle.getframerate() == RATE and handle.getsampwidth() == 2, "FLEURS is 16 kHz 16-bit"
        pcm = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2")
        if handle.getnchannels() > 1:
            pcm = pcm.reshape(-1, handle.getnchannels())[:, 0]
    return pcm


def _build(rows: list[dict], out: Path) -> tuple[Path, list[tuple[float, float]], float]:
    pieces, spans, now = [np.zeros(int(LEAD_SEC * RATE), np.int16)], [], LEAD_SEC
    for row in rows:
        pcm = _pcm(row["wav"])
        spans.append((now, now + len(pcm) / RATE))
        pieces += [pcm, np.zeros(int(GAP_SEC * RATE), np.int16)]
        now += len(pcm) / RATE + GAP_SEC
    wav = out / "fleurs_hi.wav"
    with wave.open(str(wav), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(np.concatenate(pieces).tobytes())
    mp3 = out / "fleurs_hi.mp3"  # what transcribe() sends: mono 16 kHz MP3
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-ac", "1", "-ar", "16000", "-b:a", "48k", str(mp3)],
                   check=True, stdin=subprocess.DEVNULL)
    return mp3, spans, now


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


def _script_shares(text: str) -> dict:
    letters = [c for c in text if c.isalpha()]
    n = max(1, len(letters))
    return {"devanagari": round(sum("ऀ" <= c <= "ॿ" for c in letters) / n, 4),
            "arabic": round(sum("؀" <= c <= "ۿ" for c in letters) / n, 4),
            "latin": round(sum(c.isascii() for c in letters) / n, 4)}


def _timing(words: list[Word], spans: list[tuple[float, float]], active: np.ndarray) -> dict:
    onsets, offsets, in_gaps = [], [], 0
    for start, end in spans:
        a, b = int(start / FRAME), min(len(active), int(end / FRAME))
        spoken = np.flatnonzero(active[a:b])
        inside = [w for w in words if start - 0.3 <= (w.start + w.end) / 2 <= end + 0.3]
        if not len(spoken) or not inside:
            continue
        onsets.append(abs(inside[0].start - (a + spoken[0]) * FRAME))
        offsets.append(abs(inside[-1].end - (a + spoken[-1] + 1) * FRAME))
    for w in words:
        middle = (w.start + w.end) / 2
        if not any(start - 0.3 <= middle <= end + 0.3 for start, end in spans):
            in_gaps += 1
    total = sum(max(0.0, w.end - w.start) for w in words) or 1.0
    on_speech = sum(active[int(w.start / FRAME):max(int(w.start / FRAME) + 1, int(w.end / FRAME))].mean()
                    * (w.end - w.start) for w in words if int(w.start / FRAME) < len(active)) / total

    def ms(values, q):
        return round(1000 * float(np.quantile(values, q)), 0) if values else None

    return {"onset_median_ms": ms(onsets, 0.5), "onset_p90_ms": ms(onsets, 0.9),
            "offset_median_ms": ms(offsets, 0.5), "offset_p90_ms": ms(offsets, 0.9),
            "words_in_silence": in_gaps, "word_time_on_speech": round(float(on_speech), 3)}


def _groq(mp3: Path, model: str, duration: float, active: np.ndarray) -> list[Word]:
    key = os.environ["CLIP_STT_API_KEY"].split(",")[0].strip()
    with open(mp3, "rb") as audio:
        response = httpx.post("https://api.groq.com/openai/v1/audio/transcriptions",
                              headers={"authorization": f"Bearer {key}"},
                              data={"model": model, "language": "hi", "response_format": "verbose_json",
                                    "timestamp_granularities[]": ["word", "segment"]},
                              files={"file": (mp3.name, audio, "audio/mpeg")}, timeout=300)
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}: {scrub_secrets(response.text[:200])}")
    words = whisper_stt.punctuated_words(response.json(), 0.0)
    return whisper_stt.align_to_speech(words, active, 0.0, duration)[0]


def _deepgram(mp3: Path, duration: float) -> list[Word]:
    key = os.environ["DEEPGRAM_API_KEY"].split(",")[0].strip()
    with open(mp3, "rb") as audio:
        response = httpx.post("https://api.deepgram.com/v1/listen",
                              params={"model": "nova-3", "language": "hi", "smart_format": "true", "punctuate": "true"},
                              headers={"Authorization": f"Token {key}", "Content-Type": "audio/mpeg"},
                              content=audio.read(), timeout=300)
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}: {scrub_secrets(response.text[:200])}")
    return tr.parse_response(response.json(), duration).words


def _sarvam(mp3: Path, duration: float) -> tuple[list[Word], bool]:
    settings.sarvam_api_key = os.environ["SARVAM_API_KEY"]
    transcript = sarvam.transcribe(str(mp3), duration)
    if transcript is None:
        raise RuntimeError("no transcript")
    return transcript.words, transcript.word_timed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--utterances", type=int, default=14)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    cache = Path(os.environ.get("FLEURS_CACHE", out / "fleurs"))
    cache.mkdir(parents=True, exist_ok=True)
    rows = _utterances(cache, args.utterances)
    mp3, spans, duration = _build(rows, out)
    active = sarvam.speech_frames(str(out / "fleurs_hi.wav"))
    gold = _normalise(" ".join(r["text"] for r in rows))
    engines = {}
    if os.environ.get("SARVAM_API_KEY"):
        engines["sarvam"] = lambda: _sarvam(mp3, duration)
    if os.environ.get("DEEPGRAM_API_KEY"):
        engines["deepgram-nova-3"] = lambda: (_deepgram(mp3, duration), True)
    if os.environ.get("CLIP_STT_API_KEY"):
        for model in ("whisper-large-v3", "whisper-large-v3-turbo"):
            engines[f"groq-{model}"] = (lambda m=model: (_groq(mp3, m, duration, active), True))
    results = {"audio": {"utterances": len(rows), "seconds": round(duration, 1), "source": "FLEURS hi_in test",
                         "ids": [r["id"] for r in rows]}, "engines": {}}
    for name, run in engines.items():
        try:
            words, word_timed = run()
        except Exception as exc:  # one engine failing costs only its row
            results["engines"][name] = {"error": scrub_secrets(str(exc))[:200]}
            continue
        text = _normalise(" ".join(w.text for w in words))
        results["engines"][name] = {
            "words": len(words), "word_timed": word_timed,
            "cer": round(_edits(list(text), list(gold)) / max(1, len(gold)), 4),
            "wer": round(_edits(text.split(), gold.split()) / max(1, len(gold.split())), 4),
            "script": _script_shares(" ".join(w.text for w in words)),
            **_timing(words, spans, active),
            "sample": " ".join(w.text for w in words[:24]),
        }
    (out / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    head = ("| engine | CER | WER | Devanagari | Arabic | onset med/p90 ms | offset med/p90 ms | words in silence |"
            " word time on speech |\n|---|---|---|---|---|---|---|---|---|")
    lines = [f"Hindi STT on {len(rows)} FLEURS utterances ({duration:.0f}s), {len(gold.split())} gold words", "", head]
    for name, r in results["engines"].items():
        if "error" in r:
            lines.append(f"| {name} | error: {r['error']} |||||||| ")
            continue
        lines.append(f"| {name} | {r['cer']:.3f} | {r['wer']:.3f} | {r['script']['devanagari']:.2f} | "
                     f"{r['script']['arabic']:.2f} | {r['onset_median_ms']}/{r['onset_p90_ms']} | "
                     f"{r['offset_median_ms']}/{r['offset_p90_ms']} | {r['words_in_silence']} | "
                     f"{r['word_time_on_speech']} |")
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
