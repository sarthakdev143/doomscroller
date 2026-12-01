"""The go-live switch: which page is the site's home, the classic landing.html or direction D
(scripts/saas_export_static.py --landing d / SAAS_LANDING=d).

What must hold:
- off by default: an unset switch exports exactly the classic home page and no D media; an unknown value is an error;
- on: / is direction D, indexable (no noindex), with its two kept screens, its film and Shorts published under
  /static/media/d/ (every file its manifest names, at the manifest's hash), the waitlist form the classic page uses
  (Turnstile, the hidden ref/ts/honeypot fields, waitlist.js) and the consent banner when analytics are set;
- everything else is the same site: /pricing, the legal pages, the waitlist thanks page, 404, the sitemap, robots,
  _routes.json (the media never runs a Function) and the head's canonical and share tags;
- it fits Cloudflare Pages: no file over 25 MiB, far under 20,000 files;
- switching back removes D's media, and the home page never ships footage without its words.
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MEDIA = ROOT / "saas" / "web" / "static" / "media" / "d"
PAGES_FILE_LIMIT = 25 * 1024 * 1024  # Cloudflare Pages: 25 MiB per file
PAGES_FILE_COUNT = 20_000  # files per deployment


def _exporter():
    spec = importlib.util.spec_from_file_location("saas_export_static", ROOT / "scripts" / "saas_export_static.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _export(out: Path, **kw):
    return _exporter().export(out, brand="Zebracut", public_url="https://z.pages.dev",
                              support_email="hi@zebracut.test", **kw)


def _needs_media():
    if not (MEDIA / "film.json").is_file() or not (MEDIA / "shorts.json").is_file():
        pytest.skip("D's media is not committed")


@pytest.fixture(scope="module")
def classic(tmp_path_factory):
    out = tmp_path_factory.mktemp("classic") / "public"
    _export(out, turnstile="1x00000000000000000000AA", ga4="G-TEST12345", clarity="abcdef1234")
    return out


@pytest.fixture(scope="module")
def home_d(tmp_path_factory):
    _needs_media()
    out = tmp_path_factory.mktemp("home-d") / "public"
    _export(out, turnstile="1x00000000000000000000AA", ga4="G-TEST12345", clarity="abcdef1234", landing="d")
    return out


def _head(page: str) -> str:
    return page[:page.index("</head>")]


# ---- the switch ---------------------------------------------------------------------------------------------------

def test_the_switch_is_off_unless_asked_and_strict_about_values():
    exporter = _exporter()
    assert exporter.landing_choice(None) == "classic" and exporter.landing_choice("") == "classic"
    assert exporter.landing_choice(" D ") == "d" and exporter.landing_choice("classic") == "classic"
    assert exporter.landing_choice("e") == "e", "direction E (tests/saas/test_web_redesign_e.py)"
    for bad in ("f", "landing", "true", "1"):
        with pytest.raises(ValueError, match="SAAS_LANDING"):
            exporter.landing_choice(bad)
    assert exporter.LANDINGS == {"classic": "landing.html", "d": "redesign/d.html", "e": "redesign/e.html"}


def test_an_unknown_value_fails_the_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("SAAS_LANDING", "bogus")
    monkeypatch.setenv("SAAS_SUPPORT_EMAIL", "hi@zebracut.test")
    assert _exporter().main(["--out", str(tmp_path / "out")]) == 2
    assert not (tmp_path / "out" / "index.html").exists()


def test_off_is_the_classic_site(classic):
    index = (classic / "index.html").read_text(encoding="utf-8")
    assert 'class="page-landing"' in index and "page-d" not in index
    assert not (classic / "static" / "media" / "d").exists(), "no D media without the switch"
    assert not (classic / "preview").exists()


def test_the_cli_reads_the_environment(tmp_path, monkeypatch):
    _needs_media()
    monkeypatch.setenv("SAAS_LANDING", "d")
    monkeypatch.setenv("SAAS_SUPPORT_EMAIL", "hi@zebracut.test")
    assert _exporter().main(["--out", str(tmp_path / "env")]) == 0
    assert '<body class="page-d d-first">' in (tmp_path / "env" / "index.html").read_text(encoding="utf-8")
    assert _exporter().main(["--out", str(tmp_path / "flag"), "--landing", "classic"]) == 0, "--landing wins"
    assert 'class="page-landing"' in (tmp_path / "flag" / "index.html").read_text(encoding="utf-8")


# ---- on: direction D is the home page ------------------------------------------------------------------------------

def test_d_is_the_indexable_home_page(home_d, classic):
    index = (home_d / "index.html").read_text(encoding="utf-8")
    assert '<body class="page-d d-first">' in index
    assert 'name="robots"' not in index, "the home page is indexable"
    assert re.findall(r'<meta name="theme-color" content="([^"]+)">', index) == ["#07070a"], "one, D's near-black"
    assert '<link rel="canonical" href="https://z.pages.dev/">' in index
    assert 'data-d-plus="pack"' in index and 'data-d-plus="faq"' in index, "with the two kept screens"
    for marker in ("{{", "{%", "{#", "Undefined"):
        assert marker not in index, marker
    # the same head as the classic home page, but for the title (and so the share title)
    shared = re.compile(r'<(?:link rel="(?:canonical|manifest|icon|apple-touch-icon)"|meta (?:property="og:(?:type|site_name|url|image[:\w]*)"|name="twitter:(?:card|image)"|name="description"))[^>]*>')
    assert shared.findall(_head(index)) == shared.findall(_head((classic / "index.html").read_text(encoding="utf-8")))
    assert not (home_d / "preview").exists(), "previews only with --previews"


def test_the_join_is_the_live_waitlist_form(home_d, classic):
    index = (home_d / "index.html").read_text(encoding="utf-8")
    form = re.search(r'<form class="waitlist" id="wl-end" action="/api/waitlist" method="post".*?</form>', index, re.S)
    assert form, "the shared waitlist form, posting to the edge Function"
    body = form.group(0)
    for field in ('name="email"', 'name="ref"', 'name="ts"', 'name="website"',
                  'class="cf-turnstile waitlist__turnstile" data-sitekey="1x00000000000000000000AA"'):
        assert field in body, field
    assert 'name="fp"' not in body, "the static site sends no fingerprint, as the classic page"
    join = index[index.index('data-track-section="join"'):]
    assert 'href="/privacy"' in join, "the consent line under the form"
    for script in ('src="https://challenges.cloudflare.com/turnstile/v0/api.js"', "/static/js/waitlist.js?v="):
        assert script in index and script in (classic / "index.html").read_text(encoding="utf-8"), script
    assert 'data-consent role="region"' in index, "the analytics consent banner, as on every page"
    assert '<meta name="ds:ga4" content="G-TEST12345">' in index and "/static/js/consent.js?v=" in index


def test_d_media_is_published_whole(home_d):
    film = json.loads((MEDIA / "film.json").read_text(encoding="utf-8"))
    out = home_d / "static" / "media" / "d"
    import hashlib

    for cam in film["cams"].values():
        for item in cam["packs"] + [cam["light"]] + cam["stills"]:
            data = (out / item["file"]).read_bytes()
            assert hashlib.sha256(data).hexdigest()[:10] == item["v"], item["file"]
    for short in json.loads((MEDIA / "shorts.json").read_text(encoding="utf-8"))["shorts"]:
        assert (out / short["file"]).is_file() and (out / short["poster"]).is_file()
    index = (home_d / "index.html").read_text(encoding="utf-8")
    for url in re.findall(r'"(/static/media/d/[^"?]+)\?v=[0-9a-f]{10}"', index):
        assert (home_d / url.lstrip("/")).is_file(), url


def test_the_rest_of_the_site_is_unchanged(home_d, classic):
    for page in ("pricing/index.html", "privacy/index.html", "terms/index.html", "refunds/index.html",
                 "cookies/index.html", "waitlist/thanks/index.html", "404.html"):
        a = (classic / page).read_text(encoding="utf-8")
        b = (home_d / page).read_text(encoding="utf-8")
        strip = lambda t: re.sub(r'value="\d{10,}"', "", t)  # noqa: E731 (the form's render time)
        assert strip(a) == strip(b), page
    for name in ("sitemap.xml", "robots.txt", "_headers", "site.webmanifest"):
        assert (classic / name).read_bytes() == (home_d / name).read_bytes(), name
    routes = json.loads((home_d / "_routes.json").read_text(encoding="utf-8"))
    assert "/static/*" in routes["exclude"], "the media is served as files, never through a Function"


def test_it_fits_cloudflare_pages(home_d):
    files = [f for f in home_d.rglob("*") if f.is_file()]
    assert len(files) < PAGES_FILE_COUNT
    biggest = max(files, key=lambda f: f.stat().st_size)
    assert biggest.stat().st_size < PAGES_FILE_LIMIT, biggest
    media = sum(f.stat().st_size for f in (home_d / "static" / "media" / "d").iterdir())
    assert media < 20e6, "both cameras and the Shorts; a visitor loads one camera (test_web_redesign_d.py: <= 12 MB)"


# ---- switching back, and the footage's words ----------------------------------------------------------------------

def test_switching_back_removes_d(tmp_path):
    _needs_media()
    out = tmp_path / "public"
    _export(out, landing="d")
    assert (out / "static" / "media" / "d" / "film.json").is_file()
    _export(out)
    assert not (out / "static" / "media" / "d").exists(), "the previous export's files go with it"
    assert 'class="page-landing"' in (out / "index.html").read_text(encoding="utf-8")


def test_the_home_page_never_ships_footage_without_its_words(tmp_path, monkeypatch):
    _needs_media()
    exporter = _exporter()
    media = tmp_path / "media"
    media.mkdir()
    film = json.loads((MEDIA / "film.json").read_text(encoding="utf-8"))
    for cam in film["cams"].values():
        cam["packs"][0]["v"] = "0000000000"  # another film: no NASA words to fall back on
    for key in ("credit", "alts", "source", "source_url"):
        film.pop(key, None)  # and none of its own (encode.py writes them into a film's manifest)
    (media / "film.json").write_text(json.dumps(film), encoding="utf-8")
    (media / "shorts.json").write_text((MEDIA / "shorts.json").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(exporter, "MEDIA_D", media)
    monkeypatch.setattr(exporter.d_media, "__defaults__", (media,))
    monkeypatch.setattr(exporter.d_extras, "__defaults__", (media,))
    out = tmp_path / "public"
    with pytest.raises(ValueError, match="missing its words"):
        exporter.export(out, brand="Zebracut", public_url="https://z.pages.dev", support_email="hi@zebracut.test",
                        landing="d")
    assert not (out / "index.html").exists(), "it fails before writing anything"
