"""Owner alerts from the SaaS app, by ntfy (free, no account: install the ntfy app and subscribe to the topic).

The growth loop has its own phone alerts (app/growth/notify.py), but they read the owner's `.env`, which this app must
never load, so the app has this small sender of its own. Off while SAAS_ALERT_NTFY_TOPIC is empty; the admin panel
still shows every problem. A topic name works like a password (anyone who knows it can read it), so it is never logged.

    SAAS_ALERT_NTFY_TOPIC    the topic to publish to, e.g. a long random name
    SAAS_ALERT_NTFY_SERVER   default https://ntfy.sh
"""
from __future__ import annotations

import logging
import os
import re
from typing import Optional

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger("saas.alerts")
_CTRL = re.compile(r"[\r\n\x00-\x1f\x7f]+")


class AlertSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SAAS_ALERT_", env_file=os.environ.get("SAAS_ENV_FILE", ".env.saas") or None,
                                      env_file_encoding="utf-8", extra="ignore")

    ntfy_topic: str = ""
    ntfy_server: str = "https://ntfy.sh"
    timeout_s: float = 15.0


alert_settings = AlertSettings()
_transport: Optional[httpx.BaseTransport] = None  # tests put an httpx.MockTransport here


def configured() -> bool:
    return bool(alert_settings.ntfy_topic.strip())


def send(title: str, message: str, *, priority: str = "high", tags: str = "warning") -> bool:
    """Publish one alert. True when ntfy took it. Never raises."""
    topic = alert_settings.ntfy_topic.strip()
    if not topic:
        return False
    url = f"{alert_settings.ntfy_server.rstrip('/')}/{topic}"
    headers = {"Title": _CTRL.sub(" ", title).encode("latin-1", "ignore").decode("latin-1")[:200],
               "Priority": priority, "Tags": tags}
    try:
        with httpx.Client(timeout=alert_settings.timeout_s, transport=_transport) as c:
            r = c.post(url, content=message.encode("utf-8"), headers=headers)
        if r.status_code >= 400:
            log.warning("owner alert not delivered: ntfy answered %s", r.status_code)
            return False
        return True
    except Exception as exc:  # the URL holds the topic: report the type only
        log.warning("owner alert not delivered: %s", type(exc).__name__)
        return False
