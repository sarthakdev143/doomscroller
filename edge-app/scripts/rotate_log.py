"""Append stdin to a log file and rotate it by size.

The start-at-boot task (studio-autostart.ps1) pipes saas_serve.py's output through this, so logs\\saas_serve.log
never grows without bound however long the app runs:

    python rotate_log.py <log> [--max-mb 10] [--keep 5]

When <log> reaches --max-mb it becomes <log>.1, the older ones move up to <log>.<keep>, and the oldest is dropped.
The size is checked at start and after every line. Standard library only. It exits when its input closes, that is
when the app stops. If Windows refuses a rename because something has a log open, it keeps appending and tries
again after another megabyte, so it never loses a line or stops the app.
"""
from __future__ import annotations

import argparse
import os
import sys

RETRY_BYTES = 1024 * 1024


def rotate(path: str, keep: int) -> None:
    for i in range(keep - 1, 0, -1):
        older = f"{path}.{i}"
        if os.path.exists(older):
            os.replace(older, f"{path}.{i + 1}")
    if os.path.exists(path):
        os.replace(path, f"{path}.1")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("log")
    ap.add_argument("--max-mb", type=float, default=10.0)
    ap.add_argument("--keep", type=int, default=5)
    args = ap.parse_args(argv)
    max_bytes = max(1, int(args.max_mb * 1024 * 1024))
    keep = max(1, args.keep)

    out = open(args.log, "ab")
    limit = max_bytes
    for line in iter(sys.stdin.buffer.readline, b""):
        if out.tell() >= limit:
            out.close()
            try:
                rotate(args.log, keep)
                limit = max_bytes
            except OSError:
                limit += RETRY_BYTES  # a reader holds the file: keep appending, try again later
            out = open(args.log, "ab")
        out.write(line)
        out.flush()
    out.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
