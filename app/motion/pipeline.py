"""Questions in, a finished 1080x1920 Short out (docs/saas/motion-engine.md, docs/saas/motion-audio.md):

script (AI) → voice (Kokoro, SYSPIN for Marathi) → word timings (Whisper on our own audio) → timing props → frames and
captions (the Remotion project in app/motion/remotion: React + three.js in headless Chrome) → soundtrack (music with
its drop on the reveal, SFX, ducking, -14 LUFS) → one mux → the quality gate (app/motion/quality.py) → report.json.

    python -m app.motion.pipeline --template ranking --topic "tallest buildings" --lang en --tone curious --out DIR

Renders run on GitHub runners only (app/motion/runner_setup.sh installs the stack). The voice runs in the venv named
by MOTION_PYTHON (default: this one); the voice model, music and 3D models are fetched once into MOTION_CACHE.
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

from app.clipper import music, sfx
from app.clipper.media import run_ffmpeg
from app.clipper.transcribe import Word
from app.config import settings
from app.winproc import background_subprocess_kwargs

from . import audio, film3d, quality
from . import script as scripts
from .worker import DEFAULT_VOICE, VOICES, credits

ROOT = Path(__file__).resolve().parent
REMOTION = ROOT / "remotion"
FPS = 30
_LEAD, _GAP, _TAIL, _HOLD = 0.25, 0.35, 1.2, 0.45
# Downloaded once into MOTION_CACHE; every licence permits commercial use (see docs/saas/motion-spike.md).
ASSETS = {
    "kokoro-v1.0.onnx": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
    "voices-v1.0.bin": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
}


def ready() -> bool:
    """Whether this machine has the stack render_script needs (runner_setup.sh installs it): a GitHub runner reports
    it as its `motion` capability, and one without it refuses motion jobs. Every import the render path can reach
    must be here — the story/cartoon route imports skia, and a capability that claims motion without it accepts
    the job and dies at the first frame (2026-12-26: 3/3 production motion jobs)."""
    import importlib.util
    import shutil

    return (all(importlib.util.find_spec(m) for m in ("kokoro_onnx", "faster_whisper", "torch", "skia"))
            and bool(shutil.which("node")) and (REMOTION / "node_modules").is_dir())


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


def timeline(durations: list[float], hold: frozenset = frozenset(), gap: float | list = _GAP,
             tail: float = _TAIL) -> list[tuple[float, float, float]]:
    """(scene start, voice start, scene end) per line: each line is spoken a beat after its scene opens and holds
    ``gap`` past its last word (a tight story passes less); the lines in ``hold`` (a story's reveal) are waited for a
    breath longer, the silence before the twist."""
    spans, cursor = [], 0.0
    for i, dur in enumerate(durations):
        voice = cursor + (_LEAD if i == 0 else 0.08)
        after = gap[i] if isinstance(gap, (list, tuple)) else gap
        end = voice + dur + (tail if i == len(durations) - 1 else after) + (_HOLD if i + 1 in hold else 0.0)
        spans.append((cursor, voice, end))
        cursor = end
    return spans


# Per template: the list it narrates one line per entry of, and the field each entry shows as its name.
_SHOWN = {"ranking": ("items", "name"), "sizes": ("items", "name"), "map": ("countries", "name"),
          "globe": ("places", "name"), "timeline": ("events", "title")}
# Templates whose entries count a number up on screen as the narrator says it.
_COUNTING = ("ranking", "sizes", "map", "globe", "timeline")


def _entry(script: dict, i: int) -> Optional[dict]:
    """The list entry narrated by line ``i`` (line 0 is the hook), or None for the hook, the outro and facts."""
    if script["template"] not in _SHOWN:
        return None
    rows = script[_SHOWN[script["template"]][0]]
    return rows[i - 1] if 1 <= i <= len(rows) else None


def _screen_text(script: dict, i: int) -> list[str]:
    """What scene ``i`` shows in words, so the narrator leans on the same words."""
    if script["template"] == "facts":
        scene = script["scenes"][i]
        return [scene.get("headline", ""), script["title"] if i == 0 else ""]
    row = _entry(script, i)
    return [str(row.get(_SHOWN[script["template"]][1]) or "")] if row else [script["title"]] if i == 0 else []


def _payoff(script: dict) -> Optional[int]:
    """The line that names the biggest entry (a ranking's #1, a size comparison's largest), held a beat before."""
    return len(script["items"]) if script["template"] in ("ranking", "sizes") else None


def voice_track(script: dict, lines: list[str], voice_dir: Path, heard: list | None, durations: list[float]):
    """Each line's audio and caption words (times from the line's start), with numbers and on-screen words lifted
    and a beat of silence before the payoff name. Returns (audios, words, anchored share per line)."""
    audios, words, anchored = [], [], []
    payoff = _payoff(script)
    for i, line in enumerate(lines):
        sound = audio.load(voice_dir / f"line{i:02d}.wav")
        got, share = audio.align(line, heard[i] if heard else None, len(sound) / audio.RATE)
        sound = audio.lift(sound, audio.lifted(got, audio.screen_words(*_screen_text(script, i))))
        if i == payoff:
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
    it. The reveal is the payoff name (ranking, sizes), else the cut after the hook."""
    counts: list[Optional[tuple[float, float]]] = []
    for i, ((_, v, _), ws) in enumerate(zip(spans, words)):
        counting = (script["template"] in _COUNTING and _entry(script, i) is not None) or (
            script["template"] == "facts" and script["scenes"][i]["kind"] == "stat")
        said = audio.said_number(ws)
        counts.append((round(v - 0.1, 3), round(max(v + 0.6, said[1]), 3)) if counting and said else
                      (round(v - 0.1, 3), round(v + 1.1, 3)) if counting else None)
    last = _payoff(script)
    shown = next((i for i, s in enumerate(script.get("scenes", [])) if s.get("kind") == "reveal"), None)
    if shown is not None:  # story3d: the reveal scene's first word
        reveal = spans[shown][1]
    elif last is not None:
        at = audio.find(words[last], script["items"][-1]["name"])
        reveal = words[last][at].start if at is not None else spans[last][1] + 0.85
    else:
        reveal = spans[1][0] if len(spans) > 1 else None
    return counts, (round(reveal, 3) if reveal is not None else None)


def render(template: str, topic: str, lang: str, tone: str, out_dir: Path, voice: str = "") -> Path:
    """The CLI and the samples: write the script (or reuse ``out_dir/script.json``), then render_script."""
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
    return Path(render_script(script, lang, tone, out_dir, voice=voice, seed=topic)["video"])


def render_script(script: dict, lang: str, tone: str, out_dir: Path, *, voice: str = "", watermark_text: str = "",
                  seed: str = "", on_stage=None) -> dict:
    """The engine's entry point: a checked script (script.clean's shape) in, ``<out_dir>/<out_dir.name>.mp4`` out.
    -> the run's report ({"video", "thumbnail", "duration", "credits", "quality", ...}). ``on_stage(stage, progress)``
    hears each step and may raise to stop the render (a customer's cancel)."""
    out_dir = out_dir.resolve()  # ffmpeg runs with out_dir as its cwd
    out_dir.mkdir(parents=True, exist_ok=True)
    step = on_stage or (lambda stage, progress: None)
    template = script["template"]
    if template == "story" or (template == "story3d" and lang == "en"):  # the 2D cartoon draws the story
        from .cartoon import product as cartoon

        return cartoon.render_script(script, lang, tone, out_dir, voice=voice, watermark_text=watermark_text,
                                     on_stage=step)
    clock = {"start": time.time()}
    cache = _cache()
    seed = seed or script.get("title") or ""

    step("rendering", 0.1)
    plan = voice_plan(script, template, seed, lang, tone, voice, cache, out_dir)
    clock["voice"] = time.time()
    step("rendering", 0.25)
    duration = plan["duration"]
    # A story plays at the film's own 24 fps: 24 fps frames in a 30 fps composition repeat every fourth frame (judder).
    fps = film3d.FPS if template == "story3d" else FPS
    props = {**script, "template": template, "lang": lang, "tone": tone, "fps": fps, **timing_props(plan),
             "layout": quality.LAYOUT, "watermark": watermark_text}
    if template == "story3d":
        props["picture"] = film_picture(script, plan, out_dir, cache)
        step("rendering", 0.6)
    silent, boxes = out_dir / "frames.mp4", out_dir / "boxes.json"
    job = out_dir / "remotion_job.json"
    job.write_text(json.dumps({"props": props, "out": str(silent), "boxes": str(boxes), "cache": str(cache),
                               "concurrency": int(os.environ.get("MOTION_WORKERS") or os.cpu_count() or 2)},
                              ensure_ascii=False), encoding="utf-8")
    subprocess.run(["node", str(REMOTION / "render.mjs"), str(job)], check=True, cwd=str(REMOTION),
                   stdin=subprocess.DEVNULL, **background_subprocess_kwargs(low_priority=True))
    if props.get("picture"):  # an intermediate, not something MOTION_CACHE should keep
        (cache / "remotion-public" / props["picture"]).unlink(missing_ok=True)
    frames = json.loads(silent.with_name(silent.name + ".json").read_text(encoding="utf-8"))
    clock["frames"] = time.time()
    step("rendering", 0.85)

    mixed = soundtrack(plan, out_dir)
    final = out_dir / f"{out_dir.name}.mp4"
    # The picture is already final (captions included): copy it, encode only the audio.
    run_ffmpeg(["-i", str(silent), "-i", str(mixed), "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-t", f"{duration:.3f}", str(final)],
               cwd=str(out_dir))
    silent.unlink()
    thumb = final.with_suffix(".jpg")  # the payoff: the last beat a moment after it is said
    run_ffmpeg(["-ss", f"{min(duration - 0.1, plan['spans'][-1][1] + 0.6):.3f}", "-i", str(final), "-frames:v", "1",
                "-q:v", "3", str(thumb)], cwd=str(out_dir))
    clock["done"] = time.time()
    report = {"video": str(final), "thumbnail": str(thumb), "duration": round(duration, 1), "voice": plan["voice"],
              "aligned": plan["anchored"], "align_seconds": plan["align_seconds"], "music": plan["music"],
              "reveal": plan["reveal"], "credits": credits(plan["voice"]), "frames": frames,
              "seconds": {k: round(clock[k] - prev, 1) for k, prev in
                          zip(("voice", "frames", "done"), (clock["start"], clock["voice"], clock["frames"]))},
              "total_seconds": round(clock["done"] - clock["start"], 1),
              "quality": quality.check(final, boxes, out_dir, fps)}
    (out_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def film_picture(script: dict, plan: dict, out_dir: Path, cache: Path) -> str:
    """The story3d template's film (app/motion/film3d.py): Blender draws every beat's shots on this machine's GPU.
    Written under Remotion's public dir; -> its path there. Adds the picture's sound cues to ``plan`` and the render's
    timings to ``out_dir/render3d.json``."""
    film3d.check(script)
    words = [{"text": w.text, "start": w.start, "end": w.end} for ws in plan["line_words"] for w in ws]
    film = film3d.plan(script, plan["spans"], words, film3d.FPS, duration=plan["duration"])
    rel = f"story3d/{out_dir.name}.mp4"
    picture = cache / "remotion-public" / rel
    picture.parent.mkdir(parents=True, exist_ok=True)
    report = film3d.render(film, picture, cache, samples=int(os.environ.get("BLENDER_SAMPLES", "16")),
                           strips=out_dir / "strips.jpg")
    (out_dir / "critic.json").write_text(json.dumps(report.pop("critic_log"), indent=1), encoding="utf-8")
    (out_dir / "render3d.json").write_text(json.dumps({**report, "film": film}, indent=1), encoding="utf-8")
    plan["cues"] = film3d.cues(plan["reveal"])
    plan["foley"] = audio.foley(film, report["steps"], [w for ws in plan["line_words"] for w in ws], plan["duration"],
                                cache, plan["seed"])
    return rel


def voice_plan(script: dict, template: str, topic: str, lang: str, tone: str, voice: str, cache: Path,
               out_dir: Path, gap: float | list = _GAP, tail: float = _TAIL) -> dict:
    """Everything the picture needs from the sound, before any frame is drawn: the voiced lines, the scene timeline,
    aligned words, counter windows, the reveal, and the music track placed with its drop on the reveal."""
    lines = scripts.lines(script)
    voice_dir = out_dir / "voice"
    # The owner's narrator for every template (Kokoro am_michael for English, on the CPU); orpheus_dan stays selectable
    voice = voice or DEFAULT_VOICE[lang]
    if VOICES[voice]["lang"] != lang:
        raise SystemExit(f"voice {voice} does not speak {lang}")
    said = _worker("tts", {"cache": str(cache), "voice": voice, "lines": lines, "out_dir": str(voice_dir)},
                   out_dir / "tts_job.json")
    voice = said.get("voice", voice)  # the worker's fallback when the GPU voice could not run
    audios, line_words, anchored = voice_track(script, lines, voice_dir, said.get("heard"), said["durations"])
    reveals = frozenset(i for i, s in enumerate(script.get("scenes", [])) if s.get("kind") == "reveal")
    spans = timeline([len(a) / audio.RATE for a in audios], reveals, gap, tail)
    duration = spans[-1][2]
    line_words = [audio.shifted(ws, v) for ws, (_, v, _) in zip(line_words, spans)]
    counts, reveal = beats(script, spans, line_words)
    story = template == "story3d"  # a story's music arcs: a build bed, silence at the twist, an ironic payoff bed
    mood = "story_build" if story else audio.mood(" ".join(lines), tone)
    track = audio.pick(mood, f"{template}:{topic}") if settings.clip_music else None
    track_path = audio.fetch(track, cache) if track else None
    offset, drop = (audio.offset_for(audio.drops(track_path), reveal, duration, track["seconds"])
                    if track_path and reveal is not None and not story else (0.0, None))
    ending = "setup_payoff" if script.get("style") == "setup" else "story_payoff"  # a warm finish, or an ironic one
    payoff = audio.pick(ending, topic) if story and settings.clip_music and reveal is not None else None
    payoff_path = audio.fetch(payoff, cache) if payoff else None
    return {"voice": voice, "audios": audios, "line_words": line_words, "anchored": anchored,
            "align_seconds": said.get("align_seconds"), "spans": spans, "duration": duration, "counts": counts,
            "reveal": reveal, "drop": drop, "track": track, "track_path": track_path, "seed": f"{template}:{topic}",
            "payoff_path": payoff_path,
            "music": {"mood": mood, "track": track and track["title"], "offset": offset, "drop": drop,
                      "fetched": bool(track_path), "payoff": payoff and payoff["title"],
                      "payoff_from": audio.downbeat(payoff_path) if payoff_path else None}}


def timing_props(plan: dict) -> dict:
    """The timing fields a template reads (docs/saas/motion-audio.md section 4; names as in motion-engine.md)."""
    return {"duration": plan["duration"],
            "scenes_t": [{"start": s, "voice": v, "end": e, "count": c}
                         for (s, v, e), c in zip(plan["spans"], plan["counts"])],
            "words": [{"text": w.text, "start": w.start, "end": w.end} for ws in plan["line_words"] for w in ws],
            "reveal": plan["reveal"], "drop": plan["drop"]}


def soundtrack(plan: dict, out_dir: Path) -> Path:
    """The finished sound: ``audio/mix.wav`` at -14 LUFS, the three stems beside it, and ``audio.json``."""
    import numpy as np
    duration, spans = plan["duration"], plan["spans"]
    cue_path = out_dir / "sfx.wav"
    cue_list = plan.get("cues") or audio.cues(spans, plan["counts"], plan["reveal"])
    sfx.build_track(str(cue_path), duration, cue_list, seed=plan["seed"])
    voice_line = np.zeros(int(audio.RATE * duration) + 1, dtype=np.float32)
    for sound, (_, v, _) in zip(plan["audios"], spans):
        at = int(v * audio.RATE)
        voice_line[at:at + len(sound)] += sound[:len(voice_line) - at]
    track, track_path = plan["track"], plan["track_path"]
    bed = audio.bed(track_path, plan["music"]["offset"], duration) if track_path else None
    if bed is None and settings.clip_music:  # offline: the clipper's own beds rather than silence
        fallback = music.pick(plan["seed"])
        bed = audio.bed(fallback, 0.0, duration) if fallback else None
    if bed is not None and plan.get("payoff_path"):
        reveal = plan["reveal"]
        bed = audio.arc(bed, audio.bed(plan["payoff_path"], plan["music"]["payoff_from"], duration - reveal), reveal,
                        _HOLD)
    talk = [(w.start, w.end) for ws in plan["line_words"] for w in ws]
    sound_dir = out_dir / "audio"
    sound_dir.mkdir(exist_ok=True)
    parts = audio.stems(voice_line, audio.load(cue_path), bed, talk, duration, plan.get("foley"))
    for name, part in parts.items():
        audio.write_wav(sound_dir / f"{name}.wav", part)
    premix = sound_dir / "premix.wav"
    audio.write_wav(premix, sum(parts.values()))
    level, gain = audio.loudnorm(premix)
    mixed = sound_dir / "mix.wav"
    run_ffmpeg(["-i", str(premix), "-af", f"{level},aresample=48000", "-c:a", "pcm_s16le", str(mixed)])
    premix.unlink()
    cue_path.unlink()
    sheet = {**timing_props(plan), "lufs": audio.TARGET_LUFS, "stem_gain_db": gain, "voice": plan["voice"],
             "credits": credits(plan["voice"]),
             "files": {"mix": "audio/mix.wav", **{k: f"audio/{k}.wav" for k in parts}},
             "cues": [{"t": round(c.at, 3), "kind": c.sound} for c in cue_list],
             "music": {"mood": plan["music"]["mood"],
                       **({k: track[k] for k in ("title", "artist", "file")} if track else {}),
                       "offset": plan["music"]["offset"],
                       "licence": audio.LIBRARY["license"] if track_path else "synthesised"}}
    (out_dir / "audio.json").write_text(json.dumps(sheet, ensure_ascii=False, indent=1), encoding="utf-8")
    return mixed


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
    p.add_argument("--voice", default="", choices=("", *VOICES), help="default: the language's default voice")
    p.add_argument("--out", required=True)
    a = p.parse_args(argv)
    template = _ask(a.template, "Template", scripts.TEMPLATES)
    topic = _ask(a.topic, "What is the video about?")
    lang = _ask(a.lang, "Language", tuple(DEFAULT_VOICE))
    tone = _ask(a.tone, "Tone", scripts.TONES)
    print(render(template, topic, lang, tone, Path(a.out), a.voice))


if __name__ == "__main__":
    main()
