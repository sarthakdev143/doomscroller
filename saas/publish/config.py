"""Publishing settings. Kept here rather than in saas/config.py (integrator-owned); same env file as saas.config.

Every platform is OFF by default. A platform's flag is one of:
    off   nothing shows anywhere, and its routes answer 404 `publishing_disabled`
    beta  only admins and the addresses in SAAS_PUBLISH_BETA_EMAILS see it (for recording review screencasts
          and testing with the platform's test users while the app is unverified)
    on    every signed-in customer

    SAAS_PUBLISH_YOUTUBE / _INSTAGRAM / _TIKTOK    off | beta | on      (default off)
    SAAS_PUBLISH_PROVIDER                          live | mock          (mock: fake accounts, no network; refused in prod)
    SAAS_PUBLISH_BETA_EMAILS                       comma-separated
    SAAS_PUBLISH_YOUTUBE_CLIENT_ID / _SECRET       a Google OAuth client of its own (never the sign-in client)
    SAAS_PUBLISH_INSTAGRAM_APP_ID / _APP_SECRET    the Meta app's Instagram app id and secret (Instagram Login)
    SAAS_PUBLISH_TIKTOK_CLIENT_KEY / _SECRET       TikTok for Developers app
    SAAS_PUBLISH_TIKTOK_AUDITED                    false until TikTok's Content Posting audit passes (Direct Posts
                                                   are private until then, and the UI says so)
    SAAS_PUBLISH_YOUTUBE_DAILY_UPLOADS             the project's videos.insert allowance (100 by default; more
                                                   after Google's quota audit)
"""
from __future__ import annotations

import os

from pydantic_settings import BaseSettings, SettingsConfigDict

FLAG_VALUES = ("off", "beta", "on")


class PublishSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SAAS_PUBLISH_",
        env_file=os.environ.get("SAAS_ENV_FILE", ".env.saas") or None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    youtube: str = "off"
    instagram: str = "off"
    tiktok: str = "off"
    provider: str = "live"  # live | mock
    beta_emails: str = ""

    # ---- YouTube Data API v3 --------------------------------------------------------------------------------
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    # Since 2026-06-01 videos.insert has its own bucket: 100 calls a day per project, 1 each, shared by every
    # customer (developers.google.com/youtube/data/determine_quota_cost). Other calls use the 10,000-unit pool,
    # which a channels.list per post (1 unit) never comes near, so only uploads are counted.
    youtube_daily_uploads: int = 100
    youtube_category_id: str = "22"  # People & Blogs

    # ---- Instagram API with Instagram Login -----------------------------------------------------------------
    instagram_app_id: str = ""
    instagram_app_secret: str = ""
    instagram_api_version: str = "v27.0"  # released 2026-11-04 (developers.facebook.com/docs/graph-api/changelog)
    instagram_upload: str = "url"  # url (Meta fetches a signed /files/ link) | resumable (undocumented for this login)

    # ---- TikTok Content Posting API -------------------------------------------------------------------------
    tiktok_client_key: str = ""
    tiktok_client_secret: str = ""
    tiktok_audited: bool = False  # the Content Posting API audit passed: direct posts may be public
    # How TikTok gets the file: `file` (FILE_UPLOAD, we send the bytes) or `url` (PULL_FROM_URL from a signed
    # /files/ link; needs the app origin's URL prefix verified in TikTok's portal). TikTok's guidelines prefer
    # PULL_FROM_URL for files that already sit on a server.
    tiktok_source: str = "file"

    # ---- the runner -----------------------------------------------------------------------------------------
    runner_enabled: bool = True  # scripts/saas_serve.py starts it in the web process when any platform is on
    poll_seconds: float = 20.0
    lease_minutes: int = 45  # an upload that holds its claim longer than this is checked with the platform
    # A post that came due while the studio was offline goes out this late, no later; retries and holds (network,
    # quota, rate limits, a reconnect) end at the same deadline (`missed_window` / the last error).
    late_grace_hours: int = 6
    max_content_attempts: int = 3  # attempts that reached the platform and failed for an unclear reason
    processing_timeout_hours: int = 6  # a platform still "processing" after this is reported as failed
    max_schedule_days: int = 28  # never schedule past this (clips are kept SAAS_CLIP_RETENTION_DAYS)
    max_posts_per_user_day: int = 25  # every platform together, posts created per user per day
    http_timeout_s: float = 60.0
    upload_chunk_mb: int = 16


publish_settings = PublishSettings()
