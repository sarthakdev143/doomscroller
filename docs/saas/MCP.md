# Connecting an AI assistant (MCP)

The clipper is available as a remote **MCP server** at `https://<your-domain>/mcp` (local runs:
`http://127.0.0.1:8700/mcp`). It speaks the MCP *streamable HTTP* transport (stateless, JSON
responses) and authenticates with the same API keys as the REST API.

1. Get a key: **Settings → Developers → Create key** (any paid plan). Copy the `dsk_live_...` value; it is
   shown once. Pick scopes: `jobs:read`, `jobs:write`, `clips:read`, `clips:write`, `billing:read`
   (all by default). A read-only assistant only needs `jobs:read` + `clips:read`.
2. Add the server to your client with the header `Authorization: Bearer dsk_live_...` (snippets below).
3. Ask: *"Check how many credits it costs to clip https://youtu.be/XXXX, then make 3 Shorts and give me
   the download links when they're done."*

## Tools

| tool | what it does | scope |
|---|---|---|
| `get_balance` | credits left (1 credit = 1 minute of source video) and plan | `billing:read` |
| `estimate_video(url, clips=3, max_clip_seconds=60)` | title, duration, cost range (`credits` to `credits_max`), how many Shorts the balance `covers`, or `ok:false` + reason; free | `jobs:read` |
| `create_clips(url, clips=3, language, layout, captions, caption_style, broll, memes, sfx, music, max_clip_seconds, prompt?, aspect=["9:16"], caption_languages=[], idempotency_key?)` | starts a job; `clips` is a number or `"auto"` (as many as the video holds, no cap). Reserves what it needs to start, then each further Short's cost before making it. `prompt` ("the part about pricing", "every time they mention Tesla") returns only matching moments, maybe fewer than `clips`; nothing matching fails the job with `no_match` and returns the credits. `aspect` renders each clip in each frame listed (9:16, 1:1, 4:5, 16:9). `caption_languages` (up to 3 codes, as for `language`) adds each Short with its captions translated line by line (timed to the speech) and its hook, title, description and hashtags translated, in every frame; free, like frames; a language the AI cannot translate for a clip is left out with a job note. `idempotency_key` makes retries return the original job | `jobs:write` |
| `get_job(job_id)` | status, progress, credits charged, clips with signed download URLs, each with `score` (0-100, null on clips made before it), `score_reason` and `formats` (`[{aspect, language, clip_id, download_url}]`, translated versions included) | `jobs:read` |
| `list_jobs(status?, limit?)` | recent jobs | `jobs:read` |
| `list_clips(job_id?, limit?)` | finished clips with titles, descriptions, hashtags, links | `clips:read` |
| `get_clip_links(clip_id)` | fresh signed video / download / thumbnail URLs (~1 hour) | `clips:read` |
| `get_publish_package(clip_id, timezone?)` | per-platform copy (YouTube Shorts, Reels, TikTok) + suggested posting times + zip link | `clips:read` |
| `cancel_job(job_id)` | cancels a queued/running job; reserved credits return in full | `jobs:write` |
| `get_autopilot()` | Autopilot: the plan's allowance, whether posting is on, each watched channel's settings and the channel brain's pace in plain words | `jobs:read` |
| `set_autopilot(channel_id? \| channel?, enabled?, daily_posts?, post_times?, options?, made_for_kids?, resume?)` | adds a YouTube channel to Autopilot or changes one; the plan's limits are enforced | `jobs:write` + `publish:write` |
| `list_autopilot_queue(channel_id?, limit?)` | Autopilot's Shorts, upcoming first, with their times, status and views | `jobs:read` |
| `estimate_highlights(urls, minutes=5)` | the exact price of one long highlights video (docs/saas/highlights.md) from 1-10 links: the minutes of video sent, rounded up (`credits == credits_max`); `ok=false` with `source_too_short` when the videos run under 3 x `minutes`, `duplicate_source` for the same video twice | `jobs:read` |
| `create_highlights(urls, minutes=5, language, sfx, idempotency_key?)` | starts a highlights job: one 16:9 video with chapters (`minutes` 3, 5 or 10). One link plays in order (a match, a podcast); several make a best-of. Holds exactly the estimate; `no_highlights` (too few strong moments) fails it and returns the credits. `idempotency_key` makes retries return the original job. `get_job` lists its one clip with `chapters` | `jobs:write` |

Posting tools, listed only while a platform's posting flag is on (docs/saas/CONTRACT.md, "Publishing"). Accounts
are connected in the app, never through MCP, and the key needs the opt-in `publish:*` scopes:

| tool | what it does | scope |
|---|---|---|
| `list_social_accounts` | the YouTube / Instagram / TikTok accounts connected in the app | `publish:read` |
| `post_clip(clip_id, account_id, at?, title?, caption?, youtube_privacy?, made_for_kids?, confirm_community_guidelines?, paid_promotion?, share_to_feed?)` | posts now or at a time; TikTok goes to the creator's TikTok inbox | `publish:write` |
| `get_post(post_id)` / `list_posts(clip_id?, limit?)` | status, link once live, error | `publish:read` |
| `cancel_post(post_id)` | cancels a post that hasn't started | `publish:write` |

A typical job (a ~20-minute video, 3 clips) takes about 20-30 minutes, longer with more clips or a queue ahead
of it (measured medians: ~25 min English, ~19 min Hindi; docs/saas/costs-and-pricing.md). Assistants should poll
`get_job` every 30-60 seconds. Unless posting is switched on and the user connected an account, we don't post to
social platforms: download the MP4 (or the package zip) and post it yourself. A post is public and can't be called
back, so assistants must confirm the clip, account and time with the user before `post_clip`.

Programs that would rather not poll register a **webhook** instead: Settings → Developers → Webhooks, or
`POST /api/v1/webhooks` with a key that has the opt-in `webhooks:write` scope. Every finished, failed or canceled job
is then POSTed to that https URL, signed (`Webhook-Signature: t=...,v1=...`, HMAC-SHA256), with the clips' download
links. There is no MCP tool for webhooks: an assistant lives in a conversation, not at a URL, so it keeps polling
`get_job`. Payloads, signature checks in Python and Node, and retries: `/docs/api/` and docs/saas/CONTRACT.md
("Webhooks").

Errors come back as tool errors with a JSON body, e.g.
`{"error":"insufficient_credits","message":"This video needs 12 credits; you have 5."}`. Every call is
rate-limited per key (`SAAS_API_RATE_PER_MINUTE`, shared with `/api/v1`); a revoked key, a suspended
account or a plan without MCP access fails the very next request.

## Claude Code

```bash
claude mcp add --transport http clipper https://<your-domain>/mcp \
  --header "Authorization: Bearer dsk_live_YOUR_KEY"
```

Check it with `claude mcp list`, or `/mcp` inside a session.

## Claude Desktop

Settings → Connectors → **Add custom connector** → URL `https://<your-domain>/mcp`. If your Claude
Desktop build can't send a custom header to a custom connector, use the `mcp-remote` bridge in
`claude_desktop_config.json` (needs Node.js):

```json
{
  "mcpServers": {
    "clipper": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://<your-domain>/mcp",
               "--header", "Authorization:Bearer ${CLIPPER_API_KEY}"],
      "env": { "CLIPPER_API_KEY": "dsk_live_YOUR_KEY" }
    }
  }
}
```

(The header is written `Authorization:Bearer ...` without a space after the colon because some
platforms split arguments on spaces; `mcp-remote` accepts it.)

## Cursor

`~/.cursor/mcp.json` (all projects) or `.cursor/mcp.json` (one project):

```json
{
  "mcpServers": {
    "clipper": {
      "url": "https://<your-domain>/mcp",
      "headers": { "Authorization": "Bearer dsk_live_YOUR_KEY" }
    }
  }
}
```

## VS Code (GitHub Copilot agent mode)

`.vscode/mcp.json`:

```json
{
  "inputs": [{ "type": "promptString", "id": "clipper-key", "description": "Clipper API key", "password": true }],
  "servers": {
    "clipper": {
      "type": "http",
      "url": "https://<your-domain>/mcp",
      "headers": { "Authorization": "Bearer ${input:clipper-key}" }
    }
  }
}
```

## ChatGPT

ChatGPT's custom connectors (Settings → Connectors → Advanced → Developer mode → **Create**) take a
remote MCP URL. Use `https://<your-domain>/mcp`. ChatGPT connectors authenticate with OAuth or no
auth, not a static Bearer header, so until we ship OAuth for MCP, connect ChatGPT through a bridge that
adds the header (for example a small proxy you run that forwards to `/mcp` with
`Authorization: Bearer dsk_live_...`), or use the REST API from a GPT Action with API-key auth
(`Authorization: Bearer`, base URL `https://<your-domain>/api/v1`).

## Testing by hand

```bash
curl -s https://<your-domain>/mcp \
  -H "Authorization: Bearer dsk_live_YOUR_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "mcp-protocol-version: 2025-06-18" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"get_balance","arguments":{}}}'
```

or point the MCP Inspector at it: `npx @modelcontextprotocol/inspector` → Transport "Streamable HTTP",
URL `.../mcp`, header `Authorization: Bearer dsk_live_...`.
