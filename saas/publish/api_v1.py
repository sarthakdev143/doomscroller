"""/api/v1/publish/*: posting for API keys. Opt-in scopes `publish:read` / `publish:write`, never in a key's default
set, because a post is public and can't be called back.

Accounts are connected in the browser only (each platform's consent screen); a key can list them, queue a clip to
one, follow it and cancel it. TikTok from a program always goes to the creator's TikTok inbox (`mode: inbox`),
where they finish in TikTok's own app: TikTok's direct-post rules require our posting screen in front of a person.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..auth import compat
from ..auth.deps import ApiPrincipal, require_api_key
from ..auth.errors import ApiError, ApiRoute
from ..db import get_db
from ..models.publish import PublishConnection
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
def list_posts(clip_id: Optional[str] = None, status: Optional[str] = None, limit: int = 50,
               before: Optional[str] = None, p: ApiPrincipal = Depends(require_api_key("publish:read")),
               db: Session = Depends(get_db)):
    _any(p)
    rows = service.list_posts(db, p.user, clip_id=clip_id, status=status, limit=limit, before=before)
    return {"posts": [_view(db, r) for r in rows], "next": rows[-1].id if len(rows) == max(1, min(limit, 200)) else None}


@router.post("/posts", status_code=201)
def create_post(body: PostIn, request: Request, p: ApiPrincipal = Depends(require_api_key("publish:write")),
                db: Session = Depends(get_db)):
    _any(p)
    compat.rate_limit(request, "publish_post", 60, 3600, key=f"user:{p.user_id}")
    post = service.create_post(db, p.user, clip_id=body.clip_id, connection_id=body.account_id, at=body.at,
                               title=body.title, caption=body.caption, tags=body.tags, options=body.options,
                               mode="inbox", via="api")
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
