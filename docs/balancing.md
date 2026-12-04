# Load balancing shared resources

Owner rule: every shared resource (API keys, accounts, runners) is load-balanced, not used until it fails.
`app/balance.py` does that for any named pool. It is stdlib only and stores no member in the clear.

```python
from app import balance

member = balance.pick("opencode", keys)      # None: every member is capped or backing off
balance.wait("opencode", keys)               # seconds until one is usable (0: one is now)
balance.record("opencode", member, units=1)  # a success, costing units (calls, or tokens)
balance.penalize("opencode", member, 429)    # a refusal: returns the seconds this member now rests
balance.penalize("ai:m", key, 429, seconds=578)  # the provider named its wait: rest exactly that long
balance.order("deepgram", keys)              # every member: pick's order, then the resting ones, soonest free first
balance.usage("opencode", member)            # (units this hour, units today), for logs that name it by index
```

For an HTTP call on a key setting, use `app.apikeys.send(pool, raw_setting, request)`: it calls `request(key)` on
the keys in `order`, records a 2xx, and on a 401/403/429 rests that key and passes the call to the next. A lone key
is still tried while it rests, so one key behaves as a plain setting.

- **Selection.** Fewest units in the last hour, then least recently used, then a per-job rotation. A GitHub job is a
  fresh machine, so the rotation starts at an offset from a hash of `GITHUB_RUN_ID`, and jobs start on different members.
- **Soft caps.** Per member, hourly and daily, in the pool's units: `BALANCE_CAPS` as JSON
  (`{"opencode": {"hour": 40, "day": 400}}`), else `balance.DEFAULT_CAPS`. A pool with no caps has none. A member at
  its cap is skipped until enough of its use ages out.
- **Backoff.** `penalize` rests only that member: 60 s, then 2, 4, 8 ... minutes, at most an hour. After 4 failures in
  a row, or on a 401 (a wrong key), it rests a day. A `record` ends the backoff.
- **State.** Each process keeps its own. `BALANCE_STATE_FILE` (JSON) shares it across processes: the SaaS engine sets
  it to `<data dir>/_shared_cache/balance.json`, and a GitHub job keeps it in memory. Members are stored as a SHA-256
  prefix. Log a member by its index (`app.apikeys.label`), never by value.

## Pools

Every key setting below takes several keys, comma-separated, in the env name it always had. No other code balances.

| Pool | Members (config) | Units | Where | On failure |
|---|---|---|---|---|
| `opencode` | `OPENCODE_API_KEY` accounts | calls | `app/clipper/ai.py` | refusal rests the key |
| `opencode:<model>` | the same accounts, per model | calls | `app/clipper/ai.py` | a 429/403 rests that key on that model only; a 401 rests the key for every model |
| `ai-text`, `ai-vision` | the AI routes of the chain (`CLIP_AI_API_MODELS`, the free providers) | the route's place in the size-sorted chain (1, 2, 3 ...) | `ai._ask_api_with` | a busy route is skipped |
| `ai:<model>` | that route's keys (`CLIP_AI_API_KEY`, `GEMINI_API_KEY`, `CLOUDFLARE_AI_API_KEY`, `OPENROUTER_API_KEY`, or the entry's `key_env`) | calls | `ai._ask_route` | a 429 rests the key for the provider's wait; 5xx/no connection rests every key 60 s; the route is busy (`AIBusy`) only while all rest |
| `ai-refused:<KEY_ENV>` | keys an AI endpoint refused (401/403) | none | `ai._ask_route` | tried last, never "busy" |
| `deepgram`, `whisper`, `sarvam` | `DEEPGRAM_API_KEY`, `CLIP_STT_API_KEY`, `SARVAM_API_KEY` (STT and Sarvam TTS) | calls | `transcribe`, `whisper_stt`, `sarvam`, `longform/voiceover` | 401/403/429 rests the key, the call goes to the next |
| `pexels`, `pixabay` | `PEXELS_API_KEY`, `PIXABAY_API_KEY` | searches | `app/clipper/broll.py` | Pixabay: 400/401/403/429; Pexels: 401/403 only (it bans working around its rate limit) |
| `giphy`, `tenor`, `freesound` | `GIPHY_API_KEY`, `TENOR_API_KEY`, `FREESOUND_API_KEY` | searches | `memes.py`, `trending_sfx.py` | 401/403/429 |
| `elevenlabs`, `cartesia` | `ELEVENLABS_API_KEY`, `CARTESIA_API_KEY` | calls | `app/longform/voiceover.py` | 401/403/429 |
| `openai-image`, `gemini-image` | `OPENAI_API_KEY`, `GEMINI_API_KEY` | images | `app/longform/thumbnails.py` | 401/403/429 |
| `render-runners` | `SAAS_GHA_TARGETS` repos | dispatches | `saas/render/dispatcher.py` | see below |
| `mail` | `SAAS_SMTP_USER` logins (with `SAAS_SMTP_PASSWORD` in the same order, or one for all) | messages | `saas/auth/mailer.py` | a refused login rests, the next sends |

- **AI routes.** Across providers a call takes the free route that has carried the fewest weighted units this hour:
  the chain's quality order is a weight (the first route costs 1 per answer, the second 2 ...), so the first carries
  most calls without draining first. Balancing never lowers quality: a full-size call is balanced over the large
  models only (routes without `"size": "small"`) and reaches a small one only when every large route rests; a
  `size=SMALL` call is balanced over the small models, then the large ones. Limits stay per model and key: one key at its daily limit leaves the model's other keys,
  and the other routes, in use.
- **STT order.** Balancing is only within one engine's keys. Each language keeps its route order in
  `app/clipper/languages.py` (`stt`, best first): Hindi goes to Sarvam even when every Sarvam key rests.
- **Render runners.** The least busy repos first (per-account, then per-repo live runs, as before); among those, the
  one with the fewest dispatches this hour. Soft per-repo caps (`BALANCE_CAPS` `{"render-runners": {"hour": n,
  "day": n}}`, for Actions minutes) hold jobs in the queue (`wait`), never send them to this machine. A failing repo
  rests through its `RenderTarget` row (backoff, then disabled), as before.
- **Caps.** None of these pools has a default cap; set them per pool in `BALANCE_CAPS` (e.g. `{"ai:gemini-3.6-flash":
  {"day": 250}, "pixabay": {"hour": 90}}`). Do not cap `ai-text`/`ai-vision`: their units are weights.
- **Runners.** `scripts/gha_render_setup.py` passes each key setting to the runners unchanged, several keys included.
