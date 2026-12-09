"""The short home page (docs/saas/home-story.md, docs/saas/ux-review.md; templates/redesign/e.html, redesign.e_story):
the outcomes for a creator anywhere (owner, 2026-12-04: Shorts in every language first, the Indian languages one card), each driven by the code that does it, and left out or marked "Coming"
while that code or its flag says it is not open to customers. The Autopilot plan is listed only while
SAAS_AUTOPILOT_ON_SALE is on."""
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


def _card(page: str, card_id: str) -> str:
    start = page.index(f'<li class="e-card" id="{card_id}">')
    return page[start:page.index("\n      </li>", start)]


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


def test_the_outcomes_in_order(off):
    page = _render()
    cards = re.findall(r'<li class="e-card" id="([\w-]+)">', _section(page, "outcomes"))
    assert cards == ["shorts", "translate", "highlights", "autopilot", "languages"]


def test_an_outcome_whose_feature_is_gone_is_left_out(off):
    ctx = _ctx()
    ctx["story"] = {**ctx["story"], "highlights": None}
    page = _render(ctx)
    assert 'id="highlights"' not in page
    ctx["ours"] = {**ctx["ours"], "languages": {**ctx["ours"]["languages"], "translated": 0}}
    text = _text(_section(_render(ctx), "outcomes"))
    assert 'id="translate"' not in _render(ctx) and "translated into" not in text


def test_highlights_are_the_job_options_and_their_terms(off):
    from saas.jobs.service import JobOptions, highlights_terms

    assert "highlights" in JobOptions.model_fields["output"].annotation.__args__
    h = highlights_terms()
    text = _text(_card(_render(), "highlights"))
    assert f"up to {h['max_links']} links" in text
    assert f"of {', '.join(map(str, h['minutes'][:-1]))} or {h['minutes'][-1]} minutes" in text


def test_the_proof_is_the_real_shorts(off):
    ctx = _ctx()
    shorts = ctx["d"]["shorts"]
    if not shorts:
        pytest.skip("the Shorts are not committed")
    shorts = [s for s in shorts if s["language"] == "en"] + [s for s in shorts if s["language"] != "en"]  # dollars
    section = _section(_render(ctx), "proof")
    cuts = re.findall(r'<li class="e-cut">\s*<div class="e-cut__frame">\s*<img src="([^"?]+)', section)
    assert cuts == [s["poster_src"].split("?")[0] for s in shorts]
    for s in shorts:
        assert f"{round(s['duration'])} s" in _text(section) and f"“{s['hook']}”" in _text(section)


def test_indian_languages_are_the_registry(off):
    from app.clipper import languages
    from saas.web import redesign

    facts = redesign.language_facts()
    assert facts["indian"] == [lang.name for lang in languages.LANGUAGES if lang.sarvam.endswith("-IN")]
    card = _card(_render(), "languages")
    chips = re.findall(r"<li>([^<]+)</li>", card)
    assert chips == [*facts["indian"], f"+{facts['count'] - len(facts['indian'])} more"]
    assert f"{facts['indian'][0]} and {len(facts['indian']) - 1} more Indian languages" in _text(card)


def test_autopilot_is_coming_until_youtube_is_on_and_names_only_plans_on_sale(off, monkeypatch):
    from saas.config import settings
    from saas.publish.config import publish_settings
    from saas.web import content

    page = _render()
    text = _text(_card(page, "autopilot"))
    assert "Coming" in text and "Coming as each platform approves us." in text
    plans = [p for p in content.price_rows()["plans"] if p["autopilot"]]
    assert [p["name"] for p in plans] == ["Studio"], "the Autopilot plan is not on sale"
    assert "$19.99" not in _text(page)  # the Autopilot plan's price
    assert "Autopilot on Studio. Coming as each platform approves us." in _text(_section(page, "pricing"))

    monkeypatch.setattr(settings, "autopilot_on_sale", True)
    page = _render()
    assert "Autopilot $19.99 3,000 min" in _text(_section(page, "pricing"))

    monkeypatch.setattr(publish_settings, "youtube", "on")
    page = _render()
    assert 'class="e-tag"' not in _card(page, "autopilot") and "Coming" not in _text(_card(page, "autopilot"))
    assert "Coming as each platform approves us" not in _text(_section(page, "pricing"))


def test_the_lowest_price_is_said_only_while_it_is_true(off):
    from saas.web import content

    ctx = _ctx()
    bars = ctx["bars"]
    # every item on sale against every tool's best (content.cheapest, held in both currencies by test_web_cheapest)
    assert ctx["story"]["cheapest"] == content.cheapest()["holds"]
    head = _text(_section(_render(ctx), "compare"))
    if ctx["story"]["cheapest"]:
        said = ctx["ours"]["per_minute_said"]
        assert f"{said[0].upper()}{said[1:]} a minute of video, the lowest of the tools here." in head
    ctx["story"] = {**ctx["story"], "cheapest": False}
    head = _text(_section(_render(ctx), "compare"))
    assert "the lowest" not in head and "Zebracut beside Opus Clip." in head


@pytest.mark.parametrize("verified", [False, True])
def test_caption_and_hindi_rows_are_the_registry_and_the_flag(off, monkeypatch, verified):
    """The comparison's "Captions" and "Hindi videos" rows (as on every comparison page) and the Hindi outcome are
    content.hindi_copy: Hindi word by word only once verified."""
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
    assert f"For Hindi videos, Zebracut {copy['line']}." in _text(_card(page, "languages"))
    rival = content.rival_context("opus-clip", content._facts(content.ours(static=True), "Zebracut"))
    rows = {r["key"]: str(r["ours"]) for r in rival["rows"]}
    assert htmllib.unescape(rows["captions"]) == copy["captions"] and htmllib.unescape(rows["hindi"]) == copy["row"]


def test_the_deploy_script_sets_the_flag():
    from pathlib import Path

    deploy = (Path(__file__).resolve().parents[2] / "scripts" / "deploy_site.ps1").read_text(encoding="utf-8")
    assert re.search(r'^\$env:SAAS_AUTOPILOT_ON_SALE = "(?:true|false)"', deploy, re.M)
