#!/usr/bin/env bash
# The motion engine's stack on a GitHub runner, installed only for "Prompt to video" jobs (render.yml, mode motion) and
# by the motion workflows. The engine owns this file: a change of renderer or voice changes it here, never the
# workflow. Run from the code checkout's root, after requirements.txt. Caches: MOTION_CACHE (voice model, music, 3D
# models, world map), ~/.cache/huggingface (Whisper), ~/.npm and ~/.cache (Chrome).
set -euo pipefail

# Voice: Kokoro (en, hi); SYSPIN VITS for Marathi is TorchScript, so CPU torch. Word timings: faster-whisper.
# The 2D cartoon (the story template's renderer) draws with skia; requirements.txt pins it for the laptop but the
# runner installs only the SaaS/STT lists, so it is named here (2026-12-26: every production motion job died on it).
python -m pip install --quiet kokoro-onnx==0.6.1 soundfile==0.14.0 skia-python==144.1 -r requirements-local-stt.txt
python -m pip install --quiet torch --index-url https://download.pytorch.org/whl/cpu
# Frames and captions: the Remotion project's Node dependencies, then Remotion's own headless Chrome.
(cd app/motion/remotion && npm ci --no-audit --no-fund --loglevel=error && npx --yes remotion browser ensure)
# Smoke the native imports for real: find_spec in pipeline.ready() cannot see a missing libEGL.so.1, so a runner
# could claim motion capability and die on the first frame (2026-12-26). Fail setup here instead.
python -c "import skia, kokoro_onnx, faster_whisper, torch; print('motion stack imports ok')"
