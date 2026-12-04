# Motion AI: cinematic "story" Shorts with characters that move

Status: December 2026, branch `team/motion-ai`. A prototype, measured against Zack D. Films (`motion-reference.md`).

## Pipeline (template `story`)

1. **Script** (`app/motion/script.py`, `_STORY`): one AI call writes a third-person, past-tense story that starts on
   the event, and plans it for few pictures: 1-2 characters (a fixed look each), 2-5 empty places reused across
   scenes, and per scene the place, the character, its action (`idle walk run gesture shock fall float swim`, fitting
   the place), a camera move and an optional close-up insert (at most 3). `review.check` fact-checks the narration as
   for every template. `pipeline.write_checked` keeps `script.json`.
2. **Pictures** (`cinema.pictures`, `cinema.draw`, `app/motion/images.py`): one 2x2 action sheet per character (rest,
   moving, gesturing, reacting), one empty plate per place, the inserts. At most 10 pictures plus 3 redraws.
   Cloudflare Workers AI **FLUX.2 [klein] 4B** at 720x1280 (~97 Neurons each); an insert gets the character's resting
   puppet standing in the scene's plate as its reference image, so the same character appears in its own world.
   Every picture passes `images.usable`; one vision call reviews the contact sheet (nudity or underwear, wrong setting
   or character, people in an empty place, garbled anatomy, text) and redraws up to 3. Pools `img` and
   `img:<provider>` in `app/balance.py`, soft caps 14 pictures per run per key.
3. **Puppets** (`app/motion/puppet.py`, after lemomo-ai/lemo-animi): rembg (IS-Net) cuts the four poses out of the
   sheet; each scene animates its character over the plate: a two-pose walk or run cycle with bob and travel, swim
   strokes with a body wave, a breathing idle with sway, a gesture's pop, a shock's shake, a fall with gravity and
   spin, a float. Contact shadow, the plate's colour cast, wide figures (a whale) swim instead of standing.
4. **Cuts** (`cinema.plan_cuts`): a cut every ~1.1 s (reference: 0.8-1.5 s), each on the music's nearest beat
   (librosa, 0.2 s) else a word start; each scene cycles medium / close / wide framings that follow the puppet, its
   insert second, a whip into each scene, punch-ins snap.
5. **Motion** (`cinema.render`): per frame the composite (plate + puppet) gets a Depth Anything V2 Small depth map
   (the puppet near the camera) and a depth-weighted push, pull, pan, tilt, orbit or handheld move; whip pans with
   motion blur and a 3-frame dissolve; a light leak into the reveal; grade, vignette, grain. OpenCV, piped to x264.
6. **Compose**: Remotion's `story` composition plays that film under the captions (`plain`: sentence case, white,
   thin outline, soft shadow, 1-3 words; in the owner's above-centre band). Voice, music, SFX: a whoosh per whip, a
   pop per cut, an impact per punch-in, footsteps per stride, a whoosh per swim stroke, the fall's whoosh and landing,
   a gesture's pop, a shock's hit, a riser into the reveal; -14 LUFS.
7. **Gate**: overlap, flash, first frame, loudness (`quality.py`), plus the picture checks above.

Why the puppets are composed in OpenCV rather than in Remotion: the camera's depth move and the framing that follows
the character must transform plate and puppet together, frame-exact; Remotion still composes the film with the
captions, so there is one composer.

## Where it runs: the motion lab on the render repos

The doomscroller repo's own Actions are paused (the account was flagged after the earlier parallel runs). Samples run
on `doomscroller-ops/render-1..3`, which also render customers' jobs, inside hard limits:

- A separate workflow, `.github/workflows/motion-lab.yml` (source: `render/gha/motion-lab.yml`), installed with
  `python scripts/motion_lab.py install` through the contents API with the render account's classic token
  (`GITHUB_PAT_CLASSIC` from the dev `.env`, read with python-dotenv, never printed). `render.yml` is never touched.
- In the workflow itself: `concurrency: {group: motion-lab, cancel-in-progress: false}` (one motion-lab job per repo),
  `workflow_dispatch` only, inputs validated, no downloads from video sites, no proxies.
- `python scripts/motion_lab.py dispatch NAME --mode story ...` refuses (or with `--wait` waits, checking every 5
  minutes) while 2 motion-lab runs are active across the repos, after 6 dispatches in an hour, within 2 minutes of the
  last dispatch, or after 3 picture-drawing story runs in the UTC day; it picks the least-used free repo through the
  balancer pool `motion-lab`. One Short per run, no matrix. `--on REPO --reuse RUN` re-renders from an earlier run's
  script and pictures (only the review's redraws are drawn again).
- `status` and `fetch NAME DIR` read runs and artifacts with the same token.

## Free-tier capacity (₹0)

| Source | Free limit | Our use |
|---|---|---|
| Cloudflare Workers AI (FLUX.2 klein 4B) | 10,000 Neurons a day per account, shared with the text routes | ≤14 pictures (~1,400 Neurons) a run, ≤3 drawing runs a day: ≤42% worst case, ~30% typical |
| Gemini image | the render repos' keys answer 429 (no free image tier) | not used |
| GitHub Actions on the render repos | public repos: free minutes; 20 concurrent jobs per account | ≤2 motion-lab jobs at once, ~10 min each |

So **3 new Shorts a day** within these limits (more only with a second Cloudflare account, or the paid tier at
$0.011 per 1,000 Neurons: ~₹1.3 a Short).

## Tools

| Tool | Decision |
|---|---|
| librosa | Adopted: cuts on the music's beats. |
| lemo-animi (lemomo-ai) | Adopted as the method: action sheets cut into puppets and animated in code. |
| rembg (IS-Net) | Adopted: clean cut-outs without the floor and shadows the model draws. |
| FLUX.2 klein reference images | Adopted: inserts show the same character in its own place. |
| HyperFrames | Not adopted: Remotion already composes and checks the captions; one composer. |
| Blender (headless) | Not measured: the benchmark job was cancelled with the flagged account's runs, and new benchmark runs on the render repos are not worth their minutes until a rigged-asset path exists. |
| React Three Rapier, Manim, pixelfx, video-shotcraft, claude-video, rea-video, TransVLM | Not used (see the earlier report in git history: no three.js or data beats; our analyser already does the breakdown). |
