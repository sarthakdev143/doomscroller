# doomscroller render runner

This repo holds only a workflow. The doomscroller app dispatches `render.yml` once per job. The run checks out the
doomscroller code at the commit the app pinned, renders that one job, and uploads the clips back to the app. It is
managed by `scripts/gha_render_setup.py` in the doomscroller repo. Do not edit it here: run the script again.

- Secrets: `RENDER_TICKET_KEY` opens the sealed ticket in each dispatch. The AI, transcription and stock-footage
  keys are the clipper's.
- Variables: `RENDER_CODE_REPO` is the code to check out. `RENDER_ENV` holds the clipper's non-secret settings.
- Logs show stage names, percentages and sizes only. No artifacts are kept.
