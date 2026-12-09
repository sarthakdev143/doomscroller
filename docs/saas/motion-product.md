# Prompt to video

Status: built on `team/motion-product` (December 2026), on top of the motion engine (`app/motion/`, spike:
docs/saas/motion-spike.md). A customer types an idea, checks a fact-checked script, and gets a finished faceless
1080x1920 Short with motion graphics, voiceover, captions and music, inside the same jobs, billing, job page, API, MCP,
render runners, notes and errors as Shorts and long highlights. It is the base for "prompt to quality YouTube video"
in 16:9 later: the job model, the review step and the price rule do not assume 9:16 or 60 seconds.

**Switched off by default** (`SAAS_MOTION_ENABLED=false`, read only by `saas.jobs.service.motion_enabled`): the engine
is not good enough yet. Off, /app/new offers only the two choices from a video; API v1's motion create, estimate,
script, rewrite, confirm and remake answer 404 `not_found` (`service.require_motion`), and so do the web API's create,
estimate and remake; the MCP server lists none of the motion tools and its instructions don't mention them; /pricing,
the catalog (`"motion": null`), the API and MCP docs and the site export say nothing about it. A motion job made
before still shows on its job page and in the API, and one in review can still be edited and confirmed from its page;
only *make it again* is gone. Everything below describes it switched on (`SAAS_MOTION_ENABLED=true`; the app UI
preview workflow sets it to capture the form). Tests: `tests/saas/test_motion_switch.py` (off and on);
`test_motion_product.py` runs with it on.

## The customer's flow

1. **/app/new**: the top choice is *Shorts from a video*, *Long highlights* or *Prompt to video* (shown only while the
   GitHub render backend is on). Prompt to video is a big prompt box with example prompts, then style (template),
   language, voice, tone and length (about 30, 45 or 60 s), and the exact price from the API's own quote.
   *Write the script* creates the job; nothing is held, but the balance must cover the render.
2. **Writing** (job page, stage "Writing and fact-checking"): the worker makes two AI calls. One writes the script and
   its scene data (`app.motion.script.write`, sized to the length); one checks every beat's claim and number against
   documented knowledge and writes the publish package (`app.motion.review.check`). A fix the check is sure of
   (confidence 70+) is applied and shown as a correction; anything it is not sure of, thinks wrong without a sure
   fix, or did not cover is **flagged**. With no usable answer every beat is flagged. A busy AI waits in the queue
   (`waiting_ai`) and keeps the draft, so the first call is not spent twice.
3. **Review** (status `review`, the job page is the review screen): every beat with its narration, on-screen words,
   number and visual, each editable, and what the check found (verdict, confidence, note, source, correction).
   *Rewrite this beat* is one small AI call (`size=SMALL`), at most `SAAS_MOTION_REWRITES`=3 per script. An edited beat
   keeps its check, marked *edited*: a flag stays until the customer renders with the flags accepted. The screen shows
   the exact price, the balance and which pool pays.
4. **Render** confirms: 409 `unchecked_claims` while facts are flagged and `accept_flags` is not true ("I checked the
   flagged facts"); then the quote is held and the job is queued for a GitHub runner. It never renders on the app's
   machine.
5. **Done**: the job page plays the video, downloads it, and gives the publish package (title, description, hashtags
   from the check's call, in the language's own title style: Hinglish for Hindi). Its note says how many flagged facts
   the customer confirmed. The ready mail says "Your video is ready". *Edit the script and make it again* copies the
   script into a new job in review (no AI call) that pays only its own render.

## Billing: one rule with the rest of the product

Every job costs `max(ceil(source minutes), N x ceil(finished minutes))`. A video from a prompt has no source minutes,
so it pays only the finished term, at its own multiplier: **`SAAS_MOTION_MINUTE_MULTIPLIER` = 10 credits per finished
minute, rounded up** (`service.motion_credits`). Shorts and highlights keep N = 3 because their source minutes already
pay for the fetch and the transcription; a motion video's cost is its render (a voice and a browser drawing every
frame, about 3-5 runner minutes including setup) and two or three AI calls.

| Length | Credits | At the ₹99 pack (₹0.40/min) | At Studio (₹0.25/min) |
| --- | --- | --- | --- |
| about 30 s | 10 | ₹4 | ₹2.50 |
| about 45 s | 10 | ₹4 | ₹2.50 |
| about 60 s | 10 | ₹4 | ₹2.50 |

- The quote is exact: confirming holds `motion_quote(seconds)`; the video is charged `min(held, motion_credits(its
  length))`, never more than the quote (a 60 s target that runs 61 s is still 10).
- Writing, checking and rewriting the script hold and charge nothing; a script nobody confirms is closed after
  `SAAS_MOTION_REVIEW_DAYS` = 7 days. A failed or canceled render releases the hold.
- A remake after editing a beat is a new job: it pays its own render, nothing for the script.
- The free tier counts a motion video as one Short and its minutes (10 of the 10 free minutes): one free video.
- Why 10: at a credit's lowest price (Studio) a video is ₹2.50, above what a private runner's ~5 minutes would cost,
  and still far under the per-video price of the faceless-video tools. The number is one setting; /pricing, the
  catalog (`motion`) and the MCP tool text are written from `service.motion_terms()`.

## Rendering: GitHub runners only

- `dispatcher.offer_motion` hands the confirmed script to a render repo with the workflow input `mode: motion` and
  requires the runner capability `motion`. The script travels in the dispatch's spec (`GET /_render/v1/jobs/{id}/spec`
  returns `script`), so there is no source download and no new secret.
- `render.yml` installs the motion stack only for `mode == 'motion'`, through the engine's own
  `app/motion/runner_setup.sh` (Kokoro, CPU torch for the Marathi voices, faster-whisper for the word timings, Node,
  `npm ci` and Remotion's Chrome), with the voice models, music, 3D models, npm cache, Chrome and the Whisper model
  cached. Other jobs skip it.
- `run_job.render_motion` calls the engine's single entry point, `app.motion.pipeline.render_script(script, lang, tone,
  out_dir, voice=, watermark_text=, on_stage=)` -> `{"video", "thumbnail", "duration", ...}`, and uploads only the MP4
  and its thumbnail. A runner reports `motion` from `pipeline.ready()`.
- A `story` script is drawn by the 2D cartoon engine, not Remotion: `render_script` hands it to
  `app.motion.cartoon.product.render_script`, which bridges the reviewed script's own shot plan to the cartoon's
  catalog (no AI call at render time, so the review and the render agree), draws it with `app.motion.cartoon.short`,
  and returns the same report keys. English only; its writer is `story.write` (five drafts, a review, a fact-check).
- A render that fails is the job's failure (`motion_failed`, refunded): another runner would draw the same script.
  A runner without the stack (older code or an older render.yml) refuses it (`missing_capability`); every hand-off
  that comes back, and a backend with no free runner, puts the job back in the queue as `waiting_runner` (backing off
  like an AI wait) instead of rendering here; past `SAAS_JOB_AI_WAIT_MAX_HOURS` it fails as `no_runner`, refunded.
- After merging, re-run `scripts/gha_render_setup.py` so every render repo has this render.yml, and move
  `SAAS_GHA_CODE_REF` to a commit with this code.

## What the engine provides (for the visuals and audio agents)

- `script.TEMPLATES`, `script.TONES`, `script.SIZES` ({seconds: beats per template}) and `script.clean(template,
  reply)`: the product offers exactly these and validates every edit with `clean`.
- `script.write(template, topic, lang, tone, seconds)` (raises `ai.AIBusy`), `review.beats/rebuild/check/rewrite` and
  `review.LIMITS` (the review screen's input limits; a test keeps them in step with `clean`). All eight templates
  (ranking, facts, sizes, barrace, map, timeline, globe, story) are offered; a new one adds its list to
  `script._BEATS` and its limits to `review.LIMITS`, or, like `story`, routes to its own writer in `script.write`. The check judges every number shown on screen (a bar race's chart included, in its
  hook beat) and whether every entry truly belongs to the list's category (a tower is not a building).
- `worker.LANGUAGES = {lang: {voice id: label}}` (default voice first), derived from `worker.VOICES`: the languages
  (en, hi, mr) and voices the product offers. `worker.credits(voice)`: the attribution its description must carry.
- `pipeline.render_script(...)`, `pipeline.ready()` and `runner_setup.sh`. There is no caption style: captions are
  drawn by the engine (word by word, above the centre).

## API and MCP

Web and `/api/v1` (keys: `jobs:read` to read, `jobs:write` to change): `POST /jobs {options: {output: "motion", prompt,
template, language, tone, voice?, seconds}}` (no source), `GET /jobs/{id}/script`, `PUT /jobs/{id}/script {beats,
heading?}`, `POST /jobs/{id}/script/rewrite {beat}`, `POST /jobs/{id}/confirm {accept_flags}`, `POST /jobs/{id}/remake`,
`POST /jobs/estimate {output: "motion", seconds}`. MCP: `create_motion_video`, `get_motion_script`,
`update_motion_script`, `render_motion_video`; the result through `get_job` and `get_clip_links` as for any job.

## Not done here

- Metering of the script calls on the job (the admin cost view shows the render only).
- A "your script is ready" mail (writing takes about a minute; the page waits).
- Languages beyond en, hi and mr: Kokoro also speaks es, fr, it, pt, ja and zh, but none was in the voice bake-off and
  the templates' fonts cover Latin and Devanagari only; the product picks a new one up from `worker.VOICES`.
