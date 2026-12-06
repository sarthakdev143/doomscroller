"""The directing-stickman-videos runtime for a stickman render, with the owner's caption placement
(docs/saas/motion-stickman.md):

    python -m app.motion.stickman.runtime SKILL_DIR      # in the CI checkout of the skill, never the installed one

B2's portrait captions sit in a band at the bottom of the picture; the owner wants them slightly above centre
(Zack D. Films' placement, which our other templates use). The runtime has no setting for that, so this adds one,
``portrait.caption_center`` (a fraction of the frame's height, 0.3-0.7): the caption is centred there and the
picture's native regions must stay clear of it, above or below, instead of all above it. Three exact replacements in
scripts/b-style-portrait.mjs; any mismatch (a new runtime version) fails loudly instead of rendering something else.
"""
from __future__ import annotations

import sys
from pathlib import Path

PATCHES = [
    ("Object.keys(p.portrait).every(k => k === 'safe_area')",
     "Object.keys(p.portrait).every(k => k === 'safe_area' || k === 'caption_center')"),
    ("  const y = safe.y + safe.h - (size * .75 + 16);",
     "  const cc = p.portrait?.caption_center;\n"
     "  need(cc === undefined || (Number.isFinite(cc) && cc >= .3 && cc <= .7), 'caption_center must be a fraction between 0.3 and 0.7');\n"
     "  const y = cc === undefined ? safe.y + safe.h - (size * .75 + 16) : height * cc;"),
    ("band_top: top - 48, padding_x: paddingX, box_height: size + 36}};",
     "band_top: top - 48, padding_x: paddingX, box_height: size + 36, center: cc !== undefined}};"),
    ("r.y + r.h <= Math.min(safe.y + safe.h, caption.band_top - 24) + 1e-6",
     "(caption.center ? (r.y + r.h <= caption.y - caption.box_height / 2 - 24 + 1e-6 || "
     "r.y >= caption.y + caption.box_height / 2 + 24 - 1e-6) && r.y + r.h <= safe.y + safe.h + 1e-6 : "
     "r.y + r.h <= Math.min(safe.y + safe.h, caption.band_top - 24) + 1e-6)"),
]


def patch(skill: Path) -> None:
    path = skill / "scripts" / "b-style-portrait.mjs"
    text = path.read_text(encoding="utf-8")
    for old, new in PATCHES:
        if text.count(old) != 1:
            raise SystemExit(f"runtime changed: {old[:60]!r} found {text.count(old)} times")
        text = text.replace(old, new)
    path.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    patch(Path(sys.argv[1]))
    print("caption_center patch applied")
