"""The home page as a story (docs/saas/home-story.md; templates/redesign/e.html, redesign.e_story): one chapter per thing
the product does, each driven by the code that does it, and left out or marked "Coming" while that code or its flag
says it is not open to customers. The Autopilot plan is listed only while SAAS_AUTOPILOT_ON_SALE is on."""
from __future__ import annotations

import html as htmllib
import re

import pytest


def _text(fragment: str) -> str:
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", fragment, flags=re.S)
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", body)).split())


def _section(page: str, track: str) -> str:
    start = page.index(">", page.index(f'data-track-section="{track}"')) + 1
    return page[start:page.index("</section>", start)]


def _ctx(**extra) -> dict:
    from saas.web import redesign, routes

    ctx = routes.common_context("/", "https://z.pages.dev")
    ctx.update(routes.landing_context(pricing=None, static=True))
    ctx.update(redesign.context(routes.STATIC_DIR, lambda u: u))
    ctx.update(redesign.e_context("Zebracut"), brand_name="Zebracut", static_export=True,
               analytics={"ga4": "", "clarity": ""})
    ctx.update(extra)
    return ctx


def _render(ctx: dict | None = None, **extra) -> str:
    from saas.templating import templates

    return templates.env.get_template("redesign/e.html").render(ctx or _ctx(**extra))


@pytest.fixture()
def off(monkeypatch):
    """The settings as shipped: Autopilot's plan not on sale, every posting platform off."""
    from saas.config import settings
    from saas.publish.config import publish_settings

    monkeypatch.setattr(settings, "autopilot_on_sale", False)
    for key in ("youtube", "instagram", "tiktok"):
        monkeypatch.setattr(publish_settings, key, "off")


def test_the_index_is_the_chapters_in_order(off):
    from saas.web import redesign

    ctx = _ctx()
    story = ctx["story"]
    page = _render(ctx)
    ids = [c["id"] for c in story["chapters"]]
    assert ids == ["moments", "finish", "languages", "highlights", "app", "autopilot", "api", "compare"]
    index = re.findall(r'<a class="e-index__a" href="#([\w-]+)" data-track="e-index-\1"><span class="e-index__n">(\d\d)'
                       r'</span><span class="e-index__t">([^<]+)</span>', _section(page, "story"))
    assert [(i, int(n), htmllib.unescape(t)) for i, n, t in index] == \
        [(c["id"], k, c["title"]) for k, c in enumerate(story["chapters"], 1)]
    assert f"in {len(ids)} chapters." in _text(_section(page, "story"))
    for k, c in enumerate(story["chapters"], 1):
        section = _section(page, c["id"])
        assert f'id="{c["id"]}"' in page
        assert _text(section).startswith(f"Chapter {k:02d} · {c['title']}"), c["id"]
        assert "The problem" in _text(section), c["id"]
    assert redesign.e_story  # the one place the chapters come from


def test_a_chapter_whose_feature_is_gone_is_left_out_and_the_rest_renumber(off):
    ctx = _ctx()
    ctx["story"] = {**ctx["story"], "highlights": None,
                    "chapters": [c for c in ctx["story"]["chapters"] if c["id"] != "highlights"]}
    page = _render(ctx)
    assert 'data-track-section="highlights"' not in page and 'href="#highlights"' not in page
    assert _text(_section(page, "app")).startswith("Chapter 04 · The editor")
    assert "in 7 chapters." in _text(_section(page, "story"))


def test_highlights_are_the_job_options_and_their_terms(off):
    from saas.jobs.service import JobOptions, highlights_terms

    assert "highlights" in JobOptions.model_fields["output"].annotation.__args__
    h = highlights_terms()
    text = _text(_section(_render(), "highlights"))
    assert f"up to {h['max_links']} links" in text and h["rule"] in text
    assert f"at most {', '.join(map(str, h['minutes'][:-1]))} or {h['minutes'][-1]} minutes" in text
    for m in h["minutes"]:
        assert f"{m} min from {m * h['min_source_ratio']}+ min of video" in text


def test_the_moments_are_the_real_shorts(off):
    ctx = _ctx()
    shorts = ctx["d"]["shorts"]
    if not shorts:
        pytest.skip("the Shorts are not committed")
    section = _section(_render(ctx), "moments")
    cuts = re.findall(r'<li class="e-cut"><img src="([^"]+)"', section)
    assert cuts == [s["poster_src"] for s in shorts]
    for s in shorts:
        assert f"{round(s['duration'])} s, opening on “{s['hook']}”" in _text(section)
    assert "the part about pricing" in _text(section), "the prompt option exists"


def test_finishing_touches_are_the_job_options(off):
    from saas.jobs.service import JobOptions
    from saas.web import redesign

    text = _text(_section(_render(), "finish"))
    for name, label, line in redesign.E_EXTRAS:
        assert name in JobOptions.model_fields, name
        assert f"{label} {line}" in text


def test_languages_are_the_registry_and_word_captions_only_where_proven(off):
    from app.clipper import languages
    from saas.web import content, redesign

    facts = redesign.language_facts()
    section = _section(_render(), "languages")
    chips = re.findall(r"<li( class=\"e-lang--word\")?>([^<]+)", section.split('class="e-langs"', 1)[1])
    assert [n for _w, n in chips] == [lang.name for lang in languages.LANGUAGES]
    assert [n for w, n in chips if w] == facts["word"]
    assert ("Hindi" in facts["word"]) == content.hindi_word_captions()
    assert facts["word"] == [lang.name for lang in languages.LANGUAGES if lang.captions == "word"
                             and (lang.code != "hi" or content.hindi_word_captions())]
    assert f"captions in {facts['translated']} more at no extra cost" in _text(section)


def test_no_translated_captions_no_claim(off):
    ctx = _ctx()
    ctx["ours"] = {**ctx["ours"], "languages": {**ctx["ours"]["languages"], "translated": 0}}
    text = _text(_section(_render(ctx), "languages"))
    assert "more at no extra cost" not in text and "also come captioned" not in text


def test_autopilot_is_coming_until_youtube_is_on_and_names_only_plans_on_sale(off, monkeypatch):
    from saas.autopilot import runner
    from saas.config import settings
    from saas.publish.config import publish_settings
    from saas.web import content

    page = _render()
    index = _section(page, "story")
    assert re.search(r'href="#autopilot"[^>]*>.*?<span class="e-tag">Coming</span>', index)
    section = _section(page, "autopilot")
    text = _text(section)
    assert "Coming" in text.split("Autopilot:")[0], "the chapter's own tag"
    assert "Coming as each platform approves us" in text and "It posts to" not in text
    assert f"every {int(runner.POLL.total_seconds() // 60)} minutes" in text
    assert f"{int(runner.JUDGE_AFTER.total_seconds() // 3600)} hours after it posts" in text
    plans = [p for p in content.price_rows()["plans"] if p["autopilot"]]
    assert [p["name"] for p in plans] == ["Studio"], "the Autopilot plan is not on sale"
    assert "₹999" not in _text(page)
    assert "Coming as each platform approves us." in _text(_section(page, "pricing"))

    monkeypatch.setattr(settings, "autopilot_on_sale", True)
    page = _render()
    text = _text(_section(page, "autopilot"))
    assert "Autopilot 1 channel, up to 3 Shorts a day, ₹999 a month" in text
    assert "Autopilot ₹999 3,000 min" in _text(_section(page, "pricing"))

    monkeypatch.setattr(publish_settings, "youtube", "on")
    page = _render()
    text = _text(_section(page, "autopilot"))
    assert "It posts to YouTube Shorts" in text and "Coming" not in text
    assert 'class="e-tag"' not in _section(page, "story")
    assert "Coming as each platform approves us" not in _text(_section(page, "pricing"))


def test_api_chapter_is_the_mcp_tools_and_the_paid_plans(off):
    from saas.web import content

    text = _text(_section(_render(), "api"))
    assert f"its {len(content.MCP_TOOLS)} MCP tools" in text
    for name, *_rest in content.MCP_TOOLS:
        assert name in text
    plans = content.api_plans()
    assert "Autopilot" not in plans
    assert f"every paid plan: {', '.join(plans[:-1])} and {plans[-1]}." in text


def test_the_lowest_price_is_said_only_while_it_is_true(off):
    ctx = _ctx()
    bars = ctx["bars"]
    ours = float(bars[0]["value"].lstrip("₹"))
    assert ctx["story"]["cheapest"] == all(float(b["value"].lstrip("₹")) > ours for b in bars[1:])
    head = _text(_section(_render(ctx), "compare"))
    if ctx["story"]["cheapest"]:
        assert f"{bars[0]['value']} a minute of video, the lowest of the tools here." in head
    ctx["story"] = {**ctx["story"], "cheapest": False}
    head = _text(_section(_render(ctx), "compare"))
    assert "the lowest" not in head and "Zebracut beside Opus Clip." in head


@pytest.mark.parametrize("verified", [False, True])
def test_caption_and_hindi_rows_are_the_registry_and_the_flag(off, monkeypatch, verified):
    """Chapter 08's (and every comparison page's) "Captions" and "Hindi videos" rows, and the FAQ, are
    content.hindi_copy: the language count and the word-by-word names from the registry (language_facts), the rest as
    line captions, translated captions when the job options have them; Hindi word by word only once verified."""
    from saas.web import content, redesign

    monkeypatch.setattr(content, "HINDI_WORD_CAPTIONS_VERIFIED", verified)
    facts, copy = redesign.language_facts(), content.hindi_copy()
    assert facts["word"] == (["English", "Hindi"] if verified else ["English"])
    others = facts["count"] - facts["word_count"]
    assert copy["captions"] == (f"{facts['count']} languages; word by word in {' and '.join(facts['word'])}, "
                                f"line captions in the other {others}"
                                + (f"; translated captions in up to {facts['translated']} more per Short"
                                   if facts["translated"] else ""))
    if verified:
        assert "word by word" in copy["row"] and "line captions" not in copy["row"]
    else:
        for key in ("row", "line", "hi_line"):
            assert "word" not in copy[key] and "शब्द" not in copy[key], key
        assert "line captions: the hook and summary lines on screen in Hindi" in copy["row"]
    page = _render()
    table = _text(_section(page, "compare"))
    assert f"Captions {copy['captions']}" in table
    assert f"Hindi videos {copy['row']}" in table
    faq = _text(_section(page, "faq"))
    assert f"{copy['captions']}. Line captions are the hook and summary lines on screen" in faq
    rival = content.rival_context("opus-clip", content._facts(content.ours(static=True), "Zebracut"))
    rows = {r["key"]: str(r["ours"]) for r in rival["rows"]}
    assert htmllib.unescape(rows["captions"]) == copy["captions"] and htmllib.unescape(rows["hindi"]) == copy["row"]


def test_the_deploy_script_sets_the_flag():
    from pathlib import Path

    deploy = (Path(__file__).resolve().parents[2] / "scripts" / "deploy_site.ps1").read_text(encoding="utf-8")
    assert re.search(r'^\$env:SAAS_AUTOPILOT_ON_SALE = "(?:true|false)"', deploy, re.M)
