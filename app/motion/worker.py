"""The voice step, run in the motion venv (``MOTION_PYTHON``): Kokoro TTS, one wav per narration line.

Kept apart from ``app.*`` on purpose: kokoro-onnx lives in its own venv, so this file imports only the stdlib.
``python -m app.motion.worker tts job.json``. The frames are drawn by the Remotion project (app/motion/remotion).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

# Kokoro voices: af_heart is the only grade-A English voice; Hindi has four grade-C voices (VOICES.md).
VOICES = {"en": ("af_heart", "en-us"), "hi": ("hm_omega", "hi")}


def tts(job: dict) -> dict:
    import soundfile as sf
    from kokoro_onnx import Kokoro

    cache = Path(job["cache"])
    kokoro = Kokoro(str(cache / "kokoro-v1.0.onnx"), str(cache / "voices-v1.0.bin"))
    voice, lang = VOICES[job["lang"]]
    out = Path(job["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    durations = []
    for i, line in enumerate(job["lines"]):
        audio, rate = kokoro.create(line, voice=voice, lang=lang, speed=float(job.get("speed", 1.08)))
        sf.write(out / f"line{i:02d}.wav", audio, rate)
        durations.append(len(audio) / rate)
    return {"durations": durations}


if __name__ == "__main__":
    kind, job_path = sys.argv[1], Path(sys.argv[2])
    if kind != "tts":
        raise SystemExit(f"unknown step {kind!r}")
    job = json.loads(job_path.read_text(encoding="utf-8"))
    job_path.with_suffix(".out.json").write_text(json.dumps(tts(job)), encoding="utf-8")
