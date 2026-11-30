"""Vimeo links: page links are fetched as player URLs, DRM-only videos and owner-locked ones fail with their own words.

Since 2026 yt-dlp reads a vimeo.com/<id> page through Vimeo's web API, which needs a signed-in client; the player URL
plays an embeddable public video to anyone. Vimeo's HLS master playlist does not declare the FairPlay DRM each
variant carries, so the download tests the format it picks (check_formats) and names DRM when nothing is left.
No network: yt-dlp is faked, and the extractor checks only match URLs against the installed VimeoIE.
"""
from __future__ import annotations

import pytest

from app.clipper import ingest, netguard

PLAYER = "https://player.vimeo.com/video/76979871"
HASHED = "https://player.vimeo.com/video/76979871?h=abcdef1234"

REWRITTEN = [
    ("https://vimeo.com/76979871", PLAYER),
    ("http://vimeo.com/76979871", PLAYER),
    ("https://www.vimeo.com/76979871/", PLAYER),
    ("https://WWW.Vimeo.COM/76979871", PLAYER),
    ("https://vimeo.com./76979871", PLAYER),
    ("https://vimeo.com/76979871?share=copy#t=10", PLAYER),
    ("https://vimeo.com/channels/staffpicks/76979871", PLAYER),
    ("https://vimeo.com/groups/shortfilms/videos/76979871", PLAYER),
    ("https://vimeo.com/album/2838732/video/76979871", PLAYER),
    ("https://vimeo.com/showcase/10677689/video/76979871", PLAYER),
    ("https://vimeo.com/76979871/abcdef1234", HASHED),
    ("https://vimeo.com/76979871/ABCDEF1234?share=copy", HASHED),
    ("https://vimeo.com/76979871?h=abcdef1234", HASHED),
    ("https://vimeo.com/76979871?share=copy&h=abcdef1234", HASHED),
    ("https://vimeo.com/channels/staffpicks/76979871?h=abcdef1234", HASHED),
    ("https://vimeo.com/showcase/10677689/video/76979871/abcdef1234", HASHED),
    # A path hash on the player host would send yt-dlp to the signed-in API too.
    ("https://player.vimeo.com/video/76979871/abcdef1234", HASHED),
    # Free text never reaches the output: a hash that is not 10 hex digits is dropped.
    ("https://vimeo.com/76979871?h=../../admin", PLAYER),
    ("https://vimeo.com/76979871?h=abcdef1234%26x%3D1", PLAYER),
]

UNTOUCHED = [
    PLAYER,
    HASHED,
    "https://player.vimeo.com/video/76979871?autoplay=1",
    "https://vimeo.com/staff",  # a user
    "https://vimeo.com/user12345",
    "https://vimeo.com/staff/videos",
    "https://vimeo.com/channels/staffpicks",  # a bare channel
    "https://vimeo.com/groups/shortfilms",
    "https://vimeo.com/showcase/10677689",
    "https://vimeo.com/album/2838732",
    "https://vimeo.com/ondemand/somefilm",
    "https://vimeo.com/event/5034253",
    "https://vimeo.com/76979871/likes",
    "https://vimeo.com/staff/review/76979871/abcdef1234",
    "https://user:pass@vimeo.com/76979871",  # credentials and ports stay, so validation still refuses them
    "https://vimeo.com:8443/76979871",
    "https://vimeo.com.evil.com/76979871",
    "https://evil.com/vimeo.com/76979871",
    "https://notvimeo.com/76979871",
    "ftp://vimeo.com/76979871",
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "https://youtu.be/dQw4w9WgXcQ",
    "https://www.dropbox.com/s/abc/talk.mp4",
    "not a link",
    "",
]


@pytest.mark.parametrize("link,expected", REWRITTEN)
def test_vimeo_video_pages_become_player_urls(link, expected):
    assert netguard.fetchable_url(link) == expected
    assert netguard.fetchable_url(expected) == expected  # stable


@pytest.mark.parametrize("link", UNTOUCHED)
def test_other_links_are_left_as_they_are(link):
    assert netguard.fetchable_url(link) == link


@pytest.mark.parametrize("expected", sorted({e for _, e in REWRITTEN}))
def test_the_installed_extractor_reads_the_player_page_not_the_signed_in_api(expected):
    from yt_dlp.extractor.vimeo import VimeoIE

    assert VimeoIE.suitable(expected)
    match = VimeoIE._match_valid_url(expected)
    assert match.group("id") == "76979871"
    assert match.group("unlisted_hash") is None  # the ?h= form goes to the player page; a path hash would not
    names = netguard.extractors_for(expected)  # the customer fetch's extractor pinning still covers it
    assert "vimeo" in names and "generic" not in names


def test_only_vimeo_gets_the_format_check():
    assert netguard.needs_format_check(PLAYER) and netguard.needs_format_check("https://vimeo.com/1")
    assert netguard.is_vimeo("https://www.vimeo.com/1")
    for link in ("https://www.youtube.com/watch?v=x", "https://vimeo.com.evil.com/1", "https://notvimeo.com/1", "x"):
        assert not netguard.needs_format_check(link) and not netguard.is_vimeo(link)


def test_ingest_normalises_vimeo_links_through_the_shared_rewrite():
    assert ingest._normalise_url("  https://vimeo.com/76979871/abcdef1234  ") == HASHED
    assert ingest._normalise_url("https://vimeo.com/staff") == "https://vimeo.com/staff"


# ---- the download ---------------------------------------------------------------------------------

def _ydl(monkeypatch, tmp_path, extracted=None, error=None, downloaded=None):
    """yt_dlp.YoutubeDL replaced; returns what it saw (options, urls, calls)."""
    import yt_dlp

    seen: dict = {"urls": [], "calls": []}

    class FakeYDL:
        def __init__(self, options):
            seen["options"] = options

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=False):
            seen["urls"].append(url)
            seen["calls"].append("extract")
            if error:
                raise RuntimeError(error)
            return extracted

        def process_ie_result(self, info, download=True):
            seen["calls"].append("download")
            return downloaded if downloaded is not None else info

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    monkeypatch.setattr(ingest.settings, "content_dir", str(tmp_path))
    alerts: list = []
    monkeypatch.setattr(ingest, "_alert_stale_extractor_once", alerts.append)
    seen["alerts"] = alerts
    return seen


def test_a_vimeo_page_link_is_downloaded_from_the_player_with_formats_tested(monkeypatch, tmp_path):
    clip = tmp_path / "Vimeo_76979871.mp4"
    clip.write_bytes(b"x" * 10)
    picked = {"id": "76979871", "title": "Talk", "format_id": "hls-2644+hls-audio-high",
              "_has_drm": True}  # DRM DASH formats were dropped; a clean HLS one was picked
    seen = _ydl(monkeypatch, tmp_path, extracted=picked,
                downloaded={**picked, "requested_downloads": [{"filepath": str(clip)}],
                            "webpage_url": PLAYER, "extractor_key": "Vimeo"})
    with ingest.customer_source():
        src = ingest.fetch("https://vimeo.com/76979871")
    assert seen["urls"] == [PLAYER] and seen["calls"] == ["extract", "download"]
    assert seen["options"]["check_formats"] == "selected" and seen["options"]["ignore_no_formats_error"] is True
    assert "vimeo" in seen["options"]["allowed_extractors"]
    assert src.path == str(clip) and src.source_id == "76979871"


def test_youtube_downloads_are_unchanged(monkeypatch, tmp_path):
    seen = _ydl(monkeypatch, tmp_path, extracted={"id": "x", "title": "x"})
    with pytest.raises(ingest.IngestError):  # the fake downloads no file
        ingest.fetch("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert seen["urls"] == ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"]
    assert "check_formats" not in seen["options"] and "ignore_no_formats_error" not in seen["options"]


def test_a_drm_only_vimeo_video_is_final_and_says_drm(monkeypatch, tmp_path):
    # What yt-dlp returns for 76979871: DASH dropped as DRM (_has_drm), every HLS variant failed its test.
    seen = _ydl(monkeypatch, tmp_path, extracted={"id": "76979871", "title": "x", "_has_drm": True,
                                                  "formats": [{"format_id": "hls-2644", "has_drm": False}]})
    with pytest.raises(ingest.IngestError) as caught:
        ingest.fetch(PLAYER)
    assert str(caught.value) == ingest.DRM_PROTECTED and caught.value.permanent is True
    assert seen["calls"] == ["extract"]  # nothing downloaded
    assert seen["alerts"] == []


def test_no_format_without_drm_is_an_ordinary_failure(monkeypatch, tmp_path):
    _ydl(monkeypatch, tmp_path, extracted={"id": "1", "title": "x"})
    with pytest.raises(ingest.IngestError, match="no downloadable format") as caught:
        ingest.fetch("https://vimeo.com/1")
    assert caught.value.permanent is False


@pytest.mark.parametrize("message", [
    "ERROR: [vimeo] 1084537: Unable to download webpage: HTTP Error 401: Unauthorized (caused by <HTTPError 401: "
    "Unauthorized>)",
    "ERROR: [vimeo] 1084537: Cannot download embed-only video without embedding URL. Please call yt-dlp with the URL "
    "of the page that embeds this video.",
    "ERROR: [vimeo] 1084537: The web client only works when logged-in. Use --cookies-from-browser or --cookies for "
    "the authentication.",
])
def test_an_owner_locked_vimeo_video_is_final_with_no_youtube_advice(monkeypatch, tmp_path, message):
    _ydl(monkeypatch, tmp_path, error=message)
    with pytest.raises(ingest.IngestError) as caught:
        ingest.fetch("https://vimeo.com/1084537/abcdef1234")
    assert str(caught.value) == ingest.VIMEO_LOCKED and caught.value.permanent is True
    assert "abcdef1234" not in str(caught.value) and "COOKIES" not in str(caught.value)


def test_a_drm_refusal_during_download_says_drm(monkeypatch, tmp_path):
    _ydl(monkeypatch, tmp_path, error="ERROR: This format is DRM protected; Try selecting another format with "
                                      "--format or add --check-formats to automatically fallback")
    with pytest.raises(ingest.IngestError) as caught:
        ingest.fetch(PLAYER)
    assert str(caught.value) == ingest.DRM_PROTECTED and caught.value.permanent is True


@pytest.mark.parametrize("message", [
    "ERROR: [vimeo] 1: This request has been blocked due to its TLS fingerprint. If you are using a data center IP",
    "ERROR: [vimeo] 1: Unable to download webpage: HTTP Error 429: Too Many Requests",
    "ERROR: [vimeo] 1: Requested format is not available. Use --list-formats for a list of available formats",
])
def test_a_vimeo_block_on_this_host_is_not_called_locked_or_a_broken_youtube(monkeypatch, tmp_path, message):
    seen = _ydl(monkeypatch, tmp_path, error=message)
    with pytest.raises(ingest.IngestError) as caught:
        ingest.fetch(PLAYER)
    assert str(caught.value).startswith("download failed:") and caught.value.permanent is False
    assert "YouTube" not in str(caught.value) and seen["alerts"] == []
