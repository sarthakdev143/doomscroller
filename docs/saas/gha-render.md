# Rendering customer jobs on GitHub Actions

**This is the owner's decision (2026-11-30). It is temporary, until a VPS.** GitHub's terms forbid using Actions
on GitHub-hosted runners for anything unrelated to the repo's own software, and they name "disabling of
repositories" and "suspension or termination of your GitHub account" as consequences
(docs/saas/costs-and-pricing.md 9.1). The owner accepts that risk for the render account. The reason is that a
viral launch (1,000 users × 10 free videos) would overwhelm his laptop. The safeguards below keep a ban from
reaching the doomscroller repo, and keep it from failing a customer's job.

The default is still `SAAS_RENDER_BACKEND=local`. Nothing changes until the owner switches the setting.

## How it works

1. A worker claims a job as before, with a guarded UPDATE. It fetches the source on the laptop: yt-dlp runs from
   the home connection, because YouTube blocks GitHub runners' addresses. An uploaded file is used as it is.
2. It picks a target `owner/repo`. Targets are filtered by health and by a per-account cap
   (`SAAS_GHA_ACCOUNT_CAP`, 15; free accounts get 20 concurrent jobs). Among those it takes the one with the fewest
   runs queued or in progress, counted from our own hand-offs and from GitHub's `actions/runs?status=` count.
3. It dispatches `render.yml` there. A `render_dispatches` row is created, and the worker moves on to the next job.
4. The run checks out the doomscroller repo at a pinned commit and runs `render/gha/run_job.py`. The runner:
   - opens its sealed ticket;
   - downloads the spec, the source and the brand kit from `/_render/v1` on the public app origin;
   - renders with `clip_to_directory`, reporting stages so the job page animates;
   - uploads every output file in parts under 95 MB, each resumable and sha256-checked;
   - posts the result.
5. The app moves the files into `<job>/out/`, exactly where a local render puts them, and saves the job with the
   worker's own `_succeed`. Downloads, packages, the editor and billing see no difference. Credits are reserved
   at creation and settled or released once, as before.
6. Every failure falls back to a local render of the source that was already fetched. A failure here means one
   of these:
   - a dispatch is refused (401, 403, 404, 422, a network error);
   - no runner starts within `SAAS_GHA_PICKUP_MINUTES` (15);
   - a run never appears, dies without reporting, or outlives its deadline;
   - the runner lacks a key the laptop has;
   - the runner reports an infrastructure error.

   Only "no moments" and "unreadable source" fail the job, because a second render would repeat them.
7. A monitor thread in `scripts/saas_serve.py` asks GitHub about runs every `SAAS_GHA_POLL_S` (30 s). Only one
   process polls at a time, enforced by a database lease. The monitor:
   - keeps held jobs' heartbeats fresh;
   - cancels the runs of anything that ended on our side;
   - finishes a job as canceled when the customer cancels it.

No double render, no double charge. The token is bound to one hand-off. Every transition is a guarded
`UPDATE ... WHERE state IN (...)`, so the runner's result, the monitor's fallback and a cancel can race and only
one wins. A re-claim, after a worker died, supersedes older hand-offs before anything else happens. Uploads are
staged per hand-off, so a stale runner can never write into a render the laptop took back.

### Safeguards

- **A separate GitHub account for rendering.** Render repos live there, never in the doomscroller repo's
  `.github/workflows/`, so a ban takes only render repos. The kit lives in this repo under `render/gha/`, and CI
  never runs it.
- **Sealed tickets.** The only secret in a dispatch's inputs is the ticket, sealed with AES-256-GCM using the
  repo's `RENDER_TICKET_KEY` secret. That key is derived from `SAAS_SECRET_KEY` per repo, and the ticket is bound
  to the repo. A public repo's visible inputs and logs give nobody the job's token or the app's address. The token
  is masked anyway, expires (pickup + run timeout + 30 minutes), works for one job's live hand-off only, and dies
  the moment the job finishes, falls back or is claimed again.
- **Logs.** The runner prints stage names, percentages, sizes and error codes only: no titles, transcripts, file
  names or addresses. Under Actions everything the clipper itself writes (ffmpeg included) goes to a private file
  that is deleted. No `upload-artifact`. The workspace is removed at the end of every run.
- **Inputs.** No input is expanded inside a script: they reach the shell as environment variables. The checkout
  repo comes from the `RENDER_CODE_REPO` variable, not an input.
- **The owner's `.env` is never involved.** The runner forces `DOOMSCROLLER_ENV_FILE=""`. `RENDER_ENV` never
  carries `SAAS_*`, growth or YouTube settings, local paths or anything secret-looking.
- **Capability check.** The laptop sends what its keys allow (AI, vision, Deepgram, Whisper-compatible STT, Sarvam,
  stock footage, Giphy). A runner missing any of them refuses, and the job renders locally instead of shipping
  worse clips. Runners also advertise `local_whisper`: they install `requirements-local-stt.txt` and set
  `CLIP_LOCAL_STT_MODEL`, so when every hosted speech-to-text service is out of quota they still transcribe on their
  own CPU (the model is cached between runs with `actions/cache`; CONTRACT.md "language"). A job with a prompt or more than the 9:16 frame also requires `prompt_search` / `formats`
  (`saas.render.dispatcher.needed_capabilities`): a runner whose checked-out clipper predates them refuses that job
  rather than cutting it unsearched or in one frame, and still takes jobs that need neither. The runner forwards
  `prompt` and `aspect` to the clipper and uploads each clip's other frames (`renditions`).

## What the owner runs, in order

1. **Make a separate GitHub account for rendering** (for example `doomscroller-render`), not
   `sarthakdev143-lite`. If GitHub disables it, the doomscroller repo, its CI and its history are untouched.
2. **Decide public or private render repos:**
   - Public: GitHub-hosted minutes are free and unlimited. Run logs and the workflow are public, though the logs
     hold nothing sensitive and the inputs are sealed.
   - Private: logs are private, but a free account has 2,000 minutes a month. A 10-minute render costs 10
     minutes, so 2,000 minutes is about 200 jobs a month per account.
3. **Sign the GitHub CLI in as the render account:**
   `gh auth login`, then `gh auth refresh -s workflow` (pushing a workflow file needs the `workflow` scope).
4. **Pin the code the runners run.** Push the commit the app is running, then set these in `.env.saas`:
   ```
   SAAS_GHA_TARGETS=doomscroller-render/render-1,doomscroller-render/render-2
   SAAS_GHA_CODE_REPO=sarthakdev143-lite/doomscroller
   SAAS_GHA_CODE_REF=<the full 40-character commit sha, pushed to GitHub>
   ```
   The runner uses the same AI and STT keys the laptop uses (`CLIP_AI_BACKEND=api`, `CLIP_AI_API_*`,
   `DEEPGRAM_API_KEY`, `SARVAM_API_KEY`, `PIXABAY_API_KEY`, `GIPHY_API_KEY`, ...), read from `.env.saas`. A laptop on
   `CLIP_AI_BACKEND=cli` (OpenCode or Claude CLI) has AI the runner cannot copy, so every job would fall back; use
   the API backend.
5. **Run the setup script.** It creates missing repos, pushes the workflow, sets secrets and variables, and runs a
   selftest:
   ```
   .venv-saas\Scripts\python.exe scripts\gha_render_setup.py --visibility public --dry-run
   .venv-saas\Scripts\python.exe scripts\gha_render_setup.py --visibility public
   ```
   Add `--ping` once the app is up behind the edge, and the selftest also calls `/_render/v1/ping` through it. The
   script is idempotent: run it again after changing keys in `.env.saas`, after editing `render/gha/render.yml`, or
   after rotating `SAAS_SECRET_KEY`, because every `RENDER_TICKET_KEY` derives from it.
6. **Create the dispatch token** on the render account, with the least access that works:
   - Recommended: a fine-grained personal access token.
     - Resource owner: the render account.
     - Repository access: only the render repos.
     - Permissions: **Actions: Read and write** (Metadata: Read comes with it).

     The check that the pinned commit exists asks GitHub without a token, so the token needs nothing on the
     doomscroller repo.
   - Alternative: a classic token with **`repo` + `workflow`**.

   Put it in `.env.saas` as `SAAS_GHA_TOKEN=<token>`. Several accounts: one token each, comma-separated. A token
   that gets 403 or 404 on a repo it cannot see is skipped for that repo, and a 401 drops it for 30 minutes.
7. **Switch on and restart:** `SAAS_RENDER_BACKEND=gha` in `.env.saas`, then restart `scripts/saas_serve.py`. It
   prints `render backend: gha`.
8. **Check it:**
   - `.venv-saas\Scripts\python.exe scripts\saas_manage.py render-status` shows the backend, each target's load and
     health, runs in flight, fallbacks in the last 24 hours and recent events, and exits 1 on a configuration
     problem. `render-status --json` gives the same as JSON.
   - The admin panel's **Render** page shows the same.
   - Then make one small job. The admin page shows it dispatched and running, with a link to its run.

## The owner's own channels (`CLIP_RENDER_BACKEND=gha`)

The single-owner app uses the same runners: the `clip_queue` job, the growth loop's `growth_supply` and
`growth_watch`, and `scripts/clip.py`. They all cut clips through `job.clip_source`.

**What moves.** Only `render.render_moment` moves, the ffmpeg encode that costs most of a clip's CPU. Everything
else stays in `clip_source` and runs exactly as before:
- fetching (YouTube blocks runners), transcription and moment picking;
- the growth recipe, the AI edit pass, stock footage and memes;
- titles, metadata and audio QA;
- the `Video` row, with `meta.clip_rendered`, the recipe and the opening line.

The same code records these from the same plan, so a clip saved after a remote render is saved as a local one is.

**How it travels.** `app/clipper/remote.py` opens one session per source. Its first clip dispatches one run through
the shared dispatcher (`saas.render.dispatcher.start_run`, origin `owner`), with the same targets, caps, token
failover, sealed ticket, signed per-hand-off token and monitor as customer jobs. The runner downloads the source
once, then waits on `/_render/v1/jobs/{id}/next`. For each clip it gets:
- the encoded `render_moment` arguments (`app/clipper/remote_codec.py`: plain dataclasses, nothing else can be built);
- the clipper's render settings as they were at that moment (recipe applied, no secrets or paths);
- the files the render reads: stock clips, memes, music, sting, plus the owner's sound pack and fonts, sent once.

It renders, uploads the clip and returns the plan. The clip is moved to the path a local render writes, and
`produce_clip` carries on.

**Why through the SaaS app.** The owner app's API (127.0.0.1:8000) has no login and is never exposed, and the runner
can reach only the public origin. The SaaS app's `/_render/v1` is already authenticated, rate-limited, size-checked
and behind the Cloudflare edge, so owner sessions use it. A second public endpoint would need its own auth and
tunnel. The two apps meet on this machine:
- the owner app opens the SaaS app's database (render tables only: `render_dispatches`, `render_requests`) and its
  data folder (`SAAS_DATA_DIR/_owner/<session>/`, hard links where possible);
- the SaaS app serves those files to the runner and stages what it uploads.

The SaaS app never reads or writes the owner's database or `.env`. Files a render names are sent only from
`content/`, the shared cache, the sound pack and the music folder. Anything else makes that clip render locally.

**What renders locally instead.** All of these render on the laptop:
- no runner: the backend is off on the SaaS side, every target refuses, or nobody picks the run up within
  `SAAS_GHA_PICKUP_MINUTES`;
- a run that dies;
- a clip not back within `CLIP_RENDER_WAIT_MINUTES` (45);
- a runner error.

After the first such failure, the rest of that source's clips render locally too. A `MediaError` from the runner
(ffmpeg refused the graph) is raised locally as one. `produce_clip` then retries without B-roll and memes, as it
would locally. The monitor gives up a session whose app stopped beating for 10 minutes.

**Turning it on:**
1. The SaaS app runs with `SAAS_RENDER_BACKEND=gha`, set up as above.
2. In the owner's `.env`, set `CLIP_RENDER_BACKEND=gha`.
   - `CLIP_RENDER_SAAS_ENV_FILE` points at the SaaS app's `.env.saas`. The default is `.env.saas` in this checkout.
     A relative `SAAS_DATABASE_URL` or `SAAS_DATA_DIR` is read relative to that file's folder, so the SaaS app must
     run from there, as `scripts/saas_serve.py` and the start scripts do.
   - `CLIP_RENDER_CODE_REF` is the pushed commit of the owner's checkout. The default is `SAAS_GHA_CODE_REF`.
     Runners render with that commit's code, so keep it equal to what the owner app runs.
3. Restart the owner app (`scripts/run.py --stop`, then start it).
4. The admin's Render page marks owner sessions with an "owner" chip.

Switch back with `CLIP_RENDER_BACKEND=local`.

## Day to day

- **After pulling or changing code:** push, set the new `SAAS_GHA_CODE_REF`, and restart. If
  `render/gha/render.yml` changed, run the setup script again. A ref GitHub does not have sends every job to the
  laptop (`code_ref_not_on_github`, checked hourly).
- **Settings:**
  - `SAAS_GHA_ACCOUNT_CAP`: concurrent runs per account (15).
  - `SAAS_GHA_OVERFLOW`: what happens when every account is full. `wait` (the default) keeps jobs queued, which is
    backpressure, not a failure. `local` renders them here.
  - `SAAS_GHA_PICKUP_MINUTES` (15).
  - `SAAS_GHA_RUN_TIMEOUT_MINUTES`: keep it equal to `timeout-minutes` in render.yml (150).
  - `SAAS_GHA_FAILURES_TO_DISABLE` (3) and `SAAS_GHA_DISABLE_MINUTES` (30): a target rests after 3 infrastructure
     failures in a row. A block (auth, forbidden, missing, invalid) rests it four times as long.
  - `SAAS_RENDER_PART_MB`: the upload part size (90; Cloudflare's free plan caps a request at 100 MB).
  - `SAAS_RENDER_MAX_FILE_MB`, `SAAS_RENDER_MAX_JOB_MB` and `SAAS_RENDER_MAX_FILES` bound a job's uploads.
  - `SAAS_RENDER_APP_URL` defaults to `SAAS_PUBLIC_URL` and must be the public https origin.
- **What a fallback costs:** one local render, on the laptop, of the job's already fetched source. Many
  fallbacks in a day usually mean a missing key, an unpushed ref or a disabled account. `render-status` names the
  reason.

## Switching back to local

Set `SAAS_RENDER_BACKEND=local` and restart. New jobs render on the laptop. Hand-offs already in flight still
finish, because the monitor keeps watching them and their results are still accepted. To stop those too, cancel
their runs in the render repos' Actions tabs. The monitor sees each run end without a result and renders that job
on the laptop. Nothing else needs undoing. The render repos can stay or be deleted.

## Moving to a VPS later

- **Simplest:** move the whole app (web, workers, database) to the VPS and keep `SAAS_RENDER_BACKEND=local` there.
  If the VPS's address is blocked by YouTube like GitHub's, keep the laptop for fetching and use the second way.
- **Keep the laptop as the front and use the VPS as a render node:** `render/gha/run_job.py` already runs anywhere:
  `python render/gha/run_job.py --ticket <sealed ticket> --repo <name the ticket was sealed for>`, with
  `RENDER_TICKET_KEY` and the clipper's keys in its environment. The ticket, tokens, `/_render/v1` endpoints,
  uploads, monitor fallbacks and credits are not tied to GitHub. Only two pieces are: `dispatcher._dispatch` (the
  `workflow_dispatch` call) and the monitor's run lookup. A VPS backend replaces those with a queue the VPS pulls
  from, selected by a new `SAAS_RENDER_BACKEND` value. That is not built yet.

## Known limits

- **Editor re-renders stay on the laptop.** They are one clip and fast, and their inputs (manifest, excerpt,
  assets) live there.
- **Owner clips render one after another.** The owner's queue cuts one source at a time and plans each clip (AI,
  stock, memes) on the laptop before the runner renders it. The runner idles while the laptop plans. The laptop's
  CPU is freed, but a source does not finish faster.
- **The laptop's connection carries every byte twice.** Each source goes up to a runner once, and each result
  comes back down: clips, thumbnails and the editor's bundle, whose near-lossless excerpt is often the largest
  file. Home upload speed sets how fast long sources start.
- **Stock-footage and meme searches are not cached across runs.** Each run starts with an empty cache, because
  nothing derived from a customer's video is kept on GitHub after the run. Pixabay asks API users to cache
  searches for 24 hours, and Giphy's quota is small. Many runs repeat searches the laptop would have cached. If
  either provider complains, cache searches on the app's side and send them in the spec.
- **The edge's request quota.** Every runner call passes through the app's Pages Function and Worker. A job makes
  roughly 50 to 100 of them: spec, source, a progress beat every 60 s, one or more PUTs per output file, and the
  result. That comes on top of customers' own traffic. Cloudflare's free Workers plan allows 100,000 requests a day
  across Pages Functions and Workers (check whether service-binding hops count separately). Watch the dashboard's
  usage during a launch. Workers Paid ($5/month, 10 million requests) lifts the cap.
- **GitHub's terms.** Unchanged: this is the risk the owner accepted, confined to the render account.
