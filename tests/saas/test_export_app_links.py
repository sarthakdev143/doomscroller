"""The static site links into the app at the app's own origin (edge-app/app-origin.json), never at itself.

The marketing site (https://doomscroller-studio.pages.dev) carries analytics; the app lives on its own origin so
those scripts never share one with it (docs/saas/go-live.md "Owner decisions"). Its pages' sign-in, "start free" and
Google links therefore have to name that origin, whatever launch mode a template renders.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _exporter():
    spec = importlib.util.spec_from_file_location("saas_export_static", ROOT / "scripts" / "saas_export_static.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_default_app_url_comes_from_the_one_config_value():
    project = json.loads((ROOT / "edge-app" / "app-origin.json").read_text(encoding="utf-8"))["pages_project"]
    assert _exporter().default_app_url() == f"https://{project}.pages.dev" == "https://doomscroller-app.pages.dev"


def test_links_into_the_app_name_the_app_origin_and_nothing_else_changes():
    app = "https://doomscroller-app.pages.dev"
    html = (
        '<a href="/login">Sign in</a> <a href="/signup?invite=AB12">Start</a> <a href="/app">Go</a> '
        '<a href="/app/new#x">New</a> <a href="/auth/google/start?next=/app&amp;invite=X">Google</a> '
        '<a href="/pricing">Pricing</a> <a href="/">Home</a> <link href="/static/css/app.css?v=1"> '
        '<link rel="apple-touch-icon" href="/apple-touch-icon.png"> <a href="/applications">x</a> '
        '<a href="https://example.com/login">ext</a> <a href="/#join">Join</a> <a href="/authors">a</a>'
    )
    out = _exporter().app_links(html, app)
    for path in ("/login", "/signup?invite=AB12", "/app", "/app/new#x", "/auth/google/start?next=/app&amp;invite=X"):
        assert f'href="{app}{path}"' in out, path
    for untouched in ('href="/pricing"', 'href="/"', 'href="/static/css/app.css?v=1"', 'href="/apple-touch-icon.png"',
                      'href="/applications"', 'href="https://example.com/login"', 'href="/#join"', 'href="/authors"'):
        assert untouched in out, untouched


def test_export_rejects_an_app_url_that_is_not_an_origin(tmp_path):
    with pytest.raises(ValueError, match="SAAS_APP_URL"):
        _exporter().export(tmp_path / "out", brand="doomscroller", public_url="https://doomscroller-studio.pages.dev",
                           app_url="https://doomscroller-app.pages.dev/app")
