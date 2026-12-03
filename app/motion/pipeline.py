"""Questions in, a finished 1080x1920 Short out: script (AI), voice (Kokoro), animation (HTML/three.js in headless
Chromium), captions (the clipper's libass captions), music and SFX (the clipper's own), one ffmpeg mux.

    python -m app.motion.pipeline --template ranking --topic "tallest buildings" --lang en --tone curious --out DIR

Spike quality: see docs/saas/motion-spike.md. Kokoro and Playwright run in a separate venv named by MOTION_PYTHON;
the models, three.js and fonts are fetched once into MOTION_CACHE (nothing large is committed).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Optional

from app.clipper import captions, music, sfx
from app.clipper.media import run_ffmpeg
from app.clipper.transcribe import Word
from app.config import settings
from app.transformers.fonts import bundled_font, resolve_font
from app.winproc import background_subprocess_kwargs

from . import audio
from . import script as scripts
from .worker import DEFAULT_VOICE, VOICES

ROOT = Path(__file__).resolve().parent
FPS = 30
_LEAD, _GAP, _TAIL = 0.25, 0.35, 1.2
# Downloaded once into MOTION_CACHE; every licence permits commercial use (see docs/saas/motion-spike.md).
ASSETS = {
    "kokoro-v1.0.onnx": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
    "voices-v1.0.bin": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
    "three.min.js": "https://unpkg.com/three@0.158.0/build/three.min.js",
    "Anton-Regular.ttf": "https://github.com/google/fonts/raw/main/ofl/anton/Anton-Regular.ttf",
    "Montserrat.ttf": "https://github.com/google/fonts/raw/main/ofl/montserrat/Montserrat%5Bwght%5D.ttf",
    "NotoColorEmoji.ttf": "https://github.com/google/fonts/raw/main/ofl/notocoloremoji/NotoColorEmoji-Regular.ttf",
}


def _cache() -> Path:
    cache = Path(os.environ.get("MOTION_CACHE") or settings.content_path / "motion_cache")
    cache.mkdir(parents=True, exist_ok=True)
    for name, url in ASSETS.items():
        if not (cache / name).is_file():
            tmp = cache / f"{name}.part"
            urllib.request.urlretrieve(url, tmp)
            tmp.replace(cache / name)
    return cache


def _worker(kind: str, job: dict, path: Path) -> dict:
    path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    python = os.environ.get("MOTION_PYTHON") or sys.executable
    env = {**os.environ, "PYTHONPATH": str(ROOT.parents[1]), "PYTHONIOENCODING": "utf-8"}
    subprocess.run([python, "-m", "app.motion.worker", kind, str(path)], check=True, env=env,
                   stdin=subprocess.DEVNULL, **background_subprocess_kwargs(low_priority=True))
    return json.loads(path.with_suffix(".out.json").read_text(encoding="utf-8"))


def timeline(durations: list[float]) -> list[tuple[float, float, float]]:
    """(scene start, voice start, scene end) per line: each line is spoken a beat after its scene opens."""
    spans, cursor = [], 0.0
    for i, dur in enumerate(durations):
        voice = cursor + (_LEAD if i == 0 else 0.08)
        end = voice + dur + (_TAIL if i == len(durations) - 1 else _GAP)
        spans.append((cursor, voice, end))
        cursor = end
    return spans


def _screen_text(script: dict, i: int) -> list[str]:
    """What scene ``i`` shows in words, so the narrator leans on the same words."""
    if script["template"] == "ranking":
        items = script["items"]
        return [script["title"]] if i == 0 else [items[i - 1]["name"]] if i <= len(items) else []
    scene = script["scenes"][i]
    return [scene.get("headline", ""), script["title"] if i == 0 else ""]


def voice_track(script: dict, lines: list[str], voice_dir: Path, heard: list | None, durations: list[float]):
    """Each line's audio and caption words (times from the line's start), with numbers and on-screen words lifted
    and, in a ranking, a beat of silence before the #1 name. Returns (audios, words, anchored share per line)."""
    audios, words, anchored = [], [], []
    for i, line in enumerate(lines):
        sound = audio.load(voice_dir / f"line{i:02d}.wav")
        got, share = audio.align(line, heard[i] if heard else None, len(sound) / audio.RATE)
        sound = audio.lift(sound, audio.lifted(got, audio.screen_words(*_screen_text(script, i))))
        if script["template"] == "ranking" and i == len(script["items"]):
            at = audio.find(got, script["items"][-1]["name"])
            if at:
                sound, got = audio.pause_before(sound, got, at, 0.3)
        audios.append(sound)
        words.append(got)
        anchored.append(round(share, 2))
    return audios, words, anchored


def beats(script: dict, spans: list, words: list[list[Word]]) -> tuple[list, Optional[float]]:
    """Per scene the counter window (start, end) in video time, and the reveal time.

    A counter runs from its scene's voice to the moment the number is said, so the count lands as the narrator says
    it. The reveal is the #1 name in a ranking, and the cut after the hook in the facts template."""
    counts: list[Optional[tuple[float, float]]] = []
    for i, ((_, v, _), ws) in enumerate(zip(spans, words)):
        counting = (script["template"] == "ranking" and 1 <= i <= len(script["items"])) or (
            script["template"] == "facts" and script["scenes"][i]["kind"] == "stat")
        said = audio.said_number(ws)
        counts.append((round(v - 0.1, 3), round(max(v + 0.6, said[1]), 3)) if counting and said else
                      (round(v - 0.1, 3), round(v + 1.1, 3)) if counting else None)
    if script["template"] == "ranking":
        last = len(script["items"])
        at = audio.find(words[last], script["items"][-1]["name"])
        reveal = words[last][at].start if at is not None else spans[last][1] + 0.85
    else:
        reveal = spans[1][0] if len(spans) > 1 else None
    return counts, (round(reveal, 3) if reveal is not None else None)


def render(template: str, topic: str, lang: str, tone: str, out_dir: Path, caption_style: str = "pop",
           voice: str = "") -> Path:
    out_dir = out_dir.resolve()  # ffmpeg runs with out_dir as its cwd
    out_dir.mkdir(parents=True, exist_ok=True)
    clock = {"start": time.time()}
    cache = _cache()
    script_path = out_dir / "script.json"
    if script_path.is_file():  # re-renders spend no AI call
        script = json.loads(script_path.read_text(encoding="utf-8"))
    else:
        script = scripts.write(template, topic, lang, tone)
        if not script:
            raise SystemExit("the AI chain gave no usable script")
        script_path.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    clock["script"] = time.time()

    lines = scripts.lines(script)
    voice_dir = out_dir / "voice"
    voice = voice or DEFAULT_VOICE[lang]
    if VOICES[voice]["lang"] != lang:
        raise SystemExit(f"voice {voice} does not speak {lang}")
    said = _worker("tts", {"cache": str(cache), "voice": voice, "lines": lines, "out_dir": str(voice_dir)},
                   out_dir / "tts_job.json")
    clock["tts"] = time.time()
    audios, line_words, anchored = voice_track(script, lines, voice_dir, said.get("heard"), said["durations"])
    spans = timeline([len(a) / audio.RATE for a in audios])
    duration = spans[-1][2]
    line_words = [audio.shifted(ws, v) for ws, (_, v, _) in zip(line_words, spans)]
    counts, reveal = beats(script, spans, line_words)

    talk = [(w.start, w.end) for ws in line_words for w in ws]
    music_mood = audio.mood(" ".join(lines), tone)
    track = audio.pick(music_mood, f"{template}:{topic}") if settings.clip_music else None
    track_path = audio.fetch(track, cache) if track else None
    offset, drop = (audio.offset_for(audio.drops(track_path), reveal, duration, track["seconds"])
                    if track_path and reveal is not None else (0.0, None))

    data = {**script, "lang": lang, "tone": tone, "duration": duration,
            "scenes_t": [{"start": s, "voice": v, "end": e, "count": c,
                          "words": [[w.text, w.start, w.end] for w in ws]}
                         for (s, v, e), c, ws in zip(spans, counts, line_words)],
            "reveal": reveal, "drop": drop,
            "assets": {"dir": cache.as_uri(), "deva": Path(bundled_font("devanagari")).as_uri()}}
    silent = out_dir / "frames.mp4"
    frames = _worker("frames", {"html": str(ROOT / "templates" / f"{template}.html"), "data": data, "fps": FPS,
                                "duration": duration, "out_mp4": str(silent),
                                "workers": int(os.environ.get("MOTION_WORKERS") or os.cpu_count() or 2)},
                     out_dir / "frames_job.json")
    clock["frames"] = time.time()

    words = [w for ws in line_words for w in ws]
    font = resolve_font(settings.clip_font, " ".join(lines)) or ""
    ass = out_dir / "captions.ass"
    ass.write_text(captions.build_ass(words, "", duration, captions.font_family(font) if font else "Arial", font,
                                      layout=captions.Layout(caption_y=1400), caption_style=caption_style),
                   encoding="utf-8")
    cue_path = out_dir / "sfx.wav"
    cue_list = audio.cues(spans, counts, reveal)
    sfx.build_track(str(cue_path), duration, cue_list, seed=topic)
    import numpy as np
    voice_line = np.zeros(int(audio.RATE * duration) + 1, dtype=np.float32)
    for sound, (_, v, _) in zip(audios, spans):
        at = int(v * audio.RATE)
        voice_line[at:at + len(sound)] += sound[:len(voice_line) - at]
    bed = audio.bed(track_path, offset, duration) if track_path else None
    if bed is None and settings.clip_music:  # offline: the clipper's own beds rather than silence
        fallback = music.pick(f"{template}:{topic}")
        bed = audio.bed(fallback, 0.0, duration) if fallback else None
    # One mixed track at -14 LUFS for the final mux, plus the three stems (they sum to the mix before its gain).
    sound_dir = out_dir / "audio"
    sound_dir.mkdir(exist_ok=True)
    parts = audio.stems(voice_line, audio.load(cue_path), bed, talk, duration)
    for name, part in parts.items():
        audio.write_wav(sound_dir / f"{name}.wav", part)
    premix = sound_dir / "premix.wav"
    audio.write_wav(premix, sum(parts.values()))
    level, gain = audio.loudnorm(premix)
    mixed = sound_dir / "mix.wav"
    run_ffmpeg(["-i", str(premix), "-af", f"{level},aresample=48000", "-c:a", "pcm_s16le", str(mixed)])
    premix.unlink()
    cue_path.unlink()
    sheet = {"duration": duration, "lufs": audio.TARGET_LUFS, "stem_gain_db": gain, "voice": voice,
             "credits": [VOICES[voice]["credit"]],
             "files": {"mix": "audio/mix.wav", **{k: f"audio/{k}.wav" for k in parts}},
             "scenes": data["scenes_t"], "reveal": reveal, "drop": drop,
             "cues": [{"t": round(c.at, 3), "kind": c.sound} for c in cue_list],
             "music": {"mood": music_mood, **({k: track[k] for k in ("title", "artist", "file")} if track else {}),
                       "offset": offset, "licence": audio.LIBRARY["license"] if track_path else "synthesised"}}
    (out_dir / "audio.json").write_text(json.dumps(sheet, ensure_ascii=False, indent=1), encoding="utf-8")

    from app.clipper.render import _filter_path_arg
    fonts_dir = str(Path(font).parent) if font else str(out_dir)
    final = out_dir / f"{out_dir.name}.mp4"
    run_ffmpeg(["-i", str(silent), "-i", str(mixed), "-filter_complex",
                f"[0:v]ass={_filter_path_arg(str(ass))}:fontsdir={_filter_path_arg(fonts_dir)}[v]",
                "-map", "[v]", "-map", "1:a",
                "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(FPS),
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-t", f"{duration:.3f}", str(final)],
               cwd=str(out_dir))
    clock["done"] = time.time()
    report = {"video": str(final), "duration": round(duration, 1), "voice": voice, "aligned": anchored,
              "align_seconds": said.get("align_seconds"),
              "music": {"mood": music_mood, "track": track and track["title"], "offset": offset, "drop": drop,
                        "fetched": bool(track_path)},
              "reveal": reveal, "frames": frames,
              "seconds": {k: round(clock[k] - prev, 1) for k, prev in
                          zip(("script", "tts", "frames", "done"),
                              (clock["start"], clock["script"], clock["tts"], clock["frames"]))},
              "total_seconds": round(clock["done"] - clock["start"], 1)}
    (out_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return final


def _ask(value: str, question: str, choices: tuple[str, ...] = ()) -> str:
    hint = f" ({'/'.join(choices)})" if choices else ""
    while not value or (choices and value not in choices):
        value = input(f"{question}{hint}: ").strip()
    return value


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--template", default="")
    p.add_argument("--topic", default="")
    p.add_argument("--lang", default="")
    p.add_argument("--tone", default="")
    p.add_argument("--captions", default="pop")
    p.add_argument("--voice", default="", choices=("", *VOICES), help="default: the language's default voice")
    p.add_argument("--out", required=True)
    a = p.parse_args(argv)
    template = _ask(a.template, "Template", scripts.TEMPLATES)
    topic = _ask(a.topic, "What is the video about?")
    lang = _ask(a.lang, "Language", tuple(DEFAULT_VOICE))
    tone = _ask(a.tone, "Tone", scripts.TONES)
    print(render(template, topic, lang, tone, Path(a.out), a.captions, a.voice))


if __name__ == "__main__":
    main()
