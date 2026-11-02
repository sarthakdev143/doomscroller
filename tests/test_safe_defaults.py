"""What a fresh install does on its own once YouTube is connected.

Connecting YouTube used to switch on unattended re-upload of scraped reels,
because every automation flag defaulted to on and ``.env.example``, which said
otherwise, is not what runs. These pin the defaults to "nothing posts by itself".
"""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import logging_config, scheduler
from app.config import Settings, settings
from app.main import app

ROOT = Path(__file__).resolve().parent.parent
SCRAPE_JOBS = {"scrape", "discovery", "auto_approve"}


def _no_env(monkeypatch) -> None:
    for name in list(os.environ):
        if name.lower() in Settings.model_fields:
            monkeypatch.delenv(name)


def _job_ids(sched) -> set[str]:
    return {job.id for job in sched.get_jobs()}


def _write_history(job_ids, hours_ago: float) -> None:
    when = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    with open(logging_config.get_job_history_path(), "a", encoding="utf-8") as handle:
        for job_id in job_ids:
            handle.write(json.dumps({"job_id": job_id, "timestamp": when.isoformat(), "ok": True}) + "\n")


# ------------------------------------------------------------------ defaults
def test_no_env_file_and_no_env_vars_means_nothing_posts_by_itself(monkeypatch):
    _no_env(monkeypatch)
    fresh = Settings(_env_file=None)
    assert fresh.enable_scrape is False
    assert fresh.auto_approve is False
    assert fresh.auto_publish is False
    assert fresh.auto_discovery is False
    # The publish job exists, and no-ops until AUTO_PUBLISH is on.
    assert fresh.enable_publish is True


def test_env_example_agrees_with_the_defaults(monkeypatch):
    _no_env(monkeypatch)
    example = Settings(_env_file=str(ROOT / ".env.example"))
    fresh = Settings(_env_file=None)
    for flag in ("enable_scrape", "auto_approve", "auto_publish", "auto_discovery", "enable_publish"):
        assert getattr(example, flag) == getattr(fresh, flag), flag


# ---------------------------------------------------------------- scheduling
def test_scrape_jobs_stay_off_the_timer_until_enabled(monkeypatch):
    monkeypatch.setattr(settings, "enable_scrape", False)
    # These two must not bring the scraper's jobs back on their own.
    monkeypatch.setattr(settings, "auto_approve", True)
    monkeypatch.setattr(settings, "auto_discovery", True)
    ids = _job_ids(scheduler._make_scheduler())
    assert not ids & SCRAPE_JOBS
    assert {"transform", "publish", "clip_queue", "cleanup", "recompute", "analytics_pull"} <= ids


def test_enable_scrape_registers_the_scrape_jobs(monkeypatch):
    monkeypatch.setattr(settings, "enable_scrape", True)
    monkeypatch.setattr(settings, "auto_discovery", True)
    assert SCRAPE_JOBS <= _job_ids(scheduler._make_scheduler())
    monkeypatch.setattr(settings, "auto_discovery", False)
    ids = _job_ids(scheduler._make_scheduler())
    assert "discovery" not in ids and {"scrape", "auto_approve"} <= ids


def test_catchup_does_not_bring_disabled_scrape_jobs_back(tmp_path, monkeypatch):
    monkeypatch.setattr(logging_config, "LOG_DIR", tmp_path)
    monkeypatch.setattr(settings, "enable_scrape", False)
    monkeypatch.setattr(settings, "auto_approve", True)
    monkeypatch.setattr(settings, "auto_discovery", True)
    # A machine that ran the old defaults has these in its history.
    _write_history([*SCRAPE_JOBS, "transform"], hours_ago=30)
    sched = scheduler._make_scheduler()
    caught_up = scheduler.schedule_catchup(sched)
    assert "transform" in caught_up
    assert not set(caught_up) & SCRAPE_JOBS
    assert not {f"catchup_{job_id}" for job_id in SCRAPE_JOBS} & _job_ids(sched)


def test_catchup_respects_every_job_that_is_switched_off(tmp_path, monkeypatch):
    monkeypatch.setattr(logging_config, "LOG_DIR", tmp_path)
    monkeypatch.setattr(settings, "enable_scrape", True)
    monkeypatch.setattr(settings, "auto_discovery", False)
    monkeypatch.setattr(settings, "enable_publish", False)
    _write_history(["scrape", "discovery", "publish"], hours_ago=30)
    assert scheduler.overdue_jobs() == ["scrape"]


def test_a_fresh_start_schedules_no_scrape_jobs(monkeypatch, tmp_path):
    monkeypatch.setattr(logging_config, "LOG_DIR", tmp_path)
    monkeypatch.setattr(settings, "enable_scrape", False)
    with TestClient(app) as client:
        ids = {job["id"] for job in client.get("/scheduler/jobs").json()["jobs"]}
    assert ids and not ids & SCRAPE_JOBS


def test_disabled_scrape_jobs_can_still_be_run_by_hand(monkeypatch, tmp_path):
    monkeypatch.setattr(logging_config, "LOG_DIR", tmp_path)
    monkeypatch.setattr(settings, "enable_scrape", False)
    for job_id in SCRAPE_JOBS:
        monkeypatch.setitem(scheduler.JOB_FUNCTIONS, job_id, lambda: {"ran": True})
    with TestClient(app) as client:
        for job_id in SCRAPE_JOBS:
            response = client.post(f"/scheduler/run/{job_id}")
            assert response.status_code == 200
            assert response.json()["result"] == {"ran": True}


def test_celery_beat_does_not_scrape_until_enabled(monkeypatch):
    pytest.importorskip("celery")
    from tasks.celery_app import _beat_schedule

    monkeypatch.setattr(settings, "enable_scrape", False)
    assert _beat_schedule() == {}
    monkeypatch.setattr(settings, "enable_scrape", True)
    assert "scrape-cycle" in _beat_schedule()
