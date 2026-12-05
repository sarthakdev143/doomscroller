# story3d: code-built 3D Shorts in Blender

Status: December 2026, branch `team/blender-motion`, a prototype. The owner's decision: no AI video models. The
pictures are built by code: scenes, rigged and animated characters, cameras, rendered by Blender on a rented GPU.
Measured against Zack D. Films (`motion-reference.md`).

## Pipeline (template `story3d`)

1. **Script** (`app/motion/story.py`, `python -m app.motion.story "topic" OUT.json`): an AI writer that follows
   `story-playbook.md` writes the story and, per line, the shots that depict it (subject, action clip, expression,
   props, place, camera move, size, the word each shot starts on), from the catalogs only: five drafts (one angle
   each), one call scores them on the style's viral rubric, keeps the best and rewrites it once when weak; the
   existing fact-check fixes words and keeps the shot plan. Two styles: `story` (Zack D. Films, a true story with an
   ironic twist) and `setup` (Blueprintoon, problem -> fix -> perfect setup: `python -m app.motion.story "topic"
   OUT.json setup`), whose `"subject": "setup"` shots film a table-top setup that a `build` shot grows item by item
   (each drops in and scales up, eased: no pop; a built setup stays on its table). `story.clean` maps
   anything outside a catalog to the closest real asset or drops it, and lists every substitution in `plan_report`.
   Cast: MPFB kinds (woman, woman_formal, woman_athletic, man, man_formal, man_worker) or the committed animals.
   Places: ocean, street, room, bedroom, office, hospital, kitchen, park, prehistoric, cabin, sky, snow. Samples:
   `app/motion/blender/samples/story3d_*.json`, all written by this writer from a one-line prompt.
2. **Voice and timing**: the existing pipeline (`pipeline.voice_plan`), Whisper word times, the scene timeline
   with a 0.45 s breath before a `reveal` line. Narration starts on frame 0. **Voice**: Orpheus 3B (`orpheus_dan`,
   worker.py) on the render GPU, Kokoro `am_michael` when there is none (the worker falls back and reports it). The
   bake-off (December 2026, one L4, the same 47-word passage with a pause and a punchline): Orpheus (dan, leo, zac,
   leo with sigh/chuckle tags), Maya-1 (two voice descriptions, with tags), Dia 1.6B, IndexTTS-2 (cloning a stock
   prompt), Kokoro; Chatterbox failed to install (its package import), Higgs Audio v2 failed to load (its model
   type no longer matches its code). Whisper round trip: every voice 0-8% word error. Pitch movement (semitone
   spread, the measurable part of expressiveness): Orpheus dan 5.5, leo 5.0, IndexTTS-2 4.5, Maya dry 4.1, Kokoro
   3.9, Dia 3.2, Maya warm 3.0; pace: Orpheus dan 2.6 words a second (Zack's median 2.7), Maya 2.2-2.4, Dia 3.1,
   IndexTTS-2 3.6. A listening model (Gemini) scored every voice 43-44 of 50 and could not separate them, so the
   choice rests on the measures: Orpheus dan, most pitch movement at Zack's pace, a consistent named voice, emotion
   tags available, Apache-2.0. It speaks ~2.7x slower than real time on an L4 (~2.5 min a Short).
3. **Shot plan** (`app/motion/film3d.py`, `plan`): every line is a beat in one place; its shots come from the script
   and each starts on its `cut_on` word as spoken. A cut is a story beat (new time, reaction, reveal, new person) or
   an action cut (a clip change on the cut); no shot under 1.6 s (1.0 s at the twist), and a hold past 5 s gets a
   match cut one size closer. No whips, no blur inserts; one slow move per shot (push in, pull out, a 28-degree orbit,
   a 20-degree crane, follow, static) and gentle focus (f/4 close, f/5.6 medium). `reveal` pulls back off a small
   subject's face to the big one behind it. Rendered at 24 fps.
4. **Blender** (`app/motion/blender/scene.py`, `blender -b -P scene.py -- film3d.json`):
   - **People** (`people.py`): MPFB 2 (MakeHuman for Blender, installed headless from the cached zip with its asset
     packs) builds each preset once per job: body macros, skin, high-poly eyes, brows, lashes, teeth, hair, an outfit
     and shoes from the packs, the `cmu_mb` rig, ARKit face units and Microsoft visemes as shape keys. CMU motion
     capture takes (cgspeed BVH) are retargeted onto the rig by bone direction against a T-pose reference (each clip
     turned to face front whatever its take's facing; hip height scaled; forward travel kept only for one-shot clips
     such as a fall, so loops stay on the scene's path): walk 07_01, run 09_01, idle 26_09, talk and gesture 18_08,
     wave 141_16, shock 120_15, fall 90_16, pick up 26_09, swim 79_02 (swimmers lie flat). The face eases into an
     expression per action (soft smile, smile, shock), blinks every ~3 s, and on `talk` shapes visemes per letter
     group of each narrated word. Built people are cached, keyed by the builder and the clips.
   - **Places** (`places.py`): a kit-bash layout per place from Poly Haven models and ambientCG PBR materials
     (asphalt, paving, facades, wood floor, plaster, tiles, grass, ground): street (facades, lamps, hydrants, bins,
     benches, planters, aircon units, manholes, parked and covered cars), apartment (sofa, cushions, coffee table, TV,
     bookshelf, armchair, desk with lamp and laptop, plants, pictures, clock, rug, ceiling lamp), office, hospital
     ward, kitchen, park (trees, shrubs, benches, lamps, picnic table, mossy rocks), prehistoric plain (boulders,
     quiver trees, dead trunks, ferns), ocean (rocks, shells). Under water: a deep-blue scattering volume with sun
     shafts, a spot light whose animated Voronoi gobo throws caustics on everything below, marine snow (a point cloud
     sinking slowly). A compositor grade per place: teal lift, warm gain, saturation and contrast up, light bloom,
     vignette.
   - **Animals and vehicles**: the committed Quaternius models, welded, smoothed (subdivision after the armature) and
     countershaded (dark back to light belly by surface normal, fine mottled bump); Poly Haven's covered car.
   - **Fulfilment**: people who sit or lie go to the place's seats and beds (anchors); props go in the right hand,
     on the nearest table or beside the subject; the render fails, naming the beat, when a clip or a prop's asset is
     missing, and `render3d.json` lists what each beat showed (`fulfilled`).
   - Each shot keys its own camera on every frame (distance from the shot size, lens, f-stop, the move, focus
     distance on the subject) and renders its own frame range, so a cut never motion-blurs into the next shot. A per-shot time budget halves the samples of later shots when a shot runs over.
     Frames are rendered at 720x1280 and upscaled to 1080x1920 (Lanczos + light sharpen) by ffmpeg.
5. **Compose** (`pipeline.film_picture`): the film goes under Remotion's `story3d` composition (`Story3d.jsx`):
   captions in the owner's above-centre band, the reference's style (sentence case, white, thin outline, soft shadow,
   no highlight), word-timed; no progress bar; the composition runs at the film's 24 fps (24 fps frames in a 30 fps
   composition repeated every fourth frame: the "lag"). Sound: the voice; foley (`foley.json`, BigSoundBank's
   CC0-like library): each place's ambience bed, a footstep for every foot Blender saw land (its time and screen
   position from the critic's bone tracking, panned, in the place's reverb), a body hitting the ground on a fall,
   cloth on a gesture, a whoosh into a new place, and what the narrator names (bomb, thunder, phone, door, car...);
   the music arc: a build bed (tracks a listening model scored for it), silence for the breath, then an ironic
   payoff bed (warm for a setup) entering on its downbeat with the twist line, ducked under the voice; riser + hit
   on the twist; -14 LUFS. Then the quality gate.

## The critic (`app/motion/critic.py`, scene.py): nothing reaches the owner unjudged

- **Before a shot renders** (Blender): the people's bones are tracked over the beat (armatures only, cheap). The
  subject's face is projected through the shot's camera on every third frame: outside the picture, the top of the
  head cut off (not in an extreme close-up), the back turned to a close camera, or the set between face and lens
  counts against the angle; above 15% of frames, the other side, a more frontal angle, one size wider and both are
  tried and the best is keyed.
- **While it renders**: every second frame's brightness, clipped white and crushed black; a blown or murky shot
  renders again with its exposure corrected (twice at most), a one-frame flash with twice the samples.
- **After it renders**: per person, pose pops (a frame-to-frame body change 3.5x its neighbours'), root jumps and
  foot sliding (a planted foot moving over 0.45 m/s); a vision model (the AI chain's vision routes) looks at three
  frames of the shot against its line and what it must show, and lists defects. `critic.judge` turns each problem
  into a change (wider, other side, exposure, longer clip blends); Blender re-renders only those shots (`only`), at
  most twice, and the critic judges them again. `critic.json` holds every round; `strips.jpg` what the critic saw.
- **By construction**: looped clips are cross-faded end to start (no loop snap), clip changes blend over half a
  second, a walk's playback speed matches its path (no sliding), a body keeps its stance through a beat, and no two
  shots repeat set, subject, action, size, angle and side (`film3d.plan`; `critic.repeats` checks).

## Engine and speed

| Setting (low-poly sets, Colab T4) | Seconds per frame |
|---|---|
| Eevee Next, 720x1280, 32 samples | ~290 (headless Colab has no GPU EGL surface: EGL_BAD_MATCH, software fallback) |
| Cycles OptiX, 1080x1920, 32 samples | 6.3-8.0 |
| Cycles OptiX, 720x1280, 16 samples (chosen, upscaled) | 2.0-2.6 in the probe, ~2.5-4.5 over whole films |

Cycles is the engine: Eevee cannot use the GPU on Colab's containers, and the OptiX denoiser cannot either (no
libnvoptix), so denoising is OIDN on the GPU with the fast prefilter (on the VM's two CPU cores OIDN was 10 of the 10.3
seconds of a 540p frame). With the dressed sets and MPFB people, an L4 probe drew 1.0-5.0 s a 720p frame (median
2.1-2.7; the first frame of a beat carries the scene's build).

## Compute (`scripts/story3d_render.py`)

The render-gpu pools in `app/balance.py`, cheapest per finished Short first: Kaggle T4 (free weekly quota; a queue
of up to an hour, so non-urgent batches only), Colab L4, then Colab T4. Daily soft caps in GPU minutes: 240 / 25 / 75
(`BALANCE_CAPS` overrides). Each job records its minutes. Colab jobs go through `scripts/colab_job.py` (one machine,
always released; `--gpu CPU` for the cheap runtime the smoke test uses). Never G4. The owner's first order put the T4
before the L4 (1.3 vs 2.73 units an hour); the measurements reverse it, because the L4 finishes a Short ~3x faster.

With the asset upgrade (MPFB people, dressed sets, 24 fps; `run4`, both samples in one L4 job, 64.7 GPU minutes,
2.94 units, so ~1.5 units a Short): setup and the Kaggle asset pull ~5 min shared; whale 864 frames, Blender 27.8 min
(1.9 s a frame including each beat's build), voice 1.2 min, captions ~2 min; steps 1005 frames, Blender 26.7 min
(1.6 s a frame), voice 1.1 min, captions ~2 min. The dressed sets made a frame ~2x dearer than the low-poly film; 24 fps
won back 20%.

Low-poly version (before the asset upgrade):

| Step | Whale on a T4 (`run1`) | Steps on a T4 (`run1`) | Whale on an L4 (`run2`) |
|---|---|---|---|
| Frames | 1079 (36 s) | 1257 (42 s) | 1079 (36 s) |
| Setup (Blender, uv venv, npm, Chrome) | ~6 min (shared) | | ~3 min |
| Voice + Whisper | 4.8 min | 5.8 min | 1.4 min |
| Blender | 52 min (2.9 s/frame) | 45 min (2.2 s/frame) | 16 min (0.9 s/frame) |
| Remotion captions | 10.3 min (2 vCPUs) | 11.4 min | ~2 min |
| GPU minutes / units | ~70 min / ~1.5 | | 22 min / 0.99 |

## Assets (`app/motion/blender/assets.json`)

Fetched once by `film3d.fetch_assets` into `MOTION_CACHE/story3d_assets` (8 downloads at a time; a source that fails
leaves its prop out). On Colab the whole cache plus the built people (~1.45 GB, one `assets.bin`) comes from the
private Kaggle dataset `doomscrollerofficial/doomscroller-story3d-assets` in ~100 s; the job's `smoke` mode (a cheap
CPU runtime) refreshes it.

- MPFB 2.0.18 add-on (GPL: the tool, not the output) and its CC0 asset packs: makehuman_system_assets, visemes01,
  faceunits01, hair01, shirts01, pants01, shoes01.
- CMU Graphics Lab motion capture (free for any use), cgspeed's BVH conversion via the una-dinosauria/cmu-mocap mirror.
- Poly Haven models (68), HDRIs (2) and ambientCG materials (12): CC0.
- Committed: the Quaternius / Kenney CC0 glTF models in `app/motion/remotion/models` (whale, shark, T. rex, cars).

## Limits and what productizing needs

- People are MakeHuman semi-realistic, not Zack's sculpted stylised characters: good bodies, mocap motion, skin and
  clothes; faces read as CG at close range; hair is cards. Three presets; no hand poses beyond the mocap's.
- Animals are still Quaternius low-poly under smoothing and countershading. No CC0 high-detail whale, shark or T. rex
  was found (Poly Pizza's are CC-BY; Sketchfab's download API needs a login).
- Retargeting is by bone direction; feet can slide a little on walks and do not plant on uneven ground.
- The critic's first full run (v4, fall and lightning) failed both Shorts honestly. The pose pops stayed after 24-frame
  blends, so they come from inside the retargeted clips. Feet slid 45-100% on walks, so the path-speed match is not
  working. 13 of about 15 shots per Short were never judged by vision, because every free vision route was rate
  limited. Next:
  - foot locking (IK pins on planted frames) and finding the pop frames inside the clips;
  - a paid or dedicated vision route for the critic, with unjudged shots retried rather than skipped;
  - the back-of-the-head check for lying people (it is skipped when a body is pitched).
- Cost: with the critic and the GPU narrator, an L4 Short costs about 2.0-2.5 units, not 1.5.
- Scripts are hand-written: the AI writer (`script.py`) needs a `story3d` prompt that outputs this scene JSON.
