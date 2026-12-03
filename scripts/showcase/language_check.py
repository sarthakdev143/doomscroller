"""Refuse a source whose speech is not in the language the edit list expects, before any clip is cut.

    python scripts/showcase/language_check.py --source-id mrbeast_plane --src source.mp4 --out checks/language.json

A file can carry a dub instead of the original track (the first copy of mrbeast_plane had a single audio stream
tagged "und" that was a Japanese dub). The clipper then hears another language, skips its speech path and wastes the
whole AI run. So this samples three 25 s windows (a quarter, half and three quarters through the source), sends each
to the pipeline's own speech-to-text (app.clipper.whisper_stt: Groq Whisper on Actions) and reads the language it
hears. It passes when at least two samples hear the edit list's "language" (default "en"). About 75 s of audio: a
cheap gate in front of a full cut. It also records the file's audio streams and their language tags.

Writes only languages and word counts, never the words. Exit 1 on a mismatch, 2 without a speech-to-text service.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import envload  # noqa: E402  (sets DOOMSCROLLER_ENV_FILE before app.* is imported)
from _common import duration, write_json  # noqa: E402

EDL = Path(__file__).resolve().parent / "edit_decision_list.json"
SAMPLE_SEC = 25.0
SAMPLE_AT = (0.25, 0.5, 0.75)


def audio_streams(path: Path) -> list[dict]:
    proc = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                           "stream=index,codec_name,channels:stream_tags=language,handler_name,title",
                           "-of", "json", str(path)], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                          check=True)
    return json.loads(proc.stdout).get("streams") or []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--edl", default=str(EDL))
    ap.add_argument("--source-id", required=True)
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    envload.load()
    doc = json.loads(Path(args.edl).read_text(encoding="utf-8"))["sources"][args.source_id]
    want = str(doc.get("language") or "en").lower()[:2]
    src = Path(args.src)
    audio = int(doc.get("audio_stream", 0))
    from app.clipper import whisper_stt

    report: dict = {"source_id": args.source_id, "expected": want, "audio_streams": audio_streams(src),
                    "audio_stream_used": audio, "samples": []}
    if not whisper_stt.available():
        write_json(Path(args.out), report)
        print("::error title=No speech-to-text::CLIP_STT_* is not configured, so the language cannot be checked")
        return 2
    total = duration(src)
    with tempfile.TemporaryDirectory() as tmp:
        for k, share in enumerate(SAMPLE_AT):
            at = max(0.0, total * share - SAMPLE_SEC / 2)
            sample = Path(tmp) / f"sample_{k}.mp3"
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{at:.3f}", "-t",
                            str(SAMPLE_SEC), "-i", str(src), "-map", f"0:a:{audio}", "-ac", "1", "-ar", "16000",
                            "-b:a", "64k", str(sample)], check=True, stdin=subprocess.DEVNULL)
            try:
                body = whisper_stt._request(str(sample))
                heard = whisper_stt.language_code(body.get("language"))
                words = len(body.get("words") or []) or len(str(body.get("text") or "").split())
                entry = {"at": round(at, 1), "language": heard, "raw": str(body.get("language") or ""),
                         "words": words}
            except Exception as exc:  # a failed sample is not a vote either way
                entry = {"at": round(at, 1), "language": "", "error": type(exc).__name__}
            report["samples"].append(entry)
            print(f"[language] sample at {entry['at']}s: {entry.get('raw') or entry.get('error')} "
                  f"({entry.get('words', 0)} words)", flush=True)
    votes = sum(1 for s in report["samples"] if s.get("language") == want)
    heard = [s.get("language") for s in report["samples"] if s.get("language")]
    report["verdict"] = "pass" if votes >= 2 else "fail"
    write_json(Path(args.out), report)
    tags = [((s.get("tags") or {}).get("language") or "untagged") for s in report["audio_streams"]]
    print(f"[language] audio streams: {len(tags)} ({', '.join(tags)}); expected {want}; heard {heard}", flush=True)
    if votes < 2:
        print(f"::error title=Wrong language::the speech sounds like {', '.join(heard) or 'nothing'}, not {want} "
              f"({votes} of {len(SAMPLE_AT)} samples). Is this a dubbed track? No clip is cut from it.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
