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

from app.clipper import captions, music, sfx
from app.clipper.media import run_ffmpeg
from app.clipper.transcribe import Word
from app.config import settings
from app.transformers.fonts import bundled_font, resolve_font
from app.winproc import background_subprocess_kwargs

from . import script as scripts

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


def ready() -> bool:
    """Whether this machine has the stack render_script needs (runner_setup.sh installs it): a GitHub runner reports
    it as its `motion` capability, and one without it refuses motion jobs."""
    import importlib.util
    import shutil

    if not importlib.util.find_spec("kokoro_onnx"):
        return False
    if (ROOT / "remotion" / "package.json").is_file():
        return bool(shutil.which("node")) and (ROOT / "remotion" / "node_modules").is_dir()
    return bool(importlib.util.find_spec("playwright"))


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
        voice = cursor + (_LEAD if i == 0 else 0.12)
        end = voice + dur + (_TAIL if i == len(durations) - 1 else _GAP)
        spans.append((cursor, voice, end))
        cursor = end
    return spans


def words_for(line: str, start: float, dur: float) -> list[Word]:
    """Caption words spread over the line's audio by visible length.

    shortcut: Kokoro's ONNX export has no duration output, so word times are estimated within each line (lines are
    one sentence, so drift stays under ~0.3s); upgrade to forced alignment (faster-whisper word timestamps on our own
    audio) if captions ever read as late."""
    tokens = captions.caption_tokens(line)
    weights = [captions.visual_len(t) + 2 for t in tokens]
    total, at, out = sum(weights) or 1, start, []
    for token, weight in zip(tokens, weights):
        span = dur * weight / total
        out.append(Word(token, at, at + span))
        at += span
    return out


def render(template: str, topic: str, lang: str, tone: str, out_dir: Path, caption_style: str = "pop") -> Path:
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    script_path = out_dir / "script.json"
    if script_path.is_file():  # re-renders spend no AI call
        script = json.loads(script_path.read_text(encoding="utf-8"))
    else:
        script = scripts.write(template, topic, lang, tone)
        if not script:
            raise SystemExit("the AI chain gave no usable script")
        script_path.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    return Path(render_script(script, lang, tone, out_dir, caption_style=caption_style, seed=topic)["video"])


def render_script(script: dict, lang: str, tone: str, out_dir: Path, *, voice: str = "", caption_style: str = "pop",
                  watermark_text: str = "", seed: str = "", on_stage=None) -> dict:
    """The engine's entry point: a checked script (script.clean's shape) in, ``<out_dir>/<out_dir.name>.mp4`` out.
    -> the run's report ({"video", "duration", ...}). ``on_stage(stage, progress)`` hears each step and may raise to
    stop the render (a customer's cancel)."""
    out_dir = out_dir.resolve()  # ffmpeg runs with out_dir as its cwd
    out_dir.mkdir(parents=True, exist_ok=True)
    step = on_stage or (lambda stage, progress: None)
    clock = {"start": time.time()}
    cache = _cache()
    seed = seed or script.get("title") or ""
    template = script["template"]
    clock["script"] = time.time()

    lines = scripts.lines(script)
    voice_dir = out_dir / "voice"
    step("rendering", 0.2)
    durations = _worker("tts", {"cache": str(cache), "lang": lang, "voice": voice, "lines": lines,
                                "out_dir": str(voice_dir)}, out_dir / "tts_job.json")["durations"]
    clock["tts"] = time.time()
    step("rendering", 0.35)
    spans = timeline(durations)
    duration = spans[-1][2]

    data = {**script, "lang": lang, "tone": tone, "duration": duration,
            "scenes_t": [{"start": s, "voice": v, "end": e} for s, v, e in spans],
            "assets": {"dir": cache.as_uri(), "deva": Path(bundled_font("devanagari")).as_uri()}}
    silent = out_dir / "frames.mp4"
    frames = _worker("frames", {"html": str(ROOT / "templates" / f"{template}.html"), "data": data, "fps": FPS,
                                "duration": duration, "out_mp4": str(silent),
                                "workers": int(os.environ.get("MOTION_WORKERS") or os.cpu_count() or 2)},
                     out_dir / "frames_job.json")
    clock["frames"] = time.time()
    step("rendering", 0.85)

    words = [w for line, (_, v, _), d in zip(lines, spans, durations) for w in words_for(line, v, d)]
    font = resolve_font(settings.clip_font, " ".join(lines)) or ""
    ass = out_dir / "captions.ass"
    ass.write_text(captions.build_ass(words, "", duration, captions.font_family(font) if font else "Arial", font,
                                      layout=captions.Layout(caption_y=1400), caption_style=caption_style,
                                      watermark=watermark_text or ""),
                   encoding="utf-8")
    cue_path = out_dir / "sfx.wav"
    sfx.build_track(str(cue_path), duration, [sfx.Cue(s + 0.02, sfx.WHOOSH) for s, _, _ in spans[1:]]
                    + [sfx.Cue(v - 0.05, sfx.POP) for _, v, _ in spans[1:-1]], seed=seed)
    bed = music.pick(f"{template}:{seed}")

    from app.clipper.render import _filter_path_arg
    fonts_dir = str(Path(font).parent) if font else str(out_dir)
    inputs = ["-i", str(silent)]
    mix = []
    for i, (_, v, _) in enumerate(spans):
        inputs += ["-i", str(voice_dir / f"line{i:02d}.wav")]
        ms = int(v * 1000)
        mix.append(f"[{i + 1}:a]aresample=48000,adelay={ms}|{ms},apad[v{i}]")
    n = len(spans)
    inputs += ["-i", str(cue_path)]
    graph = mix + [f"{''.join(f'[v{i}]' for i in range(n))}amix=inputs={n}:normalize=0:duration=first,"
                   f"atrim=0:{duration:.3f},loudnorm=I=-14:TP=-1.5:LRA=9,aresample=48000[vo]",
                   f"[{n + 1}:a]aresample=48000,apad,atrim=0:{duration:.3f}[fx]"]
    parts = "[vo][fx]"
    if bed:
        inputs += ["-stream_loop", "-1", "-i", str(bed)]
        graph.append(f"[{n + 2}:a]aresample=48000,volume=0.10,atrim=0:{duration:.3f},"
                     f"afade=t=out:st={max(0.0, duration - 1.2):.3f}:d=1.2[bed]")
        parts += "[bed]"
    graph.append(f"{parts}amix=inputs={parts.count('[')}:normalize=0:duration=first,alimiter=limit=0.9[a]")
    graph.append(f"[0:v]ass={_filter_path_arg(str(ass))}:fontsdir={_filter_path_arg(fonts_dir)}[v]")
    final = out_dir / f"{out_dir.name}.mp4"
    run_ffmpeg([*inputs, "-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]",
                "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(FPS),
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-t", f"{duration:.3f}", str(final)],
               cwd=str(out_dir))
    thumb = final.with_suffix(".jpg")  # the payoff: the last beat a moment after it is said
    run_ffmpeg(["-ss", f"{min(duration - 0.1, spans[-1][1] + 0.6):.3f}", "-i", str(final), "-frames:v", "1",
                "-q:v", "3", str(thumb)], cwd=str(out_dir))
    clock["done"] = time.time()
    report = {"video": str(final), "thumbnail": str(thumb), "duration": round(duration, 1), "music": str(bed or ""),
              "frames": frames,
              "seconds": {k: round(clock[k] - prev, 1) for k, prev in
                          zip(("script", "tts", "frames", "done"),
                              (clock["start"], clock["script"], clock["tts"], clock["frames"]))},
              "total_seconds": round(clock["done"] - clock["start"], 1)}
    (out_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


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
    p.add_argument("--out", required=True)
    a = p.parse_args(argv)
    template = _ask(a.template, "Template", scripts.TEMPLATES)
    topic = _ask(a.topic, "What is the video about?")
    lang = _ask(a.lang, "Language", ("en", "hi"))
    tone = _ask(a.tone, "Tone", scripts.TONES)
    print(render(template, topic, lang, tone, Path(a.out), a.captions))


if __name__ == "__main__":
    main()
