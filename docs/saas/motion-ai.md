# Motion AI: cinematic "story" Shorts from generated stills

Status: December 2026, branch `team/motion-ai`. A prototype. **Not yet close to the Zack D. Films reference**
(`motion-reference.md`); this doc says what was built, what was measured and what blocks it.

## Pipeline (template `story`)

1. **Script and shot list** (`app/motion/script.py`, `_STORY`): one AI call writes a third-person story (event first,
   one character, the mechanism explained as it happens), 1-3 characters with fixed looks, and per scene 2-4 shots
   (an English image prompt and a camera move). `review.check` fact-checks it as for every template (shot prompts are
   left out of the check). `pipeline.write_checked` does both and keeps `script.json`.
2. **Cuts** (`cinema.plan_cuts`): each scene's voiced span is split into ~1.35 s cuts (min 0.8 s), each moved onto the
   music's nearest beat (librosa, within 0.2 s), else the nearest word start (0.3 s). Cuts beyond a scene's shots are
   punch-ins on the shot before; the first cut of each scene is a whip.
3. **Stills** (`app/motion/images.py`): pools `img` (providers) and `img:<provider>` (keys) in `app/balance.py`. One
   video keeps the provider that answered first (style consistency). Providers: Cloudflare FLUX.1 schnell, Gemini
   image, Hugging Face FLUX.1 schnell, Pollinations, and `local` (SDXL DreamShaper Lightning on the runner's CPU,
   `MOTION_LOCAL_IMAGES=1`). Every still passes `images.usable` (blank, black "blocked", flat), then one vision call
   reviews the contact sheet (`cinema.review_stills`: nudity, wrong setting or character, garbled anatomy, text) and
   up to 3 stills are redrawn. Character looks replace every mention of the character in a prompt; one seed per
   character.
4. **Motion** (`cinema.render`): Depth Anything V2 Small (Apache-2.0) per still; per frame a depth-weighted push, pull,
   pan, tilt, orbit or handheld move, a punch-in snap, whip pans with motion blur and a 3-frame dissolve, a light leak
   into the reveal, grade, vignette, grain. OpenCV remap, piped to x264.
5. **Compose**: Remotion's `story` composition plays that film under the shared captions (`plain` style: sentence
   case, white, thin outline, soft shadow, no highlight, as in the reference; kept in the owner's above-centre band).
   Voice, music, SFX (a whoosh per whip, a pop per cut, an impact per punch-in, a riser into the reveal), -14 LUFS.
6. **Gate**: overlap, flash, first frame, loudness (`quality.py`) plus the still checks above.

Workflow `.github/workflows/motion-ai.yml`: `script` → `draw` (18 parallel CPU jobs, 6 per video) → `render` →
`compare` (side-by-side sheet, `scripts/motion_compare.py`), plus an API probe and a Blender benchmark.

## Measured

| What | Result |
|---|---|
| Full render on a 4-core runner (48.6 s Hindi sample, 37 cuts, 20 stills) | 27 min, of which ~20 min Pollinations' per-IP wait, 2.9 min Remotion |
| Quality gate | whale_en and space_hi pass (no overlaps, no flashes, -14.0 LUFS); whatif_en failed one flash at a whip (fixed since: the whip dissolve) |
| Cut rhythm of our samples | 1.3 s mean, every cut on a word or a beat |
| SDXL DreamShaper Lightning on the runner CPU | 319 s a still at 576x1024 (6 steps), 585 s at 768x1344; model load 38 s |
| Pollinations anonymous | 1 picture per IP every 45 s; stamps a "pollinations.ai" logo; weak model (wrong species, nudity on "no spacesuit") |
| Cloudflare / Gemini / HF | not testable here: their secrets are not set on this repository |

## Honest verdict

The samples (`compare.jpg`) are far from Zack D. Films:

- **Pictures**: the only provider that answered without a key is Pollinations' anonymous tier. Its stills have a
  glowing orb in most frames, the wrong animals (a beluga and an elephant in the blue-whale film), changing faces,
  a logo, and AI nudity in the Hindi space film (`space_hi` must not be shown to anyone). Zack's frames are
  consistent, clean CG with readable action.
- **Motion**: the reference animates its characters (a dog runs, falls, stands up) and its camera swoops through a
  set. A moving camera over a still cannot do either; 2.5D parallax reads as "Ken Burns", not animation.
- **Story**: the new prompt fixed the format (event first, third person), but facts still need the check's help.

What would move it:

1. Real image quality: Cloudflare FLUX (needs `CLOUDFLARE_AI_API_KEY` and `CLIP_AI_CLOUDFLARE_ACCOUNT_ID` on this repo)
   or SDXL on the runners (wired as the `draw` stage, ~5 min a still, 20 stills over 6 parallel jobs ≈ 20 min).
2. Characters that move: separate character cut-outs and backgrounds, animated in code (lemo-animi's approach), or
   true 3D (Blender, benchmark pending) for a few hero shots.
3. Foley per shot (Freesound CC0, `FREESOUND_API_KEY` exists on the render repos, not here).

## Free-tier capacity (₹0)

A 45 s story uses ~20-25 stills plus up to 3 redraws.

| Provider | Free limit | Shorts a day |
|---|---|---|
| Cloudflare Workers AI FLUX.1 schnell | 10,000 Neurons/day per account; ~58 Neurons a 1024² still at 6 steps (4.8/tile x4 + 9.6/step x6) → ~170 stills, shared with the text routes that also use Cloudflare | ~6 |
| Pollinations anonymous | 1 still per IP per 45 s (each GitHub job is its own IP) | unbounded by quota, ~20 min of waiting per Short, logo on every still (a free account removes it) |
| SDXL on GitHub runners | public repository: Actions minutes are free; 20 concurrent jobs | ~3 per hour of wall time at 6 jobs per Short |
| Gemini image / HF Inference | not on Gemini's free API tier as far as this repo can tell (untested, no key); HF's free credit is a few cents a month | ~0 |

## Tools the owner suggested

| Tool | Decision |
|---|---|
| librosa | **Adopted**: cuts land on the music's beats (`cinema.beats`). |
| HyperFrames (heygen-com) | Not adopted: Remotion already composes captions with the per-frame overlap check; the composer is not what limits quality. One composer kept. |
| Blender (blender-mcp, patch-gg/cloud-blender-skills) | Benchmark job written (Cycles 32 spp + Eevee, 30 frames at 1080x1920); it was cancelled with the run, no number yet. |
| React Three Rapier, Manim | Not used: no three.js or data beats in the story template. |
| pixelfx (patch-gg) | Pixel-art effects; not the target look. |
| video-shotcraft (Vincentwei1021) | A Remotion skill with shot recipe cards and beat sync; its ideas (beat sync, whips) are what `cinema.py` does; nothing to vendor. |
| lemo-opuscar / lemo-animi (lemomo-ai) | Most relevant: images drawn as character and action sheets, cut out and moved in code (stop-motion). The next step for moving characters. |
| claude-video (bradautomates), rea-video | Not needed: `scripts/motion_reference.py` does the shot-by-shot breakdown on the runner. |
| heygen-com/TransVLM | Shot-transition detection; a VLM, too heavy for a runner; our detector is calibrated by eye instead. |
