"""What search engines and AI assistants read about the marketing site (saas/web/seo.py, via the static export).

What must hold, for the classic home page and for direction D or E as the home page:
- robots.txt: every crawler, the AI assistants by name, may read the marketing pages and llms.txt; each named group
  repeats the app's Disallow lines (a named group replaces "*" for that crawler);
- sitemap.xml lists exactly the indexable pages the export wrote, at their canonical URLs;
- every indexable page carries one JSON-LD graph (Organization, WebSite, WebPage, and a BreadcrumbList below the home
  page); noindex pages and the previews carry none; no value can close the <script> element;
- FAQPage is the page's own questions, word for word; an Offer states only a price the page shows (D's price per
  source minute, from the catalog), so the classic site, which shows none, offers only the free tier;
- llms.txt follows llmstxt.org (H1, blockquote, then H2 link lists) and links every sitemap URL and llms-full.txt;
  llms-full.txt is every indexable page as text, without the page's controls;
- the default public URL is the site's own origin (edge/wrangler.toml), never someone else's.
"""
from __future__ import annotations

import html as htmllib
import importlib.util
import json
import re
import tomllib
import urllib.robotparser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MEDIA = ROOT / "saas" / "web" / "static" / "media" / "d"
PUBLIC = "https://z.pages.dev"


def _exporter():
    spec = importlib.util.spec_from_file_location("saas_export_static", ROOT / "scripts" / "saas_export_static.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _export(out: Path, **kw):
    _exporter().export(out, brand="Zebracut", public_url=PUBLIC, support_email="hi@zebracut.test", **kw)
    return out


@pytest.fixture(scope="module")
def classic(tmp_path_factory):
    return _export(tmp_path_factory.mktemp("seo-classic") / "public")


@pytest.fixture(scope="module")
def home_d(tmp_path_factory):
    if not (MEDIA / "film.json").is_file() or not (MEDIA / "shorts.json").is_file():
        pytest.skip("D's media is not committed")
    return _export(tmp_path_factory.mktemp("seo-d") / "public", landing="d")


@pytest.fixture(scope="module")
def home_e(tmp_path_factory):
    if not (MEDIA / "shorts.json").is_file():
        pytest.skip("D's Shorts are not committed")
    return _export(tmp_path_factory.mktemp("seo-e") / "public", landing="e")


@pytest.fixture(params=["classic", "home_d", "home_e"])
def site(request):
    return request.getfixturevalue(request.param)


def _pages(out: Path) -> dict[str, str]:
    return {p.relative_to(out).as_posix(): p.read_text(encoding="utf-8") for p in out.rglob("*.html")
            if "static" not in p.relative_to(out).parts}


def _noindex(page: str) -> bool:
    return bool(re.search(r'<meta name="robots" content="[^"]*noindex', page))


def _canonical(page: str) -> str:
    return re.search(r'<link rel="canonical" href="([^"]+)">', page).group(1)


def _graphs(page: str) -> list[dict]:
    return [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, flags=re.S)]


def _nodes(page: str) -> dict[str, dict]:
    (graph,) = _graphs(page)
    assert graph["@context"] == "https://schema.org"
    return {n["@type"]: n for n in graph["@graph"]}


def _text(page: str) -> str:
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", page, flags=re.S)
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", body)).split())


def _plain(fragment: str) -> str:
    """Text as a crawler reads it: inline elements run into their neighbours ("₹3.06</span>." is "₹3.06."), blocks
    are apart."""
    fragment = re.sub(r"</?(?:span|a|code|strong|em|b|i)\b[^>]*>", "", fragment)
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


# ---- robots.txt and the sitemap -----------------------------------------------------------------------------------

def test_robots_lets_every_ai_crawler_read_the_site_and_keeps_the_app_closed(site):
    from saas.web import routes, seo

    text = (site / "robots.txt").read_text(encoding="utf-8")
    assert text == routes.robots_txt(PUBLIC), "the app's own robots.txt says the same"
    groups = [g.splitlines() for g in text.strip().split("\n\n")]
    assert groups[-1] == [f"Sitemap: {PUBLIC}/sitemap.xml"]
    named = [line.split(": ", 1)[1] for line in groups[1] if line.startswith("User-agent:")]
    assert named == list(seo.AI_CRAWLERS)
    for bot in ("GPTBot", "OAI-SearchBot", "ClaudeBot", "PerplexityBot", "Google-Extended", "CCBot"):
        assert bot in named, bot
    for group in groups[:2]:
        assert [line for line in group if line.startswith("Disallow:")] == [f"Disallow: {p}" for p in seo.APP_PATHS]
    parser = urllib.robotparser.RobotFileParser()
    parser.parse(text.splitlines())
    for agent in ("*", "Googlebot", "Bingbot", *seo.AI_CRAWLERS):
        for path in ("/", "/pricing/", "/privacy/", "/llms.txt", "/llms-full.txt", "/sitemap.xml"):
            assert parser.can_fetch(agent, f"{PUBLIC}{path}"), (agent, path)
        for path in ("/app", "/app/jobs", "/api/v1/jobs", "/admin", "/auth/google/start"):
            assert not parser.can_fetch(agent, f"{PUBLIC}{path}"), (agent, path)


def test_the_sitemap_is_every_indexable_page_and_nothing_else(site):
    pages = _pages(site)
    indexable = {_canonical(p) for p in pages.values() if not _noindex(p)}
    locs = re.findall(r"<loc>([^<]+)</loc>", (site / "sitemap.xml").read_text(encoding="utf-8"))
    assert len(locs) == len(set(locs))
    assert set(locs) == indexable
    assert f"{PUBLIC}/" in locs and f"{PUBLIC}/pricing/" in locs
    assert f"{PUBLIC}/waitlist/thanks/" not in locs and not any("404" in loc for loc in locs)


def test_the_text_files_never_run_a_function(site):
    routes = json.loads((site / "_routes.json").read_text(encoding="utf-8"))
    assert "/llms.txt" in routes["exclude"] and "/llms-full.txt" in routes["exclude"]
    manifest = json.loads((site / ".static-export.json").read_text(encoding="utf-8"))
    assert "llms.txt" in manifest and "llms-full.txt" in manifest, "a re-export removes them like its other files"


# ---- JSON-LD ------------------------------------------------------------------------------------------------------

def test_every_indexable_page_carries_one_graph_and_noindex_pages_none(site):
    for name, page in _pages(site).items():
        if _noindex(page):
            assert not _graphs(page), name
            continue
        head = page[:page.index("</head>")]
        assert head.count('type="application/ld+json"') == 1, name
        nodes = _nodes(page)
        url = _canonical(page)
        assert nodes["Organization"]["name"] == "Zebracut" and nodes["Organization"]["url"] == f"{PUBLIC}/"
        assert nodes["Organization"]["email"] == "hi@zebracut.test"
        assert nodes["Organization"]["logo"]["url"] == f"{PUBLIC}/static/icons/icon-512.png"
        assert (site / "static" / "icons" / "icon-512.png").is_file(), "the logo it names ships"
        assert nodes["WebSite"]["name"] == "Zebracut"
        assert nodes["WebPage"]["url"] == url and nodes["WebPage"]["isPartOf"] == {"@id": f"{PUBLIC}/#website"}
        title = re.search(r"<title>(.*?)</title>", page).group(1)
        assert nodes["WebPage"]["name"] == htmllib.unescape(title)
        description = re.search(r'<meta name="description" content="([^"]*)">', page).group(1)
        assert nodes["WebPage"]["description"] == htmllib.unescape(description)
        if url == f"{PUBLIC}/":
            assert "BreadcrumbList" not in nodes and "SoftwareApplication" in nodes
        else:
            crumbs = nodes["BreadcrumbList"]["itemListElement"]
            assert [c["item"] for c in crumbs] == [f"{PUBLIC}/", url]


def test_the_home_description_is_the_site_description(site):
    home = (site / "index.html").read_text(encoding="utf-8")
    description = htmllib.unescape(re.search(r'<meta name="description" content="([^"]*)">', home).group(1))
    for name, page in _pages(site).items():
        if not _noindex(page):
            assert _nodes(page)["WebSite"]["description"] == description, name
    for term in ("YouTube Shorts", "Reels", "TikTok", "AI"):
        assert term in description, term
    assert len(description) <= 160, "a search result shows about 155 to 160 characters"


def test_no_value_can_close_the_data_block():
    from saas.web import seo

    tag = seo.script_tag({"name": "</script><script>alert(1)</script> & <!--"})
    assert tag.count("</script") == 1 and tag.endswith("</script>")
    assert "<!--" not in tag
    body = tag[len('<script type="application/ld+json">'):-len("</script>")]
    assert json.loads(body) == {"name": "</script><script>alert(1)</script> & <!--"}


def _faq_section(page: str) -> str:
    start = page.index('data-track-section="faq"')
    return page[start:page.index("</section>", start)]


def test_the_faq_schema_is_the_page_faq_word_for_word(site):
    """Every page with questions (the home page and the content pages, saas/web/content.py) carries them as its
    FAQPage, word for word; a page without questions carries none."""
    from saas.web import content

    with_faq = []
    for name, page in _pages(site).items():
        if _noindex(page):
            continue
        if 'data-track-section="faq"' not in page:
            assert "FAQPage" not in _nodes(page), f"{name} has no questions"
            continue
        visible = []
        for item in re.findall(r"<details\b.*?</details>", _faq_section(page), flags=re.S):
            summary = re.search(r"<summary\b[^>]*>(.*?)</summary>", item, flags=re.S).group(1)
            answer = item[item.index("</summary>") + len("</summary>"):]
            visible.append((_plain(summary), _plain(answer)))
        assert len(visible) >= 5, name
        faq = _nodes(page)["FAQPage"]
        assert faq["url"] == _canonical(page), name
        assert [(q["name"], q["acceptedAnswer"]["text"]) for q in faq["mainEntity"]] == visible, name
        with_faq.append(_canonical(page))
    assert f"{PUBLIC}/" in with_faq
    assert {f"{PUBLIC}{path}" for path in content.PAGES} <= set(with_faq), "every content page answers questions"


def test_d_offers_the_price_it_shows_from_the_catalog(home_d):
    from saas.web import redesign, routes

    page = (home_d / "index.html").read_text(encoding="utf-8")
    d = redesign.d_context(routes.STATIC_DIR, lambda u: u)
    assert d["per_minute"].startswith("₹")
    assert f"{d['per_minute']} a minute." in _text(page), "the price is on the page"
    offers = {o["name"]: o for o in _nodes(page)["SoftwareApplication"]["offers"]}
    per_minute = offers["Per minute of source video"]
    assert per_minute["price"] == d["per_minute"][1:] and per_minute["priceCurrency"] == "INR"
    spec = per_minute["priceSpecification"]
    assert spec["price"] == per_minute["price"] and spec["referenceQuantity"]["unitCode"] == "MIN"
    cat = json.loads(redesign.SEED_CATALOG.read_text(encoding="utf-8"))
    packs = {k["slug"]: k["credits"] for k in cat["packs"] if k.get("published")}
    cheapest = min(p["amount_minor"] / packs[p["item_slug"]] for p in cat["prices"]
                   if p["item_kind"] == "pack" and p["item_slug"] in packs)
    assert per_minute["price"] == f"{cheapest / 100:.2f}", "the cheapest published pack's price per minute"
    assert offers["Free"]["price"] == "0"
    assert f"{d['free']['shorts']} Shorts" in offers["Free"]["description"]
    assert f"{d['free']['shorts']} Shorts or {d['free']['minutes']} minutes of video are free" in _text(page)


def test_the_classic_site_offers_only_the_free_tier(classic, home_d):
    for out in (classic, home_d):
        for name in ("pricing/index.html",) + (("index.html",) if out == classic else ()):
            nodes = _nodes((out / name).read_text(encoding="utf-8"))
            assert [o["price"] for o in nodes["SoftwareApplication"]["offers"]] == ["0"], (out, name)
    for out in (classic, home_d):
        for name in ("privacy/index.html", "terms/index.html", "refunds/index.html", "cookies/index.html"):
            assert "SoftwareApplication" not in _nodes((out / name).read_text(encoding="utf-8")), name


# ---- llms.txt and llms-full.txt -----------------------------------------------------------------------------------

def test_llms_txt_follows_the_format_and_links_every_page(site):
    text = (site / "llms.txt").read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines[0] == "# Zebracut"
    home = (site / "index.html").read_text(encoding="utf-8")
    description = htmllib.unescape(re.search(r'<meta name="description" content="([^"]*)">', home).group(1))
    assert lines[2] == f"> {description}"
    assert [line for line in lines if line.startswith("#")] == ["# Zebracut", "## Pages", "## Optional"]
    links = re.findall(r"^- \[[^\]]+\]\((https?://[^)]+)\)", text, flags=re.M)
    locs = re.findall(r"<loc>([^<]+)</loc>", (site / "sitemap.xml").read_text(encoding="utf-8"))
    assert links == locs + [f"{PUBLIC}/llms-full.txt"]
    for q in _nodes(home)["FAQPage"]["mainEntity"]:
        assert f"- {q['name']} {q['acceptedAnswer']['text']}" in text
    assert "Zebracut turns long videos into YouTube Shorts" in text, "the summary partial's paragraph"
    assert "doomscroller" not in text.lower()


def test_llms_txt_states_only_the_prices_the_home_page_shows(classic, home_d):
    from saas.web import redesign, routes

    per_minute = redesign.d_context(routes.STATIC_DIR, lambda u: u)["per_minute"]
    d = (home_d / "llms.txt").read_text(encoding="utf-8")
    assert f"- {per_minute} a minute of source video" in d
    plain = (classic / "llms.txt").read_text(encoding="utf-8")
    assert not re.search(r"[$€£₹]\s?\d", plain), "the classic site shows no price"
    assert "- Free: your first 10 Shorts or 10 minutes of video" in plain


def test_llms_full_txt_is_every_indexable_page_without_its_controls(site):
    text = (site / "llms-full.txt").read_text(encoding="utf-8")
    for name, page in _pages(site).items():
        url = _canonical(page)
        if _noindex(page):
            assert f"URL: {url}\n" not in text, name
            continue
        title = htmllib.unescape(re.search(r"<title>(.*?)</title>", page).group(1))
        assert f"# {title}\n\nURL: {url}\n" in text, name
        h1 = _plain(re.search(r"<h1\b[^>]*>(.*?)</h1>", page, flags=re.S).group(1))
        assert f"## {h1}" in text, (name, h1)
    for chrome in ("Loading footage", "Copy title", "Next Short", "Sound off", "Leave this empty"):
        assert chrome not in text, chrome
    home = (site / "index.html").read_text(encoding="utf-8")
    for q in _nodes(home)["FAQPage"]["mainEntity"]:
        assert f"**{q['name']}**\n\n{q['acceptedAnswer']['text']}" in text
    assert "Minutes charged" in text and "An interview | 18:05 | 19" in text, "tables keep their rows"


# ---- the summary partial ------------------------------------------------------------------------------------------

def test_the_summary_names_the_product_and_states_a_price_only_with_its_data():
    from saas.templating import templates
    from saas.web import redesign, routes, seo

    tpl = templates.env.get_template("partials/seo/summary.html")
    plain = tpl.render(brand_name="Zebracut")
    assert 'class="seo-summary"' in plain and "<h2" in plain
    assert "<section" not in plain, "not one of D's tracked screens"
    text = seo.summary_text(plain)
    for term in ("Zebracut", "YouTube Shorts", "Instagram Reels", "TikToks", "Hindi"):
        assert term in text, term
    assert not re.search(r"[$€£₹]\s?\d", text)
    d = redesign.d_context(routes.STATIC_DIR, lambda u: u)
    priced = seo.summary_text(tpl.render(brand_name="Zebracut", d=d))
    assert f"{d['per_minute']} a minute of source video, and your first {d['free']['shorts']} Shorts are free." in priced


# ---- configuration and facts --------------------------------------------------------------------------------------

def test_the_default_public_url_is_the_sites_own_origin():
    config = tomllib.loads((ROOT / "edge" / "wrangler.toml").read_text(encoding="utf-8"))
    exporter = _exporter()
    assert exporter.DEFAULT_PUBLIC_URL == config["vars"]["PUBLIC_URL"].rstrip("/")
    assert exporter.DEFAULT_PUBLIC_URL != "https://doomscroller.pages.dev", "that origin is another person's site"


def test_the_pricing_page_promises_the_captions_the_clipper_makes():
    standalone = (ROOT / "app" / "clipper" / "standalone.py").read_text(encoding="utf-8")
    pricing = (ROOT / "saas" / "web" / "templates" / "pricing.html").read_text(encoding="utf-8")
    if 'timed = language != "hi"' in standalone:  # Hindi clips carry no word timings, so no word captions
        assert "captions, in English and Hindi" not in pricing
        assert "Word-by-word captions in English" in pricing
