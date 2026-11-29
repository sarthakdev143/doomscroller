# Landing direction D — "the cut" (spec)

The owner rejected directions A, B and C (all: same yellow, text-heavy heroes, drawn mockups, HUD panels, a normal
page with 3D beside it). D is one cinematic, scroll-directed piece at the level of igloo.inc / lusion.co, the two
references the owner named. It must not look like a SaaS template, a reskin of A–C, or a clone of either reference.

## The owner's taste (from his own words; binding)
- **Wants:** studio-level, a story you move *through*, smooth transitions, moving backgrounds, realism, and
  *something to play with in every section*. He loved one thing: a real-looking cinematic intro behind a loader that
  counts 000→100 with real progress while a 1px frame draws itself around the screen edge by edge.
- **Rejects on sight:** walls of text / unasked information; split-hero SaaS layouts and card grids; HUD or console
  chrome, corner brackets, mono-transcript panels, custom reticle cursors; cartoon, flat-illustrated or blocky
  visuals; human faces as decoration; static backgrounds; fade-in-only reveals; the stacked "Awwwards kit" (particle
  morphs, letter-by-letter reveals, film grain, magnetic buttons); low contrast; lag; anything that reads as
  "vibe coded". Clever taglines instead of saying plainly what it does.

## Build order: a gated slice
Build the loader and the opening (scenes 0–3) first and stop: the owner reviews a desktop + phone scroll-through video
before anything else is built. Only then scenes 4–7.

**The opening must not be C again.** C was a 3D video ribbon on real-time planes, a light scanning a transcript,
pieces snapping into phones — rejected. The owner also called his own real-time three.js/Lenis/bloom portfolio build
"not even close to studio level", and loved only a *pre-rendered* Blender Cycles film (frames:
`content/site-previews/refs/portfolio-loved-film-cmp.jpg`; its script and GitHub Actions render pattern:
`D:\Sarthak\Coding\My Codes\Portfolio\portfolio\.claude\worktrees\update-8x\scripts\blender\intro.py`). So the hero
moment is preferably a pre-rendered, physically lit film of the real footage being cut — real materials, real light,
weight — scrubbed by scroll (image sequence or keyframe-dense video), with light real-time layers only where they add
play. Write down, before building, what makes D's opening different from C's. Heavy renders run on GitHub Actions (a
`workflow_dispatch` render job, as the portfolio does), never as a long local job on the owner's laptop.

## Story (one line of copy per screen, max ~8 words; no paragraphs above the fold)
0. **Loader.** Real asset-loading progress 000→100 (counter tied to actual bytes/textures loaded), a 1px frame
   drawing around the viewport edge by edge, tiny uppercase labels in two corners only (brand, "loading footage").
   Ends in a cut, not a fade.
1. **Open — "Long video in."** A long horizontal strip of the REAL source footage (playing, as a video texture)
   floats in near-black space with soft volumetric light. The camera drifts; the strip breathes.
   *Play:* the pointer is a light that grazes the strip; dragging scrubs the footage.
2. **"We find the moments worth posting."** Scroll travels along the strip; the real transcript's sentence breaks
   glow as hairlines across the footage; the chosen moments warm up.
   *Play:* drag along the strip to scrub; the moments respond.
3. **"Cut on the sentence."** A blade of light runs down the cut lines; the strip separates at exactly those
   sentence boundaries; each piece rotates upright into 9:16. Physical, weighty, not confetti.
   *Play:* the cut follows scroll velocity; scrolling back re-joins the strip.
4. **"Every word, captioned."** One finished Short fills the frame with its real burned-in captions, real audio
   available. *Play:* tap the sound toggle; tap the clip to pause/scrub.
5. **"Ready to post."** The finished Shorts stand in a row/stack in space, each playing, with title + "post at"
   time beneath in small type. *Play:* swipe/drag through them.
6. **"₹0.30 a minute."** *Play:* drag a single control for source length (1–120 min) → the price in ₹ and the
   number of Shorts, computed from `saas/billing/seed_catalog.json` (never hard-coded). One line under it naming
   the free tier.
7. **"Join the waitlist."** One email field + Turnstile + consent, nothing else on the screen. Uses the existing
   waitlist endpoint and form contract of the live site (see `edge/functions/api/waitlist*` and the A/B/C templates).
   Decided as `landing.html` decides it: waitlist mode shows the form; a live site with Google-only sign-in shows
   Google's own vendored button (`partials/google_button.html`) and the line becomes "Start free."; otherwise a
   "Start free" link to `/signup`.

Footer: legal links only. Credits are not in the footer: `landing-d-sources.md` wants them beside or directly under
the footage, so the film's credit sits in the film's own block (shown, small, while the film is on screen) and each
Short carries its own credit line under it.

## Visual system
- **Not the portfolio's look** (deep navy + aqua + Archivo): this brand has its own.
- Near-black stage (#07070A-ish), warm off-white ink, ONE accent: a recording red (the REC dot) used sparingly — the
  live moment, the blade, the active cut. No yellow.
- Typography: one display face with real presence for the one-liners, one quiet text face; self-hosted woff2, OFL
  or similar licence; not Archivo, not Syne/Space Grotesk/Inter (template tells). Huge sizes, tight leading.
- Light, depth and motion carry the premium feel: real-time three.js (vendored at `saas/web/static/vendor/`), video
  textures from the real footage, soft bloom where it earns it, a spring-damped camera, Lenis smooth scroll. One easing
  family throughout. 60fps target on a mid laptop; adaptive quality on phones; a calm, beautiful static version under
  `prefers-reduced-motion` and without WebGL (stills from the real footage, not drawings).

## Footage (real, and licensed for this use)

Owner decision, 2026-11-29: the launch site uses MrBeast footage under written permission from MrBeast's team
for this launch (the email is kept by the owner, not in the repo). The English original is used (the owner's
first copy carried a Japanese dub). Faces appear because the permission covers them. **No credit or permission text on
any page** (owner, 2026-11-29: a "used with permission" line invites doubt): the film and the Shorts carry none, and
`film.json`/`shorts.json` ship without a `credit`. The shipped film is the MrBeast one (below); the NASA footage
further down is kept as the fallback.
- Source: public-domain NASA video, or CC-BY with attribution — but first read NASA's media usage guidelines on
  recognisable people in commercial/advertising use. If that rules out identifiable people, use narrated footage
  with nobody identifiable on screen (which also fits the no-faces rule). No NASA insignia emphasis, no implied
  endorsement. Record URL + licence in `docs/saas/landing-d-sources.md`.
- The Shorts on the page are cut from that source by THIS product's pipeline (proof, not mockups). Cut more than
  three and keep only clips whose title matches their content, that carry no outro/housekeeping, and whose frames
  look right.
- Web budget: total media ≤ ~12 MB, lazy-loaded after the loader's critical set; H.264 MP4 + poster JPGs.

## Engineering constraints
- Template `saas/web/templates/redesign/d.html`, styles `saas/web/static/css/redesign-d.css`, scripts
  `saas/web/static/js/d/`, media `saas/web/static/media/d/`. Exported to `/preview/d/` by
  `scripts/saas_export_static.py --previews`. Never touches the live page until the owner approves.
- The CSP allows no third-party scripts or CDNs (vendored only). Brand name comes from config, never a literal
  (`tests/saas/test_web_pages.py` enforces it). Consent-gated analytics and Turnstile as in the existing templates.
- Accessibility: real text in the DOM for every line, keyboard reachable controls, captions/alt for media.

## The opening as built: how it differs from C (written before building)

C's opening was a real-time three.js ribbon of drawn podcast frames beside a normal text page: a split hero with a
paragraph and a form, a yellow underline, a transcript panel in mono with IN/OUT timecodes, a HUD bar (file name,
timecode, chapter, sound toggle), a light scanning words, and shards snapping into phone mockups. The owner rejected
all of it. D's opening keeps only the idea (a long video is cut on its sentences) and changes everything he saw:

| | C (rejected) | D (opening, scenes 0-3) |
|---|---|---|
| Picture | flat planes lit in real time; cartoon podcast hosts drawn in SVG | a pre-rendered Blender Cycles film: glass tiles with thickness and bevels, a dark lacquered floor with real reflections, haze, depth of field, motion blur |
| Footage | none (drawn frames) | the real NASA working copy, mapped as emission onto the tiles; every tile plays its own seconds of the source |
| Layout | page with 3D beside it, nav, paragraph, form above the fold | full-bleed film, nothing beside it; one line of copy per screen, no nav, no paragraph, no form in scenes 0-3 |
| The cut | shards fly into phone mockups | the strip parts at the four sentence boundaries where the pipeline really cut (run 46085200172); the unchosen pieces drop to the floor and switch off; each chosen stretch gathers into a deck whose thickness is its length and stands up into 9:16 |
| Chrome | HUD bar, timecodes, chapter labels, mono transcript, custom cursor, magnetic button | none: two tiny corner labels on the loader only; the sentence breaks are hairlines of light, never text or timecodes |
| Colour | yellow accent | near-black, warm off-white ink, one recording red used only for the blade; no yellow anywhere in scenes 0-3 (the Shorts' yellow word captions belong to scene 4 and are flagged there) |
| Real time | the whole scene | only what adds play: frame blending, the pointer as a light grazing the glass (from a rendered normal pass), drag to scrub, an idle playhead that breathes across each beat |

Checkable against stills: no nav, paragraph, form, timecode, chapter label, transcript text, drawn frame, mockup or
yellow appears anywhere in scenes 0-3.

What a pre-rendered film cannot do, said plainly: the footage on the tiles is baked into the frames, so it "plays"
only as the playhead moves (scroll, drag, the intro run and the idle breathing), and "the cut follows scroll velocity"
means the film advances at the speed you scroll and runs backwards (re-joining the strip) when you scroll back.

### Opening media budget (per visitor, one orientation)

| Set | Budget | Loaded |
|---|---|---|
| Critical (the loader counts these bytes) | <= 2.5 MB | before the cut: the intro frames plus every fourth frame of the rest, so scrubbing works at once |
| Rest of the film | <= 3.5 MB | after the cut, nearest the playhead first |
| Light pass (normals for the pointer light) | <= 0.6 MB | after the film, skipped on touch screens |
| Reduced motion / no WebGL | <= 0.6 MB | three stills instead of the film |

So the opening stays at or under ~6.5 MB for one orientation (desktop or phone frames, never both), leaving at least
5.5 MB of the page's ~12 MB for scenes 4-7. Scenes 4-5's three Shorts take at most 5.2 MB of that (4.4 MB as
encoded), loaded only as the visitor nears scene 4; the tests hold one camera's film plus the Shorts to 12 MB. Frames ship as a few packed bundles with hashed names (not hundreds of
files), indexed by a manifest the template versions through `asset()`.

### The opening as built (for the next session)

- **Film:** `scripts/landing_film/` (`film.json` holds the cut data, beats and render config; `prep.py` builds the
  tile atlases and the captionless vertical faces from the showcase edit list; `film.py` is the Blender scene;
  `encode.py` packs the frames). `.github/workflows/landing-film.yml` renders it on Actions: set `render.mode` to
  `stills` to judge a look (one job per frame), `full` for the whole film (a few hundred frames, two cameras, about an
  hour), or `draft: true` for a small noisy whole film. To fix a few seconds without another hour, add
  `"patch": {"base_runs": [<full run id>], "ranges": {"desk": [a, b], "phone": [a, b]}}`: only those frames render,
  laid over the base run's frames at encode (base frames expire after 3 days). The shipped film is the MrBeast
  film, landing-film run 46256694862 (`scripts/landing_film/film_mrbeast.json`), with the three Shorts from the
  `shorts` encode run 46260729346; their `film-web` and Shorts artifacts are what ship in `saas/web/static/media/d/`.
  (The NASA polish round, run 46145120281, is the fallback.)
- **Beats (film frames, 24 fps):** intro 1-40 runs on its own clock after the loader's cut; scene 1 rests on 40-58,
  scene 2 on 118-138, the blades fall on 138-162, the decks gather 180-212, roll upright 210-233, and scene 3 rests
  on 234-256. A rest is a slow camera drift, so the idle playhead can breathe across it.
- **Review:** `.github/workflows/landing-preview.yml` exports the preview, serves it under the production CSP and
  records desktop (1440x900) and phone (390x844) scroll-throughs frame by frame, plus stills and measurements
  (artifact `landing-preview`). `scripts/landing_preview/preview.json` can point it at a film run's frames instead of
  the committed ones.
- **Known limits:** LCP is the loader's number until the cut, then the first line once it rises. (D overrides the base template's `font_preloads` block, so it no
  longer downloads Archivo or Plex.)
- **Preview-only media:** `scripts/saas_export_static.py` copies `static/media/d/` only with `--previews`, so the live
  export never carries the film or the Shorts until D replaces the live page.

### Scenes 4-7 as built

- **4, "Every word, captioned."** The left deck the film ends on becomes the real Short: `film.json`'s `deck_faces`
  (measured in Blender with `film.py --dry`, per camera) says where the deck's face lands on screen, and the video
  starts exactly there, at the second the deck showed (`handoff_s`), then grows into the stage while the film dims
  behind it (still breathing). Tap to pause, drag the line under it to scrub, one button for sound (its dot turns
  recording red when on). The Shorts' yellow word captions are the product's real output, presented as output (a
  "Real output, as delivered" label and the credit), never page chrome: nothing else on the page is yellow.
- **5, "Ready to post."** The three Shorts on a shelf with their pipeline titles and a suggested time from the
  product's own rules (`saas/jobs/schedule.py` RULES, rules-v1: weekdays 12:00/15:00/19:00, weekends
  10:00/14:00/19:00, at least 30 minutes ahead, one window per Short), in the visitor's own time zone. The scroll
  moves the shelf card by card; a drag or flick moves it too, and it always settles on a whole card.
- **6, "₹0.30 a minute."** The per-minute price is the cheapest published pack's paise per credit (₹1,499 / 5,000 =
  29.98 paise, so 120 minutes reads ₹35.98); the range input (1-120 minutes) runs billing's charge rule (`charge_for`:
  max(source minutes, 3 x ceil(finished minutes))) with the most 30-second Shorts the source minutes pay for. There is
  no cap on Shorts per job (owner, 2026-11-30; until then the count stopped at 20, from 30 minutes, labelled ", the
  most from one video"), so the count keeps rising with the video (80 at 120 minutes), and a line under the price says
  more cost extra: "Or as many as the video holds: each extra minute of Shorts adds ₹0.90" (`redesign.d_more`: the
  multiplier times the price per credit). The server renders the whole range as a table (`redesign.d_quotes`, on the
  page as `data-quotes`) and `scenes.js` only looks rows up. The slider starts at 20 minutes. The free-tier line comes
  from the free plan's grant. (Until 2026-11-30 the count was floor(minutes x 60 / 90), which skips billing's rounding
  of finished minutes: at two minutes in three it named a Short more than the minutes pay for and a credit more than
  the minutes, e.g. 20 minutes as "₹6.30 for 13"; and it started at 30 minutes, on the unlabelled cap.)
- **7, the way in.** See story item 7.
- **Rest:** nothing scrolls the page by itself (the half-second "glide" onto the nearest beat is gone: it read as the
  page fighting the hand). Held still on a film rest for 0.7 s, the film drifts slowly across that rest and stops
  drifting the moment the hand moves. Behind scenes 4-7 the film is dimmed but never parked: scrolling through them
  sways its last 12 frames there and back twice, so a scroll inside a pinned scene is always felt.
- **Shorts media:** `scripts/landing_film/shorts.py` (job `shorts` in landing-film.yml) checks each source against
  the approved file's sha256, encodes 540x960 H.264 (GOP 60, so scrubbing stays cheap) with AAC, faststart, and
  posters, within 5.2 MB for all three. Videos load (preload auto) a little before their scene; posters are lazy
  images under the videos, so nothing competes with the loader.
- **Review:** `landing-preview.yml` exports once, then records desktop and phone in parallel with Google Chrome (for
  H.264), driving every control (sound, scrub, shelf drag, price drag; real touch events on the phone), and counts
  identical consecutive frames after the cut. A `gpu` job measures in real time on a macOS runner and reports the WebGL
  renderer string it really got. On `macos-latest` that is "ANGLE Metal Renderer: Apple Paravirtual device" (a
  virtualised Apple GPU; the only GPU-backed hosted runner tried, and not a phone or a mid-range laptop: the phone
  figure is desktop Chrome emulating a 390x844 viewport); headed Chrome there scrolled the whole
  page at a median 16.7 ms per frame, p95 18.1 ms (desktop 1440x900) and 19.5 ms (phone 390x844 at 2x), about 57 fps
  (run 46154610006). Headless Chrome on the same machine is much slower and is not the visitor's path. The Ubuntu
  numbers are SwiftShader (software GL): since the film keeps moving behind scenes 4-7, a software-GL visitor pays for
  a redraw there too (median frame 33 ms desktop, 67 ms phone; JavaScript per tick p50 6.4 ms on the phone pass, against
  0.2 ms for the same page on the Metal-backed runner, so the cost is the software GL, not the page's script).

### The execution pass (owner review, 2026-11-30)

The owner liked the concept and gave the execution 0/100: it lagged on his laptop (an Intel HD Graphics 4000 with 8 GB,
measured with `scripts/landing_preview/probe_local.mjs`), the scenes did not go with the scroll and were too fast to
read, the film's light lines ran over the wordmark, the first screen had no call to action, the price estimator
looked broken, and the waitlist and legal pages were weak. What changed, and why:

- **One clock** (`main.js`): once per display frame the page reads one scroll position and every scene computes what it
  shows from it; layout is measured only when it changes (resize, a ResizeObserver on the body, fonts). The old frame
  read `scrollHeight`, client rects and `offsetHeight` after writing styles, forcing a layout every frame.
- **Smooth, never hijacked** (`scroll.js`): wheel and keyboard set a target and the position follows it with a
  critically damped spring (~140 ms), so a mouse wheel's 100 px jumps no longer step every scene; touch, the
  scrollbar, find and anchors are the browser's own.
- **Readable pacing** (`story.js` `storyMap`/`LINE_WINDOWS`, the CSS heights): every line is fully readable for a screen
  of scroll or more (they had 0.6), every film rest gets a screen or more, the blades fall over a full screen. Each
  of scenes 4-7 scrolls in, pins for its stretch, and scrolls away with the page; the shelf steps card by card with a
  hold on each.
- **The film off the main thread** (`stage.js`, `film-worker.js`, `film.js`): the renderer runs in a worker on an
  OffscreenCanvas (the same code on the main thread where there is none). A frame is decoded once, uploaded once into
  a ring of 14 GPU textures and closed: no cache of ~28 decoded bitmaps (~100 MB) any more, and no texture upload on
  the scroll's thread. Behind scenes 4-7 the dimmed film renders at 60% of the pixels. A machine that cannot hold
  its display's own frame rate while moving drops the pointer light, then pixels, never the motion.
- **A header** (d_plus): a band of the stage's own black with the name and the way in; the stage and every pin start
  below it, so nothing ever passes under the name.
- **The way in from the first screen**: a primary button under "Long video in." and a small one in the header, with
  the same target as scene 7 (the form, Google's sign-in or /signup, as the launch mode says). In waitlist mode it
  cuts to the form (down to black, jump, back up) rather than flying through the film, and puts the cursor in it.
- **The waitlist stays on the page**: the form (opted in with `data-waitlist-inline`; every other page keeps
  `/waitlist/thanks`) shows working and error states in D's colours, then turns into its confirmation in place: your
  place in line and your link to move up, with a copy button. Turnstile is drawn dark.
- **Checks** (`landing-preview.yml` job `checks`, `capture.py --perf`): a scroll through the whole page with real
  input and the CPU throttled 4x (long tasks, frame intervals, a Chrome trace), whether the page goes with the scroll,
  the wordmark against every scene element at twelve viewports from 360x640 to 1920x1080, a call to action in the
  first screen, and the price swept minute by minute. The live page before this pass failed every one of them
  (run 46303404904).
