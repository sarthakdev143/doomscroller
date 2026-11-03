"""What actually reaches the uploader, whichever path a video took to get there."""
import json
import os
import threading

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import db as app_db
from app.clipper import broll
from app.config import settings
from app.db import init_db, session_scope
from app.models import Base, MetadataDraft, Video, VideoStatus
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
        "tags": ["<heat>", *[f"a long hand written tag number {i}" for i in range(14)]],
    })
    assert response.status_code == 200
    with session_scope() as db:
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


# ------------------------------------------------------------- required credit
_CC_CLIP_META = {
    "clip_rendered": True, "clip_kind": "speech", "clip_parent": "abc",
    "clip_source_title": "The Heat Problem", "clip_source_license": "CC BY 4.0",
    "clip_source_license_url": "", "clip_source_credit": "",
    "clip_stock_credit": "Stock video from Pexels: Ana.",
    "clip_topic_tags": ["extreme heat"],
    "llm_title": "Heat Is a Silent Killer", "llm_description": "Why heat kills.",
}
_REQUIRED = [
    'Source: "The Heat Problem" by Jane Doe (@janedoe) on YouTube',
    "https://www.youtube.com/watch?v=abc",
    "Licensed under CC BY 4.0: https://creativecommons.org/licenses/by/4.0/",
    "Edited from the original: cut down and reframed to vertical, with captions and graphics added.",
    "Stock video from Pexels: Ana.",
]


def _cc_clip(tmp_path, **fields):
    return _video(tmp_path, author="@janedoe", author_name="Jane Doe", meta=dict(_CC_CLIP_META), **fields)


def _carries_the_whole_credit(description):
    return all(line in description for line in _REQUIRED)


def _edit(video_id, **body):
    from fastapi.testclient import TestClient
    from app.main import app
    response = TestClient(app).put(f"/metadata/{video_id}", json=body)
    assert response.status_code == 200
    return response.json()


def _stored_draft(video_id):
    with session_scope() as db:
        draft = db.execute(select(MetadataDraft).where(MetadataDraft.video_id == video_id)).scalar_one()
        return draft.description, draft.edited


def test_an_owner_who_deletes_the_credit_still_uploads_with_it(tmp_path, uploader):
    video_id = _cc_clip(tmp_path)
    pipeline.generate_metadata_for_video(video_id)
    _edit(video_id, title="My title", description="My own words.")
    assert pipeline.publish_task(video_id)["ok"]
    sent = uploader.uploads[0]["description"]
    assert sent.startswith("My own words.") and _carries_the_whole_credit(sent)
    assert uploader.uploads[0]["title"] == "My title"


def test_saving_an_edit_shows_the_owner_the_credit_it_keeps(tmp_path):
    video_id = _cc_clip(tmp_path)
    saved = _edit(video_id, description="My own words.")
    assert _carries_the_whole_credit(saved["description"])
    description, edited = _stored_draft(video_id)
    assert edited and description == saved["description"]


def test_an_edit_that_keeps_the_credit_is_left_as_written(tmp_path):
    video_id = _cc_clip(tmp_path)
    pipeline.generate_metadata_for_video(video_id)
    generated, _ = _stored_draft(video_id)
    edited = generated.replace("Why heat kills.", "Heat kills more people than floods.")
    assert _edit(video_id, description=edited)["description"] == edited


def test_a_partly_deleted_credit_comes_back_whole_and_once(tmp_path):
    video_id = _cc_clip(tmp_path)
    pipeline.generate_metadata_for_video(video_id)
    generated, _ = _stored_draft(video_id)
    description = _edit(video_id, description=generated.replace(_REQUIRED[2], ""))["description"]
    assert _carries_the_whole_credit(description)
    assert all(description.count(line) == 1 for line in _REQUIRED)


def test_credit_survives_an_edit_that_fills_the_whole_limit(tmp_path):
    video_id = _cc_clip(tmp_path)
    description = _edit(video_id, description="श" * 3000)["description"]
    assert _carries_the_whole_credit(description) and len(description.encode("utf-8")) <= 5000


def test_rerender_replaces_a_stale_stock_credit_in_an_edited_draft(tmp_path):
    video_id = _cc_clip(tmp_path)
    pipeline.generate_metadata_for_video(video_id)
    generated, _ = _stored_draft(video_id)
    _edit(video_id, description=generated.replace("Why heat kills.", "My words."))
    with session_scope() as db:
        video = db.get(Video, video_id)
        video.meta = {**video.meta, "clip_stock_credit": "Stock video from Pixabay: Bea."}
    assert pipeline.generate_metadata_for_video(video_id)["skipped"]
    description, edited = _stored_draft(video_id)
    assert edited and description.startswith("My words.")
    assert "Stock video from Pixabay: Bea." in description and "Ana" not in description


def test_rerender_without_stock_removes_the_old_stock_credit(tmp_path):
    video_id = _cc_clip(tmp_path)
    _edit(video_id, description="My words.\n\nStock video from Pexels: Ana.")
    with session_scope() as db:
        video = db.get(Video, video_id)
        video.meta = {**video.meta, "clip_stock_credit": ""}
    pipeline.generate_metadata_for_video(video_id)
    assert "Pexels" not in _stored_draft(video_id)[0]


def test_an_owners_own_line_about_stock_footage_is_kept(tmp_path):
    video_id = _cc_clip(tmp_path)
    line = "Stock video from my own library, shot in Pune, used with thanks to Ravi."
    description = _edit(video_id, description=f"Great clip.\n{line}")["description"]
    assert description.startswith(f"Great clip.\n{line}")
    assert all(description.count(required) == 1 for required in _REQUIRED)


@pytest.mark.parametrize("old", [("Ana",), ("Ana", "Bea"), ()])
@pytest.mark.parametrize("library", [broll.PEXELS, broll.PIXABAY])
def test_every_stock_line_the_clipper_writes_can_be_replaced(tmp_path, library, old):
    video_id = _cc_clip(tmp_path)
    description = _edit(video_id, description=f"My words.\n{broll.credit_line(old, library)}")["description"]
    assert description.startswith("My words.\n\n") and description.count("Stock video from") == 1
    assert description.count("Stock video from Pexels: Ana.") == 1


def test_a_row_from_before_stock_credits_were_kept_apart_loses_nothing(tmp_path):
    meta = {"clip_rendered": True, "llm_title": "T", "llm_description": ""}
    video_id = _video(tmp_path, author="bob", meta=meta)
    _set_draft(video_id, title="T", description="Stock video from Pexels: Ana.", tags=[], edited=True)
    pipeline.generate_metadata_for_video(video_id)
    assert "Stock video from Pexels: Ana." in _stored_draft(video_id)[0]


_LEGACY_LONG_VIDEO_TEXT = "SUBSCRIBE! Sponsored by NordVPN. 00:00 Intro 03:12 Heat."
_LEGACY_CLIP_META = {"clip_rendered": True, "clip_kind": "speech", "llm_title": "T", "llm_description": ""}


@pytest.mark.parametrize("with_old_draft", [False, True])
def test_a_clip_saved_with_the_long_videos_description_does_not_upload_it(tmp_path, uploader, with_old_draft):
    video_id = _video(tmp_path, author="j", meta=dict(_LEGACY_CLIP_META),
                      description=f"{_LEGACY_LONG_VIDEO_TEXT} Stock video from Pexels: Ana M. Silva.")
    if with_old_draft:
        _set_draft(video_id, title="T", description=_LEGACY_LONG_VIDEO_TEXT, tags=[])
    assert pipeline.publish_task(video_id)["ok"]
    sent = uploader.uploads[0]["description"]
    assert "NordVPN" not in sent and "00:00" not in sent
    assert "Stock video from Pexels: Ana M. Silva." in sent and "Credit: j (@j) on YouTube" in sent


def test_a_clip_saved_with_the_long_videos_description_falls_back_cleanly(tmp_path, uploader, monkeypatch):
    video_id = _video(tmp_path, author="j", meta=dict(_LEGACY_CLIP_META), description=_LEGACY_LONG_VIDEO_TEXT)

    def broken(*a, **k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(pipeline, "generate_metadata_for_video", broken)
    assert pipeline.publish_task(video_id)["ok"]
    assert "NordVPN" not in uploader.uploads[0]["description"]


def test_a_rerun_does_not_make_an_old_clips_long_description_look_written_for_it(tmp_path, uploader, monkeypatch):
    from app.clipper import job
    from app.clipper.ingest import SourceVideo
    from app.clipper.moments import Moment
    video_id = _video(tmp_path, source="local", source_id="oldrun_10_40", author="j",
                      meta={**_LEGACY_CLIP_META, "clip_parent": "oldrun", "clip_start": 10, "clip_end": 40},
                      description=f"{_LEGACY_LONG_VIDEO_TEXT} Stock video from Pexels: Ana.")
    source = SourceVideo(path=str(tmp_path / "long.mp4"), title="Talk", source="local", source_id="oldrun", author="j")
    rendered = tmp_path / "new.mp4"
    rendered.write_bytes(b"v" * 100)
    job._save_clip(source, Moment(10, 40, title="T", kind="visual"), str(rendered), 30.0, language="", auto_queue=False,
                   credit="Stock video from Pexels: Bea.")
    pipeline.generate_metadata_for_video(video_id)
    with session_scope() as db:
        assert db.get(Video, video_id).meta["clip_source_title"] == "Talk"
    assert pipeline.publish_task(video_id)["ok"]
    sent = uploader.uploads[0]["description"]
    assert "NordVPN" not in sent and "Stock video from Pexels: Bea." in sent and "Ana" not in sent


def test_an_old_clip_with_ai_copy_keeps_it(tmp_path, uploader, monkeypatch):
    words = "Why heat kills. Stock video from Pexels: Ana."
    meta = {**_LEGACY_CLIP_META, "llm_description": words}
    video_id = _video(tmp_path, author="j", meta=meta, description=words)
    assert pipeline.publish_task(video_id)["ok"]
    assert uploader.uploads[0]["description"].startswith(words)
    other = _video(tmp_path, author="j", meta=meta, description=words)
    monkeypatch.setattr(pipeline, "generate_metadata_for_video", lambda *a, **k: {"ok": False})
    assert pipeline.publish_task(other)["ok"]
    assert uploader.uploads[1]["description"].startswith(words)


def test_an_edited_draft_on_an_old_clip_keeps_the_owners_words(tmp_path, uploader):
    video_id = _video(tmp_path, author="j", meta=dict(_LEGACY_CLIP_META), description=_LEGACY_LONG_VIDEO_TEXT)
    _set_draft(video_id, title="T", description="Sponsored, and I want that said.", tags=[], edited=True)
    assert pipeline.publish_task(video_id)["ok"]
    assert uploader.uploads[0]["description"].startswith("Sponsored, and I want that said.")


def test_publish_generates_a_missing_draft_first(tmp_path, uploader):
    video_id = _cc_clip(tmp_path)
    assert pipeline.publish_task(video_id)["ok"]
    upload = uploader.uploads[0]
    assert upload["title"] == "Heat Is a Silent Killer"
    assert "#extremeheat #Shorts" in upload["description"] and _carries_the_whole_credit(upload["description"])
    assert "viral" not in upload["tags"]


def test_credit_survives_metadata_that_cannot_be_generated(tmp_path, uploader, monkeypatch):
    video_id = _cc_clip(tmp_path, description="About heat.")

    def broken(*a, **k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(pipeline, "generate_metadata_for_video", broken)
    assert pipeline.publish_task(video_id)["ok"]
    sent = uploader.uploads[0]["description"]
    assert sent.startswith("About heat.") and _carries_the_whole_credit(sent)
    assert uploader.uploads[0]["tags"] == settings.tags_list


def test_a_description_passed_to_publish_cannot_drop_the_credit(tmp_path, uploader):
    video_id = _cc_clip(tmp_path)
    pipeline.generate_metadata_for_video(video_id)
    assert pipeline.publish_task(video_id, {"description": "Just this."})["ok"]
    sent = uploader.uploads[0]["description"]
    assert sent.startswith("Just this.") and _carries_the_whole_credit(sent)


def test_credit_survives_the_llm_writing_a_description(tmp_path, monkeypatch):
    from app import metadata
    monkeypatch.setattr(metadata, "_call_llm", lambda *a, **k: '{"title":"LLM","description":"LLM desc","tags":[]}')
    monkeypatch.setattr(metadata.settings, "use_llm_metadata", True)
    video_id = _video(tmp_path, author="@janedoe", author_name="Jane Doe",
                      meta={**_CC_CLIP_META, "llm_title": "", "llm_description": ""})
    assert pipeline.generate_metadata_for_video(video_id)["source"] == "llm"
    description, _ = _stored_draft(video_id)
    assert description.startswith("LLM desc") and _carries_the_whole_credit(description)


def test_credit_survives_forced_regeneration(tmp_path):
    video_id = _cc_clip(tmp_path)
    _edit(video_id, description="My words.")
    pipeline.generate_metadata_for_video(video_id, force=True)
    description, edited = _stored_draft(video_id)
    assert not edited and description.startswith("Why heat kills.") and _carries_the_whole_credit(description)


def _upload_with_no_author(tmp_path, uploader, monkeypatch, *, crop, edited, **fields):
    monkeypatch.setattr(settings, "source_crop_top_pct", crop)
    monkeypatch.setattr(settings, "source_crop_bottom_pct", 0.0)
    video_id = _video(tmp_path, author="", **fields)
    if edited:
        _edit(video_id, description="My words.")
    assert pipeline.publish_task(video_id)["ok"]
    return uploader.uploads[0]["description"]


@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize("crop,source_url,credit", [
    # The crop removed the credit in the picture, so the text is all that is left, with or without a link.
    (22.0, "https://snap/x", "Originally posted on Snapchat\nhttps://snap/x"),
    (22.0, "snap/x", "Originally posted on Snapchat\nsnap/x"),
    # The picture still shows the creator, and there is no name to credit.
    (0.0, "https://snap/x", ""),
    (0.0, "snap/x", ""),
])
def test_a_scraped_videos_credit_follows_the_crop_not_the_link(tmp_path, uploader, monkeypatch, edited, crop, source_url, credit):
    description = _upload_with_no_author(tmp_path, uploader, monkeypatch, crop=crop, edited=edited,
                                         source="snapchat", source_url=source_url, meta={})
    if credit:
        assert credit in description
    else:
        assert "Originally posted" not in description and "snap/x" not in description


@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize("crop", [0.0, 22.0])
def test_a_clips_credit_follows_the_link_not_the_crop(tmp_path, uploader, monkeypatch, edited, crop):
    linked = _upload_with_no_author(tmp_path, uploader, monkeypatch, crop=crop, edited=edited, source="vimeo",
                                    source_url="https://vimeo.com/1", meta={"clip_rendered": True, "clip_kind": "visual"})
    assert "Originally posted on Vimeo\nhttps://vimeo.com/1" in linked
    uploader.uploads.clear()
    local = _upload_with_no_author(tmp_path, uploader, monkeypatch, crop=crop, edited=edited, source="local",
                                   source_url="talk.mp4", meta={"clip_rendered": True, "clip_kind": "visual"})
    assert "Originally posted" not in local and "Reposted content" not in local and "talk.mp4" not in local


_AI_CLIP_META = {"clip_rendered": True, "clip_kind": "speech", "llm_title": "AI title", "llm_description": "AI words",
                 "clip_topic_tags": ["heat"]}


def test_an_edited_description_is_kept_when_only_the_tags_are_saved_later(tmp_path, uploader):
    video_id = _video(tmp_path, meta=dict(_AI_CLIP_META))
    _edit(video_id, description="My words.")
    _edit(video_id, tags=["fire"])
    pipeline.publish_task(video_id)
    assert uploader.uploads[0]["description"].startswith("My words.") and uploader.uploads[0]["tags"] == ["fire"]


@pytest.mark.parametrize("field,value", [("tags", ["fire"]), ("title", "Owner title"), ("description", "My words.")])
def test_saving_one_field_with_no_draft_yet_does_not_blank_the_others(tmp_path, uploader, field, value):
    video_id = _video(tmp_path, author="j", meta=dict(_AI_CLIP_META))
    saved = _edit(video_id, **{field: value})
    assert pipeline.publish_task(video_id)["ok"]
    upload = uploader.uploads[0]
    assert saved["title"] == upload["title"] == (value if field == "title" else "AI title")
    assert upload["tags"] == (value if field == "tags" else ["shorts"])
    if field == "description":
        assert upload["description"].startswith("My words.")
    else:
        assert upload["description"].startswith("AI words\n\n#heat #Shorts\n\nCredit: j (@j) on YouTube")


def test_saving_every_field_asks_no_llm(tmp_path, monkeypatch):
    calls = _counting_llm(monkeypatch)
    video_id = _video(tmp_path, author="j", meta={})
    assert _edit(video_id, title="T", description="D", tags=["t"])["title"] == "T"
    assert calls == []
    assert _edit(_video(tmp_path, author="j", meta={}), tags=["t"])["title"] == "LLM title 1"


def test_publish_button_refreshes_a_stale_generated_draft_like_the_schedule_does(tmp_path, uploader):
    # A draft from older code must not upload its old copy, or a second copy of the credit.
    video_id = _cc_clip(tmp_path)
    _set_draft(video_id, title="Old title #Shorts", description="Why heat kills.\n\n#Shorts #viral\n\nCredit: Jane on Youtube",
               tags=["viral"])
    assert pipeline.publish_task(video_id)["ok"]
    upload = uploader.uploads[0]
    assert upload["title"] == "Heat Is a Silent Killer" and "viral" not in upload["description"]
    assert upload["tags"] != ["viral"] and "Youtube" not in upload["description"]
    assert all(upload["description"].count(line) == 1 for line in _REQUIRED)


def test_an_edited_draft_is_not_regenerated_at_publish(tmp_path, uploader):
    video_id = _cc_clip(tmp_path)
    _edit(video_id, title="Owner's title", description="Owner's words.", tags=["owner"])
    assert pipeline.publish_task(video_id)["ok"]
    upload = uploader.uploads[0]
    assert upload["title"] == "Owner's title" and upload["tags"] == ["owner"]
    assert upload["description"].startswith("Owner's words.")


# ---------------------------------------------------------------- paid copy
def _counting_llm(monkeypatch):
    from app import metadata
    calls = []

    def reply(system, user):
        calls.append(user)
        return json.dumps({"title": f"LLM title {len(calls)}", "description": f"LLM words {len(calls)}", "tags": ["heat"]})

    monkeypatch.setattr(metadata, "_call_llm", reply)
    monkeypatch.setattr(metadata.settings, "use_llm_metadata", True)
    return calls


def test_publish_uploads_the_llm_draft_the_owner_saw_without_paying_again(tmp_path, uploader, monkeypatch):
    calls = _counting_llm(monkeypatch)
    video_id = _video(tmp_path, author="bob", meta={})
    pipeline.generate_metadata_for_video(video_id)  # what the transform step does
    assert pipeline.publish_task(video_id)["ok"]
    upload = uploader.uploads[0]
    assert len(calls) == 1 and upload["title"] == "LLM title 1"
    assert upload["description"].startswith("LLM words 1") and "Credit: bob (@bob) on YouTube" in upload["description"]


def test_publish_still_asks_the_llm_when_there_is_no_draft(tmp_path, uploader, monkeypatch):
    calls = _counting_llm(monkeypatch)
    assert pipeline.publish_task(_video(tmp_path, author="bob", meta={}))["ok"]
    assert len(calls) == 1 and uploader.uploads[0]["title"] == "LLM title 1"


def test_an_llm_draft_is_kept_even_if_the_llm_has_since_gone(tmp_path, uploader, monkeypatch):
    _counting_llm(monkeypatch)
    video_id = _video(tmp_path, author="bob", meta={})
    pipeline.generate_metadata_for_video(video_id)
    from app import metadata
    monkeypatch.setattr(metadata, "_call_llm", lambda *a, **k: None)
    assert pipeline.publish_task(video_id)["ok"]
    assert uploader.uploads[0]["title"] == "LLM title 1"


def test_an_edited_llm_draft_still_has_its_stored_credit_refreshed(tmp_path, uploader, monkeypatch):
    calls = _counting_llm(monkeypatch)
    video_id = _video(tmp_path, author="bob", meta={"clip_stock_credit": "Stock video from Pexels: Ana."})
    pipeline.generate_metadata_for_video(video_id)
    _edit(video_id, description="My words.")
    with session_scope() as db:
        video = db.get(Video, video_id)
        video.meta = {**video.meta, "clip_stock_credit": "Stock video from Pexels: Bea."}
    assert pipeline.publish_task(video_id)["ok"]
    assert len(calls) == 1 and "Bea" in _stored_draft(video_id)[0] and "Ana" not in _stored_draft(video_id)[0]


def test_a_kept_llm_draft_still_has_its_stored_credit_refreshed(tmp_path, uploader, monkeypatch):
    calls = _counting_llm(monkeypatch)
    video_id = _video(tmp_path, author="bob", meta={"clip_stock_credit": "Stock video from Pexels: Ana."})
    pipeline.generate_metadata_for_video(video_id)
    with session_scope() as db:
        video = db.get(Video, video_id)
        video.meta = {**video.meta, "clip_stock_credit": "Stock video from Pexels: Bea."}
    assert pipeline.publish_task(video_id)["ok"]
    stored = _stored_draft(video_id)[0]
    assert len(calls) == 1 and "Bea" in stored and "Ana" not in stored
    assert stored == uploader.uploads[0]["description"]


def test_asking_for_a_new_draft_still_asks_the_llm_again(tmp_path, monkeypatch):
    calls = _counting_llm(monkeypatch)
    video_id = _video(tmp_path, author="bob", meta={})
    pipeline.generate_metadata_for_video(video_id)
    assert pipeline.generate_metadata_for_video(video_id)["title"] == "LLM title 2"
    assert len(calls) == 2


def test_a_regeneration_that_falls_back_to_rules_can_refresh_again(tmp_path, uploader, monkeypatch):
    # Provenance follows the latest copy, so a rule-written draft is not treated as paid for.
    from app import metadata
    calls = _counting_llm(monkeypatch)
    video_id = _video(tmp_path, author="bob", meta={})
    pipeline.generate_metadata_for_video(video_id)
    monkeypatch.setattr(metadata, "_call_llm", lambda *a, **k: None)
    pipeline.generate_metadata_for_video(video_id, force=True)
    monkeypatch.setattr(metadata, "_call_llm", lambda *a, **k: calls.append("again") or '{"title":"LLM again","description":"D","tags":[]}')
    assert pipeline.publish_task(video_id)["ok"]
    assert calls[-1] == "again" and uploader.uploads[0]["title"] == "LLM again"


def test_a_stale_draft_of_free_copy_still_refreshes_with_the_llm_installed(tmp_path, uploader, monkeypatch):
    calls = _counting_llm(monkeypatch)
    video_id = _cc_clip(tmp_path)
    _set_draft(video_id, title="Old title #Shorts", description="Why heat kills.\n\n#Shorts #viral", tags=["viral"])
    assert pipeline.publish_task(video_id)["ok"]
    assert uploader.uploads[0]["title"] == "Heat Is a Silent Killer" and calls == []


def test_a_refused_publish_regenerates_nothing(tmp_path, uploader, monkeypatch):
    calls = _counting_llm(monkeypatch)
    video_id = _video(tmp_path, author="bob", meta={})

    monkeypatch.setattr(pipeline.quota, "remaining", lambda db: 0)
    assert pipeline.publish_task(video_id)["error"] == "daily quota exhausted"
    monkeypatch.setattr(pipeline.quota, "remaining", lambda db: 5)

    with session_scope() as db:
        path = db.get(Video, video_id).transformed_path
    os.unlink(path)
    assert "missing from disk" in pipeline.publish_task(video_id)["error"]

    untransformed = _video(tmp_path, author="bob", meta={}, transformed_path=None)
    assert pipeline.publish_task(untransformed)["error"] == "video not transformed yet"

    assert calls == [] and uploader.uploads == []


# ---------------------------------------------------------------- one upload per video
def _llm_that_runs(monkeypatch, during):
    """z-ai takes up to a minute, so anything can happen while it thinks. ``during`` runs once."""
    from app import metadata
    calls = []

    def reply(system, user):
        calls.append(user)
        if len(calls) == 1:
            during()
        return json.dumps({"title": f"LLM title {len(calls)}", "description": "LLM words", "tags": ["heat"]})

    monkeypatch.setattr(metadata, "_call_llm", reply)
    monkeypatch.setattr(metadata.settings, "use_llm_metadata", True)
    return calls


def test_a_second_publish_while_the_draft_is_generating_is_refused(tmp_path, uploader, monkeypatch):
    video_id = _video(tmp_path, author="bob", meta={})
    second = []
    calls = _llm_that_runs(monkeypatch, lambda: second.append(pipeline.publish_task(video_id)))
    assert pipeline.publish_task(video_id)["ok"]
    assert second == [{"ok": False, "error": "cannot publish from status=publishing"}]
    assert len(calls) == 1 and [upload["title"] for upload in uploader.uploads] == ["LLM title 1"]


def test_the_publish_button_says_no_while_a_publish_is_generating_its_draft(tmp_path, uploader, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    video_id = _video(tmp_path, author="bob", meta={})
    responses = []
    _llm_that_runs(monkeypatch, lambda: responses.append(TestClient(app).post(f"/videos/{video_id}/publish", json={})))
    assert pipeline.publish_task(video_id)["ok"]
    assert responses[0].status_code == 400 and "status=publishing" in responses[0].json()["detail"]
    assert len(uploader.uploads) == 1


def test_two_publishes_that_both_passed_the_checks_upload_once(tmp_path, uploader, monkeypatch):
    # A real file, because in-memory SQLite is one connection that threads would share.
    engine = create_engine(f"sqlite:///{tmp_path}/race.db", connect_args={"check_same_thread": False, "timeout": 30})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(app_db, "SessionLocal", sessionmaker(bind=engine, autoflush=False, expire_on_commit=False))
    video_id = _video(tmp_path, author="bob", meta={})
    both_checked = threading.Barrier(2, timeout=20)
    monkeypatch.setattr(pipeline.quota, "remaining", lambda db: both_checked.wait() + 1)
    results = []
    threads = [threading.Thread(target=lambda: results.append(pipeline.publish_task(video_id))) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sorted(result["ok"] for result in results) == [False, True]
    assert len(uploader.uploads) == 1
    engine.dispose()


def test_an_edit_saved_while_the_draft_is_generating_is_what_uploads(tmp_path, uploader, monkeypatch):
    video_id = _video(tmp_path, author="bob", meta={})
    _set_draft(video_id, title="Generated", description="Generated words", tags=["a"], source="fallback")
    _llm_that_runs(monkeypatch, lambda: _edit(video_id, title="Owner title", description="Owner words", tags=["o"]))
    assert pipeline.publish_task(video_id)["ok"]
    upload = uploader.uploads[0]
    assert upload["title"] == "Owner title" and upload["tags"] == ["o"]
    assert upload["description"].startswith("Owner words") and "Credit: bob (@bob) on YouTube" in upload["description"]
    description, edited = _stored_draft(video_id)
    assert edited and description.startswith("Owner words")


def test_an_edit_saved_while_the_draft_is_generating_gets_the_current_credit(tmp_path, monkeypatch):
    video_id = _video(tmp_path, author="bob", meta={})

    def edit_and_change_the_stock():
        _edit(video_id, description="Owner words")
        with session_scope() as db:
            video = db.get(Video, video_id)
            video.meta = {**video.meta, "clip_stock_credit": "Stock video from Pexels: Bea."}

    _llm_that_runs(monkeypatch, edit_and_change_the_stock)
    assert pipeline.generate_metadata_for_video(video_id)["skipped"] == "user-edited draft"
    description, edited = _stored_draft(video_id)
    assert edited and description.startswith("Owner words") and "Stock video from Pexels: Bea." in description


@pytest.mark.parametrize("status", [
    VideoStatus.PENDING, VideoStatus.APPROVED, VideoStatus.PUBLISHING, VideoStatus.PUBLISHED, VideoStatus.FAILED,
])
def test_only_a_video_that_is_ready_can_be_published(tmp_path, uploader, status):
    video_id = _video(tmp_path, author="bob", meta={}, status=status)
    with session_scope() as db:
        # Cleanup deletes a published video's file, and that must not make it look failed.
        os.unlink(db.get(Video, video_id).transformed_path)
    assert pipeline.publish_task(video_id) == {"ok": False, "error": f"cannot publish from status={status.value}"}
    assert uploader.uploads == []
    with session_scope() as db:
        assert db.get(Video, video_id).status == status


def test_a_refused_publish_leaves_the_video_ready(tmp_path, uploader, monkeypatch):
    video_id = _video(tmp_path, author="bob", meta={})
    monkeypatch.setattr(pipeline.quota, "remaining", lambda db: 0)
    assert not pipeline.publish_task(video_id)["ok"]
    with session_scope() as db:
        assert db.get(Video, video_id).status == VideoStatus.TRANSFORMED


def test_a_database_error_after_the_claim_does_not_strand_the_video(tmp_path, uploader, monkeypatch):
    video_id = _video(tmp_path, author="bob", meta={})

    def locked(*args):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(pipeline, "with_credit", locked)
    result = pipeline.publish_task(video_id)
    assert not result["ok"] and result["retryable"] and uploader.uploads == []
    with session_scope() as db:
        assert db.get(Video, video_id).status == VideoStatus.TRANSFORMED
