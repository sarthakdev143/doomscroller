# Motion engine: script JSON in, a finished Short out

Status: December 2026, branch `team/motion-int`: the visuals (`team/motion-visuals`), audio (`team/motion-audio`,
see `motion-audio.md`) and product (`team/motion-product`, see `motion-product.md`) branches as one system.

## 1. The contract

```
script JSON  ──►  app.motion.pipeline.render_script(script, lang, tone, out_dir, voice=, watermark_text=, on_stage=)
 (schema 2)      voice_plan (voice, Whisper word timings, counters, reveal, music placement) → timing_props →
                 Remotion frames + captions → soundtrack (music, SFX, ducking, -14 LUFS) → mux → quality gate
                 ──►  out_dir/<name>.mp4 + <name>.jpg + report.json + audio.json
```

`pipeline.render(template, topic, lang, tone, out_dir, voice)` is the CLI and samples' wrapper: it writes the script
(one AI call) or reuses `out_dir/script.json`, then calls `render_script`.

- **In:** a script JSON (section 3), either written by `app.motion.script.write` (one AI call) or placed in
  `out_dir/script.json` beforehand (then no AI call is spent: the product's "edit the script, re-render" path).
- **Out:** `out_dir/<out_dir name>.mp4` (1080x1920, H.264 30 fps, AAC 48 kHz, -14 LUFS) and `report.json` with the
  timings and the quality gate (`quality.ok`, section 6). Also `contact.png` (18 frames) and `thumbnail.jpg` (frame 0).
- **Render only on GitHub Actions** (`.github/workflows/motion-spike.yml`), never on a laptop.

Inside the pipeline the Remotion step gets **props** = the script plus timing, and returns a silent mp4:

| Prop | Who fills it | Meaning |
| --- | --- | --- |
| everything in the script | script / product | section 3 |
| `template`, `lang` (`en`/`hi`/`mr`), `tone` | pipeline | picks the composition, fonts (Devanagari for hi and mr), palette family |
| `fps`, `duration` | pipeline | 30; seconds |
| `scenes_t: [{start, voice, end, count}]` | `pipeline.timing_props` | one per narration line: the beat opens at `start`, the voice line starts at `voice`; `count` = the counter window `[start, end]`, ending as the number is said (null: no counter) |
| `words: [{text, start, end}]` | `pipeline.timing_props` | caption words: the script's own text, timed by Whisper on our own voice (`audio.align`) |
| `reveal`, `drop` | `pipeline.timing_props` | when the payoff is said (ranking #1, biggest size; else the cut after the hook), and where the music drops |
| `layout` | pipeline | `app/motion/remotion/src/layout.json` (section 5) |
| `watermark` | pipeline | the free plan's mark, one small line above the title zone; empty = none |
| `assets.models` | `render.mjs` | the model keys that downloaded |
| `gl_scale` | optional | WebGL resolution scale (default 0.7 of 1080x1920; facts 0.55, timeline 0.6) |
| `style: {palette, transition, seed}` | optional, product | pin the look (section 4); empty = picked from the title |

Run by hand (on a runner): `node app/motion/remotion/render.mjs job.json`, job = `{props, out, boxes, cache,
concurrency}`. Studio preview (any machine with a GPU, not the owner's laptop): `cd app/motion/remotion && npm ci &&
npx remotion studio src/index.jsx` (each composition opens on its committed sample with evenly spread timing).

## 2. Templates

Every template is a React composition in `app/motion/remotion/src/templates/`, sharing `src/lib/` (stage, camera,
layout, captions, models). Each beat (narration line) has one camera move; the first frame is a composed poster
(title plus the full 3D set), never black.

| `template` | Composition | What it shows | Camera plan (shot-director vocabulary) |
| --- | --- | --- | --- |
| `ranking` | `Ranking.jsx` | N items smallest to biggest as real 3D objects on lit pedestals; the card counts each value up | hook: line-up in silhouette, slow push · item: travel, then orbit / push / crane cycle, bounce + floor shockwave reveal · #1: held a beat as a silhouette, tilt up if tall, sparkle burst · outro: pull-back reveal at true scale, labels |
| `sizes` | `Sizes.jsx` | 3D size comparison: real objects side by side at true scale, metre grid, "17.6x Human" ruler | hook: low eye-level across the silhouettes · each beat: the new object rises and the camera pulls back until everything so far fits (continuous zoom-out) · outro: slow orbit |
| `facts` | `Facts.jsx` | kinetic facts: a 3D hero per beat (model or emoji tile) on a plinth with a halo, stat beats count up | gallery of heroes; each beat one move from a seeded cycle (orbit, push, crane, rise); travel between them by the video's transition |
| `barrace` | `BarRace.jsx` | bar-chart race: glossy 3D bars in the stage zone, the year huge in the info zone, the leader pill | locked-off frontal with a slow sway; push in on the final standings |
| `map` | `MapCompare.jsx` | true size of countries: real outlines (Natural Earth) in an equal-area projection, extruded and stacked, smallest on top | top-down crane; each bigger country rises underneath and the camera pulls back to fit · outro: orbit |
| `timeline` | `Timeline.jsx` | a glowing path with a milestone (model or tile) per event, light pulses running forward, year counting up | hook: crane over the path · beats: track to the milestone, push or small orbit, the next ones out of focus behind · outro: pull back |
| `globe` | `Globe.jsx` | a 3D Earth (Natural Earth land, atmosphere, stars) with pins | hook: the globe turning · beats: a great-circle flight to the place (lifting off mid-way), then a push in while the pin pulses · outro: pull back, visited pins labelled |

## 3. Scene JSON schema (version 2)

Every script has `schema: 2`, `template`, `title` (2-5 words, max 40 characters). Every narrated field is `say`
(numbers written as words, the voice reads them). Narration order = scene order: `hook`, then one line per entry of
the template's list, then `outro` (except `facts`, which narrates its `scenes`). `app.motion.script.clean` is the
validator: anything it drops never reaches a template. Optional on every list entry: `model` (a key from
`app/motion/remotion/src/models.json`) to force a model.

```jsonc
// ranking and sizes: items ascending by value (clean sorts them), 3-8 items
{"schema": 2, "template": "ranking", "title": "Richest People Ever", "unit": "net worth today",
 "hook": "...", "items": [{"name": "Bill Gates", "emoji": "💻", "value": 130, "shown": "$130B", "say": "..."}],
 "outro": "...",
 "model": "gold",          // optional: one model for every item (else: unit, emoji, name, then an emoji tile)
 "measure": "volume"}      // optional ranking only: "volume" (cube-root size, for money and mass) or "linear"
// sizes: same shape; value is in METRES, unit "height" or "length"

// facts: 4-8 scenes; kinds hook | fact | stat | outro
{"schema": 2, "template": "facts", "title": "...", "scenes": [
  {"kind": "hook", "say": "...", "headline": "...", "emoji": "🌕"},
  {"kind": "stat", "say": "...", "headline": "...", "emoji": "🌊", "number": 33, "prefix": "", "suffix": "%", "label": "of today's tides"}]}
// headline is shown only when none of its words is in the say line (no word twice on screen)

// barrace: 3-8 series, >= 2 frames (oldest first, one value per series, same order), >= 1 beat
{"schema": 2, "template": "barrace", "title": "...", "unit": "millions of people", "hook": "...",
 "series": [{"name": "India", "emoji": "🇮🇳"}], "frames": [{"label": "1950", "values": [357]}],
 "beats": [{"say": "..."}], "outro": "..."}

// map: >= 2 countries, ascending by area; name = common English name (Natural Earth names and common aliases: USA, UK)
{"schema": 2, "template": "map", "title": "...", "hook": "...",
 "countries": [{"name": "Japan", "flag": "🇯🇵", "shown": "377,975 km²", "say": "..."}], "outro": "..."}

// timeline: >= 3 events, oldest first
{"schema": 2, "template": "timeline", "title": "...", "hook": "...",
 "events": [{"year": "1969", "title": "Moon landing", "emoji": "🚀", "say": "..."}], "outro": "..."}

// globe: >= 2 places; lat/lon in degrees, north and east positive
{"schema": 2, "template": "globe", "title": "...", "hook": "...",
 "places": [{"name": "Vostok Station", "emoji": "🥶", "lat": -78.46, "lon": 106.84, "shown": "-89.2°C", "say": "..."}],
 "outro": "..."}
```

Samples: `app/motion/samples/*.json`; the workflow renders one per template (`ranking_hi`, `facts_en`, `sizes_en`,
`barrace_en`, `map_en`, `timeline_en`, `globe_mr`), the others on request. The samples' figures were written from
general knowledge, not by the AI chain; the product's fact-check pass runs on AI scripts. `ranking_hi`/`ranking_mr`
no longer list Tokyo Skytree (a tower, not a building): Ping An Finance Centre (599 m) takes its place.

## 4. Look and variety

`src/lib/look.js` picks per video, seeded by the title (or pinned with `style`): one of 8 graded palettes (sky
gradient, floor, fog, accent, rim light, saturation and warmth; the tone narrows the choice: dramatic → ember /
midnight / steel, funny → candy / royal / mint / sunset ...), a camera transition between beats (`glide`, `whip`
with a lens kick, `arc` over the set), the orbit direction, the lens (30/34/38°), how cards enter (spring or slide)
and where each template starts its cycle of camera moves. Two videos in the same template and tone rarely share
palette, lens, transition and move order.

Polish on every frame: three.js r187 through `@remotion/three` (React Three Fiber 9), image-based reflections (a
PMREM room), a key light with soft shadows that follows the subject, a rim light, fog in the horizon colour, then a
post chain: depth of field focused on the subject (an 8-tap disc blur reading the main pass's depth buffer), bloom on
emissive accents only (threshold 1.0), NeutralToneMapping, FXAA, and a grade (saturation, warmth, vignette, fine
grain). Card entrances and caption pops are Remotion `spring()`s. No white flashes (house rule; the #1 reveal is a
floor shockwave and a sparkle burst).

Render cost, measured on the 4-core runners (software GL, no GPU), 60-frame benches: three.js's BokehPass (it
re-renders the scene for depth and takes ~40 taps) and 4x MSAA each cost about 1 s per frame; bloom ~0.6 s; shadows
~0.4 s. The shipped chain (depth-buffer DOF, FXAA, 1024 shadow map, WebGL at 0.7 of 1080x1920) runs at 0.5-0.9 s per
frame with 4 Chrome tabs. Concurrency 2 is slower; 8 ran out of memory. Run 47228286742 (all nine samples), whole
pipeline per Short: barrace 22 s → 9 min, globe 36 s → 9 min, sizes 35 s → 9.5 min, ranking 32 s → 10 min, map 32 s →
12.5 min, ranking_hi 45 s → 14 min, timeline 38 s → 14 min, facts 35 s → 15.5-17 min; plus ~2 min of runner setup.
Facts and timeline sit at the edge of a 15-minute budget: lowering `gl_scale` to 0.6 is the first lever.

Remotion packages: `remotion`, `@remotion/three`, `@remotion/google-fonts`, `@remotion/layout-utils` (text
measuring for the fit and label layout), `@remotion/bundler` + `@remotion/renderer` (render.mjs), `@remotion/cli`
(Studio, browser download). Not used, on purpose: `@remotion/transitions` (its presentations crossfade or slide two
scenes at once, which puts two cards' words on screen together or drags them through the caption band; beats change
with camera transitions and cards exit before the next enters) and `@remotion/media-utils` (the audio is mixed by
the pipeline after the picture, so nothing in the composition reads audio).

## 5. Layout: nothing overlaps the captions or other text

The zones (`app/motion/remotion/src/layout.json`, the only copy; Python reads it in `app/motion/quality.py`):

| Zone | Pixels (1080x1920) | What goes there |
| --- | --- | --- |
| platform-safe area | x 54-918, y 96-1536 | all text. The right 15% (button rail) and bottom 20% (title, channel, music) of YouTube Shorts, TikTok and Reels stay free |
| text column | x 162-918 | centred text (titles, cards, captions) |
| title | y 104-330 | title / kicker |
| info | y 340-736 | the beat's card: rank, name, counting value, year, stat |
| **caption band** | y 750-970, centred at 860 | captions only, just above the middle of the frame |
| stage | y 984-1536 | the 3D subject's floor, bar-race rows, floating labels |

The 3D picture fills the whole frame behind everything (the subject is lens-shifted to sit just under the centre);
only text is zoned. Labels that follow 3D objects go through `placeLabels` (`src/lib/layout.jsx`): nudged up or down
until clear of the band, the safe-area edges, the fixed text and each other, else hidden. Bar-race rows that cross
during an overtake hide the smaller one's words until they separate. Cards leave before the next one enters
(never a crossfade, which would put two cards' words on screen at once).

**Captions** are drawn by Remotion (`src/lib/captions.jsx`), not burned in with libass any more: word-by-word in
groups of up to 3 words and 2 lines, the spoken word in the accent colour, grown 6% (never more: a 1.18 pop on a long
word once swallowed the gap and read "THEBIGGEST"), words 0.34 em apart, fitted to the column and the band. Every word
is its own `.txt` box, so the overlap gate fails any frame whose caption words touch. There is no caption style
option. Why Remotion over libass: the per-frame overlap check sees the real caption box, the captions share the
templates' fonts (Montserrat, Noto Sans Devanagari) and Chrome's text shaping for Hindi, and they animate with the
same springs as everything else.

## 6. Quality gate (`app/motion/quality.py`, a workflow step)

- **Overlap**, every frame: the page reports each visible text box (`.txt` elements; `BoxReporter` logs them,
  `render.mjs` collects them into `boxes.json`). Fails if a caption leaves the band, other text enters the band or
  leaves the safe area, or two text boxes touch. A frame with no report also fails (the check must have run).
- **Flash**: a full-frame luma jump of 40/255 or more that comes back within a third of a second.
- **First frame**: frame 0 must not be black (mean luma >= 20) and must have contrast (range >= 80): it is the
  thumbnail.
- **Loudness**: the final mp4's integrated loudness (ffmpeg `ebur128`) within 1 LU of -14 LUFS.
- **Contact sheet** `contact.png` and `thumbnail.jpg` in the artifact, for review.

## 7. Models

`src/models.json`: 42 CC0 glTF models from poly.pizza (Kenney, Quaternius and a few others, each listed as CC0 1.0
on poly.pizza, checked 3 Dec 2026): houses, castles, vehicles, animals, people, money (gold bars, coins, bags), phones,
food, trophies, trees, mountains; plus 12 drawn forms (6 planets, skyscraper, satellite, sputnik, battery, ice,
hourglass). poly.pizza answers HTTP 403 to datacenter IPs (GitHub's runners included), so a curated 31 of them (the
small ones) are committed in `app/motion/remotion/models/`; `render.mjs` tries the other 11 remotely (they load wherever poly.pizza is
reachable). Picking order: the entry's `model`, the script's `model`, a money-type `unit` (worth, revenue, GDP ...),
a word of the name (specific words first: "Sputnik", "space station", "tower", "टावर"), the emoji, then a word of the
narration (facts); otherwise a glossy emoji tile. In a ranking, items with no model borrow models of the family most
items have (a line-up of towers stays towers).

Never a model of the wrong kind (the review found Mecca's clock tower and Shanghai Tower drawn as a medieval castle,
Tokyo Skytree and Merdeka 118 as glass boxes, Burj Khalifa as a short office block, Sputnik as a sci-fi spaceship):
- Every building and tower is a **procedural skyscraper** (`assets.jsx::skyscraper`): 1 unit tall and about a ninth
  as wide, so a ranking scales them to their true height ratio; 3-5 tiers stepping back, lit windows, a crown, a spire
  and a beacon; the item's name picks square setbacks, a round twisting stack or a tapering needle.
- Satellites, space stations and space telescopes are a **procedural satellite** (foil bus, solar wings, dish);
  Sputnik its own polished ball with four swept antennas.
- Drawn too: battery, ice cube, hourglass and the planets. A download that fails falls back to a form of the same kind
  (gold stack, figure, phone) or the emoji tile, never to another kind's form.
Adding a model: an entry in `models.json` (and its emoji and words), and its `.glb` in `models/` if it should work on
the runners.

## 8. Licences

Remotion: free for individuals and companies of up to 3 people, including commercial use; a company licence is
needed above that (remotion.dev/license). This was the owner's call (December 2026); the spike doc's reservation
about a SaaS that renders for customers still applies and must be settled before launch. three.js, React Three Fiber
and React: MIT. Models: CC0. World map: world-atlas (ISC) of Natural Earth (public domain). Fonts: Google Fonts, OFL.
