# The home page as a story (direction E)

The home page (`saas/web/templates/redesign/e.html`, data from `saas/web/redesign.py` `e_context`) says one thing:
**the last clipping tool you'll need**, and then proves it chapter by chapter. It never says "best": each chapter
shows the output, the number or the source, and the reader draws the conclusion. Plain words, the Inter look, the dark
stage, the shared footer and motion (`static/css/site.css`), reduced motion respected, mobile first.

## The arc

1. **Hero: the claim.** "The last clipping tool you'll need." The lede names what it does past a vertical clip, and says
   each chapter below carries its proof. The real Short plays (sound on request); the trailer (landing D's film) waits
   behind a button. Google's button for the waitlist; the header's shows once the hero's has scrolled away.
2. **At a glance.** Six numbers, all data: price per minute, free Shorts, formats, languages, no cap, link sources.
3. **How it works.** Three steps, so the reader knows the basic job before the chapters build on it.
4. **The chapter index** (`#features`, tracked as `story`). Every chapter, numbered, with its state from the code: "Live", or "Coming" when its
   flag is off. A chapter whose feature does not exist in the code is not listed and not shown.
5. **Chapters 1-8**, each in the same shape: *the problem* (one muted line), *what it does* (a short paragraph), *the
   proof* (an output, a number from the product, or a source).
6. **Pricing** (the catalog's packs and plans, the Autopilot plan only when it is on sale), **questions**, **the way in**.

## The chapters

| # | Section (track) | Problem | What it does | Proof shown | Data |
|---|---|---|---|---|---|
| 1 | Moments (`moments`) | A long video hides the few minutes worth sharing; finding them by hand takes longer than the video. | Reads the speech and picks moments with a hook and an ending, cuts on whole sentences, framed on the speaker; little speech: cuts on motion, sound and scene changes; a prompt cuts only what matches. | The three real Shorts the pipeline cut, with their hooks and lengths. | `static/media/d/shorts.json`; `JobOptions` (`prompt`) |
| 2 | Finished (`finish`) | A raw cut still needs captions, sound and a title before it can go out. | Six caption looks, B-roll, reaction memes, sound effects, music, your brand kit, four frames from one cut, and the words to post. | Each caption style's still; the four frames; the hero Short's own title, description and hashtags. | `CAPTION_STYLES`, `JobOptions` fields, `shorts.json` |
| 3 | Languages (`languages`) | Your viewers don't all speak the language you recorded in. | Clips speech in every registry language; word-by-word captions only where timings are proven; up to N more caption languages per Short, not billed. | Every language name; the word-by-word ones marked. | `app/clipper/languages.py` via `language_facts()`, `MAX_CAPTION_LANGUAGES`, `content.hindi_copy` |
| 4 | Highlights (`highlights`) | Some stories don't fit in a minute: a match, a podcast, a week of streams. | One video or up to 10 links into one 16:9 video of 3, 5 or 10 minutes, with chapters. | The minute options, the link limit and the exact price rule. | `highlights_terms()`; shown only when `output` allows `highlights` |
| 5 | The editor (`app`) | An AI cut is never exactly the one you'd make. | Cut words from the transcript, change captions, hook, logo, memes and sound, render again. | The app's own screenshots on seeded demo data; free re-renders. | `static/media/e/`, `rerender_free_per_clip` |
| 6 | Autopilot (`autopilot`) | Posting every day is a second job. | Watches your own channel; each new upload becomes Shorts queued at your times; the channel brain judges each Short and pauses on a flatline. Posting: "coming as each platform approves" until a platform's flag is `on`. | The plans that include it (channels, Shorts a day, price), the feed interval, the judging delay. | catalog plans (filtered by `policy.on_sale`), `saas.autopilot.runner` constants, `publish_settings` |
| 7 | API and MCP (`api`) | Your own tools and assistants should be able to make Shorts too. | A REST API and an MCP server on every paid plan. | The number of endpoints and the MCP tools' names. | `content.API_ENDPOINTS`, `content.MCP_TOOLS`, catalog `features.api` |
| 8 | The price (`compare`) | Clipping tools price in credits that are hard to compare. | Per minute of video, in rupees; a failed job uses no credits; no refunds; GST excluded. | Opus Clip row by row and every tool's lowest price per minute, each linked to its source; "the lowest here" only when the data says so. | `content.RIVALS`, `content.PRICE_ONLY`, the seed catalog, `policy` |

## Layout (owner, 2026-12-03)

- The trailer: a full-width card (its poster, a big play mark, "Watch the N-second trailer", N read from the MP4's
  header by `redesign.mp4_seconds`) right after the facts at a glance; it opens the shared modal `#e-film`. The small
  hero link stays.
- From 1024 px every chapter is two columns: words on one side, proof on the other, alternating (`e-split`,
  `e-split--flip`: moments, languages, highlights, Autopilot, API), or a wide proof full width under a two-column
  heading row (`e-headrow`: finishing, the editor, the price; also the index and pricing). Phones stack.
- Section spacing is about a third tighter than the first story page (`--e-sec`).

## Flags

- A chapter exists only when its feature does (`highlights` in the job options' `output`, `caption_languages` in the
  job options). Autopilot shows "Coming" when no listed plan includes it.
- `SAAS_AUTOPILOT_ON_SALE` (default off): the Autopilot plan is listed on the home page, /pricing and the content pages
  only when it is on. Read once, in `saas/web/policy.on_sale`; the deploy script sets it.
- Posting: Autopilot claims posting only for platforms whose `SAAS_PUBLISH_*` flag is `on`.

## Rules

No stock filler, no testimonials, no counters, no logos of others. Every figure is the catalog's, config's, code's or a
source's (tests/saas/test_web_redesign_e.py, tests/saas/test_web_home_story.py).
