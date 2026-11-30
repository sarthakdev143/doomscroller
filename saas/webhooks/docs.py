"""What the developer docs say about webhooks, from the code: the routes (tests hold them to saas/webhooks/routes.py),
the event types, the signature scheme, the retry schedule and the verification snippets (the tests run both against
a real signed delivery). saas/web/content.py's `docs_context` hands this to /docs/api/.
"""
from __future__ import annotations

import json

from . import service
from .config import webhook_settings

# Relative to /api/v1, like content.API_ENDPOINTS.
ENDPOINTS = [
    ("GET", "/webhooks", "Your endpoints, the event types and the delivery rules", "webhooks:read"),
    ("POST", "/webhooks", "Add an endpoint (url, events, description); answers its signing secret, once",
     "webhooks:write"),
    ("GET", "/webhooks/{id}", "One endpoint: its events, whether it is on, and how its last deliveries went",
     "webhooks:read"),
    ("PATCH", "/webhooks/{id}", "Change the url, events or description, or turn it on or off (enabled)",
     "webhooks:write"),
    ("DELETE", "/webhooks/{id}", "Delete an endpoint and its delivery log", "webhooks:write"),
    ("POST", "/webhooks/{id}/rotate", "A new signing secret, once; the old one keeps signing for up to 24 hours",
     "webhooks:write"),
    ("POST", "/webhooks/{id}/test", "Send a test event now (type) and answer how it went", "webhooks:write"),
    ("GET", "/webhooks/{id}/deliveries", "The delivery log: status, attempts, the answer, newest first",
     "webhooks:read"),
    ("POST", "/webhooks/{id}/deliveries/{delivery_id}/resend", "Send one delivery again, now", "webhooks:write"),
]
SCOPES = [
    ("webhooks:read", "Read webhook endpoints and their delivery logs"),
    ("webhooks:write", "Add, change, test and delete webhook endpoints. Opt-in: an endpoint receives every job's "
                       "download links"),
]

VERIFY_PYTHON = '''import hashlib, hmac, time

def verify(body: bytes, header: str, secret: str, tolerance: int = 300) -> bool:
    """body: the raw request body, before any JSON parsing. header: Webhook-Signature."""
    pairs = [part.split("=", 1) for part in header.split(",") if "=" in part]
    stamps = [v for k, v in pairs if k == "t"]
    signatures = [v for k, v in pairs if k == "v1"]
    if not stamps or not stamps[0].isdigit() or not signatures:
        return False
    if abs(time.time() - int(stamps[0])) > tolerance:
        return False  # too old (or from the future): a replay
    signed = stamps[0].encode() + b"." + body
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, s) for s in signatures)'''

VERIFY_JS = '''import crypto from "node:crypto";

// body: the raw request body as a Buffer, e.g. express.raw({ type: "application/json" }).
export function verify(body, header, secret, tolerance = 300) {
  const pairs = header.split(",").map((part) => part.split("="));
  const t = pairs.find(([k]) => k === "t")?.[1];
  const signatures = pairs.filter(([k]) => k === "v1").map(([, v]) => v);
  if (!t || !/^\\d+$/.test(t) || !signatures.length) return false;
  if (Math.abs(Date.now() / 1000 - Number(t)) > tolerance) return false; // a replay
  const expected = crypto.createHmac("sha256", secret).update(`${t}.`).update(body).digest();
  return signatures.some((s) => {
    const got = Buffer.from(s, "hex");
    return got.length === expected.length && crypto.timingSafeEqual(got, expected);
  });
}'''


def _duration(seconds: int) -> str:
    if seconds % 3600 == 0:
        return f"{seconds // 3600} h"
    if seconds % 60 == 0:
        return f"{seconds // 60} min"
    return f"{seconds} s"


def example_payload() -> str:
    """A job.completed event as a receiver sees it (one clip, made-up ids, the app's host left as a placeholder)."""
    link = "https://<app-host>/files/clips/clp_8d1e/{kind}?exp=1764507600&sig=..."
    links = {f"{k}_url": link.format(kind=k) for k in ("video", "download", "thumbnail")}
    job = service.sample_data("job.completed")["job"]
    clip = {**job["clips"][0], "id": "clp_8d1e", "job_id": "job_5a0c", "created_at": "2026-11-30T12:00:00+00:00",
            **links, "links_expire_at": 1764507600, "formats": [{"aspect": "9:16", "clip_id": "clp_8d1e", **links}]}
    job.update(id="job_5a0c", created_at="2026-11-30T11:35:00+00:00", started_at="2026-11-30T11:36:00+00:00",
               finished_at="2026-11-30T12:00:00+00:00", clips=[clip])
    body = {"id": "evt_3f9c2a7b1d8e4f60a1b2c3d4e5f60718", "object": "event", "type": "job.completed",
            "api_version": service.API_VERSION, "created": 1764504000, "created_at": "2026-11-30T12:00:00+00:00",
            "test": False, "data": {"job": job}}
    return json.dumps(body, indent=2, ensure_ascii=False)


def context() -> dict:
    delays = webhook_settings.retry_delays
    return {"endpoints": ENDPOINTS, "scopes": SCOPES, "events": list(service.EVENT_TYPES.items()),
            "default_events": list(service.DEFAULT_EVENTS), "header": service.SIGNATURE_HEADER,
            "tolerance_minutes": service.TOLERANCE_S // 60, "attempts": webhook_settings.max_attempts,
            "retry": ", ".join(_duration(d) for d in delays), "retry_hours": round(sum(delays) / 3600, 1),
            "timeout_s": f"{webhook_settings.timeout_s:g}", "disable_after": webhook_settings.disable_after_failures,
            "disable_hours": f"{webhook_settings.disable_min_hours:g}", "wait_days": webhook_settings.max_age_hours // 24,
            "credits_low": webhook_settings.credits_low_threshold, "max_endpoints": webhook_settings.max_endpoints_per_user,
            "verify_python": VERIFY_PYTHON, "verify_js": VERIFY_JS, "example": example_payload()}
