"""Retention: raw events `event_retention_days` (90), replays `replay_retention_days` (30).

Sessions and page views go with the raw events (they carry IPs). Visitors are deleted 400 days after
they were last seen unless linked to a user (the vid cookie lives 400 days, so an
older row could never be matched again anyway). Security events and seen-signals: 365 days.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import and_, delete, select, update
from sqlalchemy.orm import Session

from ..common import utcnow
from ..config import settings
from ..models.security import SecurityEvent, SeenSignal
from ..models.tracking import (PageView, ReplayChunk, TrackEvent, TrackSession, Visitor,
                               VisitorLink)

VISITOR_DAYS = 400
SECURITY_DAYS = 365


def cleanup(db: Session) -> dict:
    now = utcnow()
    ev_cut = now - timedelta(days=settings.event_retention_days)
    rp_cut = now - timedelta(days=settings.replay_retention_days)
    out = {}
    out["replay_chunks"] = db.execute(delete(ReplayChunk).where(ReplayChunk.created_at < rp_cut)).rowcount or 0
    # Flags follow chunk existence, not the row's own age: a fresh chunk keeps its has_replay.
    db.execute(update(PageView).where(
        PageView.has_replay.is_(True),
        ~select(ReplayChunk.id).where(ReplayChunk.page_id == PageView.id).exists()).values(has_replay=False))
    db.execute(update(TrackSession).where(
        TrackSession.has_replay.is_(True),
        ~select(ReplayChunk.id).where(ReplayChunk.session_id == TrackSession.id).exists()).values(has_replay=False))
    out["events"] = db.execute(delete(TrackEvent).where(TrackEvent.ts < ev_cut)).rowcount or 0
    out["pageviews"] = db.execute(delete(PageView).where(PageView.started_at < ev_cut)).rowcount or 0
    out["sessions"] = db.execute(delete(TrackSession).where(TrackSession.last_seen_at < ev_cut)).rowcount or 0
    out["visitors"] = db.execute(delete(Visitor).where(and_(
        Visitor.last_seen_at < now - timedelta(days=VISITOR_DAYS),
        Visitor.user_id.is_(None)))).rowcount or 0
    # No FKs in the tracking tables: sweep rows orphaned by the deletes above (and past bugs).
    out["pageviews"] += db.execute(delete(PageView).where(
        ~PageView.session_id.in_(select(TrackSession.id)))).rowcount or 0
    out["events"] += db.execute(delete(TrackEvent).where(
        TrackEvent.page_id.is_not(None), ~TrackEvent.page_id.in_(select(PageView.id)))).rowcount or 0
    out["visitor_links"] = db.execute(delete(VisitorLink).where(
        ~VisitorLink.visitor_id.in_(select(Visitor.id)))).rowcount or 0
    sec_cut = now - timedelta(days=SECURITY_DAYS)
    out["security_events"] = db.execute(delete(SecurityEvent).where(SecurityEvent.created_at < sec_cut)).rowcount or 0
    out["seen_signals"] = db.execute(delete(SeenSignal).where(SeenSignal.last_seen < sec_cut)).rowcount or 0
    db.flush()
    return out


def forget_visitor(db: Session, visitor_id: str) -> dict:
    """Erase a visitor's behavioural data (consent withdrawn, or an erasure request)."""
    out = {
        "replay_chunks": db.execute(delete(ReplayChunk).where(ReplayChunk.visitor_id == visitor_id)).rowcount or 0,
        "events": db.execute(delete(TrackEvent).where(TrackEvent.visitor_id == visitor_id)).rowcount or 0,
        "pageviews": db.execute(delete(PageView).where(PageView.visitor_id == visitor_id)).rowcount or 0,
        "sessions": db.execute(delete(TrackSession).where(TrackSession.visitor_id == visitor_id)).rowcount or 0,
        "links": db.execute(delete(VisitorLink).where(VisitorLink.visitor_id == visitor_id)).rowcount or 0,
        "seen_signals": db.execute(delete(SeenSignal).where(
            SeenSignal.subject_kind == "visitor", SeenSignal.subject_id == visitor_id)).rowcount or 0,
    }
    v = db.get(Visitor, visitor_id)
    if v is not None:
        # Keep only the row's identity/consent state; wipe every behavioural and device signal.
        v.first_ip = v.last_ip = None
        v.country = v.region = v.city = v.geo_timezone = None
        v.asn = None
        v.asn_org = None
        v.is_datacenter = v.is_tor = v.is_vpn = False
        v.user_agent = v.browser = v.browser_version = v.os = v.os_version = None
        v.device_type = v.device_brand = v.device_model = None
        v.is_bot = False
        v.bot_reasons = None
        v.fingerprint = None
        v.client = None
        v.first_referrer = v.first_referrer_host = None
        v.first_source = v.first_medium = v.first_campaign = v.first_term = v.first_landing = None
        v.user_id = None
        v.sessions = v.pageviews = v.events = v.active_ms = 0
        v.stats = {}
        v.lead_score = 0
        v.lead_label = None
        v.lead_reasons = None
        v.interests = None
        v.risk_flags = None
    db.flush()
    return out
