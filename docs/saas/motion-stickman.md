# Stickman Shorts: the directing-stickman-videos Code Engine route

Status: December 2026, branch `team/stickman-motion` (cut from `team/blender-motion`). One sample: the lightning
story (Roy Sullivan, struck seven times). The owner paused Blender spending after v4 ("characters sitting on nothing,
a set that doesn't fit the story, long static holds"): generic motion capture in 3D has a ceiling. This route draws
expressive stickmen in code over painted sets, through the installed skill `directing-stickman-videos`, Code Engine
(B), style **B2 Colorful Hand-Drawn** (warm paper, fine ink stickmen, colourful illustrated settings), native 9:16.

## Pipeline

1. **Script**: the v4 winner (`app/motion/blender/samples/story3d_lightning_en.json`; five drafts, a viral rubric,
   the fact-check).
2. **Voice**: Orpheus 3B `orpheus_dan` on a Colab **T4** (`scripts/colab/narration_job.py`: the worker's `tts` step,
   float16 on a GPU without bfloat16, Whisper word times on the CPU). 13 minutes, **0.18 units**; the machine is
   released and `colab usage` shows 0 assignments.
3. **Sound** (`app/motion/stickman/sound.py`): the story3d engine unchanged (`pipeline.plan_voice`, a split of
   `voice_plan` so a voice spoken elsewhere can be used; `audio.foley`; `pipeline.soundtrack`): the lines on the
   story timeline with a breath before the twist, each place's ambience, what the narrator names (thunder on
   "lightning" and "struck", the truck), the music arc (a build bed, silence at the twist, an ironic payoff bed on
   its downbeat), -14 LUFS. Committed as `app/motion/stickman/lightning/mix.flac` + `timing.json`.
4. **Sets**: five painted backgrounds (`app/motion/stickman/lightning/bg_*.jpg`) from Cloudflare Workers AI FLUX.1
   schnell, a project-local adapter on its free allocation (the agent's own image tool had no balance), prompted
   in B2's look. Each shot frames its set differently (`lightning.bg` zoom and centre), so returning to the lake
   never repeats a shot.
5. **Cast and props** (`app/motion/stickman/draw.py`): code-drawn transparent sprites in B2's drawing grammar
   (round heads, dot eyes, fine wobbly ink): every pose is a whole contact pose (fishing, struck, shrug, point, pour,
   swing, hanging laundry, driving), faces for neutral, shock, dazed, annoyed, smug, worried; Roy's ranger hat is his
   identity; props (rod, trout, bolt, spark, flame, smoke, front-view truck with an open windshield, windshield
   close-up frame, can, splash, stick, laundry, foot and toenail, bear walking, rearing and fleeing).
6. **Project** (`app/motion/stickman/lightning.py`): the skill's B2 manifest. Each shot starts on the word that
   motivates it; props are held by their grip in the drawn hand (`held`: the runtime turns a layer about its corner,
   so each key moves it to keep the grip in the hand); a pose change is a 0.16 s cross-fade with a small jolt, never a
   hard swap; strikes are a bolt from the sky band down behind the caption plus a spark where it lands; every actor
   breathes or acts so no principal picture is still for 2.5 s (the runtime enforces it).
7. **Render**: GitHub Actions on github.com/sarthakdev143/doomscroller (`.github/workflows/stickman-render.yml`,
   concurrency group `serial-stickman`): a sparse checkout of the skill pinned at `c39778a`, `npm ci`, `doctor`,
   `validate` (the portrait paint diagnostic must pass), `preview` over the whole film. ~4 minutes, free.

**Captions slightly above centre** (the owner's placement) is not a B2 setting: B2 puts its ivory label under all
the action. `app/motion/stickman/runtime.py` patches the CI checkout (never the installed skill) with
`portrait.caption_center`: the caption is centred at that height and the native regions must stay clear of it,
above (the sky band: handwritten facts, the top of each bolt) or below (the ground: the cast). Three exact
replacements; a changed runtime fails loudly.

## The critic (`app/motion/critic.py` `review_video`, `python -m app.motion.stickman.review`)

On the decoded MP4: flashes (`quality.flashes`), pops (a frame-to-frame change 5x its surroundings inside a shot),
repeated shots (16x16 difference hashes of the shots' middle frames). Per shot, a vision model sees three frames
(just before the shot's main event, just after it, its end) against the line and what the shot must show, and lists
defects; under 7/10, or any defect, fails the shot. A busy vision chain is **waited for** (AIBusy carries the
balancer's time until the first route frees, `VISION_WAIT_S` 15 minutes a shot) instead of skipped; unjudged
counts as a failure.

## Result (six renders, five critic rounds)

No flashes, no pops, no repeated shots, every shot judged. The vision model's scores rose from 3-7 to 5-7, but no
round passed: the critic still fails 13 of 15 shots on defects such as:
- the bolt is split by the caption band (the cost of captions above centre);
- characters are small, because the ground below the caption is 786 of 2276 units;
- the dangling trout hangs over grass, since the water sits behind the caption;
- a prop is near but not in a hand (the can);
- the laundry is not on the painted clothesline.

Under the owner's rule, the sample is a candidate for diagnosis, not a Short to publish.

Cost: 0.18 Colab units (the narration), GitHub Actions and Cloudflare's free allocations.
