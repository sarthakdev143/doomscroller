"""Fetch here, render elsewhere: ``standalone.prepare_source`` describes a fetched source, and
``clip_to_directory(..., prepared=...)`` renders a copy of it with the source's own title and keywords rather than
its file name's. Also ``capabilities()``, which a remote renderer compares with the dispatcher's. No ffmpeg, no
network."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.clipper import standalone
from app.clipper.ingest import SourceVideo
from app.config import settings
from tests.test_clipper_saas import INFO, _seam


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "content_dir", str(tmp_path / "content"))


def test_prepare_source_fetches_into_the_cache_and_describes_it(tmp_path, monkeypatch):
    seen = {}

    def fetch(source):
        seen["content_dir"] = settings.content_dir
        p = Path(settings.content_dir) / "long" / "abc.mp4"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"v" * 10)
        return SourceVideo(path=str(p), title="Big Talk", description="All about money", author="chan",
                           author_name="Chan", url="https://www.youtube.com/watch?v=abc", source="youtube",
                           source_id="abc", keywords=["money", "tips"])

    monkeypatch.setattr(standalone, "fetch", fetch)
    monkeypatch.setattr(standalone, "probe", lambda p: INFO)
    monkeypatch.setattr(standalone, "require_tools", lambda: None)
    before = settings.content_dir
    out = standalone.prepare_source("https://www.youtube.com/watch?v=abc", tmp_path / "work")
    assert seen["content_dir"] == str((tmp_path / "work").resolve()) and settings.content_dir == before
    assert out["title"] == "Big Talk" and out["keywords"] == ["money", "tips"] and out["source_id"] == "abc"
    assert out["duration_s"] == 600.0 and out["size_bytes"] == 10 and Path(out["path"]).is_file()
    assert out["title_from_filename"] is False


def test_prepare_source_maps_fetch_failures_like_a_run(tmp_path, monkeypatch):
    from app.clipper.ingest import IngestError

    def broken(source):
        raise IngestError("download failed: private video")

    monkeypatch.setattr(standalone, "fetch", broken)
    with pytest.raises(standalone.ClipError) as err:
        standalone.prepare_source("https://youtu.be/x", tmp_path / "work")
    assert err.value.code == "fetch_failed"


def test_a_prepared_source_keeps_its_own_title_and_keywords(monkeypatch, tmp_path):
    calls = _seam(monkeypatch, tmp_path)
    # The copy on this machine has a meaningless name; fetch() would title it from that name.
    monkeypatch.setattr(standalone, "fetch", lambda s: SourceVideo(path=s, title="source", source="local",
                                                                    source_id="sha1:zz", title_from_filename=True))
    copy = tmp_path / "source.mp4"
    copy.write_bytes(b"v")
    prepared = {"title": "Big Talk", "description": "All about money", "author": "", "author_name": "Chan",
                "url": "https://www.youtube.com/watch?v=abc", "source": "youtube", "source_id": "abc",
                "keywords": ["Money Talk"], "title_from_filename": False}
    result = standalone.clip_to_directory(str(copy), tmp_path / "out", count=1, prepared=prepared)
    assert result["source"]["title"] == "Big Talk" and result["source"]["author"] == "Chan"
    shown = calls["produce"][0]
    assert shown["max_sec"] == 60
    # Without AI tags the hashtags come from the source's keywords: the prepared ones, not the file's (none).
    monkeypatch.setattr(standalone, "pick_visual", lambda *a, **k: [standalone.Moment(10.0, 40.0, kind="visual")])
    result = standalone.clip_to_directory(str(copy), tmp_path / "out2", count=1, prepared=prepared)
    assert result["clips"][0]["hashtags"] == ["#moneytalk", "#shorts"]
    assert result["clips"][0]["title"] == "Big Talk - part 1"


def test_capabilities_name_what_this_configuration_can_do(monkeypatch):
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    monkeypatch.setattr(settings, "sarvam_api_key", "k")
    caps = standalone.capabilities()
    from app.clipper.caption_styles import NAMES
    from app.clipper.languages import CODES

    assert set(caps) == ({"ai", "vision", "deepgram", "whisper", "local_whisper", "sarvam", "sarvam_word_timing", "stock", "giphy",
                          "prompt_search", "formats", "translated_captions", "highlights"}
                         | {f"caption_style_{name}" for name in NAMES}
                         | {f"language_{code}" for code in CODES})
    assert caps["deepgram"] is False and caps["sarvam"] is True and caps["sarvam_word_timing"] is True
    assert caps["prompt_search"] is True and caps["formats"] is True  # what a job's options can ask of this clipper
    assert caps["translated_captions"] is True
