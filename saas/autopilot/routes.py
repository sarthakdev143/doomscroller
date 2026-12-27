"""Autopilot for the app (/api/autopilot, session + CSRF) and for code (/api/v1/autopilot, API keys: `jobs:read` to
read, `jobs:write` and `publish:write` to change). docs/saas/CONTRACT.md, "Autopilot". Both surfaces call
saas.autopilot.service, so the app, the API and MCP validate the same way.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from ..auth import compat
from ..auth.deps import ApiPrincipal, require_api_key, require_user, require_verified_user
from ..auth.errors import ApiRoute
from ..billing.service import server_country
from ..db import get_db
from ..models.core import User
from . import service
from .service import ChannelIn, ChannelPatch, ItemPatch

router = APIRouter(route_class=ApiRoute)
# Autopilot posts publicly by itself, so changing it needs the opt-in posting scope too (saas/auth/keys.py).
WRITE = ("jobs:write", "publish:write")
v1_router = APIRouter(prefix="/api/v1", route_class=ApiRoute)


def _create(db: Session, user: User, body: ChannelIn, request: Request) -> dict:
    compat.rate_limit(request, "autopilot_channel", 20, 3600, key=f"user:{user.id}")  # each looks the channel up
    return service.channel_view(db, service.create_channel(db, user, body))


def _item(db: Session, user: User, item) -> dict:
    from ..models.jobs import Clip

    return service.item_view(item, db.get(Clip, item.clip_id), service.posting_state(db, user)["on"])


@router.get("/api/autopilot")
def overview(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return service.overview(db, user, server_country(request))


@router.post("/api/autopilot/channels", status_code=201)
def create_channel(body: ChannelIn, request: Request, user: User = Depends(require_verified_user),
                   db: Session = Depends(get_db)):
    return _create(db, user, body, request)


@router.patch("/api/autopilot/channels/{channel_id}")
def update_channel(channel_id: str, body: ChannelPatch, user: User = Depends(require_verified_user),
                   db: Session = Depends(get_db)):
    return service.channel_view(db, service.update_channel(db, user, channel_id, body))


@router.delete("/api/autopilot/channels/{channel_id}")
def delete_channel(channel_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    service.delete_channel(db, user, channel_id)
    return {"ok": True}


@router.get("/api/autopilot/queue")
def queue(channel_id: Optional[str] = None, limit: int = Query(default=100, ge=1, le=200),
          user: User = Depends(require_user), db: Session = Depends(get_db)):
    return service.queue(db, user, channel_row_id=channel_id, limit=limit)


@router.patch("/api/autopilot/queue/{item_id}")
def edit_item(item_id: str, body: ItemPatch, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return _item(db, user, service.edit_item(db, user, item_id, body))


@router.post("/api/autopilot/queue/{item_id}/skip")
def skip_item(item_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return _item(db, user, service.skip_item(db, user, item_id))


@router.post("/api/autopilot/queue/{item_id}/post-now")
def post_now(item_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return _item(db, user, service.post_now(db, user, item_id))


# ---- /api/v1 ----------------------------------------------------------------------------------------------------

# #64 (kept): Autopilot reads stay on jobs:read (their own channel names and queue titles, like jobs/clips);
# clip links need a session cookie, and tightening to an opt-in scope would break default keys already issued.
@v1_router.get("/autopilot")
def v1_overview(request: Request, p: ApiPrincipal = Depends(require_api_key("jobs:read")),
                db: Session = Depends(get_db)):
    return service.overview(db, p.user, server_country(request))


@v1_router.post("/autopilot/channels", status_code=201)
def v1_create_channel(body: ChannelIn, request: Request, p: ApiPrincipal = Depends(require_api_key(*WRITE)),
                      db: Session = Depends(get_db)):
    return _create(db, p.user, body, request)


@v1_router.patch("/autopilot/channels/{channel_id}")
def v1_update_channel(channel_id: str, body: ChannelPatch, p: ApiPrincipal = Depends(require_api_key(*WRITE)),
                      db: Session = Depends(get_db)):
    return service.channel_view(db, service.update_channel(db, p.user, channel_id, body))


@v1_router.get("/autopilot/queue")
def v1_queue(channel_id: Optional[str] = None, limit: int = Query(default=100, ge=1, le=200),
             p: ApiPrincipal = Depends(require_api_key("jobs:read")), db: Session = Depends(get_db)):
    return service.queue(db, p.user, channel_row_id=channel_id, limit=limit)
