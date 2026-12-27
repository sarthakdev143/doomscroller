"""Webhook settings. Kept here rather than in saas/config.py (integrator-owned); same env file as saas.config.

    SAAS_WEBHOOK_ENABLED                      the delivery thread runs in the web process (default true)
    SAAS_WEBHOOK_POLL_SECONDS                 how often the thread looks for finished jobs and due deliveries (3)
    SAAS_WEBHOOK_TIMEOUT_S                    the whole attempt, connect to last byte read, wall clock (10)
    SAAS_WEBHOOK_CONNECT_TIMEOUT_S            DNS plus TCP connect plus TLS handshake (5)
    SAAS_WEBHOOK_MAX_RESPONSE_BYTES           read at most this much of an answer, then hang up (65536)
    SAAS_WEBHOOK_RETRY_SCHEDULE               seconds to wait after each failed attempt (about 24 hours in all)
    SAAS_WEBHOOK_DISABLE_AFTER_FAILURES       failed attempts in a row that switch an endpoint off (20) ...
    SAAS_WEBHOOK_DISABLE_MIN_HOURS            ... once the failures have gone on this long (6)
    SAAS_WEBHOOK_CREDITS_LOW_THRESHOLD        credits.low fires when the balance drops below this many credits (60)
    SAAS_WEBHOOK_ALLOW_INSECURE_LOCALHOST     http:// to 127.0.0.1 / localhost (tests and local development only;
                                              ignored when SAAS_ENV=prod)
"""
from __future__ import annotations

import os

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LEASE_MARGIN_S = 5  # a claimed send must finish this long before its lease expires


class WebhookSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SAAS_WEBHOOK_",
        env_file=os.environ.get("SAAS_ENV_FILE", ".env.saas") or None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    enabled: bool = True
    poll_seconds: float = 3.0
    workers: int = 4  # deliveries in flight at once (never more than one per endpoint)
    lease_seconds: int = 120  # a claimed delivery whose sender died is retried after this
    timeout_s: float = 10.0
    connect_timeout_s: float = 5.0
    max_response_bytes: int = 65_536
    stored_response_chars: int = 1_024
    stored_request_chars: int = 4_096
    attempt_log_size: int = 10
    # 1 min, 5 min, 30 min, 1 h, 3 h, 6 h, 12 h after each failure: 8 attempts over about 22.6 hours.
    retry_schedule: str = "60,300,1800,3600,10800,21600,43200"
    max_age_hours: int = 72  # a delivery still pending this long after its event (an endpoint left off) fails
    event_max_age_hours: int = 72  # a job that finished longer ago than this gets no event (e.g. a long outage)
    disable_after_failures: int = 20
    disable_min_hours: float = 6.0
    retention_days: int = 30  # events and deliveries are deleted after this
    max_endpoints_per_user: int = 10
    create_per_hour: int = 10
    tests_per_10_minutes: int = 10
    credits_low_threshold: int = 60
    credits_check_seconds: int = 60
    allow_insecure_localhost: bool = False

    @model_validator(mode="after")
    def _lease_must_outlive_timeout(self):
        if self.lease_seconds <= self.timeout_s + LEASE_MARGIN_S:
            raise ValueError(
                f"SAAS_WEBHOOK_LEASE_SECONDS ({self.lease_seconds}) must exceed SAAS_WEBHOOK_TIMEOUT_S "
                f"({self.timeout_s:g}) by at least {LEASE_MARGIN_S}s, or a slow send can be claimed twice.")
        return self

    @property
    def retry_delays(self) -> list[int]:
        out = []
        for part in str(self.retry_schedule or "").split(","):
            part = part.strip()
            if part.isdigit() and int(part) > 0:
                out.append(int(part))
        return out or [60, 300, 1800, 3600, 10800, 21600, 43200]

    @property
    def max_attempts(self) -> int:
        return len(self.retry_delays) + 1


webhook_settings = WebhookSettings()
