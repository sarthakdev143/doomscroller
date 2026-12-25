"""Tell the website what the admin panel decided, so a person sees on the site that they are in.

Invites are issued here (the admin panel, `saas_manage.py invite`, saas/waitlist/auto_invite.py) but people check
their place on the website (`/waitlist/thanks/?code=`, GET /api/waitlist/me on D1). Without email (Google-only mode
sends none) that page is how an invited person finds out, so each decision is pushed to the site's
POST /api/waitlist/status (edge/functions/_lib/sync.js), with the same token as the waitlist sync, right after each
sync run (saas/waitlist/edge_sync.py).

* Only entries that came from the website are pushed, named by the website's own id and seq (never by email): an entry
  added here (`saas_manage.py invite --add`) is not on the site and is matched by nothing.
* What the site last acknowledged is kept per entry (`site_state`), so each decision is sent once, and anything not
  acknowledged (the site was down, an older site without the route) is sent again on the next run.
* States: invited (with the invite code and expiry, so a renewed link is pushed again), redeemed (they made an
  account), and, only to take back an earlier push, removed or waiting.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

import httpx
from sqlalchemy import or_, select

log = logging.getLogger("saas.waitlist.site_status")

STATUS_PATH = "/api/waitlist/status"
BATCH = 100  # the site's MAX_UPDATES
MAX_BATCHES = 20  # per run; the rest goes next run
_EDGE_ID = re.compile(r"^wl_[0-9a-f]{24}$")  # the site's ids (randomId("wl_"), 12 bytes); the app's own are 32 hex


def desired(entry) -> Optional[str]:
    """The state the site should show for this entry, or None when nothing needs saying."""
    if entry.status == "invited" and entry.invite_code:
        return "invited"
    if entry.status == "joined":
        return "redeemed"
    if not entry.site_state:
        return None  # waiting, or removed before the site was told anything: the site already shows that
    return "removed" if entry.status == "removed" else "waiting"  # taking back an earlier push


def state_key(entry, state: str) -> str:
    with_invite = state in ("invited", "redeemed")
    exp = entry.invite_expires_at.isoformat() if with_invite and entry.invite_expires_at else ""
    code = (entry.invite_code or "") if with_invite else ""
    return f"{state}:{code}:{exp}"[:80]


def _update(entry, state: str) -> dict:
    u = {"id": entry.id, "seq": int(entry.seq), "state": state}
    if state in ("invited", "redeemed"):
        u["invite_code"] = entry.invite_code
        u["invite_expires_at"] = entry.invite_expires_at.isoformat() if entry.invite_expires_at else None
    return u


def pending(db) -> list[tuple]:
    """(entry, state, key) for every entry whose site state is behind."""
    from ..models.waitlist import WaitlistEntry
    from . import service as _wl

    rows = db.execute(select(WaitlistEntry).where(or_(
        WaitlistEntry.status.in_(("invited", "joined")), WaitlistEntry.site_state.is_not(None)))
        .order_by(WaitlistEntry.seq)).scalars().all()
    # Regression (2026-12-26): an expired invite was re-pushed forever. Renew it in place first
    # (same code, fresh expiry) so the site shows a live link, not a dead one.
    for e in rows:
        _wl.renew_expired_invite(db, e)
    db.flush()
    out = []
    for e in rows:
        if not _EDGE_ID.match(e.id or ""):
            continue
        state = desired(e)
        if state is None:
            continue
        if state in ("invited", "redeemed") and not (e.invite_code and e.invite_expires_at):
            continue  # the site needs both to show a link; it would refuse the whole batch otherwise
        key = state_key(e, state)
        if e.site_state != key:
            out.append((e, state, key))
    return out


def push(db, client: httpx.Client, status_url: str) -> dict:
    """Send what the site is missing. Returns counts, or {"error": ...} (status code and error code only)."""
    todo = pending(db)
    summary = {"sent": 0, "matched": 0, "missing": 0}
    for i in range(0, min(len(todo), BATCH * MAX_BATCHES), BATCH):
        part = todo[i:i + BATCH]
        try:
            r = client.post(status_url, json={"updates": [_update(e, s) for e, s, _ in part]})
        except httpx.HTTPError as exc:
            summary["error"] = f"site unreachable ({type(exc).__name__})"
            break
        if r.status_code != 200:
            code = ""
            try:
                code = str((r.json() or {}).get("error") or "")[:40]
            except (ValueError, AttributeError):
                pass
            summary["error"] = f"site answered {r.status_code}{' ' + code if code else ''}"
            break
        try:
            body = r.json()
            matched, missing = set(body["matched"]), set(body["missing"])
        except (ValueError, KeyError, TypeError):
            summary["error"] = "unreadable reply from the site"
            break
        for e, _state, key in part:
            if e.id in matched or e.id in missing:  # missing: not on the site, so nothing to tell it again
                e.site_state = key
        db.commit()
        summary["sent"] += len(part)
        summary["matched"] += len(matched)
        summary["missing"] += len(missing)
    return summary
