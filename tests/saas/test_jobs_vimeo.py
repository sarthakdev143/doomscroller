"""Vimeo in the SaaS: the estimate probes a page link as its player URL, through the same SSRF check, and refuses a
DRM-only or owner-locked video with its own sentence. The job's failure text says the same. No network."""
from __future__ import annotations

import json
import subprocess

import pytest

from core_fixtures import core  # noqa: F401

PUBLIC = "142.250.190.78"
PLAYER = "https://player.vimeo.com/video/76979871"
HASHED = "https://player.vimeo.com/video/76979871?h=abcdef1234"
PAGE_FORMS = [
    ("https://vimeo.com/76979871", PLAYER),
    ("https://www.vimeo.com/76979871", PLAYER),
    ("https://vimeo.com/channels/staffpicks/76979871", PLAYER),
    ("https://vimeo.com/groups/shortfilms/videos/76979871", PLAYER),
    ("https://vimeo.com/album/2838732/video/76979871", PLAYER),
    ("https://vimeo.com/showcase/10677689/video/76979871", PLAYER),
    ("https://vimeo.com/76979871/abcdef1234", HASHED),
    ("https://vimeo.com/76979871?h=abcdef1234", HASHED),
]


@pytest.fixture()
def dns(monkeypatch):
    from saas.jobs import ssrf

    answers: dict[str, list[str]] = {}
    monkeypatch.setattr(ssrf, "resolve_host", lambda host, port: answers.get(host, [PUBLIC]))
    return answers


def _fake_run(monkeypatch, stdout=None, returncode=0, stderr=b""):
    from saas.jobs import probe

    probe.clear_cache()
    captured: list = []

    def run(cmd, timeout):
        captured.append(cmd)
        out = json.dumps(stdout).encode() if stdout is not None else b""
        return subprocess.CompletedProcess(cmd, returncode, out, stderr)

    monkeypatch.setattr(probe, "_run", run)
    return captured


GOOD = {"id": "76979871", "title": "Talk", "duration": 62, "webpage_url": PLAYER, "extractor_key": "Vimeo",
        "format_id": "hls-2644+hls-audio-high"}


@pytest.mark.parametrize("page,player", PAGE_FORMS)
def test_the_rewritten_link_passes_the_source_allowlist(core, dns, page, player):
    from app.clipper import netguard
    from saas.jobs import ssrf

    assert ssrf.validate_url(netguard.fetchable_url(ssrf.validate_url(page))) == player


@pytest.mark.parametrize("page,player", PAGE_FORMS)
def test_the_estimate_probes_the_player_url_with_formats_tested(core, dns, monkeypatch, page, player):
    from saas.jobs import probe

    captured = _fake_run(monkeypatch, {**GOOD, "webpage_url": player})
    meta = probe.ytdlp_metadata(page)
    assert meta["duration_s"] == 62 and meta["webpage_url"] == player
    cmd = captured[0]
    assert cmd[-2:] == ["--", player] and "--check-formats" in cmd
    assert cmd[1:3] == ["-m", "app.clipper.netguard"]


def test_other_links_are_probed_as_given_without_format_tests(core, dns, monkeypatch):
    from saas.jobs import probe

    yt = "https://www.youtube.com/watch?v=abc"
    captured = _fake_run(monkeypatch, {**GOOD, "webpage_url": yt, "extractor_key": "Youtube"})
    probe.ytdlp_metadata(yt)
    assert captured[0][-1] == yt and "--check-formats" not in captured[0]
    # A Vimeo page that is not one video is not rewritten, and fails as it did.
    captured = _fake_run(monkeypatch, None, 1, b"ERROR: Unsupported URL: https://vimeo.com/staff")
    with pytest.raises(Exception) as exc:
        probe.ytdlp_metadata("https://vimeo.com/staff")
    assert captured[0][-1] == "https://vimeo.com/staff" and exc.value.code == "source_not_allowed"


def test_the_rewritten_link_still_goes_through_the_ssrf_check(core, dns, monkeypatch):
    from saas.auth.errors import ApiError
    from saas.config import settings
    from saas.jobs import probe

    captured = _fake_run(monkeypatch, GOOD)
    dns["player.vimeo.com"] = ["10.0.0.5"]  # the page host resolves publicly, the player host does not
    with pytest.raises(ApiError) as exc:
        probe.ytdlp_metadata("https://vimeo.com/76979871")
    assert exc.value.code == "source_not_allowed" and captured == []
    del dns["player.vimeo.com"]
    # An operator allowlist that names only www.vimeo.com does not let the player host in either.
    monkeypatch.setattr(settings, "allowed_source_domains", "www.vimeo.com")
    with pytest.raises(ApiError):
        probe.ytdlp_metadata("https://www.vimeo.com/76979871")
    assert captured == []


@pytest.mark.parametrize("stderr", [
    b"ERROR: [vimeo] 1084537: Unable to download webpage: HTTP Error 401: Unauthorized (caused by <HTTPError 401: "
    b"Unauthorized>)",
    b"ERROR: [vimeo] 1084537: Cannot download embed-only video without embedding URL. Please call yt-dlp with the URL "
    b"of the page that embeds this video.",
    b"ERROR: [vimeo] 1084537: The web client only works when logged-in. Use --cookies-from-browser or --cookies",
])
def test_an_owner_locked_vimeo_video_gets_the_vimeo_sentence(core, dns, monkeypatch, stderr):
    from saas.auth.errors import ApiError
    from saas.jobs import probe

    _fake_run(monkeypatch, None, 1, stderr)
    with pytest.raises(ApiError) as exc:
        probe.ytdlp_metadata("https://vimeo.com/1084537/abcdef1234")
    assert exc.value.status == 400 and exc.value.code == "source_private"
    assert exc.value.message == probe.VIMEO_LOCKED
    for leak in ("1084537", "abcdef1234", "yt-dlp", "cookies", "http"):
        assert leak not in exc.value.message.lower()


@pytest.mark.parametrize("stderr,code", [
    (b"ERROR: [vimeo] 1: Unable to download webpage: HTTP Error 429: Too Many Requests", "source_unreadable"),
    (b"ERROR: [vimeo] 1: Got HTTP Error 401. TLS fingerprint; If you are using a data center IP", "source_unreadable"),
])
def test_a_block_on_this_host_is_not_called_owner_locked(core, dns, monkeypatch, stderr, code):
    from saas.auth.errors import ApiError
    from saas.jobs import probe

    _fake_run(monkeypatch, None, 1, stderr)
    with pytest.raises(ApiError) as exc:
        probe.ytdlp_metadata("https://vimeo.com/1")
    assert exc.value.code == code and exc.value.message != probe.VIMEO_LOCKED


def test_a_youtube_401_keeps_the_generic_sentence(core, dns, monkeypatch):
    from saas.auth.errors import ApiError
    from saas.jobs import probe

    _fake_run(monkeypatch, None, 1, b"ERROR: [youtube] x: HTTP Error 401: Unauthorized")
    with pytest.raises(ApiError) as exc:
        probe.ytdlp_metadata("https://www.youtube.com/watch?v=x")
    assert exc.value.message != probe.VIMEO_LOCKED


@pytest.mark.parametrize("info,stderr", [
    # What the probe really returns for 76979871: DASH dropped as DRM (_has_drm), every HLS variant failed its test,
    # nothing picked, and the run succeeds (--ignore-no-formats-error).
    ({"id": "76979871", "title": "x", "duration": 62, "webpage_url": PLAYER, "_has_drm": True,
      "formats": [{"format_id": "hls-2644", "has_drm": False}]}, b""),
    ({"id": "76979871", "title": "x", "duration": 62, "webpage_url": PLAYER,
      "formats": [{"format_id": "hls-2644", "has_drm": False}]},
     b"ERROR: This format is DRM protected; Try selecting another format with --format or add --check-formats"),
])
def test_a_drm_only_video_is_refused_at_the_estimate(core, dns, monkeypatch, info, stderr):
    from saas.auth.errors import ApiError
    from saas.jobs import probe

    _fake_run(monkeypatch, info, 0, stderr)
    with pytest.raises(ApiError) as exc:
        probe.ytdlp_metadata("https://vimeo.com/76979871")
    assert exc.value.status == 400 and exc.value.code == "source_protected"
    assert exc.value.message == probe.DRM_PROTECTED


def test_drm_formats_beside_a_clean_one_that_was_picked_are_fine(core, dns, monkeypatch):
    from saas.jobs import probe

    _fake_run(monkeypatch, {**GOOD, "_has_drm": True, "requested_formats": [{"format_id": "hls-2644"}]},
              0, b"ERROR: This format is DRM protected; Try selecting another format")
    assert probe.ytdlp_metadata("https://vimeo.com/76979871")["duration_s"] == 62


def test_drm_only_needs_evidence():
    from saas.jobs import probe

    assert not probe.drm_only({"title": "x", "duration": 60})  # nothing picked, but no sign of DRM
    assert not probe.drm_only({"_type": "playlist", "entries": [], "_has_drm": True})
    assert not probe.drm_only({"format_id": "18", "_has_drm": True})
    assert probe.drm_only({"title": "x", "_has_drm": True})


def test_a_failed_job_says_the_same_as_the_estimate():
    from app.clipper import ingest
    from saas.jobs import probe
    from saas.jobs.worker import customer_failure

    locked = customer_failure("fetch_failed", ingest.VIMEO_LOCKED)
    drm = customer_failure("fetch_failed", ingest.DRM_PROTECTED)
    assert locked == f"{probe.VIMEO_LOCKED} Your credits were returned."
    assert drm == f"{probe.DRM_PROTECTED} Your credits were returned."
    gone = customer_failure("fetch_failed", "source is not available: ERROR: [vimeo] 1: Private video")
    assert "isn't available" in gone and "vimeo" not in gone.lower()
    plain = customer_failure("fetch_failed", "download failed: ERROR: [vimeo] 1: HTTP Error 429")
    assert plain.startswith("We couldn't download that video.")
