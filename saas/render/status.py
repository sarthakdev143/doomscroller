"""What the render backend is doing, for the admin page (/admin/render) and `saas_manage.py render-status`.
Database only: nothing here calls GitHub."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..auth.crypto import master_key
from ..common import utcnow
from ..config import settings
from ..models.render import HELD, RenderDispatch, RenderEvent
from . import dispatcher
from .config import render_settings
from .github import parse_tokens

_SHOWN = HELD + ("local", "finishing")


def config_problems() -> list[str]:
    out: list[str] = []
    if not dispatcher.enabled():
        return out
    if not dispatcher.targets():
        out.append("SAAS_GHA_TARGETS lists no valid owner/repo")
    if not parse_tokens(render_settings.gha_token):
        out.append("SAAS_GHA_TOKEN is empty")
    if not render_settings.code_ref_ok():
        out.append("SAAS_GHA_CODE_REF is not a commit or tag (the runner would not know what code to run)")
    if not render_settings.gha_code_repo.strip():
        out.append("SAAS_GHA_CODE_REPO is empty (the pinned commit cannot be checked on GitHub)")
    if not dispatcher.app_url().startswith("https://"):
        out.append(f"the runner calls back at {dispatcher.app_url()}: set SAAS_RENDER_APP_URL / SAAS_PUBLIC_URL to the "
                   "public https origin")
    try:
        if len(master_key()) < 32:
            out.append("SAAS_SECRET_KEY is shorter than 32 characters: tickets would not survive a restart")
    except Exception:
        out.append("SAAS_SECRET_KEY is missing")
    if settings.engine != "clipper":
        out.append(f"SAAS_ENGINE={settings.engine}: jobs are fetched and rendered by the mock engine")
    return out


def snapshot(db: Session, *, events: int = 40) -> dict:
    now = utcnow()
    names = dispatcher.targets()
    rows = dispatcher.target_rows(db) if names else {}
    loads = dispatcher.loads(db, rows, now) if rows else {}
    plan = dispatcher.plan(db, network=False)
    per_account: dict[str, int] = {}
    for name, n in loads.items():
        per_account[dispatcher.account_of(name)] = per_account.get(dispatcher.account_of(name), 0) + n
    day = now - timedelta(hours=24)
    states = dict(db.query(RenderDispatch.state, func.count()).filter(RenderDispatch.created_at > day)
                  .group_by(RenderDispatch.state).all())
    fallbacks = (db.query(func.count()).select_from(RenderEvent)
                 .filter(RenderEvent.kind == "fallback", RenderEvent.created_at > day).scalar() or 0)
    active = (db.query(RenderDispatch).filter(RenderDispatch.state.in_(_SHOWN))
              .order_by(RenderDispatch.created_at.desc()).limit(100).all())
    recent = db.query(RenderEvent).order_by(RenderEvent.created_at.desc()).limit(events).all()

    def _t(dt):
        return dt.isoformat() if dt else None

    return {
        "backend": "gha" if dispatcher.enabled() else "local",
        "plan": {"action": plan.action, "target": plan.target, "reason": plan.reason},
        "problems": config_problems(),
        "app_url": dispatcher.app_url(),
        "workflow": render_settings.gha_workflow,
        "code": {"repo": render_settings.gha_code_repo, "ref": render_settings.gha_code_ref},
        "account_cap": render_settings.gha_account_cap,
        "overflow": render_settings.gha_overflow,
        "tokens": len(parse_tokens(render_settings.gha_token)),
        "accounts": [{"account": a, "load": n, "cap": render_settings.gha_account_cap}
                     for a, n in sorted(per_account.items())],
        "targets": [{
            "target": name, "account": dispatcher.account_of(name), "load": loads.get(name, 0),
            "ready": dispatcher.target_ready(rows[name], now),
            "disabled_until": _t(rows[name].disabled_until) if rows[name].disabled_until and rows[name].disabled_until > now else None,
            "disabled_reason": rows[name].disabled_reason,
            "backoff_until": _t(rows[name].backoff_until) if rows[name].backoff_until and rows[name].backoff_until > now else None,
            "consecutive_failures": int(rows[name].consecutive_failures or 0),
            "gh_active": int(rows[name].gh_active or 0), "gh_checked_at": _t(rows[name].gh_checked_at),
            "dispatched_total": int(rows[name].dispatched_total or 0),
            "fallbacks_total": int(rows[name].fallbacks_total or 0),
            "last_ok_at": _t(rows[name].last_ok_at), "last_error": rows[name].last_error,
        } for name in names],
        "last_24h": {"by_state": {k: int(v) for k, v in states.items()}, "fallbacks": int(fallbacks)},
        "active": [{
            "dispatch": d.id, "job": d.job_id, "origin": d.origin or "saas", "target": d.target, "state": d.state,
            "run_url": d.run_url,
            "run_status": d.run_status, "created_at": _t(d.created_at), "dispatched_at": _t(d.dispatched_at),
            "started_at": _t(d.started_at), "last_contact_at": _t(d.last_contact_at),
            "bytes_received": int(d.bytes_received or 0), "reason": d.reason,
        } for d in active],
        "events": [{"at": _t(e.created_at), "kind": e.kind, "target": e.target, "job": e.job_id, "detail": e.detail}
                   for e in recent],
    }


def text(snap: dict) -> str:
    """The snapshot for a terminal."""
    lines = [f"render backend: {snap['backend']}  (next job: {snap['plan']['action']}"
             + (f" -> {snap['plan']['target']}" if snap['plan']['target'] else "")
             + (f", {snap['plan']['reason']}" if snap['plan']['reason'] else "") + ")"]
    if snap["backend"] == "gha":
        lines.append(f"callback {snap['app_url']}  workflow {snap['workflow']}  code {snap['code']['repo'] or '?'}"
                     f"@{snap['code']['ref'] or '?'}  tokens {snap['tokens']}  cap {snap['account_cap']}/account  "
                     f"overflow {snap['overflow']}")
    for p in snap["problems"]:
        lines.append(f"  PROBLEM: {p}")
    if snap["targets"]:
        lines.append("targets:")
        for t in snap["targets"]:
            state = "ready" if t["ready"] else (f"disabled until {t['disabled_until']}" if t["disabled_until"]
                                                else f"resting until {t['backoff_until']}")
            lines.append(f"  {t['target']:<40} load {t['load']:>3}  github {t['gh_active']:>3}  {state}  "
                         f"sent {t['dispatched_total']}  fell back {t['fallbacks_total']}"
                         + (f"  last error: {t['last_error']}" if t["last_error"] else ""))
    for a in snap["accounts"]:
        lines.append(f"  account {a['account']}: {a['load']}/{a['cap']}")
    day = snap["last_24h"]
    lines.append(f"last 24h: {day['fallbacks']} fallbacks; "
                 + (", ".join(f"{k} {v}" for k, v in sorted(day["by_state"].items())) or "no hand-offs"))
    if snap["active"]:
        lines.append("in flight:")
        for d in snap["active"]:
            lines.append(f"  {d['job']}  {d['state']:<11} {d['target']:<32} {d['run_status'] or '-':<11} "
                         f"{d['run_url'] or ''}")
    if snap["events"]:
        lines.append("recent events:")
        for e in snap["events"][:15]:
            lines.append(f"  {e['at'][:19]}  {e['kind']:<16} {e['target'] or '-':<32} {e['job'] or ''} {e['detail']}")
    return "\n".join(lines)
