"""Remote rendering (saas.render): one row per hand-off of a job to a GitHub Actions runner, target health,
an event log for the admin, and a lease so only one monitor polls GitHub.

New tables only. `saas.db.init_db` is `create_all`, which never adds columns to an existing table, so the
dispatch state lives here rather than on `jobs`.

States of a dispatch (every transition is a guarded `UPDATE ... WHERE state IN (...)`, so the runner's result,
the monitor's fallback and a customer's cancel can race and exactly one wins):

    dispatching -> dispatched -> running -> finishing -> done      the runner's result was accepted
                                            +----> abandoned    the handler died; the monitor reaps a stale row
         |             |           +----> failed                   the runner reported a job error
         |             |           |
         +-------------+-----------+----> fallback -> local -> closed   rendered on this machine instead
         |             +-----------+----> canceled | superseded | abandoned
         +----> undelivered                                        GitHub refused the dispatch
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, BigInteger, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..common import new_id, utcnow
from ..db import Base
from .core import UTCDateTime

# A runner may act on its job only in these states.
REMOTE_ACTIVE = ("dispatching", "dispatched", "running")
# The monitor keeps the job's heartbeat fresh in these (a local worker owns the heartbeat once it is "local").
HELD = REMOTE_ACTIVE + ("fallback",)
TERMINAL = ("done", "failed", "closed", "canceled", "superseded", "abandoned", "undelivered")
# Ended on our side while a GitHub run may still be alive: the monitor cancels that run.
ORPHANED = ("closed", "canceled", "superseded", "abandoned", "undelivered", "fallback", "local")


class RenderDispatch(Base):
    __tablename__ = "render_dispatches"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("rd_"))  # = correlation id
    job_id: Mapped[str] = mapped_column(String(40), index=True)
    user_id: Mapped[str] = mapped_column(String(40), index=True)
    backend: Mapped[str] = mapped_column(String(12), default="gha")
    # saas: a customer's job (`jobs` row `job_id`). owner: a render session of the owner's own channel pipeline
    # (app/clipper/remote.py), whose clips come back as render_requests; `job_id` is then only a session id.
    origin: Mapped[str] = mapped_column(String(8), default="saas", index=True)
    owner_seen_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)  # the owner app's beat
    target: Mapped[str] = mapped_column(String(200), default="")  # owner/repo
    account: Mapped[str] = mapped_column(String(100), default="")  # owner (GitHub concurrency is per account)
    state: Mapped[str] = mapped_column(String(16), default="dispatching", index=True)
    run_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    run_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    run_status: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    run_conclusion: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    code_ref: Mapped[str] = mapped_column(String(100), default="")
    token_exp: Mapped[int] = mapped_column(BigInteger, default=0)
    # The prepared source (relative to SAAS_DATA_DIR, always inside the customer's own folder), what it is, and
    # the brand-kit files the runner may fetch: [{id, kind: logo|meme, path, name, size}].
    source_path: Mapped[str] = mapped_column(String(500), default="")
    source_meta: Mapped[dict] = mapped_column(JSON, default=dict)
    source_size: Mapped[int] = mapped_column(BigInteger, default=0)
    assets: Mapped[list] = mapped_column(JSON, default=list)
    # What the worker would have passed the engine: {options, watermark_text, recent_memes}.
    spec: Mapped[dict] = mapped_column(JSON, default=dict)
    capabilities: Mapped[dict] = mapped_column(JSON, default=dict)
    prepare_meter: Mapped[dict] = mapped_column(JSON, default=dict)
    bytes_received: Mapped[int] = mapped_column(BigInteger, default=0)
    reason: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)  # why it fell back / failed
    local_worker: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    owner_worker: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)  # the claimant that handed it off
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    dispatched_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)  # the runner's first call
    last_contact_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    run_seen_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


Index("ix_render_dispatch_job_state", RenderDispatch.job_id, RenderDispatch.state)


class RenderTarget(Base):
    """Health of one owner/repo target, shared by every process (the monitor and each worker)."""

    __tablename__ = "render_targets"

    target: Mapped[str] = mapped_column(String(200), primary_key=True)
    disabled_until: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    disabled_reason: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    backoff_until: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)  # rate limited
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    gh_active: Mapped[int] = mapped_column(Integer, default=0)  # queued + in_progress, as GitHub last said
    gh_checked_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    dispatched_total: Mapped[int] = mapped_column(Integer, default=0)
    fallbacks_total: Mapped[int] = mapped_column(Integer, default=0)
    last_ok_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    last_error_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class RenderEvent(Base):
    """What the admin's render page lists: dispatches, fallbacks, disabled targets, rate limits."""

    __tablename__ = "render_events"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("rev_"))
    kind: Mapped[str] = mapped_column(String(32), index=True)
    target: Mapped[str] = mapped_column(String(200), default="")
    job_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    dispatch_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)


class RenderRequest(Base):
    """One clip of an owner session: the owner's app adds it, the session's runner takes it (guarded), renders it and
    reports. `payload` is app.clipper.remote_codec's encoding of render_moment's arguments plus the settings to use;
    `assets` the files it names, staged under the session's spool folder."""

    __tablename__ = "render_requests"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("rrq_"))
    dispatch_id: Mapped[str] = mapped_column(String(40), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    state: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending taken done failed canceled
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    assets: Mapped[list] = mapped_column(JSON, default=list)  # [{id, path (relative to SAAS_DATA_DIR), name, size}]
    result: Mapped[dict] = mapped_column(JSON, default=dict)  # {plan, files: [{path, size, sha256}]}
    error_kind: Mapped[Optional[str]] = mapped_column(String(12), nullable=True)  # media | infra
    error: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    taken_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)


class RenderLease(Base):
    """One holder at a time (the GitHub monitor), renewed while alive, taken over once it expires."""

    __tablename__ = "render_leases"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    holder: Mapped[str] = mapped_column(String(120), default="")
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
