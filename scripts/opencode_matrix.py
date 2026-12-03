"""Which OpenCode free models answer on which OPENCODE_API_KEY key, from this machine: one tiny prompt per (model, key)
pair through the clipper's own locked-down CLI call, printed by key index (never a key). The render selftest runs it;
it exits 1 when no pair answered.

    python scripts/opencode_matrix.py
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("DOOMSCROLLER_ENV_FILE", "")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.clipper import ai  # noqa: E402

PROMPT = "Reply with the single word: ok"
TIMEOUT_SEC = 90.0


def cell(outcome) -> str:
    """'ok', 'timeout', or the refusal: its HTTP status and message when the CLI gave them."""
    if outcome is None:
        return "timeout or could not start"
    reply, err, _ = outcome
    if reply:
        return "ok"
    err = err.strip()
    message = re.search(r'"message"\s*:\s*"([^"]{1,160})', err)
    status = re.search(r'"status(?:Code)?"\s*:\s*(\d{3})', err) or re.search(r"\b([45]\d\d)\b", err)
    text = message.group(1) if message else (err.splitlines()[-1][:160] if err else "no reply")
    return f"{status.group(1)} {text}" if status and status.group(1) not in text else text


def main() -> int:
    keys = ai._opencode_keys()
    binary = ai.opencode_path()
    if not keys or not binary:
        print("opencode matrix: no OPENCODE_API_KEY or no CLI")
        return 1
    models = ai._model_candidates("")
    prefix = ai._command_prefix(binary)
    answered = 0
    print(f"opencode matrix: {len(models)} models x {len(keys)} keys")
    for model in models:
        for index, key in enumerate(keys, 1):
            command = [*prefix, "run", "--standalone", "--format", "json", "--model", model]
            result = ai._scrub_keys(cell(ai._opencode_once(command, {"input": PROMPT}, key, TIMEOUT_SEC)), keys)
            answered += result == "ok"
            print(f"  {model} | key {index}: {result}", flush=True)
    print(f"opencode matrix: {answered} of {len(models) * len(keys)} pairs answered")
    return 0 if answered else 1


if __name__ == "__main__":
    raise SystemExit(main())
