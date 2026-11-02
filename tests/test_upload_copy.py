"""What actually reaches the uploader, whichever path a video took to get there."""
import pytest

from app.config import settings
from app.db import init_db, session_scope
from app.models import MetadataDraft, Video, VideoStatus
from app.publishers.base import PublishResult
from tasks import pipeline


def setup_module(module):
    init_db()


class _Recorder:
    def __init__(self):
        self.uploads = []

    def upload(self, **fields):
        self.uploads.append(fields)
        return PublishResult(video_id="YT123", status="uploaded", raw={})


@pytest.fixture
def uploader(monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr(pipeline, "get_publisher", lambda: recorder)
    monkeypatch.setattr(settings, "enable_publish", True)
    return recorder


_counter = iter(range(10_000))


def _video(tmp_path, **fields):
    number = next(_counter)
    path = tmp_path / f"finished{number}.mp4"
    path.write_bytes(b"v" * 100)
    values = dict(
        source="youtube", source_id=f"upload-{number}", source_url="https://www.youtube.com/watch?v=abc",
        title="Heat Is a Silent Killer", description="", status=VideoStatus.TRANSFORMED,
        local_path=str(path), transformed_path=str(path),
    )
    values.update(fields)
    with session_scope() as db:
        video = Video(**values)
        db.add(video)
        db.flush()
        return video.id


def _set_draft(video_id, **fields):
    with session_scope() as db:
        db.add(MetadataDraft(video_id=video_id, **{"title": "", "description": "", "tags": [], **fields}))


def test_upload_without_a_draft_has_no_hashtag_in_its_title(tmp_path, uploader, monkeypatch):
    video_id = _video(tmp_path)
    monkeypatch.setattr(pipeline, "generate_metadata_for_video", lambda *a, **k: {"ok": False})
    assert pipeline.publish_task(video_id)["ok"]
    assert uploader.uploads[0]["title"] == "Heat Is a Silent Killer"
