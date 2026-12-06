"""The hand-animated lightning scene's timing, sound and captions (app/motion/blender/lightning_scene.py draws it):

    python -m app.motion.lightning_mix plan WORDS.json OUT/scene_times.json
    python -m app.motion.lightning_mix finish SCENE_DIR VOICE.wav WORDS.json OUT.mp4

WORDS.json is the narration's Whisper words, [[text, start, end], ...] in seconds from the wav's start (the Orpheus
"dan" line, scripts/colab/narration_job.py). ``plan`` turns them into the picture's beats: the bolt on "lightning",
the flames on "hair", cuts, the end. ``finish`` lays the voice, the storm ambience, a thunder crack on the strike, a
whoosh as the hat flies, the fire on the flames and a music bed whose strongest drop lands on the strike, mixed to
-14 LUFS; and burns ONE caption track (a word at a time, bold, white with a dark outline, a little above the middle,
moved below the head whenever the head is there) onto SCENE_DIR/scene.mp4 scaled to 1080x1920.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import audio

LEAD = 0.35  # seconds of picture before the first word: the cast starts before the line
FPS = 24
FONTS = [Path("C:/Windows/Fonts/ariblk.ttf"), Path(__file__).resolve().parents[1] / "clipper/fonts/NotoSansDevanagari-Bold.ttf"]


def _at(words: list, name: str) -> list:
    return next(w for w in words if w[0].lower().strip(".,!?") == name)


def plan(words: list, lead: float = LEAD, tail: float = 2.2) -> dict:
    """The picture's beats (seconds on the scene's clock) from the line's words, the voice starting ``lead`` seconds
    in and the picture running ``tail`` seconds past the last word (the comic reaction)."""
    shift = [[w[0], w[1] + lead, w[2] + lead] for w in words]
    t = {"lead": lead, "lightning": _at(shift, "lightning")[1], "hit": _at(shift, "hit")[1],
         "hair": _at(shift, "hair")[1], "fire_end": _at(shift, "fire")[2]}
    t["strike"] = t["lightning"]  # when the bolt lands on screen: the thunder and the music's hit
    t["cut1"] = round(_at(shift, "hit")[2] + 0.35, 3)  # wide holds the strike and the hat's flight, then closer
    t["cut2"] = round(t["hair"] - 0.12, 3)  # the punch-in lands just before the flames catch
    t["end"] = round(t["fire_end"] + tail, 3)
    return t


def caption_y(heads: list, default: float = 0.42, half: float = 0.04) -> float:
    """Where a caption's middle goes (fraction of the height from the top) over frames whose head spans ``heads``
    ([bottom, top] in camera coordinates, 0 at the bottom): ``default`` unless that covers the head, then just below
    the head (or above it when below would go past 82% of the height)."""
    if not heads:
        return default
    top = 1 - max(h[1] for h in heads) - 0.02
    bottom = 1 - min(h[0] for h in heads) + 0.02
    if default + half < top or default - half > bottom:
        return default
    if bottom + half <= 0.82:
        return round(bottom + half, 3)
    return round(max(top - half, 0.12), 3)


def sound(words: list, t: dict, voice: Path, out: Path, cache: Path) -> Path:
    import numpy as np
    duration = t["end"]
    rng = np.random.default_rng(7)
    said = audio.load(voice)
    vo = np.zeros(int(audio.RATE * duration) + 1, dtype=np.float32)
    at = int(t["lead"] * audio.RATE)
    vo[at:at + len(said)] = said[:len(vo) - at]
    film = {"fps": FPS, "beats": [{"place": "park", "start": 0, "end": round(duration * FPS), "actors": []}]}
    fx = audio.foley(film, [], [], duration, cache, "lightning-scene")
    for key, when, peak, length in (("3113", t["strike"] - 0.02, 0.5, 3.0), (audio.FOLEY["whoosh"][0], t["strike"] + 0.05, 0.18, 1.0),
                                    ("2857", t["hair"], 0.16, duration - t["hair"])):
        clip = audio._foley_sound(key, cache)
        if clip is None:
            raise RuntimeError(f"the sound {key} could not be fetched")
        clip = clip[:int(audio.RATE * length)]
        clip = clip * np.linspace(1, 0, len(clip))[:, None] ** 0.5
        audio._lay(fx, audio._reverb(clip, 0.0, rng), when, peak)
    track = audio.pick("story_payoff", "lightning-scene")
    path = audio.fetch(track, cache)
    if path is None:
        raise RuntimeError(f"the music {track['file']} could not be fetched")
    offset, _ = audio.offset_for(audio.drops(path), t["strike"], duration, track["seconds"])
    music = audio.bed(path, offset, duration)
    talk = [(w[1] + t["lead"], w[2] + t["lead"]) for w in words]
    stems = audio.stems(vo, np.zeros(1, dtype=np.float32), music, talk, duration, foley=fx)
    wav = out.with_suffix(".mix.wav")
    audio.write_wav(wav, sum(stems.values()))
    return wav


def finish(scene: Path, voice: Path, words: list, out: Path, cache: Path, t: dict | None = None) -> Path:
    """``t``: the beats (plan's), when the picture was made to other ones (a later voice, the bolt's own moment)."""
    t = t or plan(words)
    lead = t["lead"]
    heads = json.loads((scene / "scene.json").read_text())["head"]
    font = next(f for f in FONTS if f.is_file())
    mix = sound(words, t, voice, out, cache)
    norm, _ = audio.loudnorm(mix)
    with tempfile.TemporaryDirectory() as tmp:  # drawtext reads the font and words from here: no path escaping
        shutil.copy(font, Path(tmp) / "font.ttf")
        draws = []
        for k, (text, s, e) in enumerate(words):
            s, e = s + lead, (words[k + 1][1] + lead if k + 1 < len(words) else e + lead + 0.6)
            frames = [heads[str(f)] for f in range(int(s * FPS), int(e * FPS) + 1) if str(f) in heads]
            y = caption_y(frames)
            (Path(tmp) / f"w{k}.txt").write_text(text.upper().strip(",."), encoding="utf-8")
            draws.append(f"drawtext=fontfile=font.ttf:textfile=w{k}.txt:fontsize=132:fontcolor=white:borderw=11:"
                         f"bordercolor=black@0.9:x=(w-text_w)/2:y=h*{y}-text_h/2:enable='gte(t,{s:.3f})*lt(t,{e:.3f})'")  # half-open: one word a frame
        vf = "scale=1080:1920:flags=lanczos," + ",".join(draws)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(scene / "scene.mp4"), "-i", str(mix.resolve()), "-vf", vf,
                        "-af", norm, "-c:v", "libx264", "-crf", "16", "-preset", "slow", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest", str(out.resolve())],
                       check=True, cwd=tmp, stdin=subprocess.DEVNULL)
    return out


if __name__ == "__main__":
    if sys.argv[1] == "plan":
        Path(sys.argv[3]).write_text(json.dumps(plan(json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")))))
    else:
        out = Path(sys.argv[5])
        finish(Path(sys.argv[2]), Path(sys.argv[3]), json.loads(Path(sys.argv[4]).read_text(encoding="utf-8")), out,
               out.parent / "cache")
    print("ok", flush=True)
