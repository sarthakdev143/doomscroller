"""Download one YouTube showcase source inside a GitHub Actions job, with the clipper's own yt-dlp options.

    python scripts/showcase/fetch_youtube.py --source-id mrbeast_plane --out-dir "$RUNNER_TEMP/showcase/src"

The source is used with its owner's permission (docs/saas/landing-d-sources.md) but must never become public: the
repository, its artifacts and its caches are all downloadable by anyone. So this runs only inside the job, writes
under the runner's temp folder, and the workflow never uploads or caches what it writes. Logs are public too, so
nothing here prints a stream URL.

The options are ``app.clipper.ingest._ydl_options``: the product's own format choice (H.264 video, the original
audio track ahead of dubs) and ``network_options`` (a JavaScript runtime on PATH plus yt-dlp's official challenge
solver, ``remote_components: ejs:github``). Before downloading, the video's identity is checked against the edit
list (video id, channel id, title, duration), and after it the file is probed and the audio track checked: the
format string falls back to any audio when no track is marked original, and this channel ships many dubs.

Writes ``source.mp4``, ``source.srt`` (YouTube's own English captions, best effort: a missing caption track never
fails the job) and ``source_info.json`` (identity, chosen formats, chapters, SponsorBlock hints; no URLs).

Exit codes: 0 ok; 3 YouTube blocked the runner (bot check or sign-in): stop, because any workaround (cookies, a
proxy, another client) needs the owner's approval; 4 identity or stream check failed; 5 the JavaScript challenge
was not solved (only storyboards or "format not available"): fixable here; 1 anything else.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import envload  # noqa: E402,F401  (sets DOOMSCROLLER_ENV_FILE before app.* is imported)
from _common import probe, write_json  # noqa: E402

EDL = Path(__file__).resolve().parent / "edit_decision_list.json"
_BLOCKED = ("sign in to confirm", "not a bot", "confirm you", "login required", "use --cookies",
            "cookies-from-browser", "this video is private", "members-only")
_UNSOLVED = ("requested format is not available", "only images are available", "no video formats found",
             "n challenge", "signature solving failed")
_SPONSORBLOCK = ("https://sponsor.ajay.app/api/skipSegments?videoID={vid}&categories="
                 "%5B%22sponsor%22,%22selfpromo%22,%22interaction%22,%22intro%22,%22outro%22,"
                 "%22preview%22,%22music_offtopic%22,%22filler%22%5D")


def _fail(code: int, title: str, message: str) -> int:
    print(f"::error title={title}::{message}", flush=True)
    return code


def _srt_time(ms: float) -> str:
    ms = max(0, int(round(ms)))
    h, rest = divmod(ms, 3_600_000)
    m, rest = divmod(rest, 60_000)
    s, ms = divmod(rest, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def json3_to_srt(doc: dict) -> str:
    """YouTube's json3 caption events as SRT cues (zero-width spaces and duplicate rolling lines removed)."""
    cues, last = [], None
    for event in doc.get("events") or []:
        segs = event.get("segs")
        if not segs or "tStartMs" not in event:
            continue
        text = " ".join("".join(s.get("utf8", "") for s in segs).replace("​", " ").split())
        if not text or text == last:
            continue
        last = text
        start = float(event["tStartMs"])
        end = start + float(event.get("dDurationMs") or 2000)
        cues.append(f"{len(cues) + 1}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n")
    return "\n".join(cues)


def _captions(ydl, info: dict, out: Path) -> str:
    """Write source.srt from the uploader's English captions (else YouTube's automatic ones); never raises."""
    try:
        for pool in (info.get("subtitles") or {}, info.get("automatic_captions") or {}):
            lang = next((k for k in ("en", "en-US", "en-GB", "en-orig") if k in pool), None)
            if not lang:
                continue
            track = next((t for t in pool[lang] if t.get("ext") == "json3"), None)
            if not track:
                continue
            doc = json.loads(ydl.urlopen(track["url"]).read().decode("utf-8"))
            (out / "source.srt").write_text(json3_to_srt(doc), encoding="utf-8")
            return f"{'uploader' if pool is info.get('subtitles') else 'automatic'} {lang}"
    except Exception as exc:  # captions only help the vetting pack
        print(f"::warning title=No captions::{type(exc).__name__}", flush=True)
    return ""


def _sponsorblock(video_id: str) -> list:
    try:
        req = urllib.request.Request(_SPONSORBLOCK.format(vid=video_id), headers={"User-Agent": "showcase-vet"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            rows = json.loads(resp.read().decode("utf-8"))
        return [{"category": r.get("category"), "segment": r.get("segment"), "votes": r.get("votes"),
                 "locked": r.get("locked")} for r in rows]
    except Exception as exc:  # a 404 means nobody submitted segments; any failure is only a missing hint
        return [{"error": type(exc).__name__}]


def _audio_problem(info: dict) -> str:
    """Why the chosen audio is not the English original, or '' when it is (or the video has a single track)."""
    chosen = [f for f in info.get("requested_formats") or [info] if f.get("acodec") not in (None, "none")]
    if not chosen:
        return "no audio stream was chosen"
    audio = chosen[0]
    note = (audio.get("format_note") or "").lower()
    lang = (audio.get("language") or "").lower()
    tracks = {(f.get("language") or "").lower() for f in info.get("formats") or []
              if f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")}
    marked = any("original" in (f.get("format_note") or "").lower() for f in info.get("formats") or [])
    if marked and "original" not in note:
        return f"chose audio {audio.get('format_id')} ({note or 'no note'}), not the track marked original"
    if lang and not lang.startswith("en"):
        return f"chose a {lang} audio track"
    if len(tracks - {""}) > 1 and not lang:
        return "several audio languages and the chosen track has none"
    return ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--edl", default=str(EDL))
    ap.add_argument("--source-id", required=True)
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args(argv)

    doc = json.loads(Path(args.edl).read_text(encoding="utf-8"))["sources"][args.source_id]
    if doc.get("platform") != "youtube":
        raise SystemExit(f"{args.source_id} is not a YouTube source")
    out = Path(args.out_dir)
    work = out / "_yt"
    work.mkdir(parents=True, exist_ok=True)

    import yt_dlp
    from app.clipper import ingest

    opts = ingest._ydl_options(work)
    runtimes = sorted((opts.get("js_runtimes") or {}).keys())
    print(f"[fetch] yt-dlp {yt_dlp.version.__version__}; JavaScript runtimes {runtimes or 'none'}; "
          f"challenge solver {sorted(opts.get('remote_components') or []) or 'none'}", flush=True)
    if not runtimes:
        return _fail(5, "No JavaScript runtime", "YouTube needs deno, node or bun on PATH to list formats")
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(doc["url"], download=False)
            checks = {
                "video id": (info.get("id"), doc["video_id"]),
                "channel id": (info.get("channel_id"), doc["channel_id"]),
            }
            for name, (got, want) in checks.items():
                if got != want:
                    return _fail(4, "Not the pinned video", f"{name} is {got!r}, the edit list pins {want!r}")
            if info.get("title") != doc["title"]:  # big channels retitle videos; the ids are the identity
                print(f"::warning title=Title changed::now {info.get('title')!r}, pinned {doc['title']!r}", flush=True)
            if abs(float(info.get("duration") or 0) - float(doc["duration"])) > 1.5:
                return _fail(4, "Not the pinned video", f"duration {info.get('duration')}s, pinned {doc['duration']}s")
            if info.get("is_live") or info.get("live_status") not in (None, "not_live", "was_live"):
                return _fail(4, "Not a plain upload", f"live_status {info.get('live_status')}")
            info = ydl.process_ie_result(info, download=True)
            caption_source = _captions(ydl, info, out)
    except Exception as exc:
        detail = ingest._scrub_secrets(exc)
        lowered = detail.lower()
        # Only the first line: yt-dlp messages can carry a long tail, and nothing here may print a stream URL.
        first = detail.splitlines()[0][:300] if detail else type(exc).__name__
        if "http" in first:
            first = first.split("http")[0] + "<url removed>"
        if any(mark in lowered for mark in _BLOCKED):
            return _fail(3, "YouTube blocked the runner",
                         f"{first}. Stop: a cookies, proxy or other-client fallback needs the owner's approval.")
        if any(mark in lowered for mark in _UNSOLVED):
            return _fail(5, "YouTube challenge not solved", first)
        return _fail(1, "Download failed", first)

    path = ingest._downloaded_path(info)
    if not path:
        return _fail(1, "Download failed", "yt-dlp finished but the file is missing")
    problem = _audio_problem(info)
    if problem:
        return _fail(4, "Wrong audio track", problem)
    src = out / "source.mp4"
    shutil.move(path, src)
    shutil.rmtree(work, ignore_errors=True)
    streams = probe(src)
    kinds = {s.get("codec_type") for s in streams["streams"]}
    got = float(streams["format"]["duration"])
    if not {"video", "audio"} <= kinds:
        return _fail(4, "Incomplete download", f"streams {sorted(k for k in kinds if k)}")
    if abs(got - float(doc["duration"])) > 1.0:
        return _fail(4, "Incomplete download", f"file lasts {got:.2f}s, pinned {doc['duration']}s")
    digest = hashlib.sha256()
    with open(src, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    formats = [{k: f.get(k) for k in ("format_id", "ext", "vcodec", "acodec", "width", "height", "fps", "tbr",
                                      "format_note", "language")}
               for f in info.get("requested_formats") or [info]]
    report = {
        "video_id": info.get("id"), "title": info.get("title"), "channel": info.get("channel"),
        "channel_id": info.get("channel_id"), "uploader_id": info.get("uploader_id"),
        "upload_date": info.get("upload_date"), "duration": info.get("duration"), "file_duration": round(got, 3),
        "bytes": src.stat().st_size, "sha256": digest.hexdigest(),
        "sha256_note": "informational: a YouTube download is muxed locally, so its bytes are not stable",
        "formats": formats, "chapters": info.get("chapters"), "captions": caption_source or None,
        "sponsorblock": _sponsorblock(doc["video_id"]), "yt_dlp": yt_dlp.version.__version__,
        "js_runtimes": runtimes,
    }
    write_json(out / "source_info.json", report)
    print(f"[fetch] {report['video_id']} {report['title']!r} by {report['channel']} ({report['channel_id']}): "
          f"{got:.2f}s, {report['bytes']} bytes; formats "
          + ", ".join(f"{f['format_id']} {f.get('vcodec')}/{f.get('acodec')} {f.get('width')}x{f.get('height')} "
                      f"{f.get('format_note') or ''}" for f in formats)
          + f"; captions {caption_source or 'none'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
