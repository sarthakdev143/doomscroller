"""The "your Shorts are ready" email: once per finished job (done or failed), never for canceled, Autopilot or
re-render jobs, never with the setting off or SMTP off, never twice across retries and restarts, and a mail failure
never touches the job. SMTP is faked: no test sends real email."""
from __future__ import annotations

import logging
from datetime import timedelta

import pytest

from core_fixtures import core, csrf, login, make_user  # noqa: F401
from render_fixtures import sources  # noqa: F401


@pytest.fixture()
def sent(monkeypatch, core):
    """SMTP on, delivery faked: every mail handed to the transport lands in the list."""
    from saas.auth import mailer

    out = []
    monkeypatch.setattr(core, "smtp_host", "smtp.test")
    monkeypatch.setattr(core, "public_url", "https://app.example")
    monkeypatch.setattr(mailer, "_deliver", lambda mail: (out.append(mail), (True, "ok"))[1])
    return out


def _job(db, user, status="done", clips=2, via="web", kind="clip", output=None, error=None):
    from saas.common import utcnow
    from saas.models.jobs import Clip, Job

    job = Job(user_id=user.id, status=status, stage=status, kind=kind, via=via, source_kind="url",
              source_url="https://www.youtube.com/watch?v=abc", source_title="How Rockets Land",
              source_duration_s=600.0, options={"clips": clips, **({"output": output} if output else {})},
              finished_at=utcnow(), error_code=None if status == "done" else status,
              error_message=error)
    db.add(job)
    db.flush()
    if status == "done":
        first = None
        for i in range(clips):
            row = Clip(job_id=job.id, user_id=user.id, idx=i, path=f"x/c{i}.mp4", title=f"Clip title {i + 1}")
            db.add(row)
            db.flush()
            first = first or row
        db.add(Clip(job_id=job.id, user_id=user.id, idx=0, path="x/sq.mp4", aspect="1:1", primary_id=first.id,
                    title="a frame, never listed"))
    db.commit()
    return job


def _tick(db, **kw):
    from saas.jobs import ready_mail

    return ready_mail.tick(db, **kw)


def _state(db, job_id):
    from saas.models.jobs import Job

    db.expire_all()
    return db.get(Job, job_id).ready_mail


def test_a_done_job_mails_its_owner_once(saas_db, sent):
    user = make_user(saas_db, "maker@example.com")
    job = _job(saas_db, user, clips=5)
    assert _tick(saas_db) == {"sent": 1}
    assert _tick(saas_db) == {} and len(sent) == 1
    mail = sent[0]
    assert mail.to == "maker@example.com"
    assert mail.subject == "Your 5 Shorts are ready: How Rockets Land"
    for t in ("Clip title 1", "Clip title 2", "Clip title 3", "and 2 more", f"https://app.example/app/jobs/{job.id}"):
        assert t in mail.text and t in mail.html
    assert "Clip title 4" not in mail.text and "a frame" not in mail.text
    assert "<img" not in mail.html  # no tracking pixel
    assert _state(saas_db, job.id) == "sent"


def test_one_short_and_highlights_read_right(saas_db, sent):
    user = make_user(saas_db)
    _job(saas_db, user, clips=1)
    _job(saas_db, user, clips=1, output="highlights")
    _tick(saas_db)
    assert sorted(m.subject for m in sent) == ["Your 1 Short is ready: How Rockets Land",
                                                "Your highlights video is ready: How Rockets Land"]


def test_a_failed_job_mails_the_plain_reason_once(saas_db, sent):
    user = make_user(saas_db)
    job = _job(saas_db, user, status="failed",
               error="We couldn't download that video. Check that the link is public, or upload the file instead. "
                     "Your credits were returned.")
    assert _tick(saas_db) == {"sent": 1}
    _tick(saas_db)
    assert len(sent) == 1
    mail = sent[0]
    assert mail.subject == "Your Shorts didn't work out: How Rockets Land"
    assert "We couldn't download that video." in mail.text and "No credits were used" in mail.text
    assert "Your credits were returned" not in mail.text
    assert f"/app/jobs/{job.id}" in mail.text


def test_no_mail_for_canceled_autopilot_or_rerender_jobs(saas_db, sent):
    user = make_user(saas_db)
    _job(saas_db, user, status="canceled", error="Canceled.")
    _job(saas_db, user, via="autopilot")
    _job(saas_db, user, status="failed", via="autopilot", error="Nope.")
    _job(saas_db, user, kind="rerender")
    assert _tick(saas_db) == {} and sent == []


def test_the_setting_off_means_no_mail_and_the_account_api_carries_it(client, saas_db, sent):
    make_user(saas_db, "quiet@example.com")
    h = {**login(client, "quiet@example.com"), **csrf(client)}
    assert client.get("/api/me").json()["notify_ready"] is True  # on by default
    r = client.patch("/api/me", json={"notify_ready": False}, headers=h)
    assert r.status_code == 200 and r.json()["notify_ready"] is False
    assert client.get("/api/me/export").json()["user"]["notify_ready"] is False
    from saas.models.core import User

    saas_db.expire_all()
    user = saas_db.query(User).filter_by(email="quiet@example.com").one()
    job = _job(saas_db, user)
    assert _tick(saas_db) == {"skipped": 1} and sent == []
    assert _state(saas_db, job.id) == "skipped"


def test_a_deleted_account_gets_no_mail(saas_db, sent):
    from saas.auth import service

    user = make_user(saas_db)
    _job(saas_db, user)
    service.delete_account(saas_db, user)
    saas_db.commit()
    assert user.notify_ready is False
    _tick(saas_db)
    assert sent == []


def test_no_smtp_skips_with_a_log_line(saas_db, sent, core, monkeypatch, caplog):
    monkeypatch.setattr(core, "smtp_host", "")
    user = make_user(saas_db)
    job = _job(saas_db, user)
    with caplog.at_level(logging.INFO, logger="saas.jobs.ready_mail"):
        assert _tick(saas_db) == {"skipped": 1}
    assert sent == [] and "SMTP is off" in caplog.text
    assert _state(saas_db, job.id) == "skipped"


def test_a_refused_send_is_retried_later_and_still_sent_once(saas_db, sent, monkeypatch):
    from saas.auth import mailer
    from saas.common import utcnow
    from saas.jobs import ready_mail

    calls = []
    monkeypatch.setattr(mailer, "_deliver", lambda mail: (calls.append(mail), (False, "SMTPServerDisconnected"))[1])
    user = make_user(saas_db)
    job = _job(saas_db, user)
    assert _tick(saas_db) == {"retry": 1} and len(calls) == 1
    assert _tick(saas_db) == {}  # not before RETRY
    monkeypatch.setattr(mailer, "_deliver", lambda mail: (sent.append(mail), (True, "ok"))[1])
    later = utcnow() + ready_mail.RETRY + timedelta(seconds=1)
    assert _tick(saas_db, now=later) == {"sent": 1}
    assert _tick(saas_db, now=later + ready_mail.RETRY * 2) == {}
    assert len(sent) == 1 and _state(saas_db, job.id) == "sent"
    # Past the window nothing is read at all.
    job2 = _job(saas_db, user)
    monkeypatch.setattr(mailer, "_deliver", lambda mail: (False, "down"))
    _tick(saas_db)
    assert _tick(saas_db, now=utcnow() + ready_mail.WINDOW + timedelta(minutes=1)) == {}
    assert _state(saas_db, job2.id) == "retry"


def test_a_restart_mid_send_or_a_second_process_never_mails_twice(saas_db, sent):
    from saas.common import utcnow
    from saas.jobs import ready_mail

    user = make_user(saas_db)
    job = _job(saas_db, user)
    # Another process claimed it first: this one does nothing.
    assert ready_mail._claim(saas_db, job.id, None, utcnow())
    assert not ready_mail._claim(saas_db, job.id, None, utcnow())
    # ...and then died mid-send: "sending" stays, and no later tick (a restarted server) sends it again.
    assert _tick(saas_db) == {}
    assert _tick(saas_db, now=utcnow() + timedelta(hours=1)) == {}
    assert sent == [] and _state(saas_db, job.id) == "sending"


def test_a_mail_error_never_touches_the_job(client, saas_db, sent, sources, monkeypatch):
    from saas.auth import mailer
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker

    def boom(mail):
        raise RuntimeError("smtp exploded")

    monkeypatch.setattr(mailer, "_deliver", boom)
    u = make_user(saas_db, "run@example.com", plan="pro", credits=20)
    h = login(client, "run@example.com")
    r = client.post("/api/jobs", json={"source_url": "https://www.youtube.com/watch?v=abc123",
                                       "options": {"clips": 2}}, headers={**h, **csrf(client)})
    assert r.status_code == 201, r.text
    job_id = r.json()["id"]
    assert Worker(engine=MockEngine()).run_one() == job_id
    before = client.get(f"/api/jobs/{job_id}").json()
    assert before["status"] == "done"
    balance = ledger.balance(saas_db, u.id)
    assert _tick(saas_db) == {"retry": 1}
    after = client.get(f"/api/jobs/{job_id}").json()
    assert after["status"] == "done" and after["credits_charged"] == before["credits_charged"]
    assert len(after["clips"]) == len(before["clips"])
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == balance
