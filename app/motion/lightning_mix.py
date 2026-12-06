"""The hand-animated lightning scene's timing, sound and captions (app/motion/blender/lightning_scene.py draws it):

    python -m app.motion.lightning_mix plan WORDS.json OUT/scene_times.json
    python -m app.motion.lightning_mix finish SCENE_DIR VOICE.wav WORDS.json OUT.mp4

WORDS.json is the narration's Whisper words, [[text, start, end], ...] in seconds from the wav's start (the Orpheus
"dan" line, scripts/colab/narration_job.py). ``plan`` turns them into the picture's beats: the bolt on "lightning",
the flames on "hair", cuts, the end. ``finish`` lays the voice, the storm ambience, a thunder crack on the strike, a
whoosh as the hat flies, the fire on the flames and a music bed whose strongest drop lands on the strike, mixed to
-14 LUFS; and burns ONE caption track (the story look, caption_ass: phrases of 2-4 words on the words' own times
that pop in, the spoken word in yellow, the key words red and larger, one fixed line slightly above the middle)
onto SCENE_DIR/scene.mp4 scaled to 1080x1920.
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
# made for another line passes its own to finish). The look is the clipper's ``story`` captions
# (app/clipper/caption_styles.STORY): big, one line, each phrase shrunk only as far as it must to fit. The picture
# keeps the face clear of the line (ai_scene.PUSH keeps the AI footage's chin under 0.46; the 2D scenes frame below
# their own line).
CAPTION_Y = 0.46


def digits(words: list) -> list:
    """The words as captions show them: each spoken number ("nineteen forty-two", "sixty-seventh") one token in
    digits (audio.spoken_digits) on the span of the words that say it, its first word's start kept (key words are
    named by start time)."""
    from .audio import spoken_digits
    out, i = [], 0
    while i < len(words):
        for j in range(min(len(words), i + 5) - 1, i - 1, -1):  # the longest run that reads as one number
            run = words[i:j + 1]
            if any(w[0][-1] in ",.!?;:" for w in run[:-1]):
                continue
            shown = spoken_digits([w[0] for w in run])
            if shown:
                out.append([shown, run[0][1], run[-1][2]])
                i = j + 1
                break
        else:
            out.append(list(words[i]))
            i += 1
    return out


def caption_ass(words: list, keys: set, caption_y: float = CAPTION_Y) -> str:
    """The story captions as an ASS document: ``words`` [[text, start, end]] in video time, ``keys`` the start times
    of the beat's key words (drawn in the key colour, a little larger)."""
    from app.clipper import caption_styles, captions
    from app.clipper.transcribe import Word
    timed = [Word(w[0], w[1], w[2]) for w in digits(words)]
    layout = captions.Layout(caption_y=round(1920 * caption_y))
    return captions.build_ass(timed, "", words[-1][2] + 1, captions.font_family(str(FONT)), str(FONT), layout=layout,
                              caption_style=caption_styles.STORY, keys=frozenset(keys))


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
    shifted = [[w[0], w[1] + lead, w[2] + lead] for w in words]
    keys = {w[1] for w in shifted if w[0].lower().strip(".,!?") in ("lightning", "fire")}
    burn(scene / "scene.mp4", mix, caption_ass(shifted, keys, caption_y), out, norm)
    return out


def burn(picture: Path, sound: Path, ass: str, out: Path, audio_filter: str = "") -> None:
    """``picture`` scaled to 1080x1920 with the ``ass`` captions burned in (libass, with the bundled font), and
    ``sound`` (levelled by ``audio_filter`` when it is not already)."""
    with tempfile.TemporaryDirectory() as tmp:  # the captions and their font read from here: no path escaping
        shutil.copy(FONT, Path(tmp) / FONT.name)
        (Path(tmp) / "captions.ass").write_text(ass, encoding="utf-8")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(picture.resolve()), "-i", str(sound.resolve()),
                        "-vf", "scale=1080:1920:flags=lanczos,subtitles=captions.ass:fontsdir=.",
                        *(["-af", audio_filter] if audio_filter else []), "-c:v", "libx264", "-crf", "16",
                        "-preset", "slow", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                        "-shortest", str(out.resolve())],
                       check=True, cwd=tmp, stdin=subprocess.DEVNULL, **background_subprocess_kwargs(low_priority=True))


if __name__ == "__main__":
    if sys.argv[1] == "plan":
        Path(sys.argv[3]).write_text(json.dumps(plan(json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")))))
    else:
        out = Path(sys.argv[5])
        finish(Path(sys.argv[2]), Path(sys.argv[3]), json.loads(Path(sys.argv[4]).read_text(encoding="utf-8")), out,
               out.parent / "cache")
    print("ok", flush=True)
