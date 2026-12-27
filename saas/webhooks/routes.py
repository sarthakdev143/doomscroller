"""Webhook endpoints, managed from the app (/api/webhooks, session + CSRF) and from code (/api/v1/webhooks, API keys
with the opt-in `webhooks:read` / `webhooks:write` scopes). docs/saas/CONTRACT.md, "Webhooks".

Both surfaces share one implementation below, so the app and the API can never disagree.
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..auth import compat
from ..auth import keys as keys_mod
from ..auth.deps import ApiPrincipal, require_api_key, require_user, require_verified_user
from ..auth.errors import ApiError, ApiRoute
from ..common import client_ip, new_id
from ..db import get_db
from ..models.core import User
from ..models.webhooks import DELIVERY_STATUSES, OutboundEvent, WebhookDelivery
from . import dispatcher, service
from .config import webhook_settings

router = APIRouter(route_class=ApiRoute)
v1_router = APIRouter(prefix="/api/v1", route_class=ApiRoute)


class EndpointIn(BaseModel):
    model_config = {"extra": "forbid"}

    url: str = Field(max_length=2000)
    description: Optional[str] = Field(default=None, max_length=200)
    events: Optional[list[str]] = Field(default=None, max_length=20)


class EndpointPatch(BaseModel):
    model_config = {"extra": "forbid"}

    url: Optional[str] = Field(default=None, max_length=2000)
    description: Optional[str] = Field(default=None, max_length=200)
    events: Optional[list[str]] = Field(default=None, max_length=20)
    enabled: Optional[bool] = None


class RotateIn(BaseModel):
    model_config = {"extra": "forbid"}

    expire_previous_after_hours: float = Field(default=24, ge=0, le=service.MAX_ROTATION_OVERLAP_HOURS)


class TestIn(BaseModel):
    model_config = {"extra": "forbid"}

    type: str = Field(default="job.completed", max_length=32)


# ---- shared implementation ----------------------------------------------------------------------------------------

def _plan_check(db: Session, user: User) -> None:
    if not keys_mod.plan_allows_api(db, user):
        raise ApiError(403, "plan_required", "Webhooks come with the API, on any paid plan.")


def _catalog() -> dict:
    return {"events": [{"type": t, "description": d} for t, d in service.EVENT_TYPES.items()],
            "default_events": list(service.DEFAULT_EVENTS),
            "signature": {"header": service.SIGNATURE_HEADER, "scheme": "v1", "tolerance_s": service.TOLERANCE_S},
            "limits": {"max_endpoints": webhook_settings.max_endpoints_per_user,
                       "max_attempts": webhook_settings.max_attempts,
                       "retry_delays_s": webhook_settings.retry_delays,
                       "disable_after_failures": webhook_settings.disable_after_failures,
                       "credits_low_threshold": webhook_settings.credits_low_threshold,
                       "timeout_s": webhook_settings.timeout_s}}


def do_list(db: Session, user: User) -> dict:
    rows = service.list_endpoints(db, user.id)
    return {"endpoints": [service.endpoint_view(e) for e in rows], "api_enabled": keys_mod.plan_allows_api(db, user),
            "disabled": sum(1 for e in rows if e.status != "active"), **_catalog()}


def do_create(db: Session, user: User, body: EndpointIn, request: Request) -> dict:
    compat.rate_limit(request, "webhook_create", webhook_settings.create_per_hour, 3600, key=f"user:{user.id}")
    _plan_check(db, user)
    endpoint, secret = service.create_endpoint(db, user, body.url, description=body.description, events=body.events)
    # Reviewer MEDIUM #6: log BEFORE commit (or with commit=True) — after commit the event
    # rode an uncommitted session that get_db closed without persisting.
    compat.log_event(db, "webhook_endpoint_created", "info", ip=client_ip(request), user_id=user.id,
                     detail={"endpoint": endpoint.id})
    db.commit()
    return {"endpoint": service.endpoint_view(endpoint), "secret": secret}


def do_patch(db: Session, user: User, endpoint_id: str, body: EndpointPatch) -> dict:
    if body.enabled is True or body.url is not None:
        _plan_check(db, user)
    endpoint = service.update_endpoint(db, user, endpoint_id, url=body.url, description=body.description,
                                       events=body.events, enabled=body.enabled)
    db.commit()
    return {"endpoint": service.endpoint_view(endpoint)}


def do_delete(db: Session, user: User, endpoint_id: str) -> dict:
    service.delete_endpoint(db, user, endpoint_id)
    db.commit()
    return {"ok": True}


def do_rotate(db: Session, user: User, endpoint_id: str, body: RotateIn, request: Request) -> dict:
    compat.rate_limit(request, "webhook_rotate", 10, 3600, key=f"user:{user.id}")
    endpoint, secret = service.rotate_secret(db, user, endpoint_id, overlap_hours=body.expire_previous_after_hours)
    compat.log_event(db, "webhook_secret_rotated", "info", ip=client_ip(request), user_id=user.id,
                     detail={"endpoint": endpoint.id})
    db.commit()
    return {"endpoint": service.endpoint_view(endpoint), "secret": secret}


def _delivery_out(db: Session, delivery_id: str) -> dict:
    db.expire_all()
    delivery = db.get(WebhookDelivery, delivery_id)
    event = db.get(OutboundEvent, delivery.event_id) if delivery else None
    return service.delivery_view(delivery, event)


def do_test(db: Session, user: User, endpoint_id: str, body: TestIn, request: Request) -> dict:
    if body.type not in service.EVENT_TYPES:
        raise ApiError(400, "invalid_events", f"Unknown event type: {body.type}.", allowed=list(service.EVENT_TYPES))
    compat.rate_limit(request, "webhook_test", webhook_settings.tests_per_10_minutes, 600, key=f"user:{user.id}")
    _plan_check(db, user)
    endpoint = service.get_endpoint(db, user.id, endpoint_id)
    event = service.record_event(db, user.id, body.type, f"test:{new_id()}", data=service.sample_data(body.type),
                                 test=True, endpoints=[endpoint])
    delivery = db.query(WebhookDelivery).filter(WebhookDelivery.event_id == event.id).one()
    db.commit()
    dispatcher.deliver_now(db, delivery.id)  # one attempt, now, in this request: the page shows the answer
    return {"delivery": _delivery_out(db, delivery.id)}


def do_deliveries(db: Session, user: User, endpoint_id: str, limit: int, before: Optional[str],
                  status: Optional[str]) -> dict:
    rows = service.list_deliveries(db, user.id, endpoint_id, limit=limit, before=before, status=status)
    return {"deliveries": [service.delivery_view(d, e) for d, e in rows],
            "next": rows[-1][0].id if len(rows) == max(1, min(int(limit), 100)) else None}


def do_redeliver(db: Session, user: User, endpoint_id: str, delivery_id: str, request: Request) -> dict:
    compat.rate_limit(request, "webhook_test", webhook_settings.tests_per_10_minutes, 600, key=f"user:{user.id}")
    _plan_check(db, user)
    delivery = service.redeliver(db, user.id, endpoint_id, delivery_id)
    db.commit()
    dispatcher.deliver_now(db, delivery.id)
    return {"delivery": _delivery_out(db, delivery.id)}


# ---- the app (session cookie; CSRF on writes) ----------------------------------------------------------------------

@router.get("/api/webhooks")
def list_endpoints(user: User = Depends(require_user), db: Session = Depends(get_db)):
    return do_list(db, user)


@router.post("/api/webhooks", status_code=201)
def create_endpoint(body: EndpointIn, request: Request, user: User = Depends(require_verified_user),
                    db: Session = Depends(get_db)):
    return do_create(db, user, body, request)


@router.get("/api/webhooks/{endpoint_id}")
def get_endpoint(endpoint_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return {"endpoint": service.endpoint_view(service.get_endpoint(db, user.id, endpoint_id))}


@router.patch("/api/webhooks/{endpoint_id}")
def patch_endpoint(endpoint_id: str, body: EndpointPatch, user: User = Depends(require_verified_user),
                   db: Session = Depends(get_db)):
    return do_patch(db, user, endpoint_id, body)


@router.delete("/api/webhooks/{endpoint_id}")
def delete_endpoint(endpoint_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return do_delete(db, user, endpoint_id)


@router.post("/api/webhooks/{endpoint_id}/rotate")
def rotate_secret(endpoint_id: str, request: Request, body: Optional[RotateIn] = None,
                  user: User = Depends(require_verified_user), db: Session = Depends(get_db)):
    return do_rotate(db, user, endpoint_id, body or RotateIn(), request)


@router.post("/api/webhooks/{endpoint_id}/test")
def send_test(endpoint_id: str, request: Request, body: Optional[TestIn] = None,
              user: User = Depends(require_verified_user), db: Session = Depends(get_db)):
    return do_test(db, user, endpoint_id, body or TestIn(), request)


@router.get("/api/webhooks/{endpoint_id}/deliveries")
def list_deliveries(endpoint_id: str, limit: int = 20, before: Optional[str] = None, status: Optional[str] = None,
                    user: User = Depends(require_user), db: Session = Depends(get_db)):
    return do_deliveries(db, user, endpoint_id, limit, before, status)


@router.post("/api/webhooks/{endpoint_id}/deliveries/{delivery_id}/resend")
def resend_delivery(endpoint_id: str, delivery_id: str, request: Request, user: User = Depends(require_verified_user),
                    db: Session = Depends(get_db)):
    return do_redeliver(db, user, endpoint_id, delivery_id, request)


# ---- the API (Bearer keys) ---------------------------------------------------------------------------------------

@v1_router.get("/webhooks")
def v1_list(p: ApiPrincipal = Depends(require_api_key("webhooks:read")), db: Session = Depends(get_db)):
    return do_list(db, p.user)


@v1_router.post("/webhooks", status_code=201)
def v1_create(body: EndpointIn, request: Request, p: ApiPrincipal = Depends(require_api_key("webhooks:write")),
              db: Session = Depends(get_db)):
    return do_create(db, p.user, body, request)


@v1_router.get("/webhooks/{endpoint_id}")
def v1_get(endpoint_id: str, p: ApiPrincipal = Depends(require_api_key("webhooks:read")),
           db: Session = Depends(get_db)):
    return {"endpoint": service.endpoint_view(service.get_endpoint(db, p.user_id, endpoint_id))}


@v1_router.patch("/webhooks/{endpoint_id}")
def v1_patch(endpoint_id: str, body: EndpointPatch, p: ApiPrincipal = Depends(require_api_key("webhooks:write")),
             db: Session = Depends(get_db)):
    return do_patch(db, p.user, endpoint_id, body)


@v1_router.delete("/webhooks/{endpoint_id}")
def v1_delete(endpoint_id: str, p: ApiPrincipal = Depends(require_api_key("webhooks:write")),
              db: Session = Depends(get_db)):
    return do_delete(db, p.user, endpoint_id)


@v1_router.post("/webhooks/{endpoint_id}/rotate")
def v1_rotate(endpoint_id: str, request: Request, body: Optional[RotateIn] = None,
              p: ApiPrincipal = Depends(require_api_key("webhooks:write")), db: Session = Depends(get_db)):
    return do_rotate(db, p.user, endpoint_id, body or RotateIn(), request)


@v1_router.post("/webhooks/{endpoint_id}/test")
def v1_test(endpoint_id: str, request: Request, body: Optional[TestIn] = None,
            p: ApiPrincipal = Depends(require_api_key("webhooks:write")), db: Session = Depends(get_db)):
    return do_test(db, p.user, endpoint_id, body or TestIn(), request)


@v1_router.get("/webhooks/{endpoint_id}/deliveries")
def v1_deliveries(endpoint_id: str, limit: int = Query(default=20, ge=1, le=100), before: Optional[str] = None,
                  status: Optional[Literal[DELIVERY_STATUSES]] = None,
                  p: ApiPrincipal = Depends(require_api_key("webhooks:read")), db: Session = Depends(get_db)):
    return do_deliveries(db, p.user, endpoint_id, limit, before, status)


@v1_router.post("/webhooks/{endpoint_id}/deliveries/{delivery_id}/resend")
def v1_resend(endpoint_id: str, delivery_id: str, request: Request,
              p: ApiPrincipal = Depends(require_api_key("webhooks:write")), db: Session = Depends(get_db)):
    return do_redeliver(db, p.user, endpoint_id, delivery_id, request)


router.include_router(v1_router)
