# Long highlights

The second thing a customer can make, beside Shorts: one 16:9 video with chapters, condensed from

- **one long video** (a cricket match, a podcast, a stream) into a 3, 5 or 10 minute highlights cut, or
- **several links** (up to 10, e.g. many videos of one creator) into one "best of" video.

It is not a second pipeline. A highlights job is a job like any other (`options.output = "highlights"`): the same
`POST /api/jobs`, stages, AI-capacity waits, cancellation, notes, failure codes, render backends, storage, retention,
billing rule, job page, publish package, API and MCP. The moments come from the clipper's own pickers
(`app/clipper/moments.py`), the cut is laid out and rendered by the long-form engine the owner's compilations use
(`app/longform/planner.py` ordering, `app/longform/render.py` 16:9 renderer, `app/longform/thumbnails.py`). The new
code is the glue: `app/longform/highlights.py`.

## Finding the moments

Per source, in one pass (`app/longform/highlights.py highlights_to_directory`):

1. **Fetch and probe** each link through the clipper's network guard (`ingest.customer_source`), exactly as a Shorts
   job does. An upload is a file already on disk.
2. **Transcribe** (`app/clipper/transcribe.py`, the job's language hint). A failed transcription is a note, not a
   failure: the source takes the visual path.
3. **Signals** (`app/clipper/signals.py`): per second, motion, loudness (crowd roar, commentary getting louder),
   loudness onsets (a shout, a bat on ball) and scene cuts (replays). Their blend is `Signals.interest()`.
4. **Speech moments** (`moments.pick_speech`): the AI judge reads the transcript and proposes whole-sentence passages
   of 20 to 60 s, each scored 0-100 with a title written from what is said. Only those at 60 or above are kept (Shorts
   use 75: a highlights cut wants the good moments, not only the viral ones). No AI configured: the rule-based picker,
   titled by the passage's own first sentence.
5. **Visual top-up** (`moments.pick_visual`), only when speech leaves the source short of its share of the target
   length, or there is no speech at all: the windows with the most measured activity (the signals above; end credits
   excluded), re-ranked and titled by a vision model when there is one, never overlapping a speech moment. For a match
   with commentary this is where wickets and goals without much talk come from; for a stream without speech it is all
   of it.

The code has no score-graphic (scoreboard OCR) detector, so none is used.

## Honest output

- Every chapter title is the judge's title for that stretch of transcript or frames, or the passage's first
  sentence, or, for a window nobody titled, its place in the source ("At 1:12:40"). Nothing is written that was not
  said or seen; no voice-over, no invented scores or names.
- Fewer than three strong moments, or less than 45 s (or a quarter of the target) of them: the job fails with
  `no_highlights` ("This video doesn't have enough strong moments for a highlights cut") and the hold is released by
  the normal failed-job path. A cut that comes out shorter than asked says so in the job's first note ("This video had
  6 strong moments, enough for 3:40 of highlights.").

## Choosing and ordering

- **Length:** 3, 5 or 10 minutes (`options.minutes`, default 5). Moments are taken best first until the next one
  would pass the target (each counts its length plus the 0.16 s transition, with 2 s to spare), so the video never
  runs past it. The renderer also trims long silences inside each moment, which only shortens it.
- **One link: chronological.** A match or a podcast plays in the order it happened.
- **Several links: a story arc.** The long-form engine's energy curve (`planner.order_energy_curve`: the second
  best opens, the middle alternates, the best closes), then each source's own moments back into their order
  (`planner._enforce_source_chronology`). No extra AI call.

## The video

- `app/longform/render.render_compilation` with `format_kind="highlights"`: native 1920x1080, each chapter opened by
  the 0.16 s dark transition and a whoosh (when sound effects are on), a top-left lower-third pill with the chapter
  title for its first 3 s, gentle silence trimming, -14 LUFS loudness. No cold-open teaser (it would repeat a moment
  and make a sub-10 s first chapter YouTube refuses), no voice-over, no end screen, no music.
- Free tier: the plan's watermark text sits top-right for the whole video (the renderer's brand line).
- Chapters (`[{start_s, end_s, title, source_index, source_title, source_url, source_start_s, source_end_s}]`) are
  measured from the render, so the timestamps match the file to the frame of each transition.
- **Captions:** none in this version. The long-form renderer has no caption track and its silence trimming moves
  words; burned captions would need the Shorts caption engine on a 16:9 canvas. Left out on purpose.
- **9:16:** not offered. The edit is 16:9 (lower-thirds, pan) and a vertical version would be a second render, not a
  crop of the same one; Shorts are the vertical product.
- **Thumbnail:** 1280x720, the sharpest, best-exposed frame (faces weigh in) of the chapters' middles, with the title
  in the long-form engine's hero style and a "HIGHLIGHTS" pill. No AI image call.

## Several links

- `POST /api/jobs {source_urls: [...]}` (2 to 10 links; `options.output` must be `highlights`). Each link is checked
  (SSRF, platform, playlist, live, DRM) and probed at creation exactly as a single link.
- **Deduplicated** at creation: two links to the same page (same `webpage_url`) or the same video re-uploaded (same
  title and length to the second) are refused with 400 `duplicate_source`, naming the second.
- **Attributed:** every chapter carries its source's title and link, and the publish description ends with a
  "Clips from" list of every source used.
- Fetched one after another on this machine (YouTube blocks runner addresses), so a multi-link job always renders
  locally; a one-link highlights job can render on a GitHub runner like a Shorts job.

## Billing: one rule with Shorts

A job costs `max(ceil(source minutes), 3 x ceil(finished minutes))` (`service.charge_for`). A highlights video is a
finished output of its length; its source minutes are the total of every link. A highlights cut condenses: the
target may be at most a third of the source (`SAAS_FINISHED_MINUTE_MULTIPLIER`; 400 `source_too_short` otherwise:
"Highlights of 5 minutes need at least 15 minutes of video"). So the source term always wins, and the quote shown
before running is exactly what is charged: the total source minutes, rounded up. The job reserves that at creation
(the free tier also counts one Short), settles it when the video is made, releases it when it fails or is canceled.

## The editor

The highlights video opens in the chapter editor on its job page (it has no captions, memes or 9:16 frame for the
Shorts editor to draw). Each chapter can be kept or dropped and retitled; saving queues the same re-render job the
Shorts editor queues (`POST /api/clips/{id}/render {spec: {chapters: [{keep, title}, ...]}}`), with the same free
re-renders, credit cost after them, versions and one-at-a-time rule. The engine keeps a clean excerpt of every chapter
beside the video (`<stem>_assets/ch_NN.mp4`, deleted with the clip), so a re-render never needs the source again.

## Publish package

`GET /api/clips/{id}/package` for a highlights video has one platform, `youtube`: the title (100), a description with
the chapter timestamps YouTube turns into chapters, then the "Clips from" sources and the hashtags (5,000), the tags
(500 characters), the 1280x720 thumbnail, and suggested posting times. The zip carries `youtube.txt`.

## AI budget

Per source, one judge request (plus at most two top-ups when it found too few, as for Shorts), and one vision request
only when speech left the source short. Titles, description, tags, ordering and the thumbnail use no AI. A job the AI
cannot serve waits in the queue (`waiting_ai`) like any other.
