# Motion Shorts: audio (voice, word timings, music, SFX, mix)

Status: December 2026, branch `team/motion-audio` (from `team/motion-spike`). Owner of this doc: the audio agent.
Visuals (templates, captions placement and style) and the SaaS integration live on `team/motion-visuals` and
`team/motion-product`; the fields they read from us are in section 4.

Everything heavy ran on GitHub Actions (4-core `ubuntu-24.04`, no GPU), never on the owner's laptop.

## 1. Voice bake-off

`scripts/motion_voice_bakeoff.py` + `.github/workflows/motion-voice-bakeoff.yml`: every engine speaks the same three
lines per language (a hook question, a number line, a "what if" line with an English loanword), then one job
transcribes every file with faster-whisper `large-v3` and scores it against the text it was given.

- **RTF**: synthesis seconds / audio seconds on the runner (model load and a warm-up line excluded). Under 1 is faster
  than real time.
- **WER / CER**: Whisper round trip. Whisper writes "828" where the voice said the words, so spoken number words are
  left out of the reference and digits out of the transcript. Whisper's own Hindi spelling habits (नमबर, पृत्वी,
  उंची) cost every voice about the same, so compare voices against each other, not against zero.
- **Pitch range**: the standard deviation of the voice's pitch in semitones (librosa pYIN). The "flat voice" number:
  higher is livelier.

Run 47211315545 (4 Dec 2026); Veena from run 47217992284 (all three lines). RTF varies ±40% between runners
(SYSPIN measured 0.23 and 0.43 in two runs); the ranking does not.

| Engine | Voice | Lang | RTF | WER | CER | Pitch (st) | Licence | Verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Kokoro-82M | af_heart, af_bella, af_nicole, am_fenrir, am_michael, am_puck, bm_george | en | 0.41-0.44 | 0.0% | 0.0% | 2.2-4.3 | Apache-2.0 | All word-perfect. |
| Kokoro-82M | bf_emma | en | 0.45 | 12.5% | 6.5% | 2.1 | Apache-2.0 | "And number one" heard as "A number 1". Dropped. |
| **Kokoro-82M** | **hm_omega** | hi | **0.40** | 11.7% | **8.2%** | **4.94** | Apache-2.0 | **Default Hindi.** Best usable accuracy, liveliest pitch of the usable voices. |
| Kokoro-82M | hf_alpha | hi | 0.41 | 11.7% | 8.2% | 3.07 | Apache-2.0 | Offered as the Hindi female voice. Same accuracy, flatter. |
| Kokoro-82M | hm_psi / hf_beta | hi | 0.40 | 13.9% / 12.8% | 8.2% / 9.0% | 5.09 / 3.63 | Apache-2.0 | Close; not offered (no gain over omega/alpha). |
| F5-TTS Hindi (SPRING Lab, IIT-M), 16 steps | spring ref voice | hi | **9.6** | 14.6% | 7.4% | 4.99 | CC-BY-4.0, "research intent" | Slightly clearer, 24x slower: ~6.5 min of TTS for a 40 s Short. Not viable on CPU. |
| Veena (Maya Research, 3B) | kavya | hi | **16.6-20** | 11.6% | 9.7% | 3.53 | Apache-2.0 | Best on the hook line (CER 2.9%), worse on the other two; 11-13 min of TTS per 40 s Short on CPU, 8.5 GB RAM; int8 quantisation ran the runner out of memory. Not viable without a GPU. |
| Piper | rohan | hi | 0.05 | 18.6% | 8.4% | 3.46 | engine GPL-3.0, data licence unconfirmed | Fast, not more accurate, licence unclear. |
| Piper | priyamvada / pratham | hi | 0.05 | 14.1% / 21.8% | 10.0% / 11.1% | 3.7 / 2.5 | CC BY-NC-SA data | Non-commercial. |
| MMS-TTS | hin | hi | 0.18 | 18.4% | 12.4% | 6.45 | CC-BY-NC-4.0 | Non-commercial, and slurs words. |
| SYSPIN VITS (IISc) | HindiMale / HindiFemale | hi | 0.26 | 40% / 38% | 27% | 3.8 / 3.4 | CC-BY-4.0 | Drops and garbles line endings ("सूर्यास्त दिखता है" heard as "सूख"). Rejected for Hindi. |
| **SYSPIN VITS** | **MarathiMale** / MarathiFemale | mr | 0.23 | 28% / 29% | **18.8%** / 20.0% | 4.4 / 3.8 | CC-BY-4.0 (credit) | **Offered for Marathi.** Native pronunciation (आणि, कोणती). |
| Kokoro-82M | hm_omega reading Marathi | mr | 0.42 | 26.7% | 20.9% | 5.19 | Apache-2.0 | Intelligible but Hindi-accented ("आनी" for आणि). Not offered. |
| SYSPIN VITS | BengaliFemale | bn | 0.24 | 27.8% | 20.0% | 4.05 | CC-BY-4.0 | Intelligible; Bengali needs a template font first, so not wired. |
| Indic Parler-TTS (AI4Bharat) | – | hi | – | – | – | – | Apache-2.0, **gated** | Not run: needs `HF_TOKEN` (below). |
| IndicF5 (AI4Bharat) | – | hi | – | – | – | – | MIT, **gated** | Not run: needs `HF_TOKEN`. Same F5 architecture as SPRING's, so expect a similar ~10x RTF. |

Marathi CER is high for every voice because Whisper's Marathi is weak; compare the Marathi rows with each other only.

**Listening verdict.** The agent cannot hear; the verdicts above are the measured numbers plus the Whisper
transcripts (`results.json`, field `heard`). The listening samples are the artifact `voice-bakeoff` of each run
(`<engine>/<voice>-<lang>/{0,1,2}.wav`), copied to `%TEMP%\opencode\motion-audio\bakeoff3\` (all voices incl. Veena) and `bakeoff2\`. The owner should listen
to `kokoro/hm_omega-hi`, `veena/kavya-hi` and `f5hindi/*` side by side before deciding whether a GPU voice is worth it.

**Decision.** Within ₹0 and a 4-core CPU, Kokoro `hm_omega` stays the Hindi default: nothing free, commercial and
fast is more accurate, and it has the widest pitch range of the usable voices. Its flatness is now worked on in the
delivery (section 2). Veena looked like the upgrade on one line, but over all three lines it is no more accurate
than Kokoro (CER 9.7% vs 8.2%: it samples, so some takes slip) at 19x real time. A GPU voice is only worth it if the
owner's ears prefer Veena's or F5's sound in the samples; the numbers alone do not justify one.

### Unlocking the gated models

Indic Parler-TTS and IndicF5 are free but gated on Hugging Face ("accept the terms"). To test them:

1. Sign in at huggingface.co, open https://huggingface.co/ai4bharat/indic-parler-tts and
   https://huggingface.co/ai4bharat/IndicF5, click **Agree and access repository** on each (approval is automatic).
2. Create a **read** token at https://huggingface.co/settings/tokens.
3. Add it as a repository secret named **`HF_TOKEN`**: GitHub → `sarthakdev143-lite/doomscroller` → Settings →
   Secrets and variables → Actions → New repository secret (or `gh secret set HF_TOKEN`).
4. Re-run the `motion-voice-bakeoff` workflow; the `parler` and `indicf5` jobs stop skipping themselves.

## 2. Voices and delivery

Voices live in `app/motion/worker.py` (`VOICES`, `DEFAULT_VOICE`); `python -m app.motion.pipeline --voice <id>`.

| Id | Language | Label | Speed |
| --- | --- | --- | --- |
| `af_heart` (default en) | en | US female, warm | 1.10 |
| `af_bella` | en | US female, energetic | 1.12 |
| `am_fenrir` | en | US male, energetic | 1.12 |
| `am_michael` | en | US male, calm | 1.06 |
| `bm_george` | en | British male, calm | 1.06 |
| `hm_omega` (default hi) | hi | Hindi male | 1.10 |
| `hf_alpha` | hi | Hindi female | 1.10 |
| `mr_male` (default mr) | mr | Marathi male (SYSPIN) | 1.08 (ffmpeg atempo) |
| `mr_female` | mr | Marathi female (SYSPIN) | 1.08 |

Every voice carries a `credit` line; SYSPIN's CC-BY-4.0 needs it in the video description (`audio.json` → `credits`).
Marathi voices need CPU `torch` in the motion venv (the render workflow installs it only for `*_mr` samples).

Delivery, in order:

- **Sentence by sentence.** Each line is split at `. ! ? ।`, each sentence voiced on its own, the model's padding
  trimmed off both ends (-42 dB, 30 ms kept), then joined with a pause by punctuation: `?` 0.24 s, `!` 0.20 s,
  `.`/`।` 0.18 s. Commas are left to the model. No more 0.3-0.5 s robotic gaps.
- **Shorts pace**: speed 1.06-1.12 per voice; scenes now open 0.08 s before the voice and close 0.25 s after it
  (was 0.12 / 0.35).
- **Emphasis**: every spoken number ("eight hundred twenty eight", "आठ सौ अट्ठाईस", "सहाशे एक") and every word
  that is also on screen (title in the hook, item name, facts headline) is lifted +3 dB with 20 ms ramps, using the
  aligned word times.
- **The #1 beat**: in a ranking, 0.3 s of silence is cut in before the #1 name ("And number one, … Augustus").
- **Loudness**: the final mix is two-pass `loudnorm` (measure, then linear) to **-14 LUFS**, true peak -1.5 dBTP.
  The render workflow prints `ebur128` for every sample to prove it.

## 3. Word timings (forced alignment on our own audio)

`app/motion/worker.py::_heard` runs faster-whisper `large-v3-turbo` (the model the render runners already cache)
with `word_timestamps=True` and the known line as `initial_prompt` over each voiced line.
`app/motion/audio.py::align` then maps Whisper's words onto the script's caption tokens **letter by letter**
(`difflib` on the letters of both, nukta dropped, lone-letter matches ignored), so a word Whisper misspells
(बूर्च कलीपा for बुर्ज खलीफा) still takes its time from the letters it got right. Words with under half their letters
matched are spread between their anchored neighbours; if under 30% of a line anchors, the line falls back to the old
estimate. The caption text is always the script's text, never Whisper's. `report.json` → `aligned` gives the
anchored share per line (1.0 on every line of all four samples in run 47211315593). A word is held on screen until
the next one starts unless there is a real pause (≥ 0.3 s).

## 4. What the visuals read (`audio.json`, and the same fields in the template data)

Each render writes `audio.json` next to the mp4, plus `audio/mix.wav` (the final -14 LUFS track) and three stems
`audio/voice.wav`, `audio/music.wav`, `audio/sfx.wav` (48 kHz stereo). The stems sum to the mix before its loudness
gain (`stem_gain_db`). A Remotion composition can play `mix.wav` as one `<Audio>`, or the stems separately.

All times are seconds from the start of the video. Field names follow `docs/saas/motion-engine.md` on
`team/motion-visuals` (Remotion props `scenes_t` and `words`); this branch only adds fields, never renames them.

```jsonc
{
  "duration": 31.47,                    // the video length (props.duration)
  "scenes_t": [                         // one per narrated line = one per scene, in order (props.scenes_t)
    {"start": 3.99, "voice": 4.07, "end": 7.54,   // scene opens, voice starts, scene ends (= next start)
     "count": [3.97, 5.17]}             // NEW: counter window, ends when the number is SAID; null = no counter
  ],
  "words": [{"text": "Bill", "start": 4.075, "end": 4.235}],   // props.words: the script's text, aligned times
  "reveal": 22.097,                     // NEW: ranking: the #1 name is spoken; facts: the cut after the hook
  "drop": 22.097,                       // NEW: where the music's drop lands (= reveal when a drop fits), else null
  "lufs": -14.0, "stem_gain_db": 5.81,  // mix loudness; gain the stems need to match it
  "voice": "af_heart", "credits": ["Voice: Kokoro-82M (hexgrad), Apache-2.0"],   // credits go in the description
  "files": {"mix": "audio/mix.wav", "voice": "audio/voice.wav", "sfx": "audio/sfx.wav", "music": "audio/music.wav"},
  "cues": [{"t": 3.895, "kind": "whoosh"}, {"t": 4.1, "kind": "tick"}, {"t": 20.697, "kind": "riser"},
           {"t": 22.097, "kind": "impact"}],      // already in sfx.wav; for syncing visuals to them
  "music": {"mood": "epic", "title": "Heroic Adventure", "artist": "", "file": "epic/Heroic Adventure.mp3",
            "offset": 78.5, "licence": "CC0-1.0"}
}
```

What we ask the visuals to do with them: the #1 shockwave/sparkle on `reveal` (when the name is actually said),
counters over `count` (the `pop` lands on `count[1]`), captions from `words` (no template change: the engine already
reads them). `mr` is a new language code: Devanagari, so treat it like `hi` for fonts.

**Wiring into the Remotion pipeline** (for whoever merges `team/motion-visuals` and this branch): the audio side is
three calls in `app/motion/pipeline.py`:

1. `plan = voice_plan(script, template, topic, lang, tone, voice, cache, out_dir)` before any frame (voice,
   alignment, beats, music placement);
2. `props = {**script, ..., **timing_props(plan)}` for Remotion (replaces `words_for` and the old `scenes_t`);
3. `mixed = soundtrack(plan, out_dir)` after the frames, then mux with `-map 0:v -map 1:a -c:v copy` (the engine's
   picture is final; `mix.wav` is already at -14 LUFS, so no audio filter in the mux).

The worker's `tts` step (`app/motion/worker.py`) replaces the engine branch's `tts` whole; the engine branch removed
the Playwright `frames` step, which this branch still uses for its HTML-template renders.

## 5. Music

`app/motion/music.json`: 24 tracks from **FreePD** (Kevin MacLeod, Rafael Krux, Bryan Teoh, Alexander Nakarada,
Orchestralis), **CC0 1.0**. FreePD closed in 2025; the files are fetched from the archive.org mirror
(`archive.org/details/freepd`) on first use into `MOTION_CACHE/music/<sha1>.mp3` and checked against the SHA-1
archive.org publishes. Nothing large is committed. FreePD's FAQ (Wayback, Dec 2024) says the music may be used on
YouTube, in ads, and "in an app that generates movies for users", with no attribution.

| Mood | Tracks |
| --- | --- |
| epic | Epic Blockbuster 2, Heroic Adventure, Strength of the Titans, Video Game Blockbuster, Kings Trailer |
| curious | Mysterious Lights, Infinite Wonder, Magic in the Garden, Travelers Notebook, Hear What They Say |
| funny | Llama in Pajama, Silly Boy, Going Bananas, Comic Game Loop - Mischief |
| dark | Horror Suspense, Hidden Truth, Evil Incoming, The Abyss |
| upbeat | Funshine, City Sunshine, Inspiration, Motions, Bollywood Groove, Beat One |

Tracks with famous-sounding titles in the mirror (e.g. "Cornfield Chase", Joplin rags, a BBC Earth file) were left
out on purpose: a Content ID claim is the risk, not the licence text.

- **Mood**: from the tone (`dramatic`→epic, `curious`→curious, `funny`→funny, `inspiring`→upbeat), switched to
  `dark` when the script talks about death, war, disaster, poison… (English and Hindi words) unless the tone is funny.
  The track within a mood is fixed per topic (hash), so a re-render sounds the same.
- **Drop on the reveal**: the track is scanned once (cached `<sha1>.drops.json`) for drops: points where the next
  2 s are ≥ 3 dB louder than the last 2 s. The strongest drop that still leaves room for the whole video is placed on
  `reveal` by starting the track at `drop - reveal` (`music.offset`).
- **Ducking**: the music sits 17 dB under the voice while any word is spoken (dipping 80 ms before the word) and
  comes back to -9 dB in pauses (350 ms release), from the aligned word times rather than a sidechain guess. 0.4 s
  fade in, 1.5 s fade out.
- Offline (archive.org unreachable) the clipper's synth beds play instead (`app.clipper.music.pick`).

## 6. SFX

Synthesised (`app/clipper/sfx.py`, nothing to license), placed from the beats in section 4 (`audio.cues`):

- **whoosh** 0.1 s before every cut, so it peaks on the cut;
- **ticks** while a counter runs, spaced like the counter's ease-out (fast, then slowing), and a **pop** when it
  lands;
- **riser** (1.4 s, new) ending exactly on `reveal`, then an **impact** on it.

`tick` and `riser` are always synthesised (their timing is the sound); the owner's pack still overrides whoosh, pop
and impact as before.

## 7. Cost and time

Run 47225988880 (head 0b70a71), 4-core runner, Whisper model cached, five samples:

| Sample | Voice | Alignment | Words anchored per line | Whole render | Loudness | True peak |
| --- | --- | --- | --- | --- | --- | --- |
| ranking_en | af_heart | 45.9 s | 1.0 on all 7 | 154 s | -14.1 LUFS | -1.4 dBFS |
| facts_en | af_heart | 26.4 s | 1.0 on all 7 | 99 s | -14.1 LUFS | -1.4 dBFS |
| facts_en2 | af_heart | 45.6 s | 1.0 on all 7 | 151 s | -14.0 LUFS | -1.4 dBFS |
| ranking_hi | hm_omega | 81.4 s | 1.0 on all 7 | 291 s | -14.1 LUFS | -1.4 dBFS |
| ranking_mr | mr_male | 81.7 s | 0.92, then 1.0 on 6 | 295 s | -14.2 LUFS | -1.2 dBFS |

Alignment (Whisper turbo, one call per line) is the biggest audio cost; the voice itself is ~10-15 s. Joining the
lines into one or a few Whisper calls cut alignment to 16-34 s but lost whole lines (runs 47220905230, 47224284260:
an English line anchored 0%), so it was reverted. Whole-render times swing ±50% between runners.
₹0: every model and track is free for commercial use.

## 8. Files

- `app/motion/audio.py`: alignment, emphasis, beats → SFX cues, music pick/fetch/drop/duck, stems, loudnorm.
- `app/motion/worker.py`: voice registry, sentence pacing and trimming, Kokoro and SYSPIN engines, Whisper timings.
- `app/motion/pipeline.py`: wires it together, writes `audio.json`, stems and `mix.wav`.
- `app/motion/music.json`: the music library. `app/motion/samples/ranking_mr.json`: Marathi sample.
- `app/clipper/sfx.py`: `TICK` and `RISER` cues.
- `scripts/motion_voice_bakeoff.py`, `.github/workflows/motion-voice-bakeoff.yml`: the bake-off.
- `tests/test_motion_audio.py`.

## 9. Next

- Listen to the bake-off samples. Only if Veena or F5 clearly sounds better to an Indian ear is a GPU voice worth
  building; on accuracy they do not beat Kokoro.
- Add `HF_TOKEN` and rerun the bake-off for Indic Parler-TTS (its description prompt controls pace and emotion,
  which is exactly the "flat" complaint).
- Bengali: SYSPIN is usable once the templates carry a Bengali font.
