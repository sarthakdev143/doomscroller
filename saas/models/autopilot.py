"""Autopilot tables (saas/autopilot; docs/saas/CONTRACT.md, "Autopilot"): a customer's watched YouTube channels, every
upload the feed showed us, and the queue of Shorts waiting to be posted.

* `autopilot_channels`: one row per (user, YouTube channel). The plan's `autopilot_channels` bounds how many.
* `autopilot_videos`: one row per (channel, video id), unique, so a video is seen once however often the feed or a
  restart shows it. Its status is moved by guarded UPDATEs, so it gets at most one job.
* `autopilot_items`: one row per Short (unique clip), with the slot it is planned for and what happened to it.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..common import new_id, utcnow
from ..db import Base
from .core import UTCDateTime

# seen: on the channel before Autopilot was on (never clipped) | new: waiting for a job | starting: a job is being
# created | job: its job is running | done: its Shorts are queued | failed | skipped (a Short, or too old)
VIDEO_STATUSES = ("seen", "new", "starting", "job", "done", "failed", "skipped")
# queued: planned for a slot | posting: handed to the publish runner | posted | held: its slot passed while posting
# was off (the customer posts it by hand) | skipped | failed
ITEM_STATUSES = ("queued", "posting", "posted", "held", "skipped", "failed")


def _dict() -> dict:
    return {}


def _list() -> list:
    return []


class AutopilotChannel(Base):
    __tablename__ = "autopilot_channels"
    __table_args__ = (UniqueConstraint("user_id", "channel_id", name="uq_autopilot_channel"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("apc_"))
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    channel_id: Mapped[str] = mapped_column(String(40))  # UC...
    title: Mapped[str] = mapped_column(String(200), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    options: Mapped[dict] = mapped_column(JSON, default=_dict)  # job options, validated by saas.jobs.service
    daily_posts: Mapped[int] = mapped_column(Integer, default=1)
    post_times: Mapped[list] = mapped_column(JSON, default=_list)  # ["12:00", "19:00"] in the user's time zone
    made_for_kids: Mapped[bool] = mapped_column(Boolean, default=False)
    seeded: Mapped[bool] = mapped_column(Boolean, default=False)  # the feed's first read is the baseline
    checked_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    resumed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    # The channel brain's verdict (app.growth.brain.assess_health) and what worked (brain.lessons).
    brain: Mapped[dict] = mapped_column(JSON, default=_dict)
    memory: Mapped[dict] = mapped_column(JSON, default=_dict)
    notice: Mapped[Optional[str]] = mapped_column(String(400), nullable=True)  # one plain sentence for the customer
    notice_code: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class AutopilotVideo(Base):
    __tablename__ = "autopilot_videos"
    __table_args__ = (UniqueConstraint("channel_row_id", "video_id", name="uq_autopilot_video"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("apv_"))
    channel_row_id: Mapped[str] = mapped_column(String(40), ForeignKey("autopilot_channels.id", ondelete="CASCADE"),
                                                index=True)
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    video_id: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(300), default="")
    published_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="new", index=True)
    job_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    message: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    # #66: credits the last refused attempt needed, so earlier rounds wait without probing yt-dlp again.
    credits_needed: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class AutopilotItem(Base):
    __tablename__ = "autopilot_items"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("api_"))
    channel_row_id: Mapped[str] = mapped_column(String(40), ForeignKey("autopilot_channels.id", ondelete="CASCADE"),
                                                index=True)
    user_id: Mapped[str] = mapped_column(String(40), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    clip_id: Mapped[str] = mapped_column(String(40), ForeignKey("clips.id", ondelete="CASCADE"), unique=True)
    job_id: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)
    slot_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)  # None while the brain pauses
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)  # the customer chose the time
    post_ids: Mapped[list] = mapped_column(JSON, default=_list)
    posted_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    remote_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)  # the YouTube video id, once posted
    views: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # from the channel's feed
    message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
