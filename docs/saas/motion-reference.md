# Motion reference: Zack D. Films, shot by shot

Status: December 2026, branch `team/motion-ai`. Measured by `scripts/motion_reference.py` on a GitHub runner
(`.github/workflows/motion-reference.yml`, artifact `motion-reference`: the videos, `report.json`, a contact sheet of
every shot, a hook strip of the first 2 s and a half-second strip of the first 15 s with the detected cuts marked).

**Adding references:** put URLs in `docs/saas/motion-reference-urls.txt` (one per line) and push, or run the
workflow by hand. With fewer than 6 listed, the newest @zackdfilms Shorts fill the rest. YouTube asks GitHub's IPs to
sign in; the workflow gets through with a PO-token provider for yt-dlp plus Tor (all 6 downloaded on the first try),
and caches the files between runs.

**Channels:** the workflow covers four (a matrix job each): @zackdfilms, @ProfessorOfHow, @HazesClips and
@architecturetimmy. Only Zack D. Films is measured below. The first four-channel run was cancelled by GitHub
(annotation "owner marked spammy" on every job, 2026-12-04 06:33 UTC) before the other three finished, and one of
them (@architecturetimmy) had already failed because Tor's exit was refused too. Re-run once the account is cleared;
the tables below then gain three more sections from `report.json`.

## The six Shorts (newest on the channel, 2026-12-04)

| # | Title | Length | Shots | Mean / median shot | Shots < 1 s / 1-2 s / > 2 s | First change | Changes in first 3 s |
|---|---|---|---|---|---|---|---|
| 0 | Why This Morgue Left The Light On | 33.2 s | 22 | 1.51 / 1.20 s | 8 / 11 / 3 | 1.2 s | 4 |
| 1 | The Dog That Learned To Walk Upright | 32.2 s | 29 | 1.11 / 0.90 s | 15 / 11 / 3 | 1.0 s | 3 |
| 2 | Why You Might Sympathize With Thanos | 60.5 s | 49 | 1.24 / 0.83 s | 25 / 16 / 8 | 0.8 s | 5 |
| 3 | He Faked His Own Kidnapping To Party | 36.2 s | 40 | 0.90 / 0.78 s | 26 / 13 / 1 | 0.2 s | 3 |
| 4 | Why Pizza Hut Removed Salad Bars In China | 34.7 s | 45 | 0.77 / 0.67 s | 37 / 7 / 1 | 0.1 s | 4 |
| 5 | Why Fewer Choices Sell More | 34.3 s | 40 | 0.86 / 0.72 s | 30 / 7 / 3 | 0.5 s | 6 |

**How shots were counted.** A "shot" here is a new picture: a cut, a dissolve, or a whip/swoop fast enough that the
frames 0.2 s apart no longer look alike (`cut_scores`). ffmpeg's scene score found 0-2 cuts per video and plain frame
differences 1-20; both miss Zack D. Films' cuts, which are mostly dissolves and motion-blurred match cuts inside a
camera that never stops. The detector was checked by eye on the half-second strips: ref 1's first 15 s has 14 changes
counted by hand and 14 detected. On the fastest POV video (ref 4) it also counts some swoops inside one continuous
move, so its 0.77 s mean reads as "a new framing every 0.8 s", not 45 hard cuts.

**Rhythm:** a new picture every **0.8-1.5 s (median of the medians: 0.8 s)**; 56% of shots are under 1 s, 29% are
1-2 s, 9% are over 2 s. Long holds (2-3 s) are reserved for one reveal or one gag per video.

## How it feels: real scene changes, re-measured (December 2026, team/blender-motion)

The cut counts above count every "new picture", including a camera that swoops inside one continuous setup. The
owner's verdict on our first story3d Short (cut every ~1.1 s, whip-blur inserts, heavy depth of field): "too many
unnecessary cuts... disturbs the flow and hurts my eyes". So the references were re-measured as setups: a new place,
subject or framing that the viewer reads as a new shot, not a move of the same camera.

| # | Detected changes (mean) | Setups by colour/brightness continuity (mean, median) | By eye, first 15 s |
|---|---|---|---|
| 0 Morgue | 22 (1.51 s) | 20 (1.66 s, 1.27 s) | 9 setups: 1.65 s |
| 1 Dog | 29 (1.11 s) | 23 (1.40 s, 1.27 s) | |
| 2 Thanos | 49 (1.24 s) | 45 (1.35 s, 1.13 s) | |
| 3 Kidnapping | 40 (0.90 s) | 36 (1.00 s, 0.87 s) | 11 setups: 1.4 s |
| 4 Salad | 45 (0.77 s) | 43 (0.81 s, 0.67 s) | (one long POV swoop counted as many) |
| 5 Jam | 40 (0.86 s) | 29 (1.18 s, 0.77 s) | |

"Setups" merges neighbouring shots whose brightness, saturation and warmth stay within 0.035 / 0.035 / 0.02 (the
same set and light); "by eye" is a count on the half-second strips (`refN_strip.jpg`). Honest reading:

- Zack's real setups last **~1.4-1.7 s** in the story Shorts (0, 1, 3), ~1 s only in the POV list Shorts (4, 5).
- It still feels calm because **every cut brings the next phrase's picture**: "She rolled the last body" / "into the
  cooler" / "reached for the light switch" / "her co-worker stopped her" / "shook his head" are five setups, each
  literally what is said. There is no cut without new information, no blur filler, and the camera glides inside
  each setup (a push, a turn, a follow), so the motion across cuts is continuous (action and match cuts).
- Ours felt worse at a similar rate because our cuts were rhythmic, not motivated: the same subject from another
  angle every 1.1 s, whip blurs into each line, and shallow focus that blurred half of every frame.

**Our calibration (owner, 2026-12-05):** cut only on a story beat (new place or time, a reaction, a reveal, a new
person), hold and move the camera smoothly otherwise; shots of 2-4 s on average, quicker only at the twist; no whips
or blur filler; a hold longer than 5 s gets a match cut (same subject, one size closer) on a spoken word.

## The hook (first 2 s)

- The narration starts on frame 0 in all six (first word at 0.00 s): no intro, no title card, no music lead-in.
- The first line *is* the event, third person, past tense: "The dog was hit by a car, and although he survived...",
  "She rolled the last body into the cooler, then...", "The men burst into their home...", "When Thanos snaps, half
  the universe dies...". The title on YouTube carries the question ("Why ..."), the video answers it as a story.
- The picture changes by 0.1-1.2 s and 3-6 times in the first 3 s. The opening frame is mid-action (a dog crossing in
  front of a car, a hand on a door, a camera swooping off a ceiling light).

## Camera and framing

- The camera never rests: mean frame-to-frame change inside shots is 6-16 (0-255 scale, 90x160) against ~1-2 for a
  locked-off shot. Moves are dolly-ins, orbits, POV hand-held, and fast swoops between setups (0-7 motion-blur whips
  per video, 0.6 per 10 s on average).
- Framing alternates extreme close-ups (a paw, a hand on a light switch, a scalpel on a leg, a bowl of fruit) with
  medium shots; wides are rare and short. X-ray / cutaway close-ups explain the mechanism (ref 1: the leg's bone).
- Characters and objects are **animated**: the dog runs, falls, stands up; hands pick up food. This is the biggest
  difference from anything built from stills.

## Captions

- Lower middle: the caption's centre sits at ~78% of the frame height (y ~1500 of 1920), centred.
- White, bold rounded sans, **sentence case** (not all caps), with a soft dark shadow, no outline colour, no per-word
  highlight colour, no emoji.
- 1-3 words at a time, swapped as they are said (phrases: "The dog was hit" / "by a car" / "and although").
- No other on-screen text except in-world signs (a "ONE TRIP ONLY" card, a calendar page).

## Sound

| # | Integrated loudness | Onsets per second (all sound) | High-band hits per second (> 4 kHz) | Speech, words per second |
|---|---|---|---|---|
| 0 | -18.6 LUFS | 2.92 | 2.14 | 2.94 |
| 1 | -12.5 LUFS | 3.58 | 2.15 | 3.07 |
| 2 | -14.6 LUFS | 3.25 | 1.85 | 2.41 |
| 3 | -13.5 LUFS | 3.26 | 2.10 | 2.82 |
| 4 | -15.0 LUFS | 3.20 | 1.76 | 2.62 |
| 5 | -14.6 LUFS | 3.49 | 2.33 | 2.61 |

- Loudness median -14.6 LUFS (our -14 target is right).
- Sound events (spectral-flux onsets: words, foley hits, whooshes) run at 2.9-3.6 per second, about one more per
  second than the speech's own syllable attacks would give at 2.4-3.1 words/s. The pictures say where that extra
  density comes from: every shot has a sound-making action (a car, a drill on a bone, a light switch, cutlery, a door
  kicked in), and the swoops are motion-blurred whips. (Measured, not listened to: the onset counter cannot tell a
  footstep from a syllable, so "about one extra event per second" is the honest figure.)
- Narration pace 2.4-3.1 words per second (median 2.7), measured by Whisper on the downloaded audio.

## Colour and light

- Clean, bright, saturated-but-natural CG: mean brightness 0.30-0.58 (median 0.43), saturation 0.23-0.47, contrast
  (luma std) 0.13-0.18. Soft global illumination, no crushed blacks, mild warm/cool shifts per scene.
- Not cartoon-Pixar: realistic proportions and materials (fur, skin, scrubs, asphalt), a slightly stylised "Unreal
  Engine cinematic" look.

## What this asks of us

1. A new picture every ~1 s, with motion inside every shot and swoops between scenes.
2. A story told in the third person from the first word, the event first.
3. Close-ups of hands, faces, objects; one character kept consistent through the film.
4. Foley that matches each shot, on top of whooshes and a quiet bed; -14 LUFS.
5. Captions: 1-3 words, white, sentence case, soft shadow. (The owner asked to keep our above-centre band, so we keep
   the band and match the style.)
6. Animated characters: stills with a moving camera cannot give this. See `motion-ai.md` for how close stills get.
