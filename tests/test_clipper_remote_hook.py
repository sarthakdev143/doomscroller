"""job.clip_source with CLIP_RENDER_BACKEND=gha: only render_moment goes through the remote session (the AI edit,
recipes, titles and the Video row stay here), the session always closes, and with the backend off nothing changes.
The session itself (dispatch, runner, fallbacks) is tested in tests/saas/test_render_owner.py."""
from __future__ import annotations

from app.clipper import job, remote
from app.config import settings
from app.db import init_db, session_scope
from app.models import Video
from tests.test_clipper import _source, _stub_pipeline, isolated_content  # noqa: F401


def setup_module(module):
    init_db()


class FakeSession:
    def __init__(self, local):
        self.local, self.calls, self.closed = local, [], False

    def render_moment(self, source, info, signals, moment, words, out_path, **kw):
        self.calls.append((moment.start, moment.end, sorted(kw)))
        return self.local(source, info, signals, moment, words, out_path, **kw)  # as a fallback would

    def close(self):
        self.closed = True


def test_gha_backend_routes_only_the_render_through_the_session(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(settings, "clip_render_backend", "gha")
    made = []
    monkeypatch.setattr(remote, "session_for", lambda local: made.append(FakeSession(local)) or made[-1])
    result = job.clip_source(_source(tmp_path, "remote-hook"))
    assert result["ok"] and len(made) == 1
    fake = made[0]
    assert fake.closed and fake.calls and fake.calls[0][:2] == (10, 40)
    assert {"creator", "music", "captions", "source_captioned"} <= set(fake.calls[0][2])
    with session_scope() as db:
        video = db.get(Video, result["clips"][0]["id"])
        assert video.meta["clip_rendered"] is True  # saved exactly as a local render saves it


def test_the_session_closes_even_when_the_job_fails(tmp_path, monkeypatch):
    _stub_pipeline(monkeypatch)
    made = []
    monkeypatch.setattr(remote, "session_for", lambda local: made.append(FakeSession(local)) or made[-1])

    def broken(*a, **k):
        raise RuntimeError("render exploded")

    monkeypatch.setattr(job, "render_moment", broken)
    result = job.clip_source(_source(tmp_path, "remote-hook-fail"))
    assert not result["ok"] and made and made[0].closed


def test_local_backend_has_no_session():
    assert settings.clip_render_backend == "local" and remote.session_for(lambda *a, **k: None) is None
