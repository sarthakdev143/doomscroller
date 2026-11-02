# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A YouTube Shorts pipeline. The main path is the clipper: one long video goes in, finished 1080x1920
clips come out for review and publishing. The older path, off unless `ENABLE_SCRAPE=true`, is: scrape
Snapchat Spotlight → curate (human or auto) → transform → generate metadata → publish on a paced schedule.
Python 3.12, SQLite, no Docker/Redis required. Primary dev platform is Windows; `scripts/termux_*.sh`
target an Android/Termux deployment.

## Commands

Everything below assumes the repo venv (`venv/Scripts/python.exe` on Windows, `venv/bin/python` on POSIX).

```bash
# One-time setup
python -m venv venv
venv/Scripts/python.exe -m pip install -r requirements.txt
venv/Scripts/python.exe scripts/init_db.py

# Run everything (API :8000 + Streamlit dashboard :8501)
venv/Scripts/python.exe scripts/run.py            # foreground
venv/Scripts/python.exe scripts/run.py --daemon   # background, logs to logs/
venv/Scripts/python.exe scripts/run.py --status
venv/Scripts/python.exe scripts/run.py --stop

# Windows one-click (creates venv, installs deps, inits db, then run.py)
start.bat        # or start.ps1
stop.bat

# Tests. The fast tier is ~5s; the `slow` tier shells out to real ffmpeg (~3min).
# conftest forces USE_MOCK=true + in-memory SQLite.
venv/Scripts/python.exe -m pytest -q -m "not slow"   # fast tier
venv/Scripts/python.exe -m pytest -q                 # everything
venv/Scripts/python.exe -m pytest tests/test_selection.py::test_shape_rejects_landscape -q

# Trigger any scheduler job by id, without waiting for its interval
curl -X POST http://localhost:8000/scheduler/run/scrape

# Seed fake data (needs USE_MOCK=true)
venv/Scripts/python.exe scripts/seed.py 20

# Cut one long video or link into finished Shorts
venv/Scripts/python.exe scripts/clip.py "https://www.youtube.com/watch?v=..." --count 3

# YouTube OAuth (writes secrets/youtube_token.json; needs secrets/client_secret.json)
venv/Scripts/python.exe scripts/youtube_oauth.py
```

`ffmpeg` and `ffprobe` must be on PATH for real operation. Playwright/Chromium is **optional** —
only a fallback if the plain HTTP scrape is ever challenged. There is no linter or formatter configured.

## Architecture

### Two processes, one SQLite file

- **FastAPI (`app/main.py`, port 8000)** — REST API *and* host of the APScheduler `BackgroundScheduler`,
  started/stopped in the `lifespan` context manager. No separate worker process by default.
- **Streamlit (`dashboard/app.py`, port 8501)** — reads/writes the SQLite DB **directly** (imports
  `app.db`, `app.models`) for listing and approve/reject, but calls the **HTTP API** for scrape,
  transform, publish, recompute and scheduler control. Both patterns are in use; match the surrounding code.
- Celery (`tasks/celery_app.py`) is legacy/optional and not on the default path.

### Pipeline and status machine

`VideoStatus` (`app/models.py`) is the spine:

```
PENDING → APPROVED → TRANSFORMING → TRANSFORMED → PUBLISHING → PUBLISHED
   ↓ REJECTED                    ↘ FAILED       ↘ FAILED
```

Work lives in `tasks/pipeline.py` as plain synchronous functions (`scrape_task`, `transform_task`,
`publish_task`, `generate_metadata_for_video`, `long_to_shorts_task`). Scheduler jobs and API endpoints
both call these directly. API endpoints first try `*_task_async.delay(...)` and fall back to the sync
function in an `except` — with no Celery broker running, transforms/publishes execute **inline in the
request thread**, which is why the dashboard uses long httpx timeouts.

### Snapchat acquisition (`app/scrapers/snapchat_scraper.py`)

Off by default: nothing scrapes on a timer unless `ENABLE_SCRAPE=true`. This is the part of that path
worth understanding before changing anything.

Snapchat's public pages are a Next.js app that embeds a fully hydrated payload in
`<script id="__NEXT_DATA__">`, served **on a plain HTTP GET**. One request to `/spotlight` yields 25
stories, each carrying title, description, view/boost/comment/share counts, creator handle and display
name, duration, dimensions, detected language, SEO keywords, and a direct CDN MP4 URL. The useful paths:

```
props.pageProps.spotlightFeed.spotlightStories[]
  .story.storyId.value                              stable id
  .story.snapList[0].snapUrls.mediaUrl              direct MP4
  .metadata.videoMetadata.contentUrl                direct MP4 (preferred)
  .metadata.videoMetadata.creator.personCreator     handle + display name
  .metadata.engagementStats.*                       views/boosts/comments/shares
  .metadata.llmTitle / .llmDescription              Snapchat's own SEO copy
  .metadata.cuSignals[]                             keywords + detected language
```

Two entry points:
- **Spotlight crawl** (primary, `scrape_spotlight`) — BFS. `/spotlight` seeds it; each story id then
  acts as a cursor via `/spotlight/<id>`, which returns another 25 related stories.
- **Profile crawl** (`scrape_profile`) — `/@<handle>` gives `spotlightHighlights` (ids only, no stats)
  plus `subscriberCount`. Each id is hydrated through `/spotlight/<id>`, costing one request per video.

Snapchat mixes ints, numeric strings and `None` in the same fields and wraps many scalars in
`{"value": x}` boxes — hence the `_num`/`_text`/`_unwrap` helpers. Parsing is defensive on purpose:
`_parse_story` returns `None` rather than raising on anything unexpected.

Snapchat has no "like" counter; `likes` is stored as `boostCount + recommendCount`.

### Selection happens before download

`scrape_task` gathers metadata first, filters and ranks it while it is still free, and only then
downloads the winners. The order in `select_candidates`:

1. `content_safety_reason` — blocklist over title/description/keywords/hashtags. This is what keeps
   adult-adjacent and gambling content off an automated channel.
2. `channel_focus_reason` — language allowlist (`TARGET_LANGUAGES`) plus optional topic allow/blocklists.
   Spotlight serves six-plus languages; a channel that posts all of them gives YouTube's recommender
   nothing to learn. `POST /queue/apply-filters` re-runs safety + focus over the existing PENDING backlog
   (add `?dry_run=true` to preview), since filters change after videos are already queued. Finished clips
   are exempt there and in `auto_approve_job`: the filters read the source's description, so a sponsor line
   would silently reject a clip of the owner's own video.
3. `_shorts_shape_reason` — duration and aspect, from platform metadata.
4. `_is_viral_candidate` — for Snapchat an absolute `VIRAL_MIN_VIEWS` floor (Spotlight is already
   algorithmically filtered, so reach beats engagement rate there); other sources use rate gates.
5. Rank by `viral_score`, cap to `max_per_run`, download.

`_is_quality_short` then runs *after* download as an on-disk check via ffprobe — that the bytes are a
real, playable, vertical video rather than an error page.

`persist_scraped_items` **refreshes** stats for videos it has seen before rather than skipping them;
view counts move fast and yesterday's clip may have gone viral since.

### Scoring (`app/analytics.py`)

Four scores, all normalised to `[0, 1]`:

| score | meaning |
|-------|---------|
| `engagement_score` | weighted reaction *rate* — `(likes + 2*comments + 3*shares) / views` |
| `reach_score` | log-compressed absolute views (10k → 0.5, 1M → 0.75, 100M → 1.0) |
| `velocity_score` | engagement decayed by age (48h half-life) |
| `viral_score` | the ranking blend: 0.50 reach + 0.30 engagement + 0.20 freshness |

Age is measured from `source_published_at` (the platform's publish time) when known, falling back to
`scraped_at`. `viral_score` is what the review queue, the pipeline tab and auto-approve all rank by.

### Transform

**Framing** (`plan_transform`) — three outcomes, and the distinction matters for quality and CPU:
- **copy** — already 9:16 at target resolution. Only taken when `TRANSFORM_VARIATION` is off; otherwise
  everything is re-rendered, because a verbatim copy is the thing we are trying to avoid.
- **scale** — 9:16 but smaller than the canvas (Snapchat serves 540x960). Upscale with lanczos, *no* blur:
  a blurred backdrop is invisible behind a foreground that already fills the frame.
- **letterbox** — not 9:16, so it gets the blurred-background fill.

**Variation** (`app/transformers/variation.py`) — YouTube's reused-content policy is the main risk to an
automated republishing channel, so each output is reframed (zoom), retimed (speed), sharpened, watermarked
and end-carded rather than re-encoded verbatim. Parameters are drawn from configured ranges and seeded from
the video id, so the treatment is *varied across videos* but *deterministic per video* — a retry renders
the same output, and a surprising result is reproducible.

Two deliberate omissions, both worth preserving:
- **No intro bumper.** On Shorts the opening moment decides retention; spending it on branding costs more
  than the distinctiveness is worth. The end card is *overlaid* over the closing seconds, never appended,
  so it adds no duration.
- **Captions default off** (`CAPTION_ENABLED=false`). Spotlight clips normally arrive with the creator's
  own burned-in captions *and* Snapchat's attribution baked into the pixels; a third text layer reads as
  clutter. `_WATERMARK_POSITIONS` and the end-card `y` are all inside the middle safe band for the same
  reason — overlays in the top/bottom bands landed on top of Snapchat's branding.

**Source branding and the crop** (`app/transformers/geometry.py`) — every Spotlight clip arrives with
Snapchat's ghost logo, the word "Snapchat", and the original creator's handle burned into the pixels at the
top-left. It is universal, not occasional. Measured across the downloaded library, a **22% top crop** clears
it; 12–19% leaves legible remnants.

Cropping changes the aspect ratio, so it has to be planned *with* the framing step, not before it — the
original bug was that `plan_transform` decided framing from pre-crop dimensions, so a cropped 3:4 frame took
the no-blur path and came out letterboxed. `plan_crop()` now returns the whole chain plus the resulting
dimensions, and the transformer derives `needs_blur` from those.

| setting | effect |
|---------|--------|
| `SOURCE_CROP_TOP_PCT` / `_BOTTOM_PCT` | band to remove, % of original height (22 / 0) |
| `SOURCE_CROP_MODE` | `fill` centre-crops the width back to 9:16 (full bleed); `fit` keeps everything and lets the blur filler pad — **`fit` looks bad**, the filler surfaces inverted ghosts of the cropped band |
| `SOURCE_CROP_KEEP` | which half of the width survives `fill`. That width is discarded either way, and the branding hugs the **left** edge, so `right` removes the remnant for free |

Cost at 22% fill: canvas upscale rises from 2.00x to 2.57x. In practice output looks *better*, because the
subject stops sitting small inside dead space.

**The crop removes the creator's visible credit**, so `settings.source_crop_active` forces
`metadata.compose(require_credit=True)`, which emits an attribution block even when the handle is unknown.
Keep those two coupled — that text credit is the only attribution left once the pixels are gone. None of
this makes the content original for monetisation purposes.

Three watermark *auto-detectors* were tried and all failed; do not spend time re-deriving them:
per-row temporal activity (too coarse — a corner logo cannot move a row average), per-cell temporal
variance (the overlay is semi-transparent, so its pixels change with the content behind it), and
per-pixel brightness frequency across clips (never reliably above the bright threshold, same reason).
The position is consistent enough that a fixed percentage beats detection.

**Text rendering is the sharp edge here.** All `drawtext` strings go through `textfile=` with
`expansion=none`, never inline `text=`. An inline value has to survive ffmpeg's own filtergraph parser, and
a single apostrophe in a scraped title ("Yadav's") ends the quoted argument early and corrupts the entire
graph — backslash-escaping does *not* help, because the parser closes a quoted run at the first bare quote.
`expansion=none` additionally stops `%` being read as a strftime directive. `is_renderable()` skips text
whose script the resolved font has no glyphs for, so non-Latin titles are dropped rather than drawn as
empty boxes.

Fonts resolve through `app/transformers/fonts.py`. The historical `TRANSFORM_CAPTION_FONT` default was a
Debian DejaVu path that does not exist on Windows or macOS, and a missing font file fails the whole render,
so a non-existent configured path falls back to autodetecting a bold system font.

Because filter graphs only fail at ffmpeg's parser, `tests/test_render_integration.py` renders through the
real binary (marked `slow`). Any change to the filter chain needs to run that tier.

### Clipper (`app/clipper/`)

A separate path from the scrape pipeline: one long video or link goes in, finished 1080x1920 clips come
out. `job.clip_source` runs `ingest` -> `transcribe` -> `signals` -> `moments` -> `render` and saves `Video`
rows, `PENDING` or, with `CLIP_AUTO_QUEUE`, straight to `TRANSFORMED`. `POST /clip` and the `clip_queue` job
drive it through the `ClipJob` table, so queued work survives a restart.

- **Long videos only.** A source under `CLIP_SOURCE_MIN_SEC` (120) is refused, before download when the link
  reports a length. A reel would come out as a light re-render of the whole thing, which is the reused-content
  risk the channel must avoid.
- **Speech vs no speech.** `Transcript.is_english_speech` decides. It looks at the minutes that have words, so
  20 minutes of talk in a 2-hour video counts. Speech goes to the AI as numbered sentences and comes back as
  sentence numbers, so a clip cannot start or end mid-sentence. Everything else, including non-English speech
  for now, is ranked on measured motion, loudness and cuts, and the AI re-ranks frame strips of the best
  candidates. Non-English words are warned about, recorded in `Video.language` and held for review, even when there
  are too few for captions, because an empty language passes the channel's language filter. Without AI both paths
  fall back to rules; without a Deepgram key every video takes the no-speech path. A key Deepgram
  refuses (401, 402, 403) fails the job before anything is cut. Any other transcription failure, and 50 or more
  words too unclear or too sparse for captions, keep the clips out of the publish queue: motion cuts through a talk,
  with no captions, must not reach the channel unseen. A few stray words over music may still queue. So may a
  job with no Deepgram key, which cannot know what the audio is and warns instead. Measured ranking is relative, so
  footage too dark to see, or frozen with no sound and no scene change, is taken out first: a blank video fails
  rather than yielding the best of nothing.
- **Links can be refused.** `ingest` reports the real reason for a failed download. When YouTube refuses a link
  (sign-in wall, bot check, 403, 429) it says so and points at the file route. `COOKIES_FROM_BROWSER` is the owner's
  own choice, documented in `.env.example`. Add nothing that works around a bot challenge: the file is the fallback.
- **A file has nothing to credit.** A clip's only credit is in its description, built from the source's link and
  creator. A file has neither, so the job warns and holds its clips for review, even with `CLIP_AUTO_QUEUE`. A job
  cannot be given a credit for a file yet, and that is what would let these clips queue on their own.
- **Keyed on content** (size plus a hash of both ends), not path or mtime. `ingest` refreshes the mtime of every
  download so cleanup keeps it, and keying the transcript cache on it re-billed every retry of a link. A local file's
  `source_id` works the same way, so a moved, copied or touched file keeps its earlier clips.
- **AI fallbacks are said out loud.** A job warns when moments were picked by rules or a clip got a plain edit, and
  names the reason `ai.job_scope()` collected. `ai_used` on each clip and on the result means the AI really did
  the work. `ai.available()` only means installed, so it must never be shown as the AI being healthy. One timeout
  stops the AI for the rest of that job with one warning, because each costs minutes. Picking reads the whole
  transcript, so it gets its own longer `CLIP_AI_PICK_TIMEOUT_SEC`.
- **OpenCode is locked down on purpose** (`ai.py`). It is an agent with shell access and the user's MCP
  servers, and transcripts are untrusted text. Every call uses `--standalone` (the background service would
  ignore `OPENCODE_CONFIG_CONTENT`), all tools denied, an empty working directory, and stdin supplied or
  closed. With an inherited stdin the CLI hangs forever.
- **Time.** Pauses are cut from speech clips, so `timeline.py` maps source time to clip time for captions,
  crops and zooms. Boundaries sit on a 30fps grid so audio and video cut together.
- **The edit** (`edit.py`). Raw footage with captions reads as a clip of an interview, so each speech moment gets
  a second AI pass that drops weak sentences and places graphics on exact phrases. Stutters and filler are cut
  by rule. `render.py` then changes the framing every 1-2.4s, and `sfx.py` synthesises effects, so there is
  nothing to license. `faces.py` picks the face that moves, and never averages two people: that lands on the gap.
  Most emphasis is a `punch`: a flash, a shake and a thud, with no text. Big words over dimmed footage were tried and
  the owner rejected them, so only real numbers (`stat`) and one turning point per clip (`card`) get on-screen text.
  Those two are placed first and punches fill in around them, so a shake with no text never costs the clip a graphic.
- **B-roll** (`broll.py`). The AI names filmable search terms, and Pixabay or Pexels supplies clips, cached under
  `content/broll/` and credited in the description. It is optional at every step: no key, no results or a failed
  download just means fewer cutaways, and because spacing is decided after each lookup, a shot with no footage frees its
  slot for the next one. Lookups stop at 12 a clip, since each can cost two searches and two vision calls.
  A 429 stops further searches. Pixabay requires searches cached for 24h, and
  its key travels in the URL, so the httpx logger stays at WARNING and errors must never include the URL.
  Searches match tags rather than meaning, so `shots.py` shows the vision model the results, cropped as they will
  render, with the words spoken over them. If it rejects them all it can suggest one better search, and a search with
  nothing to judge falls back on a backup term the AI named when it chose the shot. Either way there is one retry; if
  that fails too the cutaway is dropped. If it cannot judge at all, the job stops asking and takes the first matches.
  Files are test-decoded before use, because a CDN can answer 200 with an error page, and a render that still
  fails is retried once without B-roll. A shot covers the speaker's crop, so it carries the shake itself, over a 12px margin.
  Black bars baked into a stock file are measured when it is checked and cropped off before it is framed. A bar must be
  black right across in every sampled frame, and no more than 15% of the height. Stars or a dim sky keep a dark shot's
  picture, but a band that stays truly black throughout cannot be told from a bar, so it is cropped too.
- **HDR.** Phones film it and the owner's own footage is a main source, so `probe` reports the transfer, primaries and
  matrix, and PQ and HLG get tone mapped to BT.709, assuming BT.2020 only where a file states nothing `zscale` can use.
  The map anchors on the 203 nit reference white of BT.2408, so faces and mid-tones land where an SDR grade would put
  them and only the highlights compress. A build with no `zscale` or `tonemap` puts a warning on the
  job and renders as before, which looks washed out. Every frame's height is evened on the way in, because VP9 and AV1
  can store an odd one in 4:2:0 and `zscale` refuses it. A clip whose map `zscale` still refuses is rendered again
  without one, with a warning, and that comes before blaming its B-roll. Links prefer a platform's own SDR copy, since
  its grade beats a generic map and rendering costs 3-4x less, but only at 720p or better, and that can still pick 720p
  over 1080p HDR.
  Tested on synthetic grades only; no real phone footage has been through it.
- **Tidying speech is conservative.** A rule that removes words changes what someone said, so `droppable_indices`
  errs towards keeping them: "money. Money", "50 50" and "As you know, ..." all stay.
- **Audio order.** The voice is levelled first and effects mixed on top. Mixing first lets the effects drown a quiet
  recording. The finished mix then fades out over the last 0.15s, or 0.5s on a visual clip, which has no sentence to end
  on. A speech clip's last kept word gets up to 0.3s of room first. It stops before the next shot, though no word loses
  its 0.1s tail, and at the next transcript word's lead-in, since a word is audible before its transcribed start. On real
  transcripts that word usually starts at once, so the fade shrinks to the room there is, down to 30ms, rather than fade
  the word.
- **Graphics.** ASS captions via libass rather than `drawtext`: the text lives outside the filter graph, so
  an apostrophe cannot break it. Run ffmpeg from a temp dir with relative names, for the same reason.
  Captions stop while a card is up: it fills the screen in the highlight's yellow, and its text can reach the caption band.
  They also shrink to stay 120px from each edge, so the Shorts buttons down the right do not cover the last letters.
- **Finished means finished.** `transform_task` short-circuits on `meta.clip_rendered`. Without that, approving
  a clip would re-render it through the crop and variation built for scraped sources. `transform_job` selects
  approved clips even though they already have a `transformed_path`, or they would stall at APPROVED.
- **More clips.** `count` means new clips. Footage earlier clips of the source used is excluded before picking, so
  asking again gives the next ones rather than the same ones. A rejected clip only excludes cuts no better than
  itself: motion, then speech by rules, then speech the AI really picked and edited. So the AI may re-cut footage of
  a rejected clip it did not fully make, though not the same clip, and the rules move on to other footage. A new cut
  of rejected footage waits for review even with `CLIP_AUTO_QUEUE`, because that footage was turned down once. A job
  that was stopped and run again finds its own clips through `meta.clip_job` and only makes what it still owes. A job
  that made nothing is a failure, never a quiet success. `result` carries `asked`, `made`, `earlier` and `more_possible`, which comes
  from what is really left (sentences that can still fit a clip, or unblocked windows) rather than from how many
  the picker returned, because the AI picking two of five does not mean the video is used up.
- **A re-run never undoes a decision.** Rejected, approved, queued and published rows are left alone, and so is an
  interrupted upload, which may already be live. So is an unreviewed `PENDING` row: it keeps its file and its place in
  review, and blocks its footage. Only other `FAILED` rows and clips whose file was lost re-render, and a restored clip
  keeps its status, so `CLIP_AUTO_QUEUE` cannot promote it. A moment that overlaps an earlier clip of the same source,
  including an interrupted upload, is skipped rather than posted twice. Files are written to `.tmp.mp4` and moved into
  place, so a live row never points at a half-written clip.
- **Stopping is not failing.** `Interrupted` (ffmpeg exit 255 or SIGTERM/SIGINT) puts the job back in the queue,
  up to `_MAX_ATTEMPTS`. It is deliberately not a `MediaError`.
- **Retry.** `job.retry_job` puts a failed job back in the queue, or a done one that hit an error after making some
  clips, with its attempts reset. It only makes what the job still owes. There is no API route for it yet.
- **The picture sets the length.** `probe` uses the video stream's duration when audio runs longer, and skips cover
  art. It also reports display width, so non-square pixels are handled. ffmpeg always gets a finite progress-bar
  source and no stdin: an endless source hangs forever on a moment with no frames, and stdin reads as key presses.
- **Disk.** Free space is checked before a download and before each clip (`CLIP_MIN_FREE_MB`), so a job stops with
  a plain message rather than a raw ffmpeg error after paying for AI edits. Clips already made are kept. If the
  database itself cannot be written, the queue logs it and returns; a row left `running` is picked up by the next run.
- **Cleanup.** `content/long/` and transcripts have no rows, so they age out with `SOURCE_VIDEO_MAX_AGE_DAYS`
  rather than the 6h orphan rule, and are left alone while any `ClipJob` is queued or running. Deleting one early
  costs a repeat download and a repeat Deepgram call. The copy under `content/transcripts/` stays for 90 days, so more
  clips after the download has aged out need not pay again, but only if the new download has the same bytes.
- Changes to the filter graph need the `slow` tier in `tests/test_clipper_render.py`.

### Metadata (`app/metadata.py`)

Sources, in priority order: **platform** (Snapchat's own `llmTitle`/`llmDescription`/keywords — already
SEO-written, in the source language, free) → **llm** (the `z-ai` CLI, only if that binary is on PATH) →
**fallback** (rule-based). Whichever wins, everything goes through `compose()`, which enforces YouTube's
limits (100-char title, 5000-char description, 15 tags / ~500 chars), builds hashtags, and appends a
creator credit with a link back. `z-ai` is usually absent — that is fine, the platform path covers
Spotlight. `GET /stats` reports `llm_metadata` so you can see which path is live.

### Pluggable backends

Each of `app/scrapers/`, `app/transformers/`, `app/publishers/` has a `base.py` interface,
implementations, and a factory in `__init__.py`. `get_scraper()` returns `MockScraper` under
`USE_MOCK`, else `SnapchatScraper` (or `YtDlpScraper` for non-Snapchat platforms).
`get_publisher()` returns `MockPublisher` only under `USE_MOCK`. Otherwise it is `YouTubePublisher`, which never
fakes success: a missing or unusable token raises its clear error and rolls the video back to `TRANSFORMED`. Only
`scripts/youtube_oauth.py` opens a browser, because in the server one would wait forever in a request or job thread.
In mock mode `publish_task` takes only `meta.mock` rows, because a fake upload would leave a real video stuck at
`PUBLISHED`.

### Scheduler jobs (`app/scheduler.py`)

Job ids are the contract for `POST /scheduler/run/{job_id}` and the dashboard sidebar:

| id | interval | notes |
|----|----------|-------|
| `scrape` | `SCRAPE_INTERVAL_HOURS` | only registered when `ENABLE_SCRAPE=true`; loops up to 5 batches until `SCRAPE_TARGET_PENDING` pending exist |
| `discovery` | `DISCOVERY_INTERVAL_HOURS` | only registered when `ENABLE_SCRAPE=true` and `AUTO_DISCOVERY=true` |
| `auto_approve` | 15 min | only registered when `ENABLE_SCRAPE=true`; no-ops unless `AUTO_APPROVE=true`; honours the veto window; leaves every rendered clip for a person |
| `transform` | 1 h | batches 3 APPROVED videos |
| `publish` | `24 / UPLOADS_PER_DAY` h | only registered when `ENABLE_PUBLISH=true`; no-ops unless `AUTO_PUBLISH=true` |
| `clip_queue` | 5 min | cuts queued long videos into clips, one at a time |
| `cleanup` | 24 h | deletes source files of PUBLISHED/REJECTED videos older than `SOURCE_VIDEO_MAX_AGE_DAYS` |
| `recompute` | 1 h | refreshes all four scores |
| `analytics_pull` | 6 h | pulls YouTube stats, boosts creator scores |

Every job returns a dict and swallows its own exceptions (returning `{"error": ...}`) so one failure
never kills the scheduler.

**Nothing posts by itself by default.** `ENABLE_SCRAPE`, `AUTO_APPROVE`, `AUTO_PUBLISH` and `AUTO_DISCOVERY`
all default to false, because `publish_job` uploads the oldest TRANSFORMED row whatever its source, and
connecting YouTube must not start posting other people's reels. `_on_timer()` is the one place that decides
what may fire by itself: `_make_scheduler` and catch-up both read it, so a switched-off job is neither
registered nor reported overdue. Every id stays in `JOB_FUNCTIONS` and can still be run by hand.

### Observability and durability

| endpoint | purpose |
|----------|---------|
| `GET /scheduler/history` | recent job runs (timing, result, ok) plus per-job run/failure counts |
| `GET /scheduler/overdue` | jobs whose last success is older than their interval |
| `GET /storage` | disk used under `content/`, including orphaned files |
| `POST /storage/cleanup` | reclaim now instead of waiting for the daily job |

**Sleep drops work.** APScheduler discards a fire it missed by more than `misfire_grace_time` rather than
running it late, so a suspended laptop silently skips jobs — observed missing cleanup by 10h49m. The grace
is now 6h, and `schedule_catchup()` runs at startup: it reads the last successful run per job from the
history file and queues anything overdue (staggered, and only if less than 48h late, beyond which the work
is stale).

**Cleanup reclaims three things**, only the first of which the original handled: source files of finished
videos past `SOURCE_VIDEO_MAX_AGE_DAYS`, transformed outputs of published videos (never deleted before, and
the larger files), and **orphans** — files on disk no row references, which a row-driven cleanup can never
see. Orphans need a 6h grace so an in-flight download is never deleted, and files whose name starts with
`_` are internal scaffolding (the mock master clip) and exempt. `cleanup_job(dry_run=True)` reports without
deleting. A real video at `PUBLISHED` with a `MOCK_` id is also exempt: the old default faked it there, so it never
reached YouTube, and for a clip that file is the only copy.

### Database

SQLite at the repo root. `init_db()` runs `create_all` and then `_sqlite_add_missing_columns()`, an
**additive auto-migration**: it diffs the models against the file, `ALTER TABLE ... ADD COLUMN`s
anything missing, and backfills the model's declared default so existing rows do not come back `NULL`
(comparing `NULL` to a float raises). Adding a field to a model is therefore safe. Dropping or retyping
a column is not handled and still needs manual work.

### Configuration

`app/config.py` exposes a single `lru_cache`d `settings` object. List-valued settings
(`TARGET_HANDLES`, `TARGET_HASHTAGS`, `ENABLED_PLATFORMS`, `YOUTUBE_DEFAULT_TAGS`) are stored as **JSON
strings** and read through `*_list` properties — add new list settings the same way.
`POST /config/publish` mutates `settings` in memory *and* rewrites `.env` with regex, then calls
`scheduler.reschedule_publish()`. That mutation is per-process: the Streamlit process keeps its own
`settings` loaded at its own startup.

## Gotchas

- **Two quota caps.** `MAX_UPLOADS_PER_DAY` is the hard cap persisted in the `QuotaUsage` table and
  checked by `publish_task`; `UPLOADS_PER_DAY` is a soft daily pace enforced by `publish_job` counting
  today's PUBLISHED rows. Publishing also applies `UPLOAD_JITTER_MINUTES` of spread.
- **Publish failures are classified.** `_is_retryable_publish_error` decides whether a failure rolls the
  video back to `TRANSFORMED` (missing OAuth token, quota, network — it will publish once fixed) or
  marks it `FAILED` (a real problem with the content). Do not collapse this back into one branch: a
  missing credential must never permanently kill a video.
- **A stopped upload goes to `FAILED`.** A stop during an upload leaves the row at `PUBLISHING`, and no route or job
  takes it from there, so the FastAPI lifespan moves it on. `FAILED` and not `TRANSFORMED`, because the upload may have
  finished and `publish_job` would post it again unattended. Retry goes through `transform_task`, which short-circuits
  for clips. `FAILED` alone does not hold it, because a clip re-run renders failed rows again and a resumed job needs
  nobody to start it, so the row also carries `meta.upload_interrupted` (read it through `Video.upload_interrupted`).
  Only Retry clears that.
- **Fake rows are marked, not named.** `MockScraper` stores rows under a real platform's name (`source="snapchat"`)
  with made-up stats, a real celebrity's handle and a high `viral_score`, so `meta.mock` is the only reliable tell.
  Read it through `Video.is_mock`, which counts only the JSON `true` that scraper writes. With `USE_MOCK` off,
  `publish_task` and `transform_task` refuse them and the FastAPI lifespan rejects any left over, before the
  scheduler starts. The refusal rejects as well, because the jobs take rows oldest first, and a row left in place
  would hold up the real ones behind it. The one exception is a fake row with a real YouTube id: it stays
  `PUBLISHED` and logs a warning at each start, because it is live on the channel and rejecting it would hide the
  link. `_ensure_mock_input` (a black clip for a row with no source) and the plain copy in `transform_task` are for
  fake rows only, or a real row could upload as a black screen or with no render. A clip starts with fresh metadata, so the clipper has to carry the marker:
  `clip_existing_video` refuses a fake source outside mock mode, and inside it `_save_clip` marks the clip.
- **Windows process control.** `os.killpg`/`os.getpgid` do not exist on Windows, and `os.kill(pid, 0)`
  there *terminates* rather than probes. `scripts/run.py` therefore branches on `os.name` and uses
  `tasklist`/`taskkill` on Windows. Keep that split if you touch it.
- **Every scheduled job must go through `scheduler.instrumented()`.** It times the run, logs it, and
  appends a line to `logs/job_history.jsonl`. The previous code had a `_run_job` wrapper that
  `_make_scheduler` never used — it registered the raw functions — so no history was ever written and a
  full day of operation produced 57 log lines. `test_every_registered_job_is_wrapped_when_scheduled`
  guards against that regressing. `configure_logging()` likewise must be called once per process (it is,
  from the FastAPI lifespan and the dashboard's cached init); without it the root logger sits at WARNING
  and all app-level INFO is silently dropped.
- **`dashboard/app.py` starts with a sys.path/`sys.modules` fixup** so the `dashboard/` directory does
  not shadow the `app` package. `dashboard/_launch.py` is the cleaner entry point, but `scripts/run.py`
  launches `dashboard/app.py` directly — keep the fixup if you edit the top of that file.
- **Spotlight sources carry burned-in branding.** The CDN serves the "SpotlightSharing" asset variant,
  with Snapchat's ghost logo and the original creator's handle rendered into the pixels at the top-left.
  The 22% crop removes it, but overlay positions (`_WATERMARK_POSITIONS`, the end-card `y`) still assume
  the middle safe band, because the crop is a setting that can be turned off. Removing a watermark does
  not make content original — factor that into any judgement about monetisation review.
- Files under `content/`, `secrets/`, `logs/` and `doomscroller.db` are gitignored runtime state.
