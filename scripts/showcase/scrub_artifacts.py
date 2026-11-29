"""Scrub a folder before it is uploaded as a workflow artifact, then prove no key is left in it.

    python scripts/showcase/scrub_artifacts.py <folder> [--max-media-seconds 75] [--private]

1. Every text file (.log .json .txt .srt .vtt .ass .md .csv) is rewritten through
   ``app.logging_config.scrub_secrets``, which redacts the configured keys and token-shaped strings.
2. Every file, text or binary, is then searched byte-for-byte for each key in the environment
   (``envload.SECRET_ENV_NAMES``, and each part of a comma-separated backup list). A file that still holds one is
   deleted and the script exits 1, naming only the file and the variable, never the value.
3. With ``--max-media-seconds``, every video or audio file is probed, and one that is longer than that, or that
   cannot be probed, is deleted and the script exits 1: a gate that keeps a private source, or any long working
   copy of it, out of a public artifact even if a later change to the collect step lets one through.
4. With ``--private`` (a ``private_source``), every picture outside ``clips/`` and ``judge/`` is deleted. The vetting
   pack and the working-copy checks are frame grabs of the source itself (``vet/sheet_*.jpg`` is a frame every 2 s
   of the whole video, the corner and credit-band strips cover all of it), so they would publish the private source
   as a storyboard: the repository is public, and so are its artifacts. ``clips/`` and ``judge/`` hold only the
   finished Shorts and pictures taken from them. The JSON reports stay; vet a private source's pictures locally
   (``scripts/showcase/vet.py`` on the owner's copy).
Run it with the same secrets in the environment as the cut, or step 2 has nothing to compare against.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import envload  # noqa: E402  (sets DOOMSCROLLER_ENV_FILE before app.* is imported)

TEXT_SUFFIXES = {".log", ".json", ".txt", ".srt", ".vtt", ".ass", ".md", ".csv"}
MEDIA_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".m4a", ".m4v", ".mp3", ".wav", ".aac", ".ogg", ".opus",
                  ".flac", ".ts", ".avi", ".gif"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".avif", ".heic"}
# The only folders of a private source's artifact that may hold pictures: the finished Shorts and the judge's grabs
# of them.
RENDERED_DIRS = {"clips", "judge"}


def private_frames(root: Path) -> list[Path]:
    """Pictures outside clips/ and judge/: frame grabs of a private source, never uploaded."""
    out = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES:
            top = path.relative_to(root).parts[0]
            if top not in RENDERED_DIRS or len(path.relative_to(root).parts) == 1:
                out.append(path)
    return out


def _media_seconds(path: Path):
    proc = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return None


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    limit = None
    private = "--private" in args
    args = [a for a in args if a != "--private"]
    if "--max-media-seconds" in args:
        k = args.index("--max-media-seconds")
        limit = float(args[k + 1])
        del args[k:k + 2]
    if len(args) != 1:
        raise SystemExit("usage: scrub_artifacts.py <folder> [--max-media-seconds N] [--private]")
    root = Path(args[0])
    if not root.is_dir():
        print(f"[scrub] nothing to scrub: {root} does not exist")
        return 0
    from app.logging_config import scrub_secrets

    if private:
        frames = private_frames(root)
        for path in frames:
            path.unlink()
        print(f"[scrub] private source: {len(frames)} frame grabs of the source removed from the upload (only clips/ "
              "and judge/ keep pictures)")
    files = [p for p in root.rglob("*") if p.is_file()]
    scrubbed = 0
    for path in files:
        if path.suffix.lower() in TEXT_SUFFIXES:
            text = path.read_text(encoding="utf-8", errors="replace")
            clean = scrub_secrets(text)
            if clean != text:
                path.write_text(clean, encoding="utf-8")
                scrubbed += 1
    secrets = [(name, value) for name in envload.SECRET_ENV_NAMES
               for value in {v.strip() for v in [os.environ.get(name, "")] + os.environ.get(name, "").split(",")}
               if len(value) >= 8]
    if not secrets:
        print("::warning::no secrets in the environment, so the leak check compared nothing")
    leaks = []
    for path in files:
        if not path.exists():
            continue
        data = path.read_bytes()
        hits = sorted({name for name, value in secrets if value.encode("utf-8") in data})
        if hits:
            leaks.append((path, hits))
            path.unlink()
    print(f"[scrub] {len(files)} files checked, {scrubbed} text files redacted, {len(leaks)} removed for holding a key")
    for path, names in leaks:
        print(f"::error title=Key found in artifact::{path.relative_to(root)} held {', '.join(names)}; file removed")
    too_long = []
    if limit is not None:
        for path in files:
            if not path.exists() or path.suffix.lower() not in MEDIA_SUFFIXES:
                continue
            seconds = _media_seconds(path)
            if seconds is None or seconds > limit:
                too_long.append((path, seconds))
                path.unlink()
        print(f"[scrub] media gate: nothing longer than {limit:.0f}s may be uploaded; {len(too_long)} removed")
        for path, seconds in too_long:
            print(f"::error title=Media too long for an artifact::{path.relative_to(root)} "
                  f"({'unreadable' if seconds is None else f'{seconds:.1f}s'}); file removed")
    return 1 if leaks or too_long else 0


if __name__ == "__main__":
    raise SystemExit(main())
