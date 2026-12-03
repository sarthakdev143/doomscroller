# Direction D footage: sources and licences

**Live (2026-11-29): the MrBeast film (Source 4) and its three Shorts**, landing-film run 46256694862 and Shorts encode
46260729346, under written permission from MrBeast's team. Owner rule, 2026-11-29: **no credit or permission line on
any page** (it invites doubt); the manifests ship without a `credit`. The NASA material below is the fallback.

The direction D footage first came from two public NASA videos, cut by this product's own pipeline
(`app.clipper.standalone.clip_to_directory`) on GitHub Actions (`.github/workflows/showcase.yml`, driven by
`scripts/showcase/edit_decision_list.json`), never on the owner's laptop. Checked 2026-11-28.

- Source 1, "Shedding Light on Black Holes" (`black_holes`): the sections below through "Third-party material
  inside the footage", and "Black Holes: cut results".
- Source 2, "Eye on Neptune" (`eye_on_neptune`): "Source 2: Eye on Neptune" (vetting evidence, edits, credits).
- The NASA licence decision ("Licence decision") covers both.
- Source 3, "$1 vs $500,000 Plane Ticket!" by MrBeast (`mrbeast_plane`): **dropped** (the only copy is a Japanese
  dub). "Source 3" keeps the permission, the private-source rules and its runs.
- Source 4, "Drive Around Earth In Lamborghini, Keep It!" by MrBeast (`mrbeast_6c`): "Source 4" (window, edits, cut
  results). The MrBeast sources are not NASA material: none of the NASA rules apply to them, and their own rules are
  stricter about where the file may go.

## Source

| | |
|---|---|
| Title | NASA ScienceCasts: Shedding Light on Black Holes |
| Publisher | NASA Science Mission Directorate (Science@NASA), NASA Headquarters |
| Released | 2019-08-13 |
| Library page | https://images.nasa.gov/details/301_BlackHoles (standard library URL; not opened in a browser. The item was read through https://images-api.nasa.gov/asset/301_BlackHoles and its metadata.json) |
| File used | https://images-assets.nasa.gov/video/301_BlackHoles/301_BlackHoles~orig.mp4 (1920x1076, 246.74 s) |
| Captions (reference only) | https://images-assets.nasa.gov/video/301_BlackHoles/301_BlackHoles.srt |
| Narrator | Not credited anywhere on the library page or in the video. No one appears on camera in the parts used. |
| Music | None under the narration. Measured: 52 gaps that fall to digital silence (-60 dB) between sentences, evenly spread through the narration. The only music is the Science@NASA intro sting (0-13.9 s), which is cut. |

### Why this video (and not another NASA one)

NASA's own guidelines (below) allow advertising use of its footage but forbid current NASA employees'
"names, likenesses or other personality traits" and the NASA insignia in advertisements. Nearly every
narrated NASA production (Goddard/SVS) also carries a licensed music bed (e.g. SVS 4619 "Tour of the Moon
4K Redux": "Music Provided By Killer Tracks"), which NASA cannot pass on ("NASA's use does not convey any rights
to others"). Six Goddard candidates tested had continuous audio under the narration (1-6 silent gaps in 3-6
minutes). The 2019 ScienceCasts are narration-only; this one has the strongest visuals and hooks.

ESA/Hubble and ESA/Webb were ruled out as sources: their terms exclude music from CC BY ("music ... on this site
[is] not released under the Creative Commons Attribution 4.0 International license"). ESO's own terms are
inconsistent on music.

## What was changed before cutting (working copy)

The working copy (125.05 s, built in the showcase workflow from `scripts/showcase/edit_decision_list.json`, never
committed) is the original with these edits only. Every cut sits in a pause between sentences.

| Original time | Treatment | Why |
|---|---|---|
| whole video | crop 1642x924 at (264,152) | removes the persistent "science @ NASA" insignia bug (top right) and the Event Horizon Telescope logo (top left on EHT frames); keeps the image credit lines |
| 0.0-20.1 s | cut | Science@NASA bumper (NASA wordmark) and screenshots of science.nasa.gov (NASA insignia, a tweet with a group photo); their crossfade ends at 20.033 s |
| 84.2-138.6 s | cut (myth 2) | an artwork credited "Robin Dienel, Carnegie Institution for Science" whose licence could not be verified; and narration naming and quoting Dr. Dan Evans (NASA Headquarters astrophysicist) over his photo card |
| 174.3-203.95 s | cut (myth 4) | Stephen Hawking's photo and name card (estate rights) appear before the sentence ends |
| 229.2-246.74 s | cut | "visit science.nasa.gov" and the NASA end card |

Working time to original time: `orig = work + 20.1` (work < 64.1), `work + 74.5` (64.1-99.8), `work + 104.15` (>= 99.8).

## Licence decision

**NASA material: usable in advertising, with conditions we meet.** Quoted from NASA's pages, fetched 2026-11-28.

NASA Advertising Guidelines (https://www.nasa.gov/nasa-brand-center/advertising-guidelines/, page last updated Mar 31, 2025):

> "Many NASA images and selections of film and video footage produced and publicly released by NASA may be used
> for advertising purposes. However, there are rules regarding the appearance of NASA astronauts' or NASA
> employees' names, likenesses or other personality traits in advertising materials. Astronauts or employees who
> are currently employed by NASA cannot have their names, likenesses or other personality traits displayed in any
> advertisements or marketing material."

> "NASA does not permit use of the NASA Insignia and other NASA indicia in advertisements."

> "As a U.S. government agency, NASA will not promote or endorse or appear to promote or endorse a commercial
> product, service or activity."

NASA Images and Media guidelines (https://www.nasa.gov/nasa-brand-center/images-and-media/, page last updated Oct 27, 2026):

> "NASA content - images, audio, video, and media files ... generally are not subject to copyright in the United
> States."

> "If the NASA material is to be used for commercial purposes, including advertisements, it must not explicitly or
> implicitly convey NASA's endorsement of commercial goods or services."

> "If a NASA image, audio, video or media includes an identifiable person, using the media for commercial purposes
> may infringe that person's right of privacy or publicity, and permission should be obtained from the person."

> "NASA occasionally uses copyright-protected material of third parties with permission on its website. ...
> NASA's use does not convey any rights to others to use the same material."

> "NASA should be acknowledged as the source of the material."

The same page's COMMERCIAL USE section also says:

> "For use of NASA images clearances may be necessary for images that include any NASA logos or NASA employees to be
> used as cover art or in promotional content.  Otherwise, NASA imagery can be generally used editorially within
> published works that are not promotional in nature."

Read alone, that sentence only blesses editorial use. It is not the governing clause for us: the Advertising
Guidelines quoted above address promotional use directly ("Many NASA images and selections of film and video
footage ... may be used for advertising purposes") and set the conditions (no current employees' names, likenesses
or personality traits; no insignia; no endorsement). The clearance it mentions is for logos and NASA employees,
which the working copy removes.

Conditions every shipped file must pass (checked per file when the clips are judged):
- no identifiable person on screen (astronaut footage is not used at all);
- no NASA insignia or wordmark in any frame (the bug is cropped; bumpers and the end card are cut);
- no title, hook or caption that says "NASA";
- the page credits NASA as the source of the footage (footer or beside the media) and nothing more: no "as used by
  NASA", no NASA logo, nothing that implies endorsement.

Residual risk: the narrator's voice. They are not named in the video or on the library page, but a voice is a
"personality trait" if the person is identifiable. Low risk; listed for the owner.

**Owner decision before go-live.** The Advertising Guidelines also say:

> "Companies interested in producing NASA-related advertisements must notify the Multimedia Division of NASA's
> Office of Communications. Requests should describe the intended use of NASA imagery in the ads. ... Requests
> regarding NASA related advertisements must be made in writing by sending an e-mail to
> nasa-merchandise-&-brand-team@mail.nasa.gov."

The page is not about NASA, but it does use NASA footage in marketing. Whether to send that notice is the owner's call.

## Third-party material inside the footage

NASA's video includes images from other organisations, each credited on screen. Their licences (checked at the
origin) require the credit to be shown visibly and unaltered. The in-frame credits survive the crop but are small in
a Short, so the page must print the lines below beside (or directly under) the footage that contains them.
`manifest.json` lists which credits each shipped file contains.

| Working time (s, approx.; measured on an earlier cut, re-check on the rebuilt copy) | On-screen credit | Licence | Checked at |
|---|---|---|---|
| 0-2, 4-6 | NASA/JPL-Caltech - Artist Rendering | NASA/JPL: no copyright, NASA guidelines | NASA guidelines above |
| 2-4 | NASA/NRAO/AUI/NSF - Artist Rendering | NRAO: "All NRAO produced images and videos on this site are copyright protected on behalf of ... (NRAO), (AUI), and (NSF), and are licensed for use under the Creative Commons Attribution 4.0 Unported license"; "The image or video credit ... must be clearly visible". Its narration restriction covers NRAO's own narrated videos, not an image inside NASA's. | https://public.nrao.edu/media-resources/ |
| 6-8 | NASA - Artist Rendering | NASA | |
| 7-9 | ESO/WFI (Optical); MPIfR/ESO/APEX/A.Weiss et al. (Submillimetre); NASA/CXC/CfA/R.Kraft et al. (X-ray) | ESO: CC BY 4.0 ("Unless specifically noted, the images, videos, and music distributed on the public ESO website ... are licensed under a Creative Commons Attribution 4.0 International License"); Chandra: "no claim to copyright is being asserted" | https://www.eso.org/public/images/eso0903a/, https://chandra.harvard.edu/photo/image_use.html |
| 9-16 | Computer Simulation, Credit: NASA, ESA, D. Coe, J. Anderson, R. van der Marel (STScI) | NASA/ESA Hubble release (NGC 1600, 2016): NASA public domain; ESA/Hubble CC BY 4.0 | science.nasa.gov/image-detail/behemoth_blackhole/ |
| 26-40, 101.6-125 | Credit: Event Horizon Telescope Collaboration - 2019 | CC BY 4.0, published by ESO as eso1907a, credit "EHT Collaboration", no exception noted | https://www.eso.org/public/images/eso1907a/ |
| 42-49, 58-63 | NASA/GSFC - Artist Rendering; NASA/GSFC Conceptual Image Lab | NASA | |
| 50-57 | NASA/Swift/Aurore Simonnet, Sonoma State Univ. - Artist Rendering | NASA (NASA education and public outreach artwork, credited to NASA) | |
| 77.6-98.6 | Artist Rendering - Not to scale | NASA | |

ESO's terms also say: "ESO materials, images and videos may not be used to state or imply the endorsement by ESO or
any ESO employee of a commercial product or service" and "If an image includes a picture of an identifiable person,
using that image for commercial purposes is not permitted." Neither applies here.

## Black Holes: cut results

Run 46085200172 (success): 3 clips returned for 8 asked.

| Clip | Title | Decision | Why |
|---|---|---|---|
| `clip_01_20_50` | Myth Busted: Black Holes Emit Light | **Keep** | Title and hook match myth 1. The 0.37 s dark stretch at 16 s is NASA's own dissolve, not a render fault. |
| `clip_02_64_85` | How Close Can You Get to a Black Hole? | **Keep** | Matches myth 3. Note: it opens on the spoken "Myth 3" (and its title card), which a page caption may want to account for. |
| `clip_03_86_117` | (not shipped) | **Reject** | Ends mid-sentence ("…learn even more about the properties"); drifts from swap-the-sun into the EHT/Einstein lines and NASA's outro; 0.9 s of black at 10.1 s. The mid-sentence end is being investigated separately in `app/clipper/`. |

The burned-in caption detector said **True** (the myth title cards print the spoken sentence); the driver override
kept our word captions, as the edit list documents.

`cut_on_push` is now **false** for this source, so later pushes do not re-cut it.

## The standard every shipped frame meets

- No identifiable person (no faces, no name cards; astronaut footage is not used at all).
- No NASA insignia, wordmark or logo in any frame; no title, hook or caption that says "NASA".
- No third-party material unless its licence allows commercial use, checked at the origin, with its credit kept.
- No licensed music: narration only, measured (a narration-only track falls silent between sentences).
- No dated or housekeeping lines ("on September 9", "visit science.nasa.gov").
- Every cut sits in a pause between sentences; nothing of a removed segment's picture leaks in (bumpers, dissolves).

## Source 2: "NASA ScienceCasts: Eye on Neptune" (`eye_on_neptune`)

Vetted on 2026-11-28 from the workflow's vetting pack (contact sheets every 2 s, top-corner strips every 4 s,
bottom credit band every 2 s, frames at every cut point, silence profile, caption wording scan), plus five single
full-resolution frames fetched by range request to test the bug treatment.

| | |
|---|---|
| Original | https://images-assets.nasa.gov/video/302_EyeOnNeptune/302_EyeOnNeptune~orig.mp4 (NASA HQ, Sept 2019) |
| Size / sha256 | 92,878,849 bytes / `63e01601b2964438a9a7650fdeb87bbaf3f69699aa9e87c2f9cb8cc9c4753e86` (pinned) |
| Streams | H.264 1900x1068 30 fps; AAC stereo 48 kHz (track used) + AC-3; 194.9 s |
| Verdict | **Passes, as a 59.37 s working copy of three segments.** `approved: true`, `cut_on_push: true` |

### Kept segments (original seconds) and why each boundary is where it is

| Segment | Keep | Says | Boundary evidence |
|---|---|---|---|
| 1 | 14.40-21.40 | "It is an ice giant, a planet of monster storms, and a recluse rarely seen." | Speech 14.76-21.07 (-60 dB pauses 13.85-14.76, 21.07-21.73). The Science@NASA wordmark is still faintly visible at 14.19 and gone by 14.29. "September 9th" is drawn on screen from ~22 s. |
| 2 | 98.49-128.90 | "Voyager 2 provided our closest glimpse of Neptune … a dark and violent vortex … Since then, observatories such as the Hubble Space Telescope have given us additional observations of the planet from afar." | Speech 98.91-128.84 (pauses 98.06-98.91, 128.84-129.74). The preceding "…in 1989." ends at 98.06. The Hubble-to-Neptune dissolve starts ~129.0. |
| 3 | 139.44-161.40 | "Scientists have determined that Neptune has seasons … spanning decades instead of months … including right here on Earth." | Speech 139.86-161.34 (pauses 139.08-139.86, 161.34-162.00). The Earth shot dissolves into a Stellarium sky from ~161.6. |

The segments join as one coherent narration: "…a planet of monster storms, and a recluse rarely seen. Voyager 2
provided our closest glimpse … from afar. Scientists have determined that Neptune has seasons …".

Working time to original time: `orig = work + 14.40` (work < 7.0), `work + 91.49` (7.0-37.41), `work + 102.03`
(>= 37.41).

### What was dropped, and why

| Original | Reason |
|---|---|
| 0-14.40 | Science@NASA bumper and wordmark (fades out 13.7-14.3). |
| 21.40-64.66 | Dated lines ("on the night of September 9 … at opposition", "evenings in September"); stargazer silhouettes (32-38 s) and a person at a computer (40-42 s); "September 9th" on screen. |
| 64.66-89.17 | Stellarium-rendered sky and sky chart ("Skymap Credit: Stellarium", 44-69.6 s) under a sentence that runs 65.08-80.57, so no sentence-boundary cut avoids it (see licences below). Without it, "That atmosphere surrounds…" (81.29-88.84) has no antecedent. Also ends in a dissolve into 1977 launch footage (~88.85). |
| 89.17-98.49 | "This opposition event also comes just after the 30th anniversary of the Voyager 2 spacecraft's flyby of the planet, in 1989." (dated); a "1989" title on screen. |
| 128.90-139.44 | "NASA scientists have learned, for instance, that unlike Jupiter, the Neptune vortex disappears for a time…" (says NASA). |
| 161.40-194.9 | Stellarium sky; "So consider taking a look at … Neptune in September" (dated); telescope silhouettes; "visit science.nasa.gov"; NASA end cards. |

### Insignia bug

A "science @ NASA" bug with the NASA insignia sits top right from 12 s to 2:56, at about x 1635-1840, y 55-142 of
1900x1068 (measured from the 0.658-scale corner strips; uncertainty about ±5 px). No single 16:9 window clears it:
a window below it is at most ~1624 px wide, and the kept shots carry credits or labels at both edges (left-edge
"Artist Rendering" and the 1996/1998/2002 year labels at x ~89-312; right-aligned credits to x ~1818). So each
segment gets the treatment its own frames allow, scaled to a common 1900x1068 (segments are scene cuts, so a
change of window at a join reads as an edit):

| Segment | Treatment | Evidence |
|---|---|---|
| 1 | crop 1618x910 at (0,158) | Dense starfield behind the bug, where `delogo` left a visible streaky block (frame at 17 s). The window keeps the planet (x ~742-1128) and the left credit. |
| 2 | crop 1618x910 at (282,158) | The Voyager photos pass under the bug at 1:50-1:58, where `delogo` would smear them. Frame at 113 s through this window: clean, no bug, photos intact. Keeps the right-aligned credits. |
| 3 | `delogo` x 1622, y 44, w 232, h 112 | Corner is black or sparse stars; the frame at 149 s showed no trace. The full frame keeps the year labels (left) and the Sromovsky/Fry credit (right). A faint trace is possible for ~0.5 s at the segment's start, where the previous shot's speckled starfield is dissolving out. |

The workflow's rebuild step uploads top-right and top-left corner strips of the built working copy (`checks/`);
those are the proof that no insignia survives.

### Credits in the kept ranges, and their licences

| Working time (approx.) | On-screen credit | Licence |
|---|---|---|
| 0-7.0, 7.0-14.5, 30.5-38 | Artist Rendering | NASA (no copyright in the US; see "Licence decision") |
| ~16.5-28.5 | (none) Voyager 2 photographs of Neptune | NASA/JPL. NASA marks third-party material "as copyright protected with the name of the copyright holder"; these are unmarked. |
| ~38-46.5 | Image Credit: NASA, L. Sromovsky, and P. Fry (University of Wisconsin-Madison) | NASA Hubble release "Brighter Neptune Suggests a Planetary Change of Seasons" (May 15, 2003), hosted by NASA at https://science.nasa.gov/missions/hubble/brighter-neptune-suggests-a-planetary-change-of-seasons/ with credit "NASA, L. Sromovsky, and P. Fry (University of Wisconsin-Madison)" and no copyright notice. HubbleSite's copyright page (https://hubblesite.org/copyright) now redirects to NASA's Images and Media guidelines. Treated as NASA material; keep the credit line. |
| ~46.5-55 | Voyager 2 Images Time-Lapse | NASA/JPL |
| ~56-59.4 | (none) full-disk Earth | NASA (unmarked) |

**Stellarium (why segment 2 of the original plan was dropped).** Stellarium's FAQ
(https://github.com/Stellarium/stellarium/wiki/FAQ), on "Can I use Stellarium screenshots or videos in my
book/website/blog/vlog/calendar/almanac etc?": "If you want to use screenshots or video sequences for publications,
videos, presentations etc., this is fine in principle for non-profit productions (or those released under
CreativeCommons terms) if credit is given. However, some of the images and textures used by Stellarium, and
especially the skyculture data, are copyright by others, [and] may require separate attribution or copyright/use
clarification with the original authors." A commercial landing page is neither non-profit nor CC-released, so
Stellarium frames are out.

The working-copy times above are measured from the original's credit bands; re-read them from the job's
`checks/credit_band_*.jpg` strips of the built copy before printing credits on the page.

### People, dates, NASA wording, music

- People: none in the kept ranges (Neptune renders, Voyager renders and photographs, Hubble images, a Hubble
  rendering over Earth, a full-disk Earth). Every person in the video (silhouettes at 32-38 s and 2:52-2:56, a person
  at a computer at 40-42 s) is in a dropped range.
- Dated lines: none kept. The vetting scan flagged only "in 1989", whose cue overlaps segment 2's start in the SRT
  timing, but the spoken words end at 98.06, before the 98.49 cut. The on-screen year labels 1996/1998/2002 are
  observation dates on historical images, not time-sensitive copy.
- "NASA" spoken or captioned: none kept.
- Music: narration only. Every 15 s window of every kept segment holds a pause at -50 dB; 39 pauses at -60 dB
  across the video.
- Caption detector: the source has no burned-in speech captions in the kept ranges (only credits and year labels),
  so the driver keeps our captions if the detector misfires; its real verdict is logged.

## Source 3: MrBeast, "$1 vs $500,000 Plane Ticket!" (`mrbeast_plane`)

| | |
|---|---|
| Video | https://www.youtube.com/watch?v=1WEAJ-DFkHE, channel MrBeast (`UCX6OQ3DkcsbYNE6H8uQQuVA`), published 2023-04-01. Found with a yt-dlp metadata search. |
| File used | The owner's own copy: 1280x720, 631.01 s (the YouTube listing says 630.94 s), 90,636,907 bytes, sha256 `514aebbba45ae4b91a72d9a5c3c1d631e8a62b514b5e0b6eb347b144ec998e59` (pinned; the job fails on any mismatch). |
| Permission | **used with written permission from MrBeast's team (on file with the owner); credit wording: TBD from that email.** Nothing from the email is in this repository. |
| Credit (placeholder) | "Footage: MrBeast, used with permission", until the owner gives the wording from the email. It goes on the page beside the footage, not into the pixels: the Shorts carry no burned-in credit, so a change of wording needs no re-cut. |
| Scope | The landing website only. |

### The source never becomes public

The repository is public, and so are its Actions artifacts, releases and logs. So:

- The job never downloads from YouTube. A GitHub runner got YouTube's bot check (run 46182190727: "Sign in to
  confirm you're not a bot", before any format was listed), and the owner chose his own copy instead.
- That copy is stored **encrypted** as the asset `mrbeast_plane.mp4.enc` (90,636,928 bytes) of this repository's
  release `showcase-src-mrbeast`: `openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt`, with the key in the
  repository secret `SHOWCASE_SOURCE_KEY`. The asset is public but useless without the key. The job downloads it
  with `gh release download`, checks its size, decrypts it in a step that is the only one to see the key, and checks
  the plaintext's sha256 and size.
- The decrypted file is never uploaded, committed or cached, and neither is the working copy, the transcript or the
  job's own log. The artifact holds only finished Shorts, posters, contact sheets and JSON (manifests, the judge's
  evidence, a sentence outline that keeps only each sentence's first words). The scrub step's media gate deletes any
  video or audio file longer than a clip (`--max-media-seconds`) before upload.
- The landing film's stills follow the same rules: for this source the atlases and the decks' faces are made and
  rendered in one job, and only the rendered stills are uploaded (no `film-inputs` artifact).
- Shorts, stills and caption text are never committed; reviewed copies go only to the owner's gitignored
  `content/site-previews/D/`.

### What was changed before cutting (working copy)

No compliance crop: the permission covers the picture as it is. Only sponsor reads and channel housekeeping are cut.
The video has no sponsor read (checked against its YouTube captions; SponsorBlock lists none either). Times are
original seconds, estimated from the caption cue times. The soundtrack has a music bed, so it is never silent: the
rebuild (`"snap": "quiet"`) moves each cut to the quietest moment within 0.35 s and refuses a cut with no dip of
4 dB under the level around it. The cut run's `checks/plan.json` records where each cut landed; those numbers are
then pinned in the edit list, so the landing film rebuilds the same copy. A 30 ms audio fade either side of each join
keeps the music from clicking.

| Original (before snapping) | Treatment | Why |
|---|---|---|
| 66.55-74.15 | cut | "And if you guys think this is crazy, wait until later in the video when we have the world's most expensive plane ticket on the planet." and the pilot's reply: a teaser for the long video, which is wrong in a Short |
| 143.85-145.95 | cut | "This isn't Feastables chocolate. I want a refund.": a plug for the creator's own chocolate brand (SponsorBlock: selfpromo 143.82-145.89) |
| 615.3-631.01 | cut | "So, if you wanna fly on the most expensive jet ... subscribe." (SponsorBlock: interaction 615.34-620.74) and the outro (620.51-630.94) |

SponsorBlock's rows had no votes, so they were only hints; the boundaries come from the captions and the audio.

Cut options: 8 clips asked, at most 45 s each, memes off, music off, no watermark, no brand. B-roll is off for this
source: the people on the planes are the picture, and a stock cutaway would replace them. The burned-in caption
detector is overridden (logged, not obeyed): the video's on-screen text is price tags and titles, not speech captions.

### Runs so far

| Run | What happened |
|---|---|
| 46182190727 | YouTube's bot check refused the runner ("Sign in to confirm you're not a bot"). Nothing downloaded. The owner then chose his own encrypted copy. |
| 46234309020 | "bad decrypt". The key file was written with a CRLF line and `openssl -pass file:` kept the carriage return; the secret holds the key without it. `scripts/showcase/decrypt_source.sh` now tries that form (and a stripped, BOM-prefixed or BOM-less one) and keeps a result only when its sha256 and size match. |
| 46234618796 | Decrypted and verified. The quiet snaps found 10-20 dB dips at every cut (66.21, 74.375, 144.15, 145.99, 615.395). The cut returned no clips: the copy's only audio stream (tagged `und`) is a **Japanese dub**, so the clipper heard Japanese and skipped its speech path. No Shorts were made. |
| 46237181657 | `scripts/showcase/language_check.py` (three 25 s samples through the pipeline's own speech-to-text, before any clip is cut) heard Japanese, Japanese, Japanese and stopped the job. The NASA black_holes copy, as the control, heard English three times. |

The release asset is being replaced with the English original; the edit list takes its new sha256, size and
encrypted size, and the cut runs again from there.

## Source 4: MrBeast, "Drive Around Earth In Lamborghini, Keep It!" (`mrbeast_6c`)

| | |
|---|---|
| Video | https://www.youtube.com/watch?v=6C-xmYnZ_Rc, channel MrBeast (`UCX6OQ3DkcsbYNE6H8uQQuVA`), published 2026-11-28, 2979 s. Chosen by the owner after `mrbeast_plane` was dropped. |
| File used | The owner's own copy: 1280x720, audio tagged `eng`, 2979.09 s, 438,634,686 bytes, sha256 `0d4a331c0e1f9fb9f46be26ce3667c8ba32464c2b378d7002bf7d477adda0629` (pinned). Encrypted as `mrbeast_6C-xmYnZ_Rc.mp4.enc` (438,634,704 bytes) on the release `showcase-src-mrbeast`, same key and parameters as Source 3. |
| Permission, credit, private-source rules | As Source 3: written permission from MrBeast's team (on file with the owner), credit wording TBD, placeholder "Footage: MrBeast, used with permission"; never uploaded, committed or cached. |

### The working window (original seconds)

The video runs 50 minutes, so the working copy is an 11.6-minute window (695.39 s): the $100,000 briefcase run across
the USA and Monica's injury, chosen from the owner's own transcript (never committed). The cut points were snapped to
the quietest moment within 0.35 s on the runner (run 46242384501) and are now pinned as literal numbers; two that sit
in the middle of transcript gaps under loud music (720.84, and the first window's 1132.2) kept their positions.

| Original | Treatment | Why |
|---|---|---|
| 0-507.77 | not used | the Europe leg; the opening teaser ("... at the end of this video"); the Beast Games season 3 date plug (373-379) |
| 507.77-592.405 | kept | Jimmy's offer and the grocery store 10,000-calorie challenge, to its "$10,000." |
| 592.405-602.31 | cut | "take a picture of the map and throw it into Gemini and ask it to plot a short route" and the answer: a product placement for Google's Gemini |
| 602.31-720.84 | kept | the couple's talk in the car, the drive to Chicago |
| 720.84-792.935 | cut | the Starbucks scene: a brand integration with a sponsor read (its Cannonball drink, "order from Starbucks right now") |
| 792.935-845.705 | kept | the ring store and the practice proposal (the jeweller is named once, in passing) |
| 845.705-858.925 | cut | the return to Starbucks ("Your shift is over") |
| 858.925-1253.195 | kept | the stadium baseball catch, the state trooper stop, the Texas bull ride, Las Vegas, Santa Monica, shipping the car to China, Monica's broken fibula |
| 1253.195-1262.14 | cut | "Well, I did say at the start of the video that ..." (a line about the long video) |
| 1262.14-1307.325 | kept | "And I think we should probably give them space ..." to "I'll pretend like I am." |
| 1307.325-2979.09 | not used | the rest of the trip, the MrBeast Lab toys ad (2546-2553), the Whatnot ad (2681-2701) and the proposal finale |

Cut options: 8 clips asked, at most 45 s, memes, music and B-roll off, no watermark, caption detector overridden (it
said False on both runs, so the override changed nothing). The language gate heard English in all three samples.

### mrbeast_6c: cut results

Two cuts: run 46239937891 (the pipeline before the 7fe4174 fixes, the first 9-minute window) gave 4 clips, run
46242384501 (merged pipeline, the window above, `CLIP_AI_API_VISION_EFFORT=none`) gave 6. Every clip was judged from
the judge's contact sheet, caption grabs, first and last seconds, beat grabs, sentence checks and black/flash scan.

| Clip | Title | Decision | Why |
|---|---|---|---|
| 46239937891 `clip_03_473_518` | Mechanical Bull Ride Wins $10,000 | **Keep, with faults** (39.1 s) | the whole arc (the bull, the countdown, the ride, the $10,000); whole sentences; faces framed; no black or flash frames. Faults: its captions and the owner's transcript disagree three times ("At this point, y'all got to" / "One of y'all gotta"; "Come on" / "Hold on"; "I can't look" / "I can't work"), a listen decides; one grab of 8 shows the caption a word ahead (cut before the Whisper timing fix) |
| 46242384501 `clip_01_42_84` | Eating 10,000 Calories for a $10,000 Reward | **Keep, with faults** (36.2 s) | set-up, eating, final bite, "$10,000!"; whole sentences; captions on the word in all 8 grabs; faces framed. Faults: caption "I'm having a smoothie is about 5,000 calories" where two transcripts have "I can make a smoothie, it's"; the last ~2.5 s hold a frozen frame of the next scene, because the 0.45 s end-hold ran past the working-copy join (the Gemini cut; music only, no speech) |
| 46242384501 `clip_04_579_610` | Shipping the Lamborghini to China | **Keep, clean** (24.8 s) | from "the challenge of driving across America has finally come to a close" to "I'm excited to see China."; card LAMBO TO CHINA is said; captions match the owner's transcript word for word and sit on the word in all 8 grabs; faces framed |
| 46239937891 `clip_01_51_90` | Eating 10,000 Calories ... | Reject | ends on the Gemini placement (captioned "Jim and I"), a topic change after the payoff |
| 46239937891 `clip_02_302_337` | Catching Baseballs ... | Reject | set-up with no payoff; caption "a couple dits" for "dents" |
| 46239937891 `clip_04_264_296` | Grand Canyon Arrival ... | Reject | ends mid-sentence on "It"; spans the Starbucks join; the title does not match the clip |
| 46242384501 `clip_02_292_327` | Baseball Catch Challenge ... | Reject | mis-captions ("a couple deaths", "I Pull in three hit the ground"); no payoff; brightness jumps at 12.4 and 13.2 s |
| 46242384501 `clip_03_467_482` | Mechanical Bull 10-Second ... | Reject | set-up only; the first run's bull clip has the whole arc |
| 46242384501 `clip_05_615_631` | Injury Halts the Road Trip | Reject | caption "lead this challenge" where she says "leave"; a contestant crying in a hospital bed is the wrong tone for a product page |
| 46242384501 `clip_06_0_25` | Map to $100,000 Across the USA | Reject | "that plane" has no antecedent (the edit dropped its introduction); set-up only |

The kept Shorts are in the owner's `content/site-previews/D/mrbeast-shorts/` (never committed). Every clip's captions
come from Groq's Whisper. The kept clips' captions were diffed against the owner's own transcript (Deepgram, never
committed): the shipping clip matches; the other two disagree where listed, and a listen decides. A clean fix is the
product's editor (correct the words, re-render from the manifest), which needs each clip's source excerpt, made only on
the runner: a small job would rebuild it from the pinned working copy. That, or another cut, is the owner's call. Background brand signage (stadium boards, the Cardinals' uniforms) and other people (contestants,
a state trooper, rodeo staff) appear as they do in MrBeast's video; the permission is for his video as published.

### mrbeast_6c: the second round (three clean Shorts)

The owner's review of round one found two real faults, and both were fixed at the root.

**The held ending.** The grocery Short closed on a frozen frame of the next scene: its last kept stretch ended at a
working-copy join (the Gemini cut), and the renderer's 0.45 s run-on past the last word, plus the frame held under the
ending sting, came from across it. The pipeline now stops the run-on at the next word and at the first hard cut after
the last word, found frame by frame (`app.clipper.render.hold_stops`, `with_end_hold`), and shortens a last segment
whose own tail crosses a cut, so the held frame is always the clip's own. A customer clip cut from a stretch that ends
where the edit removed something can no longer close on what was removed. Tests: `tests/test_clipper_end_hold.py`
(the reported numbers) and a slow render of navy-then-yellow footage (`tests/test_clipper_render.py`). The judge now
counts the hold when it checks joins, and reports any hard cut after a clip's last caption (`ending_cut`).

**Captions, by evidence.** The refine job (`scripts/showcase/refine.py`, `refine.json`, on the decrypted source) sends
what each kept clip says to two transcribers that did not write its captions (Deepgram on the excerpt, Whisper
large-v3) and aligns both with the captions. A word changed only where two independent sources agreed against it,
then the clip was rendered again through the product's own editor (`app.clipper.editor.rerender_clip`), with the
fixed held ending.

| Short | Result | Evidence and changes |
|---|---|---|
| grocery, `clip_01_42_84` (re-rendered in run 46256324015) | **clean** | run 46255363549: "I'm having" -> "I can make" (both engines); "is" -> "it's" (Deepgram, the owner's transcript and run 46239937891's transcript; Whisper large-v3 heard "that's"). The ending now holds its own shot. Kept: "Mmm." and "Oh," (both engines omit these interjections; the editor cannot delete a caption word) |
| shipping, `clip_04_579_610` (run 46242384501) | **clean** | run 46255363549: no two sources agree against any word |
| trooper stop, `clip_04_126_152` (cut from `mrbeast_6c_b` in run 46256781695, re-rendered in run 46260272131) | **clean** | run 46259310082: "go ahead and step back" ("and" heard by both engines and the owner's transcript; the editor cannot insert a word, so "ahead" carries it); "He said something." -> "He said so." (Whisper large-v3 and the owner's transcript) |
| bull ride, `clip_03_473_518` | **dropped** | no two sources agree on any alternative for its disputed words, both engines hear "ball" where the picture is a mechanical bull, and the ride's captions are confirmed by neither (crowd noise): they cannot be verified |

`mrbeast_6c_b` is a second window of the same file (858.975-1034.1 s: Chicago, the stadium catch, the drive into
Texas and the state trooper stop), cut with Deepgram, the product's default speech-to-text, for the third Short. Its
end, and two of `mrbeast_6c`'s cuts, sit in transcript gaps under loud music, where the quiet snap finds no dip; they
keep their transcript positions (`no_snap`, with the measurement in the edit list).

### mrbeast_6c: landing film (stills approved by the owner on 2026-11-29; full film rendered)

Run 46249920083 (`scripts/landing_film/film_mrbeast.json`, written by `config_from_cut.py` from run 46242384501):
stills only, in one job that decrypted the source (sha256 verified), prepped and rendered both cameras, and uploaded
only the rendered frames (`frames-private`) and the review sheets (`film-review`). The strip is working-copy
25.355-650.24 s; the four blades fall on the grocery and shipping clips' own edges, and the decks show those two
kept Shorts. Tile counts per piece are the approved film's (6/8/3/5/9), so camera, blades and decks land where they
did; the stretch between the two clips (495 s) is compressed into the three middle tiles.

The footage measures 0.229 mean linear luminance against the NASA footage's 0.069, so the screens' light was
scaled to emit 1.26 (from 2.3) by the square-root rule, with footage saturation 0.8 so the blade stays the one red.
A desk bracket at emit x0.6 and x1.5 on frames 128 and 159 is in the same review. Copies (never committed):
`content/site-previews/D/mrbeast-stills/` (`contact.jpg` sets every still beside the approved full run 46145120281
at the same beat).

**Shipped (2026-11-29).** The owner approved those stills, at that light. The full film was rendered by run 46256694862
(32 chunk jobs, each decrypting the source and prepping only its own frames; no atlas or face left a runner) and
encoded as the NASA film was (desk: critical pack 2.11 MB, all frames 5.65 MB at WebP q86; phone: 1.54 / 4.01 MB).
The three clean Shorts were web-encoded by run 46260729346 (4.55 MB together). Both replace the NASA media in
`saas/web/static/media/d/`. `film.json` carries the credit ("Footage: MrBeast, used with permission.", until the
owner gives the wording from the email), the three stills' descriptions and the source; `shorts.json` carries each
Short's description, hashtags and index in its own job, and the grocery Short's `handoff_s` (4.09 s, its own clock at
the frame deck 0 shows when the film ends). `scripts/landing_film/shorts.json` is the page's Shorts (the MrBeast
three); the NASA three are kept in `shorts_nasa.json`, and `film.json` (the NASA film's config) points at it.

**Sign-in loops (2026-11-30, removed 2026-12-01).** The sign-in pages took E's plain look; the loops and their
encoder are gone.

**The trailer (2026-12-01).** The home page's "Watch the trailer" plays these frames as a plain video:
`saas/web/static/media/e/trailer-{desk,phone}.{mp4,jpg}`, made by `scripts/landing_film/trailer.py` from the packs and
the first Short as they ship. Re-run it whenever the film or the Shorts change.

**The Hindi Shorts (2026-12-03).** Direction E's hero and proof lead with three Hindi Shorts (`"language": "hi"`,
ids `sj_*` in `shorts.json`, 3.56 MB with posters); D shows only its film's Shorts. Source: Sourav Joshi Vlogs, "New
ROBOT for HOME" (https://www.youtube.com/watch?v=Yw1fqbsNjJg, 769.5 s, sha256 94529dfc…3c6f), used with Sourav
Joshi's permission (the owner's friend). Cut locally, not on Actions: `language_check.py` (3 of 3 samples Hindi),
`vet.py`, then `run_clip.py --language hi --no-broll` (Sarvam transcript, default bold captions, framed; count 3,
then `--prompt` for one more moment), and the product's editor (`editor.rerender_clip`: a `cut.keep` for whole
sentences at both ends and a hook text) on the kept three. One AI pick was dropped (it ran from the robot into a
farm-house walk). Titles, descriptions and hashtags were rewritten in Hinglish where the AI's were English or off.
Web-encoded with `scripts/landing_film/shorts.py`'s `encode` at the manifest's crf 33.

## Open items

- **Credit times on the built copies.** Re-read both sources' credits from the job's `checks/credit_band_*.jpg`
  before the page prints them; list each shipped clip's credits in this file.
- **Caption-detector override** is on for both sources (Black Holes: title cards; Neptune: precaution). Keep it
  in the record and in the report to the owner.
- **NASA advertising notice.** Whether to email nasa-merchandise-&-brand-team@mail.nasa.gov before go-live is the
  owner's call (clause quoted under "Licence decision").

- **Neptune's treatment is proven only on single frames.** The `delogo` trace at segment 3's first ~0.5 s and the
  crop windows must be checked on the built copy's corner strips and the clips' contact sheets.
- **Narrator's voice** (uncredited in both videos): a low residual risk, recorded under "Licence decision".
- Web encodes, posters, the hero excerpt, the high-quality excerpt and `manifest.json` are not built yet.
