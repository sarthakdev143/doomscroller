# story3d: code-built 3D Shorts in Blender

Status: December 2026, branch `team/blender-motion`, a prototype. The owner's decision: no AI video models. The
pictures are built by code: scenes, rigged and animated characters, cameras, rendered by Blender on a rented GPU.
Measured against Zack D. Films (`motion-reference.md`).

## Pipeline (template `story3d`)

1. **Script**: a scene JSON (`app/motion/blender/samples/story3d_*.json`, hand-written for now; `film3d.check`
   validates it). `cast`: per character a glTF model and a real size (`dim` h = height, l = length). `scenes`: per
   narrated line its `kind` (hook, beat, reveal, outro), `say`, `place` (ocean, street, room, park, prehistoric), the
   first shot's `camera` move, `size` and `angle`, the `focus`, and `actors`: who, `do` (idle walk run swim wave
   gesture shock fall pickup jump), optional `then` (a second clip blended in at 55% of the line; a walker stops
   there), `at` (metres), `face` (degrees, 0 = +x, so screen direction holds), `count` (a row, bumper to bumper).
2. **Voice and timing**: the existing pipeline (`pipeline.voice_plan`): Kokoro, Whisper word times, the scene
   timeline. Narration starts on frame 0 (the 0.25 s lead).
3. **Shot plan** (`app/motion/film3d.py`, `plan`): every line is a beat; a beat is cut every ~1.1 s on the nearest
   word start (0.8-1.5 s, `motion-reference.md`), no shot under 0.6 s. The first shot uses the scene's camera intent;
   the rest cycle shot-director moves and sizes (close push-in, low orbit, ECU dolly-in, high crane-up, truck,
   handheld), each sealed: a start, an end, an ease, one move. A change of place opens on a whip; the `reveal` opens on
   a 2.4 s side-on scale shot of the biggest actor (crane-up, 24 mm, f/11) with the riser and impact on its first
   word. Wide and scale shots frame the biggest actor, the others the scene's focus.
4. **Blender** (`app/motion/blender/scene.py`, `blender -b -P scene.py -- film3d.json`): per beat it builds the place
   procedurally (ocean: seabed, rocks, a water volume with sun shafts and a bright surface; street: asphalt, kerbs,
   glass towers with world-space window grids, parked cars; room: walls, window, desk, laptop, phone, sofa; park:
   rolling grass, path, trees; prehistoric: plain, ferns), lights it (Poly Haven HDRI + sun), imports the cast, scales
   each to its real size, plays its clips through NLA strips (6-frame blends, loops, held one-shots) and moves it
   along its path facing the way it goes (a human told to swim without a swim clip lies flat and paddles a slowed
   run). Each shot keys its own camera on every frame (distance from the shot size, lens, f-stop, the move, a little
   handheld drift so it never rests, focus distance on the subject) and renders its own frame range, so a cut never
   motion-blurs into the next shot. A per-shot time budget halves the samples of later shots when a shot runs over.
   Frames are rendered at 720x1280 and upscaled to 1080x1920 (Lanczos + light sharpen) by ffmpeg.
5. **Compose** (`pipeline.film_picture`): the film goes under Remotion's `story3d` composition (`Story3d.jsx`):
   captions in the owner's above-centre band, the reference's style (sentence case, white, thin outline, soft shadow,
   no highlight), word-timed; no progress bar. Sound: voice, music with its drop on the reveal, a whoosh into every
   beat and whip, an impact on falls and shocks, riser + impact on the reveal; -14 LUFS. Then the quality gate.

## Engine and speed (measured, Colab T4)

| Setting | Seconds per frame |
|---|---|
| Eevee Next, 720x1280, 32 samples | ~290 (headless Colab has no GPU EGL surface: EGL_BAD_MATCH, software fallback) |
| Cycles OptiX, 1080x1920, 32 samples | 6.3-8.0 |
| Cycles OptiX, 720x1280, 16 samples (chosen, upscaled) | 2.0-2.6 in the probe, ~2.5-4.5 over whole films |

Cycles is the engine: Eevee cannot use the GPU on Colab's containers, and the OptiX denoiser cannot either (no
libnvoptix), so denoising is OIDN on the GPU with the fast prefilter (on the VM's two CPU cores OIDN was 10 of the 10.3
seconds of a 540p frame). At 720p the path tracing itself is ~0.6 s; the rest of a frame is Blender's per-frame scene
update and the water volume. 1080p native costs ~3x for detail the upscale mostly recovers on these low-poly assets.

## Compute (`scripts/story3d_render.py`)

The render-gpu pools in `app/balance.py`, cheapest adequate first: Kaggle T4 (free weekly quota; a queue of up to an
hour, so non-urgent batches only), Colab T4 (~1.3 units/h, prototype iteration and urgent renders), Colab L4
(2.73 units/h, only when both T4 members are at their daily cap). Daily soft caps in GPU minutes: 240 / 60 / 20.
Each job records its minutes. Colab jobs go through `scripts/colab_job.py` (one machine, always released). Never G4.

## Assets (all CC0 / public domain)

- Characters: Quaternius "Animated Woman" (poly.pizza `qJ2gsTUBHL`, public domain; committed as
  `app/motion/blender/models/woman.glb`: Idle, Walk, Run, Wave, Interact, HitRecieve, Death, Roll...), and the
  committed Remotion models (Quaternius man, whale, shark, T. rex, sedan, laptop, phone; `models.json`).
- HDRIs: Poly Haven `kloofendal_48d_partly_cloudy_puresky`, `sunflowers_puresky` (CC0), fetched once into
  `MOTION_CACHE/hdri`.
- Everything else (seabed, water, towers, rooms, trees, ferns) is generated by `scene.py`.

## Limits and what productizing needs

- The look is low-poly (Quaternius): no faces that act, no facial expressions (none of these rigs has shape keys),
  hands without fingers. Zack D. Films uses detailed, realistic-stylised characters and dressed sets.
- Scripts are hand-written: the AI writer (`script.py`) needs a `story3d` prompt that outputs this scene JSON.
- Compose costs GPU time: Remotion drew the captions on the GPU VM's 2 vCPUs in ~10 minutes per Short. Moving it
  to a CPU runner (Kaggle CPU or GitHub) cuts each Short's GPU time by a third.
