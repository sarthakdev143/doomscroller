"""What a fresh install does on its own once YouTube is connected.

Connecting YouTube used to switch on unattended re-upload of scraped reels,
because every automation flag defaulted to on and ``.env.example``, which said
otherwise, is not what runs. These pin the defaults to "nothing posts by itself".
"""
import importlib.util
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import logging_config, scheduler
from app.config import Settings, settings
from app.db import init_db, session_scope
from app.main import app
from app.models import Video, VideoStatus
from app.publishers import MockPublisher, YouTubePublisher, get_publisher
from tasks import pipeline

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
    assert fresh.use_mock is False
    assert fresh.youtube_client_secrets == "./secrets/client_secret.json"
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
    for flag in ("use_mock", "youtube_client_secrets", "enable_scrape", "auto_approve",
                 "auto_publish", "auto_discovery", "enable_publish"):
        assert getattr(example, flag) == getattr(fresh, flag), flag


def test_a_blank_secrets_path_from_an_old_env_file_means_the_standard_one(monkeypatch):
    _no_env(monkeypatch)
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRETS", "")
    assert Settings(_env_file=None).youtube_client_secrets == "./secrets/client_secret.json"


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


# ---------------------------------------------------------------- publishing
def _ready_row(tmp_path, **meta) -> str:
    """A video in the publish queue, with a file on disk."""
    init_db()
    path = tmp_path / f"{uuid.uuid4().hex}.mp4"
    path.write_bytes(b"not really a video")
    with session_scope() as db:
        video = Video(source="local", source_id=uuid.uuid4().hex, source_url=path.name, title="A clip",
                      status=VideoStatus.TRANSFORMED, local_path=str(path), transformed_path=str(path),
                      transformed_at=datetime.now(timezone.utc), meta=meta)
        db.add(video)
        db.flush()
        return video.id


def test_only_use_mock_selects_the_mock_publisher(monkeypatch):
    monkeypatch.setattr(settings, "use_mock", True)
    assert isinstance(get_publisher(), MockPublisher)
    monkeypatch.setattr(settings, "use_mock", False)
    for secrets in ("", "./secrets/client_secret.json"):
        monkeypatch.setattr(settings, "youtube_client_secrets", secrets)
        assert isinstance(get_publisher(), YouTubePublisher)


@pytest.mark.parametrize("secrets_state, message", [
    ("file", "token missing"),
    ("absent", "OAuth not configured"),
    ("blank", "OAuth not configured"),
])
def test_publishing_with_no_token_keeps_the_clip_and_says_why(tmp_path, monkeypatch, secrets_state, message):
    secrets = tmp_path / "client_secret.json"
    if secrets_state == "file":
        secrets.write_text("{}")
    monkeypatch.setattr(settings, "use_mock", False)
    monkeypatch.setattr(settings, "youtube_client_secrets", "" if secrets_state == "blank" else str(secrets))
    monkeypatch.setattr(settings, "youtube_token_path", str(tmp_path / "no_token.json"))
    video_id = _ready_row(tmp_path, clip_rendered=True)

    outcome = pipeline.publish_task(video_id)

    assert outcome["ok"] is False and outcome["retryable"] is True
    assert message in outcome["error"]
    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == VideoStatus.TRANSFORMED
        assert video.youtube_video_id is None
        assert message in video.error


@pytest.mark.parametrize("meta", [{"clip_rendered": True}, {}, {"seed_handle": "@a"}])
def test_mock_mode_does_not_consume_a_real_video(tmp_path, monkeypatch, meta):
    monkeypatch.setattr(settings, "use_mock", True)
    video_id = _ready_row(tmp_path, **meta)
    outcome = pipeline.publish_task(video_id)
    assert outcome["ok"] is False and "USE_MOCK" in outcome["error"]
    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == VideoStatus.TRANSFORMED
        assert video.youtube_video_id is None


def test_mock_mode_still_fakes_uploads_for_mock_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "use_mock", True)
    video_id = _ready_row(tmp_path, mock=True)
    assert pipeline.publish_task(video_id)["ok"] is True
    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == VideoStatus.PUBLISHED
        assert video.youtube_video_id.startswith("MOCK_")


@pytest.mark.parametrize("meta", [{"clip_rendered": True}, {}])
def test_a_real_video_does_not_jam_the_mock_mode_queue(tmp_path, monkeypatch, meta):
    init_db()
    with session_scope() as db:
        db.query(Video).filter(Video.status == VideoStatus.TRANSFORMED).delete()
    monkeypatch.setattr(settings, "use_mock", True)
    monkeypatch.setattr(settings, "auto_publish", True)
    monkeypatch.setattr(settings, "upload_jitter_minutes", 0)
    monkeypatch.setattr(settings, "uploads_per_day", 1000)
    monkeypatch.setattr(settings, "use_llm_metadata", False)
    real = _ready_row(tmp_path, **meta)
    mock_row = _ready_row(tmp_path, mock=True)

    assert scheduler.publish_job()["ok"] is True

    with session_scope() as db:
        assert db.get(Video, real).status == VideoStatus.TRANSFORMED
        assert db.get(Video, mock_row).status == VideoStatus.PUBLISHED


def test_oauth_script_says_what_happens_next(tmp_path, monkeypatch, capsys):
    from google_auth_oauthlib.flow import InstalledAppFlow

    class Flow:
        def run_local_server(self, **_):
            return type("Creds", (), {"to_json": lambda self: "{}"})()

    monkeypatch.setattr(InstalledAppFlow, "from_client_secrets_file", lambda *_: Flow())
    monkeypatch.setattr(sys, "argv", ["youtube_oauth.py"])
    monkeypatch.chdir(tmp_path)
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "client_secret.json").write_text("{}")
    spec = importlib.util.spec_from_file_location("youtube_oauth", ROOT / "scripts" / "youtube_oauth.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    script.main()

    out = capsys.readouterr().out
    assert (tmp_path / "secrets" / "youtube_token.json").exists()
    assert "upload automatically" not in out
    assert "press Publish" in out and "AUTO_PUBLISH" in out
