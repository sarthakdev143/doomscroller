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


def test_hand_edits_are_held_to_youtubes_rules(tmp_path):
    from fastapi.testclient import TestClient
    from app.main import app
    video_id = _video(tmp_path)
    response = TestClient(app).put(f"/metadata/{video_id}", json={
        "title": "I <3 this " + "word " * 60,
        "description": "Love it <3\n\n" + "श" * 3000,
        "tags": ["<heat>", *[f"a long hand written tag number {i}" for i in range(14)]] ,
    })
    assert response.status_code == 200
    with session_scope() as db:
        from sqlalchemy import select
        draft = db.execute(select(MetadataDraft).where(MetadataDraft.video_id == video_id)).scalar_one()
        assert draft.edited and len(draft.title) <= 100 and "<" not in draft.title
        assert "<" not in draft.description and len(draft.description.encode("utf-8")) <= 5000
        assert draft.tags[0] == "heat" and sum(len(t) + 3 for t in draft.tags) <= 500


def _publisher_body(monkeypatch, tmp_path, **fields):
    """The request body the real publisher would send, with Google's client stubbed out."""
    import googleapiclient.http
    from app.publishers.youtube_publisher import YouTubePublisher

    sent = {}

    class Request:
        def next_chunk(self):
            return None, {"id": "YT123"}

    class Videos:
        def insert(self, part, body, media_body):
            sent.update(body)
            return Request()

    class Client:
        def videos(self):
            return Videos()

    publisher = YouTubePublisher()
    monkeypatch.setattr(publisher, "_client", lambda: Client())
    monkeypatch.setattr(googleapiclient.http, "MediaFileUpload", lambda *a, **k: object())
    publisher.upload(file_path=str(tmp_path / "x.mp4"), category=22, privacy="private", **fields)
    return sent["snippet"]


def test_publisher_is_the_last_guard_on_youtubes_rules(monkeypatch, tmp_path):
    snippet = _publisher_body(
        monkeypatch, tmp_path, title="I <3 this " + "word " * 60, description="Love <3 " + "श" * 3000,
        tags=["<heat>", *[f"a long tag about the heat number {i}" for i in range(100)]],
    )
    assert "<" not in snippet["title"] and len(snippet["title"]) <= 100
    assert "<" not in snippet["description"] and len(snippet["description"].encode("utf-8")) <= 5000
    assert snippet["tags"][0] == "heat"
    assert sum(len(t) + (2 if " " in t else 0) for t in snippet["tags"]) + len(snippet["tags"]) - 1 <= 500


def test_publisher_never_sends_an_empty_title_or_tag_list(monkeypatch, tmp_path):
    snippet = _publisher_body(monkeypatch, tmp_path, title="<>", description="", tags=[])
    assert snippet["title"] == settings.youtube_default_title
    assert "tags" not in snippet
