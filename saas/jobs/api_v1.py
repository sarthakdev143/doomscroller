"""Public API v1: Bearer API keys (`Authorization: Bearer dsk_live_...`), scoped, rate-limited per key.

Mirrors the web API for jobs, clips and balance. File links are short-lived signed URLs, so scripts
and AI clients can download without holding a session or sending the key to a CDN. Uploads (one request, or in
parts for big files) are in chunked.py, under this same prefix.
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from ..auth import compat
from ..auth.deps import ApiPrincipal, require_api_key
from ..auth.errors import ApiRoute
from ..billing import catalog, ledger
from ..config import settings
from ..db import get_db
from ..models.jobs import JOB_STATUSES
from . import service, storage

router = APIRouter(prefix="/api/v1", route_class=ApiRoute)


class EstimateIn(BaseModel):
    model_config = {"extra": "forbid"}

    url: Optional[str] = Field(default=None, max_length=2000)
    clips: service.ClipCount = 3  # a number of Shorts, or "auto": as many as the video holds
    max_clip_seconds: int = Field(default=60, ge=15, le=90)
    output: Literal["shorts", "highlights", "motion"] = "shorts"
    minutes: Optional[Literal[3, 5, 10]] = None  # highlights only
    seconds: Optional[Literal[tuple(service.motion_script.SIZES)]] = None  # a video from a prompt: about how long
    urls: Optional[list[str]] = Field(default=None, min_length=1, max_length=service.MAX_HIGHLIGHT_LINKS)

    @model_validator(mode="after")
    def _one_source(self):
        if self.output == "motion":
            if self.url or self.urls:
                raise ValueError('a video from a prompt (output "motion") has no url')
        elif bool(self.url) == bool(self.urls) or (self.urls and self.output != "highlights"):
            raise ValueError('send url, or urls with output "highlights"')
        return self

    def estimate(self, db: Session, user) -> dict:
        if self.output == "motion":
            return service.estimate_motion(db, user, self.seconds or 45)
        return service.estimate_url(db, user, self.url, clips=self.clips, max_clip_seconds=self.max_clip_seconds,
                                    output=self.output, minutes=self.minutes, urls=self.urls)


class ScriptIn(BaseModel):
    """A motion job's script as the customer edited it: every beat once (by id), and the on-screen heading."""
    model_config = {"extra": "forbid"}

    beats: list[dict] = Field(min_length=1, max_length=40)
    heading: Optional[dict[str, str]] = None


class RewriteIn(BaseModel):
    model_config = {"extra": "forbid"}

    beat: str = Field(min_length=1, max_length=20)


class ConfirmIn(BaseModel):
    model_config = {"extra": "forbid"}

    accept_flags: bool = False  # the customer saw the facts the check flagged and renders them as they stand


class JobIn(BaseModel):
    model_config = {"extra": "forbid"}

    source_url: Optional[str] = Field(default=None, max_length=2000)
    upload_id: Optional[str] = Field(default=None, max_length=40)  # POST /api/v1/uploads or .../sessions/{id}/complete
    # Several links make one highlights video (options.output "highlights").
    source_urls: Optional[list[str]] = Field(default=None, min_length=1, max_length=service.MAX_HIGHLIGHT_LINKS)
    options: Optional[dict] = None


class ClipPatch(BaseModel):
    model_config = {"extra": "forbid"}

    title: Optional[str] = Field(default=None, max_length=200)
    description: Optional[str] = Field(default=None, max_length=5000)
    hashtags: Optional[list[str]] = Field(default=None, max_length=30)


@router.get("/balance")
def balance(p: ApiPrincipal = Depends(require_api_key("billing:read")), db: Session = Depends(get_db)):
    plan = catalog.plan_for_user(db, p.user)
    return {"balance": ledger.balance(db, p.user_id), "plan": plan.slug if plan else p.user.plan_slug,
            "unit": "1 credit = 1 minute of source video"}


@router.post("/estimate")
def estimate(body: EstimateIn, request: Request, p: ApiPrincipal = Depends(require_api_key("jobs:read")),
             db: Session = Depends(get_db)):
    # #62 (kept): estimates stay on jobs:read -- read-only, free and called before creates; the shared per-user
    # api_estimate_per_hour cap, 4 probe slots and SSRF/netguard guard bound a read key's probe blast radius.
    compat.rate_limit(request, "estimate", settings.api_estimate_per_hour, 3600, key=f"user:{p.user_id}")
    return body.estimate(db, p.user)


@router.post("/jobs", status_code=201)
def create_job(body: JobIn, request: Request, p: ApiPrincipal = Depends(require_api_key("jobs:write")),
               db: Session = Depends(get_db)):
    compat.rate_limit(request, "job_create", 30, 3600, key=f"user:{p.user_id}")
    from .routes import _idempotency_key  # shared header parsing (B-S3)

    job = service.create_job(db, p.user, source_url=body.source_url, upload_id=body.upload_id, options=body.options,
                             source_urls=body.source_urls, via="api", api_key_id=p.key.id,
                             idempotency_key=_idempotency_key(request))
    return service.job_view(db, job, signed=True, include_clips=p.has("clips:read"))


@router.get("/jobs")
def list_jobs(status: Optional[Literal[JOB_STATUSES]] = None, kind: Literal["clip", "rerender", "all"] = "clip",
              limit: int = Query(default=20, ge=1, le=100),
              before: Optional[str] = None, p: ApiPrincipal = Depends(require_api_key("jobs:read")),
              db: Session = Depends(get_db)):
    rows = service.list_jobs(db, p.user_id, status=status, limit=limit + 1, before=before,
                             kind=None if kind == "all" else kind)
    has_more = len(rows) > limit
    rows = rows[:limit]
    return {"jobs": [service.job_view(db, j, include_clips=False) for j in rows],
            "next": rows[-1].id if has_more else None}


@router.get("/jobs/{job_id}")
def get_job(job_id: str, p: ApiPrincipal = Depends(require_api_key("jobs:read")), db: Session = Depends(get_db)):
    # Clips come with signed download links, so they need clips:read like /clips does, not just jobs:read.
    return service.job_view(db, service.get_job(db, p.user_id, job_id), signed=True, include_clips=p.has("clips:read"))


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, p: ApiPrincipal = Depends(require_api_key("jobs:write")), db: Session = Depends(get_db)):
    return service.job_view(db, service.cancel_job(db, p.user_id, job_id), signed=True,
                            include_clips=p.has("clips:read"))


# ---- Prompt to video: the script review (docs/saas/motion-product.md) ----------------------------------------------
# Switched off (SAAS_MOTION_ENABLED), these answer 404 not_found like an unknown route.
_MOTION = [Depends(service.require_motion)]


@router.get("/jobs/{job_id}/script", dependencies=_MOTION)
def get_script(job_id: str, p: ApiPrincipal = Depends(require_api_key("jobs:read")), db: Session = Depends(get_db)):
    return service.get_script(db, p.user_id, job_id)


@router.put("/jobs/{job_id}/script", dependencies=_MOTION)
def put_script(job_id: str, body: ScriptIn, p: ApiPrincipal = Depends(require_api_key("jobs:write")),
               db: Session = Depends(get_db)):
    return service.update_script(db, p.user_id, job_id, beats=body.beats, heading=body.heading)


@router.post("/jobs/{job_id}/script/rewrite", dependencies=_MOTION)
def rewrite_beat(job_id: str, body: RewriteIn, p: ApiPrincipal = Depends(require_api_key("jobs:write")),
                 db: Session = Depends(get_db)):
    return service.job_view(db, service.rewrite_beat(db, p.user_id, job_id, body.beat), signed=True,
                            include_clips=False)


@router.post("/jobs/{job_id}/confirm", dependencies=_MOTION)
def confirm(job_id: str, body: ConfirmIn, p: ApiPrincipal = Depends(require_api_key("jobs:write")),
            db: Session = Depends(get_db)):
    return service.job_view(db, service.confirm_script(db, p.user_id, job_id, accept_flags=body.accept_flags),
                            signed=True, include_clips=False)


@router.post("/jobs/{job_id}/remake", status_code=201, dependencies=_MOTION)
def remake(job_id: str, request: Request, p: ApiPrincipal = Depends(require_api_key("jobs:write")),
           db: Session = Depends(get_db)):
    compat.rate_limit(request, "job_create", 30, 3600, key=f"user:{p.user_id}")
    from .routes import _idempotency_key

    return service.job_view(db, service.remake_motion(db, p.user, job_id, via="api", api_key_id=p.key.id,
                                                      idempotency_key=_idempotency_key(request)),
                            signed=True, include_clips=False)


@router.get("/clips")
def list_clips(job_id: Optional[str] = None, limit: int = Query(default=50, ge=1, le=200),
               before: Optional[str] = None, p: ApiPrincipal = Depends(require_api_key("clips:read")),
               db: Session = Depends(get_db)):
    rows = service.list_clips(db, p.user_id, job_id=job_id, limit=limit + 1, before=before)
    has_more = len(rows) > limit
    rows = rows[:limit]
    return {"clips": [service.clip_view(c, signed=True) for c in rows],
            "next": rows[-1].id if has_more else None}


@router.get("/clips/{clip_id}")
def get_clip(clip_id: str, p: ApiPrincipal = Depends(require_api_key("clips:read")), db: Session = Depends(get_db)):
    return service.clip_view(service.get_clip(db, p.user_id, clip_id), signed=True)


@router.get("/clips/{clip_id}/links")
def clip_links(clip_id: str, p: ApiPrincipal = Depends(require_api_key("clips:read")), db: Session = Depends(get_db)):
    clip = service.get_clip(db, p.user_id, clip_id)
    video, exp = storage.signed_file_url(clip.id, "video")
    download, _ = storage.signed_file_url(clip.id, "download")
    thumb, _ = storage.signed_file_url(clip.id, "thumbnail")
    return {"clip_id": clip.id, "video_url": video, "download_url": download, "thumbnail_url": thumb,
            "expires_at": exp}


@router.get("/clips/{clip_id}/package")
def clip_package(clip_id: str, tz: Optional[str] = None, p: ApiPrincipal = Depends(require_api_key("clips:read")),
                 db: Session = Depends(get_db)):
    from . import package

    return package.build(service.get_clip(db, p.user_id, clip_id), tz or p.user.timezone, signed=True)


@router.patch("/clips/{clip_id}")
def patch_clip(clip_id: str, body: ClipPatch, p: ApiPrincipal = Depends(require_api_key("clips:write")),
               db: Session = Depends(get_db)):
    clip = service.update_clip(db, p.user_id, clip_id, title=body.title, description=body.description,
                               hashtags=body.hashtags)
    return service.clip_view(clip, signed=p.has("clips:read"))


@router.delete("/clips/{clip_id}")
def delete_clip(clip_id: str, p: ApiPrincipal = Depends(require_api_key("clips:write")), db: Session = Depends(get_db)):
    service.delete_clip(db, p.user_id, clip_id)
    return {"ok": True}
