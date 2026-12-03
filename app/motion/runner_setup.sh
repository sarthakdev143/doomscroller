#!/usr/bin/env bash
# The motion engine's stack on a GitHub runner, installed only for "Prompt to video" jobs (render.yml, mode motion).
# The engine owns this file: a change of renderer or voice changes it here, never the workflow. Run from the code
# checkout's root. Caches (render.yml): MOTION_CACHE (voice models, fonts), ~/.npm and ~/.cache (browsers).
set -euo pipefail

python -m pip install --quiet kokoro-onnx==0.6.1 soundfile==0.14.0
if [ -f app/motion/remotion/package.json ]; then
  # Remotion compositions: Node dependencies, then Remotion's own headless Chrome.
  (cd app/motion/remotion && npm ci --no-audit --no-fund --loglevel=error && npx --yes remotion browser ensure)
else
  # The HTML/three.js templates, drawn frame by frame in Playwright's Chromium.
  python -m pip install --quiet playwright==1.65.3
  python -m playwright install --with-deps chromium > /dev/null
fi
