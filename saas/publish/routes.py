"""Publishing routes: connect flows (/auth/connect/*), the signed-in JSON API (/api/publish/*), Meta's callbacks
(/webhooks/instagram/*) and, included from api_v1.py, the API-key routes (/api/v1/publish/*).

Every path sits under a prefix the edge already carries and the security middleware already covers: state-changing
/api/* calls need the CSRF header; /webhooks/* are CSRF-exempt and verify Meta's signature instead.
"""
from __future__ import annotations

import base64
import hashlib
import re
import hmac
import json
import logging
from typing import Optional
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..auth import compat
from ..auth.deps import optional_user, require_user
from ..auth.errors import ApiError, ApiRoute
from ..auth.service import safe_next
from ..common import new_id, utcnow
from ..config import settings
from ..db import get_db
from ..models.core import User
from ..models.publish import PublishConnection, PublishDeletion
from ..templating import templates
from . import service
from . import tokens as tokens_mod
from .api_v1 import router as v1_router
from .config import publish_settings

log = logging.getLogger("saas.publish.routes")

router = APIRouter(route_class=ApiRoute)
router.include_router(v1_router)

DEFAULT_NEXT = "/app/settings#connections"


def publish_ui(request: Request) -> dict:
    """Jinja global: what the signed-in page should offer. Empty (falsy) whenever every flag is off for this user."""
    user = getattr(request.state, "user", None)
    view = service.platforms_view(user) if user is not None else {"enabled": False}
    return view if view.get("enabled") else {}


templates.env.globals["publish_ui"] = publish_ui


class PostIn(BaseModel):
    clip_id: str = Field(max_length=40)
    connection_id: str = Field(max_length=40)
    at: Optional[str] = Field(default=None, max_length=40)
    title: Optional[str] = Field(default=None, max_length=200)
    caption: Optional[str] = Field(default=None, max_length=5000)
    tags: Optional[list[str]] = Field(default=None, max_length=30)
    options: Optional[dict] = None
    mode: Optional[str] = Field(default="direct", max_length=8)


class PostPatch(BaseModel):
    at: Optional[str] = Field(default=None, max_length=40)
    title: Optional[str] = Field(default=None, max_length=200)
    caption: Optional[str] = Field(default=None, max_length=5000)
    tags: Optional[list[str]] = Field(default=None, max_length=30)
    options: Optional[dict] = None


class RetryIn(BaseModel):
    at: Optional[str] = Field(default=None, max_length=40)


def _any(user: User) -> None:
    if not service.enabled_for(user):
        raise ApiError(404, "publishing_disabled", "Posting isn't available.")


def _with(path: str, **params: str) -> str:
    base, _, frag = path.partition("#")
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}{urlencode(params)}" + (f"#{frag}" if frag else "")


def _views(db: Session, posts) -> list[dict]:
    conns = {}
    out = []
    for p in posts:
        if p.connection_id and p.connection_id not in conns:
            conns[p.connection_id] = db.get(PublishConnection, p.connection_id)
        out.append(service.post_view(p, conns.get(p.connection_id)))
    return out


# ---- connect flow (browser navigations) -------------------------------------------------------------------

@router.get("/auth/connect/{platform}/start")
def connect_start(platform: str, request: Request, next: Optional[str] = None, db: Session = Depends(get_db)):
    user = optional_user(request, db)
    if user is None:
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(f"/login?next={quote(target, safe='')}", status_code=303)
    nxt = safe_next(next, DEFAULT_NEXT)
    if not compat.rate_hit(request, "publish_connect", 20, 3600, key=f"user:{user.id}"):
        return RedirectResponse(_with(nxt, publish_error="rate_limited", platform=platform[:16]), status_code=303)
    try:
        url, state = service.start_connect(db, user, platform, nxt)
    except ApiError as exc:
        return RedirectResponse(_with(nxt, publish_error=exc.code, platform=platform[:16]), status_code=303)
    resp = RedirectResponse(url, status_code=303)
    resp.set_cookie(service.STATE_COOKIE, state, max_age=int(service.STATE_TTL.total_seconds()), httponly=True,
                    secure=settings.is_prod, samesite="lax", path="/auth/connect")
    return resp


@router.get("/auth/connect/{platform}/callback")
def connect_callback(platform: str, request: Request, code: Optional[str] = None, state: Optional[str] = None,
                     error: Optional[str] = None, db: Session = Depends(get_db)):
    row = service.find_state(db, state)
    nxt = safe_next(row.next_path if row is not None else None, DEFAULT_NEXT)
    user = optional_user(request, db)
    if user is None:
        return RedirectResponse(f"/login?next={quote(nxt, safe='')}", status_code=303)
    cookie = request.cookies.get(service.STATE_COOKIE)
    if error:
        try:
            service.consume_state(db, user, platform, state, cookie)  # burn it; the person can start again
        except ApiError:
            pass
        reason = "connect_cancelled" if error in ("access_denied", "user_denied") else "connect_failed"
        resp = RedirectResponse(_with(nxt, publish_error=reason, platform=platform[:16]), status_code=303)
    else:
        try:
            conn = service.finish_connect(db, user, platform, state=state, cookie_state=cookie, code=code)
            resp = RedirectResponse(_with(nxt, publish="connected", platform=conn.platform), status_code=303)
        except ApiError as exc:
            resp = RedirectResponse(_with(nxt, publish_error=exc.code, platform=platform[:16]), status_code=303)
    resp.delete_cookie(service.STATE_COOKIE, path="/auth/connect")
    return resp


# ---- signed-in JSON API -----------------------------------------------------------------------------------

@router.get("/api/publish/platforms")
def platforms(user: User = Depends(require_user)):
    _any(user)
    return service.platforms_view(user)


@router.get("/api/publish/connections")
def connections(platform: Optional[str] = None, user: User = Depends(require_user), db: Session = Depends(get_db)):
    _any(user)
    return {**service.platforms_view(user),
            "connections": [service.connection_view(c) for c in service.list_connections(db, user, platform)]}


@router.delete("/api/publish/connections/{conn_id}")
def disconnect(conn_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    _any(user)
    return service.disconnect(db, user, conn_id)


@router.get("/api/publish/connections/{conn_id}/creator")
def creator(conn_id: str, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    _any(user)
    compat.rate_limit(request, "publish_creator", 30, 60, key=f"user:{user.id}")
    return {"creator": service.creator_info(db, user, conn_id)}


@router.get("/api/publish/clips/{clip_id}")
def clip_publish(clip_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    _any(user)
    return service.clip_view(db, user, clip_id)


@router.get("/api/publish/posts")
def list_posts(clip_id: Optional[str] = None, status: Optional[str] = None, limit: int = 50,
               before: Optional[str] = None, user: User = Depends(require_user), db: Session = Depends(get_db)):
    _any(user)
    rows = service.list_posts(db, user, clip_id=clip_id, status=status, limit=limit, before=before)
    return {"posts": _views(db, rows), "next": rows[-1].id if len(rows) == max(1, min(limit, 200)) else None}


@router.post("/api/publish/posts", status_code=201)
def create_post(body: PostIn, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    _any(user)
    compat.rate_limit(request, "publish_post", 60, 3600, key=f"user:{user.id}")
    if user.email_verified_at is None:
        raise ApiError(403, "email_unverified", "Confirm your email address first.")
    post = service.create_post(db, user, clip_id=body.clip_id, connection_id=body.connection_id, at=body.at,
                               title=body.title, caption=body.caption, tags=body.tags, options=body.options,
                               mode=body.mode or "direct", via="web")
    return _views(db, [post])[0]


@router.get("/api/publish/posts/{post_id}")
def get_post(post_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    _any(user)
    return _views(db, [service.get_post(db, user, post_id)])[0]


@router.patch("/api/publish/posts/{post_id}")
def patch_post(post_id: str, body: PostPatch, user: User = Depends(require_user), db: Session = Depends(get_db)):
    _any(user)
    post = service.update_post(db, user, post_id, at=body.at, title=body.title, caption=body.caption, tags=body.tags,
                               options=body.options, at_given="at" in body.model_fields_set)
    return _views(db, [post])[0]


@router.post("/api/publish/posts/{post_id}/cancel")
def cancel_post(post_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    _any(user)
    return _views(db, [service.cancel_post(db, user, post_id)])[0]


@router.post("/api/publish/posts/{post_id}/retry")
def retry_post(post_id: str, body: Optional[RetryIn] = None, user: User = Depends(require_user),
               db: Session = Depends(get_db)):
    _any(user)
    return _views(db, [service.retry_post(db, user, post_id, at=body.at if body else None)])[0]


# ---- Meta's callbacks for Instagram Login -----------------------------------------------------------------

def _b64(seg: str) -> bytes:
    return base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4))


def parse_signed_request(raw: Optional[str]) -> Optional[dict]:
    """Meta's signed_request: base64url(HMAC-SHA256(payload, app secret)) "." base64url(JSON payload)."""
    secret = publish_settings.instagram_app_secret
    if not raw or not secret or "." not in raw or len(raw) > 4096:
        return None
    sig_seg, payload_seg = raw.split(".", 1)
    try:
        sig = _b64(sig_seg)
        payload = json.loads(_b64(payload_seg).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    expected = hmac.new(secret.encode("utf-8"), payload_seg.encode("ascii"), hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected) or not isinstance(payload, dict):
        return None
    if str(payload.get("algorithm", "")).upper() != "HMAC-SHA256":
        return None
    return payload


def _ig_connections(db: Session, ig_user_id: str) -> list[PublishConnection]:
    rows = (db.query(PublishConnection)
            .filter(PublishConnection.platform == "instagram", PublishConnection.status != "revoked").all())
    # Meta's signed_request names the user by an id we may hold as the professional account id, the app-scoped id
    # from /me, or the id the token exchange returned: match any of them.
    return [c for c in rows if ig_user_id in (c.account_id, str((c.meta or {}).get("app_user_id") or ""),
                                              str((c.meta or {}).get("token_user_id") or ""))]


async def _signed(request: Request) -> Optional[dict]:
    compat.rate_limit(request, "publish_meta_webhook", 120, 60)
    form = await request.form()
    raw = form.get("signed_request")
    return parse_signed_request(raw if isinstance(raw, str) else None)


@router.post("/webhooks/instagram/deauthorize")
async def instagram_deauthorize(request: Request, db: Session = Depends(get_db)):
    payload = await _signed(request)
    if payload is None or not payload.get("user_id"):
        raise ApiError(400, "invalid_signed_request", "Bad signed_request.")
    n = 0
    for conn in _ig_connections(db, str(payload["user_id"])):
        service.forget_connection(db, conn, revoke=False, reason="deauthorized",
                                  message="Instagram access was removed.")
        n += 1
    db.commit()
    log.info("instagram deauthorize: %d connection(s) revoked", n)
    return {"ok": True}


@router.post("/webhooks/instagram/data-deletion")
async def instagram_data_deletion(request: Request, db: Session = Depends(get_db)):
    payload = await _signed(request)
    if payload is None or not payload.get("user_id"):
        raise ApiError(400, "invalid_signed_request", "Bad signed_request.")
    ig_id = str(payload["user_id"])
    n = 0
    for conn in _ig_connections(db, ig_id):
        service.forget_connection(db, conn, revoke=False, reason="data_deleted",
                                  message="Instagram data deleted on request.")
        n += 1
    code = new_id("del")[:20]
    db.add(PublishDeletion(code=code, platform="instagram", account_hash=hashlib.sha256(ig_id.encode()).hexdigest(),
                           connections_removed=n))
    db.commit()
    url = settings.public_url.rstrip("/") + f"/webhooks/instagram/deletion/{code}"
    return JSONResponse({"url": url, "confirmation_code": code})


# ---- TikTok's webhook -------------------------------------------------------------------------------------

def tiktok_signature_ok(raw: bytes, header: Optional[str], *, now: Optional[float] = None) -> bool:
    """`TikTok-Signature: t=<unix>,s=<hex HMAC-SHA256 of "<t>.<raw body>" keyed with the client secret>`."""
    import time

    secret = publish_settings.tiktok_client_secret
    if not secret or not header or len(header) > 400:
        return False
    parts = dict(p.strip().split("=", 1) for p in header.split(",") if "=" in p)
    t, s = parts.get("t", ""), parts.get("s", "")
    if not re.fullmatch(r"[0-9]{1,12}", t) or not re.fullmatch(r"[0-9a-fA-F]{64}", s):
        return False
    if abs((now or time.time()) - int(t)) > 3600:
        return False
    expected = hmac.new(secret.encode("utf-8"), t.encode("ascii") + b"." + raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, s.lower())


@router.post("/webhooks/tiktok")
async def tiktok_webhook(request: Request, db: Session = Depends(get_db)):
    compat.rate_limit(request, "publish_tiktok_webhook", 300, 60)
    raw = await request.body()
    if len(raw) > 64 * 1024 or not tiktok_signature_ok(raw, request.headers.get("tiktok-signature")):
        raise ApiError(400, "invalid_signature", "Bad signature.")
    try:
        event = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "invalid_payload", "Bad payload.")
    n = 0
    if isinstance(event, dict) and event.get("event") == "authorization.removed" and event.get("user_openid"):
        rows = (db.query(PublishConnection)
                .filter(PublishConnection.platform == "tiktok", PublishConnection.status != "revoked",
                        PublishConnection.account_id == str(event["user_openid"])[:128]).all())
        for conn in rows:  # TikTok has already revoked the token
            service.forget_connection(db, conn, revoke=False, reason="deauthorized", message="TikTok access was removed.")
            n += 1
        db.commit()
    return {"ok": True, "forgotten": n}


@router.get("/webhooks/instagram/deletion/{code}")
def instagram_deletion_status(code: str, request: Request, db: Session = Depends(get_db)):
    """The page Meta links a person to after a data-deletion request: its status in words, with the code."""
    from ..web.app_pages import _auth_page
    from ..web.routes import site_url

    compat.rate_limit(request, "publish_deletion_status", 60, 60)
    row = db.query(PublishDeletion).filter(PublishDeletion.code == code[:40]).one_or_none()
    if row is None:
        raise ApiError(404, "not_found", "No deletion request with that code.")
    problem = {"code": "instagram_deletion", "kicker": "Data deletion", "title": "Your Instagram data is deleted.",
               "message": f"{settings.brand_name} deleted the Instagram data it held for this account: the access "
                          "token, the account name and picture, and any posts still waiting to go out.",
               "detail": f"Confirmation code {row.code}, requested {row.created_at:%d %B %Y}.", "retry": "",
               "links": [{"href": f"{site_url()}/privacy#connected", "label": "Privacy policy",
                          "track": "privacy"}]}
    return _auth_page(request, "auth/error.html", "deletion", problem=problem)
