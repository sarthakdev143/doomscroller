"""Second opinions on a showcase cut's captions, and re-renders through the product's own editor.

    python scripts/showcase/refine.py evidence --plan scripts/showcase/refine.json --src source.mp4 \
        --artifacts dl/ --out out/
    python scripts/showcase/refine.py rerender --plan scripts/showcase/refine.json --src source.mp4 \
        --artifacts dl/ --work work/ --out out/

Runs inside .github/workflows/showcase.yml (job "refine"), on the decrypted private source, which never leaves the
runner. ``--artifacts`` holds each clip's showcase artifact as `gh run download` leaves it (<run>/<artifact>/...).

evidence  For every clip in the plan, the audio the clip actually says (its edit segments, mapped from the working copy
          the clip was cut from back to the original's time) goes to two transcribers that did not make the
          captions: Deepgram (the owner's own transcript engine, on just this excerpt) and Whisper large-v3 (a
          different model from the turbo model that wrote them, no prompt, temperature 0). Writes
          out/evidence/<name>.json: the caption words and both transcripts, aligned word by word. Deciding which word
          to change is a person's: a word changes only where two independent sources agree against the caption.
rerender  For every clip with caption ``edits`` in the plan: rebuild its source excerpt (exactly the stretch of the
          working copy its manifest names, made again from the original), put back its ending sting (the CC0 pack is
          synthesised, so it is the same sound), and render it again with app.clipper.editor.rerender_clip: the
          product's own edit path, with the corrected words and the fixed held ending. Writes out/clips/ (the new
          clip, its poster and its manifest) for judge.py. The excerpt stays in --work, which nothing uploads.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import envload  # noqa: E402,F401  (sets DOOMSCROLLER_ENV_FILE before app.* is imported)
from _common import ffmpeg, write_json  # noqa: E402

EDL = Path(__file__).resolve().parent / "edit_decision_list.json"
PLAN = Path(__file__).resolve().parent / "refine.json"
EXCERPT_PAD_SEC = 2.0


def offsets(segments: list) -> tuple[list[float], list[float]]:
    """Working-copy joins, and each segment's offset (orig = work + offset)."""
    work, joins, offs = 0.0, [], []
    for a, b in segments:
        offs.append(a - work)
        work += b - a
        joins.append(work)
    return joins[:-1], offs


def pieces(lo: float, hi: float, segments: list) -> list[tuple[float, float]]:
    """The original's stretches that make up working-copy [lo, hi], in order."""
    out, work = [], 0.0
    for a, b in segments:
        w0, w1 = work, work + (b - a)
        s, e = max(lo, w0), min(hi, w1)
        if e - s > 1e-3:
            out.append((a + (s - w0), a + (e - w0)))
        work = w1
    return out


def manifest_of(artifacts: Path, clip: dict) -> tuple[Path, dict]:
    path = artifacts / str(clip["run"]) / clip["artifact"] / "clips" / f"{clip['clip']}_manifest.json"
    return path, json.loads(path.read_text(encoding="utf-8"))


def norm(word: str) -> str:
    return re.sub(r"[^a-z0-9$']", "", word.lower().replace("’", "'"))


def cut_audio(src: Path, spans: list, out: Path, audio_stream: int) -> None:
    """The original's audio over these spans, joined, as a small mono MP3 for a transcriber."""
    parts, labels = [], []
    for k, (a, b) in enumerate(spans):
        parts.append(f"[0:a:{audio_stream}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[a{k}]")
        labels.append(f"[a{k}]")
    graph = ";".join(parts) + ";" + "".join(labels) + f"concat=n={len(labels)}:v=0:a=1[out]"
    ffmpeg(["-y", "-i", str(src), "-filter_complex", graph, "-map", "[out]", "-ac", "1", "-ar", "16000",
            "-b:a", "64k", str(out)])


def deepgram_text(path: Path) -> str:
    from app.clipper import transcribe
    payload = transcribe._request(str(path))
    return " ".join(w.text for w in transcribe.parse_response(payload, 0.0).words)


def whisper_v3_text(path: Path) -> str:
    from app.clipper import whisper_stt
    from app.config import settings
    model = settings.clip_stt_model
    settings.clip_stt_model = "whisper-large-v3"
    try:
        body = whisper_stt._request(str(path))
    finally:
        settings.clip_stt_model = model
    words = body.get("words") or []
    return " ".join(str(w.get("word", "")).strip() for w in words) if words else str(body.get("text") or "").strip()


def align(caption: list[str], other: list[str]) -> list[dict]:
    """Where another transcript disagrees with the caption words: caption index range, both texts."""
    sm = difflib.SequenceMatcher(a=[norm(w) for w in caption], b=[norm(w) for w in other], autojunk=False)
    return [{"op": tag, "caption_i": [i1, i2], "caption": " ".join(caption[i1:i2]), "other": " ".join(other[j1:j2])}
            for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal"]


def evidence(args, plan: dict, doc: dict) -> int:
    out = Path(args.out) / "evidence"
    out.mkdir(parents=True, exist_ok=True)
    audio = int(doc.get("audio_stream", 0))
    failed = 0
    for clip in plan["clips"]:
        _, m = manifest_of(Path(args.artifacts), clip)
        lo = float(m["excerpt_offset_s"])
        segments = clip["working_copy"]
        # A segment can straddle a working-copy join (by a frame or two): split it there, or the excerpt would
        # carry the original's removed span.
        spans = [p for a, b in m["edit"]["segments"] for p in pieces(a + lo, b + lo, segments)]
        caption = [c["text"] for c in m.get("captions") or []]
        report: dict = {"name": clip["name"], "clip": clip["clip"], "run": clip["run"],
                        "spans_orig": [[round(a, 3), round(b, 3)] for a, b in spans], "caption": " ".join(caption)}
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "said.mp3"
            cut_audio(Path(args.src), spans, sample, audio)
            for name, fn in (("deepgram", deepgram_text), ("whisper_large_v3", whisper_v3_text)):
                try:
                    text = fn(sample)
                    report[name] = text
                    report[f"{name}_vs_caption"] = align(caption, text.split())
                except Exception as exc:  # one engine failing still leaves the other's opinion
                    report[name] = None
                    report[f"{name}_error"] = type(exc).__name__
                    failed += 1
        write_json(out / f"{clip['name']}.json", report)
        print(f"[evidence] {clip['name']}: deepgram {len(report.get('deepgram_vs_caption') or [])} differences, "
              f"whisper-large-v3 {len(report.get('whisper_large_v3_vs_caption') or [])}", flush=True)
    return 1 if failed == 2 * len(plan["clips"]) else 0


def excerpt(src: Path, segments: list, lo: float, hi: float, out: Path, audio_stream: int, fade_ms: float) -> None:
    """The working copy's [lo, hi], made from the original exactly as the working copy joins it, then encoded as
    editor.write_bundle encodes an excerpt."""
    spans = pieces(lo, hi, segments)
    fade = fade_ms / 1000
    parts, labels = [], []
    for k, (a, b) in enumerate(spans):
        parts.append(f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{k}]")
        fades = ""
        if fade and k > 0:
            fades += f",afade=t=in:st=0:d={fade}"
        if fade and k < len(spans) - 1:
            fades += f",afade=t=out:st={max(0.0, b - a - fade):.3f}:d={fade}"
        parts.append(f"[0:a:{audio_stream}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS{fades}[a{k}]")
        labels.append(f"[v{k}][a{k}]")
    graph = ";".join(parts) + ";" + "".join(labels) + f"concat=n={len(labels)}:v=1:a=1[v][a]"
    ffmpeg(["-y", "-i", str(src), "-filter_complex", graph, "-map", "[v]", "-map", "[a]", "-c:v", "libx264",
            "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart", str(out)])


def rerender(args, plan: dict, doc: dict) -> int:
    from app.clipper import editor, sfx as sfx_mod, standalone
    work, out = Path(args.work), Path(args.out) / "clips"
    out.mkdir(parents=True, exist_ok=True)
    made = 0
    for clip in plan["clips"]:
        if not clip.get("rerender"):
            continue
        manifest_path, m = manifest_of(Path(args.artifacts), clip)
        folder = work / clip["name"]
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir(parents=True)
        local = folder / manifest_path.name
        shutil.copy(manifest_path, local)
        lo = float(m["excerpt_offset_s"])
        cut = m["edit"]["segments"] if m.get("edit") else [[m["moment"]["start"], m["moment"]["end"]]]
        first = min([float(m["moment"]["start"])] + [float(a) for a, _ in cut]) + lo
        last = max([float(m["moment"]["end"])] + [float(b) for _, b in cut]) + lo
        total = sum(b - a for a, b in clip["working_copy"])
        hi = min(total, last + EXCERPT_PAD_SEC)
        assert int(first - EXCERPT_PAD_SEC) <= lo + 1e-6, "the manifest's excerpt starts where write_bundle put it"
        excerpt(Path(args.src), clip["working_copy"], lo, hi, folder / m["excerpt"], int(doc.get("audio_stream", 0)),
                float(doc.get("join_fade_ms") or 0))
        if m.get("ending_sting"):
            cache = folder / "cache"
            with standalone._overrides({"clip_sfx_pack_dir": str(standalone.resolve_sfx_pack(None, cache))}):
                stings = sfx_mod.trending(language=m.get("language") or "en")
            sound = (m.get("moment") or {}).get("sound") or ""
            if sound not in stings:
                raise SystemExit(f"{clip['name']}: the ending sting {sound!r} is not in the CC0 pack")
            target = folder / m["ending_sting"]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(stings[sound], target)
        spec = {"captions": {"edits": [{"i": int(e["i"]), "text": str(e["text"])} for e in clip.get("edits") or []]}}
        result = editor.rerender_clip(local, spec, out / m["clip"], cache_dir=folder / "cache")
        shutil.copy(local, out / local.name)
        thumb = result.get("thumbnail_path")
        poster = out / f"{Path(m['clip']).stem}.jpg"
        if thumb and Path(thumb).is_file() and Path(thumb).resolve() != poster.resolve():
            shutil.copy(thumb, poster)  # the editor writes it beside the clip, which is usually already here
        write_json(out / f"{Path(m['clip']).stem}_refine.json",
                   {"name": clip["name"], "run": clip["run"], "edits": spec["captions"]["edits"],
                    "duration_s": result["duration_s"], "why": clip.get("why", "")})
        print(f"[rerender] {clip['name']}: {m['clip']} {result['duration_s']}s with {len(spec['captions']['edits'])} "
              f"caption edits", flush=True)
        made += 1
    return 0 if made else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("mode", choices=["evidence", "rerender"])
    ap.add_argument("--plan", default=str(PLAN))
    ap.add_argument("--edl", default=str(EDL))
    ap.add_argument("--src", required=True)
    ap.add_argument("--artifacts", required=True)
    ap.add_argument("--work", default="")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    doc = json.loads(Path(args.edl).read_text(encoding="utf-8"))["sources"][plan["source_id"]]
    if args.mode == "evidence":
        return evidence(args, plan, doc)
    if not args.work:
        raise SystemExit("rerender needs --work (a folder nothing uploads)")
    return rerender(args, plan, doc)


if __name__ == "__main__":
    raise SystemExit(main())
