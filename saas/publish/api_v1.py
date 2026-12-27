"""/api/v1/publish/*: posting for API keys. Opt-in scopes `publish:read` / `publish:write`, never in a key's default
set, because a post is public and can't be called back.

Accounts are connected in the browser only (each platform's consent screen); a key can list them, queue a clip to
one, follow it and cancel it. TikTok from a program always goes to the creator's TikTok inbox (`mode: inbox`),
where they finish in TikTok's own app: TikTok's direct-post rules require our posting screen in front of a person.
"""
from __future__ import annotations

import hashlib
import json
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import compat
from ..auth.deps import ApiPrincipal, require_api_key
from ..auth.errors import ApiError, ApiRoute
from ..db import get_db
from ..models.publish import LIVE_POST_STATUSES, POST_STATUSES, PublishConnection, PublishPost
from . import service

router = APIRouter(prefix="/api/v1/publish", route_class=ApiRoute)


class PostIn(BaseModel):
    model_config = {"extra": "forbid"}

    clip_id: str = Field(max_length=40)
    account_id: str = Field(max_length=40, description="A connected account's id from GET /api/v1/publish/accounts")
    at: Optional[str] = Field(default=None, max_length=40)
    title: Optional[str] = Field(default=None, max_length=200)
    caption: Optional[str] = Field(default=None, max_length=5000)
    tags: Optional[list[str]] = Field(default=None, max_length=30)
    options: Optional[dict] = None


def _any(p: ApiPrincipal) -> None:
    if not service.enabled_for(p.user):
        raise ApiError(404, "publishing_disabled", "Posting isn't available.")


def _view(db: Session, post) -> dict:
    conn = db.get(PublishConnection, post.connection_id) if post.connection_id else None
    return service.post_view(post, conn)


@router.get("/accounts")
def accounts(p: ApiPrincipal = Depends(require_api_key("publish:read")), db: Session = Depends(get_db)):
    _any(p)
    return {"accounts": [service.connection_view(c) for c in service.list_connections(db, p.user)],
            "platforms": service.platforms_view(p.user)["platforms"]}


@router.get("/posts")
def list_posts(clip_id: Optional[str] = None, status: Optional[Literal[POST_STATUSES]] = None,
               limit: int = Query(default=50, ge=1, le=200), before: Optional[str] = None,
               p: ApiPrincipal = Depends(require_api_key("publish:read")), db: Session = Depends(get_db)):
    _any(p)
    rows = service.list_posts(db, p.user, clip_id=clip_id, status=status, limit=limit, before=before)
    return {"posts": [_view(db, r) for r in rows], "next": rows[-1].id if len(rows) == limit else None}


def _request_fingerprint(body: PostIn) -> str:
    raw = json.dumps(body.model_dump(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


@router.post("/posts", status_code=201)
def create_post(body: PostIn, request: Request, p: ApiPrincipal = Depends(require_api_key("publish:write")),
                db: Session = Depends(get_db)):
    _any(p)
    from ..jobs.routes import _idempotency_key

    key = _idempotency_key(request)
    fingerprint = _request_fingerprint(body) if key else None
    # #217: replay before the rate limiter and create_post's caps/time checks, so a keyed retry in any state
    # (even canceled/failed, whose dedupe_key is gone) returns the original post and never 429s.
    replayed = service.replay_post(db, p.user_id, key, fingerprint)
    if replayed is not None:
        return _view(db, replayed)
    compat.rate_limit(request, "publish_post", 60, 3600, key=f"user:{p.user_id}")
    try:
        post = service.create_post(db, p.user, clip_id=body.clip_id, connection_id=body.account_id, at=body.at,
                                   title=body.title, caption=body.caption, tags=body.tags, options=body.options,
                                   mode="inbox", via="api", idempotency_key=key, request_fingerprint=fingerprint)
    except ApiError as exc:
        # A fresh key on a clip already live from a keyless create (web/MCP/legacy): answer with that post,
        # as before, instead of a conflict with no post id.
        if exc.code != "already_posted" or not key:
            raise
        post = (db.query(PublishPost)
                .filter(PublishPost.user_id == p.user_id, PublishPost.clip_id == body.clip_id,
                        PublishPost.connection_id == body.account_id, PublishPost.idempotency_key.is_(None),
                        PublishPost.status.in_(LIVE_POST_STATUSES))
                .order_by(PublishPost.created_at.desc()).first())
        if post is None:
            raise
        # #241: bind this key to the post handed back, so a retry after it leaves the live slot replays it.
        # The stored fingerprint is this request's: a later retry with a different body is a 409.
        # The live-status predicate lets a cancel/fail between the SELECT above and this UPDATE win.
        try:
            res = db.execute(update(PublishPost)
                             .where(PublishPost.id == post.id, PublishPost.idempotency_key.is_(None),
                                    PublishPost.status.in_(LIVE_POST_STATUSES))
                             .values(idempotency_key=key, request_fingerprint=fingerprint)
                             .execution_options(synchronize_session=False))
        except IntegrityError:
            db.rollback()
            res = None
        if res is not None and res.rowcount == 1:
            db.commit()
            return _view(db, post)
        if res is not None:
            db.rollback()
        # Lost a race binding the key or post: replay returns the bound post, 409s on a mismatch, or we re-raise.
        replayed = service.replay_post(db, p.user_id, key, fingerprint)
        if replayed is None:
            raise exc
        return _view(db, replayed)
    return _view(db, post)


@router.get("/posts/{post_id}")
def get_post(post_id: str, p: ApiPrincipal = Depends(require_api_key("publish:read")), db: Session = Depends(get_db)):
    _any(p)
    return _view(db, service.get_post(db, p.user, post_id))


@router.post("/posts/{post_id}/cancel")
def cancel_post(post_id: str, p: ApiPrincipal = Depends(require_api_key("publish:write")),
                db: Session = Depends(get_db)):
    _any(p)
    return _view(db, service.cancel_post(db, p.user, post_id))
