"""SAAS_SITE_URL: the app on its own origin, the marketing site on another (docs/saas/go-live.md).

With it set, the site's own pages name the site as their canonical URL, the site header and footer link there, and
this origin tells search engines nothing (robots.txt disallows everything, no sitemap). Unset, nothing changes:
local development, the tests and the static export keep relative links and this origin's own robots and sitemap.
"""
from __future__ import annotations

import re

import pytest

SITE = "https://doomscroller-studio.pages.dev"
APP = "https://doomscroller-app.pages.dev"


@pytest.fixture()
def split(monkeypatch):
    from saas.config import settings

    monkeypatch.setattr(settings, "public_url", APP)
    monkeypatch.setattr(settings, "site_url", SITE + "/")  # a trailing slash is tolerated


def _canonical(html: str) -> str:
    return re.search(r'<link rel="canonical" href="([^"]+)"', html).group(1)


def test_marketing_pages_point_canonically_at_the_site(client, split):
    for path in ("/", "/pricing", "/privacy", "/terms", "/refunds", "/cookies", "/waitlist/thanks"):
        res = client.get(path)
        assert res.status_code == 200, path
        assert _canonical(res.text) == f"{SITE}{path}", path


def test_app_pages_keep_their_own_canonical_and_link_home_to_the_site(client, split):
    html = client.get("/login").text
    assert _canonical(html) == f"{APP}/login"
    # The redesigned sign-in layout (auth/_layout.html): its brand and legal links go to the site.
    assert f'class="auth__brand" href="{SITE}/"' in html
    assert f'href="{SITE}/privacy"' in html and f'href="{SITE}/terms"' in html
    assert 'href="/privacy"' not in html and 'href="/#join"' not in html


def test_this_origin_advertises_nothing_to_search_engines(client, split):
    robots = client.get("/robots.txt")
    assert robots.status_code == 200
    assert robots.text == "User-agent: *\nDisallow: /\n"
    assert client.get("/sitemap.xml").status_code == 404


def test_one_list_of_site_pages_matches_the_export_and_the_routes():
    """saas/web/site_pages.json is the one list of the marketing site's pages. The app (MARKETING_PATHS) and the app
    origin's edge Function read it; the export's PAGES and the app's routes are checked against it here, so a page
    added in one place and not the others fails."""
    import importlib.util
    import json
    from pathlib import Path

    from fastapi.routing import APIRoute

    from saas.main import app
    from saas.web import routes

    root = Path(__file__).resolve().parents[2]
    pages = json.loads((root / "saas" / "web" / "site_pages.json").read_text(encoding="utf-8"))["pages"]
    assert len(pages) == len(set(pages)) and routes.MARKETING_PATHS == frozenset(pages)

    spec = importlib.util.spec_from_file_location("saas_export_static", root / "scripts" / "saas_export_static.py")
    exporter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(exporter)
    exported = {path.rstrip("/") or "/" for _template, _file, path in exporter.PAGES if path != "/404"}
    assert exported == set(pages), "scripts/saas_export_static.py PAGES and saas/web/site_pages.json differ"

    gets = {r.path for r in app.routes if isinstance(r, APIRoute) and "GET" in r.methods}
    assert set(pages) <= gets, sorted(set(pages) - gets)  # every listed page is one the app really renders
    assert {f"/{slug}" for slug in routes.LEGAL} <= set(pages)  # every legal page is in the list


def test_unset_everything_stays_as_it_was(client):
    from saas.config import settings

    assert settings.site_url == ""
    html = client.get("/login").text
    assert 'class="auth__brand" href="/"' in html and 'href="/privacy"' in html
    assert _canonical(client.get("/pricing").text).endswith("/pricing")
    assert "Sitemap:" in client.get("/robots.txt").text
    assert client.get("/sitemap.xml").status_code == 200
