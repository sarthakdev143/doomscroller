# Doomscroller

Turns one long video into finished 1080x1920 YouTube Shorts. Paste a link or pick
a file in the dashboard, review the clips it cuts, and publish them to your channel
from the same place. Use your own videos, or videos you have permission to use.

**Nothing posts by itself out of the box.** Scraping and unattended publishing stay
off until you turn them on.

## How it runs

```
┌──────────────────────────────────────────────────────────────┐
│                  FastAPI process (port 8000)                  │
│  ┌────────────────┐  ┌──────────────┐  ┌──────────────────┐  │
│  │  REST endpoints│  │  Scheduler   │  │  Pipeline funcs  │  │
│  │  /clip         │  │  APScheduler │  │  clip/transform  │  │
│  │  /videos/*     │  │  - clips 5m  │  │  /publish        │  │
│  │  /metadata/*   │  │  - ready 1h  │  │  + metadata      │  │
│  │  /scheduler/*  │  │  - publish 3h│  │                  │  │
│  └────────────────┘  │  - cleanup   │  └──────────────────┘  │
│                      │    24h       │                         │
│                      └──────────────┘                         │
└──────────────────────────────────────────────────────────────┘
                              ▲
                              │ HTTP
                              ▼
                 ┌────────────────────────┐
                 │ Streamlit dashboard    │
                 │ http://localhost:8501  │
                 │ Approve/reject, edit   │
                 │ metadata, watch quota  │
                 └────────────────────────┘
```

No Docker. No Redis. No Celery (optional). One command starts everything.

## Clip a long video

Paste a link into the dashboard's ✂️ Clip tab, or run:

```bash
venv/bin/python scripts/clip.py "https://www.youtube.com/watch?v=..."
```

English speech gets AI-picked moments, tightened pauses and word-by-word captions.
Video with no speech is ranked on motion, sound and scene cuts, and the AI judges
frames from the best candidates. Needs `ffmpeg` and, for captions, `DEEPGRAM_API_KEY`.
`PIXABAY_API_KEY` adds stock B-roll.
The AI runs through your local `opencode` login, with its tools switched off.

Paste the same video again for the next clips: the count means new clips, and footage already used is
left alone. A local file is recognised by its contents, so moving or renaming it changes nothing.
Sources under `CLIP_SOURCE_MIN_SEC` (2 minutes) are refused, because this cuts long videos.
Transcripts are paid for once per file and kept for 90 days. Downloads are deleted after
`SOURCE_VIDEO_MAX_AGE_DAYS` (7), so more clips from a link after that mean downloading it again, and if the
new file's bytes differ, Deepgram is paid again.

Links go through `yt-dlp`, which needs `deno`, `node` or `bun` on PATH for full YouTube support.
YouTube can still refuse a link from your machine. The job then says so, and the answer is to pass
the video file instead of the link: the file route needs no download and no sign-in.
A file has no source link or creator, so its clips carry no credit and wait for review, even with
`CLIP_AUTO_QUEUE`. If the video is not your own, add the credit before publishing with `PUT /metadata/{id}`.

## What runs on a timer

| Job              | Interval | Purpose                                                   |
|------------------|----------|-----------------------------------------------------------|
| `clip_queue`     | 5 min    | Cut queued long videos into clips, one at a time          |
| `transform`      | 1 hour   | Move approved videos to Ready                             |
| `publish`        | 3 hours  | Upload the oldest ready video. Does nothing unless `AUTO_PUBLISH=true` |
| `recompute`      | 1 hour   | Refresh scores                                            |
| `analytics_pull` | 6 hours  | Pull YouTube stats for uploaded videos                    |
| `cleanup`        | 24 hours | Delete finished videos' files older than 7 days           |

`scrape`, `discovery` and `auto_approve` also exist, but are not on the timer unless
you opt in to scraping (below). All intervals are configurable in `.env`.

## Quickstart

Install ffmpeg first: `apt install ffmpeg`, `brew install ffmpeg`, or on Windows
`winget install Gyan.FFmpeg`.

```bash
cd doomscroller
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp -n .env.example .env         # -n keeps an existing .env and its API keys
python scripts/init_db.py

# Start everything (API + scheduler + dashboard) in foreground
python scripts/run.py
```

Open http://localhost:8501 and paste a link into the ✂️ Clip tab. Finished clips wait
in Pending. Approve the ones you like, and within the hour they move to Ready (or press
Transform on the card), where you can download them or press Publish once YouTube is
connected.

For background daemon mode (logs to `logs/`):
```bash
python scripts/run.py --daemon
python scripts/run.py --status
python scripts/run.py --stop
```

## Connect YouTube

1. **Get OAuth credentials**:
   - Google Cloud Console → New Project
   - Enable **YouTube Data API v3**
   - OAuth consent screen → External → add your Google account as test user
   - Credentials → Create OAuth client ID → Desktop app
   - Download the JSON and save it as `secrets/client_secret.json`, creating the folder if needed
2. **Authorize your channel**:
   ```bash
   python scripts/youtube_oauth.py
   ```
   This opens a browser and writes `secrets/youtube_token.json`. No restart is needed:
   the token is read for each upload, and the dashboard's header then reads "YouTube connected".

Until both are in place, or if the token stops working, Publish fails with an error saying
what is missing, and the video stays in Ready. Nothing is lost, and running the script
again fixes it.

If the app stops during an upload, the video moves to Failed at the next start. The upload
may have finished, so check your channel before pressing Retry. Cutting the same video again
leaves that clip alone until you do.

Connecting YouTube does not start any posting. Videos upload when you press Publish,
and they upload as `private` unless you set `YOUTUBE_DEFAULT_PRIVACY=public`.

To let the app upload on its own, set `AUTO_PUBLISH=true`. Every 3 hours it takes the
oldest ready video, whatever its source, up to `UPLOADS_PER_DAY`. `CLIP_AUTO_QUEUE=true`
also skips your review of finished clips.

Settings are read once at startup, so after editing `.env` run `python scripts/run.py --stop`
and start it again.

## Optional: scraping (off by default)

`ENABLE_SCRAPE=true` puts the older Snapchat Spotlight pipeline on the timer: `scrape`
every 6h, plus `auto_approve` (acts only with `AUTO_APPROVE=true`) and `discovery` (only
with `AUTO_DISCOVERY=true`). Set `TARGET_HANDLES` and `TARGET_HASHTAGS` to choose what it
collects.

This collects other people's videos. Reposting them is what YouTube's reused-content
policy targets, so only turn it on for sources you have the rights to. With
`AUTO_APPROVE=true` and `AUTO_PUBLISH=true` as well, it posts to your channel with no
human involved.

With it off, the dashboard's Scrape button and `POST /scheduler/run/scrape` still work
when you ask for a single run.

## Mock mode (no credentials)

To look around the dashboard with fake content and no accounts, set `USE_MOCK=true` in
`.env`, then run `python scripts/seed.py 20` and start the app. A fake publisher stands
in for YouTube and returns made-up ids, so nothing reaches your channel. It takes only
the fake videos, so a real one cannot be marked as published by mistake.

The fake videos, and any clips cut from them, cannot follow you out of mock mode. With
`USE_MOCK=false` they are never rendered or uploaded, and the next start marks them
rejected.

## Project layout

```
doomscroller/
├── app/
│   ├── main.py             # FastAPI app + lifespan-started scheduler
│   ├── config.py           # Pydantic settings
│   ├── db.py               # engine, session, init_db
│   ├── models.py           # Video, TransformJob, QuotaUsage, Creator, MetadataDraft
│   ├── schemas.py
│   ├── analytics.py        # engagement + velocity scoring
│   ├── quota.py            # daily upload quota tracker
│   ├── metadata.py         # LLM metadata generation (z-ai CLI + fallback)
│   ├── discovery.py        # creator auto-discovery from engagement graphs
│   ├── scheduler.py        # APScheduler jobs
│   ├── scrapers/           # Snapchat (Playwright + CDN) + yt-dlp + mock scrapers
│   ├── transformers/       # FFmpeg vertical Shorts transformer
│   ├── clipper/            # Long video or link → finished Shorts
│   └── publishers/         # YouTube OAuth2 + mock publishers
├── tasks/
│   └── pipeline.py         # scrape/transform/publish/metadata functions
├── dashboard/
│   └── app.py              # Streamlit UI
├── scripts/
│   ├── init_db.py
│   ├── seed.py
│   └── run.py              # one-command launcher (foreground or daemon)
├── tests/                  # pytest
├── content/                # downloaded source videos (gitignore this)
├── secrets/                # OAuth token cache (gitignore this)
├── logs/                   # daemon logs (gitignore this)
├── requirements.txt
├── .env.example
└── README.md
```

## API reference

### Videos
| Method | Path                              | Purpose                          |
|--------|-----------------------------------|----------------------------------|
| GET    | `/videos/pending`                 | Top uncurated videos             |
| GET    | `/videos`                         | All videos (filter by `?status=`)| 
| GET    | `/videos/{id}`                    | Single video                     |
| POST   | `/videos/{id}/approve`            | Approve / reject (body: `{approved: bool, note?: str}`) |
| POST   | `/videos/{id}/transform`          | Queue transformation             |
| POST   | `/videos/{id}/publish`            | Queue YouTube publish            |
| POST   | `/clip`                           | Queue a link or file for clipping |
| GET    | `/clip/jobs`                      | Clip job status and results |
| POST   | `/videos/{id}/chop`               | Clip a video already on disk |

### Metadata
| Method | Path                              | Purpose                          |
|--------|-----------------------------------|----------------------------------|
| GET    | `/metadata/{video_id}`            | Get current metadata draft       |
| POST   | `/metadata/{video_id}/generate`   | Generate/refresh LLM metadata    |
| PUT    | `/metadata/{video_id}`            | Edit metadata (title/desc/tags)  |

### Scheduler control
| Method | Path                              | Purpose                          |
|--------|-----------------------------------|----------------------------------|
| GET    | `/scheduler/jobs`                 | List scheduled jobs + next runs  |
| POST   | `/scheduler/run/{job_id}`         | Trigger a job immediately        |

### Other
| Method | Path                              | Purpose                          |
|--------|-----------------------------------|----------------------------------|
| GET    | `/health`                         | Liveness + pending count         |
| GET    | `/stats`                          | Counts by status + config        |
| GET    | `/quota`                          | Today's quota snapshot           |
| GET    | `/creators`                       | List discovered + seed creators  |
| POST   | `/scrape`                         | Trigger a scrape cycle           |
| POST   | `/scores/recompute`               | Refresh engagement/velocity      |

## Scoring

- `engagement_score = (likes + 2*comments + 3*shares) / max(views, 1)`, log-compressed to `[0, 1]`
- `velocity_score = engagement_score * 0.5^(hours_old / 48)` — recent viral content surfaces first
- Dashboard's Pending tab is sorted by velocity → engagement

## Quota & cadence

- `QuotaUsage` table records uploads per UTC day. `MAX_UPLOADS_PER_DAY` is the
  hard cap (default 50, YouTube's daily quota).
- `UPLOADS_PER_DAY` is your self-imposed cap (default 8).
- With `AUTO_PUBLISH=true`, the scheduler's `publish` job runs every `UPLOAD_INTERVAL_HOURS` (default 3h) and:
  1. Checks both quotas
  2. Picks the oldest transformed video
  3. Generates metadata if missing
  4. Publishes via YouTube API (or the fake publisher under `USE_MOCK=true`)
  5. Boosts the source creator's score for future discovery

## What it costs

The app is free to run, and most of what it uses is too:
- **FFmpeg, SQLite, APScheduler**: open source and local, with no server to pay for
- **YouTube Data API**: free quota (10,000 units/day, each upload costs ~1600). You
  provide the OAuth client, which is also free
- **Pixabay or Pexels**: free keys, optional, for stock B-roll

Two things can cost money:
- **Deepgram**: paid per minute of audio. `DEEPGRAM_API_KEY` is what gives speech clips
  and captions. Without it, every video is cut on motion and sound instead
- **`opencode`**: the AI runs through your own login, on that login's plan. Without it,
  moments and titles fall back to rules

The optional scraper needs no keys. It uses plain HTTP and yt-dlp, with Playwright only
as a fallback.

## Disclaimer

Respect platform Terms of Service. Only scrape and republish content you have
rights to, or that is licensed for reuse. This codebase provides plumbing
only — you are responsible for how it is used.
