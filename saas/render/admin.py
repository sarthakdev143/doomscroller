"""The admin's view of remote rendering: /admin/render (page) and /admin/api/render (JSON). Same guard as every
admin screen (IP allowlist, admin role, TOTP this session)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..admin import guard
from ..db import get_db
from . import status

router = APIRouter(route_class=guard.AdminRoute, dependencies=[Depends(guard.admin_user)])


@router.get("/admin/render", response_class=HTMLResponse)
def render_page(request: Request, db: Session = Depends(get_db)):
    from ..admin.routes import render

    return render(request, "render.html", {"active": "render", "r": status.snapshot(db)})


@router.get("/admin/api/render")
def render_api(db: Session = Depends(get_db)):
    return status.snapshot(db)
