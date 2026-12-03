# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

An autonomous YouTube Shorts pipeline: scrape Snapchat Spotlight → curate (human or auto) →
transform to 1080x1920 → generate YouTube metadata → publish on a paced schedule.
Python 3.12, SQLite, no Docker/Redis required. Primary dev platform is Windows; `scripts/termux_*.sh`
target an Android/Termux deployment.

## Commands

Everything below assumes the repo venv (`venv/Scripts/python.exe` on Windows, `venv/bin/python` on POSIX).

```bash
# One-time setup & preflight check
python -m venv venv
venv/Scripts/python.exe -m pip install -r requirements.txt
venv/Scripts/python.exe scripts/doctor.py --fix     # offline preflight: bootstraps dirs, .env + REVIEW_TOKEN & SQLite DB (--json supported)
venv/Scripts/python.exe scripts/init_db.py
venv/Scripts/python.exe scripts/final_audit.py --offline

# Run everything via unified slim runner (API :8000 + Control Panel :8600 + scheduler)
# Auto-creates .env from .env.example and generates REVIEW_TOKEN if missing!
venv/Scripts/python.exe scripts/run.py              # foreground
venv/Scripts/python.exe scripts/run.py --daemon     # background, logs to logs/
venv/Scripts/python.exe scripts/run.py --ensure     # idempotent watchdog check
venv/Scripts/python.exe scripts/run.py --panel-url  # print local ?key= unlock link
venv/Scripts/python.exe scripts/run.py --status
venv/Scripts/python.exe scripts/run.py --stop

# Windows one-click & scheduled watchdog
start.bat        # or start.ps1 (opens unlocked Control Panel in browser)
stop.bat         # or stop.ps1
powershell -ExecutionPolicy Bypass -File scripts\windows_autostart.ps1 install

# Tests. The fast tier is ~5s; the `slow` tier shells out to real ffmpeg (~3min).
# conftest forces USE_MOCK=true + in-memory SQLite.
venv/Scripts/python.exe -m pytest -q -m "not slow"   # fast tier
venv/Scripts/python.exe -m pytest -q                 # everything
venv/Scripts/python.exe -m pytest tests/test_selection.py::test_shape_rejects_landscape -q

# Trigger any scheduler job by id, without waiting for its interval
curl -X POST http://localhost:8000/scheduler/run/scrape

# Seed fake data (mock mode only)
venv/Scripts/python.exe scripts/seed.py 20

# Cut one long video or link into finished Shorts (or inspect queued jobs)
venv/Scripts/python.exe scripts/clip.py "https://www.youtube.com/watch?v=..." --count 3 --channel tech
venv/Scripts/python.exe scripts/clip.py "https://www.youtube.com/watch?v=..." --mine --queue
venv/Scripts/python.exe scripts/clip.py --jobs --json
venv/Scripts/python.exe scripts/clip.py --inbox                  # clip new videos in content/inbox/ (--enqueue to queue instead)
venv/Scripts/python.exe scripts/clip.py --batch links.txt        # one link/path per line; blank lines and # comments skipped
venv/Scripts/python.exe scripts/clip.py --retry <JOB_ID>
venv/Scripts/python.exe scripts/clip.py --clear-finished --json  # soft-dismiss finished jobs (rows stay, so inbox files are never re-cut)

# YouTube OAuth (writes secrets/youtube_token.json; needs secrets/client_secret.json; steps in README.md)
venv/Scripts/python.exe scripts/youtube_oauth.py
venv/Scripts/python.exe scripts/youtube_oauth.py --status --channel tech --json

# Growth loop: can it run, and what has it learned? (add --channel/-c <slug> and/or --json)
venv/Scripts/python.exe scripts/growth.py status   # quick snapshot: stock, pauses/blocks, next post (default)
venv/Scripts/python.exe scripts/growth.py doctor   # live: asks Google and reads feeds; --offline skips that
venv/Scripts/python.exe scripts/growth.py report
venv/Scripts/python.exe scripts/growth.py report --markdown --out weekly.md   # Markdown digest (`report --json` still works)
venv/Scripts/python.exe scripts/growth.py notify-test                         # ntfy/Telegram delivery check
venv/Scripts/python.exe scripts/growth.py pause tech   # pause posting on a channel (supply & learning continue)
venv/Scripts/python.exe scripts/growth.py resume   # post again after a pause; `resume <slug>` for one channel
venv/Scripts/python.exe scripts/growth.py unblock  # list takedown blocks; with a name, lift one
venv/Scripts/python.exe scripts/growth.py reload   # re-read channels.json into the running loop

# Channels: add, switch on or off, change feeds, and export/import/clone without hand-editing channels.json
venv/Scripts/python.exe scripts/channels.py                       # every channel and its next setup step
venv/Scripts/python.exe scripts/channels.py add tech --name "Tech" --feed https://www.youtube.com/@mkbhd
venv/Scripts/python.exe scripts/channels.py connect tech          # sign in, check with Google, switch on
venv/Scripts/python.exe scripts/channels.py set tech --uploads 4  # also --name --niche --brand --timezone --require-approval/--no-require-approval --auto-approve-score --cadence-backstop/--no-cadence-backstop
venv/Scripts/python.exe scripts/channels.py export --out channels_backup.json   # sanitized snapshot (never OAuth tokens)
venv/Scripts/python.exe scripts/channels.py import channels_backup.json --dry-run
venv/Scripts/python.exe scripts/channels.py clone tech tech-clips --name "Tech Clips"
```

`ffmpeg` and `ffprobe` must be on PATH for real operation. Playwright/Chromium is **optional** —
only a fallback if the plain HTTP scrape is ever challenged, and it is not in `requirements.txt`
(`pip install playwright && playwright install chromium` to enable it). GitHub Actions CI (`.github/workflows/ci.yml`) runs `node --check` on `app.review_ui.PAGE`, `scripts/final_audit.py --offline`, and `pytest -q -m "not slow"` across Ubuntu and Windows; contributor rules and hard invariants are summarized in `CONTRIBUTING.md`.

## SaaS (`saas/`, `edge/`, `edge-app/`)

The clipper is also sold as a multi-tenant SaaS ("doomscroller"). Ownership, interfaces and rules live in
`docs/saas/CONTRACT.md`; costs and pricing in `docs/saas/costs-and-pricing.md`; MCP setup in `docs/saas/MCP.md`;
the go-live order, with verification and rollback per step, in `docs/saas/go-live.md`.

Two origins, both free Cloudflare Pages projects, and they never share one: the site loads Google Analytics and
Clarity, and a script on the app's origin could act as the signed-in user.
- **Marketing site + waitlist, https://doomscroller-studio.pages.dev** (`edge/`): `scripts/saas_export_static.py`
  renders `saas/web/templates` to static `edge/public/` (no app pages or app-only assets; links into the app name the
  app origin), and `edge/functions/` (Pages Functions + D1) serve `/api/waitlist`, `/api/waitlist/me` and a
  Basic-auth `/waitlist-admin/`. It has no binding to the app: app pages there 302 to the app origin, app API paths
  answer 404 `moved` (`edge/functions/_lib/app.js`). Deploy: `scripts/deploy_site.ps1`. Tests: `cd edge && npm test`.
  The export's search layer (`saas/web/seo.py`) reads the pages it just rendered: JSON-LD on every indexable page
  (FAQPage from the `<details>` under `data-track-section="faq"`; an Offer only for a price the page shows), and
  robots.txt (AI crawlers named), sitemap.xml, `llms.txt` and `llms-full.txt`. A page added to `PAGES` is listed in all
  of them unless its head says noindex; never hand-write those files.
- **The app's origin, https://doomscroller-app.pages.dev** (`edge-app/pages/`; the name is set once, in
  `edge-app/app-origin.json`): one Function hands every path to the Worker in `edge-app/` (no public URL), which
  signs the request and reaches the laptop through Workers VPC and `cloudflared`, except the site's own pages (302 to
  the site) and `/api/waitlist*` (404). The Worker also relays Buy Me a Coffee webhooks through D1.
  `SAAS_PUBLIC_URL` is this origin, and `SAAS_SITE_URL` the site's. Tests: `cd edge-app && npm test`.
- **Product app** (`saas.main:app`, :8700, its own DB and `SAAS_*` settings from `.env.saas`; never the owner's
  `.env` or `doomscroller.db`): auth, credits ledger (Buy Me a Coffee webhooks), jobs + worker, publish packages,
  brand kit, `/api/v1`, MCP at `/mcp`. It renders through `app.clipper.standalone.clip_to_directory`, and a
  job with `options.output = "highlights"` (one 16:9 video with chapters from one link or several) through
  `app.longform.highlights.highlights_to_directory`: the clipper's pickers, the long-form renderer
  (`format_kind="highlights"`: no cold open, no voice-over, chapter titles as lower-thirds). Design and billing in
  `docs/saas/highlights.md`.
  Run: `.venv-saas/Scripts/python.exe scripts/saas_serve.py --workers 1`; tests:
  `.venv-saas/Scripts/python.exe -m pytest tests/saas -q -m "not slow"` (separate venv: `requirements-saas.txt`).
- **Customer renders on GitHub Actions: the owner's decision (2026-11-30), temporary until a VPS.** GitHub's terms
  forbid Actions as compute unrelated to the repo's software. The owner accepted the risk to a separate render
  account so that a viral launch does not land on his laptop. `SAAS_RENDER_BACKEND=gha` (default `local`, `saas/render/`,
  docs/saas/gha-render.md). Safeguards, keep all of them:
  - Runs happen only in render repos on that other account, never in this repo's `.github/workflows/`. The kit
    lives in `render/gha/`.
  - The laptop still fetches every link, because YouTube blocks runner addresses. Runners only render.
  - Every failed hand-off falls back to a local render, never a failed job or a second charge.
  - Dispatch inputs carry only a ticket sealed per repo. Runner logs print stages, percentages and sizes only. No
    artifacts.

## Architecture

### Single unified slim process (`scripts/serve_slim.py`), one SQLite file

- **Private FastAPI API (`app/main.py`, `127.0.0.1:8000`)** — internal REST API *and* host of the APScheduler `BackgroundScheduler`, started/stopped in the `lifespan` context manager. Never exposed to the public internet.
- **Authenticated Control Panel (`app/review.py` + `app/review_ui.py`, `127.0.0.1:8600`)** — mobile-first & desktop-responsive dark-mode PWA gated by `REVIEW_TOKEN` (`?key=` -> `HttpOnly` cookie). Kept as a thin HTTP shell delegating to `app/growth/approval.py`, `app/growth/channels.py`, `app/growth/controls.py`, `app/clipper/job.py`, and `app/scheduler.py`. On Windows `serve_slim.py` supervises a `cloudflared` quick tunnel pointing strictly at port `8600` by default (the owner's phone review link); `DOOMSCROLLER_EMBED_TUNNEL=0` turns it off, `=1` turns it on elsewhere. The panel's only gate is the `REVIEW_TOKEN` (32+ random chars, constant-time compare), so keep it long.
- **Low-overhead resource profile (`app/winproc.py`)** — runs at `BELOW_NORMAL_PRIORITY_CLASS` on Windows with `CREATE_NO_WINDOW` and `stdin=DEVNULL` on every background subprocess (`ffmpeg`, `ffprobe`, `yt-dlp`, `opencode`, `claude`, `z-ai`, `earshot`, `cloudflared`), SQLite WAL mode with bounded cache, and lazy heavy imports (`numpy` is never imported at idle server startup; `cv2` is not used in `shots.py`).

### Pipeline and status machine

`VideoStatus` (`app/models.py`) is the spine:

```
PENDING → APPROVED → TRANSFORMING → TRANSFORMED → PUBLISHING → PUBLISHED
   ↓ REJECTED                    ↘ FAILED       ↘ FAILED
```

Work lives in `tasks/pipeline.py` as plain synchronous functions (`scrape_task`, `transform_task`,
`publish_task`, `generate_metadata_for_video`, `long_to_shorts_task`). Scheduler jobs and API endpoints
call these directly (heavy actions triggered from the Control Panel run in background daemon threads via
`app/growth/controls.py` or `app/clipper/job.py` `ClipJob` queue worker).

### Snapchat acquisition (`app/scrapers/snapchat_scraper.py`)

This is the part worth understanding before changing anything.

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
   (add `?dry_run=true` to preview), since filters change after videos are already queued.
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

**Devanagari (Hindi) is script-aware** (`fonts.py`). `dominant_script()` detects Devanagari text;
`resolve_font(configured, text)` returns a Devanagari font for it (if one is installed — `apt install
fonts-noto-core` brings Noto Sans/Serif Devanagari), and the clipper resolves the font from each clip's own
text so its captions and overlays use it. So a Hindi creator's title/credit renders instead of being
dropped.

**The language registry (2026-12-01): `app/clipper/languages.py`** is the one list of languages the clipper
clips from speech (44: English, Hindi, 12 more Indian languages, 30 world languages; the 14 added on 2026-12-02 are
those with Whisper large-v3 FLEURS WER under 15%, sources and exclusions in its docstring; Urdu and Arabic, right to
left, added 2026-12-03; Chinese, Japanese and Korean added 2026-12-03), read by every surface: STT
routing (`Language.stt`, best first: Sarvam → Deepgram → Whisper → local Whisper for Indian languages, Whisper →
Deepgram → local Whisper elsewhere, Hindi Sarvam-only; `transcribe.transcribe` tries a known language's routes told
the language, else detects and re-routes to a better-ranked engine; every route failing raises `TranscribeError` so
the job says so; local Whisper is faster-whisper on the render runners' CPU, `whisper_stt.transcribe(local=True)`,
on only with `CLIP_LOCAL_STT_MODEL` and `requirements-local-stt.txt`, capped at 40 min per source, proven for no
language so always line captions), the caption font per script (`fonts.SCRIPTS`, bundled OFL Noto
Sans Bold faces in `app/clipper/fonts/`; libass is handed the one font the clip's text needs), the AI's writing
language (`moments._speech_prompt`), Indic B-roll glosses (`edit._native`), hashtags (`languages.hashtag`), the SaaS
API/MCP `language` field and new-job picker, job/clip/editor language fields, the render capability keys
(`language_<code>`) and the site's language count (`redesign.language_facts`). Word-by-word captions only where a
route's timings are proven for the language (`Language.proven`: English, Hindi); the rest get the hook and summary
lines until the hand-run `stt-eval` workflow (`scripts/stt_eval.py --language <code>`, FLEURS; spends the shared
quotas, never on push) proves a route, and the job gets one plain note (`languages.caption_note`). Gemini was
considered as STT and rejected: no word timings.
CJK (2026-12-03): Chinese (`zh`, Simplified; YouTube `zh-Hans` via `Language.youtube`), Japanese and Korean, Whisper →
Deepgram (Whisper's FLEURS CER 7.7/4.9/3.1 times characters per word is a WER of at most 13.0/8.8/9.3; Thai, 8.4 CER
but up to 32.9 WER, is left out), Whisper prompted in Simplified Chinese (`whisper_stt.PROMPTS`). Scripts `han`,
`kana` (Japanese kanji count with its kana in `dominant_script`) and `hangul` share one bundled face,
`NotoSansCJK-Bold.otf` (Noto Sans CJK SC cut to GB 2312 + JIS X 0208 + all Hangul, 5.8 MB; `fonts.cjk_covered` refuses
any other Han/kana so nothing draws as an empty box); `build_ass` writes `Language: ja` for text with kana so libass
draws Japanese glyph forms. Lines are measured in columns (`visual_len`: wide characters count two) and Chinese and
Japanese break only between the engine's words or after a clause mark (`captions.caption_tokens`, `join_words` adds
no space between them); their hooks are 2-12 characters (`moments.hook_is_complete`). Whisper's CJK words take their
punctuation from the segment text; 。！？ end sentences. Proof: `tests/test_cjk_captions.py` (slow, real libass: the
libass log shows no glyph fell back to another font).
Right to left (2026-12-03): Urdu (Sarvam `ur-IN` → Deepgram; Whisper's FLEURS WER 20.6 is no route) and Arabic
(Whisper 9.6), both drawn with the bundled Noto Sans Arabic Bold; every ASS style has Encoding -1 so libass takes
each line's direction from its first letter (fribidi orders, HarfBuzz joins); text stays in spoken order. Speech
detected as Urdu is transcribed as Hindi (`languages.heard`): Urdu captions only when the job asks for Urdu. Persian
(29.4) and Hebrew (26.1) are left out. Proof: `tests/test_rtl_captions.py` (slow, real libass).

**Translated captions (2026-12-02): `app/clipper/translate.py`.** A SaaS job's `caption_languages` (up to 3 registry
codes) makes each Short again in each language, in every frame: one AI call per clip translates its caption lines
(the edit's words grouped into short lines on the source clock), hook, graphics, title, description and hashtags; the
renderer draws each translated line whole, in the clip's caption look and its script's font, for exactly as long as
its speech plays (`render.phrase_cues`, `captions._phrase_events`), never word by word. A language not translated
completely is left out of that clip with one note, never a failed job or a half-translated Short. Each version is a
clip row (`primary_id`, `language`), billed like extra frames (not at all), re-rendered with every edit
(`rerender_clip(caption_language=)` from the manifest's `translations`).

**Hindi word captions (2026-11-30).** Sarvam `saaras:v4` now returns per-word timestamps; when every window of a source has usable word timings, Hindi clips get the same word captions, word cuts and sentence-based edit as English (a danda followed by a pause ends a sentence). If any window lacks them, the clip keeps the phrase-timed behaviour described below (hook and summary lines, no word captions). The job log says "with their own timings" or "timed by the phrase". Caption looks are data in `app/clipper/caption_styles.py` (Bold default, Minimal, Karaoke, Pop, Boxed, Two-tone), chosen per job (`caption_style`).

**Hindi speech is captioned by Sarvam** (`app/clipper/sarvam.py`), with Deepgram still the English
captioner. When Deepgram detects Hindi (`detected_language` starts with `hi`) but can't caption it, and
`SARVAM_API_KEY` is set, the same extracted 16kHz audio is sent to Sarvam. Sarvam's REST STT is meant for
audio under 30s and returns only chunk-level timestamps, so `sarvam.transcribe` cuts the audio into ≤25s
windows, calls per window, offsets each window's timestamps back onto the source clock, and splits each
phrase chunk into evenly-spaced `Word`s — so the rest of the speech path (sentence picking, caption timing)
runs unchanged, if a little coarser than Deepgram's per-word timing. `Transcript.engine == "sarvam"` and
`is_hindi_speech` gate it; the clip's `language` becomes `hi`. In the owner's pipeline (`job.py`) **only Hindi**
is captioned this way; other Indic speech stays on the motion path there.
Fail-safe throughout: no key, a bad window, or any API error returns `None` and the clip falls back to the
motion path exactly as before. A Hindi channel also needs `hi` in `TARGET_LANGUAGES`, or the clip gate
(`channel_focus_reason`) rejects it. The key rides the `api-subscription-key` header, never a URL. Caption
sync on real Hindi audio is only as good as Sarvam's chunk timings — the owner-review gate is the backstop.

Fonts resolve through `app/transformers/fonts.py`. The historical `TRANSFORM_CAPTION_FONT` default was a
Debian DejaVu path that does not exist on Windows or macOS, and a missing font file fails the whole render,
so a non-existent configured path falls back to autodetecting a bold system font.

Because filter graphs only fail at ffmpeg's parser, `tests/test_render_integration.py` renders through the
real binary (marked `slow`). Any change to the filter chain needs to run that tier. `tests/test_slow_integration_audit.py`
adds real-ffmpeg edge cases (odd dimensions, rotated phone footage, apostrophe/unicode paths, speed vs audio sync) plus fast
probe unit tests.

**Probing sees the displayed frame, and never degrades silently.** `_probe_dims` swaps width/height for streams tagged
rotated 90/270 (display-matrix side data or the legacy `rotate` tag), because ffmpeg autorotates and the crop plan must match
the frame the filters receive; otherwise a portrait phone clip stored as landscape pixels fails the `crop=` filter. Every
probe goes through `_run_probe`: a timeout is retried once with a 90s budget and then raises, because treating a slow ffprobe
on a loaded laptop as "no audio" or "no crop" ships a muted or still-branded Short. A corrupt file still degrades quietly,
since the render itself then fails loudly.

### Clipper (`app/clipper/`)

A separate path from the scrape pipeline: one long video or link goes in, finished 1080x1920 clips come
out. `job.clip_source` runs `ingest` -> `transcribe` -> `signals` -> `moments` -> `render` and saves `Video`
rows, `PENDING` or, with `CLIP_AUTO_QUEUE`, straight to `TRANSFORMED`. `POST /clip` and the `clip_queue` job
drive it through the `ClipJob` table, so queued work survives a restart.

- **Speech vs no speech.** `Transcript.is_english_speech` decides. Speech goes to the AI as numbered sentences
  and comes back as sentence numbers, so a clip cannot start or end mid-sentence. Everything else, including
  non-English speech for now, is ranked on measured motion, loudness and cuts, and the AI re-ranks frame
  strips of the best candidates. Without AI both paths fall back to rules; without a Deepgram key every video
  takes the no-speech path.
- **A sentence is only as good as the transcript's punctuation** (`moments.build_sentences`). Runs longer than 40
  words are split by a cap; such a split is marked `Sentence.forced`, and ranges widen, shrink, grow and trim only by
  whole sentences, so a cap split is never a clip edge. Whisper writes "circle. and as..." (a period before a lowercase
  word): with a pause of 0.3s or more after it, that is a sentence end, not an abbreviation; missing it once merged two
  sentences and a NASA clip ended on "...about the properties". In a sparsely punctuated transcript (under one mark per
  40 words) or one punctuated mostly by Hindi danda, which is not yet read as a sentence end, cap splits still act as
  edges (`is_punctuated`).
- **Yield is asked for, not just filtered** (`moments.pick_speech`). One ask was not enough: the AI's list often holds
  two takes on one story, the dedupe keeps one, and the sentences the other covered were never offered again (Eye on
  Neptune cut 1 of its 2 possible clips that way). While fewer than `count` are found and an unused run of sentences in
  one passage holds `min_sec` of speech (`_room_left`), the AI is asked again, at most twice, with the taken sentences
  named; floor, whole sentences, payoff check and limits are unchanged, and an ask that adds nothing stops it. A pick
  whose outcome another clip already tells is dropped as unfinished (extended it would repeat that clip). Each
  ask logs how many clips were proposed and why each dropped one was. Expect few clips from a short source: the full
  set of non-overlapping whole-sentence 15-45s clips was 5 on a 125s narration and 2 on a 59s one.
- **Claude is the fallback** (`ai.py`). When OpenCode fails or times out, the call goes to the `claude` CLI and
  OpenCode is skipped for 30 minutes, since one timeout costs four minutes. Claude runs with `--tools ""`,
  `--strict-mcp-config`, `--safe-mode`, no session and its own system prompt, from an empty directory, and images travel
  inside a `stream-json` message, so it never needs a tool to read a file. A clip no AI titled waits for review, so
  `doctor` requires one of the two. `CLAUDE_FALLBACK=false` turns it off; tests set `CLAUDE_BIN` to nothing.
- **Model.** The owner wants `opencode-go/muse-spark-1.3-contributor` for every OpenCode call, text and images alike.
- **AI capacity** (`ai.py`, docs/saas/CONTRACT.md "AI capacity"). With `CLIP_AI_BACKEND=api` each call walks a chain of
  models (`CLIP_AI_API_MODELS` / `CLIP_AI_API_VISION_MODELS`, entries may name their own OpenAI-compatible endpoint and
  key variable; on Groq the default chain adds its other current models, then the free providers in
  docs/saas/ai-providers.md, each skipped until its key is set). A simple judgement passes `size=ai.SMALL` (hook
  rewrite, reaction check, caption check, stock confirm) and tries each provider's small model first; never name a model
  in a caller. The SaaS edit pass decides three clips per request (`edit.EditPass`). A per-minute 429 is waited out; a daily or
  long one rests that model until its retry-after and the call moves on. When every model rests, `ai.AIBusy` is raised,
  and a reply the pickers needed but did not get is `ai.AIUnavailable`: neither may ever read as "judged, nothing
  found", which failed real jobs as `no_moments`. Clip jobs (SaaS and the owner's queue) go back to the queue until the
  AI frees; optional passes (stock judging, gloss and reaction checks) drop their decoration with a note instead;
  callers with no queue use `ask_json_or_none`. Broad `except Exception` blocks in the clip path must let `AIBusy`
  through, as they do `Interrupted`.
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
  Emphasis goes only where something lands (a reveal, a number, a turn, a punchline), usually two to four per clip. A
  `punch` is a framing change, a short shake and a hit: the full-frame white flash was removed in Nov 2026 because it
  read as a random solid wash. Big words over dimmed footage were tried and the owner rejected them, so only real numbers
  (`stat`) and one turning point per clip (`card`) get on-screen text, drawn as outlined text only: the full-screen
  yellow card and the black dim behind numbers were removed for the same reason, so `_beat_events` never emits `\p1`
  and the render never draws a `drawbox`.
- **B-roll** (`broll.py`). The AI names filmable search terms, and Pixabay or Pexels supplies clips, cached under
  `content/broll/` and credited in the description. It is optional at every step: no key, no results or a failed
  download just means fewer cutaways. A 429 stops further searches. Pixabay requires searches cached for 24h, and
  its key travels in the URL, so the httpx logger stays at WARNING and errors must never include the URL.
  The edit pass names a candidate for each concrete filmable thing a kept sentence names (`subject`, at most one per
  sentence): candidates, not a quota, because each is checked against the real footage and dropped unless it plainly
  shows the thing, while "most clips need none" in the prompt left all but one cutaway unproposed across the showcase
  runs. `edit.grounded_subject` drops ungrounded or generic subjects. Cutaways never cover a beat, a reaction or the
  final sentence (that rule alone leaves 8-41% of a typical clip open to one). Candidates are planned 1s apart; the 4s
  gap and 30% share apply among shots that actually get footage, so a rejected one never blocks the next. There is no
  cap on how many a clip gets (owner, Nov 2026: "quality should be A+, no B-roll limit"): only those quality rules
  place them. What is budgeted is the searching, about one search per 7s of clip (`edit.search_budget`), because each
  costs a library search and a look or two by the vision model. Every drop is logged with its reason. A failed judge call stops stock for the rest of the job
  on a CLI backend (a timeout costs minutes) and on the second failure with an API backend (a per-minute limit passes). Searches match tags rather than meaning, so `shots.py` shows
  the vision model the results in tiles of their on-screen shape (16:9 in the framed layout: portrait tiles shrank each
  shot to 270x152), cropped as they will render, with the subject and the words spoken over them. A reply naming shots
  as "3" or 3.0 is still an answer. When every result is rejected, one more search
  uses the subject alone (the speaker's own words, never the judge's broader suggestion: that is how a duck
  illustrated a wet ball). The chosen clip plays from its first lit stretch (`broll.visible_offset`; dark openings
  rendered as black boxes) and `shots.confirm` checks the seconds that will actually play before use, because library
  thumbnails are often a different moment; its frames are scaled to cover and centre-cut like the render (forcing
  480x270 squashed portrait clips to a third of their height). No judge (no AI, no thumbnails, a failed reply) means no cutaway, never the
  first unjudged match: unjudged matches put a sapphire ring and Alcatraz into a 1940 film. Stock and meme caches can
  live in `CLIP_SHARED_CACHE_DIR` (the SaaS shares them across customers; sources stay private per job).
  Files are test-decoded before use, because a CDN can answer 200 with an error page, and a render that still
  fails is retried once without B-roll.
  **Hindi** (word-timed clips) gets B-roll through an English gloss, because the libraries' tags are English.
  - The edit prompt switches only when the sentences are Devanagari; the English prompt is byte-identical. The
    `subject` stays the speaker's own Devanagari words, and every word of it must be in the sentence
    (`grounded_subject`, nukta and chandrabindu folded, Hindi stopwords and abstract nouns such as "बात" excluded).
    The `gloss` is 1-3 English words naming a concrete thing, and the `query` must contain it.
  - `_confirm_glosses` then reads each line again, blind (never shown the gloss), and keeps a cutaway only when that
    reading names the same physical thing. That is what stops "आम आदमी" (the common man) becoming a mango.
  - The judge and the confirm see `gloss (subject)`, and the subject-only retry searches the gloss, never Devanagari.
  - No answer at any step, or a Hindi cutaway without a confirmed gloss, means no cutaway.
- **Tidying speech is conservative.** A rule that removes words changes what someone said, so `droppable_indices`
  errs towards keeping them: "money. Money", "50 50" and "As you know, ..." all stay. Cutting the wrong sentence changes
  it too: `edit.with_antecedents` keeps the sentence before a kept one that counts or concludes from it ("One we
  call...", "Another...", "That's why...") and before a pronoun-led one that would open the cut. Bare "And/So/But" do
  not count, or the edit would keep everything.
- **Hooks are whole phrases.** `moments.hook_is_complete` validates the AI's hook; one that would have to be cut is
  asked for again (`_rewrite_hooks`) and meanwhile takes the title when that is a short whole phrase, else no hook.
  Never show a hook's first few words: "How the Ozone Layer Blocks", "Why UV never reaches" (clean_hook used to pop
  object pronouns like "us" as dangling words).
- **Audio order.** The voice is levelled first and effects mixed on top. Mixing first lets the effects drown a quiet
  recording.
- **Graphics.** ASS captions via libass rather than `drawtext`: the text lives outside the filter graph, so
  an apostrophe cannot break it. Run ffmpeg from a temp dir with relative names, for the same reason.
- **Layout.** `CLIP_LAYOUT=framed` (the default, chosen by the owner after watching cropped clips) centres a wide
  source at full width over a zoomed, dimmed copy of itself, because a crop kept losing the subject. Zooms are halved,
  the crop's face tracking is skipped (speech clips use speaker focus instead), and cutaways replace only the picture, so the shape holds. Tall sources still fill the
  canvas. `captions.framed_layout` puts the word captions directly under the picture and the `Credit:` line under
  them (owner, Nov 2026), spaced by the libass ink reach measured in `captions.py`, so a two-line caption never touches
  the credit. The credit never goes below y=1530 (the title Shorts draws), so a 3:2, 4:3 or square picture keeps the
  credit there and lifts the captions over the picture's lower edge only as far as that takes; nothing moves into the
  top band, which the brand, hook and memes own. A clip with no captions keeps the credit just under the picture. A
  credit too wide for the space between the Shorts buttons shrinks, then is cut short with "...", never clipped.
- **Visual picks leave out the closing 15% of a long source.** Scrolling credits score as busy motion, and without AI
  nothing else rejects them. Any unattended clip no AI has titled stays `PENDING`: rule-based titles are a raw first
  sentence or "<source> - part N".
- **Speaker focus.** In the framed layout a speech clip's picture zooms to 1.35x on the face that moves most
  (`speaker_pieces`), changing only at the edit's own beats or a cut in the footage, so a switch reads as an edit.
  The frontal-face cascade fires on striped sleeves and hands, most when the real face turns away (a NASA speaker's
  cuff at the frame's bottom edge put the crop on his torso, head cut off). So `faces._plausible` refuses boxes in the
  frame's lowest quarter or touching its bottom edge, `choose_speaker` follows the speaker within a shot (a face away
  from them needs two of three looks; no face found holds the framing; a footage cut starts afresh), and `head_guard`
  raises the crop so no head in it loses its top. Keep `speaker_position`'s (x, y) contract: the slow tier patches it.
- **Downloads.** YouTube serves formats only after a JavaScript challenge, so `network_options` gives yt-dlp any
  deno/node/bun on PATH and its official solver (`remote_components: ejs:github`). Without one only storyboard images
  come back ("Requested format is not available"). The original audio is preferred over dubs, and `COOKIES_FILE` takes
  a cookies.txt when the host gets YouTube's bot check. A vimeo.com page link needs a signed-in client since 2026, so
  `netguard.fetchable_url` (shared by the SaaS estimate and the download) rewrites it to its player URL, rebuilt from
  the parsed id and hash only and re-checked by the SSRF guard. Vimeo's HLS hides FairPlay DRM until a format is
  fetched, so Vimeo fetches test the picked format (`check_formats`), and a DRM-only or owner-locked video is refused
  at the estimate with its own sentence. Only public, embeddable, unprotected Vimeo videos can work.
- **Sources with their own captions** (`subtitles.py`). Big channels burn captions in, and ours on top showed every
  word twice. One vision call per speech source looks at eight frames (some channels caption only stretches) and, if
  any show speech captions, the clips keep the hook, graphics and credit but drop our word captions.
- **Sound.** Effects are on for every clip (no longer an A/B arm: the owner wants them). A one-shot in
  `content/sfx/` (`CLIP_SFX_PACK_DIR`) whose stem names the cue kind replaces the synth for that kind;
  without files every cue is synthesised, so there is nothing to license. `scripts/fetch_sfx.py`
  pulls the most-downloaded CC0 sounds from Freesound into `content/sfx/` (needs `FREESOUND_API_KEY`);
  the runtime pack picks them up with no code change. Music comes only from
  `content/music/` (`CLIP_MUSIC_DIR`), tracks the owner chose, because music is what draws claims. One is picked per
  clip from its id, looped, set `CLIP_MUSIC_DB` below the levelled voice and ducked by it with `sidechaincompress`. A
  `<track>.txt` beside a track is its credit line, added to the description. An empty folder means no music.
  The whole audio mix is rendered **stereo** (`_STEREO`, output `-ac 2`): the voice is centred dual-mono and a
  stereo music bed keeps its width instead of being folded to mono (earshot's critique caught every clip collapsing
  to one channel). Without music a talking clip is honestly near-mono. Judge any clip's sound with the **earshot**
  skill (`earshot critique <clip.mp4>`) rather than guessing — it is the tool that found this. Effects follow
  meaning, not rhythm: the opening hit, one per beat, one whoosh into each cutaway, and each meme's sound; sounds
  closer than 0.45s keep only the stronger (`render._destack`).
- **Optional audio QA** (`audio_qa.py`, `EARSHOT_QA`, off by default). When on and the `earshot` CLI is on PATH, each
  finished clip is scored by `earshot critique --json` (shelled out, like the AI CLIs, so the app venv stays free of
  earshot's models) and a trimmed scorecard is stored on the row (`meta.earshot`: verdict, score, top fixable issues)
  and shown on the review page ("Sound: launch-grade 95%"). It never raises, never blocks a render, and never gates
  a clip — it is information for the owner and for later analysis, not an auto-reject.
- **On-screen text.** `Credit: <name>` runs the whole clip whenever the source names a creator, and `BRAND_NAME`, when
  set, does the same for the channel.
- **Memes.** Memes go only on reaction beats the edit pass marks by meaning (`reactions`, a mood from
  `reactions.py`), at most one per 20s; Hindi clean-vlog edits get `mark_reactions`, never fixed points. Each mood is
  defined by what the line itself must be (`reactions.GUIDE`, in both marking prompts), and when a meme is about to
  be placed (in `attach_memes`, so never with memes off or no meme library) each new mark is checked once more on its
  own (`edit._check_reactions`, one call per clip): only marks that check keeps get a meme (`Reaction.meme`), and no
  answer means no meme, because one pass alone put a "mind blown" GIF on a fact about cabbage. Every mark stays on the
  plan whatever the check says: marks also keep stock footage off the speaker's moments, and dropping the rejected
  ones let a cutaway cover a punchline. An interesting fact, a number or a definition gets no reaction. Each meme
  searches its mood and skips memes this job or the last 30 placed memes used (`content/meme_history.json`, identity =
  canonical id plus content hash). A small pool means fewer memes, never a repeat. Every meme carries sound: its own
  audio, else a mood-matched pack sting (`sfx.mood_sting`), else a synthesised hit, at half peak under the voice. Clips
  without audio get none. A final-line meme plays over the held ending with the ending sting. In the framed layout
  memes sit in the band above the picture. Giphy is the provider (Tenor shut down 2026-06-30);
  `fetch_memes.py --moods` warms the pool. `CLIP_MEMES` off skips it. Attribution rides the description credit.
- **Shared core and the SaaS seam.** `produce.produce_clip` renders one moment and is shared by `job.py` and
  `standalone.clip_to_directory`, the database-free seam the SaaS calls (see `docs/saas/CONTRACT.md`).
  `CLIP_AI_BACKEND=api` with `CLIP_AI_API_PROVIDER=anthropic|openai_compatible` replaces the CLIs (anthropic defaults
  to the cheapest model, `claude-haiku-5-5`); `CLIP_STT_PROVIDER=openai_compatible` (e.g. Groq Whisper) is optional.
  With a Hindi hint or two agreeing 20s Deepgram samples of clear Hindi speech, Sarvam goes first and the full
  Deepgram pass is skipped. `metering.record`/`metering.timed` sit at every point of spend and are no-ops without a
  meter.
- **Backup keys** (`app/apikeys.py`). The owner pastes a second key "for backup" into the same line, which as one
  string is no key at all (every call 401). So `DEEPGRAM_API_KEY`, `CLIP_AI_API_KEY` and `CLIP_STT_API_KEY` are read
  as comma-separated lists: a 401/403 marks a key refused for 30 minutes and the same request goes to the next; a 429
  never switches keys. Logs say "key 2 of 3", never a key, and `scrub_secrets` redacts each key of a multi-key value.
  Never "fix" such a line by deleting a key that fails a quick test: a separator left on it is the usual cause.
- **The API backend adapts to the provider instead of failing safe** (`ai.py`, found running the SaaS on Groq). A 400
  naming a per-request picture cap ("supports up to 3 images") is learned per endpoint and model, and the pictures go
  as that many numbered sheets; a reply cut off at `max_tokens` is never an answer. Effort is per model:
  `CLIP_AI_API_EFFORT` is the text model's and `CLIP_AI_API_VISION_EFFORT` the vision model's (Groq's qwen3.8-27b takes
  none | default | low | medium | high; gpt-oss only low | medium | high). Sent `low` for gpt-oss, qwen spent its whole
  reply budget reasoning on every frame-ranking call and a no-speech source had no clips. An effort nobody chose for
  the model a call goes to (none set, or the vision model inheriting the text model's) steps down one level when the
  reply is cut off while reasoning ("" / medium -> low -> none), and every later call to that model starts there; a
  model that refuses "none", or takes it and still reasons, stays at "low" and is never sent "none" again (pinning an
  ignored "none" would pin the provider's default). An effort the operator chose is never overridden. On Groq, set
  `CLIP_AI_API_VISION_EFFORT=none` for qwen3.8-27b to skip the one wasted call per process the step-down costs;
  `docs/saas/CONTRACT.md` does not list this setting yet.
  A "request too large" on reply tokens alone (Groq's vision model: "OTPM: Limit 1000, Requested 2048") is fitted to
  half the limit (two calls a minute even when each is charged its whole budget) even under the usual 1024 floor, and
  remembered per endpoint and model; refused on every retry, it had switched stock footage off for the whole job. Only
  a request over the limit itself is fitted: one over what is left of the minute waits, and a per-minute 429's
  retry-after is honoured up to 65s, not the usual 30s. A whole-request (TPM) limit keeps the 1024 floor.
- **Whisper timing** (`whisper_stt.align_to_speech`). Whisper's word timings are gapless, so each word is trimmed to
  the speaking frames (`sarvam.speech_frames`), or captions run seconds ahead across pauses. Trimming only shrinks a
  word inside its own span, so first the whole window's offset is measured (`timing_offset`: the shift, -0.15..+0.4s,
  that lands Whisper's own pauses on the audio's). A wrong shift makes words late, so it needs real evidence: at least 6
  pauses and 2s of pause time; both edges of the pauses calling for the same shift within 0.10s (a real offset moves
  the word before a pause and the word after it alike, while Whisper stretching the word after back over the pause
  moves only one, and shifting for that made on-time words late); both halves of the pauses agreeing within 0.06s;
  and a gain of 0.10 of pause time on silence. Anything less means no shift. Groq timed NASA's black holes narration
  0.24s early throughout (ends 0.21s, starts 0.27s) and Eye on Neptune not at all; uncorrected, captions led the voice and the
  cuts dropped 2.3s of speech at word ends. After trimming, `snap_to_pauses` moves an edge that stops just short of a
  pause out to it, never past a neighbour: an end up to 0.5s (an early end is a word clipped by the cut), a start only
  when the shift is what made it late (a cut at a late start clips the word). A start Whisper itself put after the
  speech began stays: the 0.24s before "Myth 3" that the mask calls speech is the narrator's breath. Words are put in order (`in_order`: Whisper once started "disk's" 0.68s inside "the"), and a trimmed start
  leads its first speaking frame by 0.03s, not 0.08s (measured audible onsets came within 20ms). The fit logs what it
  moved: one showcase run saved Whisper's timings unfitted and nothing said so. Deepgram's timings are used as they
  come.
- **Remote renders** (`remote.py`, `CLIP_RENDER_BACKEND=gha`, default `local`). Only `render_moment` moves, to the
  SaaS app's GitHub Actions runners, through its authenticated `/_render/v1` API (this app's :8000 is never exposed).
  Everything else (fetch, AI edit, recipe, stock, memes, rows) stays in `clip_source`. Any failure renders here. A
  new `render_moment` argument must be a type `remote_codec` can carry, or remote clips will fall back.
  docs/saas/gha-render.md.
- Changes to the filter graph need the `slow` tier in `tests/test_clipper_render.py`.

### Growth loop (`app/growth/`)

Off unless `GROWTH_ENABLED=true`. When on it owns publishing (`publish_job` no-ops), and `scrape` and
`analytics_pull` are not scheduled. It posts finished clips only (`meta.clip_rendered`), never scraped reposts.

**The owner approves every clip** while `GROWTH_REQUIRE_APPROVAL=true` (the default, and the owner's rule for the first
month). Supply and winner mining cut into `PENDING`; clips waiting for review count as stock, or supply would keep
cutting while nobody reviews. `app/review.py` is a separate small server (port 8600, started by `run.py`) with only the
review routes, so a tunnel to it never exposes the main API. It needs `REVIEW_TOKEN`, given once as `?key=` and then
kept in a cookie. The page (`app/review_ui.py`, served by `app/review.py`) is a six-tab control panel — Review, Clip,
Channels, Status, Report, Controls — each tab backed by its own `/api` route; `approval.channels_overview` feeds the
Channels tab, `report.doctor`/`build_report` the Status and Report tabs, `app/clipper/job.py` drives Clip uploads/drag-and-drop and `clear-finished`, `notify.send_test_notification` powers `POST /api/notify/test`, `logging_config.read_recent_logs` powers the secret-scrubbed phone log viewer at `GET /api/logs`, `GET /api/media/{video_id}?download=1` serves one-tap `Save MP4` downloads (`Content-Disposition: attachment` while keeping inline streaming by default), `approval.export_snapshot` powers redacted JSON backups at `GET /api/backup`, and `app/growth/controls.py` runs a growth job
early in a daemon thread (the panel polls `/api/controls` for the result). Every channel edit goes through the same
validated `channels.edit_config` (with `channels.export_channels_snapshot`, `import_channels_snapshot`, and `clone_channel` supporting sanitized portable backups and cloning without copying `youtube_channel_id` OAuth bindings), so the file stays the source of truth. Approving moves a clip straight to
`TRANSFORMED`; titles, YouTube descriptions and hashtags edited on Review or Up next save to `MetadataDraft` via `POST /api/clips/{id}/metadata`, which
the autopilot posts as written, `POST /api/clips/approve-clean` (`approval.approve_clean`) batch-approves unflagged `awaiting_review` clips in two taps, and `POST /api/clips/reject-flagged` batch-rejects gate-flagged pending clips in one tap. `POST /api/clips/{id}/pin` (`approval.pin_clip_next`) stamps `meta.pinned_at` so `autopilot.ready_clips` and `pick_clip` publish that clip next (only among `least_failed` clips); `POST /api/channels/{slug}/clone` and `POST /api/channels/import` wrap `channels.clone_channel` / `import_channels_snapshot` (import defaults to `dry_run`, never enables a channel or carries OAuth bindings); `GET /api/system/doctor` + `POST /api/system/doctor/fix` expose `scripts/doctor.py` (the existing `GET /api/doctor` stays the growth/Google doctor). On a phone a swipe right approves and left rejects, every decision shows an Undo
(`approval.undo` takes the row back with a guarded `UPDATE`, so it loses to an upload that claimed the clip first), a
clip the gate flagged needs a second tap, and with
several channels a strip at the top filters by channel and shows each one's stock and pause state. `run.py` binds every server to `127.0.0.1` (`DOOMSCROLLER_HOST`): the internal API (`:8000`) has no login, while only the authenticated Control Panel (`:8600`) is ever tunnelled. Tests set `DOOMSCROLLER_ENV_FILE` empty so the
owner's `.env` (which turns real uploads on) never reaches them.

The review page also lists recent real uploads with views, likes, % watched and the loop's diagnosis.
`growth_notify` (every 10 min) sends one digest to the phone through ntfy (`NTFY_TOPIC`, no account) and/or a
Telegram bot: new clips waiting, Shorts posted, and problem events. It keeps its clock in `GrowthState["notified"]`
and only advances it after a delivery, so a failed send is retried. The link it sends carries no key: the phone keeps
the sign-in cookie, and a notification server should never hold the password. The Telegram token travels in the URL,
so failures log only the exception type. `scripts/tunnel.py` runs Cloudflare's quick tunnel to port 8600 (falling back to `localhost.run` over SSH if `cloudflared` is missing or blocked), strips ANSI sequences, atomically records the
changing address in `logs/tunnel_url.txt` and pushes it to the phone; `scripts/install_services.sh` installs it and
the app as systemd user services that start at boot and restart after a crash.

| job | every | does |
|-----|-------|------|
| `growth_supply` | 1h | below `GROWTH_MIN_INVENTORY`, queues a waiting winner's source, else the next unseen inbox file or feed link |
| `growth_autopilot` | 10m | writes the day's plan, then posts whatever is due |
| `growth_collect` | 3h | `VideoSnapshot` per video from the Data API, retention from the Analytics API |
| `growth_learn` | 6h | diagnoses matured videos, updates the focus, mines winners, logs findings |
| `growth_watch` | `GROWTH_WATCH_MINUTES` (5) | polls each feed's YouTube RSS; a fresh upload is cut at once rather than waiting on supply |

**Multiple channels** (`app/growth/channels.py`). The loop can manage several YouTube channels at once, one niche
each, so each channel's audience sees a focused feed. `channels.json` (path `CHANNELS_FILE`, or the repo root by
default; `channels.example.json` is the template) declares each channel — its slug, niche, `brand_name`, its own
`client_secrets` and `token_path` (one Google Cloud project each, because the Data API gives ~6 uploads/day per
project), `uploads_per_day`, `timezone`, `require_approval`, `enabled`, and its `feeds`. It is synced into the
`channels` and `feeds` tables (the runtime source of truth) at startup and on every reload.
`scripts/youtube_oauth.py --channel <slug>` authorizes one channel into its own token and records which YouTube
channel that token belongs to; `doctor()` reports a readiness block per channel.

Every growth job (`supply`, `autopilot`, `collect`, `learn`, `watch`) loops the enabled channels and scopes its work:
a clip carries its source feed's `channel_id` from `enqueue` through the pipeline and is published with that channel's
token; each channel keeps its own plan, start clock, focus, findings and analytics health in `GrowthState`, namespaced
by `channels.state_key`. **Collection must stay per-channel** — reading one channel's videos through another's token
would make them look deleted and fire false copyright strikes. The A/B model is fit per channel, so niches do not
confound each other.

- **One channel's failure never stops the others.** Jobs go through `channels.for_each`, which catches per channel and
  returns each channel's result under its slug plus a top-level `error` naming the ones that failed, so `instrumented`
  still marks the run failed. That is why `error` is a reserved slug.
- **Pause, hold and strikes are per channel** (`safety._ckey`). A takedown on one channel pauses that channel only, and
  `resume <slug>` restarts it. The quarantine of a struck source stays global: a source that drew a strike on one
  channel is not worth the risk on another.
- **Quota is per channel** (`app/quota.py`), because each has its own Cloud project. `QuotaUsage` rows are keyed by day
  and `channel_id`. Doctor warns when `uploads_per_day` is above the ~6 a project allows.
- **Stuck-publish recovery searches the clip's own channel.** Looking through another account's uploads would never find
  the title, release the row, and post the clip twice.
- **`channels.json` is validated before it is applied.** A bad file (invalid JSON, a duplicate or malformed slug, an
  unknown timezone, a pace or flag of the wrong type, a feed listed under two channels) is recorded in `config_health`,
  fails doctor, and leaves the running fleet as it was: a typo must never retire a live channel. The shared-feed check
  counts `GROWTH_FEEDS` as the `default` entry's feeds. Clip rows are keyed by source and moment, so two channels
  cutting one source would fight over the same rows. Edits made through `scripts/channels.py` go through
  `edit_config` (validate, atomic write, reload); hand edits need `scripts/growth.py reload` or
  `POST /growth/channels/reload`.
- **Setup is two commands, and each names the next step.** `channels.py add` writes the entry with `enabled: false` and
  prints Google's part; `channels.py connect` runs the sign-in, asks Google through `report.check_channel`, and leaves
  the channel on only if every required check passes, so a half-set-up channel never fails every post. It is safe to
  run again, and skips the browser over SSH. `channels.next_step` is the single source for "what does this channel
  need now", used by the bare `channels.py` status view. Keep new setup requirements in that function.
- **The owner can pause a channel from the phone** (`safety.pause`, the review page's strip). It reuses the `paused`
  state with `by: owner`, so only posting stops while supply, collect and learn carry on, and it logs `owner_paused`,
  a routine event, rather than alerting them about their own tap. A takedown replaces an owner pause, because the
  owner's own lifts in one tap and a takedown must show its reason and take two. The first `add` on a legacy deployment also writes
  `{"slug": "default"}`, or creating the file would retire the channel that is already running.
- **A token for the wrong account is refused, not just reported** (`youtube.account_mismatch`). Every Google sign-in
  looks alike, so a re-authorisation can land on another account. A clip posted there cannot be taken back, and reading
  there makes every video look deleted, which counts as strikes. So the channel id stored at authorisation is compared
  with the token's own before a post (an `account_hold`), before collect judges anything, and before recovery searches
  for a stuck upload. `youtube_oauth.py` will not rebind a channel that has already posted to a different account. The
  live doctor shows the same check, and `duplicate_credentials` fails two enabled channels sharing a token or
  client-secret path. A clip whose channel row is gone is never sent through the global token either.
- **Per-channel values must reach the code that uses them.** `brand_name` is passed into `render_moment` (a named
  channel with no handle shows none, never another channel's), and `published_arms` takes the channel's timezone,
  because the plan lays windows out in that zone and reading the slot back in `GROWTH_TIMEZONE` would credit a video
  to a window it was never posted in.
- **The sensor only cuts real uploads** (`watch.py`). Each new RSS entry is probed with yt-dlp: Shorts (at or under
  `GROWTH_WATCH_MIN_SECONDS`) and finished streams are skipped, live or upcoming ones are rechecked later, and the first
  poll of a feed records what is there without cutting it. The resolved RSS address is cached in `GrowthState`. It
  honours takedown blocks on the uploader as supply does, or a creator's next upload would be cut minutes after the
  strike that quarantined them.
- **Optional trust** (`approval.py`). `auto_approve_score` approves a waiting clip above that score, and
  `cadence_backstop` approves the best one when a post is due and nothing is approved. Both are off unless set per
  channel, and both pass only a clip an AI titled, that the gate did not flag, and that nobody has decided on.
- **Report and dashboard are per channel** once there is more than one: `build_report` returns fleet totals plus a
  `channels` map of sections, and the single default channel still gets the old flat shape.

**Backward compatible by design.** With no `channels.json` the loop seeds a single legacy channel (slug `default`)
from the flat `GROWTH_*` settings, `YOUTUBE_TOKEN_PATH` and `GROWTH_FEEDS`. That default channel resolves its config
live from settings, owns rows with no `channel_id`, keeps the un-namespaced state keys, and makes each job return its
old flat result shape — so an existing single-channel deployment, and the whole test suite, behave exactly as before.
`channels.is_default`, `video_scope`, `state_key` and `event_channel` encode this special-casing.

- **A/B testing here means between videos.** Each video changes several factors (`factors.py`) at once, so
  `model.py` fits them together: Bayesian linear regression on log views, with a trend term so a growing channel is
  not credited to whatever ran last, and 45-day recency weighting. Thompson sampling then chooses. Do not replace it
  with per-arm averages, which confound the factors.
- **Arms are read from the row, not the plan** (`published_arms`): the slot comes from `published_at`, and the title
  style and recipe record what the video really got. A plan is only an intention.
- **Fair comparison.** A video is judged on views interpolated at `GROWTH_HORIZON_HOURS`, because older videos
  have simply had longer. Only `yt_privacy == public` counts: a private upload says nothing about an audience.
- **Diagnosis is against the channel's recent median**: the 30 matured videos before this one, topped up with later
  ones only until the first few reach the 8 it needs. Until then a video stays undiagnosed, and it stops being eligible
  14 days past the horizon. Retention is compared within a length band. `weak_hold` focuses testing on
  the edit, `no_reach`/`low_views` on timing, title and source, and `winner` queues more clips from that source. Fixes
  apply to later videos: published ones are never edited, because that would corrupt their own measurement. A winner
  is mined only while stock plus clips still being cut is below `GROWTH_MIN_INVENTORY`, at most twice per source. One
  judged on a full shelf stays owed: `supply_job` takes it ahead of a new source once stock falls, until 14 days past
  the horizon.
- **Two measures per arm.** The reward is a blend (log views, retention within its length band, subscribers per 1000
  views) and drives choices. The summary's `multiplier`, `low`, `high` and `p_best` come from a separate views-only fit,
  so anything labelled views means views, and the blend sits under `score`. A finding needs P(best) >= 0.95 for views
  with n >= 8, held unbroken across 30 new matured videos, and is retracted below 0.7. It counts videos rather than runs
  because runs hours apart re-read nearly the same data, and a fixed seed gives identical data an identical answer.
- **Recipes** (`recipes.py`) override `settings.clip_*` under a lock for one render. Clipper code must read those
  settings at call time, and a recipe may never switch on what the owner switched off.
- **The token's `scopes` field holds what was granted**, because `youtube_oauth.py` rewrites it: Google's library
  otherwise stores what was requested, which hides an unticked box from `doctor`. The publisher loads scopes from
  the file, so a token from before analytics was added can still upload.
- **Failing to read analytics never stops the loop.** Views alone still drive it; `retention` just stays `None`. That
  also reads exactly like YouTube's two-day reporting delay ("no watch data yet"), so `collect.health` tracks
  `analytics_failing_since` in `GrowthState`. A failure logs `analytics_failed` once a day, and from 3 days on the job returns
  `error` too, so `instrumented` marks it failing and the report warns. Nothing gates on that `error`.
- **`doctor()` is offline by default because the dashboard runs it on every refresh.** `doctor(live=True)` (the CLI's
  default, `GET /growth/doctor?live=true`) adds a forced token refresh, `channels.list`, a one-row Analytics query and a
  first link from each feed. The refresh is forced because an access token with time left hides a dead refresh token for
  up to an hour. Any failed call is a required failure, including Analytics, even though the loop can run without it;
  `explain_api_error` supplies the cause and next step. A feed whose videos all sit under a takedown block is only a
  warning, because the block is working, but it stops counting towards `content source`.
- **Problems stay apart from routine events.** `report.py`'s `_PROBLEM_KINDS` are shown for 30 days, while routine events
  arrive about seven a day and would push a once-only `strike` off the page within days. A new failure kind belongs on
  that list. What ended a problem (`strike_cleared`, `resumed`, `unblocked`) is listed beside it, or last week's strike
  reads as still open. A feed that lists videos again deletes its `feed_empty`, or doctor keeps failing it. The CLI caps rows per kind, so a long run of `missed` cannot hide a takedown. Anything that repeats every run
  goes through `note_once`.
- **An empty shelf is not an error to the scheduler.** `{"skipped": ...}` and `{"starved": ...}` record as ok, which is
  right for a job and useless to an owner, so `missed` (with `last_error`, the last reason the post could not go) and a
  daily `starved` event carry it, and the report warns at zero stock. The warning gives the step that fits: approve held
  clips, wait for clip jobs, fix what supply recorded in `supply_gap` (an unreadable feed, clip jobs failing), and only
  then add sources. Off when `GROWTH_ENABLED` is off, since the normal pipeline uses no clip stock.
- **The channel brain** (`brain.py`, pure: no DB, settings or YouTube; fed by `learn._note_health`, saved as
  `GrowthState["<slug>:health"]` each learn run). The per-video diagnosis compares against the recent median, so once
  every upload gets 0 views, 0 reads as "typical": that is how MrIndianVlogs kept posting 3-5 a day into 38 straight
  near-zero uploads. `assess_health` adds an absolute floor (`FLAT_VIEWS`, 25 views at the horizon) over the last 6
  judged uploads: under 6 → `new` (2/day); more than half under the floor → `struggling` (1/day); all under →
  `flatlined`, which pauses the channel (`safety.health_pause`, `by: health`; never over an owner's pause, and a strike
  replaces it); median under half the previous 30 → `steady` (2/day); otherwise `growing` (the configured pace). After a
  resume only newer uploads count: `recovering` at 1/day, and 3 new flat ones pause again. The plan holds to `cap`,
  spends a reduced pace on the windows its draw favours, keeps `gap_minutes` (360/cap, at least `GROWTH_MIN_GAP_MINUTES`) between uploads, and drops
  (state `skipped`, not `missed`) a post once its plan day already holds `cap` uploads (a post carried past midnight counts for yesterday's plan). `brain.benched_arms` extends
  slot benching to every chosen factor except `series` (that is `learn.benched`), including `language` as the clipper
  reported it: a failing arm is never picked or posted unless pinned.
- **Every hold is one decision record** (`learn.note_decision`, kinds in `brain.DECISIONS`: `paused`, `slowed`, `pace`,
  `pace_held`, `pattern_held`): a `GrowthEvent` with `data.decision/reason/evidence`, deduplicated per day. The Channels
  tab's daily plan (`approval.daily_plan`) lists the latest five, and the alerts send `paused`/`slowed` with the same text.- **Takedowns stop the loop** (`safety.py`). Nobody watches an unattended channel, and YouTube can end one at three
  copyright strikes in 90 days, while a wrong pause costs one `resume`. So it stops rather than skipping the clip, and
  only a person restarts it. `record_strike` quarantines the unposted clips of that `clip_parent`, and
  supply drops that source and that author's feed links. One hard strike (`copyright`, `claim`, `termsOfUse`, `legal`,
  `inappropriate`, `trademark`, or a suspended or closed account) or three soft ones in 90 days (`missing`, or a
  technical rejection such as `duplicate` or `length`) sets `paused` for that channel, and only a person clears it:
  `scripts/growth.py resume` (all channels, or `resume <slug>`), or two taps on the review page.
  Strikes keep counting after a resume, so the next problem inside the window pauses again. Collect keeps asking about
  videos for the whole 90 days, though snapshots stop at 30, and only judges ids it really sent. Each struck video holds
  one block: a `missing` video that comes back takes its strike and block with it, and otherwise
  `scripts/growth.py unblock <name>` lifts it. Doctor, report and a starved supply all name what is blocked.
- **An account failure is a hold, not a strike.** `account_level` from `publish_task` stops posting on that channel for
  an hour with one event, and clears itself on the next good upload, because the next clip would only fail the same way. A missing or
  revoked token (`TokenProblem`) is one too, and `check_ready` finds it before anything is spent on a title. Other retryable
  failures retry each tick without counting an attempt, and `_LATE_GRACE` ends the window. An exception in the publish
  step counts against the post and the clip, so `least_failed` moves on to the next clip.
- **Last gate before an upload.** Auto-queued clips never sit in `PENDING`, so `_save_clip` flags (`meta.growth_flagged`,
  left `PENDING`) and `_publish_next` rejects (`meta.auto_rejected`) on `clip_gate_reason`. Both judge the same text, the
  source's words included (`meta.clip_source_text`), or a clip could pass one and fail the other. A clip someone approved
  (`curated_at`) skips the upload gate, since a re-run never undoes a decision. `ALLOW_UNKNOWN_LANGUAGE` does not apply to
  rendered clips: no language means no speech to judge, and every clip has none without a Deepgram key.
- **A post cannot go out twice.** The upload stamps `meta.growth_post` before it starts, and a tick fills any waiting
  post that a published row already names, so a plan save lost after an upload is repaired rather than repeated.
- **A rehearsal leaves no trace.** `MOCK_` rows are left out of `tried`, and out of the gap and the last source once
  uploads are real, and the clipper can cut them again. `started` is set by the loop's first real post only, not by a
  clip published by hand before it; until then the policy is in its testing phase.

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
`get_publisher()` returns `MockPublisher` under `USE_MOCK` **or** when `YOUTUBE_CLIENT_SECRETS` is empty.

### Scheduler jobs (`app/scheduler.py`)

Job ids are the contract for `POST /scheduler/run/{job_id}` and the dashboard sidebar:

| id | interval | notes |
|----|----------|-------|
| `scrape` | `SCRAPE_INTERVAL_HOURS` | loops up to 5 batches until `SCRAPE_TARGET_PENDING` pending exist |
| `discovery` | `DISCOVERY_INTERVAL_HOURS` | only registered when `AUTO_DISCOVERY=true` |
| `auto_approve` | 15 min | no-ops unless `AUTO_APPROVE=true`; honours the veto window |
| `transform` | 1 h | batches 3 APPROVED videos |
| `publish` | `24 / UPLOADS_PER_DAY` h | only registered when `ENABLE_PUBLISH=true`; no-ops unless `AUTO_PUBLISH=true` |
| `clip_queue` | 5 min | cuts queued long videos into clips, one at a time |
| `cleanup` | 24 h | deletes source files of PUBLISHED/REJECTED videos older than `SOURCE_VIDEO_MAX_AGE_DAYS` |
| `recompute` | 1 h | refreshes all four scores |
| `analytics_pull` | 6 h | pulls YouTube stats, boosts creator scores |
| `growth_*` | see Growth loop | only registered when `GROWTH_ENABLED=true` |

Every job returns a dict and swallows its own exceptions (returning `{"error": ...}`) so one failure
never kills the scheduler.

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
deleting.

### Database

SQLite at the repo root. `init_db()` runs `create_all` and then `_sqlite_add_missing_columns()`, an
**additive auto-migration**: it diffs the models against the file, `ALTER TABLE ... ADD COLUMN`s
anything missing, and backfills the model's declared default so existing rows do not come back `NULL`
(comparing `NULL` to a float raises). Adding a field to a model is therefore safe. Dropping or retyping
a column is not handled and still needs manual work.

### Configuration

`app/config.py` exposes a single `lru_cache`d `settings` object. List-valued settings
(`TARGET_HANDLES`, `TARGET_HASHTAGS`, `ENABLED_PLATFORMS`, `TARGET_LANGUAGES`, `TARGET_TOPICS`,
`EXCLUDED_TOPICS`, `GROWTH_FEEDS`, `YOUTUBE_DEFAULT_TAGS`) accept **JSON strings** (e.g. `["en","hi"]`)
or comma-separated strings (e.g. `en,hi`) and are read through `*_list` properties — add new list
settings the same way. `POST /config/publish` mutates `settings` in memory *and* rewrites `.env` with
regex, then calls `scheduler.reschedule_publish()` (in unified `serve_slim.py` both servers share the
same process; separate CLI invocations load fresh settings at startup).

## Gotchas

- **Two quota caps.** `MAX_UPLOADS_PER_DAY` is the hard cap persisted in the `QuotaUsage` table and
  checked by `publish_task`; `UPLOADS_PER_DAY` is a soft daily pace enforced by `publish_job` counting
  today's PUBLISHED rows. Publishing also applies `UPLOAD_JITTER_MINUTES` of spread.
- **Publish failures are classified.** `classify_publish_error` takes the exception. Only an HTTP error with a reason on
  the `_VIDEO_REASONS` allowlist marks a video `FAILED`; everything else (network, credentials, quota, a reason nobody
  listed) rolls it back to `TRANSFORMED`, and 401/403 and account reasons also return `account_level=True`. Do not
  collapse this back into one branch: a missing credential must never permanently kill a video. Once `upload()` has
  returned, the video is live, so nothing after it reaches the classifier; quota and `boost_creator` cannot change its status.
- **Publishing is claimed.** `publish_task` moves a row to `PUBLISHING` with `UPDATE ... WHERE status='transformed'` and
  stamps `meta.publish_claimed_at` and `meta.publish_title`. The `UPDATE` is what decides, not the status read before it:
  writing a title can take minutes, and a browser tab or CLI command can land in that
  gap, so acting on the stale read would upload a rejected clip or post one twice. A crash leaves the row there, and YouTube may or may not
  have the file, so it is never just re-uploaded: `recover_stuck_publishes` (at startup and every autopilot tick) searches
  the channel's uploads for that title once the claim is 2h old. Found means `PUBLISHED`, not found means `TRANSFORMED`,
  and a failed lookup leaves the row and tries again.
- **Only `scripts/youtube_oauth.py` opens a browser.** The publisher runs on the scheduler thread, where a login would
  hang forever, so a bad token raises a retryable error instead.
- **Windows process control & recycled PIDs.** `os.killpg`/`os.getpgid` do not exist on Windows, and `os.kill(pid, 0)`
  there *terminates* rather than probes. `scripts/run.py` therefore branches on `os.name`, uses `tasklist`/`taskkill` on
  Windows, and verifies that the process command line matches a Doomscroller daemon marker (`serve_slim`, `doomscroller`,
  `app.main`, `app.review`) before treating a PID from `logs/pids.json` as alive or terminating it. Keep that guard if you touch it.
- **Every scheduled job must go through `scheduler.instrumented()`.** It times the run, logs it, and
  appends a line to `logs/job_history.jsonl`. The previous code had a `_run_job` wrapper that
  `_make_scheduler` never used — it registered the raw functions — so no history was ever written and a
  full day of operation produced 57 log lines. `test_every_registered_job_is_wrapped_when_scheduled`
  guards against that regressing. `configure_logging()` likewise must be called once per process (it is,
  from the FastAPI lifespan and the dashboard's cached init); without it the root logger sits at WARNING
  and all app-level INFO is silently dropped.
- **Windows background subprocess hygiene.** Every background `subprocess.Popen` / `subprocess.run` must pass `stdin=subprocess.DEVNULL` and `**background_subprocess_kwargs(low_priority=True)` from `app/winproc.py` so background jobs never flash `conhost.exe` console windows or hang on inherited stdin.
- **Spotlight sources carry burned-in branding.** The CDN serves the "SpotlightSharing" asset variant,
  with Snapchat's ghost logo and the original creator's handle rendered into the pixels at the top-left.
  The 22% crop removes it, but overlay positions (`_WATERMARK_POSITIONS`, the end-card `y`) still assume
  the middle safe band, because the crop is a setting that can be turned off. Removing a watermark does
  not make content original — factor that into any judgement about monetisation review.
- Files under `content/`, `secrets/`, `logs/` and `doomscroller.db` are gitignored runtime state.
