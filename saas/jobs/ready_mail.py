"""The "your Shorts are ready" email: one per finished clip job, sent by a thread in the web process.

Jobs finish in worker processes, in the web process and in the render monitor, so (like the webhooks) nothing is
hooked into those paths and a mail can never fail or slow a job. Each tick reads the clip jobs that ended `done` or
`failed` within WINDOW and mails the ones not handled yet. A job is claimed with a guarded UPDATE on
`jobs.ready_mail` (None or "retry" -> "sending") before anything is sent, so a second process or tick never mails it
again; a process that dies mid-send leaves "sending", and that mail is never repeated (once at most beats twice). A
refused send goes back to "retry" and is tried every RETRY until the job is WINDOW old. Canceled, Autopilot and
re-render jobs are never read. No SMTP (SAAS_SMTP_HOST empty), the setting off or an inactive account: "skipped".
"""
from __future__ import annotations

import html
import logging
import threading
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import and_, or_, update
from sqlalchemy.orm import Session

from ..auth import mailer
from ..common import utcnow
from ..config import settings
from ..db import SessionLocal
from ..models.core import User
from ..models.jobs import Clip, Job

log = logging.getLogger("saas.jobs.ready_mail")

WINDOW = timedelta(hours=3)
RETRY = timedelta(minutes=10)
_BATCH = 50
_CREDITS_LINE = "Your credits were returned."


def _one_line(text: str, limit: int = 80) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _html(heading: str, paragraphs: list[str], items: list[str], button: tuple[str, str], footer: str) -> str:
    esc = html.escape
    label, url = button
    body = "".join(f'<p style="margin:0 0 14px">{esc(p)}</p>' for p in paragraphs)
    if items:
        body += ('<ul style="margin:0 0 14px;padding-left:20px">'
                 + "".join(f'<li style="margin:0 0 6px">{esc(i)}</li>' for i in items) + "</ul>")
    body += (f'<p style="margin:22px 0"><a href="{esc(url, quote=True)}" style="display:inline-block;background:#ede6d9;'
             f'color:#07070a;padding:12px 20px;border-radius:10px;text-decoration:none;font-weight:700">{esc(label)}</a></p>'
             f'<p style="margin:0 0 14px;font-size:13px;color:#948e84;word-break:break-all">Or paste this link: {esc(url)}</p>')
    return ('<!doctype html><html><body style="margin:0;padding:24px;background:#07070a;color:#ede6d9;'
            'font:16px/1.55 Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif">'
            '<div style="max-width:520px;margin:0 auto;background:#0e0e12;border-radius:14px;padding:28px">'
            f'<p style="margin:0 0 4px;font-weight:700;letter-spacing:.02em">{esc(settings.brand_name)}</p>'
            f'<h1 style="font-size:22px;margin:8px 0 16px">{esc(heading)}</h1>{body}'
            f'<p style="margin-top:28px;font-size:13px;color:#948e84">{esc(footer)}</p></div></body></html>')


def message(db: Session, job: Job, user: User) -> Optional[mailer.Mail]:
    """The mail for a finished job, or None when there is nothing to say (a done job whose clips are all gone)."""
    base = settings.public_url.rstrip("/")
    url = f"{base}/app/jobs/{job.id}"
    title = _one_line(job.source_title) or "your video"
    footer = f'You get this because "Email me when my Shorts are ready" is on. Turn it off in Settings: {base}/app/settings'
    motion = (job.options or {}).get("output") == "motion"
    if job.status == "failed":
        reason = _one_line((job.error_message or "").replace(_CREDITS_LINE, ""), 300) or "Something went wrong on our side."
        subject = f"Your {'video' if motion else 'Shorts'} didn't work out: {title}"
        heading = "It didn't work this time"
        paragraphs = [f"We couldn't make {'your video about' if motion else 'Shorts from'} “{title}”.", reason,
                      "No credits were used for this job."]
        items: list[str] = []
        button = ("Open the job", url)
    else:
        titles = [t for (t,) in db.query(Clip.title).filter(Clip.job_id == job.id, Clip.user_id == user.id,
                                                            Clip.primary_id.is_(None), Clip.deleted_at.is_(None))
                  .order_by(Clip.idx).all()]
        if not titles:
            return None
        n = len(titles)
        if motion:  # a video made from a prompt: its title is the one its script's check wrote
            subject = heading = f"Your video is ready: {_one_line(titles[0]) or title}"
            paragraphs = [f"Your video about “{title}” is ready to watch, download and post, with its title, "
                          "description and hashtags."]
            button = ("See your video", url)
        elif (job.options or {}).get("output") == "highlights":
            subject = heading = f"Your highlights video is ready: {title}"
            paragraphs = [f"Your highlights video from “{title}” is ready to watch and download."]
            button = ("See your video", url)
        else:
            what = f"{n} Short{'s' if n != 1 else ''}"
            subject = f"Your {what} {'are' if n != 1 else 'is'} ready: {title}"
            heading = f"Your {what} {'are' if n != 1 else 'is'} ready"
            paragraphs = [f"We made {what} from “{title}”."]
            button = ("See your Shorts", url)
        items = [_one_line(t) or f"Clip {i + 1}" for i, t in enumerate(titles[:3])]
        if n > 3:
            items.append(f"and {n - 3} more")
    text = "\n\n".join(paragraphs)
    if items:
        text += "\n\n" + "\n".join(f"- {i}" for i in items)
    text += f"\n\n{button[0]}: {url}\n\n-- {settings.brand_name}\n{footer}"
    return mailer.Mail(to=user.email, subject=subject[:200], text=text,
                       html=_html(heading, paragraphs, items, button, footer))


def _claim(db: Session, job_id: str, state: Optional[str], now: datetime) -> bool:
    was = Job.ready_mail.is_(None) if state is None else Job.ready_mail == state
    res = db.execute(update(Job).where(Job.id == job_id, was).values(ready_mail="sending", ready_mail_at=now))
    db.commit()
    return res.rowcount == 1


def _mark(db: Session, job_id: str, state: str) -> None:
    db.execute(update(Job).where(Job.id == job_id).values(ready_mail=state, ready_mail_at=utcnow()))
    db.commit()


def _handle(db: Session, job: Job) -> str:
    user = db.get(User, job.user_id)
    if user is None or user.status != "active" or not user.notify_ready:
        return "skipped"
    if not (settings.smtp_host or "").strip():
        log.info("ready mail for job %s not sent: SMTP is off (SAAS_SMTP_HOST is empty)", job.id)
        return "skipped"
    mail = message(db, job, user)
    if mail is None:
        return "skipped"
    db.commit()  # no transaction stays open across the SMTP round trip
    try:
        ok, detail = mailer._deliver(mail)
    except Exception as exc:  # _deliver never raises; a bug here must still not resend forever
        ok, detail = False, type(exc).__name__
    if not ok:
        log.warning("ready mail for job %s failed, will retry: %s", job.id, detail)
        return "retry"
    return "sent"


def tick(db: Session, now: Optional[datetime] = None) -> dict:
    """Mail every finished job that is due. Returns {state: count}."""
    now = now or utcnow()
    due = (db.query(Job.id, Job.ready_mail)
           .filter(Job.kind == "clip", Job.via != "autopilot", Job.status.in_(("done", "failed")),
                   Job.finished_at.is_not(None), Job.finished_at >= now - WINDOW,
                   or_(Job.ready_mail.is_(None), and_(Job.ready_mail == "retry", Job.ready_mail_at <= now - RETRY)))
           .order_by(Job.finished_at).limit(_BATCH).all())
    out: dict[str, int] = {}
    for job_id, state in due:
        if not _claim(db, job_id, state, now):
            continue  # another process has it
        try:
            result = _handle(db, db.get(Job, job_id))
        except Exception:
            db.rollback()
            log.exception("ready mail for job %s crashed", job_id)
            result = "retry"
        _mark(db, job_id, result)
        out[result] = out.get(result, 0) + 1
    return out


def run_forever(stop: threading.Event, interval: float = 30.0) -> None:
    """Started by scripts/saas_serve.py in the web process."""
    while not stop.is_set():
        db = SessionLocal()
        try:
            tick(db)
        except Exception:
            db.rollback()
            log.exception("ready mail: tick failed")
        finally:
            db.close()
        stop.wait(interval)
