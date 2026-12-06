"""A stickman Short's finished sound from a narration spoken elsewhere (docs/saas/motion-stickman.md):

    python -m app.motion.stickman.sound SCRIPT.json NARRATION_DIR OUT_DIR

NARRATION_DIR holds voice/lineNN.wav and the worker's tts_job.out.json (scripts/colab/narration_job.py). The same
engine as story3d (pipeline.plan_voice, audio.foley, pipeline.soundtrack): the lines on the story timeline with a
breath before the twist, Whisper-aligned words, each place's ambience, what the narrator names (thunder, a truck),
the music arc and the -14 LUFS mix. Writes OUT_DIR/audio/mix.wav plus timing.json (the scenes' spans, the reveal and
every word's time), which app.motion.stickman.lightning turns into shots and captions.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .. import audio, film3d, pipeline

FPS = 24


def build(script: dict, narration: Path, out: Path, cache: Path) -> dict:
    said = json.loads((narration / "tts_job.out.json").read_text(encoding="utf-8"))
    plan = pipeline.plan_voice(script, "story3d", script["title"], "curious", said["voice"], said,
                               narration / "voice", cache)
    film = {"fps": FPS, "beats": [  # what foley needs of a film: each line's place and the actions it shows
        {"place": scene["place"], "start": round(s * FPS), "end": round(e * FPS),
         "actors": [{"clips": [[shot["action"], 0.0] for shot in scene["shots"][:1]]}]}
        for scene, (s, _, e) in zip(script["scenes"], plan["spans"])]}
    words = [w for ws in plan["line_words"] for w in ws]
    plan["cues"] = film3d.cues(plan["reveal"])
    plan["foley"] = audio.foley(film, [], words, plan["duration"], cache, plan["seed"])
    out.mkdir(parents=True, exist_ok=True)
    mix = pipeline.soundtrack(plan, out)
    timing = {"duration": plan["duration"], "reveal": plan["reveal"], "spans": plan["spans"], "voice": plan["voice"],
              "music": plan["music"], "mix": str(mix.relative_to(out)).replace("\\", "/"),
              "words": [[[w.text, w.start, w.end] for w in ws] for ws in plan["line_words"]]}
    (out / "timing.json").write_text(json.dumps(timing, indent=1), encoding="utf-8")
    return timing


if __name__ == "__main__":
    got = build(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")), Path(sys.argv[2]), Path(sys.argv[3]),
                Path(sys.argv[3]) / "cache")
    print(json.dumps({k: got[k] for k in ("duration", "reveal", "voice", "music")}))
