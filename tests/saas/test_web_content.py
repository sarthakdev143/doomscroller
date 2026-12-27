"""The content pages (saas/web/content.py): comparisons, guides, use cases, the Hindi page and the developer docs.

What must hold, for the classic export and for direction D or E as the home page:
- every page exports, is indexable, has exactly one <h1>, a canonical URL at its own trailing-slash path, OG tags, an
  answer straight after the title, questions whose FAQPage is word for word what the page shows, and a place in the
  sitemap, llms.txt and llms-full.txt; its internal links use trailing slashes and land on exported pages;
- our prices are the seed catalog's, and nothing else in rupees is ours: every other figure is a competitor's, marked
  data-src with the competitive analysis's tag, and every one of them is in that memo; every tag's URL is the memo's;
- what Hindi clips get follows the clipper (app/clipper/standalone.py); no page states a cap on Shorts per video;
- no "used with permission", footage credits, defensive lines, ratings or reviews; the brand comes from config;
- D's look without D's weight: content-d.css, the D faces, no film, no loader, no autoplay; D's Shorts and stills only
  where the export publishes them; /hi/ in Hindi, paired with the home page by hreflang;
- the docs name only what the code serves: the /api/v1 routes, the MCP server's tools, the job options' model;
- the app renders every page too, and D's footer (behind d_plus) links every one of them.
"""
from __future__ import annotations

import html as htmllib
import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MEMO = ROOT / "docs" / "saas" / "competitive-analysis-2026-11.md"
MEDIA = ROOT / "saas" / "web" / "static" / "media" / "d"
SEED = ROOT / "saas" / "billing" / "seed_catalog.json"
PUBLIC = "https://z.pages.dev"


def _exporter():
    spec = importlib.util.spec_from_file_location("saas_export_static", ROOT / "scripts" / "saas_export_static.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _export(out: Path, **kw) -> Path:
    _exporter().export(out, brand="Zebracut", public_url=PUBLIC, support_email="hi@zebracut.test", **kw)
    return out


@pytest.fixture(scope="module")
def classic(tmp_path_factory):
    return _export(tmp_path_factory.mktemp("content-classic") / "public")


@pytest.fixture(scope="module")
def home_d(tmp_path_factory):
    if not (MEDIA / "film.json").is_file() or not (MEDIA / "shorts.json").is_file():
        pytest.skip("D's media is not committed")
    return _export(tmp_path_factory.mktemp("content-d") / "public", landing="d")


@pytest.fixture(scope="module")
def home_e(tmp_path_factory):
    if not (MEDIA / "shorts.json").is_file():
        pytest.skip("D's Shorts are not committed")
    return _export(tmp_path_factory.mktemp("content-e") / "public", landing="e")


@pytest.fixture(params=["classic", "home_d", "home_e"])
def site(request):
    return request.getfixturevalue(request.param)


def _paths() -> list[str]:
    from saas.web import content

    return list(content.PAGES)


def _page(out: Path, path: str) -> str:
    return (out / path.strip("/") / "index.html").read_text(encoding="utf-8")


def _body(page: str) -> str:
    return page[page.index("<body"):]


def _text(fragment: str) -> str:
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", fragment, flags=re.S)
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", body)).split())


def _plain(fragment: str) -> str:
    """Text as saas/web/seo.py reads it: inline elements run into their neighbours, blocks are apart."""
    fragment = re.sub(r"</?(?:span|a|code|strong|em|b|i)(?=[\s>/])[^>]*>", "", fragment)
    return _text(fragment)


def _graph(page: str) -> dict[str, dict]:
    (block,) = re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, flags=re.S)
    return {n["@type"]: n for n in json.loads(block)["@graph"]}


THEIRS = re.compile(r'<span class="ct-their" data-src="([A-Z]+\d+)">(.*?)</span>', re.S)
NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"  # 1,499 and 0.30, never the comma after "₹99,"
MONEY = re.compile(rf"([$₹])\s?({NUMBER})")


# ---- every page is a real, indexable page ---------------------------------------------------------------------------

def test_every_content_page_exports_indexable_with_one_h1_and_its_canonical(site):
    sitemap = (site / "sitemap.xml").read_text(encoding="utf-8")
    llms = (site / "llms.txt").read_text(encoding="utf-8")
    full = (site / "llms-full.txt").read_text(encoding="utf-8")
    for path in _paths():
        page = _page(site, path)
        url = f"{PUBLIC}{path}"
        assert path.endswith("/") and path.startswith("/")
        assert not re.search(r'<meta name="robots" content="[^"]*noindex', page), path
        assert page.count('<link rel="canonical"') == 1 and f'<link rel="canonical" href="{url}">' in page, path
        assert len(re.findall(r"<h1\b", page)) == 1, path
        for prop in ("og:title", "og:description", "og:url", "og:image"):
            assert f'property="{prop}"' in page, (path, prop)
        assert f'<meta property="og:url" content="{url}">' in page, path
        title = htmllib.unescape(re.search(r"<title>(.*?)</title>", page).group(1))
        assert title.endswith(" | Zebracut") and len(title) <= 75, (path, title)
        desc = htmllib.unescape(re.search(r'<meta name="description" content="([^"]*)">', page).group(1))
        assert 90 <= len(desc) <= 175, (path, len(desc))
        assert f"<loc>{url}</loc>" in sitemap, path
        assert f"]({url})" in llms, path
        assert f"URL: {url}\n" in full, path


def test_the_first_paragraph_is_the_answer(site):
    """AEO: the paragraph straight after the H1 says the whole thing, naming the product."""
    for path in _paths():
        page = _page(site, path)
        after = page[page.index("</h1>"):]
        first = re.search(r"<p\b[^>]*>(.*?)</p>", after, flags=re.S)
        assert re.search(r'class="(?:[^"]* )?ct-answer"', first.group(0)), path
        text = _text(first.group(1))
        assert "Zebracut" in text or "CapCut" in text, path
        words = len(text.split())
        assert 30 <= words <= 95, (path, words)


def test_questions_are_details_and_their_schema_is_word_for_word(site):
    for path in _paths():
        page = _page(site, path)
        start = page.index('data-track-section="faq"')
        section = page[start:page.index("</section>", start)]
        items = re.findall(r"<details\b.*?</details>", section, flags=re.S)
        assert len(items) >= 5, path
        visible = []
        for item in items:
            q = re.search(r"<summary\b[^>]*>(.*?)</summary>", item, flags=re.S).group(1)
            visible.append((_plain(q), _plain(item[item.index("</summary>") + len("</summary>"):])))
        faq = _graph(page)["FAQPage"]["mainEntity"]
        assert [(e["name"], e["acceptedAnswer"]["text"]) for e in faq] == visible, path


def test_internal_links_use_trailing_slashes_and_land(site):
    for path in _paths():
        body = _body(_page(site, path))
        for href in re.findall(r'href="(/[^"]*)"', body):
            if href.startswith("/static/") or href.startswith("/#"):
                continue
            target, _hash, _frag = href.partition("#")
            assert target.endswith("/"), (path, href)
            assert (site / target.strip("/") / "index.html").is_file() or target == "/", (path, href)
        for href in re.findall(r'href="#([^"]+)"', body):
            assert f'id="{href}"' in body, (path, href)


def test_the_content_pages_link_each_other_from_every_footer(site):
    from saas.web import content

    for path in _paths():
        foot = _page(site, path).split('<footer class="sf">', 1)[1]
        for other in content.PAGES:
            assert f'href="{other}"' in foot, (path, other)
        for legal in ("/pricing/", "/privacy/", "/terms/", "/refunds/", "/cookies/"):
            assert f'href="{legal}"' in foot, (path, legal)


# ---- Hindi --------------------------------------------------------------------------------------------------------

def test_hreflang_pairs_the_home_page_and_the_hindi_page(site):
    alternates = {"en": f"{PUBLIC}/", "hi": f"{PUBLIC}/hi/", "x-default": f"{PUBLIC}/"}
    for name in ("index.html", "hi/index.html"):
        head = (site / name).read_text(encoding="utf-8").split("</head>")[0]
        found = dict(re.findall(r'<link rel="alternate" hreflang="([^"]+)" href="([^"]+)">', head))
        assert found == alternates, name
    hi = _page(site, "/hi/")
    assert hi.startswith('<!doctype html>\n<html lang="hi">')
    assert _graph(hi)["WebPage"]["inLanguage"] == "hi"
    hindi_text = _text(_body(hi).split("<footer")[0])
    assert re.search(r"[ऀ-ॿ]{3,}", hindi_text), "the page is in Hindi"
    for english in (" free", " on paid plans", " and Kick", "Questions, answered"):
        assert english not in hindi_text, english
    for path in _paths():
        if path != "/hi/":
            page = _page(site, path)
            assert 'hreflang="' not in page.split("</head>")[0], path
            assert page.startswith('<!doctype html>\n<html lang="en">') and _graph(page)["WebPage"]["inLanguage"] == "en"


def test_the_hindi_page_is_es(site):
    """The owner, 2026-12-01: /hi/ in the home page's look (E's sheet, header, sections and footer), and no English
    Shorts on it, whether or not the export publishes them; the Devanagari face only for a Hindi page."""
    hi = _page(site, "/hi/")
    body = _body(hi)
    assert "<video" not in body and "/static/media/d/" not in body, "no English-speaking Shorts"
    assert '<header class="e-head">' in body and 'class="e-hero"' in body and '<footer class="sf">' in body
    assert re.search(r'data-track="content-head-cta" data-head-cta>', body)
    assert re.search(r'data-track="content-hero-cta" data-hero-cta>', body)
    css = (ROOT / "saas" / "web" / "static" / "css" / "redesign-e.css").read_text(encoding="utf-8")
    assert 'font-family: "E Devanagari"' in css and "unicode-range: U+0900-097F" in css
    assert re.search(r'body\.page-e:lang\(hi\) \{\s*--e-font: "Inter", "E Devanagari"', css)


UNCAPTIONED_LINES = ("hook and summary lines", "English only for now", "no word-by-word captions",
                     "where the speech engine times each word", "15 to 30 seconds", "Hindi captioned word by word today",
                     "word-by-word Hindi captions", "हुक और सारांश की लाइनें", "सिर्फ़ अंग्रेज़ी में", "15 से 30")
WORD_CLAIMS = ("Hindi, word by word", "captioned word by word in Devanagari", "captions every word in Devanagari",
               "हिंदी, शब्द-दर-शब्द", "हर शब्द का कैप्शन")


def test_hindi_lines_claim_only_what_is_verified(site):
    """Hindi word captions depend on Sarvam's per-word timings, not yet checked against a live reply, so the claim
    is one explicit constant (content.HINDI_WORD_CAPTIONS_VERIFIED, the owner's to flip after stt-eval for hi). While
    it is False: no page claims Hindi word captions outright; the Hindi pages promise the hook and summary lines,
    with word captions only where the speech engine times each word; and the clipper really does work that way."""
    from saas.web import content

    assert content.hindi_word_captions() is bool(content.HINDI_WORD_CAPTIONS_VERIFIED)
    if content.HINDI_WORD_CAPTIONS_VERIFIED:
        return  # test_hindi_word_captions_flip_every_line covers that side
    for path in _paths():
        text = _text(_body(_page(site, path)))
        for claim in WORD_CLAIMS:
            assert claim not in text, (path, claim)
    for path in ("/use-cases/hindi-creators/", "/hi/", "/alternatives/opus-clip/"):
        text = _text(_body(_page(site, path)))
        assert "hook and summary lines" in text or "हुक और सारांश की लाइनें" in text, path
    for path in _paths():  # no hedged word-caption claim for Hindi either: line captions until verified
        text = _text(_body(_page(site, path)))
        assert "where the speech engine times each word" not in text and "हर शब्द का समय" not in text, path
    assert "line captions" in _text(_body(_page(site, "/use-cases/hindi-creators/")))
    standalone = (ROOT / "app" / "clipper" / "standalone.py").read_text(encoding="utf-8")
    # word captions on Hindi (any language) exactly when the transcript is word-timed; otherwise the 15-30 s
    # clean-vlog picks
    assert "timed = languages.word_timed(transcript)" in standalone
    assert '"min_sec": 15, "max_sec": min(max_clip_seconds, 30)' in standalone
    assert "clean_vlog = speech and not timed" in standalone


def test_hindi_word_captions_flip_every_line(tmp_path, monkeypatch):
    """When the owner sets HINDI_WORD_CAPTIONS_VERIFIED, every page changes with it: nothing still says Hindi gets
    only its hook and summary lines, runs 15-30 s, or that a competitor is ahead on Hindi captions."""
    from saas.web import content

    monkeypatch.setattr(content, "HINDI_WORD_CAPTIONS_VERIFIED", True)
    out = _export(tmp_path / "public")
    for path in _paths():
        text = _text(_body(_page(out, path)))
        for line in UNCAPTIONED_LINES:
            assert line not in text, (path, line)
    assert "word by word in English and Hindi" in content.hindi_copy()["captions"]
    assert content.hindi_copy()["captions"] in _text(_body(_page(out, "/alternatives/opus-clip/")))
    assert "हर शब्द का कैप्शन" in _text(_body(_page(out, "/hi/")))


def test_caption_looks_are_the_products():
    """The six styles the pages name are the job option's (service.CAPTION_STYLES), labelled as the picker labels
    them (app/clipper/caption_styles.py)."""
    from app.clipper import caption_styles
    from saas.jobs.service import CAPTION_STYLES
    from saas.web import content

    assert tuple(content.CAPTION_STYLE_LABELS) == tuple(CAPTION_STYLES)
    assert content.CAPTION_STYLE_LABELS == {s.name: s.label for s in caption_styles.STYLES.values()}


# ---- prices -------------------------------------------------------------------------------------------------------

def _our_figures(currency: str) -> set[str]:
    """Every figure of ours a page priced in `currency` may show, worked out here from the catalog: each published
    pack's and public plan's price and price per minute (rupees to the paisa, dollars to a hundredth of a cent), the
    home page's own quotes (redesign.d_quote) at a few lengths, and on the dollar copy the tools' rupee prices per minute
    converted at the memo's rate (not the memo's own figures, so not marked as theirs)."""
    from saas.web import content, redesign, routes

    cat = json.loads(SEED.read_text(encoding="utf-8"))
    prices = {(p["item_kind"], p["item_slug"], p["interval"]): p["amount_minor"] for p in cat["prices"]
              if p["currency"] == currency and p["tier"] == "default"}
    sym, places = ("₹", 2) if currency == "INR" else ("$", 4)

    def money(minor: int) -> str:
        return f"{sym}{minor // 100:,}" if minor % 100 == 0 else f"{sym}{minor / 100:,.2f}"

    out: set[str] = set()
    for k in cat["packs"]:
        if k.get("published"):
            minor = prices[("pack", k["slug"], "once")]
            out |= {money(minor), f"{sym}{minor / k['credits'] / 100:.{places}f}"}
    for p in cat["plans"]:
        if p.get("public") and p.get("published"):
            minor = prices[("plan", p["slug"], "month")]
            out |= {money(minor), f"{sym}{minor / p['monthly_credits'] / 100:.{places}f}"}
    d = redesign.d_context(routes.STATIC_DIR, lambda u: u, currency)
    out |= {redesign.d_quote(m, d["price"])["amount"] for m in (10, 30, 60, 120)}
    out |= set(re.findall(r"[₹$][\d,.]*\d", redesign.d_more(d["price"])))  # what each extra minute of Shorts adds
    # a highlights video costs exactly its source minutes (saas/jobs/service.py highlights_quote)
    out |= {redesign.d_amount(m, d["price"]) for m in (60, 120, 180)}
    out.add(d["per_minute"])
    if currency != "INR":
        out |= {content.money(content.rival_value(v, currency), currency)
                for r in content.RIVALS.values() for _l, v, _t in r["chart"]}
    return out


def test_the_feature_pages_describe_what_the_job_options_have():
    """The cricket page sells Long highlights and the translation page translated captions: each stands only while
    the job options make that, with the numbers the pages read."""
    from saas.jobs import service
    from saas.web import content, redesign

    fields = service.JobOptions.model_fields
    assert "highlights" in fields["output"].annotation.__args__, "remove /use-cases/cricket-highlights/"
    assert "/use-cases/cricket-highlights/" in content.PAGES
    assert service.highlights_terms()["minutes"] == list(service.HIGHLIGHT_MINUTES)
    assert "caption_languages" in fields and redesign.language_facts()["translated"] > 0, \
        "remove /translate-shorts-captions/"
    assert "/translate-shorts-captions/" in content.PAGES


def _ours_only(page: str) -> str:
    """The page's visible text without the competitors' figures and the Shorts' own titles."""
    body = THEIRS.sub(" ", _body(page))
    body = re.sub(r'<section class="ct-sec ct-shorts".*?</section>', " ", body, flags=re.S)
    return _text(body)


@pytest.mark.parametrize("prefix, currency, sym", [("", "USD", "$"), ("inr", "INR", "₹")])
def test_every_price_of_ours_is_the_catalogs(site, prefix, currency, sym):
    """Every page twice (owner, 2026-12-04): dollars at its path, rupees under /inr/ (served to India by the edge)."""
    from saas.web import redesign, routes

    ours = _our_figures(currency)
    for path in _paths():
        text = _ours_only(_page(site / prefix, path))
        for symbol, amount in MONEY.findall(text):
            assert symbol == sym, (path, f"{symbol}{amount}: another currency outside a sourced competitor fact")
            assert f"{sym}{amount}" in ours, (path, f"{sym}{amount} is not a price in the catalog")
    page = _page(site / prefix, "/alternatives/opus-clip/")
    per_minute = redesign.d_context(routes.STATIC_DIR, lambda u: u, currency)["per_minute"]
    assert per_minute.startswith(sym) and f"{per_minute} a minute" in _ours_only(page)


def test_every_competitor_figure_is_in_the_memo_with_its_tag(site):
    from saas.web import content

    memo = MEMO.read_text(encoding="utf-8")
    numbers = set(re.findall(NUMBER, memo))
    seen = set()
    for path in _paths():
        for tag, words in THEIRS.findall(_body(_page(site, path))):
            assert tag in content.SOURCES, (path, tag)
            assert f"[{tag}]" in memo, (path, tag)
            seen.add(tag)
            for _symbol, amount in MONEY.findall(htmllib.unescape(words)):
                assert amount in numbers, (path, tag, amount)
            for n in re.findall(NUMBER, htmllib.unescape(re.sub(r"[$₹]", "", words))):
                assert n in numbers, (path, tag, n, words)
    assert {"OP1", "OP9", "OP5", "SM8", "CC6"} <= seen


def test_competitor_prices_come_only_from_their_own_pages(site):
    """A price of theirs is shown only when the analysis read it on the vendor's own page ("own"): no second-hand
    guide and no search snippet (the exchange rate's source, FRED, is the Federal Reserve's own)."""
    from saas.web import content

    for path in _paths():
        for tag, words in THEIRS.findall(_body(_page(site, path))):
            if MONEY.search(htmllib.unescape(words)):
                assert content.SOURCES[tag][2] == "own", (path, tag, words)


def test_every_source_is_the_memos_url_and_kind():
    from saas.web import content

    memo = MEMO.read_text(encoding="utf-8")
    for tag, (_who, url, kind) in content.SOURCES.items():
        if tag == "FX1":
            line = re.search(r"^- \[FX1\] .*$", memo, flags=re.M).group(0)
        else:
            line = re.search(rf"^- \[{tag}\] (\S+).*$", memo, flags=re.M)
            assert line, tag
            assert line.group(1) == url, (tag, url, line.group(1))
            line = line.group(0)
        assert url in line, tag
        memo_kind = re.search(r"\((own|2nd|snip|TP)", line)
        if memo_kind:
            assert kind == memo_kind.group(1), (tag, kind, line)
    assert "92.67" in memo


def test_each_comparison_lists_the_sources_it_uses(site):
    for path in _paths():
        if not path.startswith("/alternatives/") or path == "/alternatives/":
            continue  # the hub is no single comparison: each row links to the page that lists its sources
        body = _body(_page(site, path))
        used = {t for t, _w in THEIRS.findall(body)}
        listed = set(re.findall(r'<li id="src-([a-z]+\d+)">', body))
        assert {t.lower() for t in used} - {"fx1"} <= listed, path


def test_shorts_per_video_are_as_many_as_the_video_holds(site):
    """team/no-clip-cap is merged: no plan caps Shorts per video (saas/jobs/service.py ClipCount: a number of 1 or more,
    or "auto"). The pages say "as many as the video holds" and never name a count as the most one video gives."""
    from pydantic import ValidationError

    from saas.jobs.service import JobOptions

    assert JobOptions(clips="auto").clips == "auto" and JobOptions(clips=500).clips == 500
    with pytest.raises(ValidationError):
        JobOptions(clips=0)
    for path in _paths():
        text = _text(_body(_page(site, path)))
        for pattern in (r"up to \d+ Shorts", r"\d+ Shorts (?:per|a|from one) (?:video|job)", r"the most from one video",
                        r"\d+ clips (?:per|a) (?:video|job)", r"plan's limit"):
            assert not re.search(pattern, text, flags=re.I), (path, pattern)
    for path in ("/long-video-to-shorts/", "/youtube-shorts-maker/", "/use-cases/podcasts/"):
        assert "as many as" in _text(_body(_page(site, path))).lower(), path
    assert "clips 1 or more, or auto 3" in _text(_body(_page(site, "/docs/api/")))


# ---- copy rules ---------------------------------------------------------------------------------------------------

BANNED = ("used with permission", "with permission", "footage:", "credit:", "disclaimer", "not affiliated",
          "trademark", "we never", "rest assured", "don't worry", "no hidden", "100%", "guarantee", "trustpilot",
          "rating", "reviews", "★", "unleash", "supercharge", "revolutioni", "effortless", "seamless", "elevate",
          "in seconds", "game-chang", "trusted by", "cutting-edge", "next-level", "best-in-class", "world-class")


def test_no_permission_lines_defensive_copy_ratings_or_hype(site):
    for path in _paths():
        page = _page(site, path)
        text = _text(_body(page)).lower()
        for phrase in BANNED:
            hit = re.search(rf"(?<![a-z]){re.escape(phrase)}(?![a-z])", text) if phrase[0].isalpha() else phrase in text
            assert not hit, (path, phrase)
        assert "!" not in _text(re.sub(r"<pre\b.*?</pre>", " ", _body(page), flags=re.S)), path
        # Links into the app carry its configured origin (edge-app/app-origin.json), not brand copy.
        app_host = _exporter().default_app_url().lower()
        assert "doomscroller" not in page.lower().replace(app_host, "") and "Zebracut" in page, path


# ---- the look, and its weight -------------------------------------------------------------------------------------

def test_ds_look_without_ds_weight(site):
    for path in _paths():
        page = _page(site, path)
        head = page.split("</head>")[0]
        sheets = [s.split("?")[0] for s in re.findall(r'<link rel="stylesheet" href="([^"]+)"', head)]
        if path == "/hi/":  # the home page's look (owner, 2026-12-01): test_the_hindi_page_is_es
            assert '<body class="page-e">' in page and "/static/css/redesign-e.css" in sheets, path
        else:
            assert re.search(r'<body class="page-d page-content">', page), path
            assert "/static/css/content-d.css" in sheets, path
        assert "/static/css/redesign-d.css" not in sheets and "/static/css/site.css" in sheets, path
        assert "/static/css/pages.css" not in sheets, path
        preloads = re.findall(r'<link rel="preload" href="([^"]+)" as="font"', head)
        # theme-marketing: the merged look preloads the foundation's display face beside Inter (tokens.css Archivo)
        want = ["/static/fonts/inter-latin-wght-normal.woff2",
                "/static/fonts/archivo-latin-wdth-normal.woff2"]
        if path == "/hi/":  # its copy is mostly Devanagari: preload that face too, not just the Latin ones
            want.append("/static/fonts/noto-sans-devanagari-devanagari-wght-normal.woff2")
        assert preloads == want, path
        assert '<meta name="theme-color" content="#0a0a0b">' in head, path
        scripts = [s.split("?")[0] for s in re.findall(r'<script[^>]* src="([^"]+)"', page)]
        assert scripts == ["/static/js/site.js"], (path, scripts)
        assert "d-loader" not in page and "data-d-film" not in page and "/static/js/d/" not in page, path
        assert "autoplay" not in page, path
        for video in re.findall(r"<video\b[^>]*>", page):
            assert 'preload="none"' in video and "controls" in video, (path, video)
        assert 'style="' not in _body(page), path
        assert len(page.encode()) < 90_000, (path, len(page.encode()))
    css = (ROOT / "saas" / "web" / "static" / "css" / "content-d.css").read_text(encoding="utf-8")
    # theme-marketing: the sheet reads its stage/ink/accent and Archivo/Plex faces through the foundation tokens
    # (tokens.css); only the video frame's black is its own literal.
    stripped = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    hexes = {h.lower() for h in re.findall(r"#[0-9a-fA-F]{3,8}\b", stripped)}
    assert hexes <= {"#000"}, hexes
    for classic in ("#ffe500", "yellow", "--d-red: #", "--d-bg: #"):
        assert classic not in stripped, classic
    assert "--d-display: \"Content Devanagari\", var(--font-sans)" in css and "--d-text: \"Content Devanagari\", var(--font-body)" in css
    assert "U+20B9" not in css, "the rupee sign would pull the Devanagari face onto every English page"


def test_ds_footage_appears_only_where_the_export_publishes_it(classic, home_d):
    for path in _paths():
        assert "/static/media/d/" not in _page(classic, path), path
    shown = 0
    for path in _paths():
        page = _page(home_d, path)
        for url in re.findall(r'"(/static/media/d/[^"?]+)\?v=[0-9a-f]{10}"', page):
            assert (home_d / url.lstrip("/")).is_file(), (path, url)
            shown += 1
    assert shown, "with D as the home page, the content pages show its stills and Shorts"


def test_every_section_and_control_is_tracked(site):
    for path in _paths():
        body = _body(_page(site, path))
        for tag in re.findall(r"<(?:section|article)\b[^>]*>", body):
            assert "data-track-section=" in tag, (path, tag)
        for tag in re.findall(r"<(?:a|button|summary|select)\b[^>]*>", body):
            assert "data-track=" in tag, (path, tag)
        ids = re.findall(r'\sid="([^"]+)"', body)
        assert len(ids) == len(set(ids)), (path, sorted({i for i in ids if ids.count(i) > 1}))


# ---- the docs name what the code serves -----------------------------------------------------------------------------

def test_the_api_docs_list_the_v1_routes():
    from fastapi.routing import APIRoute

    from saas.jobs import api_v1
    from saas.web import content

    routes = {(m, re.sub(r"\{[^}]+\}", "{}", r.path)) for r in api_v1.router.routes if isinstance(r, APIRoute)
              for m in r.methods}
    listed = {(m, "/api/v1" + re.sub(r"\{[^}]+\}", "{}", p)) for m, p, _w, _s in content.API_ENDPOINTS}
    assert listed == routes
    from saas.auth import keys

    assert [s for s, _w in content.API_SCOPES] == list(keys.DEFAULT_SCOPES)
    from saas.jobs.service import JobOptions

    assert [n for n, _w in content.API_OPTIONS] == list(JobOptions.model_fields), "every job option is documented"
    assert {o["name"]: o["default"] for o in content.api_options()}["aspect"] == "9:16"


def test_the_mcp_docs_list_the_servers_tools():
    from saas.web import content

    source = (ROOT / "saas" / "mcp" / "server.py").read_text(encoding="utf-8")
    tools = re.findall(r"@server\.tool\(.*?\n\s+async def (\w+)\(", source, flags=re.S)
    assert [t for t, _a, _w, _s in content.MCP_TOOLS] == tools
    for tool, args, _w, _s in content.MCP_TOOLS:  # each tool's arguments, as the server declares them
        signature = re.search(rf"async def {tool}\((.*?)\) -> str:", source, flags=re.S).group(1)
        declared = [a for a in re.findall(r"^\s+(\w+): ", signature, flags=re.M) if a != "ctx"]
        if not declared:  # a one-line signature: "ctx: Context, job_id: ..."
            declared = [a for a in re.findall(r"(\w+): ", signature) if a != "ctx"]
        assert [a for a in args.split(", ") if a] == declared, (tool, declared)


def test_the_job_flow_and_package_limits_are_the_codes():
    from saas.models.jobs import ACTIVE_STATUSES, FINAL_STATUSES
    from saas.web import content

    assert content.JOB_FLOW == ACTIVE_STATUSES and content.JOB_ENDS == FINAL_STATUSES
    package = (ROOT / "saas" / "jobs" / "package.py").read_text(encoding="utf-8")
    assert "len(keywords) >= 15" in package, "the YouTube tag count the pages state"


def test_the_docs_never_point_at_the_static_host(classic):
    for path in ("/docs/api/", "/docs/mcp/"):
        page = _page(classic, path)
        assert f"{PUBLIC}/api" not in page and f"{PUBLIC}/mcp" not in page, path
        assert "https://&lt;app-host&gt;" in page, path


# ---- the app and the home page ------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["/hi/", "/docs/"])
@pytest.mark.parametrize("google_only, expected", [(True, "/auth/google/start?next=/app"), (False, "/signup")])
def test_content_ctas_follow_google_only_mode(path, google_only, expected):
    from saas.templating import templates
    from saas.web import content, routes

    template = content.PAGES[path][0]
    ctx = routes.common_context(path, PUBLIC)
    ctx.update(content.page_context(path, brand="Zebracut", public_url=PUBLIC, static=False,
                                    with_media=False, static_dir=routes.STATIC_DIR, asset=lambda u: u))
    ctx.update(static_export=False, analytics={"ga4": "", "clarity": ""}, google_only=google_only)
    html = templates.env.get_template(template).render(ctx)
    for track in ("content-head-cta", "content-hero-cta", "content-join-cta"):
        m = re.search(rf'href="([^"]+)"[^>]*data-track="{track}"', html)
        assert m and m.group(1) == expected, (track, m and m.group(1))
    if path == "/hi/":
        assert "मुफ़्त शुरू करें" in html


def test_the_app_renders_every_content_page(client):
    for path in _paths():
        res = client.get(path.rstrip("/"))
        assert res.status_code == 200, path
        assert len(re.findall(r"<h1\b", res.text)) == 1, path
        assert 'data-track-section="faq"' in res.text, path


def test_ds_footer_links_every_content_page_behind_d_plus():
    from saas.templating import templates
    from saas.web import content, redesign, routes

    exporter = _exporter()
    ctx = routes.common_context("/", PUBLIC)
    ctx.update(routes.landing_context(pricing=None, static=True))
    ctx.update(redesign.context(routes.STATIC_DIR, lambda u: u))
    ctx.update(static_export=True, analytics={"ga4": "", "clarity": ""}, google_only=False)
    ctx.update(exporter.d_extras())
    tpl = templates.env.get_template("redesign/d.html")
    foot = tpl.render(ctx).split('<footer class="d-foot">', 1)[1]
    for path in content.PAGES:
        assert f'href="{path}"' in foot, path
    assert len(re.findall(r'data-track="site-', foot)) == len(content.PAGES)
    plain = tpl.render({**ctx, "d_plus": False}).split('<footer class="d-foot">', 1)[1]
    assert 'data-track="site-' not in plain, "the approved page stays as approved"
