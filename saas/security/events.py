"""Security event log. `log()` never raises: a failure to record must not turn into a failed request.

A-M1 (2026-12-25 audit): the event is written inside a SAVEPOINT of the caller's session.
Committing or rolling back the caller's whole transaction from a logging helper silently
persists (or destroys) unrelated work — e.g. a blocked signup used to commit an invite
redemption flushed earlier in the same request, consuming the invite while refusing the
signup (CRITIQUE.md A-M1).

Semantics:
- `commit=False` (default): the event joins the caller's transaction. If the caller later
  rolls back, the event goes with it. Use this whenever prior caller work exists.
- `commit=True`: the event in its own transaction via `session_scope`, committed at once,
  whatever the caller later does. The caller's session is left completely untouched.
  Use this only where the event must survive the caller refusing the request — and even
  then, prefer making sure callers pass commit=False and commit the event themselves.
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from ..common import utcnow
from ..models.security import SecurityEvent

_logger = logging.getLogger("saas.security.events")

SEVERITIES = ("info", "low", "medium", "high", "critical")


def _clean_detail(detail: Any) -> dict | None:
    if detail is None:
        return None
    if not isinstance(detail, dict):
        detail = {"value": detail}
    out: dict = {}
    for k, v in list(detail.items())[:30]:
        k = str(k)[:64]
        if isinstance(v, (int, float, bool)) or v is None:
            out[k] = v
        elif isinstance(v, (list, tuple)):
            out[k] = [x if isinstance(x, (int, float, bool)) else str(x)[:200] for x in list(v)[:30]]
        else:
            out[k] = str(v)[:500]
    return out


def _new_event(kind: str, severity: str, ip, user_id, fingerprint, detail, visitor_id, path) -> SecurityEvent:
    if severity not in SEVERITIES:
        severity = "info"
    return SecurityEvent(kind=str(kind)[:64], severity=severity, ip=(ip or None) and str(ip)[:64],
                         user_id=user_id, fingerprint=(fingerprint or None) and str(fingerprint)[:128],
                         visitor_id=visitor_id, path=(path or None) and str(path)[:512],
                         detail=_clean_detail(detail), created_at=utcnow())


def log(db: Session, kind: str, severity: str = "info", *, ip: str | None = None, user_id: str | None = None,
        fingerprint: str | None = None, detail: Any = None, visitor_id: str | None = None,
        path: str | None = None, commit: bool = False) -> SecurityEvent | None:
    if severity not in SEVERITIES:
        severity = "info"
    ev = _new_event(kind, severity, ip, user_id, fingerprint, detail, visitor_id, path)
    try:
        if commit:
            # Own transaction (A-M1): the caller's session is never committed or rolled back here.
            from ..db import session_scope

            with session_scope() as own:
                own.add(ev)
                own.flush()
        else:
            # Savepoint: a failed insert lands nowhere and cannot poison the caller's txn.
            with db.begin_nested():
                db.add(ev)
                db.flush()
    except Exception as exc:  # pragma: no cover - only on a broken DB
        _logger.warning("could not record security event %s: %s", kind, exc)
        return None
    if severity in ("high", "critical"):
        _logger.warning("security event %s (%s) ip=%s user=%s", kind, severity, ip, user_id)
    return ev
