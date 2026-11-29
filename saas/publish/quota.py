"""Project-wide API budgets. YouTube's upload allowance (100 videos.insert calls a day by default) belongs to our
Google Cloud project, not to a customer, so every customer's upload draws on one pot until Google grants more.

`reserve` is one guarded UPDATE (`units + cost <= limit`), so two runners can never both take the last slot.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..common import utcnow
from ..models.publish import PublishQuota
from .config import publish_settings
from .providers.youtube import next_quota_reset, quota_day

LIMITS = {"youtube": lambda: int(publish_settings.youtube_daily_uploads)}  # videos.insert calls a day
DAY = {"youtube": quota_day}
RESET = {"youtube": next_quota_reset}


def _try(db: Session, platform: str, day: str, units: int, limit: int) -> bool:
    res = db.execute(update(PublishQuota)
                     .where(PublishQuota.platform == platform, PublishQuota.day == day,
                            PublishQuota.units + units <= limit)
                     .values(units=PublishQuota.units + units, updated_at=utcnow())
                     .execution_options(synchronize_session=False))
    return res.rowcount == 1


def reserve(db: Session, platform: str, units: int, now: Optional[datetime] = None) -> bool:
    if platform not in LIMITS or units <= 0:
        return True
    now = now or utcnow()
    day, limit = DAY[platform](now), LIMITS[platform]()
    if _try(db, platform, day, units, limit):
        db.commit()
        return True
    if db.query(PublishQuota.id).filter(PublishQuota.platform == platform, PublishQuota.day == day).first():
        db.rollback()
        return False
    if units > limit:
        return False
    try:
        db.add(PublishQuota(platform=platform, day=day, units=units))
        db.commit()
        return True
    except IntegrityError:  # another runner made today's row first
        db.rollback()
        ok = _try(db, platform, day, units, limit)
        db.commit()
        return ok


def spend(db: Session, platform: str, units: int, now: Optional[datetime] = None) -> None:
    """Count units already spent (a connect's channel lookup) even past the limit: Google charged them."""
    if platform not in LIMITS or units <= 0:
        return
    now = now or utcnow()
    day = DAY[platform](now)
    res = db.execute(update(PublishQuota).where(PublishQuota.platform == platform, PublishQuota.day == day)
                     .values(units=PublishQuota.units + units, updated_at=utcnow())
                     .execution_options(synchronize_session=False))
    if res.rowcount != 1:
        try:
            db.add(PublishQuota(platform=platform, day=day, units=units))
            db.flush()
        except IntegrityError:
            db.rollback()


def refund(db: Session, platform: Optional[str], units: int, now: Optional[datetime] = None) -> None:
    """Give back a reservation whose upload never started (a refused token, no network)."""
    if not platform or platform not in LIMITS or units <= 0:
        return
    day = DAY[platform](now or utcnow())
    db.execute(update(PublishQuota).where(PublishQuota.platform == platform, PublishQuota.day == day,
                                          PublishQuota.units >= units)
               .values(units=PublishQuota.units - units).execution_options(synchronize_session=False))
    db.commit()


def exhaust(db: Session, platform: Optional[str], now: Optional[datetime] = None) -> None:
    """Google said the quota is gone: believe it, so no other post spends a call finding out again today."""
    if not platform or platform not in LIMITS:
        return
    now = now or utcnow()
    day, limit = DAY[platform](now), LIMITS[platform]()
    res = db.execute(update(PublishQuota).where(PublishQuota.platform == platform, PublishQuota.day == day)
                     .values(units=limit).execution_options(synchronize_session=False))
    if res.rowcount != 1:
        try:
            db.add(PublishQuota(platform=platform, day=day, units=limit))
            db.flush()
        except IntegrityError:
            db.rollback()
    db.commit()


def status(db: Session, platform: str, now: Optional[datetime] = None) -> dict:
    if platform not in LIMITS:
        return {}
    now = now or utcnow()
    row = db.query(PublishQuota).filter(PublishQuota.platform == platform, PublishQuota.day == DAY[platform](now)).first()
    limit = LIMITS[platform]()
    used = row.units if row else 0
    return {"used": used, "limit": limit, "resets_at": RESET[platform](now).isoformat()}


def reset_at(platform: str, now: Optional[datetime] = None) -> Optional[datetime]:
    fn = RESET.get(platform)
    return fn(now or utcnow()) if fn else None
