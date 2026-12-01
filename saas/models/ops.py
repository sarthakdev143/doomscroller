"""Operations state: the off-site backup's progress (saas/jobs/offsite.py). One row, counts and times only."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from ..common import utcnow
from ..db import Base
from .security import UTCDateTime


class OffsiteBackupState(Base):
    """Where the off-site backup stands (id "offsite"). Never a key, a token or a URL with secrets in it."""

    __tablename__ = "offsite_backup_state"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default="offsite")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)  # first time off-site was on
    last_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_ok_at: Mapped[datetime | None] = mapped_column(UTCDateTime())  # when the last upload completed
    last_ok_id: Mapped[str | None] = mapped_column(String(80))
    last_ok_snapshot_at: Mapped[datetime | None] = mapped_column(UTCDateTime())  # when that copy was taken
    last_ok_size: Mapped[int | None] = mapped_column(Integer)  # bytes uploaded (compressed, encrypted)
    kept: Mapped[int | None] = mapped_column(Integer)  # completed backups the site holds after that upload
    keep: Mapped[int | None] = mapped_column(Integer)  # the site's BACKUP_KEEP
    key_id: Mapped[str | None] = mapped_column(String(32))  # fingerprint of the key the last good copy used
    last_error: Mapped[str | None] = mapped_column(String(200))
    failing_since: Mapped[datetime | None] = mapped_column(UTCDateTime())
    error_logged_on: Mapped[str | None] = mapped_column(String(10))  # YYYY-MM-DD: failures are logged once a day
    alerted_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    kit_downloaded_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    kit_key_id: Mapped[str | None] = mapped_column(String(32))  # the key the downloaded recovery kit holds
