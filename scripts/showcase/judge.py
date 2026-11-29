"""Evidence for judging showcase clips: black and flash frames, contact sheets and caption-sync frame grabs.

    python scripts/showcase/judge.py --run-dir run/

    python scripts/showcase/judge.py --run-dir run/ [--plan checks/plan.json] [--private]

For every ``clips/clip_*_manifest.json`` it writes into ``run/judge/``: ``<clip>_sheet.jpg`` (a frame every 2 s),
``<clip>_caps.jpg`` (eight frames taken at caption word midpoints, each labelled with the word that should be on
screen), ``<clip>_ends.jpg`` (the first and the last second, ten frames each: does it open and close cleanly),
``<clip>_beats.jpg`` (a large grab a second into each on-screen beat, labelled with the beat's text) and one
``judge.json`` with the title, hook, what the clip says, its source segments (working-copy seconds), cutaways,
beats, black stretches, big brightness jumps, and three checks against the pipeline's own transcript: whether the
clip starts and ends on a whole sentence, whether every number a beat shows was spoken, and which working-copy
joins (``--plan``) it spans, counting the held ending (the render runs the last shot on past the last word). It also
looks for a hard cut in the rendered clip after its last caption (``ending_cut``): an ending that shows the next
shot, which is how a clip closed on a frozen frame of the scene after a removed span. ``sentences.json`` lists the transcript's sentences (the clipper's own splitter) for
laying out the landing film; with ``--private`` each carries only its first two words, never the transcript.
One clip's failure (or one grab's) is recorded in its entry and never costs the others: judge.json is rewritten
after every clip. The verdict (keep or reject) is a person's: this only gathers the evidence.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import envload  # noqa: E402,F401  (sets DOOMSCROLLER_ENV_FILE before app.* is imported)
from _common import ffmpeg, font_arg, frame_luma, stamp, write_json  # noqa: E402

FLASH_JUMP = 45.0  # mean-luma change between consecutive frames that reads as a flash
SNAP = 0.06        # seconds: a clip edge this close to a sentence edge sits on it
PREVIEW_WORDS = 2  # a private source's outline keeps only this many words of each sentence (the film needs times)


def _label(text: str, n: int = 48) -> str:
    """Text that is safe inline in drawtext (no quotes, colons, commas, percent signs or backslashes)."""
    return re.sub(r"[^A-Za-z0-9 $.+-]", "", str(text))[:n].strip() or "-"


def load_sentences(run: Path) -> list:
    """The pipeline's transcript as the clipper's own sentences, or [] without a transcript or the app."""
    path = run / "transcript.json"
    if not path.is_file():
        return []
    try:
        from app.clipper.moments import build_sentences
        from app.clipper.transcribe import Word
    except Exception as exc:
        print(f"::warning::sentence checks skipped ({type(exc).__name__})")
        return []
    doc = json.loads(path.read_text(encoding="utf-8"))
    words = [Word(str(w["text"]), float(w["start"]), float(w["end"])) for w in doc.get("words") or []]
    return build_sentences(words) if words else []


def _number_spoken(text: str, said: str):
    try:
        from app.clipper.edit import number_is_spoken
    except Exception:
        return None
    return bool(number_is_spoken(text, said))


def _word_text(w: object) -> str:
    if isinstance(w, dict):
        return str(w.get("text") or w.get("w") or w.get("word") or "")
    return str(w)


def judge_clip(manifest_path: Path, out: Path, sentences: list = (), joins: list = ()) -> dict:
    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    clips = manifest_path.parent
    clip = clips / m["clip"]
    stem = clip.stem
    lo = float(m.get("excerpt_offset_s") or 0.0)
    edit = m.get("edit") or {}
    words = edit.get("words") or m.get("words") or []
    entry: dict = {
        "clip": m["clip"], "duration_s": m.get("duration_s"), "title": m.get("title"),
        "hook": (m.get("moment") or {}).get("hook"), "kind": (m.get("moment") or {}).get("kind"),
        "score": m.get("score"), "hashtags": m.get("hashtags"),
        "says": " ".join(_word_text(w) for w in words).strip(),
        "source_segments_work_s": [[round(a + lo, 2), round(b + lo, 2)] for a, b in edit.get("segments") or []],
        "cutaways": [{"at": c.get("start_s"), "seconds": c.get("duration_s"), "query": c.get("query"),
                      "stock_id": c.get("stock_id")} for c in m.get("cutaways") or []],
        "beats": [{"at": b.get("start_s"), "style": b.get("style"), "text": b.get("text")} for b in m.get("beats") or []],
        "captions": len(m.get("captions") or []),
    }
    err = ffmpeg(["-i", str(clip), "-vf", "blackdetect=d=0.12:pix_th=0.06", "-an", "-f", "null", "-"])
    entry["black"] = [[float(a), float(b)] for a, b in re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", err)]
    lumas = frame_luma(clip, 0.0, float(m.get("duration_s") or 0) + 1.0)
    fps = 30.0
    entry["luma_range"] = [round(min(lumas)), round(max(lumas))] if lumas else None
    entry["flash_jumps"] = [{"at": round(i / fps, 2), "from": round(lumas[i - 1]), "to": round(lumas[i])}
                            for i in range(1, len(lumas)) if abs(lumas[i] - lumas[i - 1]) > FLASH_JUMP][:20]
    rows = max(1, int((float(m.get("duration_s") or 2) / 2 + 7) // 8))
    ffmpeg(["-y", "-i", str(clip), "-vf", f"fps=0.5,scale=216:-2,{stamp(12)},tile=8x{rows}", "-frames:v", "1",
            str(out / f"{stem}_sheet.jpg")])
    caps = m.get("captions") or []
    picks = [caps[int(k * (len(caps) - 1) / 7)] for k in range(8)] if len(caps) >= 8 else list(caps)
    font = font_arg()
    grabbed = []
    for k, c in enumerate(picks):
        t = (float(c["start_s"]) + float(c["end_s"])) / 2
        word = re.sub(r"[^A-Za-z0-9 ]", "", str(c.get("text", ""))) or "-"
        target = out / f"{stem}_cap{k}.png"
        text = f"expect {word} at {t:.2f}s"  # no quotes or colons, so it is safe inline
        ffmpeg(["-y", "-ss", f"{t:.3f}", "-i", str(clip), "-frames:v", "1", "-vf",
                f"scale=360:-2,drawtext=text='{text}':x=4:y=4:fontcolor=yellow:fontsize=16:box=1:boxcolor=black@0.6"
                + (f":{font}" if font else ""), str(target)])
        grabbed.append({"word": c.get("text"), "at": round(t, 3)})
    if picks:
        inputs: list[str] = []
        for k in range(len(picks)):
            inputs += ["-i", str(out / f"{stem}_cap{k}.png")]
        ffmpeg(["-y", *inputs, "-filter_complex", f"hstack=inputs={len(picks)}", str(out / f"{stem}_caps.jpg")]
               if len(picks) > 1 else ["-y", *inputs, str(out / f"{stem}_caps.jpg")])
        for k in range(len(picks)):
            (out / f"{stem}_cap{k}.png").unlink(missing_ok=True)
    entry["caption_grabs"] = grabbed

    dur = float(m.get("duration_s") or 0)
    for name, step in (("ending", lambda: _ending_cut(entry, clip, m, dur)),
                       ("ends", lambda: _ends(clip, out, stem, dur)),
                       ("beats", lambda: _beats(clip, out, stem, dur, m.get("beats") or [], font)),
                       ("sentences", lambda: _sentence_checks(entry, m, words, lo, sentences, joins))):
        try:
            step()
        except Exception as exc:  # the rest of the evidence still counts
            entry.setdefault("errors", []).append(f"{name}: {type(exc).__name__}: {str(exc)[-300:]}")
    return entry


def _ending_cut(entry: dict, clip: Path, m: dict, dur: float) -> None:
    """A hard cut in the rendered clip between its last caption and its end (None when there is none)."""
    caps = m.get("captions") or []
    last = max((float(c.get("end_s") or 0) for c in caps), default=None)
    if last is None:
        return
    from app.clipper import render
    entry["ending_cut"] = render._cut_after(str(clip), last, dur)


def _ends(clip: Path, out: Path, stem: str, dur: float) -> None:
    """The first and the last second: a clip that opens or closes on a stray frame shows it here."""
    ffmpeg(["-y", "-ss", "0", "-t", "1.0", "-i", str(clip), "-vf", "fps=10,scale=216:-2,tile=10x1", "-frames:v", "1",
            str(out / f"{stem}_first.png")])
    ffmpeg(["-y", "-ss", f"{max(0.0, dur - 1.0):.3f}", "-i", str(clip), "-vf", "fps=10,scale=216:-2,tile=10x1",
            "-frames:v", "1", str(out / f"{stem}_last.png")])
    ffmpeg(["-y", "-i", str(out / f"{stem}_first.png"), "-i", str(out / f"{stem}_last.png"), "-filter_complex",
            "vstack=inputs=2", str(out / f"{stem}_ends.jpg")])
    for tail in ("first", "last"):
        (out / f"{stem}_{tail}.png").unlink(missing_ok=True)


def _beats(clip: Path, out: Path, stem: str, dur: float, beats: list, font: str) -> None:
    """Every on-screen beat, a second in (a stat counts up from zero, so its number lands late), with its text."""
    shot = min(len(beats), 8)
    for k, b in enumerate(beats[:shot]):
        t = min(max(0.0, dur - 0.05), float(b.get("start_s") or 0) + 1.0)
        text = _label(f"{b.get('style')} {b.get('text')} at {t:.2f}s")
        ffmpeg(["-y", "-ss", f"{t:.3f}", "-i", str(clip), "-frames:v", "1", "-vf",
                f"scale=480:-2,drawtext=text='{text}':x=4:y=4:fontcolor=yellow:fontsize=18:box=1:boxcolor=black@0.6"
                + (f":{font}" if font else ""), str(out / f"{stem}_beat{k}.png")])
    if shot:
        inputs: list[str] = []
        for k in range(shot):
            inputs += ["-i", str(out / f"{stem}_beat{k}.png")]
        ffmpeg(["-y", *inputs, "-filter_complex", f"hstack=inputs={shot}", str(out / f"{stem}_beats.jpg")]
               if shot > 1 else ["-y", *inputs, str(out / f"{stem}_beats.jpg")])
        for k in range(shot):
            (out / f"{stem}_beat{k}.png").unlink(missing_ok=True)


def _sentence_checks(entry: dict, m: dict, words: list, lo: float, sentences: list, joins: list) -> None:
    """Spoken numbers, and whole sentences judged on the pipeline's own transcript (working-copy seconds)."""
    said = entry["says"]
    entry["numbers_spoken"] = [{"style": b.get("style"), "text": b.get("text"),
                                "spoken": _number_spoken(str(b.get("text") or ""), said)}
                               for b in m.get("beats") or [] if re.search(r"[0-9]", str(b.get("text") or ""))]
    if words:
        first = float(words[0]["start"]) + lo
        last = float(words[-1]["end"]) + lo
        entry["span_work_s"] = [round(first, 3), round(last, 3)]
        if sentences:
            starts = [x for x in sentences if abs(x.start - first) <= SNAP]
            ends = [x for x in sentences if abs(x.end - last) <= SNAP]
            entry["starts_on_sentence"] = bool(starts)
            entry["ends_on_sentence"] = bool(ends) and not ends[0].forced
            entry["first_sentence"] = starts[0].index if starts else None
            entry["last_sentence"] = ends[0].index if ends else None
        entry["last_word"] = _word_text(words[-1])
        segments = (m.get("edit") or {}).get("segments") or []
        shown = (float(segments[-1][1]) + lo) if segments else last
        try:
            from app.clipper import render
            hold = float(render._END_HOLD)
        except Exception:
            hold = 0.45
        # The render runs the last shot on past the last kept word (at most `hold`, less if it stops at a cut).
        entry["joins_spanned"] = [j for j in joins if first < j <= max(last, shown) + hold]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--plan", default="", help="rebuild_working_copy.py's plan.json, for the joins a clip spans")
    ap.add_argument("--private", action="store_true", help="the outline keeps only each sentence's first words")
    args = ap.parse_args(argv)
    run = Path(args.run_dir)
    out = run / "judge"
    out.mkdir(parents=True, exist_ok=True)
    joins = []
    if args.plan and Path(args.plan).is_file():
        joins = json.loads(Path(args.plan).read_text(encoding="utf-8")).get("joins") or []
    sentences = load_sentences(run)
    if sentences:
        def shown(text: str) -> str:
            parts = text.split()
            if not args.private or len(parts) <= PREVIEW_WORDS:
                return text
            return " ".join(parts[:PREVIEW_WORDS]) + " ..."

        write_json(out / "sentences.json", {
            "about": "the pipeline's transcript split by app.clipper.moments.build_sentences; working-copy seconds"
                     + ("; first words only (private source)" if args.private else ""),
            "joins": joins,
            "sentences": [[round(x.start, 3), round(x.end, 3), shown(x.text), bool(x.forced)] for x in sentences]})
    manifests = sorted((run / "clips").glob("clip_*_manifest.json"))
    if not manifests:
        print("::warning::no clip manifests to judge")
        return 0
    report = []
    for manifest in manifests:
        try:
            entry = judge_clip(manifest, out, sentences, joins)
        except Exception as exc:  # one clip's evidence failing never costs the others'
            entry = {"clip": manifest.name.replace("_manifest.json", ".mp4"),
                     "errors": [f"judge: {type(exc).__name__}: {str(exc)[-300:]}"]}
            print(f"::warning::judging {manifest.name} failed: {type(exc).__name__}")
        report.append(entry)
        write_json(out / "judge.json", report)
        print(f"[judge] {entry['clip']} {entry.get('duration_s')}s | {entry.get('title')} | hook: {entry.get('hook')}")
        print(f"[judge]   says: {(entry.get('says') or '')[:300]}")
        print(f"[judge]   black: {entry.get('black')} | flashes: {(entry.get('flash_jumps') or [])[:5]} | cutaways: "
              f"{[c['query'] for c in entry.get('cutaways') or []]}")
        print(f"[judge]   sentences: starts {entry.get('starts_on_sentence')} ends {entry.get('ends_on_sentence')} "
              f"(last word {entry.get('last_word')!r}) | joins spanned {entry.get('joins_spanned')} | numbers "
              f"{[(n['text'], n['spoken']) for n in entry.get('numbers_spoken') or []]} | errors {entry.get('errors')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
