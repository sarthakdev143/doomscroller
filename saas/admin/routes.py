"""The owner's admin panel at /admin. Server-rendered pages + a small JSON API for actions.

Every route depends on `guard.admin_user` (IP allowlist -> core require_admin: role + TOTP -> role
and status re-check). State-changing routes live under /admin/api and are CSRF-protected by the
security middleware (admin.js sends X-CSRF-Token); each one writes an AuditLog row. Viewing a
replay is audited too: it exposes personal data.
"""
from __future__ import annotations

import json
import secrets
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..common import utcnow
from ..config import settings
from ..db import get_db
from ..models.security import AdminNote, AuditLog, Ban
from ..models.tracking import Visitor
from ..security import bans as bans_mod
from ..security import events
from ..templating import SAAS_DIR, templates
from ..tracking import consent
from ..tracking import replay as replay_mod
from ..tracking import retention
from . import charts, core_adapter, guard, queries

router = APIRouter(route_class=guard.AdminRoute, dependencies=[Depends(guard.admin_user)])

PAGE = 50
NAV = [("overview", "/admin", "Overview"), ("live", "/admin/live", "Live"), ("visitors", "/admin/visitors", "Visitors"),
       ("pages", "/admin/pages", "Pages"), ("funnel", "/admin/funnel", "Funnel"), ("sources", "/admin/sources", "Sources"),
       ("users", "/admin/users", "Users"),
       ("security", "/admin/security", "Security"), ("render", "/admin/render", "Render"),
       ("audit", "/admin/audit", "Audit log")]
# The screens fed only by the first-party tracker. While it is off (the default) they leave the nav and 404.
ANALYTICS_SCREENS = {"live", "visitors", "pages", "funnel", "sources"}


def analytics_on() -> bool:
    return consent.analytics_on()


def _analytics_gate() -> None:
    if not analytics_on():
        raise guard.AdminDenied(404, "not_found", "Not found.")


ANALYTICS = Depends(_analytics_gate)


def nav_items() -> list:
    return NAV if analytics_on() else [n for n in NAV if n[0] not in ANALYTICS_SCREENS]


# ---- rendering helpers ---------------------------------------------------------------------------
def _ago(ts: datetime | None) -> str:
    if ts is None:
        return "—"
    s = (utcnow() - ts).total_seconds()
    if s < 0:
        return "just now"
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= size:
            return f"{int(s // size)}{unit} ago"
    return f"{int(s)}s ago"


def _num(v, digits: int = 0) -> str:
    if v is None:
        return "—"
    if isinstance(v, float) and digits:
        return f"{v:,.{digits}f}"
    try:
        return f"{int(round(float(v))):,}"
    except (TypeError, ValueError):
        return str(v)


def _dur(ms) -> str:
    s = int((ms or 0) / 1000)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {(s % 3600) // 60:02d}m"


def _money(minor: int | None, cur: str) -> str:
    if minor is None:
        return "—"
    zero_decimal = {"JPY", "KRW", "VND", "CLP", "ISK", "UGX"}
    val = minor if cur.upper() in zero_decimal else minor / 100
    return f"{cur.upper()} {val:,.0f}" if cur.upper() in zero_decimal else f"{cur.upper()} {val:,.2f}"


def _flag(cc: str | None) -> str:
    if not cc or len(cc) != 2 or not cc.isalpha():
        return ""
    return "".join(chr(0x1F1E6 + ord(c) - 65) for c in cc.upper())


def _qs(request: Request, **changes) -> str:
    params = dict(request.query_params)
    for k, v in changes.items():
        if v is None or v == "":
            params.pop(k, None)  # None removes a parameter (e.g. reset paging when a filter changes)
        else:
            params[k] = v
    return "?" + urlencode(params) if params else "?"


def _bytes(n) -> str:
    if n is None:
        return "—"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024
    return f"{n:,.1f} GB"


H = SimpleNamespace(ago=_ago, num=_num, dur=_dur, money=_money, flag=_flag, bytes=_bytes, sparkline=charts.sparkline)


def _tokens_css() -> bool:
    return (SAAS_DIR / "web" / "static" / "css" / "tokens.css").is_file()


def render(request: Request, name: str, ctx: dict, status: int = 200) -> HTMLResponse:
    base = {"h": H, "nav": nav_items(), "analytics": analytics_on(), "admin": getattr(request.state, "admin", None),
            "tokens_css": _tokens_css(),
            "qs": lambda **c: _qs(request, **c), "brand": settings.brand_name, "now": utcnow()}
    resp = templates.TemplateResponse(request, f"admin/{name}", base | ctx, status_code=status)
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


def _err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": code, "message": message}, status_code=status)


async def _body(request: Request) -> dict:
    try:
        if "json" in request.headers.get("content-type", ""):
            data = await request.json()
        else:
            data = dict(await request.form())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


# ---- pages ---------------------------------------------------------------------------------------
@router.get("/admin", response_class=HTMLResponse)
def overview(request: Request, range: str = "30d", db: Session = Depends(get_db)):
    from ..jobs import offsite

    return render(request, "overview.html", {"active": "overview", "o": queries.overview(db, range),
                                             "backups": offsite.status(db)})


@router.get("/admin/backups/recovery-kit.txt")
def backup_recovery_kit(request: Request, db: Session = Depends(get_db)):
    """The off-site backups' key, token, site and restore command, for the owner to keep off the laptop. Audited."""
    from ..jobs import offsite

    try:
        text = offsite.recovery_kit(db)
    except offsite.OffsiteError as exc:
        guard.audit(db, request, "backup_recovery_kit", target_kind="backups",
                    detail={"ok": False, "error": str(exc)}, commit=True)
        return _err(409, "backups_off", str(exc))
    guard.audit(db, request, "backup_recovery_kit", target_kind="backups",
                detail={"ok": True, "key_id": offsite.status(db).get("key_id")}, commit=True)
    stamp = utcnow().strftime("%Y%m%d")
    return Response(text, media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="doomscroller-recovery-kit-{stamp}.txt"',
                             "Cache-Control": "no-store"})


@router.get("/admin/live", response_class=HTMLResponse, dependencies=[ANALYTICS])
def live(request: Request, bots: int = 0, db: Session = Depends(get_db)):
    return render(request, "live.html", {"active": "live", "rows": queries.live_sessions(db, include_bots=bool(bots)),
                                         "bots": bots})


@router.get("/admin/api/live", dependencies=[ANALYTICS])
def live_json(bots: int = 0, db: Session = Depends(get_db)):
    rows = queries.live_sessions(db, include_bots=bool(bots))
    return {"count": len({r["visitor"] for r in rows}), "rows": rows}


@router.get("/admin/visitors", response_class=HTMLResponse, dependencies=[ANALYTICS])
def visitors(request: Request, range: str = "30d", country: str = "", device: str = "", source: str = "",
             label: str = "", min_score: int = 0, consent: str = "", bots: str = "no", q: str = "",
             sort: str = "recent", page: int = Query(1, ge=1, le=500), db: Session = Depends(get_db)):
    key, since = queries.window(range)
    rows, total = queries.visitors(db, since=since, country=country, device=device, source=source, label=label,
                                   min_score=min_score, consent=consent, bots=bots, q=q, sort=sort, limit=PAGE,
                                   offset=(page - 1) * PAGE)
    facets = {
        "countries": [c for c, in db.execute(select(Visitor.country).where(Visitor.country.is_not(None))
                                            .group_by(Visitor.country).order_by(func.count().desc()).limit(60)).all()],
        "sources": [s for s, in db.execute(select(Visitor.first_source).where(Visitor.first_source.is_not(None))
                                          .group_by(Visitor.first_source).order_by(func.count().desc()).limit(60)).all()],
    }
    return render(request, "visitors.html", {"active": "visitors", "rows": rows, "total": total, "page": page,
                                             "pages": max(1, -(-total // PAGE)), "range": key, "facets": facets,
                                             "f": {"country": country, "device": device, "source": source,
                                                   "label": label, "min_score": min_score, "consent": consent,
                                                   "bots": bots, "q": q, "sort": sort}})


@router.get("/admin/visitors/{vid}", response_class=HTMLResponse, dependencies=[ANALYTICS])
def visitor(request: Request, vid: str, db: Session = Depends(get_db)):
    d = queries.visitor_detail(db, vid)
    if d is None:
        return render(request, "missing.html", {"active": "visitors", "what": "visitor"}, 404)
    notes = db.execute(select(AdminNote).where(AdminNote.subject_kind == "visitor", AdminNote.subject_id == vid)
                       .order_by(AdminNote.created_at.desc())).scalars().all()
    return render(request, "visitor.html", {"active": "visitors", "d": d, "notes": notes})


@router.get("/admin/replay/{page_id}", response_class=HTMLResponse, dependencies=[ANALYTICS])
def replay_page(request: Request, page_id: str, db: Session = Depends(get_db)):
    from ..models.tracking import PageView

    pv = db.get(PageView, page_id)
    if pv is None or not pv.has_replay:
        return render(request, "missing.html", {"active": "visitors", "what": "recording"}, 404)
    guard.audit(db, request, "replay_view", target_kind="pageview", target_id=page_id,
                detail={"visitor": pv.visitor_id, "path": pv.path}, commit=True)
    return render(request, "replay.html", {"active": "visitors", "pv": pv, "player_js": replay_mod.PLAYER_JS,
                                           "player_css": replay_mod.PLAYER_CSS})


@router.get("/admin/api/replay/{page_id}", dependencies=[ANALYTICS])
def replay_events(page_id: str, request: Request, db: Session = Depends(get_db)):
    from ..models.tracking import PageView

    pv = db.get(PageView, page_id)
    if pv is None or not pv.has_replay:
        return _err(404, "not_found", "No recording for that page view.")
    events_ = replay_mod.load_events(db, page_id)
    if not events_:
        return _err(404, "not_found", "No recording for that page view.")
    guard.audit(db, request, "replay_view", target_kind="pageview", target_id=page_id,
                detail={"visitor": pv.visitor_id, "path": pv.path}, commit=True)
    return Response(json.dumps(events_, separators=(",", ":")), media_type="application/json")


@router.get("/admin/pages", response_class=HTMLResponse, dependencies=[ANALYTICS])
def pages(request: Request, range: str = "30d", db: Session = Depends(get_db)):
    key, since = queries.window(range)
    return render(request, "pages.html", {"active": "pages", "rows": queries.pages(db, since), "range": key})


@router.get("/admin/pages/view", response_class=HTMLResponse, dependencies=[ANALYTICS])
def page_view(request: Request, path: str = "/", range: str = "30d", db: Session = Depends(get_db)):
    key, since = queries.window(range)
    return render(request, "page.html", {"active": "pages", "p": queries.page_detail(db, path[:512], since),
                                         "range": key})


@router.get("/admin/funnel", response_class=HTMLResponse, dependencies=[ANALYTICS])
def funnel(request: Request, range: str = "30d", db: Session = Depends(get_db)):
    key, since = queries.window(range)
    return render(request, "funnel.html", {"active": "funnel", "f": queries.funnel(db, since), "range": key})


@router.get("/admin/sources", response_class=HTMLResponse, dependencies=[ANALYTICS])
def sources(request: Request, range: str = "30d", db: Session = Depends(get_db)):
    key, since = queries.window(range)
    return render(request, "sources.html", {"active": "sources", "s": queries.sources(db, since), "range": key})


@router.get("/admin/users", response_class=HTMLResponse)
def users(request: Request, q: str = "", status: str = "", plan: str = "", page: int = Query(1, ge=1, le=1000),
          db: Session = Depends(get_db)):
    rows = core_adapter.list_users(db, q=q, status=status, plan=plan, limit=PAGE, offset=(page - 1) * PAGE)
    available = rows is not None
    rows = rows or []
    return render(request, "users.html", {"active": "users", "rows": rows, "available": available, "page": page,
                                          "balances": core_adapter.balances(db, [u.id for u in rows]),
                                          "total": core_adapter.count_users(db),
                                          "f": {"q": q, "status": status, "plan": plan}})


@router.get("/admin/users/{user_id}", response_class=HTMLResponse)
def user(request: Request, user_id: str, db: Session = Depends(get_db)):
    from ..tracking import identity

    u = core_adapter.get_user(db, user_id)
    if u is None:
        return render(request, "missing.html", {"active": "users", "what": "user"}, 404)
    vids = identity.visitors_for(db, user_id=user_id)
    visitors_ = db.execute(select(Visitor).where(Visitor.id.in_(vids))).scalars().all() if vids else []
    notes = db.execute(select(AdminNote).where(AdminNote.subject_kind == "user", AdminNote.subject_id == user_id)
                       .order_by(AdminNote.created_at.desc())).scalars().all()
    sharing = [x for x in core_adapter.users_sharing(db, ip=getattr(u, "signup_ip", None),
                                                     fingerprint=getattr(u, "signup_fingerprint", None))
               if x.id != user_id]
    return render(request, "user.html", {"active": "users", "u": u, "balance": core_adapter.balance(db, user_id),
                                         "ledger": core_adapter.user_ledger(db, user_id),
                                         "jobs": core_adapter.user_jobs(db, user_id),
                                         "payments": core_adapter.user_payments(db, user_id),
                                         "visitors": visitors_, "notes": notes, "sharing": sharing})


@router.get("/admin/security", response_class=HTMLResponse)
def security(request: Request, kind: str = "", severity: str = "", ip: str = "", db: Session = Depends(get_db)):
    return render(request, "security.html", {"active": "security",
                                             "s": queries.security(db, kind=kind, severity=severity, ip=ip),
                                             "f": {"kind": kind, "severity": severity, "ip": ip},
                                             "ban_kinds": bans_mod.KINDS})


@router.get("/admin/audit", response_class=HTMLResponse)
def audit_log(request: Request, action: str = "", actor: str = "", page: int = Query(1, ge=1, le=1000),
              db: Session = Depends(get_db)):
    stmt = select(AuditLog)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if actor:
        stmt = stmt.where(or_(AuditLog.actor_email == actor, AuditLog.actor_id == actor))
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one())
    rows = db.execute(stmt.order_by(AuditLog.created_at.desc()).limit(PAGE).offset((page - 1) * PAGE)).scalars().all()
    actions = [a for a, in db.execute(select(AuditLog.action).group_by(AuditLog.action)).all()]
    return render(request, "audit.html", {"active": "audit", "rows": rows, "total": total, "page": page,
                                          "pages": max(1, -(-total // PAGE)), "actions": actions,
                                          "f": {"action": action, "actor": actor}})


# ---- actions (JSON, CSRF-protected by the middleware, all audited) -------------------------------
@router.post("/admin/api/bans")
async def add_ban(request: Request, db: Session = Depends(get_db)):
    data = await _body(request)
    kind, value = str(data.get("kind") or ""), str(data.get("value") or "")
    hours = data.get("hours")
    try:
        if isinstance(hours, bool):
            raise ValueError("hours must be a positive number (leave blank for a permanent ban)")
        hours_f = float(hours) if hours not in (None, "") else None
        ban = bans_mod.add(db, kind, value, str(data.get("reason") or "")[:500],
                           created_by=getattr(request.state.admin, "id", None), hours=hours_f)
    except (ValueError, TypeError, OverflowError) as exc:
        return _err(400, "invalid_ban", str(exc))
    guard.audit(db, request, "ban_add", target_kind=kind, target_id=ban.value,
                detail={"reason": ban.reason, "hours": hours_f})
    events.log(db, "ban_added", "info", ip=ban.value if kind == "ip" else None,
               fingerprint=ban.value if kind == "fingerprint" else None, detail={"kind": kind, "value": ban.value},
               commit=False)
    db.commit()
    return {"ok": True, "id": ban.id, "kind": ban.kind, "value": ban.value}


@router.delete("/admin/api/bans/{ban_id}")
def remove_ban(ban_id: str, request: Request, db: Session = Depends(get_db)):
    ban = bans_mod.remove(db, ban_id)
    if ban is None:
        return _err(404, "not_found", "No such ban.")
    guard.audit(db, request, "ban_remove", target_kind=ban.kind, target_id=ban.value)
    db.commit()
    return {"ok": True}


@router.post("/admin/api/notes")
async def add_note(request: Request, db: Session = Depends(get_db)):
    data = await _body(request)
    kind, sid, body = str(data.get("subject_kind") or ""), str(data.get("subject_id") or ""), str(data.get("body") or "")
    if kind not in ("user", "visitor") or not sid or not body.strip():
        return _err(400, "invalid_note", "subject_kind must be user or visitor, with a subject_id and body.")
    if kind == "user" and core_adapter.get_user(db, sid) is None:
        return _err(404, "not_found", "No such user.")
    if kind == "visitor" and db.get(Visitor, sid) is None:
        return _err(404, "not_found", "No such visitor.")
    admin = request.state.admin
    note = AdminNote(subject_kind=kind, subject_id=sid[:160], body=body.strip()[:5000],
                     author_id=getattr(admin, "id", None), author_email=getattr(admin, "email", None),
                     created_at=utcnow())
    db.add(note)
    guard.audit(db, request, "note_add", target_kind=kind, target_id=sid)
    db.commit()
    return {"ok": True, "id": note.id}


@router.post("/admin/api/visitors/{vid}/forget")
def forget_visitor(vid: str, request: Request, db: Session = Depends(get_db)):
    v = db.get(Visitor, vid)
    if v is None:
        return _err(404, "not_found", "No such visitor.")
    out = retention.forget_visitor(db, vid)
    guard.audit(db, request, "visitor_forget", target_kind="visitor", target_id=vid, detail=out)
    db.commit()
    return {"ok": True, **out}


@router.post("/admin/api/users/{user_id}/status")
async def user_status(user_id: str, request: Request, db: Session = Depends(get_db)):
    data = await _body(request)
    status = str(data.get("status") or "")
    if status not in ("active", "suspended", "banned"):
        return _err(400, "invalid_status", "status must be active, suspended or banned.")
    u = core_adapter.get_user(db, user_id)
    if u is None:
        return _err(404, "not_found", "No such user.")
    if getattr(u, "role", None) == "admin" and status != "active":
        return _err(409, "is_admin", "Demote an admin before suspending or banning them.")
    before = getattr(u, "status", None)
    u.status = status
    revoked = None
    if status != "active":
        revoked = core_adapter.revoke_sessions(db, user_id, reason=f"admin_{status}")
    extra_bans = []
    if status == "banned" and str(data.get("ban_signals") or "").lower() in ("1", "true", "on", "yes"):
        for kind, value in (("fingerprint", getattr(u, "signup_fingerprint", None)),
                            ("ip", getattr(u, "signup_ip", None))):
            if value:
                try:
                    bans_mod.add(db, kind, value, f"banned with user {user_id}",
                                 created_by=getattr(request.state.admin, "id", None))
                    extra_bans.append(kind)
                except ValueError:
                    pass
    guard.audit(db, request, "user_status", target_kind="user", target_id=user_id,
                detail={"from": before, "to": status, "sessions_revoked": revoked, "bans": extra_bans})
    db.commit()
    return {"ok": True, "status": status, "sessions_revoked": revoked, "bans": extra_bans}


@router.post("/admin/api/users/{user_id}/credits")
async def user_credits(user_id: str, request: Request, db: Session = Depends(get_db)):
    data = await _body(request)
    raw = data.get("amount")
    try:
        if isinstance(raw, bool):
            raise ValueError
        amount_d = Decimal(str(raw).strip())
        if not amount_d.is_finite() or amount_d != amount_d.to_integral_value():
            raise ValueError
    except (InvalidOperation, ValueError, TypeError):
        return _err(400, "invalid_amount", "amount must be a whole number of credits.")
    note = str(data.get("note") or "").strip()[:300]
    if not amount_d or abs(amount_d) > 100_000 or not note:
        return _err(400, "invalid_amount", "Give a non-zero amount (max 100000) and a reason.")
    amount = int(amount_d)
    if core_adapter.get_user(db, user_id) is None:
        return _err(404, "not_found", "No such user.")
    key = str(data.get("idempotency_key") or f"admin:{user_id}:{secrets.token_hex(8)}")[:120]
    res = core_adapter.adjust_credits(db, user_id, amount, note=note,
                                      actor_id=getattr(request.state.admin, "id", None), key=key)
    if res is None:
        return _err(503, "ledger_unavailable", "The credit ledger is not available.")
    if not res.get("replayed"):
        guard.audit(db, request, "user_credits", target_kind="user", target_id=user_id,
                    detail={"amount": amount, "applied": res["applied"], "shortfall": res["shortfall"],
                            "note": note})
    db.commit()
    out = {"ok": True, "balance": core_adapter.balance(db, user_id), "requested": res["requested"],
           "applied": res["applied"], "shortfall": res["shortfall"], "clamped": res["clamped"]}
    if res["clamped"]:
        out["message"] = (f"Clamped: applied {res['applied']} of {res['requested']} requested "
                          f"({res['shortfall']} short of the balance).")
    return out


@router.post("/admin/api/users/{user_id}/billing-hold")
async def user_billing_hold(user_id: str, request: Request, db: Session = Depends(get_db)):
    data = await _body(request)
    hold = {"1": True, "true": True, "on": True, "yes": True,
            "0": False, "false": False, "off": False, "no": False}.get(str(data.get("hold")).strip().lower())
    if hold is None:
        return _err(400, "invalid_hold", "hold must be true or false.")
    u = core_adapter.get_user(db, user_id)
    if u is None or not hasattr(u, "billing_hold"):
        return _err(404, "not_found", "No such user.")
    u.billing_hold = hold
    guard.audit(db, request, "user_billing_hold", target_kind="user", target_id=user_id, detail={"hold": hold})
    db.commit()
    return {"ok": True, "billing_hold": hold}


@router.post("/admin/api/maintenance")
def run_maintenance(request: Request, db: Session = Depends(get_db)):
    from ..security import limits

    out = retention.cleanup(db)
    out["rate_counters_deleted"] = limits.limiter.cleanup()
    guard.audit(db, request, "maintenance_run", detail=out)
    db.commit()
    return {"ok": True, **out}


@router.get("/admin/api/bans")
def list_bans(db: Session = Depends(get_db)):
    rows = db.execute(select(Ban).where(Ban.active.is_(True),
                                        or_(Ban.expires_at.is_(None), Ban.expires_at > utcnow()))
                      .order_by(Ban.created_at.desc()).limit(500)).scalars()
    return {"bans": [{"id": b.id, "kind": b.kind, "value": b.value, "reason": b.reason,
                      "expires_at": b.expires_at.isoformat() if b.expires_at else None} for b in rows]}


ADMIN_STATIC = Path(__file__).resolve().parent / "static"
