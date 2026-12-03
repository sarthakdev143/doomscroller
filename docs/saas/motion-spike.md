# Motion spike: faceless motion-graphics Shorts from a few answers

Status: SPIKE (December 2026). Branch `team/motion-spike`. Not wired into the panel, the SaaS or billing.

Goal: judge whether doomscroller can make a whole Short with no camera and no source video (a topic, a language and
a tone in; a 1080x1920 mp4 with voice, captions and music out) at ₹0 per video, so the product is more than "just
another clipping tool". The audience is global (US/UK/EU first, India as one market among many).

## 1. Formats chosen, and why

Research (all fetched 4 Dec 2026; the web-search API was down, so these are DuckDuckGo results and the pages themselves):

| Source | What it says |
| --- | --- |
| TaleTok, "Top 15 Faceless YouTube Channels in 2026, With Real Numbers" (taletok.io/blog/best-faceless-youtube-channels, May 2026, numbers pulled Oct 2026) | The most copied faceless format is the Zack D. Films 3D explainer (29M subs, 79B views; NYKentertain hit 1.5B views in 18 months with "what if / can you survive" 3D Shorts). Stickman explainers and 3D documentaries follow. |
| Revid, "Short Form Video Trends 2026" (revid.ai/blog/short-form-video-trends, updated 6 Nov 2026; 176,367 TikToks Oct 2025-Oct 2026) | Faceless tutorials/explainers: 156K median views vs 52K with a person on camera. YouTube Shorts: 200B+ daily views. Formats beat trending sounds. |
| FlowShorts, "10 Faceless Video Formats That Go Viral (2026)" (flowshorts.app/blog/best-video-ideas, Apr 2026) | #1 animated explainer + voiceover ("visuals should change every 2-3 seconds"), #2 trending facts & trivia with kinetic text, comparisons and listicles. |
| FluxNote, "Animated Shorts 2026" (fluxnote.io/guides/youtube-shorts-animation-format-2026, 9 Nov 2026) | Formats that work: explainers, countdowns, characters, data visualisation; kinetic typography is the cheapest to make. |
| YouTube / Instagram search, Dec 2026 | "3D size comparison (2026)" uploads (Universe / Solar System 3D size comparison) on both YouTube and Reels. |
| anijam.ai, "YouTube Shorts Trends" (refreshed Dec 2026) | Quick educational / explainer Shorts and faceless AI-voice channels listed among the year's lasting trends. |

What is trending globally falls into three families: (a) cinematic 3D character explainers (Zack D. Films), (b)
data comparisons / rankings / size comparisons in 3D, and (c) fact / "what if" explainers carried by big kinetic
text, icons and a narrator. Family (a) needs rigged 3D characters and per-shot direction: not templatable from a few
answers at high quality with code and no paid video model. So the spike builds one of each of the other two:

1. **3D ranking** (`ranking`): N items revealed smallest to biggest as glossy 3D pillars rising on a stage, the
   camera flying to each one, a counter ticking up, the #1 reveal with a flash and confetti, then a wide shot.
   Trending (countdowns, comparisons, 3D size comparisons), fully data-driven (5 names + numbers), and works in any
   niche: money, buildings, animals, sport, tech.
2. **Kinetic facts** (`facts`): a 7-beat "did you know / what if" story; each beat is a giant emoji, a 1-4 word
   headline slamming in word by word, or a giant counting stat, over a 3D field of floating low-poly shapes the
   camera flies through. The format of the global fact channels, template-able from any topic.

## 2. Stack and licences (everything ₹0)

| Part | Choice | Licence | Notes |
| --- | --- | --- | --- |
| Script | `app.clipper.ai` chain (free providers), one `ask_json` per video (`app/motion/script.py`) | – | Returns narration + scene data; validated before a template sees it. |
| Animation | HTML/CSS + three.js r158 in headless Chromium (Playwright), one screenshot per frame (`app/motion/worker.py`) | three.js MIT; Playwright Apache-2.0; Chromium BSD | WebGL runs on SwiftShader (CPU). Templates are pure functions of time (`window.seek(t)`), so frames render in parallel pages. |
| Voice | Kokoro-82M v1.0 via kokoro-onnx 0.6.1 | weights Apache-2.0 (huggingface.co/hexgrad/Kokoro-82M), kokoro-onnx MIT | English `af_heart` (the only grade-A voice); Hindi `hm_omega` (grade C, "MM minutes" of data, VOICES.md). |
| Captions | `app.clipper.captions.build_ass` (libass), `pop` style, bundled Noto Devanagari for Hindi | OFL | Word times estimated within each sentence (Kokoro's ONNX export has no durations). |
| Music / SFX | `app.clipper.music.pick` (owner tracks, else the synth beds) and `app.clipper.sfx` (synth whoosh/pop) | own synthesis | No owner tracks on the runner, so the samples use the synth bed. |
| Fonts | Anton, Montserrat, Noto Color Emoji (Google Fonts) | OFL | Downloaded into `MOTION_CACHE`, never committed. |

TTS options checked and rejected:

- **Repo's existing voice path** (`app/longform/voiceover.py`): Sarvam bulbul:v3, ElevenLabs, Cartesia. All paid
  APIs: ruled out by the ₹0 rule.
- **Piper**: engine is now GPL-3.0 (OHF-Voice/piper1-gpl). Hindi voices: `pratham` and `priyamvada` are trained on
  CC BY-NC-SA 4.0 data (non-commercial, ruled out); `rohan` is trained on IIT Madras IndicTTS, whose licence page
  (iitm.ac.in/donlab/indictts/downloads/license.pdf) did not load, so commercial use is unproven. Rohan was the most
  accurate Hindi voice in a Whisper round-trip test, so it is the first thing to recheck.
- **Coqui XTTS-v2**: Coqui Public Model License, non-commercial. Ruled out.
- **AI4Bharat IndicF5**: gated on Hugging Face (needs an account and accepted terms); ~0.3B+ params, too slow on
  CPU for this budget. Indic Parler-TTS (Apache-2.0) is the strongest free Hindi option to test next, at ~0.9B params.
- **Remotion** (checked its LICENSE.md, Dec 2026): free for individuals and companies of up to 3 people, even
  commercially; a company licence is needed above that, and reselling a derivative is not allowed. A SaaS that
  renders for customers is exactly the case to avoid, so the spike uses plain Playwright + three.js instead.

Kokoro round-trip check (faster-whisper small transcribing Kokoro's own output, laptop, before the no-laptop rule):
English was word-perfect for both voices; Hindi `hm_omega` was intelligible with small slips ("बूर्च कलीपा" for
"बुर्ज खलीफा"). Synthesis ran at about 1.6x real time on the laptop's 2012 i5.

## 3. Render time and cost

Measured on GitHub Actions (`.github/workflows/motion-spike.yml`, ubuntu-latest, 4 cores, no GPU), one job per sample:

RESULTS_TABLE

Laptop: one partial run before the owner's "no rendering on the laptop" rule (i5-3320M, 2 cores): a single page
took 0.4-0.9 s per 1080x1920 frame after `--disable-gpu-compositing` (1.3-2 s before it), i.e. 10-20 minutes for a
40 s Short. The laptop should never render these.

Cost: ₹0. AI: one free-tier text call per video. Voice, rendering, captions, music: open source on a free runner.
GitHub Actions minutes are free on a public repository; on a private one each Short spends the minutes above out of
the free 2,000/month.

## 4. Quality verdict

VERDICT

## 5. What the full feature needs

- **A fact-check pass.** The free AI chain got real facts wrong in 3 of 4 first drafts (a Las Vegas tower in a
  "world's tallest" top 5 at the wrong height; "the Moon adds 1.8 m/s to Earth's spin"; Mansa Musa "flooded Europe").
  The committed sample scripts were corrected by hand (`app/motion/samples/`). The product needs a second AI call
  that checks every number against its own knowledge with a source, or user review of the script before render,
  or both. Two calls per video, not one.
- **Template library**: each template is ~200-250 lines of HTML/JS. Next, in order of trend and fit: 3D size
  comparison (scaled spheres/objects with a human for scale), map/flag "country vs country", history timeline,
  bar-chart race, "what if" with a 3D globe. Every template needs palette/tone variants and an end card.
- **Questions UI**: topic, language, tone, template (or "pick for me"), voice, caption style, then a script review
  step (edit the lines and numbers before render: this is also the fact-check safety net).
- **Billing as minutes of output**: a 40 s Short is ~0.67 min; price per output minute, with the AI fact-check and
  the render counted once even if the user re-renders after an edit (cache the script and the voice).
- **GHA rendering**: one job per video, four parallel Chromium pages; cache the Kokoro model, fonts and three.js
  (actions/cache). The render worker never needs a secret (the script arrives as JSON).
- **AI budget**: 2 free-tier calls per video (script + fact-check). Hindi needs a better script prompt (natural
  Hinglish in Devanagari) and numbers spelled out in words, which the prompt now asks for.
- **Better voice for Hindi**: Kokoro's Hindi is the weak link. Test Indic Parler-TTS (Apache-2.0) and get a written
  answer on the IndicTTS licence for Piper `rohan`.
- **Word-level caption sync**: forced alignment (faster-whisper word timestamps on our own audio; the runners already
  install it) instead of estimating word times within each sentence.
- **Real music**: owner/licensed tracks in the music folder (the synth bed is the weakest part of the mix).
