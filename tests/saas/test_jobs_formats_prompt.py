"""Formats (several frames per job), prompt search and the shown score, end to end with MockEngine, plus the
in-place column migration that lets a live database gain them."""
from __future__ import annotations

import pytest

from core_fixtures import core, login, make_user  # noqa: F401

URL = "https://www.youtube.com/watch?v=abc123"


@pytest.fixture()
def sources(monkeypatch, core):
    from saas.jobs import probe, ssrf

    monkeypatch.setattr(ssrf, "resolve_host", lambda host, port: ["142.250.190.78"])
    meta = {"title": "Talk", "duration_s": 300.0, "thumbnail": None, "webpage_url": URL, "extractor": "Youtube",
            "uploader": "x"}
    monkeypatch.setattr(probe, "ytdlp_metadata", lambda url: (ssrf.validate_url(url), dict(meta))[1])
    monkeypatch.setattr(core, "job_heartbeat_s", 3600)
    return meta


def _run(engine=None):
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker

    eng = engine or MockEngine()
    Worker(engine=eng).run_one()
    return eng


def _create(client, h, **opts):
    r = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 3, **opts}}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------- options

def test_options_take_one_frame_or_several_and_a_plain_prompt():
    from saas.jobs.service import parse_options

    assert parse_options({}).aspect == ["9:16"] and parse_options({}).prompt is None
    assert parse_options({"aspect": "1:1"}).aspect == ["1:1"]
    assert parse_options({"aspect": ["16:9", "1:1", "16:9"]}).aspect == ["16:9", "1:1"]
    assert parse_options({"aspect": ["16:9", "9:16"]}).aspect == ["9:16", "16:9"]  # 9:16 is the clip itself
    assert parse_options({"prompt": "  the part\nabout pricing \x00"}).prompt == "the part about pricing"
    assert parse_options({"prompt": "   "}).prompt is None


@pytest.mark.parametrize("bad", [{"aspect": "3:2"}, {"aspect": []}, {"aspect": 5}, {"prompt": "x" * 201},
                                 {"prompt": 7}])
def test_bad_format_or_prompt_options_are_refused(client, core, saas_db, sources, bad):
    make_user(saas_db, "bad@example.com", plan="pro", credits=20)
    h = login(client, "bad@example.com")
    r = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 3, **bad}}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "invalid_options"


def test_the_engine_gets_the_prompt_and_frames_only_when_set():
    from saas.jobs.engine import search_and_format_kwargs

    assert search_and_format_kwargs({"clips": 3, "aspect": ["9:16"], "prompt": None}) == {}
    assert search_and_format_kwargs({"aspect": ["1:1", "9:16"], "prompt": "Tesla"}) == {
        "prompt": "Tesla", "aspects": ("1:1", "9:16")}


# ---------------------------------------------------------------- formats

def test_every_frame_is_a_clip_grouped_under_the_first_and_billed_once(client, core, saas_db, sources):
    from saas.billing import ledger

    u = make_user(saas_db, "formats@example.com", plan="pro", credits=20)
    h = login(client, "formats@example.com")
    job = _create(client, h, aspect=["9:16", "1:1", "16:9"])
    assert job["options"]["aspect"] == ["9:16", "1:1", "16:9"]
    eng = _run()
    assert eng.calls[0]["options"]["aspect"] == ["9:16", "1:1", "16:9"]
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "done" and len(body["clips"]) == 3 and not body["notes"]
    first = body["clips"][0]
    assert first["aspect"] == "9:16" and first["primary_id"] is None
    assert [f["aspect"] for f in first["formats"]] == ["9:16", "1:1", "16:9"]
    assert first["formats"][0]["clip_id"] == first["id"]
    other = client.get(f"/api/clips/{first['formats'][1]['clip_id']}").json()
    assert other["aspect"] == "1:1" and other["primary_id"] == first["id"] and other["score"] == first["score"]
    assert client.get(first["formats"][2]["download_url"]).status_code == 200
    listed = client.get(f"/api/clips?job_id={job['id']}").json()["clips"]
    assert len(listed) == 9
    saas_db.expire_all()
    assert body["credits_charged"] == 5 and ledger.balance(saas_db, u.id) == 15  # three Shorts, not nine


def test_free_shorts_count_each_clip_once_whatever_its_frames(client, core, saas_db, sources):
    from saas.billing import ledger

    u = make_user(saas_db, "freefmt@example.com")
    ledger.grant_free(saas_db, u.id, 10, 10, idempotency_key="free-formats")
    saas_db.commit()
    h = login(client, "freefmt@example.com")
    job = _create(client, h, clips=2, aspect=["9:16", "4:5"])
    assert job["funding"] == "free"
    _run()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "done" and body["shorts_charged"] == 2
    saas_db.expire_all()
    assert ledger.free_balance(saas_db, u.id)[1] == 8


def test_discarding_a_clip_discards_every_frame_of_it_and_one_frame_alone_leaves_it(client, core, saas_db, sources):
    make_user(saas_db, "discard@example.com", plan="pro", credits=20)
    h = login(client, "discard@example.com")
    job = _create(client, h, clips=2, aspect=["9:16", "1:1"])
    _run()
    first, second = client.get(f"/api/jobs/{job['id']}").json()["clips"]
    assert client.delete(f"/api/clips/{second['formats'][1]['clip_id']}", headers=h).status_code == 200
    assert client.delete(f"/api/clips/{first['id']}", headers=h).status_code == 200
    left = client.get(f"/api/jobs/{job['id']}").json()["clips"]
    assert [c["id"] for c in left] == [second["id"]] and [f["aspect"] for f in left[0]["formats"]] == ["9:16"]
    assert client.get(f"/api/clips/{first['formats'][1]['clip_id']}").status_code == 404


def test_every_format_of_a_clip_opens_in_the_editor(client, core, saas_db, sources):
    make_user(saas_db, "edfmt@example.com", plan="pro", credits=20)
    h = login(client, "edfmt@example.com")
    job = _create(client, h, clips=1, aspect=["1:1", "16:9"])
    _run()
    clip = client.get(f"/api/jobs/{job['id']}").json()["clips"][0]
    assert clip["aspect"] == "1:1"
    for f in clip["formats"]:  # the editor draws each frame; every format shows the one edit
        view = client.get(f"/api/clips/{f['clip_id']}/edit").json()
        assert view["aspect"] == f["aspect"] and [x["aspect"] for x in view["formats"]] == ["1:1", "16:9"]


# ---------------------------------------------------------------- prompt search

def test_nothing_matching_fails_plainly_and_returns_the_credits(client, core, saas_db, sources):
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine

    u = make_user(saas_db, "nomatch@example.com", plan="pro", credits=20)
    h = login(client, "nomatch@example.com")
    job = _create(client, h, prompt="the part about pricing")
    _run(MockEngine(prompt_matches=0))
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "failed" and body["error"]["code"] == "no_match"
    message = body["error"]["message"]
    assert "the part about pricing" in message and "broader prompt" in message and "credits were returned" in message
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 20


def test_fewer_matches_than_asked_says_so_in_the_prompts_words(client, core, saas_db, sources):
    from saas.jobs.engine import MockEngine

    make_user(saas_db, "fewmatch@example.com", plan="pro", credits=20)
    h = login(client, "fewmatch@example.com")
    job = _create(client, h, prompt="every time they mention Tesla")
    eng = _run(MockEngine(prompt_matches=1))
    assert eng.calls[0]["options"]["prompt"] == "every time they mention Tesla"
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "done" and len(body["clips"]) == 1
    assert body["notes"][0] == "Only 1 of the 3 Shorts you asked for match \u201cevery time they mention Tesla\u201d."
    assert body["clips"][0]["score_parts"]["relevance"] == 88.0


def test_a_search_for_as_many_as_possible_says_how_many_matched():
    from saas.jobs.worker import prompt_note

    assert prompt_note(asked="auto", found=2, prompt="pricing") == "2 moments in this video match \u201cpricing\u201d."
    assert prompt_note(asked="auto", found=1, prompt="pricing") == "1 moment in this video matches \u201cpricing\u201d."
    assert prompt_note(asked=3, found=3, prompt="pricing") is None


def test_search_failures_reach_the_customer_in_plain_words():
    from saas.jobs.worker import customer_failure

    said = customer_failure("no_match", "Nothing in this video matches \u201cdogs\u201d.")
    assert said.startswith("Nothing in this video matches \u201cdogs\u201d.") and said.endswith("returned.")
    assert "leave it empty" in customer_failure("search_unavailable", "We couldn't search it.")
    assert customer_failure("no_match", "C:\\Users\\me\\x.mp4 broke").count("Users") == 0


# ---------------------------------------------------------------- the shown score

def test_clips_carry_the_shown_score_and_its_reason(client, core, saas_db, sources):
    make_user(saas_db, "score@example.com", plan="pro", credits=20)
    h = login(client, "score@example.com")
    job = _create(client, h)
    _run()
    clips = client.get(f"/api/jobs/{job['id']}").json()["clips"]
    assert [c["score"] for c in clips] == [84, 78, 72]
    assert clips[0]["score_reason"] and set(clips[0]["score_parts"]) == {"hook", "pacing", "completeness", "story",
                                                                         "relevance"}


def test_a_clip_from_before_the_shown_score_shows_none(saas_db):
    from saas.jobs.service import clip_view
    from saas.models.jobs import Clip
    from datetime import datetime, timezone

    legacy = Clip(id="clp_old", job_id="job_x", user_id="u", idx=0, path="x.mp4", score=91.0, hashtags=[],
                  created_at=datetime.now(timezone.utc))
    view = clip_view(legacy)
    assert view["score"] is None and view["score_reason"] == "" and view["aspect"] == "9:16"


# ---------------------------------------------------------------- the live database gains the columns

def test_an_existing_database_gains_the_new_columns_in_place(tmp_path):
    from sqlalchemy import create_engine, inspect, text

    from saas.db import add_missing_columns

    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with eng.begin() as conn:  # the clips table as it was before formats and the shown score
        conn.execute(text("CREATE TABLE clips (id VARCHAR(40) PRIMARY KEY, job_id VARCHAR(40), user_id VARCHAR(40), "
                          "idx INTEGER, path VARCHAR(500), score FLOAT, version INTEGER)"))
        conn.execute(text("INSERT INTO clips (id, job_id, user_id, idx, path, score, version) "
                          "VALUES ('clp_1', 'job_1', 'u', 0, 'a.mp4', 88.0, 1)"))
    added = add_missing_columns(eng)
    assert {"clips.aspect", "clips.primary_id", "clips.score_reason", "clips.score_parts"} <= set(added)
    have = {c["name"] for c in inspect(eng).get_columns("clips")}
    assert {"aspect", "primary_id", "score_reason", "score_parts", "spec", "deleted_at"} <= have
    assert "ix_clips_primary_id" in {i["name"] for i in inspect(eng).get_indexes("clips")}
    with eng.connect() as conn:
        row = conn.execute(text("SELECT score, aspect, version FROM clips WHERE id = 'clp_1'")).one()
    assert row == (88.0, None, 1)
    assert add_missing_columns(eng) == []  # a second start changes nothing


def test_new_words_on_a_clip_reach_its_other_formats(client, core, saas_db, sources):
    make_user(saas_db, "words@example.com", plan="pro", credits=20)
    h = login(client, "words@example.com")
    job = _create(client, h, clips=1, aspect=["9:16", "16:9"])
    _run()
    clip = client.get(f"/api/jobs/{job['id']}").json()["clips"][0]
    r = client.patch(f"/api/clips/{clip['id']}", json={"title": "Better title", "hashtags": ["money"]}, headers=h)
    assert r.status_code == 200
    other = client.get(f"/api/clips/{clip['formats'][1]['clip_id']}").json()
    assert other["title"] == "Better title" and other["hashtags"] == ["#money"]


def test_a_search_asked_for_as_many_as_possible_returns_every_match_and_says_how_many(client, core, saas_db, sources):
    from saas.jobs.engine import MockEngine

    make_user(saas_db, "automatch@example.com", plan="pro", credits=40)
    h = login(client, "automatch@example.com")
    job = _create(client, h, clips="auto", prompt="the part about pricing")
    eng = _run(MockEngine(prompt_matches=2))
    assert eng.calls[0]["options"]["clips"] == "auto"
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "done" and len(body["clips"]) == 2
    assert body["notes"][0] == "2 moments in this video match “the part about pricing”."


def test_a_clip_the_balance_did_not_cover_goes_with_every_frame_of_it(client, core, saas_db, sources, monkeypatch):
    """An engine that cannot ask before each Short (a render elsewhere) may return more than the hold pays for: the
    unpaid clips are deleted, and so are their other frames, never left behind as clips of their own."""
    from saas.jobs import storage
    from saas.jobs.engine import MockEngine
    from saas.models.jobs import Clip

    class Deaf(MockEngine):
        def run(self, **kw):
            kw["allow_clip"] = None
            return super().run(**kw)

    monkeypatch.setattr(core, "finished_minute_multiplier", 3)  # finished minutes priced, as in production
    u = make_user(saas_db, "deaf-formats@example.com", plan="pro", credits=6)
    h = login(client, "deaf-formats@example.com")
    job = _create(client, h, clips=4, aspect=["9:16", "1:1"])
    _run(Deaf())
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "done" and len(body["clips"]) == 3
    saas_db.expire_all()
    rows = saas_db.query(Clip).filter(Clip.job_id == job["id"]).all()
    assert len(rows) == 6 and all(r.primary_id or r.aspect == "9:16" for r in rows)
    assert all(c["formats"][1]["aspect"] == "1:1" for c in body["clips"])
    out = storage.job_dir(u.id, job["id"]) / "out"
    assert not (out / "clip_04.mp4").exists() and not (out / "clip_04_1x1.mp4").exists()
    assert (out / "clip_03_1x1.mp4").exists()
