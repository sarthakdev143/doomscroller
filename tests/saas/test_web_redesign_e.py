"""Landing direction E (templates/redesign/e.html, static/css/redesign-e.css, static/js/e.js): a plain product page in
D's look, exported as a noindex preview at /preview/e/ and, with SAAS_LANDING=e, as the home page.

What must hold:
- it is a noindex preview that never reaches the sitemap or a default export; as the home page it is indexable, ships
  D's Shorts and stills and its own app screenshots, never D's film;
- the brand comes from config: no literal in the page, its styles or its script;
- a short page in a fixed order (docs/saas/home-story.md, worldwide since 2026-12-04: hero, trailer, proof, the price,
  outcomes, pricing, the questions, the way in), one <h1>, a header with its four links and the way in;
- the way in: every "Continue with Google" goes to the app's /auth/google/start, the address built from
  the app-origin setting by the export;
- every fact is the product's: the price, the free tier, formats, languages, sources, caption styles, re-renders, the
  charge rule and the plans from the catalog, config and code; the Opus Clip rows and every tool's lowest price per
  minute are the content pages' own figures, each held to the research memo; the eight answers are checked against
  what they rest on;
- no fake proof (logos, testimonials, ratings, user counts) and none of the owner's banned reassurance lines;
- every section and control tracked; CSP-clean; Inter only; no yellow in the page's own colours; the hero's Short
  plays muted only on screen, never by itself under reduced motion, and can be paused.
"""
from __future__ import annotations

import colorsys
import html as htmllib
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "saas" / "web"
TEMPLATE = WEB / "templates" / "redesign" / "e.html"
CSS_E = WEB / "static" / "css" / "redesign-e.css"
JS_E = WEB / "static" / "js" / "e.js"
MEDIA_D = WEB / "static" / "media" / "d"
MEDIA_E = WEB / "static" / "media" / "e"
SEED = ROOT / "saas" / "billing" / "seed_catalog.json"
MEMO = ROOT / "docs" / "saas" / "competitive-analysis-2026-11.md"
APP = "https://app.zebracut.test"
GOOGLE = f"{APP}/auth/google/start?next=/app"
TRACKS = ["hero", "trailer", "proof", "compare", "outcomes", "pricing", "faq", "join"]
THEIRS = re.compile(r'<span class="ct-their" data-src="([A-Z]+\d+)">(.*?)</span>', re.S)
NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
MONEY = re.compile(rf"([$₹])\s?({NUMBER})")


def _exporter():
    spec = importlib.util.spec_from_file_location("saas_export_static", ROOT / "scripts" / "saas_export_static.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _export(out: Path, **kw) -> Path:
    _exporter().export(out, brand="Zebracut", public_url="https://z.pages.dev", support_email="hi@zebracut.test",
                       app_url=APP, **kw)
    return out


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return _export(tmp_path_factory.mktemp("preview-e") / "public", previews=True)


@pytest.fixture(scope="module")
def html(site):
    return (site / "preview" / "e" / "index.html").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def home(tmp_path_factory):
    if not (MEDIA_D / "shorts.json").is_file():
        pytest.skip("the Shorts are not committed")
    return _export(tmp_path_factory.mktemp("home-e") / "public", landing="e", ga4="G-TEST12345")


def _text(fragment: str) -> str:
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", fragment, flags=re.S)
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", body)).split())


def _body(page: str) -> str:
    return page[page.index("<body"):]


def _section(page: str, track: str) -> str:
    start = page.index(f'data-track-section="{track}"')
    return page[start:page.index("</section>", start)]


def _ctx(**extra) -> dict:
    from saas.web import redesign, routes

    ctx = routes.common_context("/preview/e/", "https://z.pages.dev")
    ctx.update(routes.landing_context(pricing=None, static=True))
    ctx.update(redesign.context(routes.STATIC_DIR, lambda u: u))
    ctx.update(redesign.e_context("Zebracut"), brand_name="Zebracut", static_export=True,
               analytics={"ga4": "", "clarity": ""})
    ctx.update(extra)
    return ctx


def _render(**extra) -> str:
    from saas.templating import templates

    return templates.env.get_template("redesign/e.html").render(_ctx(**extra))


def _shorts(lead: str = "en") -> list[dict]:
    """The Shorts in the page's order: the visitor's language first (English on the dollar copy, Hindi on India's
    rupee copy), then the rest as shorts.json lists them."""
    path = MEDIA_D / "shorts.json"
    if not path.is_file():
        pytest.skip("the Shorts are not committed")
    shorts = json.loads(path.read_text(encoding="utf-8"))["shorts"]
    return [s for s in shorts if s.get("language") == lead] + [s for s in shorts if s.get("language") != lead]


@pytest.mark.parametrize("currency, lead", [("USD", "en"), ("INR", "hi")])
def test_the_visitors_language_leads_the_hero_and_both_languages_stay_in_the_proof(currency, lead):
    """Owner, 2026-12-04: the world's copy plays an English Short first, India's the Hindi one (Sourav Joshi); the
    proof lists every Short, each Hindi one with its note that it was edited."""
    from saas.web import redesign

    shorts = _shorts(lead)
    assert shorts[0].get("language") == lead and {s.get("language") for s in shorts} >= {"en", "hi"}
    page = _render(**redesign.e_context("Zebracut", currency))
    reel = re.search(r'<figure class="e-reel">.*?</figure>', page, re.S).group(0)
    assert htmllib.escape(shorts[0]["title"], quote=False) in reel
    sides = re.findall(r'<img class="e-reel__side[^>]*src="([^"?]+)', reel)
    assert [s.split("?")[0] for s in sides] == [f"/static/media/d/{s['poster']}" for s in shorts[1:3]]
    proof = _section(page, "proof")
    cuts = re.findall(r'<li class="e-cut">\s*<div class="e-cut__frame">\s*<img src="([^"?]+)', proof)
    assert [c.split("?")[0] for c in cuts] == [f"/static/media/d/{s['poster']}" for s in shorts]
    for s in shorts:
        if s.get("edited"):
            assert s["edited"] in _text(proof), s["id"]


# ---- the preview, and the home page ----------------------------------------------------------------------------------

def test_a_noindex_preview_that_stays_out_of_the_live_site(site, html, tmp_path):
    exporter = _exporter()
    assert ("redesign/e.html", "preview/e/index.html", "/preview/e/") in exporter.PREVIEWS
    assert '<meta name="robots" content="noindex, nofollow">' in html
    assert '<body class="page-e">' in html
    # theme-marketing: the merged 8x.social + kaleidly.com stage is tokens.css --bg (#0a0a0b)
    assert re.findall(r'<meta name="theme-color" content="([^"]+)">', html) == ["#0a0a0b"]
    for marker in ("{{", "{%", "{#", "Undefined"):
        assert marker not in html, marker
    assert "/preview/" not in (site / "sitemap.xml").read_text(encoding="utf-8")
    assert 'type="application/ld+json"' not in html, "a noindex page carries no structured data"
    plain = tmp_path / "plain"
    exporter.export(plain, brand="Zebracut", public_url="https://z.pages.dev")
    assert not (plain / "preview").exists()
    assert not (plain / "static" / "media" / "e").exists(), "the classic site never carries E's screenshots"


def test_e_as_the_home_page(home):
    from saas.web import redesign, routes

    index = (home / "index.html").read_text(encoding="utf-8")
    assert '<body class="page-e">' in index and 'name="robots"' not in index, "indexable"
    assert '<link rel="canonical" href="https://z.pages.dev/">' in index
    # theme-marketing: the merged 8x.social + kaleidly.com stage is tokens.css --bg (#0a0a0b)
    assert re.findall(r'<meta name="theme-color" content="([^"]+)">', index) == ["#0a0a0b"]
    assert not (home / "preview").exists()
    # what it uses ships, D's film does not
    media = home / "static" / "media"
    assert sorted(p.name for p in (media / "e").iterdir()) == sorted(p.name for p in MEDIA_E.iterdir())
    shipped = {p.name for p in (media / "d").iterdir()}
    for short in _shorts():
        assert {short["file"], short["poster"]} <= shipped
    assert "shorts.json" in shipped and not any(n.endswith(".bin") for n in shipped) and "film.json" not in shipped
    for page in home.rglob("*.html"):
        for url in re.findall(r'"(/static/[^"?]+)(?:\?v=[0-9a-f]{10})?"', page.read_text(encoding="utf-8")):
            assert (home / url.lstrip("/")).is_file(), (page.relative_to(home).as_posix(), url)
    # the content pages show the Shorts and stills, as they do with D
    assert "/static/media/d/" in (home / "alternatives" / "opus-clip" / "index.html").read_text(encoding="utf-8")
    # the search layer: the price it shows becomes an offer
    (graph,) = re.findall(r'<script type="application/ld\+json">(.*?)</script>', index, flags=re.S)
    nodes = {n["@type"]: n for n in json.loads(graph)["@graph"]}
    per_minute = redesign.d_context(routes.STATIC_DIR, lambda u: u)["per_minute"]
    assert [o["price"] for o in nodes["SoftwareApplication"]["offers"]] == ["0", per_minute[1:]]
    assert len(nodes["FAQPage"]["mainEntity"]) == 6
    assert '<meta name="ds:ga4" content="G-TEST12345">' in index and 'data-consent role="region"' in index


def test_the_switch_names_e(tmp_path, monkeypatch):
    exporter = _exporter()
    assert exporter.landing_choice("E") == "e" and exporter.LANDINGS["e"] == "redesign/e.html"
    monkeypatch.setenv("SAAS_LANDING", "e")
    monkeypatch.setenv("SAAS_SUPPORT_EMAIL", "hi@zebracut.test")
    if not (MEDIA_D / "shorts.json").is_file():
        pytest.skip("the Shorts are not committed")
    assert exporter.main(["--out", str(tmp_path / "env")]) == 0
    assert '<body class="page-e">' in (tmp_path / "env" / "index.html").read_text(encoding="utf-8")


def test_the_deploy_script_ships_e():
    """The owner approved E as the home page on 2026-12-01."""
    deploy = (ROOT / "scripts" / "deploy_site.ps1").read_text(encoding="utf-8")
    assert '$env:SAAS_LANDING = "e"' in deploy


# ---- the page --------------------------------------------------------------------------------------------------------

def test_the_brand_comes_from_config(html):
    assert "Zebracut" in html and "doomscroller" not in html.lower().replace("doomscroller-app.pages.dev", "")
    for f in (TEMPLATE, CSS_E, JS_E):
        assert "doomscroller" not in f.read_text(encoding="utf-8").lower(), f.name
    brand = re.search(r'<a class="e-brand" href="/" data-track="e-home" aria-label="Zebracut home">(<svg [^>]*>.*?</svg>)'
                      r"<span>Zebracut</span></a>", html, re.S)
    assert brand and 'aria-hidden="true"' in brand.group(1) and "#e8352c" in brand.group(1), "the mark, then the name"


def test_hidden_wordmark_keeps_a_44px_tap_target():
    # #297/#302: the padding (cancelled by margin) gives a >=44px target at every width without moving
    # the mark: base height 22px (svg) + 11px each side = 44px, width +22px; margin-box unchanged.
    # At <=460px the word is hidden, so 23px svg + 22px = 45x44.
    css = CSS_E.read_text(encoding="utf-8")
    base = re.search(r"\.e-brand \{([^}]*)\}", css, re.S)
    assert base and re.search(r"padding: 11px;[^}]*margin: -11px;", base.group(1)), css[:css.index(".e-brand svg")]
    assert re.search(r"\.e-brand svg \{[^}]*width: 23px;[^}]*height: 22px;", css, re.S)
    block = css[css.index("@media (max-width: 460px)"):]
    block = block[:block.index("@media", 10)]
    assert ".e-brand span" in block and "display: none;" in block


def test_nav_links_get_a_44px_tap_target_on_coarse_pointers():
    """#314: base .e-nav a is 9+9 padding + 14px/1 line = 32px at every width. .e-nav is a flex item of
    .e-head__in (align-items:center), so the nav is content-sized (not stretched to the 58px pill
    content) and the links stay 32px. The coarse/<=640px block -- which already raises the header
    CTA and .e-link to 44px -- must raise .e-nav a too, with the text centred in the taller box.
    Fine-pointer >640px (desktop) must be unchanged: no height treatment in the base rule."""
    css = CSS_E.read_text(encoding="utf-8")
    base = re.search(r"\.e-nav a \{([^}]*)\}", css, re.S)
    assert base, "base .e-nav a rule"
    pad = re.search(r"padding: (\d+)px (\d+)px;", base.group(1))
    assert pad and "500 14px / 1" in base.group(1), base.group(1)
    base_h = 2 * int(pad.group(1)) + 14  # 9+9 + line-height 14
    assert base_h == 32
    assert not re.search(r"(?:min-)?height\s*:", base.group(1)), "desktop (fine, >640px) height must stay 32px"
    assert "inline-flex" not in base.group(1) and "display:" not in base.group(1), "base display unchanged"

    start = css.index("@media (max-width: 640px), (pointer: coarse)")
    block = css[start:]
    block = block[:block.index("@media", 10)]
    rule = re.search(r"\.e-nav a \{([^}]*)\}", block, re.S)
    assert rule, "coarse block must treat .e-nav a (#314)"
    decls = rule.group(1)
    size = re.search(r"(?:min-)?height:\s*(\d+)px;", decls)
    assert size and int(size.group(1)) >= 44, decls
    assert re.search(r"display:\s*(?:inline-)?flex;", decls), "flex so the text can centre in 44px"
    assert re.search(r"align-items:\s*center;", decls), "text vertically centred, as the equal padding centred it"
    assert max(base_h, int(size.group(1))) == 44, "effective coarse tap height is 44px"

    # the only 44px treatment for .e-nav a lives inside that block (fine >640px rules never see it)
    for m in re.finditer(r"\.e-nav a \{([^}]*)\}", css, re.S):
        if re.search(r"(?:min-)?height:\s*44px;", m.group(1)):
            assert start <= m.start() < start + len(block), ".e-nav a 44px treatment must be coarse-block-only"

    # focus ring fits the pill: 60px pill, 1px borders -> 58px content; a centred 44px link leaves
    # 7px top/bottom, and the ring (2px outline + 3px offset) reaches only 5px beyond the link box.
    tokens = (WEB / "static" / "css" / "tokens.css").read_text(encoding="utf-8")
    header_h = int(re.search(r"--header-h:\s*(\d+)px;", tokens).group(1))
    tap = int(re.search(r"--tap:\s*(\d+)px;", tokens).group(1))
    assert header_h == 60 and tap == 44
    pill = re.search(r"\.e-head__in \{([^}]*)\}", css, re.S)
    border = int(re.search(r"border: (\d+)px solid", pill.group(1)).group(1))
    focus = re.search(r":focus-visible \{([^}]*)\}",
                      (WEB / "static" / "css" / "base.css").read_text(encoding="utf-8"), re.S)
    ring = int(re.search(r"outline: (\d+)px solid", focus.group(1)).group(1)) + \
        int(re.search(r"outline-offset: (\d+)px;", focus.group(1)).group(1))
    clearance = (header_h - 2 * border - tap) // 2
    assert clearance == 7 and clearance >= ring, "ring stays inside the pill border (8px from outer edge, 5px ring)"


def test_hindi_price_link_survives_the_phone_nav_hide():
    """#303: at <=900px a phone keeps the one link that matters, the price. The English header's Pricing
    ({{ site_url }}/pricing/) is exempt via the /pricing/ matches; the Hindi header's price link is the
    #price anchor (pages/hi.html), so it needs its own exact exemption, while #how/#faq still hide."""
    css = CSS_E.read_text(encoding="utf-8")
    block = css[css.index("@media (max-width: 900px)"):]
    selector = re.search(r"(\.e-nav a[^{]*)\{[^}]*display:\s*none", block, re.S)
    assert selector, "the <=900px hide rule for .e-nav links"
    exclusions = re.findall(r':not\(\[href(\$?=)"([^"]+)"\]\)', selector.group(1))
    assert ("=", "#price") in exclusions, f"exact #price exemption missing from {selector.group(1)!r}"

    def hidden(href: str) -> bool:
        return not any(href == value if op == "=" else href.endswith(value) for op, value in exclusions)

    hi_nav = re.search(r'<nav class="e-nav"[^>]*>(.*?)</nav>',
                       (WEB / "templates" / "pages" / "hi.html").read_text(encoding="utf-8"), re.S).group(1)
    hi_hrefs = re.findall(r'<a href="([^"]+)"', hi_nav)
    assert hi_hrefs == ["#how", "#price", "#faq"]
    assert not hidden("#price"), "कीमत kept at <=900px, mirroring English Pricing"
    assert hidden("#how") and hidden("#faq"), "the other Hindi links still hide at <=900px"

    en_nav = re.search(r'<nav class="e-nav"[^>]*>(.*?)</nav>', TEMPLATE.read_text(encoding="utf-8"), re.S).group(1)
    en_hrefs = [h.replace("{{ site_url }}", "") for h in re.findall(r'<a href="([^"]+)"', en_nav)]
    assert "#price" not in en_hrefs, "the English header has no #price link for the exemption to keep"
    assert not hidden("/pricing/") and all(hidden(h) for h in en_hrefs if h != "/pricing/")
    assert re.search(r"\.e-head \.e-btn \{[^}]*margin-left: auto;", block), "CTA alignment unchanged at <=900px"


def test_a_short_page_in_order(html):
    """docs/saas/ux-review.md: hero, trailer, proof, the price, outcomes, pricing, questions, the way in; nothing else.
    The headline is the owner's position (2026-12-04), never "cheapest": the proof of the price is the section below."""
    main = html[html.index("<main"):html.index("</main>")]
    assert re.findall(r'<section\b[^>]*data-track-section="([\w-]+)"', main) == TRACKS
    assert html.count("<h1") == 1
    h1 = _text(re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S).group(1))
    assert h1 == "The best and most affordable YouTube tool, end to end." and "cheapest" not in h1.lower()
    for track in TRACKS[2:]:  # the trailer card is a control, not a section with a heading
        assert len(re.findall(r"<h2\b", _section(html, track))) == 1, track
    head = re.search(r'<header class="e-head">(.*?)</header>', html, re.S).group(1)
    nav = re.findall(r'<a href="([^"]+)" data-track="e-nav-\w+">([^<]+)</a>', head)
    assert nav == [("#proof", "Proof"), ("#features", "Features"), ("/pricing/", "Pricing"), ("#faq", "FAQ")]
    for anchor in ("proof", "features", "shorts", "languages", "autopilot", "compare", "pricing", "faq", "join"):
        assert f'id="{anchor}"' in main, anchor
    words = len(_text(main).split())
    assert words < 1000, f"the home page is short: {words} words, the questions' answers included"


def test_every_way_in():
    """Google's sign-in at the app's origin, from the export's app-origin setting (never typed in),
    with no opaque vendor parameter carrying a dead waitlist intent."""
    exporter = _exporter()
    page = _render(google_only=True)
    assert 'href="/auth/google/start?next=/app"' in page, "relative in the template"
    assert "pages.dev" not in TEMPLATE.read_text(encoding="utf-8")
    exported = exporter.app_links(page, exporter.default_app_url())
    links = re.findall(r'<a class="e-btn e-btn--google[^"]*" href="([^"]+)" data-track="(e-\w+-google)"[^>]*>(.*?)</a>',
                       exported, re.S)
    assert [t for _h, t, _l in links] == ["e-head-google", "e-hero-google", "e-join-google"]
    # the header waits for the hero's to scroll away (site.js, site.css)
    assert re.search(r'data-track="e-head-google" data-head-cta>', exported)
    assert re.search(r'data-track="e-hero-google" data-hero-cta>', exported)
    for href, _track, inner in links:
        assert href == f"{exporter.default_app_url()}/auth/google/start?next=/app", href
        assert _text(inner) == "Continue with Google", "named in full, even where a small phone shows only Continue"
        assert 'aria-hidden="true"' in inner.split("</svg>")[0], "Google's mark is decoration"
    hero = _section(page, "hero")
    assert "or join with email" not in hero and "data-e-email" not in hero
    join = page[page.index('id="join"'):page.index("</main>")]
    assert "<form" not in join and "data-waitlist-form" not in join
    assert "Start with your Google account." in join
    assert "challenges.cloudflare.com" not in page and "/static/js/waitlist.js" not in page


def test_the_export_points_google_at_the_app(html):
    assert html.count(f'href="{GOOGLE}"') == 0, "the preview renders /signup; Google-only is covered by test_every_way_in"
    assert html.count('href="https://app.zebracut.test/signup"') == 4


@pytest.mark.parametrize("google_only, expected", [(True, "/auth/google/start?next=/app"), (False, "/signup")])
def test_the_pricing_cta_goes_the_same_way_in_as_the_header_and_hero(google_only, expected):
    page = _render(google_only=google_only)
    m = re.search(r'<a class="e-btn" href="([^"]+)" data-track="e-pricing-join">Start with your free Shorts</a>',
                  _section(page, "pricing"))
    assert m and m.group(1) == expected
    assert 'href="#join"' not in _body(page)


def test_every_section_and_control_is_tracked(html):
    body = _body(html)
    for tag in re.findall(r"<(?:section|article)\b[^>]*>", body):
        assert "data-track-section=" in tag, tag
    for tag in re.findall(r"<(?:a|button|summary|select)\b[^>]*>", body):
        assert "data-track=" in tag, tag
    ids = re.findall(r'\sid="([^"]+)"', body)
    assert len(ids) == len(set(ids))


# ---- every fact is the product's -------------------------------------------------------------------------------------

def test_the_hero_says_the_position(html):
    """The one line (docs/saas/ux-review.md): what it does from the registry and the job options (Autopilot "coming"
    while it is not live), the price per minute, and the free tier."""
    from saas.web import redesign, routes

    d = redesign.d_context(routes.STATIC_DIR, lambda u: u)
    facts = redesign.language_facts()
    hero = _text(_section(html, "hero"))
    assert f"Long videos into Shorts in {facts['count']} languages, with translated captions and long highlights. " \
           "Autopilot is coming. Under 1¢ a minute of video." in hero
    assert d["per_minute"].startswith("$0.00"), "under a cent, so the words say so"
    assert f"Your first {d['free']['shorts']} Shorts are free." in hero
    assert "We let people in" not in hero


def test_the_outcomes_are_what_the_product_does(html):
    from saas.config import settings
    from saas.web import content, redesign

    facts = redesign.language_facts()
    text = _text(_section(html, "outcomes"))
    assert f"For Hindi videos, Zebracut {content.hindi_copy()['line']}." in text, "content.hindi_copy decides"
    chips = re.findall(r"<li>([^<]+)</li>", _section(html, "outcomes").split('class="e-langs"', 1)[1].split("</ul>")[0])
    assert chips == [*facts["indian"], f"+{facts['count'] - len(facts['indian'])} more"]
    assert f"translated into up to {facts['translated']} more languages" in text
    assert "Also: six caption styles, 4 formats from one cut" in text
    proof = _text(_section(html, "proof"))
    parts = (WEB / "static" / "js" / "app-job.js").read_text(encoding="utf-8")
    assert '["hook", "Hook"], ["pacing", "Pacing"], ["completeness", "Ending"], ["story", "Story"]' in parts
    assert "scored on its hook, pacing, ending and story" in proof
    editor = (WEB / "templates" / "app" / "editor.html").read_text(encoding="utf-8")
    assert re.search(r'role="tab"[^>]*>Transcript</button>', editor), "fix any word"
    assert settings.rerender_free_per_clip >= 1


def test_the_comparison_is_the_content_pages_own(html):
    from saas.web import content, redesign

    facts = content._facts(content.ours(static=True), "Zebracut")
    rival = content.rival_context(redesign.E_RIVAL, facts)
    rows = [r for r in rival["rows"] if r["key"] in redesign.E_ROWS]
    assert [r["key"] for r in rows] == list(redesign.E_ROWS), "every row the comparison page has"
    section = _section(html, "compare")
    for row in rows:
        assert f'<th scope="row">{row["label"]}</th><td class="e-us" data-label="Zebracut">{row["ours"]}</td>' \
               f'<td data-label="{rival["name"]}">{row["theirs"]}' in section, row["key"]
    # every tool at its lowest price per minute (yearly billing included), as its own comparison page charts it, and
    # the cheapest tools without a page (content.PRICE_ONLY); ours at the pack's; every bar links its source
    bars = re.findall(r'<li class="e-bar[^"]*">.*?</li>', section, re.S)
    assert "Zebracut, 5,000-minute pack" in bars[0] and f">{facts['per_minute']}</span>" in bars[0]
    expected = [(min(r["chart"], key=lambda c: c[1]), f"/alternatives/{slug}/", r["name"])
                for slug, r in content.RIVALS.items() if r["chart"]]
    expected += [((label, value, tag), "", name) for name, label, value, tag in content.PRICE_ONLY]
    expected.sort(key=lambda x: x[0][1])
    assert len(bars) == len(expected) + 1 and len(content.PRICE_ONLY) >= 3
    for bar, ((label, value, tag), path, name) in zip(bars[1:], expected):
        # dollars on this (the root) copy, converted at the memo's rate, so not marked as the memo's own figure
        assert f'<span class="e-bar__value">{content.money(value / content.INR_PER_USD, "USD")} <a' in bar
        assert "ct-their" not in bar
        assert f"{name} {label}" in bar and f'href="{content.SOURCES[tag][1]}"' in bar
        assert (f'href="{path}"' in bar) if path else "/alternatives/" not in bar
    # no tool's lowest is left out for a dearer plan: each chart's lowest is the lowest price its table shows
    for slug, r in content.RIVALS.items():
        if r["chart"]:
            shown = [float(re.sub(r"[^\d.]", "", p[4].split(":")[1])) for p in r["prices"] if p[4]]
            assert min(v for _l, v, _t in r["chart"]) == min(shown), slug
    # every figure of theirs is the memo's, from the vendor's own page
    memo = MEMO.read_text(encoding="utf-8")
    numbers = set(re.findall(NUMBER, memo))
    found = THEIRS.findall(section)
    assert found
    for tag, words in found:
        assert tag in content.SOURCES and f"[{tag}]" in memo, tag
        for n in re.findall(NUMBER, htmllib.unescape(re.sub(r"[$₹]", "", words))):
            assert n in numbers, (tag, n)
        if MONEY.search(htmllib.unescape(words)):
            assert content.SOURCES[tag][2] == "own", (tag, words)
    assert f"as of {content.MEMO_DATE}" in _text(section)
    assert 'href="/alternatives/opus-clip/"' in section, "the full comparison and its sources"
    # India's copy: the memo's own rupee figures, marked as theirs
    inr = _section(_render(**redesign.e_context("Zebracut", "INR")), "compare")
    for (label, value, tag), _path, _name in expected:
        assert f'<span class="ct-their" data-src="{tag}">₹{value:.2f}</span>' in inr


def _our_figures() -> set[str]:
    """Our prices in the root copy's dollars, and the tools' best prices converted to them (the bars)."""
    from saas.web import content, redesign, routes

    rows = content.price_rows()
    out = {r["price"] for r in rows["packs"] + rows["plans"]} | {r["per_minute"] for r in rows["packs"] + rows["plans"]}
    out |= {redesign.d_context(routes.STATIC_DIR, lambda u: u)["per_minute"], "$0"}
    out |= {b["value"] for b in redesign.e_context("Zebracut")["bars"]}
    return out


def test_our_prices_are_the_catalogs(html):
    from saas.config import settings
    from saas.web import content

    body = THEIRS.sub(" ", _body(html))
    for words in (w for s in _shorts() for w in (s["title"], s["description"])):  # Shorts' own words may name sums
        body = body.replace(htmllib.escape(words, quote=False), " ").replace(words, " ")
    ours = _our_figures()
    for symbol, amount in MONEY.findall(_text(body)):
        assert symbol == "$", f"{symbol}{amount}: a rupee figure outside a sourced competitor fact on the dollar copy"
        assert f"${amount}" in ours, f"${amount} is not a price in the catalog"
    rows = content.price_rows()
    pricing = _text(_section(html, "pricing"))
    for p in rows["packs"]:
        assert f"{p['minutes']} min {p['price']} {p['per_minute']}/min" in pricing
    for p in rows["plans"]:
        assert f"{p['name']} {p['price']} {p['minutes']} min" in pricing
    assert f"from {rows['packs'][0]['price']}" in pricing and f"from {rows['plans'][0]['price']} a month" in pricing
    assert settings.finished_minute_multiplier == 3 and "or three times the length of the Shorts" in pricing
    assert f"Your first {rows['free']['shorts']} Shorts or {rows['free']['minutes']} minutes of video, once." in pricing
    cat = json.loads(SEED.read_text(encoding="utf-8"))
    assert all("Never expires" in k["description"] for k in cat["packs"] if k["published"]), "minutes that never expire"
    assert all(p["rollover_months"] == 1 for p in cat["plans"] if p.get("public")), "carry over a month"
    assert 'href="/pricing/" data-track="e-pricing-all"' in _section(html, "pricing")


def _answers(page: str) -> dict:
    items = re.findall(r'<summary class="e-faq__q" data-track="e-faq-(\w+)"><span>(.*?)</span>.*?</summary>\s*'
                       r'<div class="e-faq__a"><p>(.*?)</p></div>', _section(page, "faq"), re.S)
    return {key: (_text(q), _text(a)) for key, q, a in items}


def test_six_questions_say_only_what_is_true(html):
    from saas.config import settings
    from saas.jobs.service import charge_for
    from saas.web import content, policy, routes

    qa = _answers(html)
    assert list(qa) == ["sources", "shorts", "time", "failed", "rights", "google"]
    a = {k: v for k, (_q, v) in qa.items()}
    for q, ans in qa.values():
        assert len(q.split()) <= 8 and q.endswith("?")
        assert 1 <= len(re.findall(r"[.!?](?:\s|$)", ans)) <= 2, ans
    docs = ROOT / "docs" / "saas"
    terms = (WEB / "templates" / "legal" / "terms.html").read_text(encoding="utf-8")
    assert "Only send videos you own or have the rights to edit and publish." in terms
    assert "the rights to edit and publish" in a["rights"]
    names = routes.landing_context(pricing=None, static=True)["sources"]
    assert a["sources"].startswith(f"Links from {names[0]} and {len(names) - 1} other sites such as {names[1]} and")
    caps = routes.upload_limits()
    assert a["sources"].endswith(f"up to {caps['free']}." if caps["same"] else
                                 f"up to {caps['free']} free, {caps['paid']} on paid plans.")
    cat = json.loads(SEED.read_text(encoding="utf-8"))
    assert not any("max_clips" in p["features"] for p in cat["plans"])
    assert a["shorts"].startswith("As many as you want, up to what the video holds.")
    assert settings.finished_minute_multiplier == 3 and "three times the Shorts’ minutes if that is more" in a["shorts"]
    assert charge_for(20 * 60, 6 * 60) == (20, "source") and charge_for(5 * 60, 10 * 60) == (30, "finished")
    costs = (docs / "costs-and-pricing.md").read_text(encoding="utf-8")
    row = re.search(r"\*\*whole job, ~3 clips\*\* \| \*\*([\d,]+) s \(n=\d+\)\*\* \| \*\*([\d,]+) s", costs)
    english, hindi = (int(x.replace(",", "")) / 60 for x in row.groups())
    low, high = (int(x) for x in re.search(r"About (\d+) to (\d+) minutes", a["time"]).groups())
    assert low - 2 <= min(english, hindi) and max(english, hindi) <= high
    assert "close the tab" in a["time"] and "Claim:" in (ROOT / "saas" / "jobs" / "worker.py").read_text(encoding="utf-8")
    pricing = (WEB / "templates" / "pricing.html").read_text(encoding="utf-8")
    assert "{{ policy.FAILED_JOB }}</strong> Minutes are set aside while a job runs and taken only if it makes Shorts." \
        in pricing
    assert a["failed"] == f"{policy.FAILED_JOB} Its minutes are set aside while it runs and taken only if it makes Shorts."
    # what the words describe: a job that ends without Shorts gets its whole hold back; one that makes them settles
    worker = (ROOT / "saas" / "jobs" / "worker.py").read_text(encoding="utf-8")
    assert 'ledger.release(db, job_id, note="Job canceled" if status == "canceled" else "Job failed")' in worker
    assert "ledger.settle(db, job_id, charge, shorts=len(rows))" in worker
    assert content.OUR_ROWS["refunds"][1] == f"{policy.NO_REFUNDS} {policy.FAILED_JOB}"
    # what is kept from a Google account is what the privacy policy says; YouTube only while its flag is not off
    privacy = (WEB / "templates" / "legal" / "privacy.html").read_text(encoding="utf-8")
    assert "name, email and Google account ID" in privacy and "Waitlist:" not in privacy
    assert a["google"].startswith("It keeps your email address, your name and Google account ID, to sign you in.")
    assert "YouTube" not in a["google"], "posting is off in the test settings"


def test_the_google_answer_names_youtube_posting_once_its_flag_is_on(monkeypatch):
    from saas.publish.config import publish_settings

    monkeypatch.setattr(publish_settings, "youtube", "beta")
    a = {k: v for k, (_q, v) in _answers(_render()).items()}
    assert a["google"].endswith("If you connect a YouTube channel, it uploads only the Shorts you choose and reads "
                                "only the channel’s name and picture.")


BANNED = ("used with permission", "with permission", "footage:", "credit:", "we never see your password",
          "your data is safe", "safe with us", "we never", "rest assured", "don't worry", "no hidden", "100%",
          "guarantee", "trusted by", "testimonial", "loved by", "customers", "creators use", "users", "rating",
          "reviews", "★", "4.9", "10,000+", "unleash", "supercharge", "revolutioni", "effortless", "seamless",
          "elevate", "in seconds", "game-chang", "cutting-edge", "next-level", "best-in-class", "world-class")


def test_no_fake_proof_and_no_banned_copy(html):
    text = _text(_body(html)).lower()
    for words in (w for s in _shorts() for w in (s["title"], s["description"])):
        text = text.replace(words.lower(), " ")
    for phrase in BANNED:
        hit = re.search(rf"(?<![a-z]){re.escape(phrase)}(?![a-z])", text) if phrase[0].isalpha() else phrase in text
        assert not hit, phrase
    assert "!" not in text
    assert "logo-cloud" not in html and "<blockquote" not in html, "no logos of others, no quotes"


# ---- media, motion, CSP and the look ---------------------------------------------------------------------------------

def test_the_hero_short_plays_only_when_it_may(html):
    short = _shorts()[0]
    video = re.findall(r"<video\b[^>]*>", html)
    assert len(video) == 2, "two videos on the page: the hero's, and the trailer's (empty until asked)"
    tag = video[0]
    assert f'src="/static/media/d/{short["file"]}?v=' in tag and f'poster="/static/media/d/{short["poster"]}?v=' in tag
    for attr in ("muted", "loop", "playsinline", 'preload="none"', "data-e-video"):
        assert attr in tag, attr
    assert "autoplay" not in html, "the script decides, after the page has loaded"
    assert re.search(r'aria-label="[^"]{20,}"', tag)
    button = re.search(r'<button class="e-reel__play"[^>]*>', html).group(0)
    assert 'data-track="e-hero-play"' in button and 'aria-label="Play the Short"' in button
    for img in re.findall(r'<img class="e-reel__side[^>]*>', html):
        assert 'alt=""' in img and 'loading="lazy"' in img
    js = JS_E.read_text(encoding="utf-8")
    assert 'matchMedia("(prefers-reduced-motion: reduce)")' in js and "saveData" in js
    assert "IntersectionObserver" in js and 'addEventListener("load", watch' in js
    assert "video.pause()" in js and '"Pause the Short"' in js


def test_the_hero_short_has_its_sound_on_request(html):
    """Browsers refuse to start a video with sound, so the Short starts muted and a button turns the sound on and off;
    asking for sound plays the Short."""
    reel = re.search(r'<figure class="e-reel">.*?</figure>', html, re.S).group(0)
    button = re.search(r'<button class="e-reel__sound"[^>]*>', reel).group(0)
    assert 'data-track="e-hero-sound"' in button and 'aria-pressed="false"' in button and 'type="button"' in button
    assert "<span>Sound</span>" in reel and 'data-e-play' in reel, "beside the pause control"
    js = JS_E.read_text(encoding="utf-8")
    assert "video.muted = !video.muted" in js and 'sound.setAttribute("aria-pressed", String(!video.muted))' in js
    css = CSS_E.read_text(encoding="utf-8")
    assert '.e-reel__sound[aria-pressed="true"] .e-reel__mute' in css


TRAILER = {"trailer-desk.mp4": (1280, 720), "trailer-phone.mp4": (720, 1280)}


def test_the_trailer_is_landing_ds_film_in_an_accessible_modal(html):
    """D's scroll film as a plain video, behind "Watch the trailer": a modal <dialog> (the browser keeps focus inside
    it and Esc closes it) with a close button; nothing downloads until it opens; closing pauses it."""
    hero = _section(html, "hero")
    opener = re.search(r'<button class="e-trailer"[^>]*>', hero).group(0)
    for attr in ('data-modal-open="#e-film"', 'data-track="e-hero-trailer"', 'aria-controls="e-film"',
                 'aria-haspopup="dialog"', " hidden"):
        assert attr in opener, attr  # hidden until site.js can open it
    assert "Watch the trailer" in _text(hero)
    dialog = re.search(r'<dialog class="e-film" id="e-film"[^>]*>(.*?)</dialog>', html, re.S)
    assert dialog and 'aria-label="Trailer"' in dialog.group(0) and "data-modal-backdrop" in dialog.group(0)
    assert re.search(r'<button class="e-film__close" type="button" data-modal-close data-track="e-trailer-close">Close'
                     r"</button>", dialog.group(1))
    video = re.search(r"<video\b[^>]*>", dialog.group(1)).group(0)
    assert not re.search(r"\s(?:src|poster)=", video), "nothing loads until it opens"
    assert 'preload="none"' in video and "controls" in video and "autoplay" not in video
    for attr, name in (("src", "desk.mp4"), ("poster", "desk.jpg"), ("src-portrait", "phone.mp4"),
                       ("poster-portrait", "phone.jpg")):
        assert re.search(rf'data-{attr}="/static/media/e/trailer-{re.escape(name)}\?v=[0-9a-f]{{10}}"', video), attr
    # the site's one modal pattern (site.js), the same one the app's dialogs use
    js = SITE_JS.read_text(encoding="utf-8")
    assert "dialog.showModal();" in js and 'dialog.addEventListener("close", () => dialog.querySelectorAll("video, ' \
        'audio").forEach((m) => m.pause()))' in js
    assert "v.src = tall ? v.dataset.srcPortrait : v.dataset.src;" in js, "the file is set only when it opens"
    assert 'd.hasAttribute("data-modal-backdrop")' in js
    assert "held = true;" in JS_E.read_text(encoding="utf-8"), "the Short waits while the trailer plays"


def test_the_trailer_card_opens_the_same_modal_with_the_files_own_length(html):
    """The owner, 2026-12-03: the trailer must be unmissable. A full-width card right after the hero:
    its poster, a big play mark and "Watch the N-second trailer", N read from the MP4 itself; it opens the shared
    modal (#e-film), and like every script-only opener it starts hidden. The hero's small link stays."""
    from saas.web import redesign

    seconds = redesign.mp4_seconds(MEDIA_E / "trailer-desk.mp4")
    assert seconds and 20 <= seconds <= 40
    if shutil.which("ffprobe"):
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                str(MEDIA_E / "trailer-desk.mp4")], capture_output=True, text=True, check=True)
        assert seconds == round(float(probe.stdout))
    assert redesign.mp4_seconds(MEDIA_E / "missing.mp4") is None
    section = _section(html, "trailer")
    card = re.search(r'<button class="e-tcard"[^>]*>(.*?)</button>', section, re.S)
    for attr in ('data-modal-open="#e-film"', 'data-track="e-trailer-card"', 'aria-controls="e-film"',
                 'aria-haspopup="dialog"', " hidden"):
        assert attr in card.group(0), attr
    assert re.search(r'<img class="e-tcard__img" src="/static/media/e/trailer-desk\.jpg\?v=[0-9a-f]{10}" alt=""',
                     card.group(1))
    assert _text(card.group(1)) == f"Watch the {seconds}-second trailer"
    main = html[html.index("<main"):]
    assert main.index('data-track-section="hero"') < main.index('data-track-section="trailer"') < \
        main.index('data-track-section="proof"')
    assert 'data-track="e-hero-trailer"' in _section(html, "hero")
    assert ".e-tcard[hidden]" in CSS_E.read_text(encoding="utf-8"), "hidden until the script can open the modal"


def test_wide_screens_set_each_section_head_in_two_columns(html):
    """From 1024 px a section's heading and its line sit side by side over a full-width proof; the outcomes are two
    by two; phones stack."""
    css = CSS_E.read_text(encoding="utf-8")
    wide = css[css.index("@media (min-width: 1024px)"):]
    assert re.search(r"\.e-headrow \{\s*display: grid;\s*grid-template-columns: minmax\(0, 1fr\) minmax\(0, 1fr\);", wide)
    assert re.search(r"\.e-grid--2 \{\s*grid-template-columns: repeat\(2, minmax\(0, 1fr\)\);", css)
    for track in ("proof", "outcomes", "compare", "pricing"):
        assert 'class="e-headrow"' in _section(html, track)[:600], track


def test_the_trailer_files():
    """Encoded by scripts/landing_film/trailer.py from the film's frames: H.264 MP4s of 20-40 s, small, with a poster."""
    if shutil.which("ffprobe") is None:
        pytest.skip("ffprobe is not installed")
    for name, (w, h) in TRAILER.items():
        path = MEDIA_E / name
        assert path.stat().st_size < 3_000_000, name
        probe = json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,codec_type,width,height:format=duration",
             "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout)
        video = next(s for s in probe["streams"] if s["codec_type"] == "video")
        assert (video["codec_name"], video["width"], video["height"]) == ("h264", w, h), name
        assert 20 <= float(probe["format"]["duration"]) <= 40, name
        assert path.read_bytes()[:4096].find(b"moov") != -1, f"{name}: faststart (moov first)"
        assert (MEDIA_E / name.replace(".mp4", ".jpg")).stat().st_size < 80_000


def test_the_trailers_plan_follows_ds_beats():
    spec = importlib.util.spec_from_file_location("trailer", ROOT / "scripts" / "landing_film" / "trailer.py")
    trailer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(trailer)
    film = json.loads((MEDIA_D / "film.json").read_text(encoding="utf-8")) if (MEDIA_D / "film.json").is_file() else \
        {"beats": {"intro": [1, 40], "s1": [40, 58], "s2": [118, 138], "s3": [234, 256]}}
    plan = trailer.plan(film["beats"])
    lines = [s[4] for s in plan if s[4]]
    assert lines == ["Long video in.", "We find the moments worth posting.", "Cut on the sentence.",
                     "Every word, captioned.", "Ready to post."]
    film_segments = [s for s in plan if s[0] == "film"]
    assert film_segments[0][1] == film["beats"]["intro"][0] and film_segments[-1][2] == film["beats"]["s3"][1]
    for (_k, _a, b, _n, _t), (_k2, a2, _b2, _n2, _t2) in zip(film_segments, film_segments[1:]):
        assert b == a2, "the film plays through, never jumping"
    assert 20 <= sum(s[3] for s in plan) / trailer.FPS <= 40


def test_the_app_screenshots(site, html):
    names = {p.name for p in MEDIA_E.iterdir()} - {*TRAILER, *(n.replace(".mp4", ".jpg") for n in TRAILER)}
    assert names == {"app-editor.webp", "app-editor-phone.webp", "app-results.webp", "app-results-phone.webp"}
    assert sum((MEDIA_E / n).stat().st_size for n in names) < 400_000
    shots = _section(html, "proof")
    shots = shots[shots.index('<div class="e-shots">'):]
    for name in names:
        assert re.search(rf"/static/media/e/{re.escape(name)}\?v=[0-9a-f]{{10}}", shots), name
    for img in re.findall(r"<img\b[^>]*>", shots):
        assert re.search(r'alt="[^"]{40,}"', img) and 'loading="lazy"' in img and "width=" in img
    for url in re.findall(r'"(/static/[^"?]+)(?:\?v=[0-9a-f]{10})?"', html):
        assert (site / url.lstrip("/")).is_file(), url


def test_csp_clean(html):
    scripts = re.findall(r"<script\b([^>]*)>", html)
    assert scripts and all('src="' in s for s in scripts), "no inline scripts"
    srcs = re.findall(r'<script[^>]*\bsrc="([^"]+)"', html)
    assert all(s.startswith("/static/") for s in srcs), srcs
    assert "/static/js/e.js?v=" in html and "/static/js/waitlist.js" not in html
    body = _body(html)
    assert 'style="' not in body and not re.search(r"\son[a-z]+=", body)
    js = JS_E.read_text(encoding="utf-8")
    assert not re.search(r"https?://", js) and "eval(" not in js and "import" not in js


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_script_parses():
    run = subprocess.run(["node", "--input-type=module", "--check"], input=JS_E.read_text(encoding="utf-8"),
                         capture_output=True, text=True, encoding="utf-8")
    assert run.returncode == 0, run.stderr[-400:]


def test_display_face_and_no_yellow(html):
    head = html[:html.index("</head>")]
    # theme-marketing: the merged look preloads the foundation's display face beside Inter (tokens.css Archivo)
    assert re.findall(r'<link rel="preload" href="([^"]+)" as="font"', head) == \
        ["/static/fonts/inter-latin-wght-normal.woff2", "/static/fonts/archivo-latin-wdth-normal.woff2"]
    css = CSS_E.read_text(encoding="utf-8")
    assert 'url("/static/fonts/inter-latin-wght-normal.woff2")' in css
    # theme-marketing: display type is the foundation's condensed Archivo via --font-sans; body stays Inter; the
    # sheet wires its red to --accent and its pill radius to --radius-pill rather than hard-coding D's old values.
    stripped = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for banned in ("Plex", "Syne", "Space Grotesk", "--e-red: #", "--e-radius: 8px"):
        assert banned not in stripped, banned
    colours = re.findall(r"#([0-9a-fA-F]{6})\b", css) + [
        "%02x%02x%02x" % tuple(int(x) for x in m) for m in re.findall(r"rgba?\((\d+),\s*(\d+),\s*(\d+)", css)]
    for c in colours:
        h, light, sat = colorsys.rgb_to_hls(*(int(c[i:i + 2], 16) / 255 for i in (0, 2, 4)))
        assert not (40 / 360 <= h <= 70 / 360 and sat > 0.45 and light > 0.3), f"yellow #{c}"
    assert "--e-red: var(--accent)" in css and "--e-radius: var(--radius-pill)" in css
    assert "--e-display: var(--font-sans)" in css, "display lines must come from the foundation's Archivo token"
    assert re.search(r"\.e-btn \{[^}]*border-radius: var\(--e-radius\)", css)
    assert "@media (max-width: 640px)" in css
    assert "prefers-reduced-motion" not in css and "transition:" not in css and "animation" not in css, \
        "E's motion is the shared system's (site.css), reduced motion handled there"
    assert "@media (prefers-reduced-motion: reduce)" in SITE_CSS.read_text(encoding="utf-8")


SITE_CSS = WEB / "static" / "css" / "site.css"
SITE_JS = WEB / "static" / "js" / "site.js"


def test_every_marketing_page_shares_the_footer_and_the_motion(home):
    """One footer and one motion sheet on the home page, the content pages, /pricing, the legal pages and the thanks
    page; the operator's name links wherever a page names them."""
    pages = [p for p in home.rglob("index.html")]
    assert len(pages) >= 18
    for page in pages:
        text = page.read_text(encoding="utf-8")
        rel = page.relative_to(home).as_posix()
        assert text.count('<footer class="sf">') == 1, rel
        assert re.search(r'<link rel="stylesheet" href="/static/css/site\.css\?v=[0-9a-f]{10}">', text), rel
        assert re.search(r"\.css\?v=\w+\">\n<link rel=\"stylesheet\" href=\"/static/css/site\.css", text), \
            f"{rel}: site.css comes after the page's own sheet"


def test_prices_exclude_gst_and_nothing_promises_a_refund(home):
    """The owner, 2026-12-01: GST is not in the prices (said once on every page that shows them, and in the terms),
    and money is never refunded (no page promises a refund for a failed job or a billing mistake)."""
    from saas.web import content

    for prefix, en, hi in (("", "Prices exclude tax.", "कीमतों में टैक्स शामिल नहीं है।"),
                           ("inr/", "Prices exclude GST.", "कीमतों में GST शामिल नहीं है।")):
        notes = {"index.html": en, "pricing/index.html": en, "hi/index.html": hi}
        notes.update({f"{p.strip('/')}/index.html": en for p in content.PAGES if p != "/hi/"})
        for rel, note in notes.items():
            text = _text(_body((home / prefix / rel).read_text(encoding="utf-8")))
            assert text.count(note) == 1, prefix + rel
    billing = (WEB / "templates" / "app" / "billing.html").read_text(encoding="utf-8")
    assert billing.count("{{ policy.GST }}") == 1
    for page in home.rglob("*.html"):
        text = _text(_body(page.read_text(encoding="utf-8"))).lower()
        for promise in ("refund the difference", "refunded in full", "refunds go back", "include any taxes",
                        "failed jobs are free"):
            assert promise not in text, (page.relative_to(home).as_posix(), promise)
    terms = _text((home / "terms" / "index.html").read_text(encoding="utf-8"))
    assert "Prices don’t include GST or other taxes, which are added where they apply." in terms
    refunds = _text((home / "refunds" / "index.html").read_text(encoding="utf-8"))
    from saas.web import policy

    assert f"{policy.NO_REFUNDS} That holds for every reason" in refunds
    assert policy.TAX in terms


def test_motion_is_light_and_calm():
    """Same-origin navigations cross-fade (View Transitions), in-page links scroll smoothly (base.css), sections rise
    in once, the buttons press; all of it off under reduced motion, and none of it a library."""
    css = SITE_CSS.read_text(encoding="utf-8")
    assert "@view-transition {\n  navigation: auto;\n}" in css
    assert re.search(r"::view-transition-old\(root\),\s*::view-transition-new\(root\) \{\s*animation-duration: 180ms;", css)
    calm = css[css.index("@media (prefers-reduced-motion: reduce)"):]
    assert "animation: none !important" in calm and "[data-head-cta]" in calm
    base = (WEB / "static" / "css" / "base.css").read_text(encoding="utf-8")
    assert re.search(r"@media \(prefers-reduced-motion: no-preference\) \{\s*html \{\s*scroll-behavior: smooth;", base)
    js = SITE_JS.read_text(encoding="utf-8")
    assert 'matchMedia("(prefers-reduced-motion: reduce)").matches) return;' in js, "no rise under reduced motion"
    assert '.reveal-on [data-reveal]:not(.is-in)' in css
    # the header's way in: hidden without the script (the hero's is the way in), shown once the hero's has gone
    assert re.search(r"\[data-head-cta\] \{\s*opacity: 0;\s*visibility: hidden;", css)
    assert re.search(r"\[data-head-cta\]\.is-on \{\s*opacity: 1;\s*visibility: visible;", css)
    assert "show(!entries[entries.length - 1].isIntersecting)" in js
    e_css = CSS_E.read_text(encoding="utf-8")
    assert re.search(r"\.e-sec \{\s*padding-block: var\(--e-sec\);\s*\}", e_css), "whitespace, not rules, between sections"
    # one motion system: its tokens, set to zero under reduced motion in one place; the pages' sheets keep none of it
    for token in ("--motion-fast", "--motion-base", "--motion-slow", "--ease-out"):
        assert f"{token}:" in css, token
    assert re.search(r"@media \(prefers-reduced-motion: reduce\) \{\s*:root \{\s*--motion-fast: 0ms;", css)
    assert css.count("@media (prefers-reduced-motion") == 1
    assert "dialog[open] {\n  animation: modal-in" in css and ":is(.e-card, .e-plan):hover" in css
    assert ".e-card:hover" in e_css and "transform" not in e_css[e_css.index(".e-card:hover"):][:80]
    for sheet in ("content-d.css", "pricing-d.css", "legal-d.css"):
        text = (WEB / "static" / "css" / sheet).read_text(encoding="utf-8")
        assert not re.search(r"\.(?:ct-cta|ct-pill|pd-cta|ld-cta),?\s*\{\s*transition", text), sheet


def test_the_footer_names_who_runs_it(monkeypatch):
    from saas.config import settings

    """The shared footer (partials/site_footer.html): columns of links, then who runs it (the name linking to the page
    config gives, tracked), the address and the copyright, a line each."""
    monkeypatch.setattr(settings, "operator_name", "Asha Rao")
    monkeypatch.setattr(settings, "operator_country", "India")
    monkeypatch.setattr(settings, "operator_url", "https://www.linkedin.com/in/asha-rao")
    page = _render(support_email="hi@zebracut.test", site_url="https://site.example")
    foot = page[page.index('<footer class="sf">'):]
    assert "Zebracut is built and run by Asha Rao, alone, in India." in _text(foot).replace(" ,", ",")
    assert '<a href="https://www.linkedin.com/in/asha-rao" rel="noopener" target="_blank" ' \
           'data-track="footer-operator">Asha Rao</a>' in foot
    lines = re.findall(r'<p class="sf__(who|mail|copy)">(.*?)</p>', foot, re.S)
    assert [k for k, _v in lines] == ["who", "mail", "copy"], "each on its own line"
    assert 'href="mailto:hi@zebracut.test"' in lines[1][1] and re.fullmatch(r"© \d{4} Zebracut", _text(lines[2][1]))
    for path in ("pricing", "privacy", "terms", "refunds", "cookies"):
        assert f'href="https://site.example/{path}/" data-track="footer-{path}"' in foot, path
    assert "data-consent-open" in foot and 'class="site-links"' in foot
    assert [t for t in re.findall(r'<p class="sf__title">([^<]+)</p>', foot)] == ["Company", "Product"]
    monkeypatch.setattr(settings, "operator_url", "")
    assert '<a href="https://www.linkedin' not in _render(), "no page given, plain text"
    monkeypatch.setattr(settings, "operator_name", "")
    assert "Zebracut is built and run from India." in _text(_render())


def test_the_join_band_is_open_signup():
    join = _section(_render(), "join")
    assert "<form" not in join and "data-waitlist-form" not in join
    assert "Join the waitlist" not in _text(join)
    assert "Start with your Google account" in _text(join)
