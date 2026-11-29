"""Decide what the showcase workflow does for one source, and expose the source's fields as step outputs.

    python scripts/showcase/plan.py --source-id black_holes [--event push|workflow_dispatch]
                                    [--dispatch-source all|<id>] [--vet-only true|false]

Outputs (to $GITHUB_OUTPUT on Actions): selected, run_cut, and the source's platform ("nasa" or "release": an
encrypted asset on this repository's release), private, url, captions_url, release_tag, release_asset,
encrypted_bytes, sha256, bytes, title, count, max_clip_seconds, caption_override, broll, stt (the cut's
speech-to-text: "openai_compatible", Groq's Whisper, unless the source says "deepgram"). A source is cut only when
it is approved, its sha256 is pinned and the trigger asks for it. Every selected source still gets the vetting pack.

On a push, a source's ``on_push`` says what to do: "skip", "vet" or "cut" (without it, "cut" when the older
``cut_on_push`` is true, else "vet"). No secrets are read here.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import github_output  # noqa: E402

EDL = Path(__file__).resolve().parent / "edit_decision_list.json"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--edl", default=str(EDL))
    ap.add_argument("--source-id", required=True)
    ap.add_argument("--event", default="workflow_dispatch")
    ap.add_argument("--dispatch-source", default="")
    ap.add_argument("--vet-only", default="false")
    args = ap.parse_args(argv)

    sources = json.loads(Path(args.edl).read_text(encoding="utf-8"))["sources"]
    if args.source_id not in sources:
        raise SystemExit(f"unknown source id {args.source_id!r}; known: {', '.join(sources)}")
    src = sources[args.source_id]
    wanted = (args.dispatch_source or "all").strip()
    vet_only = args.vet_only.strip().lower() == "true"
    on_push = src.get("on_push") or ("cut" if src.get("cut_on_push") else "vet")
    if on_push not in ("skip", "vet", "cut"):
        raise SystemExit(f"{args.source_id}: on_push must be skip, vet or cut, not {on_push!r}")
    if args.event == "workflow_dispatch":
        # "all" leaves out a private source: it is cut only when someone names it.
        selected = wanted == args.source_id or (wanted == "all" and not src.get("private_source"))
        asked = not vet_only
    else:
        selected = on_push != "skip"
        asked = on_push == "cut"
    approved = bool(src.get("approved"))
    pinned = bool(src.get("sha256"))
    run_cut = selected and asked and approved and pinned

    if not selected:
        reason = ((f"not selected (dispatch asked for {wanted}"
                   + ("; a private source must be named" if wanted == "all" else "") + ")")
                  if args.event == "workflow_dispatch" else "not selected (on_push is skip)")
    elif run_cut:
        reason = "vetting pack, then cut"
    elif not approved:
        reason = "vetting pack only: not approved in the edit list yet"
    elif not pinned:
        reason = "vetting pack only: sha256 not pinned in the edit list"
    else:
        reason = "vetting pack only: " + ("dispatch asked for vet_only" if args.event == "workflow_dispatch"
                                          else "on_push is vet for this source")
    print(f"[plan] {args.source_id}: {reason}")
    if src.get("open_items") and not approved:
        for item in src["open_items"]:
            print(f"[plan]   open: {item}")
    github_output(
        selected=selected, run_cut=run_cut, platform=src.get("platform") or "nasa",
        private=bool(src.get("private_source")), broll=src.get("broll", True), url=src["url"],
        stt=src.get("stt") or "openai_compatible",
        captions_url=src.get("captions_url") or "", release_tag=src.get("release_tag") or "",
        release_asset=src.get("release_asset") or "", encrypted_bytes=src.get("encrypted_bytes") or "",
        sha256=src.get("sha256") or "", bytes=src.get("bytes") or "", title=src["title"],
        count=int(src.get("count", 8)), max_clip_seconds=int(src.get("max_clip_seconds", 45)),
        caption_override=bool(src.get("caption_detector_override")),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
