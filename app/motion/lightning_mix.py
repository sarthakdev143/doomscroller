"""The hand-animated lightning scene's timing, sound and captions (app/motion/blender/lightning_scene.py draws it):

    python -m app.motion.lightning_mix plan WORDS.json OUT/scene_times.json
    python -m app.motion.lightning_mix finish SCENE_DIR VOICE.wav WORDS.json OUT.mp4

WORDS.json is the narration's Whisper words, [[text, start, end], ...] in seconds from the wav's start (the Orpheus
"dan" line, scripts/colab/narration_job.py). ``plan`` turns them into the picture's beats: the bolt on "lightning",
the flames on "hair", cuts, the end. ``finish`` lays the voice, the storm ambience, a thunder crack on the strike, a
whoosh as the hat flies, the fire on the flames and a music bed whose strongest drop lands on the strike, mixed to
-14 LUFS; and burns ONE caption track in Zack D. Films' style (short phrases of 2-4 words on the words' own times,
a bold sans in white with a soft shadow, one fixed place slightly above the middle) onto SCENE_DIR/scene.mp4 scaled
to 1080x1920.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from app.winproc import background_subprocess_kwargs


LEAD = 0.35  # seconds of picture before the first word: the cast starts before the line
FPS = 24
# A heavy sans bundled with the code (SIL OFL, app/motion/fonts/OFL.txt), so every machine draws the same captions
FONT = Path(__file__).resolve().parent / "fonts" / "Montserrat-Black.ttf"
# The captions' one fixed place by default (centre of the line, a fraction of the height from the top; a picture
# made for another line passes its own to finish) and their size at 1080x1920: big and heavy, each phrase shrunk
# only as far as it needs to fit CAPTION_FIT of the width. The picture keeps the face clear of the line
# (ai_scene.PUSH keeps the AI footage's chin under 0.46; the 2D scene frames him below its own line).
CAPTION_Y, CAPTION_SIZE, CAPTION_FIT = 0.46, 128, 0.9


def caption_size(text: str, width: int = 1080) -> int:
    """The phrase's font size: CAPTION_SIZE, or less when that would run wider than CAPTION_FIT of the frame."""
    from PIL import ImageFont
    limit = CAPTION_FIT * width
    size = min(CAPTION_SIZE, int(CAPTION_SIZE * limit / ImageFont.truetype(str(FONT), CAPTION_SIZE).getlength(text)))
    while size > 12 and ImageFont.truetype(str(FONT), size).getlength(text) > limit:  # widths are not quite linear
        size -= 1
    return size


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


def phrases(words: list, most: int = 4) -> list:
    """Zack-style caption phrases: the words split at punctuation, a long run cut into even pieces of at most
    ``most`` words; -> [(text without punctuation, start, end)], each phrase on screen until the next begins (the last
    0.6 s past its final word). Times are the words' own (Whisper's)."""
    runs, run = [], []
    for w in words:
        run.append(w)
        if w[0][-1] in ",.!?;:":
            runs.append(run)
            run = []
    runs += [run] if run else []
    out = []
    for run in runs:
        pieces = -(-len(run) // most)
        size = -(-len(run) // pieces)
        out += [run[i:i + size] for i in range(0, len(run), size)]
    starts = [p[0][1] for p in out] + [out[-1][-1][2] + 0.6]
    return [(" ".join(w[0].strip(",.!?;:") for w in p), starts[k], starts[k + 1]) for k, p in enumerate(out)]


def sound(words: list, t: dict, voice: Path, out: Path, cache: Path) -> Path:
    import numpy as np

    from . import audio  # here, not at the top: the picture's renderers import plan() without the sound stack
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


def finish(scene: Path, voice: Path, words: list, out: Path, cache: Path, t: dict | None = None,
           caption_y: float = CAPTION_Y) -> Path:
    """``t``: the beats (plan's), when the picture was made to other ones (a later voice, the bolt's own moment);
    ``caption_y``: the captions' line, when the picture keeps a different line clear."""
    from . import audio
    t = t or plan(words)
    lead = t["lead"]
    mix = sound(words, t, voice, out, cache)
    norm, _ = audio.loudnorm(mix)
    with tempfile.TemporaryDirectory() as tmp:  # drawtext reads the font and words from here: no path escaping
        shutil.copy(FONT, Path(tmp) / "font.ttf")
        draws = []
        for k, (text, s, e) in enumerate(phrases(words)):
            (Path(tmp) / f"p{k}.txt").write_text(text, encoding="utf-8")
            # white, a dark outline and a soft shadow (wide faint dark halos a little lower, under the text); one
            # fixed line for the whole video; half-open windows, so one phrase a frame
            size = caption_size(text)
            common = (f"drawtext=fontfile=font.ttf:textfile=p{k}.txt:fontsize={size}:x=(w-text_w)/2:"
                      f"enable='gte(t,{s + lead:.3f})*lt(t,{e + lead:.3f})'")
            for border, alpha in ((26, 0.08), (16, 0.13)):
                draws.append(f"{common}:fontcolor=black@{alpha}:borderw={border}:bordercolor=black@{alpha}:"
                             f"y=h*{caption_y}-ascent/2+9")
            draws.append(f"{common}:fontcolor=white:borderw=9:bordercolor=0x161616:y=h*{caption_y}-ascent/2")
        vf = "scale=1080:1920:flags=lanczos," + ",".join(draws)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str((scene / "scene.mp4").resolve()), "-i", str(mix.resolve()), "-vf", vf,
                        "-af", norm, "-c:v", "libx264", "-crf", "16", "-preset", "slow", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest", str(out.resolve())],
                       check=True, cwd=tmp, stdin=subprocess.DEVNULL, **background_subprocess_kwargs(low_priority=True))
    return out


if __name__ == "__main__":
    if sys.argv[1] == "plan":
        Path(sys.argv[3]).write_text(json.dumps(plan(json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")))))
    else:
        out = Path(sys.argv[5])
        finish(Path(sys.argv[2]), Path(sys.argv[3]), json.loads(Path(sys.argv[4]).read_text(encoding="utf-8")), out,
               out.parent / "cache")
    print("ok", flush=True)
