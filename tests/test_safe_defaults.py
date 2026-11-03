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
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import logging_config, scheduler
from app.clipper import job as clip_job
from app.clipper.ingest import SourceVideo
from app.clipper.media import MediaInfo
from app.clipper.moments import Moment
from app.config import Settings, settings
from app.db import init_db, session_scope
from app.main import app
from app.models import ClipJob, Video, VideoStatus
from app.publishers import MockPublisher, PublishResult, YouTubePublisher, get_publisher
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


def _empty_queue(monkeypatch) -> None:
    """Nothing else in the shared test database, and no pacing delays."""
    init_db()
    with session_scope() as db:
        db.query(Video).filter(Video.status.in_(
            (VideoStatus.PENDING, VideoStatus.APPROVED, VideoStatus.TRANSFORMED)
        )).delete()
    monkeypatch.setattr(settings, "auto_publish", True)
    monkeypatch.setattr(settings, "upload_jitter_minutes", 0)
    monkeypatch.setattr(settings, "uploads_per_day", 1000)
    monkeypatch.setattr(settings, "use_llm_metadata", False)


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
    _empty_queue(monkeypatch)
    monkeypatch.setattr(settings, "use_mock", True)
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


# ---------------------------------------------------------------- fake rows
def _fake_row(tmp_path, status=VideoStatus.PENDING, **fields) -> str:
    """A row as the mock scraper writes it: stored under a real platform's name."""
    init_db()
    path = tmp_path / f"{uuid.uuid4().hex}.mp4"
    path.write_bytes(b"\0" * 2000)
    with session_scope() as db:
        video = Video(source="snapchat", source_id=uuid.uuid4().hex, source_url="https://example.com/snapchat/x",
                      author="khaby.lame", title="Reading my old code be like", status=status,
                      local_path=str(path), meta={"mock": True, "seed_handle": "@khaby.lame"}, **fields)
        db.add(video)
        db.flush()
        return video.id


@pytest.fixture()
def real_mode(monkeypatch):
    """A connected channel, with every upload captured instead of sent."""
    uploads = []

    def upload(self, **kwargs):
        uploads.append(kwargs)
        return PublishResult(video_id="REALID", status="uploaded", raw={})

    monkeypatch.setattr(YouTubePublisher, "upload", upload)
    monkeypatch.setattr(settings, "use_mock", False)
    return uploads


def test_publish_refuses_a_fake_row_outside_mock_mode(tmp_path, real_mode):
    video_id = _ready_row(tmp_path, mock=True)
    outcome = pipeline.publish_task(video_id)
    assert outcome["ok"] is False and "mock" in outcome["error"].lower()
    assert real_mode == []
    with session_scope() as db:
        video = db.get(Video, video_id)
        # Left in the queue it would sit at the front and block every real upload.
        assert video.status == VideoStatus.REJECTED
        assert video.youtube_video_id is None


def test_publish_still_uploads_a_real_row(tmp_path, real_mode):
    video_id = _ready_row(tmp_path, clip_rendered=True)
    assert pipeline.publish_task(video_id)["ok"] is True
    assert len(real_mode) == 1
    with session_scope() as db:
        assert db.get(Video, video_id).youtube_video_id == "REALID"


def test_transform_refuses_a_fake_row_outside_mock_mode(tmp_path, real_mode, monkeypatch):
    monkeypatch.setattr(pipeline, "get_transformer", lambda: pytest.fail("fake row was rendered"))
    video_id = _fake_row(tmp_path, status=VideoStatus.APPROVED)
    outcome = pipeline.transform_task(video_id)
    assert outcome["ok"] is False and "mock" in outcome["error"].lower()
    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == VideoStatus.REJECTED
        assert video.transformed_path is None


def test_transform_never_invents_a_black_clip_outside_mock_mode(real_mode, monkeypatch):
    init_db()
    monkeypatch.setattr(pipeline, "_ensure_mock_input", lambda _: pytest.fail("made up a source file"))
    with session_scope() as db:
        video = Video(source="snapchat", source_id=uuid.uuid4().hex, source_url="https://x", title="Real",
                      status=VideoStatus.APPROVED, meta={})
        db.add(video)
        db.flush()
        video_id = video.id
    assert pipeline.transform_task(video_id)["ok"] is False
    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == VideoStatus.FAILED
        assert "missing" in video.error


def test_mock_mode_takes_a_fake_row_through_to_a_fake_upload(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "use_mock", True)
    video_id = _fake_row(tmp_path, status=VideoStatus.APPROVED)

    assert pipeline.transform_task(video_id)["ok"] is True
    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == VideoStatus.TRANSFORMED
        assert os.path.exists(video.transformed_path)

    assert pipeline.publish_task(video_id)["youtube_id"].startswith("MOCK_")


def test_mock_mode_renders_a_real_video_instead_of_copying_it(tmp_path, monkeypatch):
    # A raw copy would pass as finished, and upload as it is once USE_MOCK goes off.
    rendered = []

    class Transformer:
        def transform(self, _input, output, _recipe, plan=None):
            rendered.append(output)
            Path(output).write_bytes(b"\0" * 2000)

    monkeypatch.setattr(pipeline, "get_transformer", lambda: Transformer())
    monkeypatch.setattr(pipeline, "_ffmpeg_available", lambda: True)
    monkeypatch.setattr(settings, "use_mock", True)
    video_id = _fake_row(tmp_path, status=VideoStatus.APPROVED, width=1080, height=1920)
    with session_scope() as db:
        db.get(Video, video_id).meta = {}

    assert pipeline.transform_task(video_id)["ok"] is True
    assert rendered


def test_mock_mode_invents_no_source_for_a_real_video(monkeypatch):
    init_db()
    monkeypatch.setattr(settings, "use_mock", True)
    monkeypatch.setattr(pipeline, "_ensure_mock_input", lambda _: pytest.fail("made up a source file"))
    with session_scope() as db:
        video = Video(source="snapchat", source_id=uuid.uuid4().hex, source_url="https://x", title="Real",
                      status=VideoStatus.APPROVED, meta={})
        db.add(video)
        db.flush()
        video_id = video.id
    assert pipeline.transform_task(video_id)["ok"] is False


def test_no_ffmpeg_fails_a_real_video_rather_than_copying_it(tmp_path, real_mode, monkeypatch):
    monkeypatch.setattr(pipeline, "_ffmpeg_available", lambda: False)
    video_id = _fake_row(tmp_path, status=VideoStatus.APPROVED)
    with session_scope() as db:
        db.get(Video, video_id).meta = {}

    outcome = pipeline.transform_task(video_id)

    assert outcome["ok"] is False and "ffmpeg" in outcome["error"]
    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == VideoStatus.FAILED
        assert video.transformed_path is None


def test_transform_job_reports_a_failed_render_as_an_error(tmp_path, monkeypatch):
    _empty_queue(monkeypatch)
    video_id = _fake_row(tmp_path, status=VideoStatus.APPROVED)
    monkeypatch.setattr(pipeline, "transform_task", lambda _: {"ok": False, "error": "boom"})
    assert scheduler.transform_job() == {"transformed": 0, "errors": [{"video_id": video_id, "error": "boom"}]}


@pytest.mark.parametrize("youtube_id", [None, "MOCK_abc123"])
@pytest.mark.parametrize("status", [s for s in VideoStatus if s != VideoStatus.REJECTED])
def test_startup_rejects_fake_rows_in_every_state(tmp_path, real_mode, status, youtube_id):
    video_id = _fake_row(tmp_path, status=status, youtube_video_id=youtube_id)
    with TestClient(app):
        pass
    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == VideoStatus.REJECTED
        assert "mock" in video.meta["rejected_reason"].lower()
        assert video.meta["seed_handle"] == "@khaby.lame", "the rest of the row's history stays"


def test_startup_keeps_a_fake_row_that_really_reached_youtube_visible(tmp_path, real_mode, caplog):
    video_id = _fake_row(tmp_path, status=VideoStatus.PUBLISHED, youtube_video_id="dQw4w9WgXcQ")
    with caplog.at_level("WARNING", logger="tasks.pipeline"):
        pipeline.reject_mock_rows()
    assert "dQw4w9WgXcQ" in caplog.text
    with session_scope() as db:
        video = db.get(Video, video_id)
        # The dashboard links to YouTube only from PUBLISHED, and "refused" would be untrue.
        assert video.status == VideoStatus.PUBLISHED
        assert video.error is None
        assert video.youtube_video_id == "dQw4w9WgXcQ"


# Nothing writes these, but none of them is the marker, so every path must call them real.
NOT_THE_MARKER = [{"mock": False}, {"mock": None}, {"mock": 0}, {"mock": 1}, {"mock": "false"}, {"mock": "0"},
                  {"mock": "true"}]


@pytest.mark.parametrize("meta", NOT_THE_MARKER)
def test_publish_reads_the_marker_the_way_the_sweep_does(tmp_path, real_mode, meta):
    video_id = _ready_row(tmp_path, **meta)
    assert pipeline.publish_task(video_id)["ok"] is True
    assert len(real_mode) == 1
    with session_scope() as db:
        assert db.get(Video, video_id).status == VideoStatus.PUBLISHED


@pytest.mark.parametrize("meta", NOT_THE_MARKER)
def test_transform_reads_the_marker_the_way_the_sweep_does(tmp_path, real_mode, monkeypatch, meta):
    class Transformer:
        def transform(self, _input, output, _recipe, plan=None):
            Path(output).write_bytes(b"\0" * 2000)

    monkeypatch.setattr(pipeline, "get_transformer", lambda: Transformer())
    monkeypatch.setattr(pipeline, "_ffmpeg_available", lambda: True)
    video_id = _fake_row(tmp_path, status=VideoStatus.APPROVED, width=1080, height=1920)
    with session_scope() as db:
        db.get(Video, video_id).meta = dict(meta)
    assert pipeline.transform_task(video_id)["ok"] is True
    with session_scope() as db:
        assert db.get(Video, video_id).status == VideoStatus.TRANSFORMED


@pytest.mark.parametrize("meta", [{}, {"clip_rendered": True}, {"seed_handle": "@a"}, *NOT_THE_MARKER])
@pytest.mark.parametrize("status", [VideoStatus.PENDING, VideoStatus.TRANSFORMED, VideoStatus.PUBLISHED])
def test_startup_never_touches_a_real_row(real_mode, meta, status):
    init_db()
    curated = datetime(2026, 1, 2, tzinfo=timezone.utc)
    with session_scope() as db:
        # Even one that reads as fake to a person. Only the marker counts.
        video = Video(source="mock", source_id=uuid.uuid4().hex, source_url="https://example.com/mock",
                      title="Mock interview tips", status=status, curated_at=curated, meta=dict(meta))
        db.add(video)
        db.flush()
        video_id = video.id
    with TestClient(app):
        pass
    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == status
        assert video.error is None
        assert dict(video.meta) == meta
        assert video.curated_at.replace(tzinfo=timezone.utc) == curated


def test_startup_leaves_fake_rows_alone_in_mock_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "use_mock", True)
    video_id = _fake_row(tmp_path)
    with TestClient(app):
        pass
    with session_scope() as db:
        assert db.get(Video, video_id).status == VideoStatus.PENDING


def test_rejecting_fake_rows_again_changes_nothing(tmp_path, real_mode):
    video_id = _fake_row(tmp_path)
    assert pipeline.reject_mock_rows() >= 1
    with session_scope() as db:
        first = db.get(Video, video_id).curated_at
    assert pipeline.reject_mock_rows() == 0
    with session_scope() as db:
        assert db.get(Video, video_id).curated_at == first


def test_a_startup_that_cannot_retire_fake_rows_still_starts(monkeypatch):
    def fail():
        raise RuntimeError("database is locked")

    monkeypatch.setattr(pipeline, "reject_mock_rows", fail)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200


def test_a_refused_fake_row_does_not_hold_up_real_uploads(tmp_path, real_mode, monkeypatch):
    _empty_queue(monkeypatch)
    fake = _ready_row(tmp_path, mock=True)
    clip = _ready_row(tmp_path, clip_rendered=True)

    assert scheduler.publish_job()["ok"] is False
    assert scheduler.publish_job()["ok"] is True

    assert len(real_mode) == 1
    with session_scope() as db:
        assert db.get(Video, fake).status == VideoStatus.REJECTED
        assert db.get(Video, clip).status == VideoStatus.PUBLISHED


def test_rows_from_a_default_mode_run_never_reach_the_channel(tmp_path, real_mode, monkeypatch):
    """The audit's probe: mock rows exist, the owner connects YouTube, every job runs."""
    _empty_queue(monkeypatch)
    monkeypatch.setattr(settings, "auto_approve", True)
    monkeypatch.setattr(settings, "auto_approve_veto_hours", 0)
    for _ in range(3):
        _fake_row(tmp_path, views=7_600_000, likes=900_000, shares=50_000, viral_score=0.85, width=1080, height=1920)
    _ready_row(tmp_path, mock=True)

    scheduler.auto_approve_job()
    scheduler.transform_job()
    scheduler.publish_job()

    assert real_mode == []


def test_seeding_fake_rows_needs_mock_mode(monkeypatch, capsys):
    monkeypatch.setattr(settings, "use_mock", False)
    spec = importlib.util.spec_from_file_location("seed_script", ROOT / "scripts" / "seed.py")
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    monkeypatch.setattr(seed, "MockScraper", lambda: pytest.fail("seeded fake rows outside mock mode"))
    with pytest.raises(SystemExit) as stopped:
        seed.main(1)
    assert stopped.value.code != 0
    assert "USE_MOCK=true" in capsys.readouterr().out


# ---------------------------------------------------------------- clips of fake rows
def _rows_by_author(author: str) -> int:
    with session_scope() as db:
        return len(db.query(Video).filter(Video.author == author).all())


@pytest.mark.parametrize("status", [VideoStatus.PENDING, VideoStatus.REJECTED])
def test_a_fake_row_cannot_be_chopped_outside_mock_mode(tmp_path, real_mode, monkeypatch, status):
    # Before any transcription, because a chop would pay Deepgram for the fake clip.
    monkeypatch.setattr(clip_job, "clip_source", lambda *_, **__: pytest.fail("fake row was clipped"))
    video_id = _fake_row(tmp_path, status=status)
    before = _rows_by_author("khaby.lame")

    with TestClient(app) as client:
        outcome = client.post(f"/videos/{video_id}/chop").json()

    assert outcome["ok"] is False and "mock" in outcome["error"].lower()
    assert _rows_by_author("khaby.lame") == before


@pytest.mark.parametrize("use_mock, meta, marked", [
    (True, {"mock": True}, True),
    (True, {}, False),
    (False, {}, False),
])
def test_chopping_passes_the_marker_on_to_the_source(tmp_path, monkeypatch, use_mock, meta, marked):
    seen = []
    monkeypatch.setattr(clip_job, "clip_source", lambda src: seen.append(src) or {"ok": True})
    monkeypatch.setattr(settings, "use_mock", use_mock)
    video_id = _fake_row(tmp_path)
    with session_scope() as db:
        db.get(Video, video_id).meta = meta

    assert clip_job.clip_existing_video(video_id)["ok"] is True

    assert seen[0].mock is marked


def _save_clip_of(tmp_path, *, mock: bool) -> str:
    init_db()
    path = tmp_path / f"{uuid.uuid4().hex}.mp4"
    path.write_bytes(b"\0" * 2000)
    src = SourceVideo(path=str(path), source="snapchat", source_id=uuid.uuid4().hex, mock=mock)
    video_id, _ = clip_job._save_clip(src, Moment(0, 10), str(path), 10.0, language="", auto_queue=True)
    return video_id


def test_a_clip_of_a_fake_row_cannot_leave_mock_mode(tmp_path, real_mode):
    video_id = _save_clip_of(tmp_path, mock=True)
    assert pipeline.publish_task(video_id)["ok"] is False
    assert real_mode == []
    with session_scope() as db:
        assert db.get(Video, video_id).status == VideoStatus.REJECTED


def test_startup_rejects_a_clip_of_a_fake_row(tmp_path, real_mode):
    video_id = _save_clip_of(tmp_path, mock=True)
    with TestClient(app):
        pass
    with session_scope() as db:
        assert db.get(Video, video_id).status == VideoStatus.REJECTED
    assert real_mode == []


def test_a_clip_of_a_real_source_carries_no_marker(tmp_path):
    video_id = _save_clip_of(tmp_path, mock=False)
    with session_scope() as db:
        assert "mock" not in db.get(Video, video_id).meta


# ---------------------------------------------------------------- OAuth
def _no_browser(monkeypatch) -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow

    monkeypatch.setattr(InstalledAppFlow, "run_local_server", lambda *_, **__: pytest.fail("opened a browser"))


UNUSABLE_TOKENS = [
    "",  # An interrupted write.
    "not json",
    # Expired, with no refresh token. Google's loader rejects this one.
    json.dumps({"token": "t", "client_id": "x", "client_secret": "y", "token_uri": "https://b", "scopes": []}),
]


@pytest.fixture()
def connected_badly(tmp_path, monkeypatch):
    """A client secret in place and a token file, but one that cannot be used."""
    _no_browser(monkeypatch)
    secrets = tmp_path / "client_secret.json"
    secrets.write_text(json.dumps({"installed": {
        "client_id": "x", "client_secret": "y", "auth_uri": "https://a", "token_uri": "https://b",
        "redirect_uris": ["http://localhost"],
    }}))
    token = tmp_path / "token.json"
    monkeypatch.setattr(settings, "use_mock", False)
    monkeypatch.setattr(settings, "youtube_client_secrets", str(secrets))
    monkeypatch.setattr(settings, "youtube_token_path", str(token))
    return token


@pytest.mark.parametrize("contents", UNUSABLE_TOKENS)
def test_an_unusable_token_fails_the_publish_instead_of_opening_a_browser(tmp_path, connected_badly, contents):
    connected_badly.write_text(contents)
    video_id = _ready_row(tmp_path, clip_rendered=True)

    outcome = pipeline.publish_task(video_id)

    assert outcome["ok"] is False and outcome["retryable"] is True
    assert "scripts/youtube_oauth.py" in outcome["error"]
    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == VideoStatus.TRANSFORMED
        assert "scripts/youtube_oauth.py" in video.error


@pytest.mark.parametrize("contents", UNUSABLE_TOKENS)
def test_an_unusable_token_does_not_stop_the_analytics_job_in_a_browser(connected_badly, contents):
    connected_badly.write_text(contents)
    init_db()
    with session_scope() as db:
        db.add(Video(source="local", source_id=uuid.uuid4().hex, source_url="a", title="Live",
                     status=VideoStatus.PUBLISHED, youtube_video_id="abc123", meta={}))
    assert "error" not in scheduler.analytics_pull_job()


def test_setup_messages_do_not_promise_a_browser_or_a_page(tmp_path, monkeypatch):
    _no_browser(monkeypatch)
    monkeypatch.setattr(settings, "youtube_client_secrets", str(tmp_path / "absent.json"))
    monkeypatch.setattr(settings, "youtube_token_path", str(tmp_path / "absent_token.json"))
    with pytest.raises(RuntimeError) as raised:
        YouTubePublisher()._client()
    assert "localhost" not in str(raised.value)
    assert "first publish" not in str(raised.value)
    assert "will prompt OAuth" not in (ROOT / "scripts" / "termux_setup.sh").read_text()


# ---------------------------------------------------------------- interrupted uploads
def _interrupted_upload(tmp_path) -> str:
    video_id = _ready_row(tmp_path, clip_rendered=True)
    with session_scope() as db:
        db.get(Video, video_id).status = VideoStatus.PUBLISHING
    return video_id


def test_startup_gives_an_interrupted_upload_a_way_forward(tmp_path, real_mode):
    video_id = _interrupted_upload(tmp_path)
    with TestClient(app):
        pass
    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == VideoStatus.FAILED
        assert "check the channel" in video.error
    assert real_mode == []


def test_an_interrupted_upload_is_never_retried_with_nobody_looking(tmp_path, real_mode, monkeypatch):
    # It may have finished before the crash, so going back to the queue could post it twice.
    _empty_queue(monkeypatch)
    _interrupted_upload(tmp_path)
    with TestClient(app):
        pass
    assert "skipped" in scheduler.publish_job()
    assert real_mode == []


def test_an_interrupted_upload_can_be_retried_by_hand(tmp_path, real_mode):
    video_id = _interrupted_upload(tmp_path)
    assert pipeline.fail_interrupted_uploads() >= 1
    assert pipeline.transform_task(video_id)["ok"] is True
    assert pipeline.publish_task(video_id)["ok"] is True
    assert len(real_mode) == 1
    with session_scope() as db:
        assert db.get(Video, video_id).status == VideoStatus.PUBLISHED


def test_a_startup_recovers_uploads_even_if_it_cannot_retire_fake_rows(tmp_path, real_mode, monkeypatch):
    def fail():
        raise RuntimeError("database is locked")

    monkeypatch.setattr(pipeline, "reject_mock_rows", fail)
    video_id = _interrupted_upload(tmp_path)
    with TestClient(app):
        pass
    with session_scope() as db:
        assert db.get(Video, video_id).status == VideoStatus.FAILED


def test_a_startup_that_cannot_recover_uploads_still_starts(monkeypatch):
    def fail():
        raise RuntimeError("database is locked")

    monkeypatch.setattr(pipeline, "fail_interrupted_uploads", fail)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200


# ------------------------------------------------- interrupted uploads and clip re-runs
def _stub_clipper(tmp_path, monkeypatch, *moments) -> list:
    """The clipper with its paid and slow steps stubbed. Returns the moments it renders."""
    rendered = []

    def render(src, info, signals, moment, words, out_path, edit=None):
        rendered.append(moment)
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(b"v" * 2000)
        return SimpleNamespace(duration=moment.duration)

    monkeypatch.setattr(settings, "content_dir", str(tmp_path / "content"))
    monkeypatch.setattr(clip_job, "require_tools", lambda: None)
    monkeypatch.setattr(clip_job, "probe", lambda path: MediaInfo(duration=120.0, width=1920, height=1080, fps=30.0, has_audio=False))
    monkeypatch.setattr(clip_job, "transcribe", lambda path, info: None)
    monkeypatch.setattr(clip_job, "analyse", lambda path, info: None)
    monkeypatch.setattr(clip_job, "pick_visual", lambda *a, **k: list(moments))
    monkeypatch.setattr(clip_job, "render_moment", render)
    return rendered


def _long_video(tmp_path) -> SourceVideo:
    init_db()
    path = tmp_path / f"{uuid.uuid4().hex}.mp4"
    path.write_bytes(b"x" * 2000)
    return SourceVideo(path=str(path), title="Talk", source="local", source_id=uuid.uuid4().hex)


def _interrupted_clip(source: SourceVideo) -> str:
    """A clip whose upload was cut off, after the startup sweep has seen it."""
    video_id = clip_job.clip_source(source, auto_queue=True)["clips"][0]["id"]
    with session_scope() as db:
        db.get(Video, video_id).status = VideoStatus.PUBLISHING
    pipeline.fail_interrupted_uploads()
    return video_id


def test_a_resumed_clip_job_cannot_post_an_interrupted_upload_again(tmp_path, real_mode, monkeypatch):
    # Clip one can be uploading while the job is still on clip two, so one stop catches both.
    _empty_queue(monkeypatch)
    monkeypatch.setattr(settings, "uploads_per_day", 10_000)
    _stub_clipper(tmp_path, monkeypatch, Moment(10, 40, kind="visual"))
    source = _long_video(tmp_path)
    monkeypatch.setattr(clip_job, "fetch", lambda _: source)
    with session_scope() as db:
        db.query(ClipJob).delete()
    job_id = clip_job.enqueue(source.path, auto_queue=True)
    clip_job.clip_queue_job()
    with session_scope() as db:
        job = db.get(ClipJob, job_id)
        video_id = job.result["clips"][0]["id"]
        job.status = "running"
        db.get(Video, video_id).status = VideoStatus.PUBLISHING

    pipeline.fail_interrupted_uploads()
    assert clip_job.clip_queue_job()["processed"] == 1

    assert "skipped" in scheduler.publish_job()
    assert real_mode == []
    # Retry is what puts it back, so the job above was not skipped for some other reason.
    assert pipeline.transform_task(video_id)["ok"] is True
    assert scheduler.publish_job()["ok"] is True
    assert len(real_mode) == 1


@pytest.mark.parametrize("auto_queue", [True, False])
def test_a_re_run_leaves_an_interrupted_upload_alone(tmp_path, real_mode, monkeypatch, auto_queue):
    rendered = _stub_clipper(tmp_path, monkeypatch, Moment(10, 40, kind="visual"))
    source = _long_video(tmp_path)
    video_id = _interrupted_clip(source)
    rendered.clear()

    result = clip_job.clip_source(source, auto_queue=auto_queue)

    assert result["ok"] and result["clips"] == []
    assert any("check the channel" in warning.lower() for warning in result["warnings"])
    # A render here would also repeat the AI edit pass for a speech clip.
    assert rendered == []
    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == VideoStatus.FAILED
        assert "check the channel" in video.error


def test_a_re_run_does_not_cut_a_near_copy_of_an_interrupted_upload(tmp_path, real_mode, monkeypatch):
    _stub_clipper(tmp_path, monkeypatch, Moment(11.3, 40.0, kind="visual"))
    source = _long_video(tmp_path)
    _interrupted_clip(source)

    rendered = _stub_clipper(tmp_path, monkeypatch, Moment(14.9, 40.0, kind="visual"))
    result = clip_job.clip_source(source, auto_queue=True)

    assert rendered == [] and result["clips"] == []
    assert any("repeats clip" in warning for warning in result["warnings"])


def test_a_late_render_cannot_undo_an_interrupted_upload(tmp_path, real_mode, monkeypatch):
    # scripts/clip.py is its own process, so its render can finish after a restart's sweep.
    moment = Moment(10, 40, kind="visual")
    _stub_clipper(tmp_path, monkeypatch, moment)
    source = _long_video(tmp_path)
    video_id = _interrupted_clip(source)

    saved_id, status = clip_job._save_clip(source, moment, source.path, 30.0, language="", auto_queue=True)

    assert (saved_id, status) == (video_id, VideoStatus.FAILED)
    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == VideoStatus.FAILED
        assert video.upload_interrupted
        assert "check the channel" in video.error


def test_retry_is_what_ends_the_hold_on_an_interrupted_upload(tmp_path, real_mode, monkeypatch):
    rendered = _stub_clipper(tmp_path, monkeypatch, Moment(10, 40, kind="visual"))
    source = _long_video(tmp_path)
    video_id = _interrupted_clip(source)
    rendered.clear()

    assert pipeline.transform_task(video_id)["ok"] is True

    with session_scope() as db:
        video = db.get(Video, video_id)
        assert video.status == VideoStatus.TRANSFORMED
        assert not video.upload_interrupted
    # The same re-run as before now finds a clip someone chose, which it also keeps.
    assert clip_job.clip_source(source, auto_queue=True)["clips"][0]["id"] == video_id
    assert rendered == []


def test_retry_after_the_file_is_lost_lets_a_re_run_restore_it(tmp_path, real_mode, monkeypatch):
    # Pressing Retry says the channel was checked, even if the retry itself cannot finish.
    rendered = _stub_clipper(tmp_path, monkeypatch, Moment(10, 40, kind="visual"))
    source = _long_video(tmp_path)
    video_id = _interrupted_clip(source)
    with session_scope() as db:
        os.unlink(db.get(Video, video_id).transformed_path)
    rendered.clear()

    assert pipeline.transform_task(video_id)["ok"] is False
    assert clip_job.clip_source(source, auto_queue=True)["clips"][0]["id"] == video_id

    assert len(rendered) == 1
    with session_scope() as db:
        assert db.get(Video, video_id).status == VideoStatus.TRANSFORMED
