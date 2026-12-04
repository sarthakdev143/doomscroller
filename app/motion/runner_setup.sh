#!/usr/bin/env bash
# The motion engine's stack on a GitHub runner, installed only for "Prompt to video" jobs (render.yml, mode motion) and
# by the motion workflows. The engine owns this file: a change of renderer or voice changes it here, never the
# workflow. Run from the code checkout's root, after requirements.txt. Caches: MOTION_CACHE (voice model, music, 3D
# models, world map), ~/.cache/huggingface (Whisper), ~/.npm and ~/.cache (Chrome).
set -euo pipefail

# Voice: Kokoro (en, hi); SYSPIN VITS for Marathi is TorchScript, so CPU torch. Word timings: faster-whisper.
python -m pip install --quiet kokoro-onnx==0.6.1 soundfile==0.14.0 -r requirements-local-stt.txt
python -m pip install --quiet torch --index-url https://download.pytorch.org/whl/cpu
# The story template's depth maps (app/motion/cinema.py: Depth Anything V2 Small on the CPU).
python -m pip install --quiet "transformers>=4.45,<6"
# Its cuts land on the music's beats (librosa's beat tracker).
python -m pip install --quiet "librosa>=0.10,<1"
# Its puppets are cut out of the action sheets by rembg (IS-Net, MIT; the model is fetched into ~/.u2net once).
python -m pip install --quiet "rembg[cpu]>=2.0.60,<3"
# Frames and captions: the Remotion project's Node dependencies, then Remotion's own headless Chrome.
(cd app/motion/remotion && npm ci --no-audit --no-fund --loglevel=error && npx --yes remotion browser ensure)
