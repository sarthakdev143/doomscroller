"""Sample clips in every format (9:16, 1:1, 4:5, 16:9), framed and filled, from public NASA footage.

For looking at real framing, text bands and overlays on each canvas. No AI, no transcription keys and no customer
data: the moments are picked by measured motion and sound, so titles are plain and there are no word captions. Run
by .github/workflows/formats-samples.yml; the source itself is never uploaded, only the finished clips, their
posters and summary.json (each clip's score, reason and files).

    python scripts/samples/formats_demo.py --out samples
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path

os.environ.setdefault("DOOMSCROLLER_ENV_FILE", "")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# Public domain NASA footage, the same file and checksum as scripts/showcase/edit_decision_list.json.
SOURCE_URL = "https://images-assets.nasa.gov/video/301_BlackHoles/301_BlackHoles~orig.mp4"
SOURCE_SHA256 = "e005569fd6b2c15f24585348541f5b15175fa118e543c18bc3cada8afa198b06"
ASPECTS = ("9:16", "1:1", "4:5", "16:9")


def fetch(target: Path) -> None:
    digest = hashlib.sha256()
    with urllib.request.urlopen(SOURCE_URL, timeout=120) as reply, target.open("wb") as out:
        while chunk := reply.read(1 << 20):
            digest.update(chunk)
            out.write(chunk)
    if digest.hexdigest() != SOURCE_SHA256:
        raise SystemExit(f"checksum mismatch for {SOURCE_URL}")


def text_layout_samples(source: Path, out: Path) -> list[str]:
    """The same footage with word captions, a hook and a number graphic laid out on every canvas and layout, so the
    text bands can be judged by eye. The words are a fixed sample line, timed evenly: no transcription is run."""
    from app.clipper import timeline
    from app.clipper.edit import STAT, Beat, EditPlan
    from app.clipper.media import probe, run_ffmpeg
    from app.clipper.moments import Moment
    from app.clipper.render import render_moment
    from app.clipper.signals import analyse
    from app.clipper.transcribe import Word
    from app.config import settings

    out.mkdir(parents=True, exist_ok=True)
    info = probe(str(source))
    signals = analyse(str(source), info)
    line = "This is where the captions sit on every format, and the hook above them. "
    words = [Word(w, 20.0 + i * 0.42, 20.0 + i * 0.42 + 0.36, 0.99) for i, w in enumerate((line * 3).split())]
    made = []
    before = (settings.clip_aspect, settings.clip_layout)
    try:
        for layout in ("framed", "fill"):
            for aspect in ASPECTS:
                settings.clip_aspect, settings.clip_layout = aspect, layout
                edit = EditPlan(words=words, segments=timeline.edit_segments(words, list(range(len(words))), 0.12),
                                speed=1.0, beats=[Beat(words[12].start, "40%", STAT, "FASTER")])
                target = out / f"text_{layout}_{aspect.replace(':', 'x')}.mp4"
                render_moment(str(source), info, signals, Moment(20.0, words[-1].end + 0.3, kind="speech",
                                                                 hook="Every format, one edit"),
                              words, str(target), edit=edit, watermark="sample")
                made.append(target.relative_to(out.parent).as_posix())
                # Two stills each: the hook over the opening, then captions with the number graphic.
                for label, at in (("hook", 1.0), ("captions", words[13].start - 20.0 + 0.3)):
                    still = target.with_name(f"{target.stem}_{label}.jpg")
                    run_ffmpeg(["-ss", f"{at:.2f}", "-i", str(target), "-frames:v", "1", "-q:v", "3", str(still)])
                    made.append(still.relative_to(out.parent).as_posix())
    finally:
        settings.clip_aspect, settings.clip_layout = before
    return made


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="samples")
    parser.add_argument("--clips", type=int, default=2)
    args = parser.parse_args()
    from app.clipper import standalone

    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    source = out / "_source" / "black_holes.mp4"
    source.parent.mkdir(exist_ok=True)
    fetch(source)
    summary = {"source": SOURCE_URL, "runs": []}
    for layout in ("framed", "fill"):
        result = standalone.clip_to_directory(str(source), out / layout, count=args.clips, layout=layout,
                                              aspects=ASPECTS, broll=False, memes=False, music=False,
                                              cache_dir=out / "_source" / f"cache_{layout}")
        summary["runs"].append({
            "layout": layout, "warnings": result["warnings"],
            "clips": [{"title": c["title"], "score": c["score"], "score_reason": c["score_reason"],
                       "score_parts": c["score_parts"], "start_s": c["start_s"], "end_s": c["end_s"],
                       "files": {c["aspect"]: Path(c["path"]).relative_to(out).as_posix(),
                                 **{r["aspect"]: Path(r["path"]).relative_to(out).as_posix()
                                    for r in c["renditions"]}}}
                      for c in result["clips"]],
        })
    summary["text_layout"] = text_layout_samples(source, out / "text")
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
