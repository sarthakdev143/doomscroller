"""Write a landing-film config for a showcase cut: the strip window, its sentences, bounds and the two kept clips.

    python scripts/landing_film/config_from_cut.py --run-artifact showcase-mrbeast_plane/ \
        --clips clip_02_77_110,clip_03_118_147 --source-id mrbeast_plane --out scripts/landing_film/film_mrbeast.json \
        [--pre 20] [--post 40] [--face 2.0:7.0,3.0:8.0] [--look '{"sat": 0.85}']

Reads the showcase artifact (judge/sentences.json, the clips' manifests) and the approved film.json, which supplies
the choreography (frames, beats, deck_faces, render settings). Times in the output are strip seconds: 0 is the
window's start, ``window`` holds it in working-copy seconds.

* The two clips are the pipeline's own moments (manifest moment start/end + excerpt offset): the four blade cuts.
* The window opens on the sentence boundary nearest ``--pre`` seconds before the first clip, and closes on the one
  nearest ``--post`` seconds after the second, so the unchosen pieces either side carry real sentences.
* A bound sits in every gap between two sentences: the middle of the gap, except the four cuts, which are the
  clips' own edges (each checked to fall in a gap, within 0.25 s of one).
* ``layout.tiles_per_piece`` is the approved film's (6/8/3/5/9), so camera, blades and decks land as choreographed.
* A clip's ``face`` (seconds into the clip, default its middle 5 s) is the stretch the upright deck shows.
* The sentence text is cut to two words (``sentences.json`` of a private source holds no more).
* The words the page prints with the footage (``credit``, ``alts``, ``source``, ``source_url``) are not known here:
  add them to the config before a full render (encode.py refuses a config without them).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
TILES = [6, 8, 3, 5, 9]


def clip_span(manifest: dict) -> tuple[float, float]:
    lo = float(manifest.get("excerpt_offset_s") or 0.0)
    moment = manifest["moment"]
    return round(float(moment["start"]) + lo, 3), round(float(moment["end"]) + lo, 3)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--run-artifact", required=True, help="the downloaded showcase-<source> artifact folder")
    ap.add_argument("--clips", required=True, help="the two kept clips, in strip order: clip_a,clip_b")
    ap.add_argument("--source-id", required=True)
    ap.add_argument("--run", default="", help="the showcase run id, recorded in the config")
    ap.add_argument("--base", default=str(HERE / "film.json"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--pre", type=float, default=20.0)
    ap.add_argument("--post", type=float, default=40.0)
    ap.add_argument("--face", default="", help="seconds into each clip the deck shows, a0:a1,b0:b1")
    ap.add_argument("--look", default="{}")
    ap.add_argument("--render", default="{}", help="keys merged into the config's render block")
    args = ap.parse_args(argv)

    art = Path(args.run_artifact)
    sentences = json.loads((art / "judge" / "sentences.json").read_text(encoding="utf-8"))["sentences"]
    ids = [c.strip() for c in args.clips.split(",")]
    if len(ids) != 2:
        raise SystemExit("the film is choreographed for exactly two kept clips")
    spans = [clip_span(json.loads((art / "clips" / f"{c}_manifest.json").read_text(encoding="utf-8"))) for c in ids]
    (a0, a1), (b0, b1) = spans
    if not a1 < b0:
        raise SystemExit(f"the clips must not touch or overlap, with footage between them: {spans}")

    gaps = [(sentences[k][1], sentences[k + 1][0]) for k in range(len(sentences) - 1)]

    def gap_near(t: float) -> int:
        """The gap between two sentences that holds t (within 0.25 s), else stop: a cut must sit between sentences."""
        def distance(g: int) -> float:
            a, b = gaps[g]
            return 0.0 if a <= t <= b else min(abs(t - a), abs(t - b))
        k = min(range(len(gaps)), key=distance)
        if distance(k) > 0.25:
            raise SystemExit(f"clip edge {t} is not in a gap between two sentences (nearest {gaps[k]})")
        return k

    cut_gaps = {gap_near(t): t for t in (a0, a1, b0, b1)}
    if len(cut_gaps) != 4:
        raise SystemExit("two clip edges fall in the same gap")
    first = min(cut_gaps)
    last = max(cut_gaps)
    pre_gap = min(range(first), key=lambda g: abs(sum(gaps[g]) / 2 - (a0 - args.pre)), default=None)
    post_gap = min(range(last + 1, len(gaps)), key=lambda g: abs(sum(gaps[g]) / 2 - (b1 + args.post)), default=None)
    if pre_gap is None or post_gap is None:
        raise SystemExit("no sentence before the first clip or after the second: pick other clips")
    w0 = round(sum(gaps[pre_gap]) / 2, 3)
    w1 = round(sum(gaps[post_gap]) / 2, 3)

    inside = sentences[pre_gap + 1:post_gap + 1]
    bounds = []
    for g in range(pre_gap + 1, post_gap):
        at = cut_gaps.get(g, (gaps[g][0] + gaps[g][1]) / 2)
        bounds.append([round(at - w0, 3), g in cut_gaps])
    faces = [tuple(float(x) for x in f.split(":")) for f in args.face.split(",")] if args.face else []

    base = json.loads(Path(args.base).read_text(encoding="utf-8"))
    clips = []
    for k, (cid, (s, e)) in enumerate(zip(ids, spans)):
        f0, f1 = faces[k] if k < len(faces) else ((e - s) / 2 - 2.5, (e - s) / 2 + 2.5)
        clips.append({"id": cid, "start": round(s - w0, 3), "end": round(e - w0, 3),
                      "face": [round(s - w0 + max(0.0, f0), 3), round(min(e, s + f1) - w0, 3)]})
    cfg = {
        "_about": [
            f"The landing-D opening film re-made with the {args.source_id} footage: STILLS ONLY until the owner approves "
            "them. Written by scripts/landing_film/config_from_cut.py from the showcase cut"
            + (f" (run {args.run})" if args.run else "") + ".",
            "Times are strip seconds: 0 is window[0] in the working copy (scripts/showcase/edit_decision_list.json).",
            "sentences: the pipeline's own transcript split by the clipper's splitter (two words each, private source).",
            "bounds: the middle of every gap between two sentences; the four cuts are the kept clips' own edges.",
            "layout.tiles_per_piece is the approved film's, so camera, blades and decks land as choreographed.",
        ],
        "source_id": args.source_id,
        "run": args.run,
        "window": [w0, w1],
        "duration": round(w1 - w0, 3),
        "sentences": [[round(x[0] - w0, 3), round(x[1] - w0, 3), " ".join(str(x[2]).split()[:2])] for x in inside],
        "bounds": bounds,
        "clips": clips,
        "cell_seconds": base.get("cell_seconds", 4.0),
        "layout": {"tiles_per_piece": TILES},
        "film": base["film"],
        "render": {**base["render"], "mode": "stills", "draft": False, **json.loads(args.render)},
        "look": json.loads(args.look),
    }
    # Bytes, so the file has LF line ends on Windows too.
    Path(args.out).write_bytes((json.dumps(cfg, indent=1, ensure_ascii=False) + "\n").encode("utf-8"))
    print(f"window {w0}-{w1} ({cfg['duration']} s), {len(inside)} sentences, {len(bounds)} bounds, clips "
          + ", ".join(f"{c['id']} {c['start']}-{c['end']} face {c['face']}" for c in clips))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
