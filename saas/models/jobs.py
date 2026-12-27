"""Job tables: uploads, clip jobs and the clips they produce.

Every row carries `user_id` and every query in saas.jobs is scoped by it, so one customer can never
read another's jobs, clips or files by guessing an id (ids are opaque anyway).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, BigInteger, Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..common import new_id, utcnow
from ..db import Base
from .core import UTCDateTime

JOB_STATUSES = ("queued", "fetching", "transcribing", "selecting", "writing", "review", "rendering", "done", "failed",
                "canceled")
ACTIVE_STATUSES = ("queued", "fetching", "transcribing", "selecting", "writing", "rendering")
RUNNING_STATUSES = ("fetching", "transcribing", "selecting", "writing", "rendering")
FINAL_STATUSES = ("done", "failed", "canceled")
# A "Prompt to video" job whose script waits for the customer: it holds no credits and runs nothing until they
# confirm it (then it is queued again), so it is neither active nor final.
REVIEW_STATUS = "review"
# The stage of a queued job waiting for AI capacity (its status stays "queued"; `not_before` says when it runs again).
AI_WAIT_STAGE = "waiting_ai"
# The stage of a queued "Prompt to video" job waiting for a GitHub runner: it never renders on this machine.
RUNNER_WAIT_STAGE = "waiting_runner"


class Upload(Base):
    __tablename__ = "uploads"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("upl_"))
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    original_name: Mapped[str] = mapped_column(String(200), default="")  # sanitised, display only
    path: Mapped[str] = mapped_column(String(500))  # relative to SAAS_DATA_DIR
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)  # chunked uploads pass 2 GB (int4 on Postgres)
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    container: Mapped[str] = mapped_column(String(40), default="")
    credits: Mapped[int] = mapped_column(Integer, default=0)
    job_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("job_"))
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    stage: Mapped[str] = mapped_column(String(16), default="queued")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    kind: Mapped[str] = mapped_column(String(12), default="clip", index=True)  # clip | rerender
    clip_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True, index=True)  # rerender target
    # #65: on the first job a re-render save queues, its clip group's primary id; NULL on that save's other format
    # rows. One non-NULL row per active save lets uq_jobs_active_rerender allow several formats from one save while
    # refusing a second save for the same clip group; nullable so an existing database gains it in place.
    rerender_claim: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    # #59: the source job a remake was made from, so an Idempotency-Key replay is compared against the same source;
    # NULL for every other job.
    remake_of: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    source_kind: Mapped[str] = mapped_column(String(8))  # url | upload | clip
    source_url: Mapped[Optional[str]] = mapped_column(String(2000), nullable=True)
    upload_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    source_title: Mapped[str] = mapped_column(String(300), default="")
    source_duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    source_thumbnail: Mapped[Optional[str]] = mapped_column(String(2000), nullable=True)
    options: Mapped[dict] = mapped_column(JSON, default=dict)
    credits_reserved: Mapped[int] = mapped_column(Integer, default=0)
    credits_charged: Mapped[int] = mapped_column(Integer, default=0)
    charge_basis: Mapped[str] = mapped_column(String(8), default="source")  # source | finished
    funding: Mapped[str] = mapped_column(String(8), default="credits")  # credits | free
    shorts_reserved: Mapped[int] = mapped_column(Integer, default=0)
    shorts_charged: Mapped[int] = mapped_column(Integer, default=0)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    watermark: Mapped[bool] = mapped_column(Boolean, default=False)
    via: Mapped[str] = mapped_column(String(12), default="web")  # web | api | mcp | autopilot
    api_key_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    # B-S3 (2026-12-25 audit): client-supplied Idempotency-Key for POST /api/jobs, unique per user.
    # A retried request after a lost response returns this same job instead of double-charging.
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    worker_id: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    error_code: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    meter: Mapped[dict] = mapped_column(JSON, default=dict)  # app.clipper.metering summary (admin cost view)
    notes: Mapped[list] = mapped_column(JSON, default=list)  # customer-safe engine warnings, e.g. fewer clips
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    claimed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    # Waiting for AI capacity (stage "waiting_ai"): back in the queue, not claimed before `not_before`. `ai_wait_since`
    # is the first such wait (the job fails as ai_busy_timeout past SAAS_JOB_AI_WAIT_MAX_HOURS); `ai_waits` counts them.
    not_before: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    ai_wait_since: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    ai_waits: Mapped[int] = mapped_column(Integer, default=0)
    # A highlights job made from several links: [{url, title, duration_s, thumbnail}], in order (`source_url` is the
    # first). None for every other job.
    source_urls: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    # The "your Shorts are ready" email (saas.jobs.ready_mail): None until handled, then sending | sent | skipped | retry.
    ready_mail: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    ready_mail_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    # A "Prompt to video" job's script (options.output "motion", docs/saas/motion-product.md): {"script": the engine's
    # script JSON, "checks": {beat id: the fact-check's verdict}, "post": {title, description, hashtags}, "checked",
    # "rewrite": the beat id waiting for a rewrite, "rewrites": how many were made, "confirmed"}. None for every other
    # job, and for a motion job until its script is written.
    script: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)


Index("ix_jobs_queue", Job.status, Job.priority, Job.created_at)
Index("ix_jobs_user_created", Job.user_id, Job.created_at)
# B-S3: one job per (user, idempotency key). Partial (WHERE key IS NOT NULL) because most
# rows have no key; SQLite and Postgres both support partial unique indexes.
Index("uq_jobs_user_idempotency", Job.user_id, Job.idempotency_key, unique=True,
      sqlite_where=Job.idempotency_key.is_not(None), postgresql_where=Job.idempotency_key.is_not(None))
# #65: one active re-render save per (user, clip group), even when two requests pass the check together. Only the
# save's first job carries the group's primary id in rerender_claim (its siblings are NULL and so don't collide).
Index("uq_jobs_active_rerender", Job.user_id, Job.rerender_claim, unique=True,
      sqlite_where=(Job.kind == "rerender") & Job.status.in_(ACTIVE_STATUSES) & Job.rerender_claim.is_not(None),
      postgresql_where=(Job.kind == "rerender") & Job.status.in_(ACTIVE_STATUSES) & Job.rerender_claim.is_not(None))


class Clip(Base):
    __tablename__ = "clips"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("clp_"))
    job_id: Mapped[str] = mapped_column(String(40), ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    idx: Mapped[int] = mapped_column(Integer, default=0)
    path: Mapped[str] = mapped_column(String(500))  # relative to SAAS_DATA_DIR
    thumbnail_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    start_s: Mapped[float] = mapped_column(Float, default=0.0)
    end_s: Mapped[float] = mapped_column(Float, default=0.0)
    title: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    hashtags: Mapped[list] = mapped_column(JSON, default=list)
    score: Mapped[float] = mapped_column(Float, default=0.0)
    language: Mapped[str] = mapped_column(String(8), default="")
    memes_used: Mapped[list] = mapped_column(JSON, default=list)
    # Editing: the engine's manifest and source excerpt (relative to SAAS_DATA_DIR), the current version
    # and the edit spec it was rendered with ({} = as first made).
    manifest_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    source_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    spec: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    # Formats and the shown score. All nullable, so a database from before them gains them in place (saas.db).
    # The frame (app.clipper.canvas): "9:16", "1:1", "4:5" or "16:9"; None on older clips, which are all 9:16.
    aspect: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    # The same clip in another frame is a clip of its own, pointing at the first one made; the first has none.
    primary_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True, index=True)
    # `score` is the 0-100 customers see (app.clipper.scoring) once these are set: its one-line reason and the
    # measured parts it was built from. None on older clips, whose `score` is the picker's own number.
    score_reason: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    score_parts: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # A highlights video's chapters (app/longform/highlights.py): [{start_s, end_s, title, source_index, source_title,
    # source_url, source_start_s, source_end_s}]. None on a Short.
    chapters: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)


Index("ix_clips_user_created", Clip.user_id, Clip.created_at)


class ClipVersion(Base):
    """Every render of a clip: v1 is the original, each editor re-render adds one. The newest is the clip's file."""

    __tablename__ = "clip_versions"
    __table_args__ = (UniqueConstraint("clip_id", "version", name="uq_clip_version"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("clv_"))
    clip_id: Mapped[str] = mapped_column(String(40), ForeignKey("clips.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    path: Mapped[str] = mapped_column(String(500))
    thumbnail_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    spec: Mapped[dict] = mapped_column(JSON, default=dict)
    job_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    credits_charged: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)


class BrandAsset(Base):
    """A customer's brand kit: one logo (re-encoded PNG) and their own memes (re-encoded GIF/PNG/MP4)."""

    __tablename__ = "brand_assets"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("bra_"))
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(8))  # logo | meme
    path: Mapped[str] = mapped_column(String(500))  # relative to SAAS_DATA_DIR
    media_type: Mapped[str] = mapped_column(String(40))
    original_name: Mapped[str] = mapped_column(String(200), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    meme_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)  # engine meme id: custom-<sha1[:20]>
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
