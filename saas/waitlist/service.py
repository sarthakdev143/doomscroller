"""Waitlist: join (double opt-in), confirm, position, fraud-resistant referrals, invites.

Referral rules (a referral moves the referrer up `waitlist_referral_bump` places, once):
- it counts only when the referred person *confirms* their email;
- never when the referred entry shares an IP, fingerprint or browser with the referrer's cluster
  (every IP / fingerprint / visitor the referrer has been seen with), or with another referral of
  the same referrer that already counted (one person farming from one machine);
- never for an alias of the referrer's own address, a flagged (risky) entry, or past 25 counted
  referrals in a day for one referrer (held for review instead).
"""
from __future__ import annotations

import hashlib
import logging
import re
import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import urlparse

from fastapi import Request
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..common import client_ip, utcnow
from ..config import settings
from ..models.security import SeenSignal
from ..models.tracking import VisitorLink
from ..models.waitlist import InviteBatch, WaitlistEntry
from ..security import disposable, events, forms, limits, risk, turnstile
from ..security.dbutil import touch_signal
from . import emails

log = logging.getLogger("saas.waitlist")

_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"  # no 0/1/i/l/o: survives being read aloud
_INVITE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
ROLES = {"creator", "agency", "editor", "marketer", "developer", "podcaster", "educator", "business", "other"}
REFERRAL_DAILY_CAP = 25
WAITING = ("confirmed",)
_REFUSED = {"banned", "automation", "ip_velocity"}  # risk reasons that keep someone off the list


def _code(n: int, alphabet: str = _ALPHABET) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(n))


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def referral_url(entry: WaitlistEntry) -> str:
    return f"{settings.public_url.rstrip('/')}/?ref={entry.referral_code}"


def _rank_key(entry: WaitlistEntry) -> int:
    return int(entry.seq) - settings.waitlist_referral_bump * int(entry.referrals_counted or 0)


def position(db: Session, entry: WaitlistEntry) -> int | None:
    """1-based place among people still waiting (confirmed, not yet invited)."""
    if entry.status in ("invited", "joined", "removed"):
        return None
    ahead = db.execute(select(func.count(WaitlistEntry.id)).where(
        WaitlistEntry.status.in_(WAITING), WaitlistEntry.id != entry.id,
        or_(WaitlistEntry.rank_key < entry.rank_key,
            and_(WaitlistEntry.rank_key == entry.rank_key, WaitlistEntry.seq < entry.seq)))).scalar_one()
    return int(ahead) + 1


def waiting_total(db: Session) -> int:
    return int(db.execute(select(func.count(WaitlistEntry.id)).where(WaitlistEntry.status.in_(WAITING))).scalar_one())


def public_view(db: Session, entry: WaitlistEntry) -> dict:
    # An invited row without a redeemable code is still waiting, not invited (2026-12-26):
    # never let the thanks page render it as invited/expired.
    status = entry.status
    if status == "invited" and not entry.invite_code:
        status = "confirmed"
    return {"ok": True, "status": status, "position": position(db, entry), "total": waiting_total(db),
            "referrals": int(entry.referrals_counted or 0), "referral_url": referral_url(entry),
            "referral_code": entry.referral_code, "confirmed": entry.confirmed_at is not None}


@dataclass
class Outcome:
    status: int
    body: dict
    entry: WaitlistEntry | None = None
    events: list = field(default_factory=list)


def _err(status: int, code: str, message: str) -> Outcome:
    return Outcome(status, {"ok": False, "error": code, "message": message})


def _clean_channel(url: object) -> str | None:
    """Stored as text for the owner to read; never fetched (the jobs agent owns link fetching)."""
    if not isinstance(url, str) or not url.strip():
        return None
    url = url.strip()[:500]
    try:
        p = urlparse(url if "://" in url else "https://" + url)
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or not p.hostname or "." not in p.hostname:
        return None
    return p.geturl()[:500]


def _same_person(entry: WaitlistEntry, *, ip: str, fp: str | None, vid: str | None) -> bool:
    return bool((vid and entry.visitor_id == vid) or (fp and entry.fingerprint == fp)
                or (ip and entry.ip == ip))


def _same_browser(entry: WaitlistEntry, *, fp: str | None, vid: str | None) -> bool:
    """The invite URL is a bearer code: only the joining browser (visitor id or fingerprint) gets it or a
    renewal. Same-IP alone is a shared mobile/office network, not a person (reviewer, 2026-12-26)."""
    return bool((vid and entry.visitor_id == vid) or (fp and entry.fingerprint == fp))


def _next_seq(db: Session) -> int:
    return int(db.execute(select(func.coalesce(func.max(WaitlistEntry.seq), 0))).scalar_one()) + 1


def _new_referral_code(db: Session) -> str:
    for _ in range(10):
        code = _code(8)
        if not db.execute(select(WaitlistEntry.id).where(WaitlistEntry.referral_code == code)).first():
            return code
    return _code(12)


def join(db: Session, request: Request, data: dict) -> Outcome:
    """POST /api/waitlist. Caller has already applied the per-IP rate limits."""
    from ..tracking import identity

    ip = client_ip(request)
    vid = identity.visitor_id(request)
    fp = forms.clean_fingerprint(data.get("fp"))
    raw_email = str(data.get("email") or "").strip()[:320]

    # Bots that fill the honeypot get a convincing "ok" and nothing else.
    # Reviewer MEDIUM #6: these refusal paths return without committing, so their events use
    # commit=True (own transaction) or they vanish with the request session.
    fc = forms.check(honeypot=data.get("website"), ts=data.get("ts"))
    if fc.honeypot:
        events.log(db, "honeypot", "medium", ip=ip, fingerprint=fp, visitor_id=vid, path=request.url.path,
                   detail={"form": "waitlist"}, commit=True)
        return Outcome(200, {"ok": True, "position": None, "referral_url": None, "already": False,
                             "confirm_required": True})
    if fc.too_fast:
        events.log(db, "form_too_fast", "low", ip=ip, fingerprint=fp, visitor_id=vid, path=request.url.path,
                   detail={"form": "waitlist", "fill_ms": fc.fill_ms}, commit=True)
        return _err(400, "too_fast", "That was quick! Please wait a moment and submit again.")

    try:
        from email_validator import EmailNotValidError, validate_email

        email = disposable.normalise(validate_email(raw_email, check_deliverability=False).normalized)
    except (EmailNotValidError, ValueError, TypeError):
        return _err(400, "invalid_email", "Enter a valid email address.")
    if disposable.is_disposable(email):
        events.log(db, "disposable_email", "low", ip=ip, fingerprint=fp, visitor_id=vid, path=request.url.path,
                   detail={"domain": disposable.domain_of(email)}, commit=True)
        return _err(400, "disposable_email", "Please use a permanent email address, not a disposable one.")

    token = data.get("cf_turnstile_response") or data.get("cf-turnstile-response")
    # Reviewer LOW (A-S6 bypass): do not gate on enabled() — in prod with no secret configured
    # verify() now fails closed; skipping the call here would bypass the captcha entirely.
    if not turnstile.verify(token, ip, action="waitlist"):
        events.log(db, "turnstile_failed", "medium", ip=ip, fingerprint=fp, visitor_id=vid, path=request.url.path,
                   commit=True)
        return _err(400, "turnstile_failed", "Please complete the verification and try again.")

    existing = find(db, email)
    if existing is not None and existing.status != "removed":
        return _already(db, request, existing, ip=ip, fp=fp, vid=vid)

    verdict = risk.assess(db, request, email, fp, context="waitlist", turnstile_ok=None)
    hard = set(verdict.reasons) & _REFUSED
    if "banned" in hard:
        return _err(403, "blocked", "This sign-up can't be accepted.")
    if hard:
        return _err(429 if "ip_velocity" in hard else 403, "blocked",
                    "Too many sign-ups from this network. Try again later.")

    try:
        entry, tok = _insert(db, request, email, data, verdict, ip=ip, fp=fp, vid=vid)
    except IntegrityError:
        db.rollback()  # lost a race with the same email
        existing = db.execute(select(WaitlistEntry).where(WaitlistEntry.email == email)).scalar_one_or_none()
        if existing is None:
            return _err(409, "conflict", "Please try again.")
        return _already(db, request, existing, ip=ip, fp=fp, vid=vid)
    if not emails.mail_allowed():
        # Google-only mode sends no email, so there is no double opt-in: the entry is confirmed now, as on
        # the live edge waitlist (CONTRACT: "no double opt-in").
        confirm(db, request, tok, fp)
        return Outcome(200, {"ok": True, "already": False, "confirm_required": False,
                             "position": position(db, entry), "referral_url": referral_url(entry),
                             "referral_code": entry.referral_code}, entry)
    pos = position_if_confirmed(db, entry)
    emails.confirm_email(email, tok, pos)
    return Outcome(200, {"ok": True, "already": False, "confirm_required": True, "position": pos,
                         "referral_url": referral_url(entry), "referral_code": entry.referral_code}, entry)


def join_verified(db: Session, request: Request, email: str, *, ref: str | None = None,
                  fp: str | None = None) -> WaitlistEntry | None:
    """A Google sign-in with no account and no invite while sign-ups are invite-only: Google verified the address,
    so it joins confirmed at once and nothing is emailed. Someone already on the list (this address or another
    spelling of it, from the site or the app) keeps their place; a pending entry is confirmed. None when the address
    was removed from the list or the risk check refuses it as join() would."""
    from ..tracking import identity

    email = disposable.normalise(email)
    entry = find(db, email)
    if entry is None:
        verdict = risk.assess(db, request, email, fp, context="waitlist", turnstile_ok=None)
        if (_REFUSED | {"disposable_email"}) & set(verdict.reasons):
            return None
        try:
            entry, tok = _insert(db, request, email, {"ref": ref}, verdict, ip=client_ip(request), fp=fp,
                                 vid=identity.visitor_id(request), via="google")
        except IntegrityError:
            db.rollback()  # lost a race with the same email: that entry is theirs
            entry = find(db, email)
        else:
            confirm(db, request, tok, fp)
    if entry is None or entry.status == "removed":
        return None
    if entry.status == "pending":
        _confirm_now(db, request, entry, fp)
    elif _same_browser(entry, fp=fp, vid=identity.visitor_id(request)):
        # Google-verified rejoin by the same browser: an expired invite renews here too, so the sign-in
        # this call enables is not bounced as expired (reviewer, 2026-12-26).
        if renew_expired_invite(db, entry):
            db.commit()
    return entry


def find(db: Session, email: str) -> WaitlistEntry | None:
    """The entry for this address or another spelling of it (gmail dots, +tags), the earliest joined."""
    return db.execute(select(WaitlistEntry).where(or_(WaitlistEntry.email == email,
                                                      WaitlistEntry.email_canonical == disposable.canonical(email)))
                      .order_by(WaitlistEntry.seq).limit(1)).scalar_one_or_none()


def _insert(db: Session, request: Request, email: str, data: dict, verdict, *, ip: str, fp: str | None,
            vid: str | None, via: str | None = None) -> tuple[WaitlistEntry, str]:
    """Add a pending entry and commit. -> (entry, confirm token). IntegrityError when the email was taken meanwhile."""
    from ..tracking import identity

    canon = disposable.canonical(email)
    ref_code = str(data.get("ref") or "").strip().lower()[:16]
    referrer = None
    if ref_code and re.fullmatch(r"[a-z0-9]{6,16}", ref_code):
        referrer = db.execute(select(WaitlistEntry).where(WaitlistEntry.referral_code == ref_code)).scalar_one_or_none()
        if referrer is not None and (referrer.email_canonical == canon or referrer.status == "removed"):
            referrer = None

    role = str(data.get("role") or "").strip().lower()[:64] or None
    if role and role not in ROLES:
        role = "other"

    source = None
    from ..models.tracking import Visitor

    vis = db.get(Visitor, vid) if vid else None
    if vis is not None:
        source = {k: v for k, v in {"source": vis.first_source, "medium": vis.first_medium,
                                    "campaign": vis.first_campaign, "referrer": vis.first_referrer_host,
                                    "landing": vis.first_landing}.items() if v}
    if via:
        source = {**(source or {}), "via": via}

    now = utcnow()
    tok = secrets.token_urlsafe(32)
    entry = WaitlistEntry(
        email=email, email_canonical=canon, role=role, channel_url=_clean_channel(data.get("channel_url")),
        status="pending", seq=_next_seq(db), referral_code=_new_referral_code(db),
        referred_by_id=referrer.id if referrer else None, referral_status="pending" if referrer else None,
        confirm_token_hash=_hash(tok), confirm_sent_at=now,
        confirm_expires_at=now + timedelta(hours=settings.waitlist_confirm_hours), confirm_sends=1,
        ip=ip, fingerprint=fp, visitor_id=vid, country=verdict.detail.get("country"),
        user_agent=(request.headers.get("user-agent") or "")[:512], source=source,
        risk_score=verdict.score, risk_reasons=verdict.reasons or None,
        flagged=verdict.score >= settings.risk_no_credit_score, created_at=now, updated_at=now,
    )
    entry.rank_key = _rank_key(entry)
    db.add(entry)
    db.flush()
    touch_signal(db, "ip", ip, "waitlist", entry.id, now)
    touch_signal(db, "fp", fp, "waitlist", entry.id, now)
    touch_signal(db, "email", canon, "waitlist", entry.id, now)
    if vid:
        identity.link(db, vid, waitlist_id=entry.id)
        if vis is not None:
            st = dict(vis.stats or {})
            st["waitlist"] = "joined"
            vis.stats = st
            from ..tracking import scoring

            scoring.rescore(vis)
    db.commit()
    return entry, tok


def position_if_confirmed(db: Session, entry: WaitlistEntry) -> int:
    ahead = db.execute(select(func.count(WaitlistEntry.id)).where(
        WaitlistEntry.status.in_(WAITING), WaitlistEntry.id != entry.id,
        or_(WaitlistEntry.rank_key < entry.rank_key,
            and_(WaitlistEntry.rank_key == entry.rank_key, WaitlistEntry.seq < entry.seq)))).scalar_one()
    return int(ahead) + 1


def _already(db: Session, request: Request, entry: WaitlistEntry, *, ip: str, fp: str | None,
             vid: str | None) -> Outcome:
    """Someone submitted an address that is already on the list.

    The referral link (and position) only go back to the browser that looks like the same person;
    anyone else just learns "check your inbox", and the owner of the address gets the email.
    """
    now = utcnow()
    same = _same_person(entry, ip=ip, fp=fp, vid=vid)
    # Regression (2026-12-26): an expired invite was a dead end. Rejoining as the same person
    # renews it in place (same code, fresh expiry); when mail is on, the fresh link is emailed
    # to the address owner so the renewal is visible even off this browser.
    browser = _same_browser(entry, fp=fp, vid=vid)
    renewed = bool(browser and entry.status == "invited" and renew_expired_invite(db, entry))
    if renewed:
        db.commit()  # get_db closes without committing; a flush-only renewal would vanish
        if emails.mail_allowed():
            emails.invite_email(entry.email, entry.invite_code, settings.waitlist_invite_days)
    if not emails.mail_allowed():
        if entry.status == "pending":  # joined before mail was switched off: confirm it now, as join() does
            _confirm_now(db, request, entry, fp)
    elif entry.status == "pending":
        recently = entry.confirm_sent_at and now - entry.confirm_sent_at < timedelta(minutes=10)
        if not recently and (entry.confirm_sends or 0) < 6:
            tok = secrets.token_urlsafe(32)
            entry.confirm_token_hash = _hash(tok)
            entry.confirm_sent_at = now
            entry.confirm_expires_at = now + timedelta(hours=settings.waitlist_confirm_hours)
            entry.confirm_sends = (entry.confirm_sends or 0) + 1
            db.commit()
            emails.confirm_email(entry.email, tok, position_if_confirmed(db, entry))
    elif not same and entry.status == "confirmed":
        # At most one "you're already on the list" email per address per hour, however often it is typed.
        if limits.hit(None, "wl_already_mail", 1, 3600, key=entry.id):
            emails.already_email(entry.email, referral_url(entry), position(db, entry))
    body = {"ok": True, "already": True, "confirm_required": entry.status == "pending",
            "position": None, "referral_url": None}
    if same:
        body["position"] = position(db, entry) if entry.status != "pending" else position_if_confirmed(db, entry)
        body["referral_url"] = referral_url(entry)
        body["referral_code"] = entry.referral_code
        # The bearer link (and its renewal) only for the joining browser, not a same-IP stranger.
        if browser and entry.status == "invited" and entry.invite_code:
            if invite_expired(entry):
                body["invite_expired"] = True
            else:
                body["status"] = "invited"
                body["sign_in_url"] = invite_url(entry)
                body["invite_expires_at"] = entry.invite_expires_at.isoformat() if entry.invite_expires_at else None
    return Outcome(200, body, entry)


def _confirm_now(db: Session, request: Request, entry: WaitlistEntry, fp: str | None) -> None:
    """Confirm a pending entry without the email round trip, through confirm() (referral settlement included)."""
    tok = secrets.token_urlsafe(32)
    entry.confirm_token_hash = _hash(tok)
    entry.confirm_expires_at = utcnow() + timedelta(hours=settings.waitlist_confirm_hours)
    db.commit()
    confirm(db, request, tok, fp)


# ---- confirmation -----------------------------------------------------------------------------
def find_by_token(db: Session, token: str) -> WaitlistEntry | None:
    if not token or len(token) > 128:
        return None
    return db.execute(select(WaitlistEntry).where(WaitlistEntry.confirm_token_hash == _hash(token))).scalar_one_or_none()


def confirm(db: Session, request: Request, token: str, fp: object = None) -> tuple[str, WaitlistEntry | None]:
    """-> ("confirmed" | "already" | "expired" | "invalid", entry)."""
    from ..tracking import identity

    entry = find_by_token(db, token)
    if entry is None or entry.status == "removed":
        return "invalid", None
    if entry.status != "pending":
        return "already", entry
    now = utcnow()
    if entry.confirm_expires_at and entry.confirm_expires_at < now:
        return "expired", entry
    ip = client_ip(request)
    fp = forms.clean_fingerprint(fp)
    vid = identity.visitor_id(request)
    entry.status = "confirmed"
    entry.confirmed_at = now
    entry.confirm_ip = ip
    entry.confirm_fingerprint = fp
    entry.updated_at = now
    touch_signal(db, "ip", ip, "waitlist", entry.id, now)
    touch_signal(db, "fp", fp, "waitlist", entry.id, now)
    if vid:
        identity.link(db, vid, waitlist_id=entry.id)
        from ..models.tracking import Visitor

        vis = db.get(Visitor, vid)
        if vis is not None:
            st = dict(vis.stats or {})
            st["waitlist"] = "confirmed"
            vis.stats = st
            from ..tracking import scoring

            scoring.rescore(vis)
    if entry.referred_by_id:
        _settle_referral(db, entry, extra_ip=ip, extra_fp=fp, extra_vid=vid)
    db.commit()
    return "confirmed", entry


def _cluster(db: Session, entry: WaitlistEntry) -> tuple[set[str], set[str], set[str]]:
    """Every IP, fingerprint and visitor id this entry has been seen with."""
    ips = {x for x in (entry.ip, entry.confirm_ip) if x}
    fps = {x for x in (entry.fingerprint, entry.confirm_fingerprint) if x}
    vids = {x for x in (entry.visitor_id,) if x}
    vids |= set(db.execute(select(VisitorLink.visitor_id).where(VisitorLink.waitlist_id == entry.id)).scalars())
    subjects = [("waitlist", entry.id)] + [("visitor", v) for v in vids]
    for kind, sid in subjects:
        for k, val in db.execute(select(SeenSignal.kind, SeenSignal.value).where(
                SeenSignal.subject_kind == kind, SeenSignal.subject_id == sid)).all():
            if k == "ip":
                ips.add(val)
            elif k == "fp":
                fps.add(val)
    return ips, fps, vids


def _settle_referral(db: Session, referred: WaitlistEntry, *, extra_ip: str | None, extra_fp: str | None,
                     extra_vid: str | None) -> None:
    referrer = db.get(WaitlistEntry, referred.referred_by_id)
    reason = None
    if referrer is None or referrer.status == "removed":
        reason = "referrer_gone"
    elif referrer.email_canonical == referred.email_canonical:
        reason = "self"
    elif referred.flagged:
        reason = "risky"
    else:
        r_ips, r_fps, r_vids = _cluster(db, referrer)
        mine_ips = {x for x in (referred.ip, referred.confirm_ip, extra_ip) if x}
        mine_fps = {x for x in (referred.fingerprint, referred.confirm_fingerprint, extra_fp) if x}
        mine_vids = {x for x in (referred.visitor_id, extra_vid) if x}
        if mine_vids & r_vids:
            reason = "same_browser"
        elif mine_fps & r_fps:
            reason = "same_fingerprint"
        elif mine_ips & r_ips:
            reason = "same_ip"
        else:
            siblings = db.execute(select(WaitlistEntry).where(
                WaitlistEntry.referred_by_id == referrer.id, WaitlistEntry.referral_status == "counted",
                WaitlistEntry.id != referred.id)).scalars().all()
            for s in siblings:
                s_ips = {x for x in (s.ip, s.confirm_ip) if x}
                s_fps = {x for x in (s.fingerprint, s.confirm_fingerprint) if x}
                if (mine_ips & s_ips) or (mine_fps & s_fps) or (s.visitor_id and s.visitor_id in mine_vids):
                    reason = "sibling_cluster"
                    break
            if reason is None:
                day_ago = utcnow() - timedelta(days=1)
                today = db.execute(select(func.count(WaitlistEntry.id)).where(
                    WaitlistEntry.referred_by_id == referrer.id, WaitlistEntry.referral_status == "counted",
                    WaitlistEntry.confirmed_at > day_ago)).scalar_one()
                if today >= REFERRAL_DAILY_CAP:
                    reason = "velocity_hold"
    if reason is None:
        referred.referral_status = "counted"
        referred.referral_reason = None
        referrer.referrals_counted = int(referrer.referrals_counted or 0) + 1
        referrer.rank_key = _rank_key(referrer)
        referrer.updated_at = utcnow()
    else:
        referred.referral_status = "held" if reason == "velocity_hold" else "rejected"
        referred.referral_reason = reason
        events.log(db, "referral_rejected", "low" if reason in ("referrer_gone",) else "medium",
                   ip=referred.confirm_ip or referred.ip, fingerprint=referred.confirm_fingerprint or referred.fingerprint,
                   detail={"referrer": referred.referred_by_id, "referred": referred.id, "reason": reason},
                   commit=False)


# ---- invites -----------------------------------------------------------------------------------
INVITE_RENEW_MAX_SENDS = 25  # a rejoin/sync can only extend an invite so many times


def invite_expired(entry: WaitlistEntry, *, now=None) -> bool:
    return bool(
        entry.status == "invited"
        and entry.invite_code
        and (entry.invite_expires_at is None or entry.invite_expires_at < (now or utcnow()))
    )


def renew_expired_invite(db: Session, entry: WaitlistEntry, *, now=None) -> bool:
    """Extend an expired invite in place (same code, fresh expiry). False when nothing to do.

    The anti-abuse cap lives in `invite_sends`: sync ticks and rejoins share it, so an invite
    that nobody acts on stops being renewed after INVITE_RENEW_MAX_SENDS extensions and the
    person sees the expired state instead of an endless loop.
    """
    now = now or utcnow()
    if not invite_expired(entry, now=now):
        return False
    if int(entry.invite_sends or 0) >= INVITE_RENEW_MAX_SENDS:
        return False
    entry.invite_expires_at = now + timedelta(days=settings.waitlist_invite_days)
    entry.invited_at = now
    entry.invite_sends = int(entry.invite_sends or 0) + 1
    entry.updated_at = now
    db.flush()
    return True


def _new_invite_code(db: Session) -> str:
    for _ in range(10):
        code = "-".join(_code(4, _INVITE_ALPHABET) for _ in range(3))
        if not db.execute(select(WaitlistEntry.id).where(WaitlistEntry.invite_code == code)).first():
            return code
    return _code(16, _INVITE_ALPHABET)


def invite(db: Session, entry: WaitlistEntry, *, batch_id: str | None = None, send: bool = True) -> WaitlistEntry:
    now = utcnow()
    if not entry.invite_code:
        entry.invite_code = _new_invite_code(db)
    entry.status = "invited"
    entry.invited_at = now
    entry.invite_expires_at = now + timedelta(days=settings.waitlist_invite_days)
    entry.invite_batch_id = batch_id or entry.invite_batch_id
    send = send and emails.mail_allowed()  # Google-only mode: the admin copies invite_url() instead
    entry.invite_sends = int(entry.invite_sends or 0) + (1 if send else 0)
    entry.updated_at = now
    db.flush()
    if send:
        emails.invite_email(entry.email, entry.invite_code, settings.waitlist_invite_days)
    return entry


def invite_url(entry: WaitlistEntry) -> str | None:
    """The link to hand an invited person: the sign-up page, whose one button starts Google sign-in with
    this invite (/auth/google/start?invite=<code>). The invite is bound to entry.email."""
    if not entry.invite_code:
        return None
    from urllib.parse import quote

    return f"{settings.public_url.rstrip('/')}/signup?invite={quote(entry.invite_code)}"


def invite_batch(db: Session, count: int, *, actor_id: str | None = None, note: str | None = None,
                 include_flagged: bool = False) -> InviteBatch:
    """Invite the next `count` confirmed people in line (flagged entries wait for manual review)."""
    count = max(1, min(int(count), 1000))
    q = select(WaitlistEntry).where(WaitlistEntry.status == "confirmed")
    if not include_flagged:
        q = q.where(WaitlistEntry.flagged.is_(False))
    rows = db.execute(q.order_by(WaitlistEntry.rank_key, WaitlistEntry.seq).limit(count)).scalars().all()
    batch = InviteBatch(created_by=actor_id, requested=count, invited=0, note=(note or None) and note[:500],
                        created_at=utcnow())
    db.add(batch)
    db.flush()
    for e in rows:
        invite(db, e, batch_id=batch.id)
        batch.invited += 1
    db.commit()
    return batch


def resend(db: Session, entry: WaitlistEntry) -> str:
    """Re-send whatever this entry is waiting on. -> 'confirm' | 'invite' | 'link' | 'nothing'.

    Without mail (Google-only mode) nothing is sent: an expired invite is renewed and 'link' tells the caller
    to show invite_url(entry) for the admin to copy."""
    if not emails.mail_allowed():
        if entry.status == "invited":
            renew_expired_invite(db, entry)
            db.commit()
            return "link"
        return "nothing"
    if entry.status == "pending":
        tok = secrets.token_urlsafe(32)
        now = utcnow()
        entry.confirm_token_hash = _hash(tok)
        entry.confirm_sent_at = now
        entry.confirm_expires_at = now + timedelta(hours=settings.waitlist_confirm_hours)
        entry.confirm_sends = int(entry.confirm_sends or 0) + 1
        db.commit()
        emails.confirm_email(entry.email, tok, position_if_confirmed(db, entry))
        return "confirm"
    if entry.status == "invited":
        if not entry.invite_code:
            return "nothing"  # invited in name only (no code was ever minted): still waiting, nothing to send
        renewed = renew_expired_invite(db, entry)  # counts its own send against the shared cap
        if invite_expired(entry):
            return "invite"  # cap refused the renewal: the link this would mail is dead, so mail nothing
        if not renewed:
            entry.invite_sends = int(entry.invite_sends or 0) + 1
        db.commit()
        emails.invite_email(entry.email, entry.invite_code, settings.waitlist_invite_days)
        return "invite"
    return "nothing"


def redeem_invite(db: Session, code: str, email: str) -> WaitlistEntry | None:
    """Contract: the core agent's signup calls this in launch_mode=waitlist.

    The invite is bound to the address it was sent to (aliases of it count), so a shared or resold
    code is useless to anyone else. Idempotent for the same address; the caller commits.
    """
    code = (code or "").strip().upper()
    if not code or len(code) > 32:
        return None
    entry = db.execute(select(WaitlistEntry).where(WaitlistEntry.invite_code == code)).scalar_one_or_none()
    if entry is None:
        return None
    if disposable.canonical(email or "") != entry.email_canonical:
        events.log(db, "invite_wrong_email", "medium", detail={"entry": entry.id}, commit=False)
        return None
    if entry.status == "joined":
        return entry
    if entry.status != "invited":
        return None
    if invite_expired(entry):
        # The edge may have renewed the expiry ahead of the next sync (already() does this for the
        # joining connection); the code itself is still this entry's. Renew here too so the link
        # the person just got redeems instead of bouncing as expired.
        if not renew_expired_invite(db, entry):
            return None
        # Only the renewal is committed: a blocked or existing-account signup rolls the caller's session
        # back (auth signup_gates), which must still un-consume the redemption below — but the fresh
        # expiry it just earned must survive that rollback.
        db.commit()
    entry.status = "joined"
    entry.redeemed_at = utcnow()
    entry.updated_at = entry.redeemed_at
    db.flush()
    return entry


def mark_redeemed_user(db: Session, entry: WaitlistEntry, user_id: str) -> None:
    entry.redeemed_user_id = user_id
    db.flush()
