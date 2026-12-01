"""Pull the website's waitlist (edge/, Cloudflare D1) into the app's own waitlist, automatically.

Why: the owner runs the waitlist from this app's admin panel (/admin/waitlist: Google sign-in + authenticator),
never from the website, which has no dashboard any more (edge WAITLIST_ADMIN_ENABLED, off). The website serves
`GET /api/waitlist/sync?after=<seq>&limit=<n>` behind a bearer token (edge/functions/_lib/sync.js); this module
pages through it and upserts every row with the same code as `saas_manage.py import-waitlist`
(saas.auth.waitlist_bridge.import_rows), in its sync mode:
* someone new is added, flagged ones too (marked flagged, so held from invite batches until the owner unflags
  them; the admin panel is now the only place they can be seen), and removed ones as removed;
* someone already here (same normalised email) only gets the website's facts refreshed: referral count and place
  in line, role, channel, country, source, risk. Their status, flag and invite are never touched: what the admin
  panel decided stays decided. Another spelling of an address already here (gmail dots, +tags) is not added twice.

After a good pull, each run also pushes the admin panel's decisions (invites, sign-ups, removals) back to the site's
POST /api/waitlist/status (saas/waitlist/site_status.py), so a person checking their place on the site sees that they
are in. A failed push is recorded apart (`push_error`) and retried next run.

Cursor: the website's `seq` (join order, never reused), kept in waitlist_sync_state. Each run asks for rows after
it. Every SAAS_WAITLIST_SYNC_FULL_MINUTES (and on the first run) it re-reads from 0 instead, because a counted
referral changes the *referrer's* row, which an after-cursor never sees again.

When: every SAAS_WAITLIST_SYNC_INTERVAL_SECONDS (default 300) in the web process (scripts/saas_serve.py starts
`run_forever`), and when the admin waitlist page is opened, at most once a minute (`sync_on_view`). One run at a
time. After a 401/403/429 or 503 from the website it waits 15 minutes before asking again, so a wrong token never
locks the laptop's own address out (the site locks a host out after 10 wrong tokens in 15 minutes).

Settings (SAAS_ env vars or the SaaS env file, like saas.config; scripts/waitlist_sync_setup.ps1 writes both):
    SAAS_WAITLIST_SYNC_URL     https://doomscroller-studio.pages.dev/api/waitlist/sync (a bare origin works too)
    SAAS_WAITLIST_SYNC_TOKEN   the site's WAITLIST_SYNC_TOKEN secret (32+ characters)
Off while either is missing. Logs and the admin page show counts and error kinds only: never an email, the token,
or an exception's message (a database error message can carry an email).

By hand: `python -m saas.waitlist.edge_sync [--full]` prints a JSON summary.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import timedelta
from typing import Any, Optional
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..common import utcnow
from ..config import settings

log = logging.getLogger("saas.waitlist.edge_sync")

STATE_ID = "edge"
SYNC_PATH = "/api/waitlist/sync"
MAX_PAGES = 400  # per run: 400 x 500 rows is far past any waitlist this site will hold
BACKOFF_S = 900.0  # after the site refuses the token or is not set up: its lockout window
COUNT_KEYS = ("rows", "created", "updated", "unchanged", "duplicate", "skipped_flagged", "skipped_invalid")
# Only these columns are passed on (the ones import_rows reads), whatever else a reply carries.
ROW_KEYS = ("seq", "id", "email", "role", "channel_url", "status", "created_at", "referral_code", "referrals_counted",
            "referred_by_seq", "referral_status", "referral_reason", "country", "referrer_host", "landing_path",
            "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "flagged", "risk")


class SyncSettings(BaseSettings):
    """Kept here rather than in saas/config.py (integrator-owned); same prefix and env file."""

    model_config = SettingsConfigDict(
        env_prefix="SAAS_WAITLIST_SYNC_",
        env_file=os.environ.get("SAAS_ENV_FILE", ".env.saas") or None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    url: str = ""
    token: str = ""
    interval_seconds: int = 300
    full_minutes: int = 60
    view_min_seconds: int = 60  # the admin page triggers a run at most this often
    view_wait_seconds: float = 5.0  # ...and waits this long for it before rendering anyway
    page_size: int = 500
    timeout_s: float = 20.0


sync_settings = SyncSettings()

_run_lock = threading.Lock()  # one run at a time (loop, page load, CLI in this process)
_gate = threading.Lock()  # guards the two timestamps below
_last_attempt = 0.0  # time.monotonic() of the last run started, by any trigger
_backoff_until = 0.0
_transport: Optional[httpx.BaseTransport] = None  # tests put an httpx.MockTransport here


def endpoint() -> str:
    """SAAS_WAITLIST_SYNC_URL, with the sync path added when it names only the site's origin."""
    raw = sync_settings.url.strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    path = parts.path if parts.path not in ("", "/") else SYNC_PATH
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def configured() -> bool:
    url = endpoint()
    secure = url.startswith("https://") or (not settings.is_prod and url.startswith("http://"))
    return bool(urlsplit(url).netloc) and secure and len(sync_settings.token.strip()) >= 32


def interval() -> float:
    return max(30.0, float(sync_settings.interval_seconds))


def _client(transport: Optional[httpx.BaseTransport]) -> httpx.Client:
    return httpx.Client(timeout=sync_settings.timeout_s, follow_redirects=False, transport=transport or _transport,
                        headers={"Authorization": f"Bearer {sync_settings.token.strip()}",
                                 "User-Agent": "doomscroller-waitlist-sync/1", "Accept": "application/json"})


def _as_row(item: dict) -> dict[str, str]:
    """A JSON row in the CSV export's shape (strings, "" for null), which is what import_rows reads."""
    out = {}
    for k in ROW_KEYS:
        v = item.get(k)
        out[k] = "" if v is None else ("1" if v is True else "0" if v is False else str(v))
    return out


def _state(db):
    from ..models.waitlist import WaitlistSyncState

    st = db.get(WaitlistSyncState, STATE_ID)
    if st is None:
        st = WaitlistSyncState(id=STATE_ID, cursor=0)
        db.add(st)
        db.flush()
    return st


def _refused(r: httpx.Response) -> str:
    code = ""
    try:
        body = r.json()
        if isinstance(body, dict):
            code = str(body.get("error") or "")[:40]
    except ValueError:
        pass
    return f"site answered {r.status_code}{' ' + code if code else ''}"


def _set_backoff(seconds: float) -> None:
    global _backoff_until
    with _gate:
        _backoff_until = time.monotonic() + seconds


def _pull(db, summary: dict, *, full: Optional[bool], transport: Optional[httpx.BaseTransport]) -> None:
    from ..auth import waitlist_bridge as bridge

    st = _state(db)
    db.commit()
    now = utcnow()
    full_due = st.last_full_at is None or now - st.last_full_at >= timedelta(minutes=max(1, sync_settings.full_minutes))
    summary["full"] = bool(full_due if full is None else full)
    after = 0 if summary["full"] else int(st.cursor or 0)
    limit = max(1, min(500, int(sync_settings.page_size)))
    url = endpoint()
    completed = False
    with _client(transport) as c:
        for _ in range(MAX_PAGES):
            r = c.get(url, params={"after": after, "limit": limit})
            if r.status_code != 200:
                summary["error"] = _refused(r)
                if r.status_code in (401, 403, 429, 503):
                    retry = r.headers.get("retry-after", "")
                    _set_backoff(max(BACKOFF_S, float(retry)) if retry.isdigit() else BACKOFF_S)
                break
            page = r.json()
            rows = page.get("rows") if isinstance(page, dict) else None
            if not isinstance(rows, list):
                summary["error"] = "unreadable reply from the site"
                break
            stats = bridge.import_rows(db, [_as_row(x) for x in rows if isinstance(x, dict)],
                                       include_flagged=True, preserve_app_state=True)
            for k in COUNT_KEYS:
                summary[k] += int(stats.get(k, 0))
            try:
                nxt = int(page.get("next_after") or after)
            except (TypeError, ValueError):
                nxt = after
            st.cursor = max(int(st.cursor or 0), nxt)
            db.commit()  # each page is kept on its own: a later failure never loses it
            summary["pages"] += 1
            if not page.get("more"):
                completed = True
                break
            if nxt <= after:
                summary["error"] = "the site's cursor did not advance"
                break
            after = nxt
    if completed and summary["full"]:
        st.last_full_at = now
        db.commit()


def status_endpoint() -> str:
    """The site's POST /api/waitlist/status, on the same origin as the sync."""
    from .site_status import STATUS_PATH

    parts = urlsplit(endpoint())
    return urlunsplit((parts.scheme, parts.netloc, STATUS_PATH, "", ""))


def _push(db, summary: dict, *, transport: Optional[httpx.BaseTransport]) -> None:
    """Tell the site what the admin panel decided (saas/waitlist/site_status.py), so /api/waitlist/me shows it.
    Its failure is recorded apart from the pull's: the sign-ups still came in."""
    from . import site_status

    with _client(transport) as c:
        out = site_status.push(db, c, status_endpoint())
    summary["pushed"] = int(out.get("sent", 0))
    if out.get("error"):
        summary["push_error"] = out["error"]


def _record(summary: dict) -> None:
    from ..db import SessionLocal

    db = SessionLocal()
    try:
        st = _state(db)
        now = utcnow()
        st.last_run_at = now
        if summary.get("error"):
            st.last_error = str(summary["error"])[:200]
        else:
            st.last_ok_at, st.last_error = now, None
        st.last_stats = {k: summary[k] for k in ("pages", "full", *COUNT_KEYS)}
        st.last_stats.update({k: summary[k] for k in ("pushed", "push_error") if k in summary})
        db.commit()
    except Exception as exc:
        db.rollback()
        log.warning("waitlist sync: could not record the run (%s)", type(exc).__name__)
    finally:
        db.close()


def sync_once(*, full: Optional[bool] = None, transport: Optional[httpx.BaseTransport] = None) -> dict:
    """One run: pull new rows (or everything, when a full pass is due or `full`), upsert them. Returns counts.

    `transport` is for tests (httpx.MockTransport); production uses the network.
    """
    global _last_attempt
    if not configured():
        return {"skipped": "not configured (SAAS_WAITLIST_SYNC_URL / SAAS_WAITLIST_SYNC_TOKEN)"}
    if not _run_lock.acquire(blocking=False):
        return {"skipped": "already running"}
    try:
        with _gate:
            _last_attempt = time.monotonic()
        from ..db import SessionLocal

        summary: dict[str, Any] = {"pages": 0, "full": False, **{k: 0 for k in COUNT_KEYS}}
        db = SessionLocal()
        try:
            _pull(db, summary, full=full, transport=transport)
            if not summary.get("error"):
                _push(db, summary, transport=transport)
        except httpx.HTTPError as exc:
            db.rollback()
            summary["error"] = f"site unreachable ({type(exc).__name__})"
        except ValueError:
            db.rollback()
            summary["error"] = "unreadable reply from the site"
        except Exception as exc:
            # Type only: a database error's message can quote a row, and rows hold emails.
            db.rollback()
            summary["error"] = f"sync failed ({type(exc).__name__})"
            log.warning("waitlist sync failed: %s", type(exc).__name__)
        finally:
            db.close()
        _record(summary)
        log.info("waitlist sync: %s", summary)
        return summary
    finally:
        _run_lock.release()


def sync_on_view() -> Optional[dict]:
    """The admin waitlist page's trigger: a run at most once a minute, waited for a few seconds at most.

    Returns the run's summary when it finished in time, else None (it keeps going in the background).
    """
    global _last_attempt
    if not configured():
        return None
    with _gate:
        now = time.monotonic()
        if now < _backoff_until or now - _last_attempt < max(1, sync_settings.view_min_seconds):
            return None
        _last_attempt = now  # claimed here, so two page loads at once start one run
    out: dict = {}

    def _run() -> None:
        out.update(sync_once())

    t = threading.Thread(target=_run, daemon=True, name="saas-waitlist-sync-view")
    t.start()
    t.join(max(0.0, float(sync_settings.view_wait_seconds)))
    return out or None


def status(db) -> Optional[dict]:
    """For the admin waitlist page: whether the sync is on and how its last run went (no emails in here)."""
    from ..models.waitlist import WaitlistSyncState

    if not configured():
        return None
    try:
        st = db.get(WaitlistSyncState, STATE_ID)
    except Exception:  # a database from before this table: init_db creates it on the next start
        db.rollback()
        st = None
    if st is None:
        return {"last_ok_at": None, "last_run_at": None, "last_error": None, "stats": {}}
    return {"last_ok_at": st.last_ok_at, "last_run_at": st.last_run_at, "last_error": st.last_error,
            "stats": dict(st.last_stats or {})}


def run_forever(stop: threading.Event, every: Optional[float] = None) -> None:
    """Sync until `stop` is set. Started by scripts/saas_serve.py in the web process.

    Prints to the saas_serve console like its other "[saas]" lines (that process configures no logging, so INFO
    records would be dropped): a line when people were added or updated, and an error only when it changes.
    """
    wait = interval() if every is None else max(1.0, float(every))
    last_error = None
    if stop.wait(10):  # let the server come up first
        return
    while not stop.is_set():
        try:
            with _gate:
                backing_off = time.monotonic() < _backoff_until
            out = {"skipped": "backing off"} if backing_off else sync_once()
            if out.get("created") or out.get("updated"):
                print(f"[saas] waitlist sync: {out['created']} new, {out['updated']} updated "
                      f"({out['rows']} rows read{', full pass' if out.get('full') else ''})", flush=True)
            err = out.get("error")
            if err and err != last_error:
                print(f"[saas] waitlist sync: {err}", flush=True)
            elif last_error and not err and not out.get("skipped"):
                print("[saas] waitlist sync: working again", flush=True)
            if not out.get("skipped"):
                last_error = err
        except Exception as exc:
            print(f"[saas] waitlist sync loop error: {type(exc).__name__}", flush=True)
        stop.wait(wait)


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Pull the website's waitlist into the app's admin waitlist once.")
    ap.add_argument("--full", action="store_true", help="re-read every row, not just new ones")
    args = ap.parse_args(argv)
    from ..db import init_db

    init_db()
    out = sync_once(full=True if args.full else None)
    print(json.dumps(out, indent=2, default=str))
    return 1 if out.get("error") or out.get("skipped") else 0


if __name__ == "__main__":
    os.environ["DOOMSCROLLER_ENV_FILE"] = ""  # never the owner's .env, as scripts/saas_serve.py does
    raise SystemExit(main())
