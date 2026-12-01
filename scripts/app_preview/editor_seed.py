"""The editor's clip for the app-UI screenshots: a word-timed transcript, a clean excerpt and real format files.

The mock engine's bundle is a placeholder (four caption words, the finished Short as its "excerpt"), which would show
the editor with nothing to edit and a preview carrying the Short's own burned-in captions under the page's. This
rewrites the bundle of the first committed Short ("Can you eat 10,000 calories?") as the engine writes one
(app/clipper/editor.py write_bundle): every word of the excerpt with its sentences, sentences either side of the cut,
an edit that dropped a filler word, a beat and a meme on the timeline, and the excerpt as the clean picture the Short
was framed from (its middle band, cropped out with ffmpeg when the runner has it). The words are written to the
Short's story for the screenshots; they are not a transcription of its audio.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

# (sentence, start, end) on the excerpt's clock. The clip plays the middle ones; two before and two after are context.
SCRIPT = [
    ("You have one hour.", 0.30, 1.40),
    ("Ready? Go.", 1.75, 2.55),
    ("Can you eat ten thousand calories?", 3.00, 5.20),
    ("Finish every bite and the ten thousand dollars is yours.", 5.60, 8.90),
    ("We start in the cereal aisle.", 9.30, 10.90),
    ("What are you doing?", 11.30, 12.40),
    ("I'm pacing myself, trust me.", 12.80, 14.60),
    ("That box alone is eight hundred calories.", 15.00, 17.40),
    ("Two thousand left and the clock is running out.", 17.90, 20.60),
    ("Um, okay, okay, I can do this.", 21.00, 23.00),
    ("He actually did it.", 23.50, 24.80),
    ("Ten thousand calories.", 25.20, 26.60),
    ("Ten thousand dollars.", 27.00, 28.40),
    ("Best day of my life.", 28.80, 30.60),
    ("Next stop, the port.", 31.60, 33.00),
    ("The Lamborghini ships tomorrow.", 33.40, 35.40),
]
CUT = (2, 13)  # the sentences the clip plays
DROPPED = {"Um,"}  # what the clip's own edit removed (a filler): shown as cut, and the customer can take it back
GAP, LEAD, TAIL, FPS = 0.12, 0.06, 0.10, 30
SPEED = 1.12  # settings.clip_speed: clips play a touch fast, and the preview must too


def _grid(t: float) -> float:
    return round(max(0.0, t) * FPS) / FPS


def words() -> tuple[list[dict], list[list[int]]]:
    out, sentences = [], []
    for text, start, end in SCRIPT:
        tokens = text.split()
        weights = [len(t) + 2 for t in tokens]
        span = end - start - 0.06 * (len(tokens) - 1)
        first = len(out)
        t = start
        for token, weight in zip(tokens, weights):
            length = span * weight / sum(weights)
            out.append({"text": token, "start": round(t, 3), "end": round(t + length, 3), "confidence": 0.98})
            t += length + 0.06
        sentences.append([first, len(out) - 1])
    return out, sentences


def edit_segments(ws: list[dict], kept: list[int]) -> list[list[float]]:
    """app.clipper.timeline.edit_segments, for the seed (the preview process never imports the engine)."""
    segs: list[list[float]] = []
    previous = None
    for index in kept:
        w = ws[index]
        begin = max(0.0, w["start"] - LEAD)
        adjacent = previous is not None and index == previous + 1
        if not adjacent and index > 0:
            begin = max(begin, ws[index - 1]["end"])
        if segs and adjacent and begin - segs[-1][1] <= GAP:
            segs[-1][1] = w["end"] + TAIL
        else:
            if segs and not adjacent:
                segs[-1][1] = min(segs[-1][1], ws[previous + 1]["start"])
            segs.append([begin, w["end"] + TAIL])
        previous = index
    if segs and previous is not None and previous + 1 < len(ws):
        segs[-1][1] = min(segs[-1][1], ws[previous + 1]["start"])
    return [[_grid(a), _grid(b)] for a, b in segs if _grid(b) > _grid(a)]


def _output(segments: list[list[float]], t: float) -> float:
    """timeline.output_time at the clip's speed: seconds into the clip."""
    elapsed = 0.0
    for a, b in segments:
        if t < a:
            return elapsed / SPEED
        if t <= b:
            return (elapsed + t - a) / SPEED
        elapsed += b - a
    return elapsed / SPEED


def _ffmpeg(*args: str) -> bool:
    if not shutil.which("ffmpeg"):
        return False
    try:
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], check=True, capture_output=True,
                       timeout=180)
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[seed] ffmpeg failed: {exc}")
        return False


# The Short is 540x960 in the framed layout: its 16:9 picture sits in the middle band (y 328 to 632).
_PICTURE = "crop=540:304:0:328"


def clean_excerpt(short: Path, out: Path) -> bool:
    """The picture the Short was framed from, without its captions, hook or bands: what the editor previews."""
    return _ffmpeg("-i", str(short), "-vf", f"{_PICTURE},scale=1280:720:flags=lanczos", "-c:v", "libx264",
                   "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
                   "-movflags", "+faststart", str(out))


def format_file(short: Path, out: Path, aspect: str) -> bool:
    """The clip in another frame, roughly as the renderer frames it: the picture over a dimmed, blurred copy."""
    w, h = {"1:1": (720, 720), "4:5": (720, 900), "16:9": (1280, 720)}[aspect]
    graph = (f"[0:v]{_PICTURE},split[a][b];[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
             f"boxblur=24:2,eq=brightness=-0.18[bg];[b]scale={w}:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2")
    return _ffmpeg("-i", str(short), "-filter_complex", graph, "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                   "-pix_fmt", "yuv420p", "-map", "0:a?", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
                   str(out))


def poster_of(video: Path, out: Path) -> bool:
    return _ffmpeg("-ss", "8", "-i", str(video), "-frames:v", "1", "-q:v", "4", str(out))


def rewrite_bundle(clip: dict, short: Path, poster: Path, hook: str) -> None:
    """Make the mock bundle of `clip` (the engine's clip dict) a real one for the editor screenshots."""
    manifest_path = Path(clip["manifest_path"])
    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    ws, sentences = words()
    first, last = sentences[CUT[0]][0], sentences[CUT[1]][1]
    kept = [n for n in range(first, last + 1) if ws[n]["text"] not in DROPPED]
    segments = edit_segments(ws, kept)
    cut_s = sum(b - a for a, b in segments)
    edit_words = [ws[n] for n in kept]
    captions = [{"i": i, "text": w["text"], "start_s": round(_output(segments, w["start"]), 3),
                 "end_s": round(_output(segments, w["end"]), 3)} for i, w in enumerate(edit_words)]
    stat_word = next(w for w in edit_words if w["text"] == "Ten")
    excerpt = Path(clip["source_excerpt_path"])
    if not clean_excerpt(short, excerpt):
        shutil.copyfile(short, excerpt)
    assets = manifest_path.with_name(manifest_path.name.replace("_manifest.json", "_assets"))
    assets.mkdir(exist_ok=True)
    meme = assets / "meme_0.jpg"
    shutil.copyfile(poster, meme)
    m.update({
        "duration_s": round(cut_s / SPEED + 0.45, 3),
        "excerpt_offset_s": 39,
        "moment": {"start": segments[0][0], "end": segments[-1][1], "title": clip["title"], "hook": hook,
                   "kind": "speech", "sound": ""},
        "words": ws, "sentences": sentences, "timed": True, "edit_gap_s": GAP, "caption_words": "edit",
        "signals": {"duration": 35.7}, "language": "en", "layout": "framed", "burned_in": False,
        "edit": {"segments": segments, "speed": SPEED, "words": edit_words, "beats": [], "memes": [], "cutaways": []},
        "captions": captions,
        "beats": [{"start_s": round(_output(segments, stat_word["start"]), 3), "style": "stat", "text": "10,000"}],
        "memes": [{"id": "giphy-victory", "start_s": round(_output(segments, 24.8), 3), "duration_s": 1.5,
                   "sound": True}],
        "memes_available": [{"id": "giphy-victory", "path": f"{assets.name}/{meme.name}", "title": "Victory dance",
                             "provider": "giphy", "mood": "hype", "sound": None}],
    })
    m["options"]["caption_style"] = "bold"
    manifest_path.write_text(json.dumps(m), encoding="utf-8")
    clip["duration_s"] = m["duration_s"]
    fill_formats(clip, short, poster)


def fill_formats(clip: dict, short: Path, poster: Path) -> None:
    """Real files for the clip's other frames (the mock engine writes placeholders that no browser can play)."""
    for r in clip.get("renditions") or []:
        video = Path(r["path"])
        if format_file(short, video, r["aspect"]):
            poster_of(video, Path(r["thumbnail_path"]))
        else:
            shutil.copyfile(short, video)
            shutil.copyfile(poster, r["thumbnail_path"])
        r["duration_s"] = clip.get("duration_s", r.get("duration_s"))
