"""#256: the password-mode sign-in pages' "Continue with Google" links carry data-google-start and next_path.

auth.js only appends the device fingerprint (fp) and referral (ref) to a[data-google-start], and the signup/link
destination comes from google_start(next_path); without both the link dropped attribution and sent next=/app.
"""
from __future__ import annotations

import re

from core_fixtures import core  # noqa: F401


def _google_password_mode(core, monkeypatch):
    monkeypatch.setattr(core, "google_client_id", "test-client-id")
    monkeypatch.setattr(core, "google_client_secret", "test-client-secret")
    monkeypatch.setattr(core, "auth_google_only", False)


def _tag(html: str, track: str) -> str:
    m = re.search(rf'<a[^>]*data-track="{track}"[^>]*>', html)
    assert m, html
    return m.group(0)


def test_password_mode_signup_google_link_carries_next_and_google_start(client, core, monkeypatch):
    _google_password_mode(core, monkeypatch)
    html = client.get("/signup?next=/app/jobs/abc&ref=friend42").text
    assert "data-signup-form" in html
    tag = _tag(html, "signup-google")
    assert 'href="/auth/google/start?next=/app/jobs/abc"' in tag
    assert "data-google-start" in tag
    # default destination when no next was asked for
    assert 'href="/auth/google/start?next=/app"' in _tag(client.get("/signup").text, "signup-google")
    # an off-site next is replaced by the dashboard, never echoed into the Google link
    hostile = client.get("/signup?next=//evil.example/steal").text
    assert "evil.example" not in hostile
    assert 'href="/auth/google/start?next=/app"' in _tag(hostile, "signup-google")


def test_password_mode_login_google_link_also_carries_google_start(client, core, monkeypatch):
    _google_password_mode(core, monkeypatch)
    html = client.get("/login?next=/app/jobs/abc").text
    tag = _tag(html, "login-google")
    assert 'href="/auth/google/start?next=/app/jobs/abc"' in tag
    assert "data-google-start" in tag


def test_google_only_signup_still_renders_the_shared_google_button(client, core, monkeypatch):
    _google_password_mode(core, monkeypatch)
    monkeypatch.setattr(core, "auth_google_only", True)
    html = client.get("/signup?next=/app/jobs/abc").text
    assert "data-google-only" in html
    assert 'href="/auth/google/start?next=/app/jobs/abc"' in html
    assert "data-google-start" in html and "signup-google" in html
