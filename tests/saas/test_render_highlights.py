"""A one-link highlights job on the GitHub Actions runner (render/gha/run_job.py, stubbed highlighter, the real app):
the runner calls the highlights engine with the job's length, its chapters and editing bundle land, and the job is
charged as quoted. A runner from before highlights refuses the job (it renders here), and several links never leave."""
from __future__ import annotations

import io
from contextlib import nullcontext
from pathlib import Path

from core_fixtures import core, login, make_user  # noqa: F401
from render_fixtures import URL, dispatch_of, gha, sources, worker  # noqa: F401
from test_render_e2e import CAPS, _ticket, rj  # noqa: F401


def _highlighter(calls: list):
    from saas.jobs import engine

    def make(sources, out_dir, **kw):
        calls.append({"sources": sources, **kw})
        kw["on_stage"]("rendering", 0.5)
        out = Path(out_dir)
        video = out / "highlights.mp4"
        video.write_bytes(engine._MOCK_MP4 + b"runner")
        thumb = video.with_suffix(".jpg")
        thumb.write_bytes(engine._MOCK_JPG)
        (out / "highlights_assets").mkdir()
        (out / "highlights_assets" / "ch_01.mp4").write_bytes(engine._MOCK_MP4)
        manifest = out / "highlights_manifest.json"
        manifest.write_text('{"kind": "highlights", "chapters": []}', encoding="utf-8")
        chapters = [{"start_s": 40.0 * i, "end_s": 40.0 * (i + 1), "title": f"Runner moment {i + 1}",
                     "source_index": 0, "source_title": "Talk", "source_url": URL} for i in range(4)]
        return {"source": {"title": "Talk", "duration_s": 1200.0}, "moments_found": 4, "warnings": [],
                "clips": [{"path": str(video), "thumbnail_path": str(thumb), "duration_s": 160.0, "start_s": 0.0,
                           "end_s": 160.0, "title": "Talk | Highlights", "description": "The best moments of Talk.",
                           "hashtags": ["#highlights"], "score": None, "language": "en", "memes_used": [],
                           "chapters": chapters, "manifest_path": str(manifest),
                           "source_excerpt_path": str(out / "highlights_assets" / "ch_01.mp4"), "aspect": "16:9",
                           "renditions": []}]}

    return make


def _hand_off(client, saas_db, email, sources, **body):
    sources["duration_s"] = 1200.0
    make_user(saas_db, email, plan="studio", credits=100)
    h = login(client, email)
    r = client.post("/api/jobs", json={"source_url": URL, "options": {"output": "highlights", "minutes": 3}, **body},
                    headers=h)
    assert r.status_code == 201, r.text
    worker().run_one()
    return r.json(), h


def _run(rj, client, gha, job_id, tmp_path, calls, caps):
    ticket, target, key = _ticket(gha, job_id)
    out = io.StringIO()
    rc = rj.run(ticket=ticket, key=key, repo=target, environ={}, http_factory=lambda url: nullcontext(client),
                highlighter=_highlighter(calls), capabilities=lambda: dict(caps), workspace_root=tmp_path,
                say=rj.Say(out), sleep=lambda s: None)
    return rc, out.getvalue()


def test_the_runner_makes_a_one_link_highlights_video(rj, client, core, saas_db, sources, gha, tmp_path):
    job, h = _hand_off(client, saas_db, "gha-hl@example.com", sources)
    calls: list = []
    rc, log = _run(rj, client, gha, job["id"], tmp_path, calls, {**CAPS, "highlights": True})
    assert rc == 0, log
    assert calls[0]["minutes"] == 3 and len(calls[0]["sources"]) == 1 and calls[0]["prepared"]
    body = client.get(f"/api/jobs/{job['id']}", headers=h).json()
    assert body["status"] == "done" and body["credits_charged"] == 20 == job["credits_reserved"]
    clip = body["clips"][0]
    assert clip["aspect"] == "16:9" and [c["title"] for c in clip["chapters"]][-1] == "Runner moment 4"
    assert client.get(f"/api/clips/{clip['id']}/edit", headers=h).json()["kind"] == "highlights"


def test_a_runner_from_before_highlights_refuses_the_job(rj, client, core, saas_db, sources, gha, tmp_path):
    job, _ = _hand_off(client, saas_db, "gha-hl-old@example.com", sources)
    calls: list = []
    rc, log = _run(rj, client, gha, job["id"], tmp_path, calls, CAPS)
    assert rc == 0 and not calls and "missing_capability" in log
    assert dispatch_of(saas_db, job["id"]).state == "fallback"


def test_several_links_render_here(client, core, saas_db, sources, gha, monkeypatch):
    from saas.jobs import probe
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker

    sources["duration_s"] = 1200.0
    make_user(saas_db, "gha-hl-many@example.com", plan="studio", credits=100)
    h = login(client, "gha-hl-many@example.com")
    links = [URL, "https://www.youtube.com/watch?v=other1"]
    same = probe.ytdlp_metadata  # the stub answers one video for every link: tell them apart, or it is a duplicate
    monkeypatch.setattr(probe, "ytdlp_metadata", lambda url: {**same(url), "title": url[-6:], "webpage_url": url})
    r = client.post("/api/jobs", json={"source_urls": links, "options": {"output": "highlights", "minutes": 3}},
                    headers=h)
    assert r.status_code == 201, r.text
    eng = MockEngine()
    Worker(engine=eng).run_one()
    assert not gha.dispatches and eng.calls[0]["sources"] == links
    assert client.get(f"/api/jobs/{r.json()['id']}", headers=h).json()["status"] == "done"
