"""Two customers' tabs confirming two motion scripts at once: the loser is sent back to review with its hold released.

A temp-file SQLite engine (not the shared in-memory one) so two threads hold two connections, like two requests.
The barrier sits in motion_quote, after both threads' active-job count and before either writes, so both pass the
first concurrency check and the post-reserve recount in saas/jobs/service.py::confirm_script is what decides (S1).
"""
from __future__ import annotations

import threading

import pytest
from sqlalchemy.orm import sessionmaker

from core_fixtures import core, make_user  # noqa: F401


@pytest.fixture()
def file_db(tmp_path):
    from saas import models  # noqa: F401
    from saas.db import Base, _make_engine

    eng = _make_engine(f"sqlite:///{(tmp_path / 'confirm-race.db').as_posix()}")
    Base.metadata.create_all(eng)
    factory = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
    yield factory
    eng.dispose()


def test_two_parallel_confirms_respect_the_cap_and_release_the_loser(core, file_db, monkeypatch):
    from saas.billing import catalog, ledger
    from saas.jobs import service
    from saas.models.billing import CreditEntry
    from saas.models.jobs import Job
    from saas.auth.errors import ApiError

    db = file_db()
    try:
        user = make_user(db, "confirm-race@example.com", plan="studio", credits=50)
        jobs = []
        for _ in range(2):
            job = Job(user_id=user.id, status="review", stage="review", kind="clip", source_kind="url",
                      source_url="https://example.com/video", options={"output": "motion", "seconds": 45},
                      script={"checks": {}, "confirmed": False})
            db.add(job)
            jobs.append(job)
        db.commit()
        user_id = user.id
        job_ids = [j.id for j in jobs]
    finally:
        db.close()

    quoted = service.motion_quote(45)["credits"]
    monkeypatch.setattr(catalog, "features_for", lambda db_, user_: {"concurrency": 1})
    barrier = threading.Barrier(2)
    real_quote = service.motion_quote

    def racing_quote(seconds):
        credits = real_quote(seconds)["credits"]
        barrier.wait(timeout=15)  # both confirmations have passed the first active count; neither has written yet
        return {"credits": credits}

    monkeypatch.setattr(service, "motion_quote", racing_quote)

    results: list[object] = [None, None]

    def attempt(i):
        session = file_db()
        try:
            service.confirm_script(session, user_id, job_ids[i])
            results[i] = "ok"
        except ApiError as exc:
            results[i] = exc.code
        except Exception as exc:  # surfaced in the assertion below, never hidden
            results[i] = f"{type(exc).__name__}: {exc}"
        finally:
            session.close()

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads), "a confirm thread hung"
    assert sorted(map(str, results)) == ["ok", "too_many_active_jobs"], results

    winner = job_ids[results.index("ok")]
    loser = job_ids[1 - results.index("ok")]
    db = file_db()
    try:
        won, lost = db.get(Job, winner), db.get(Job, loser)
        assert won.status == "queued" and won.credits_reserved == quoted and won.charge_basis == "finished"
        assert won.script["confirmed"] is True
        assert lost.status == "review" and lost.stage == "review" and lost.credits_reserved == 0
        assert lost.charge_basis == "finished" and lost.script["confirmed"] is False and lost.script["rewrite"] is None

        # Only the winner's hold remains; the loser's hold was reserved and released in the same confirm.
        assert ledger.balance(db, user_id) == 50 - quoted
        audit = ledger.audit(db, user_id)
        assert audit["ledger_sum"] == audit["balance"] == 50 - quoted
        entries = db.query(CreditEntry).filter(CreditEntry.job_id.in_(job_ids)).all()
        assert [(e.job_id, e.kind) for e in entries if e.job_id == winner] == [(winner, "reserve")]
        assert sorted(e.kind for e in entries if e.job_id == loser) == ["release", "reserve"]
        release = next(e for e in entries if e.job_id == loser and e.kind == "release")
        assert release.note == "Confirm raced another job"
        assert db.query(Job).filter(Job.user_id == user_id, Job.status == "queued").count() == 1
    finally:
        db.close()
