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
    assert f'class="wordmark" href="{SITE}/"' in html
    assert f'href="{SITE}/pricing"' in html and f'href="{SITE}/privacy"' in html
    assert 'href="/pricing"' not in html


def test_this_origin_advertises_nothing_to_search_engines(client, split):
    robots = client.get("/robots.txt")
    assert robots.status_code == 200
    assert robots.text == "User-agent: *\nDisallow: /\n"
    assert client.get("/sitemap.xml").status_code == 404


def test_unset_everything_stays_as_it_was(client):
    from saas.config import settings

    assert settings.site_url == ""
    html = client.get("/login").text
    assert 'class="wordmark" href="/"' in html and 'href="/pricing"' in html
    assert _canonical(client.get("/pricing").text).endswith("/pricing")
    assert "Sitemap:" in client.get("/robots.txt").text
    assert client.get("/sitemap.xml").status_code == 200
