# Free AI providers

Every AI call a job makes walks one chain of models (`app/clipper/ai.py`, CONTRACT.md "AI capacity"). Groq comes
first, as before. When its models are at their daily limits the call moves on to the providers below, in this order.
Each one is skipped until its key is set, so adding a key is all it takes; nothing else changes.

Paste each key into `.env.saas` under the exact name given. The integrator copies them to the live settings, and
`scripts/gha_render_setup.py` sends them to the render runners as secrets (`render/gha/render.yml` reads the same
names; a test keeps the two lists equal).

Checked against each provider's own docs on 2026-12-02. Free limits change: the links say where to look.

## Already set: Groq

- Key: https://console.groq.com/keys, "Create API Key".
- Env name: `CLIP_AI_API_KEY` (with `CLIP_AI_API_BASE_URL=https://api.groq.com/openai/v1`).
- Free limit, per model: `openai/gpt-oss-120b`, `openai/gpt-oss-20b` and `qwen/qwen3.8-27b` each get 30 requests a
  minute, 1,000 a day, 8K tokens a minute and 200K tokens a day (https://console.groq.com/docs/rate-limits). The Llama
  models and `meta-models/muse-spark-open` are Enterprise-only now (https://console.groq.com/docs/models), so the chain
  no longer tries them.

## 1. Google Gemini (free tier)

- Sign up: https://aistudio.google.com (a Google account).
- Key: https://aistudio.google.com/apikey, "Create API key".
- Env name: `GEMINI_API_KEY` (one key; a second account's key can follow after a comma as a backup).
- Models used: text `gemini-3.6-flash`, `gemini-3.5-flash-lite` (small tasks); pictures
  `gemini-3.6-flash`, `gemini-3.5-flash-lite` (small tasks). All are "Free of charge" on the free tier
  (https://ai.google.dev/gemini-api/docs/pricing); Gemini 4 Neon, Argon and Carbon are not free and are not used.
- Free limit: per model and per project, shown at https://aistudio.google.com/rate-limit (Google no longer prints
  the numbers in its docs); daily limits reset at midnight Pacific time
  (https://ai.google.dev/gemini-api/docs/rate-limits).
- OpenAI-compatible at `https://generativelanguage.googleapis.com/v1beta/openai`, takes images, answers in JSON
  (https://ai.google.dev/gemini-api/docs/openai).
- Note for the privacy page: on the free tier Google uses prompts "to improve our products" (the pricing page's
  "Used to improve our products: Yes"). Customer transcripts and frames reach Gemini only when Groq's models are spent.

## 2. Cloudflare Workers AI

- Sign up: https://dash.cloudflare.com/sign-up (the free Workers plan is enough).
- Key: https://dash.cloudflare.com/profile/api-tokens, "Create Token", the "Workers AI" template.
- Env names: the token under `CLOUDFLARE_AI_API_KEY`, and the account ID (32 characters, on the dashboard's account
  home, "Account ID") under `CLIP_AI_CLOUDFLARE_ACCOUNT_ID`. Both are needed; without the ID the Cloudflare routes are
  skipped.
- Models used: text `@cf/openai/gpt-oss-120b`, `@cf/google/gemma-4-26b-a4b-it` (small tasks); pictures
  `@cf/google/gemma-4-26b-a4b-it` (vision, zero data retention:
  https://developers.cloudflare.com/workers-ai/models/gemma-4-26b-a4b-it/).
- Free limit: 10,000 Neurons a day for the whole account, reset at 00:00 UTC
  (https://developers.cloudflare.com/workers-ai/platform/pricing/). At the listed rates that is about 38 calls of
  6K tokens in and 1K out on gpt-oss-120b, or about 120 on gemma-4.
- OpenAI-compatible at `https://api.cloudflare.com/client/v4/accounts/<account id>/ai/v1`
  (https://developers.cloudflare.com/workers-ai/configuration/open-ai-compatibility/).

## 3. OpenRouter (free models)

- Sign up: https://openrouter.ai.
- Key: https://openrouter.ai/settings/keys, "Create Key".
- Env name: `OPENROUTER_API_KEY`.
- Models used: text `nvidia/nemotron-3-ultra-550b-a55b:free`; pictures `google/gemma-4-31b-it:free` (from the free
  `:free` models listed at https://openrouter.ai/api/v1/models). Free models come and go; one that disappears answers
  404 and is rested for 6 hours, never a failed job.
- Free limit: 20 requests a minute and 50 a day for the whole account, across every free model; 1,000 a day once the
  account has bought 10 credits (https://openrouter.ai/docs/api-reference/limits). That is why it comes last.
- Privacy: OpenRouter keeps no prompts unless you opt in, but it documents which providers may train on them and lets
  you choose (https://openrouter.ai/docs/guides/privacy/data-collection, settings at
  https://openrouter.ai/settings/privacy). Keep the strictest setting you can; a free model that needs a looser one
  is then skipped.

## 4. OpenCode free models (render runners only)

OpenCode serves its free models only to the OpenCode app itself; a direct API call gets HTTP 403 even with a key
(https://opencode.ai/docs/console/api/inference, "Authentication"). So the render runners install the real OpenCode CLI
(`@opencode/cli`, pinned in `render/gha/render.yml`, cached) and the clipper calls it the same locked-down way it does
on the owner's machine: no tools, an empty directory, no project config. The CLI reads `OPENCODE_API_KEY` from its
environment (https://opencode.ai/docs/cli/providers, "Environment").

- Key: https://opencode.ai/console, account menu, **Account**, "Personal API keys", **Add API key** (shown once).
- Env name: `OPENCODE_API_KEY`. Paste it into `.env.saas`, then rerun `python scripts/gha_render_setup.py`: it sets
  the secret on the render repos, and its selftest run sends one tiny prompt to every (model, key) pair
  (`scripts/opencode_matrix.py`; the "OpenCode smoke matrix" step prints ok or the refusal for each pair, by key index). No key: the CLI is not installed and nothing changes.
- Several accounts: `OPENCODE_API_KEY=key1,key2,key3` (only accounts whose owners agreed). The whole value is one
  secret. Calls are spread evenly over the keys, not used one until it fails (`app/balance.py`, `docs/balancing.md`).
  Each call goes to the least-used key, at most 40 calls an hour and 400 a day per key (`BALANCE_CAPS` changes that).
  A 429 or 403 on one model rests that (key, model) pair alone (pool `opencode:<model>`): the call tries the next
  key on that model, then the next model. A 401 rests the key for every model. Either way the pair or key is out
  for the day after 4 failures in a row. Each call passes its one key in the CLI's environment, with an OpenCode database that holds no
  saved login, because a saved account would outrank the key. Logs name a key only as "key 2 of 3".
- Models (`OPENCODE_MODEL` in `render.yml`, tried in this order): `deepseek-v4.1-flash-free`, `mimo-v2.6-flash-free`,
  `nemotron-3.5-super-vl-free`, `hy4-flash-free`, `nemotron-3.5-lightning-free`, `flint-40b-free`, `iceman-free`,
  `seaglass-alpha-free`, `tidepool-alpha-free`. Pictures: `nemotron-3.5-super-vl-free` (`OPENCODE_VISION_MODEL`).
  `jev-1.13-free` is a decision model, not a chat model, so it is not used.
- Where it sits: after every API route above. A call goes to OpenCode only when the API routes are all at their
  limits or gave nothing, so it adds capacity and never replaces a provider. A model at a limit is skipped for 30
  minutes. One refused (403) on every key, or no longer offered (a free promotion ended), is skipped for a day
  (in practice, the rest of the runner's job), logged once. No published rate limits for the free models.
- Free for a limited time only (https://opencode.ai/docs/console/models, "Free models"): any of them can end.
- Privacy: Tidepool, Seaglass, Iceman and Flint keep prompts to improve the model; the two Nemotron models log them
  under NVIDIA's trial terms, "do not submit personal or confidential data" (same page, "Privacy"). A job's AI calls
  carry only what the other free providers already get, the transcript and frames of the video being clipped;
  the runner holds no account data or emails, so none can reach a prompt.

## Checked and left out

- **Cerebras**: no lasting free tier. New accounts get $5 of credits that expire after 30 days and need a payment
  method (https://inference-docs.cerebras.ai/support/rate-limits, FAQ "Is there a permanently free tier?": "No").
  `CEREBRAS_API_KEY` still reaches the runners for a chain configured by hand.
- **Mistral**: its Free mode includes no API usage; chat completions answer 402 until pay-as-you-go credits are
  bought ("Usage and rate limits", https://docs.mistral.ai/deployment/laplateforme/tier/: "Free mode includes a
  monthly allowance for trying Vibe and Studio, but no API usage").
- **GitHub Models**: retired on 2026-07-30; the inference API no longer exists
  (https://docs.github.com/en/github-models/use-github-models/prototyping-with-ai-models).

## Speech-to-text, and the route that needs no key

Speech-to-text has its own chain per language (`Language.stt` in `app/clipper/languages.py`, CONTRACT.md
"language"): Sarvam (`SARVAM_API_KEY`), Deepgram (`DEEPGRAM_API_KEY`) and Groq's Whisper (`CLIP_STT_API_KEY`), then
**local Whisper** last wherever Whisper is a route. Local Whisper is faster-whisper on the render runner's own CPU
(int8, `requirements-local-stt.txt`, `CLIP_LOCAL_STT_MODEL` set in `render/gha/render.yml`): no key, no quota, so
when every hosted service is out of quota or down, jobs still get transcripts. It is slower, capped at 40 minutes of
transcribing per source, and the job says when it was used. Its word timings are proven for no language (on the run
below its word starts came out ~270 ms early, median), so a job it transcribed gets the hook and summary lines, not
word-by-word captions, until `stt-eval` proves them.

Model, measured by `.github/workflows/local-stt.yml` (run 46876641046, ubuntu-24.04, 4 cores, 15 GB, the render
runners' hardware) on 1,187 s of FLEURS English with `scripts/stt_eval.py`:

| model | time for ~20 min of audio | speed | WER | CER |
|---|---|---|---|---|
| **large-v3-turbo** (used) | 472 s | 2.5x realtime | 0.186 | 0.126 |
| small | 112 s | 10.6x realtime | 0.290 | 0.241 |

large-v3-turbo transcribes a 20-minute video in about 8 minutes, well inside the runner's 150-minute job, and its
40-minute cap covers about 100 minutes of source. The model (~1.6 GB of public weights) is kept between runs with
`actions/cache`. The owner's laptop does not install it and keeps its hosted routes only.

## What to paste into `.env.saas`

```
GEMINI_API_KEY=
CLOUDFLARE_AI_API_KEY=
CLIP_AI_CLOUDFLARE_ACCOUNT_ID=
OPENROUTER_API_KEY=
OPENCODE_API_KEY=
```

Leave `CLIP_AI_API_MODELS` and `CLIP_AI_API_VISION_MODELS` unset: the defaults above are the chain. Setting them
replaces the whole default chain with your own list.
