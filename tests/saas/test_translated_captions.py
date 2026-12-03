"""Translated captions in the product, end to end with MockEngine (no AI): the job option, API and MCP field, each
translated version a clip row of its own (keyed by its registry code, with its own words), billed like extra frames
(not at all), one plain note for a language left out, the editor re-rendering every version, publishing with the
speech's audio language, the render hand-off's capabilities and the site's facts."""
from __future__ import annotations

import pytest

from core_fixtures import core, login, make_user  # noqa: F401
from test_jobs_formats_prompt import URL, _create, _run, sources  # noqa: F401
from test_web_redesign_e import html, site  # noqa: F401  (the home page as the site export renders it)


def test_the_option_is_a_short_list_of_registry_codes():
    from app.clipper import languages, translate
    from saas.jobs.service import MAX_CAPTION_LANGUAGES, JobOptions, parse_options

    assert MAX_CAPTION_LANGUAGES == translate.MAX_EXTRA, "mirrored, not imported: the engine stays out of the web app"
    assert parse_options({}).caption_languages == []
    assert parse_options({"caption_languages": ["es", "ES", " ta ", "es"]}).caption_languages == ["es", "ta"]
    assert parse_options({"caption_languages": "fr"}).caption_languages == ["fr"]
    assert list(JobOptions.model_fields["caption_languages"].annotation.__args__[0].__args__) == list(languages.CODES)


@pytest.mark.parametrize("bad", [["xx"], ["auto"], ["es", "fr", "de", "it"], "", 5, [{"es": 1}]])
def test_anything_else_is_refused(client, core, saas_db, sources, bad):
    make_user(saas_db, "badlang@example.com", plan="pro", credits=20)
    h = login(client, "badlang@example.com")
    r = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 3, "caption_languages": bad}}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "invalid_options"


def test_the_engine_gets_caption_languages_only_when_set():
    from saas.jobs.engine import search_and_format_kwargs

    assert search_and_format_kwargs({"caption_languages": []}) == {}
    assert search_and_format_kwargs({"caption_languages": ["es", "ta"]}) == {"caption_languages": ("es", "ta")}


def test_each_short_comes_in_each_language_free_like_frames_with_a_note_for_one_left_out(client, core, saas_db,
                                                                                       sources):
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine

    plain_user = make_user(saas_db, "plain@example.com", plan="pro", credits=20)
    u = make_user(saas_db, "translated@example.com", plan="pro", credits=20)
    _create(client, login(client, "plain@example.com"), clips=2, aspect=["9:16", "1:1"])
    _run()
    h = login(client, "translated@example.com")
    job = _create(client, h, clips=2, aspect=["9:16", "1:1"], caption_languages=["es", "ta"])
    assert job["options"]["caption_languages"] == ["es", "ta"]
    eng = MockEngine()
    eng.untranslatable = {"ta"}
    _run(eng)
    assert eng.calls[0]["options"]["caption_languages"] == ["es", "ta"]
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "done" and len(body["clips"]) == 2
    assert body["caption_language_names"] == ["Spanish", "Tamil"]
    first = body["clips"][0]
    assert [(f["aspect"], f["language"]) for f in first["formats"]] == [
        ("9:16", "en"), ("1:1", "en"), ("9:16", "es"), ("1:1", "es")]
    es = first["formats"][2]
    assert es["language_name"] == "Spanish" and es["title"] == "Mock clip (es)" and es["hashtags"] == ["#shorts", "#es"]
    row = client.get(f"/api/clips/{es['clip_id']}").json()
    assert row["language"] == "es" and row["primary_id"] == first["id"] and row["aspect"] == "9:16"
    assert client.get(es["download_url"]).status_code == 200
    pkg = client.get(f"/api/clips/{es['clip_id']}/package").json()
    assert pkg["language"] == "es" and pkg["title"] == "Mock clip (es)"
    assert "Clip 1 has no Tamil version: the AI could not translate it." in body["notes"]
    plain = client.get(f"/api/jobs?status=done", headers=login(client, "plain@example.com")).json()["jobs"][0]
    saas_db.expire_all()
    assert body["credits_charged"] == plain["credits_charged"] and body["shorts_charged"] == plain["shorts_charged"]
    assert ledger.balance(saas_db, u.id) == ledger.balance(saas_db, plain_user.id), "translations are never billed"


def test_words_edited_in_one_language_reach_its_frames_and_never_another_language(client, core, saas_db, sources):
    make_user(saas_db, "words@example.com", plan="pro", credits=20)
    h = login(client, "words@example.com")
    job = _create(client, h, clips=1, aspect=["9:16", "1:1"], caption_languages=["es"])
    _run()
    formats = client.get(f"/api/jobs/{job['id']}").json()["clips"][0]["formats"]
    ids = {(f["aspect"], f["language"]): f["clip_id"] for f in formats}
    r = client.patch(f"/api/clips/{ids[('9:16', 'es')]}", json={"title": "Título nuevo"}, headers=h)
    assert r.status_code == 200 and r.json()["title"] == "Título nuevo"
    titles = {key: client.get(f"/api/clips/{cid}").json()["title"] for key, cid in ids.items()}
    assert titles[("1:1", "es")] == "Título nuevo"
    assert titles[("9:16", "en")] == titles[("1:1", "en")] == "Mock clip 1"
    client.patch(f"/api/clips/{ids[('9:16', 'en')]}", json={"title": "New title"}, headers=h)
    assert client.get(f"/api/clips/{ids[('1:1', 'en')]}").json()["title"] == "New title"
    assert client.get(f"/api/clips/{ids[('1:1', 'es')]}").json()["title"] == "Título nuevo"


def test_one_edit_re_renders_every_version_each_in_its_own_language(client, core, saas_db, sources):
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker
    from saas.models.jobs import Clip

    make_user(saas_db, "reedit@example.com", plan="pro", credits=20)
    h = login(client, "reedit@example.com")
    job = _create(client, h, clips=1, caption_languages=["es"])
    _run()
    first = client.get(f"/api/jobs/{job['id']}").json()["clips"][0]
    view = client.get(f"/api/clips/{first['id']}/edit").json()
    assert [(f["aspect"], f["language"], f["language_name"]) for f in view["formats"]] == [
        ("9:16", "en", "English"), ("9:16", "es", "Spanish")]
    r = client.post(f"/api/clips/{first['id']}/render", json={"spec": {"hook": {"enabled": False}}}, headers=h)
    assert r.status_code == 202 and [f["language"] for f in r.json()["formats"]] == ["en", "es"]
    eng = MockEngine()
    w = Worker(engine=eng)
    w.run_one()
    w.run_one()
    by_lang = {call["caption_language"]: call for call in eng.rerenders}
    assert set(by_lang) == {None, "es"}
    assert by_lang["es"]["out_path"].endswith("_9x16_es_v2.mp4") and by_lang["es"]["aspect"] == "9:16"
    saas_db.expire_all()
    es = saas_db.get(Clip, first["formats"][1]["clip_id"])
    assert es.version == 2 and es.language == "es" and es.title == "Mock clip (es)", "its words stay its own"


def test_a_translated_version_posts_with_its_own_language_and_the_speechs_audio():
    from saas.publish.providers import PublishContext
    from saas.publish.providers.youtube import YouTubeProvider

    body = YouTubeProvider()._video_body(PublishContext(access_token="t", account_id="a", file=None, title="Hola",
                                                        language="es", audio_language="en"))
    assert body["snippet"]["defaultLanguage"] == "es" and body["snippet"]["defaultAudioLanguage"] == "en"
    plain = YouTubeProvider()._video_body(PublishContext(access_token="t", account_id="a", file=None, language="hi"))
    assert plain["snippet"]["defaultLanguage"] == plain["snippet"]["defaultAudioLanguage"] == "hi"


def test_a_runner_must_know_how_to_translate_and_each_caption_language():
    from saas.render.dispatcher import needed_capabilities

    have = {"ai": True, "translated_captions": True, "language_es": True, "language_ta": True, "language_fr": True}
    plain = needed_capabilities(have, {"language": "en"})
    assert plain["translated_captions"] is False and not any(k.startswith("language_") for k in plain)
    asked = needed_capabilities(have, {"language": "en", "caption_languages": ["es", "ta"]})
    assert asked["translated_captions"] is True and asked["language_es"] and asked["language_ta"]
    assert "language_fr" not in asked


def test_the_mcp_tool_takes_caption_languages():
    import inspect

    from saas.mcp import server

    source = inspect.getsource(server.build_server)
    assert "caption_languages: Annotated[list[service.CaptionLanguageCode]" in source
    assert '"caption_languages": list(caption_languages)' in source


def test_the_site_states_translated_captions_from_the_job_options(html):
    from saas.jobs.service import MAX_CAPTION_LANGUAGES
    from saas.web import content, redesign

    assert redesign.language_facts()["translated"] == MAX_CAPTION_LANGUAGES
    rows = {r["name"]: r for r in content.api_options()}
    assert rows["caption_languages"]["allowed"] == f"a list of up to {MAX_CAPTION_LANGUAGES} codes, as for language (not auto)"
    assert rows["caption_languages"]["default"] == "none"
    assert f"translated into up to {MAX_CAPTION_LANGUAGES} more languages" in " ".join(html.split())
