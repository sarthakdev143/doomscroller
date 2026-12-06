"""The critic on a rendered stickman Short (docs/saas/motion-stickman.md):

    python -m app.motion.stickman.review VIDEO SHOTS.json OUT_DIR

SHOTS.json is the shot list app.motion.stickman.lightning wrote beside the project (id, start, end, the line, what the
shot must show). Runs app.motion.critic.review_video: flashes, pops and repeated shots on the decoded video, a
vision verdict per shot (waiting for a free route rather than skipping), unjudged counting as a failure. Exits 1
unless the Short passes.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .. import critic

if __name__ == "__main__":
    shots = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    log = critic.review_video(Path(sys.argv[1]), shots, Path(sys.argv[3]))
    print(json.dumps({"passed": log["passed"], "flashes": log["flashes"], "pops": log["pops"],
                      "repeats": log["repeats"], "failing": log["failing"]}, indent=1))
    sys.exit(0 if log["passed"] else 1)
