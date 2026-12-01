"""Fixtures for the publishing tests (saas/publish): platform flags, the mock provider, clips with a file on disk."""
from __future__ import annotations

from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from core_fixtures import core, csrf, login, make_user, write_video_stub  # noqa: F401

URL = "https://www.youtube.com/watch?v=abc123"
YT_OPTS = {"privacy": "public", "made_for_kids": False, "guidelines": True}


@pytest.fixture()
def pub(monkeypatch, core):
    """Every platform on, the mock provider, clean mock state. Returns the publish settings object."""
    from saas.publish.config import publish_settings
    from saas.publish.providers.mock import MockProvider

    for p in ("youtube", "instagram", "tiktok"):
        monkeypatch.setattr(publish_settings, p, "on")
    monkeypatch.setattr(publish_settings, "provider", "mock")
    monkeypatch.setattr(publish_settings, "beta_emails", "")
    MockProvider.reset()
    yield publish_settings
    MockProvider.reset()


def make_clip(db, user, *, duration: float = 30.0, title: str = "A great clip"):
    from saas.jobs import storage
    from saas.models.jobs import Clip, Job

    job = Job(user_id=user.id, status="done", stage="done", source_kind="url", source_url=URL, source_title="Talk")
    db.add(job)
    db.flush()
    out = storage.job_dir(user.id, job.id) / "out"
    out.mkdir(parents=True, exist_ok=True)
    f = out / "clip_1.mp4"
    write_video_stub(f)
    clip = Clip(job_id=job.id, user_id=user.id, idx=0, path=storage.relative(f), duration_s=duration, title=title,
                description="What happened next.", hashtags=["shorts", "funny"], size_bytes=f.stat().st_size)
    db.add(clip)
    db.commit()
    return clip


def connect(client, platform: str = "youtube", next_path: str = "/app") -> dict:
    """Run the connect round trip against the mock provider; return the redirect target's query."""
    r = client.get(f"/auth/connect/{platform}/start", params={"next": next_path}, follow_redirects=False)
    assert r.status_code == 303, r.text
    loc = urlsplit(r.headers["location"])
    assert loc.path == f"/auth/connect/{platform}/callback", r.headers["location"]
    r2 = client.get(f"{loc.path}?{loc.query}", follow_redirects=False)
    assert r2.status_code == 303, r2.text
    return {k: v[0] for k, v in parse_qs(urlsplit(r2.headers["location"]).query).items()}


def connected(client, platform: str = "youtube") -> dict:
    """Connect and return that account's connection (the mock names the account MockProvider.accounts says)."""
    from saas.publish.providers.mock import MockProvider

    q = connect(client, platform)
    assert q.get("publish") == "connected", q
    account = MockProvider.accounts.get(platform, f"{platform}-acct-1")
    conns = [c for c in client.get("/api/publish/connections").json()["connections"]
             if c["platform"] == platform and c["account"]["id"] == account]
    assert len(conns) == 1, conns
    return conns[0]


def runner():
    from saas.publish.runner import Runner

    return Runner(runner_id="test-runner")


def due_now(db, post_id: str) -> None:
    """Make a held or polling post due on the next tick."""
    from saas.common import utcnow
    from saas.models.publish import PublishPost

    db.expire_all()
    p = db.get(PublishPost, post_id)
    p.next_attempt_at = utcnow() - timedelta(seconds=1)
    db.commit()


def post_row(db, post_id: str):
    from saas.models.publish import PublishPost

    db.expire_all()
    return db.get(PublishPost, post_id)
