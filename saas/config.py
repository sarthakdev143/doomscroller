"""SaaS settings. Separate from app.config on purpose.

app.config.settings belongs to the owner's single-tenant growth loop, and its .env turns real
YouTube uploads on. Nothing in saas/ may read that file: every value here comes from SAAS_* env vars
or the file named by SAAS_ENV_FILE (default .env.saas).

Ownership: the integrator owns this file. Agents may append fields ONLY inside their own marked
section, with Edit (never Write), and must give every field a safe default so tests run with no env.
"""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Any, Literal, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class SaasSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SAAS_",
        env_file=os.environ.get("SAAS_ENV_FILE", ".env.saas") or None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---- core (integrator) -------------------------------------------------------------------
    env: str = "dev"  # dev | prod. prod turns on Secure cookies, HSTS and strict checks.

    @field_validator("env", mode="before")
    @classmethod
    def _env_must_be_dev_or_prod(cls, v: Any) -> Any:
        # A-M8 (2026-12-25 audit): is_prod is exact-match "prod"; a typo like
        # "production" must fail loudly at boot, not silently run without prod protections.
        if isinstance(v, str):
            v = v.strip().lower()
            if v not in ("dev", "prod"):
                raise ValueError(f"SAAS_ENV must be 'dev' or 'prod', got {v!r}")
        return v
    brand_name: str = "doomscroller"  # the owner's name and spelling (lowercase)
    public_url: str = "http://127.0.0.1:8700"
    # The marketing site's origin when it is not this app's: the app runs on its own origin and the site, with its
    # analytics, on another (docs/saas/go-live.md). Set, the site's own pages name it as their canonical URL, the
    # site header and footer link there, and robots.txt / sitemap.xml stop advertising this origin. Empty (local
    # development, tests, the static export): this app is also the marketing site, as before.
    site_url: str = ""
    host: str = "127.0.0.1"
    port: int = 8700
    database_url: str = "sqlite:///saas.db"
    secret_key: str = ""  # required in prod; dev derives an ephemeral one
    data_dir: str = "saas_data"  # uploads, job workdirs and finished clips, per user
    launch_mode: str = "waitlist"  # waitlist | open. In waitlist mode signup needs an invite.
    support_email: str = "support@example.com"
    admin_emails: str = ""  # comma-separated; these accounts get role=admin on verify

    # Proxy trust. Only honour CF-Connecting-IP / X-Forwarded-For when the app sits behind them,
    # or any client can forge its own IP and walk past every per-IP limit.
    trust_proxy: str = "none"  # none | cloudflare | forwarded | edge

    @field_validator("trust_proxy", mode="before")
    @classmethod
    def _trust_proxy_must_be_known(cls, v: Any) -> Any:
        # C10/A-S8 (2026-12-25 audit): an unknown value silently disables ALL proxy trust
        # (client_ip falls back to the socket peer) — fail loudly instead.
        if isinstance(v, str):
            v = v.strip().lower()
            if v not in ("none", "cloudflare", "forwarded", "edge"):
                raise ValueError(f"SAAS_TRUST_PROXY must be none|cloudflare|forwarded|edge, got {v!r}")
        return v

    # ---- auth (core agent) ---------------------------------------------------------------------
    session_days: int = 30
    google_client_id: str = ""
    google_client_secret: str = ""
    smtp_host: str = ""  # empty -> emails are logged to the console (dev)
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_starttls: bool = True
    smtp_ssl: bool = False  # implicit TLS (port 465) instead of STARTTLS
    session_idle_hours: int = 72  # a session unused this long is dead even inside session_days
    admin_session_idle_minutes: int = 60  # admins idle out much sooner
    reauth_minutes: int = 10  # window in which sensitive actions skip the password prompt
    admin_mfa_fresh_hours: int = 12  # A-S1: admin MFA proof must be this fresh, else step up again
    password_min_length: int = 10
    hibp_enabled: bool = True  # breached-password check (k-anonymity range API); fails open
    hibp_timeout_s: float = 2.0
    verify_token_hours: int = 48
    reset_token_minutes: int = 60
    magic_token_minutes: int = 15
    login_max_per_account_15m: int = 10  # failed logins per account before throttling
    login_max_per_ip_15m: int = 30  # login attempts per IP
    signup_max_per_ip_hour: int = 5
    # Google is the only way in: no passwords, magic links, verification or reset mail, and no mail at all.
    # Unset (or "auto") = on when Google is configured and SMTP isn't. Resolved live by saas.auth.policy.
    auth_google_only: Optional[bool] = None

    @field_validator("auth_google_only", mode="before")
    @classmethod
    def _auto_is_unset(cls, v: Any) -> Any:
        return None if isinstance(v, str) and v.strip().lower() in ("", "auto") else v

    # ---- billing (core agent) ------------------------------------------------------------------
    default_currency: str = "USD"
    signup_free_credits: int = 30  # minutes of source video, granted once per verified identity
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""
    stripe_api_base: str = "https://api.stripe.com"
    razorpay_api_base: str = "https://api.razorpay.com"
    # Dodo Payments (merchant of record for every non-INR buyer; docs/saas/dodo.md). The key's mode picks the host.
    dodo_api_key: str = ""
    dodo_webhook_secret: str = ""  # whsec_... from Developer > Webhooks > the endpoint
    dodo_env: Literal["test", "live"] = "test"
    webhook_tolerance_s: int = 300  # Stripe and Dodo signature timestamp tolerance (replay window)
    # Which provider takes which currency. "dev" is only ever honoured when env=dev. Rupees go to Buy Me a Coffee
    # until Razorpay is configured (SAAS_PAYMENT_PROVIDER_INR=razorpay); every other currency (USD) to Dodo, which
    # answers "Payments for your country open soon" until it is configured. stripe stays dormant.
    payment_provider_default: str = "dodo"
    payment_provider_inr: str = "bmc"
    # How Razorpay and Dodo sell plans: "subscription" (renews by itself) or "pass" (a one-off payment for a 30-day
    # period, renewed by hand), for an account that can't sell subscriptions. Read in one place, catalog.plan_billing.
    plan_billing: Literal["subscription", "pass"] = "subscription"
    bmc_page_url: str = ""  # e.g. https://buymeacoffee.com/<handle>; checkout redirects here
    bmc_webhook_secret: str = ""  # the webhook's "Signing Secret" from the BMC dashboard
    bmc_max_event_age_hours: int = 72  # events whose signed `created` is older are ignored (replays)
    bmc_accept_test_events: bool = False  # dashboard test events (live_mode=false); never in prod
    referral_reward_credits: int = 30  # to the referrer, after the referred user's first paid purchase
    referral_max_rewards: int = 50  # per referrer, lifetime
    promo_pending_hours: int = 24  # an unpaid checkout holds its promo redemption this long
    # The Autopilot plan is listed (marketing pages, the app's billing) and sold only once its payment link is mapped;
    # read in one place, saas/billing/catalog.on_sale. Off until the owner turns it on in scripts/deploy_site.ps1.
    autopilot_on_sale: bool = False

    # ---- jobs (core agent) ---------------------------------------------------------------------
    max_upload_mb: int = 2048
    allowed_source_domains: str = (
        "youtube.com,youtu.be,m.youtube.com,vimeo.com,twitch.tv,loom.com,x.com,twitter.com,"
        "tiktok.com,instagram.com,facebook.com,fb.watch,drive.google.com,dropbox.com,rumble.com,kick.com"
    )
    worker_concurrency: int = 1
    clip_retention_days: int = 30
    engine: str = "mock"  # mock | clipper. The real clipper needs ffmpeg, keys and the pipeline seam.
    ffprobe_bin: str = "ffprobe"
    ffmpeg_bin: str = "ffmpeg"  # brand-kit video memes are re-encoded with it
    ytdlp_timeout_s: int = 30  # metadata extraction for an estimate
    ytdlp_proxy: str = ""
    estimate_cache_s: int = 600
    dns_timeout_s: float = 3.0
    upload_ttl_hours: int = 48  # an upload no job used is deleted after this
    job_heartbeat_s: int = 15
    job_stuck_minutes: int = 10  # no heartbeat this long -> requeue (or fail after max attempts)
    job_max_attempts: int = 2
    job_timeout_minutes: int = 120
    worker_poll_s: float = 2.0
    signed_url_ttl_s: int = 3600
    backup_dir: str = ""  # SQLite backups; default: a "backups" folder next to the database file
    backup_keep: int = 14  # newest N backups kept
    backup_every_hours: int = 24  # saas_serve runs one when the newest is older than this
    # A job costs max(ceil(source minutes), N x ceil(finished minutes)): a finished minute costs us ~16x a source
    # minute, so many long clips from a short source pay for what they use (memo section 4.3). 0 disables it.
    finished_minute_multiplier: int = 3
    # There is no cap on Shorts per job: the video's length and its strong moments decide. This is only the guard
    # against abuse, and it scales with length: at most one Short per this many seconds of source (a 10-minute
    # video can give at most 20). Shorts never overlap and run at least 15 s, so a real video rarely gets near it.
    seconds_per_short_guard: int = 30
    # A job stops starting new Shorts this many minutes before job_timeout_minutes, and keeps the ones it made.
    job_clip_margin_minutes: int = 10
    # A job the AI cannot serve (every model at its rate limit) goes back to the queue, its credits still held, and
    # runs again after the provider's retry-after, backing off from 2 minutes up to job_ai_retry_max_minutes between
    # tries. Waiting past job_ai_wait_max_hours since the first time, it fails as ai_busy_timeout and is refunded.
    job_ai_retry_max_minutes: int = 60
    job_ai_wait_max_hours: float = 6.0
    rerender_free_per_clip: int = 5  # editor re-renders included per clip
    rerender_credit_cost: int = 1  # credits per re-render after the free ones
    # "Prompt to video" (docs/saas/motion-product.md). It has no source video, so it pays only the finished term of the
    # charge, at this many credits per finished minute, rounded up (a Short of up to 60 s costs this many). Its script
    # may have this many beats rewritten by the AI, one small call each, before it renders. Off (the default), it is
    # neither offered nor sold anywhere: its routes and MCP tools answer as unknown; existing motion jobs still show.
    motion_enabled: bool = False
    motion_minute_multiplier: int = 10
    motion_rewrites: int = 3
    # A script nobody confirmed (it holds no credits) is closed after this many days.
    motion_review_days: int = 7

    # ---- chunked uploads (uploads team) ---------------------------------------------------------
    # max_upload_mb above caps a single-request upload (POST /api/uploads): behind Cloudflare's free plan that is 95,
    # because the edge refuses request bodies over 100 MB. Bigger files go up in parts (saas/jobs/chunked.py), each
    # one request under that limit, so the real cap is this one (and each plan's features.max_upload_mb under it).
    max_upload_gb: float = 5.0
    upload_part_mb: int = 50  # largest part a client may send; API clients may choose smaller (>= 5 MB)
    upload_quota_gb: float = 10.0  # per user: unfinished uploads (their full size) plus uploaded files not yet used up
    upload_session_ttl_hours: int = 24  # an unfinished upload with no new part this long is deleted
    upload_disk_reserve_gb: float = 5.0  # a new upload is refused if it would leave less than this free on the disk

    @property
    def max_file_mb(self) -> int:
        """The largest file any upload route takes, in MB (a plan's max_upload_mb can only lower it)."""
        return max(1, int(self.max_upload_gb * 1024))

    # ---- tracking & security (tracking agent) --------------------------------------------------
    turnstile_site_key: str = ""
    turnstile_secret_key: str = ""
    geoip_city_db: str = ""  # path to GeoLite2-City.mmdb (optional)
    geoip_asn_db: str = ""  # path to GeoLite2-ASN.mmdb (optional)
    consent_mode: str = "eu_strict"  # eu_strict | always_ask | notice_only
    replay_sample_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    # What eu_strict does when the country is unknown (no GeoIP db, not behind Cloudflare): ask | notice.
    consent_unknown_country: str = "ask"
    tracking_enabled: bool = True  # false: /api/t accepts and drops everything; forms still get fp
    # First-party visitor analytics, off by the owner's decision (GA4/Clarity cover the marketing site): the tracker
    # script t.js and its consent banner, page events, session replays, and the admin's Live, Visitors, Pages,
    # Funnel and Sources screens. Off: pages load /ts/fp.js instead (the device fingerprint for abuse checks, no
    # network, no cookie), /api/t and /api/t/replay accept and drop, those admin screens 404 and leave the nav.
    # The code stays; true (with tracking_enabled) turns it all back on. Analytics run only when both are true.
    first_party_analytics: bool = False
    tracking_allowed_origins: str = ""  # extra beacon origins (comma-separated); public_url's always counts
    event_retention_days: int = 90  # raw tracker events
    replay_retention_days: int = 30
    replay_max_session_mb: int = 20  # compressed replay bytes kept per session
    admin_ip_allowlist: str = ""  # comma-separated IPs/CIDRs; empty = any IP (admin still needs role+TOTP)
    # CSP. Self-hosted assets + Turnstile are always allowed; add hosts here instead of editing code.
    csp_extra_script_src: str = ""
    csp_extra_connect_src: str = ""
    csp_extra_frame_src: str = ""
    csp_extra_img_src: str = ""
    csp_extra_form_action: str = ""
    csp_strict_style: bool = False  # true drops 'unsafe-inline' from style-src (breaks style="" attributes)
    hsts_max_age: int = 63072000  # only sent when env=prod
    # Global per-IP limits (requests per minute) applied by the middleware before any route runs.
    rate_limit_global_per_min: int = 600
    rate_limit_write_per_min: int = 120  # state-changing /api/* and /auth/* only
    max_body_kb: int = 256  # default request-body cap; uploads, replay, beacons and webhooks have their own
    tor_exit_list_url: str = "https://check.torproject.org/torbulkexitlist"
    threat_feed_refresh_hours: int = 6
    background_maintenance: bool = True  # hourly retention cleanup + Tor list refresh (never under pytest)
    disposable_extra_domains: str = ""  # comma-separated, blocked on top of the vendored list
    disposable_allow_domains: str = ""  # comma-separated false positives to let through
    form_min_fill_ms: int = 1200  # identity forms submitted faster than this after render are bots
    form_max_age_hours: int = 24
    risk_block_score: int = 80  # assess_signup blocks at or above this score
    risk_no_credit_score: int = 40  # ...and withholds free credits at or above this one
    signup_ip_hourly_limit: int = 5  # identity creations (waitlist + signup) per IP per hour
    waitlist_referral_bump: int = 5  # places moved up per confirmed, non-fraudulent referral
    waitlist_confirm_hours: int = 72
    waitlist_invite_days: int = 14
    # Admin cost-per-job estimate overrides (JSON); defaults come from docs/saas/costs-and-pricing.md.
    cost_rates_json: str = ""

    # ---- mcp / public api (core agent, phase 2) ------------------------------------------------
    # SAAS_TRUST_PROXY=edge: every request must come through the Cloudflare Pages Function proxy, which
    # sends X-DS-Edge-Auth = this secret and a signed client IP (saas/auth/edge.py). Empty = refuse all.
    edge_secret: str = ""
    mcp_enabled: bool = True
    api_rate_per_minute: int = 60  # per API key, shared by /api/v1 and /mcp
    api_estimate_per_hour: int = 120  # estimates spawn yt-dlp; cap them per key/user

    # ---- web (web agent) -----------------------------------------------------------------------
    # Who runs the service, as the legal pages name them. The owner is an individual, not a company; the name is
    # only ever used mid-sentence ("an agreement between you and <operator_name>"). Empty means
    # "the operator of <brand_name>", i.e. "the operator of doomscroller", and follows a renamed brand.
    operator_name: str = ""
    operator_country: str = "India"
    operator_url: str = ""  # where the operator's name links, wherever the site names them (e.g. their LinkedIn)
    legal_effective_date: str = ""  # e.g. "27 November 2026"; empty -> the day the page is rendered or exported
    # The public API's base once the app is open, e.g. https://app.example.com/api/v1. Empty: the app's own pages
    # use public_url + /api/v1, and the static site shows an obvious placeholder host instead of a URL that 404s.
    api_base_url: str = ""

    @property
    def is_prod(self) -> bool:
        return self.env.lower() == "prod"

    @property
    def admin_email_set(self) -> set[str]:
        return {e.strip().lower() for e in self.admin_emails.split(",") if e.strip()}

    @property
    def allowed_source_domain_list(self) -> list[str]:
        return [d.strip().lower() for d in self.allowed_source_domains.split(",") if d.strip()]


@lru_cache
def get_settings() -> SaasSettings:
    return SaasSettings()


settings = get_settings()
