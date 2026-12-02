"""Long highlights as a job (docs/saas/highlights.md), end to end with MockEngine: options, the exact quote, several
links (deduplicated), the lifecycle and its notes, a source that holds too little (refunded), the chapter editor, the
publish package, API v1, MCP and the GitHub runner hand-off."""
from __future__ import annotations

import io
import zipfile

import pytest

from core_fixtures import core, login, make_key, make_user  # noqa: F401

URL = "https://www.youtube.com/watch?v=match1"
LINKS = ["https://www.youtube.com/watch?v=vlog1", "https://www.youtube.com/watch?v=vlog2",
         "https://www.youtube.com/watch?v=vlog3"]


@pytest.fixture()
def sources(monkeypatch, core):
    """Public DNS and a stubbed yt-dlp: each link its own video (`lengths[url]` seconds, 20 minutes by default)."""
    from saas.jobs import probe, ssrf

    monkeypatch.setattr(ssrf, "resolve_host", lambda host, port: ["142.250.190.78"])
    lengths: dict = {}

    def meta(url):
        page = ssrf.validate_url(url).split("&")[0]  # yt-dlp's webpage_url: the video's page, without extras
        return {"title": f"Video {page[-5:]}", "duration_s": lengths.get(page, 1200.0), "thumbnail": None,
                "webpage_url": page, "extractor": "Youtube", "uploader": "x"}

    monkeypatch.setattr(probe, "ytdlp_metadata", meta)
    monkeypatch.setattr(core, "job_heartbeat_s", 3600)
    monkeypatch.setattr(core, "finished_minute_multiplier", 3)  # the published rule, as production runs it
    return lengths


def _run(engine=None):
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker

    eng = engine or MockEngine()
    Worker(engine=eng).run_one()
    return eng


def _create(client, h, *, links=None, **opts):
    body = {"options": {"output": "highlights", **opts}}
    body.update({"source_urls": links} if links else {"source_url": URL})
    return client.post("/api/jobs", json=body, headers=h)


# ---------------------------------------------------------------- options and price

def test_minutes_belong_to_highlights_and_default_to_five():
    from saas.auth.errors import ApiError
    from saas.jobs.service import parse_options

    assert parse_options({"output": "highlights"}).minutes == 5
    assert parse_options({"output": "highlights", "minutes": 10}).minutes == 10
    assert parse_options({}).output == "shorts" and parse_options({}).minutes is None
    for bad in ({"minutes": 5}, {"output": "highlights", "minutes": 7}, {"output": "longform"},
                {"output": "highlights", "caption_languages": ["es"]}):
        with pytest.raises(ApiError) as err:
            parse_options(bad)
        assert err.value.code == "invalid_options"
    assert parse_options({"caption_languages": ["es"]}).caption_languages == ["es"]  # Shorts keep them


def test_highlights_refuse_caption_languages_with_one_clear_message(client, core, saas_db, sources):
    make_user(saas_db, "nolangs@example.com", plan="pro", credits=50)
    h = login(client, "nolangs@example.com")
    r = _create(client, h, caption_languages=["es", "fr"])
    assert r.status_code == 400 and r.json()["error"] == "invalid_options"
    assert "caption_languages is for Shorts only: a highlights video has no captions" in r.json()["message"]


def test_the_catalog_carries_both_features(client, core, saas_db):
    from saas.jobs import service

    cat = client.get("/api/billing/catalog").json()
    assert cat["highlights"] == service.highlights_terms()
    assert cat["translated_caption_languages"] == service.MAX_CAPTION_LANGUAGES


def test_the_engine_and_the_api_offer_the_same_lengths():
    from app.longform import highlights
    from saas.jobs import service

    assert service.HIGHLIGHT_MINUTES == highlights.MINUTES
    assert service.MAX_HIGHLIGHT_LINKS == highlights.MAX_SOURCES


def test_the_quote_is_exact_because_the_source_term_always_wins(core, sources):
    from saas.jobs import service

    for minutes in service.HIGHLIGHT_MINUTES:
        least = service.highlights_ratio() * minutes * 60
        for source_s in (least, least + 1, least * 4 + 37):
            q = service.highlights_quote(source_s, minutes)
            assert q["credits"] == q["credits_max"] == service.credits_for(source_s) and q["basis"] == "source"
            # what settlement charges for any video the engine may make (at most the target)
            assert all(service.charge_for(source_s, f)[0] == q["credits"] for f in (1, minutes * 30, minutes * 60))
        with pytest.raises(service.ApiError) as err:
            service.check_highlights_source(least - 1, minutes)
        assert err.value.code == "source_too_short"


def test_estimate_is_exact_and_says_when_the_video_is_too_short(client, core, saas_db, sources):
    make_user(saas_db, "est@example.com", plan="pro", credits=100)
    h = login(client, "est@example.com")
    r = client.post("/api/jobs/estimate", json={"url": URL, "output": "highlights", "minutes": 5}, headers=h).json()
    assert r["ok"] is True and r["credits"] == r["credits_max"] == 20 and r["min_source_s"] == 900
    r = client.post("/api/jobs/estimate", json={"urls": LINKS, "output": "highlights", "minutes": 10},
                    headers=h).json()
    assert r["ok"] is True and r["credits"] == 60 and [s["url"] for s in r["sources"]] == LINKS
    sources[URL] = 600.0
    r = client.post("/api/jobs/estimate", json={"url": URL, "output": "highlights", "minutes": 5}, headers=h).json()
    assert r["ok"] is False and r["reason"] == "source_too_short"
    bad = client.post("/api/jobs/estimate", json={"urls": LINKS}, headers=h)  # several links are a highlights thing
    assert bad.status_code == 422 and bad.json()["error"] == "invalid_request"


# ---------------------------------------------------------------- creating

def test_several_links_are_checked_deduplicated_and_refused_for_shorts(client, core, saas_db, sources):
    make_user(saas_db, "links@example.com", plan="pro", credits=100)
    h = login(client, "links@example.com")
    r = _create(client, h, links=[LINKS[0], LINKS[1], LINKS[0] + "&t=10"])
    assert r.status_code == 400 and r.json()["error"] == "duplicate_source"
    r = client.post("/api/jobs", json={"source_urls": LINKS, "options": {"clips": 3}}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "invalid_source"
    r = client.post("/api/jobs", json={"source_url": URL, "source_urls": LINKS,
                                       "options": {"output": "highlights"}}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "invalid_source"
    r = _create(client, h, links=LINKS + ["http://169.254.169.254/latest"])
    assert r.status_code == 400 and r.json()["error"] == "source_not_allowed"
    sources[LINKS[0]] = sources[LINKS[1]] = sources[LINKS[2]] = 100.0
    r = _create(client, h, links=LINKS, minutes=3)
    assert r.status_code == 400 and r.json()["error"] == "source_too_short"


def test_the_plan_limit_counts_every_link(client, core, saas_db, sources):
    make_user(saas_db, "cap@example.com", plan="creator", credits=1000)  # 120 minutes of source
    h = login(client, "cap@example.com")
    for link in LINKS:
        sources[link] = 50 * 60.0
    r = _create(client, h, links=LINKS)
    assert r.status_code == 400 and r.json()["error"] == "source_too_long"


# ---------------------------------------------------------------- the job

def test_one_video_becomes_one_highlights_video_charged_exactly_as_quoted(client, core, saas_db, sources):
    from saas.billing import ledger

    u = make_user(saas_db, "match@example.com", plan="pro", credits=50)
    h = login(client, "match@example.com")
    job = _create(client, h, minutes=5).json()
    assert job["output"] == "highlights" and job["credits_reserved"] == 20 and ledger.balance(saas_db, u.id) == 30
    eng = _run()
    assert eng.calls[0]["output"] == "highlights" and eng.calls[0]["sources"] == [URL]
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "done" and body["credits_charged"] == 20 and len(body["clips"]) == 1
    clip = body["clips"][0]
    assert clip["aspect"] == "16:9" and clip["score"] is None
    assert [c["title"] for c in clip["chapters"]] == [f"Mock moment {i}" for i in range(1, 6)]
    # 5 moments of 40 s for a 5-minute cut: the job says how much the video held
    assert body["notes"][0] == "This video had 5 strong moments, enough for 3:20 of highlights."
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 30
    audit = ledger.audit(saas_db, u.id)
    assert audit["ledger_sum"] == audit["balance"]


def test_several_links_make_one_best_of(client, core, saas_db, sources):
    from saas.jobs.engine import MockEngine

    make_user(saas_db, "bestof@example.com", plan="pro", credits=100)
    h = login(client, "bestof@example.com")
    job = _create(client, h, links=LINKS, minutes=3).json()
    assert job["credits_reserved"] == 60 and [s["url"] for s in job["source"]["urls"]] == LINKS
    assert job["source"]["title"].endswith("and 2 more")
    eng = _run(MockEngine(moments=4))
    assert eng.calls[0]["sources"] == LINKS
    clip = client.get(f"/api/jobs/{job['id']}").json()["clips"][0]
    assert {c["source_url"] for c in clip["chapters"]} == set(LINKS)
    assert client.get(f"/api/jobs/{job['id']}").json()["notes"] == []  # 160 s of a 3-minute cut is close enough


def test_too_little_to_cut_fails_clearly_and_refunds(client, core, saas_db, sources):
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine

    u = make_user(saas_db, "thin@example.com", plan="pro", credits=50)
    h = login(client, "thin@example.com")
    job = _create(client, h).json()
    _run(MockEngine(moments=2))
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "failed" and body["error"]["code"] == "no_highlights"
    assert "strong moments" in body["error"]["message"] and "credits were returned" in body["error"]["message"]
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 50


def test_ai_at_capacity_waits_in_the_queue(client, core, saas_db, sources):
    from saas.jobs.engine import AI_BUSY, EngineError, MockEngine

    make_user(saas_db, "busy@example.com", plan="pro", credits=50)
    h = login(client, "busy@example.com")
    job = _create(client, h).json()
    _run(MockEngine(fail_with=EngineError(AI_BUSY, "busy", retry_after=60)))
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "queued" and body["stage"] == "waiting_ai" and body["resumes_at"]


def test_the_free_tier_counts_one_video(client, core, saas_db, sources):
    from saas.billing import ledger

    u = make_user(saas_db, "freehl@example.com")
    ledger.grant_free(saas_db, u.id, 20, 10, idempotency_key="free-hl")
    saas_db.commit()
    sources[URL] = 540.0
    h = login(client, "freehl@example.com")
    job = _create(client, h, minutes=3).json()
    assert job["funding"] == "free"
    eng = _run()
    assert eng.calls[0]["watermark_text"]  # the free tier's watermark
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "done" and body["shorts_charged"] == 1 and body["credits_charged"] == 9
    saas_db.expire_all()
    assert ledger.free_balance(saas_db, u.id) == (11, 9)


# ---------------------------------------------------------------- package and editor

def test_the_package_is_a_youtube_upload_with_chapter_timestamps(client, core, saas_db, sources):
    make_user(saas_db, "pkg@example.com", plan="pro", credits=50)
    h = login(client, "pkg@example.com")
    job = _create(client, h).json()
    _run()
    clip = client.get(f"/api/jobs/{job['id']}").json()["clips"][0]
    pkg = client.get(f"/api/clips/{clip['id']}/package?tz=UTC").json()
    assert list(pkg["platforms"]) == ["youtube"] and pkg["format"].startswith("1920x1080")
    yt = pkg["platforms"]["youtube"]
    assert "0:00 Mock moment 1\n0:40 Mock moment 2" in yt["description"]
    assert "Clips from\nMock source 1 " + URL in yt["description"] and "#Shorts" not in yt["description"]
    assert yt["title"] == "Mock highlights" and "highlights" in yt["tags"] and yt["suggested_times"]
    names = zipfile.ZipFile(io.BytesIO(client.get(f"/api/clips/{clip['id']}/package.zip").content)).namelist()
    assert "youtube.txt" in names and "youtube_shorts.txt" not in names


def test_the_chapter_editor_drops_and_retitles_through_the_rerender_job(client, core, saas_db, sources):
    make_user(saas_db, "edit@example.com", plan="pro", credits=50)
    h = login(client, "edit@example.com")
    job = _create(client, h).json()
    eng = _run()
    clip = client.get(f"/api/jobs/{job['id']}").json()["clips"][0]
    view = client.get(f"/api/clips/{clip['id']}/edit").json()
    assert view["kind"] == "highlights" and len(view["chapters"]) == 5 and view["limits"]["save_cost"] == 0
    hdr = h
    bad = client.post(f"/api/clips/{clip['id']}/render", json={"spec": {"chapters": [{"keep": True}]}}, headers=hdr)
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_spec"
    none = client.post(f"/api/clips/{clip['id']}/render",
                       json={"spec": {"chapters": [{"keep": False}] * 5}}, headers=hdr)
    assert none.status_code == 400
    cut = client.post(f"/api/clips/{clip['id']}/render", json={"spec": {"cut": [[0, 3]]}}, headers=hdr)
    assert cut.status_code == 400
    spec = {"chapters": [{"keep": True, "title": "The opening over"}, {"keep": False}, {"keep": True},
                         {"keep": True}, {"keep": False}]}
    r = client.post(f"/api/clips/{clip['id']}/render", json={"spec": spec}, headers=hdr)
    assert r.status_code == 202, r.text
    from saas.jobs.worker import Worker

    Worker(engine=eng).run_one()
    after = client.get(f"/api/clips/{clip['id']}").json()
    assert [c["title"] for c in after["chapters"]] == ["The opening over", "Mock moment 3", "Mock moment 4"]
    assert after["chapters"][1]["start_s"] == 40.0 and after["duration_s"] == 120.0
    assert client.get(f"/api/clips/{clip['id']}/edit").json()["spec"] == spec


# ---------------------------------------------------------------- API v1, MCP, the runner

def test_api_v1_takes_source_urls(client, core, saas_db, sources):
    u = make_user(saas_db, "apihl@example.com", plan="studio", credits=100)
    key = make_key(saas_db, u)
    auth = {"Authorization": f"Bearer {key}"}
    est = client.post("/api/v1/estimate", json={"urls": LINKS[:2], "output": "highlights", "minutes": 3},
                      headers=auth).json()
    assert est["ok"] is True and est["credits"] == 40
    r = client.post("/api/v1/jobs", json={"source_urls": LINKS[:2], "options": {"output": "highlights",
                                                                               "minutes": 3}}, headers=auth)
    assert r.status_code == 201 and r.json()["credits_reserved"] == est["credits"]


def test_mcp_highlights_tools(client, core, saas_db, sources):
    from test_mcp_server import tool

    u = make_user(saas_db, "mcphl@example.com", plan="studio", credits=100)
    key = make_key(saas_db, u)
    assert tool(client, key, "estimate_highlights", urls=[URL], minutes=10)["reason"] == "source_too_short"
    sources[URL] = 1800.0
    est = tool(client, key, "estimate_highlights", urls=[URL], minutes=10)
    assert est["ok"] is True and est["credits"] == 30 and est["credits_max"] == 30
    job = tool(client, key, "create_highlights", urls=[URL], minutes=5)
    assert job["status"] == "queued" and job["output"] == "highlights" and job["credits_reserved"] == 30
    _run()
    done = tool(client, key, "get_job", job_id=job["id"])
    assert done["status"] == "done" and len(done["clips"][0]["chapters"]) == 5


def test_runners_need_the_highlights_capability_and_several_links_stay_here():
    from saas.render.dispatcher import needed_capabilities

    assert needed_capabilities({"ai": True}, {"output": "highlights"})["highlights"] is True
    assert needed_capabilities({"ai": True}, {"clips": 3})["highlights"] is False
