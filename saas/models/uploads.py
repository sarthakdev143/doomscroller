"""Chunked uploads: a file sent in numbered parts, each one request (saas/jobs/chunked.py).

New tables rather than new columns on `uploads`: saas.db.init_db only runs create_all, which adds missing tables but
never alters an existing one. A finished session points at the ordinary Upload row it produced, and from there a
job uses it exactly like a single-request upload.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import BigInteger, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from ..common import new_id, utcnow
from ..db import Base
from .core import UTCDateTime

# open: taking parts. completing: one request is checking the assembled file. complete: it became an Upload.
# failed: the file was refused (not a video, too long...). aborted: the user discarded it. expired: abandoned.
SESSION_STATES = ("open", "completing", "complete", "failed", "aborted", "expired")
LIVE_STATES = ("open", "completing")


class UploadSession(Base):
    __tablename__ = "upload_sessions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("ups_"))
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    original_name: Mapped[str] = mapped_column(String(200), default="")  # sanitised, display only
    ext: Mapped[str] = mapped_column(String(8))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    part_size: Mapped[int] = mapped_column(BigInteger)
    parts: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(12), default="open", index=True)
    via: Mapped[str] = mapped_column(String(8), default="web")  # web | api
    upload_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)  # the Upload it became
    error_code: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    probe_timeouts: Mapped[int] = mapped_column(Integer, default=0)  # completions ffprobe ran out of time on
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)  # last part, or the state change
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)  # pushed forward by every part
    completed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)


class UploadPart(Base):
    """One received part. The (session, n) key is what decides between two requests racing for the same part."""

    __tablename__ = "upload_parts"

    session_id: Mapped[str] = mapped_column(String(40), ForeignKey("upload_sessions.id", ondelete="CASCADE"),
                                            primary_key=True)
    n: Mapped[int] = mapped_column(Integer, primary_key=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(8), default="placing")  # placing (being written into place) | done
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
