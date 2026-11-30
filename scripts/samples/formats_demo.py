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
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
