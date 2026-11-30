"""A job's prompt and formats on the GitHub Actions runner (render/gha/run_job.py, stubbed clipper, the real app):
the runner forwards them, uploads every frame, the app files each frame under its clip, and a runner whose clipper
predates them refuses a job that needs them while still taking one that does not."""
from __future__ import annotations

from pathlib import Path

from core_fixtures import core  # noqa: F401
from render_fixtures import dispatch_of, gha, sources  # noqa: F401
from test_render_e2e import CAPS, _handed, _run, rj, stub_clipper  # noqa: F401

NEW_CAPS = {**CAPS, "prompt_search": True, "formats": True}


def _framed_clipper(calls: list):
    inner = stub_clipper(calls)

    def clip(source, out_dir, **kw):
        result = inner(source, out_dir, **{k: v for k, v in kw.items() if k not in ("prompt", "aspects")})
        calls[-1].update({k: kw[k] for k in ("prompt", "aspects") if k in kw})
        for c in result["clips"]:
            video = Path(c["path"])
            c["aspect"], c["renditions"] = kw["aspects"][0], []
            for aspect in kw.get("aspects", ())[1:]:
                other = video.with_name(f"{video.stem}_{aspect.replace(':', 'x')}.mp4")
                other.write_bytes(video.read_bytes() + aspect.encode())
                thumb = other.with_suffix(".jpg")
                thumb.write_bytes(Path(c["thumbnail_path"]).read_bytes())
                c["renditions"].append({"aspect": aspect, "path": str(other), "thumbnail_path": str(thumb),
                                        "duration_s": c["duration_s"]})
        return result

    return clip


def test_the_runner_forwards_the_prompt_and_frames_and_every_frame_lands(rj, client, core, saas_db, sources, gha,
                                                                         tmp_path):
    job, h = _handed(client, saas_db, "gha-formats@example.com", prompt="the part about pricing",
                     aspect=["9:16", "16:9"])
    calls: list = []
    rc, log = _run(rj, client, gha, job["id"], tmp_path, clipper=_framed_clipper(calls), caps=NEW_CAPS)
    assert rc == 0, log
    assert calls[0]["prompt"] == "the part about pricing" and calls[0]["aspects"] == ("9:16", "16:9")
    body = client.get(f"/api/jobs/{job['id']}", headers=h).json()
    assert body["status"] == "done" and len(body["clips"]) == 2
    assert [f["aspect"] for f in body["clips"][0]["formats"]] == ["9:16", "16:9"]
    other = body["clips"][0]["formats"][1]
    assert client.get(other["download_url"], headers=h).status_code == 200
    assert body["credits_charged"] == 5  # two Shorts, whatever their frames


def test_a_runner_from_before_formats_refuses_a_job_that_needs_them_and_takes_one_that_does_not(
        rj, client, core, saas_db, sources, gha, tmp_path):
    job, _ = _handed(client, saas_db, "gha-old@example.com", aspect=["9:16", "1:1"])
    calls: list = []
    rc, log = _run(rj, client, gha, job["id"], tmp_path, clipper=_framed_clipper(calls), caps=CAPS)
    assert rc == 0 and not calls and "missing_capability" in log  # the runner logs codes only
    d = dispatch_of(saas_db, job["id"])
    assert d.state == "fallback" and "missing_capability" in d.reason
    plain, h = _handed(client, saas_db, "gha-plain@example.com")
    rc, log = _run(rj, client, gha, plain["id"], tmp_path, clipper=stub_clipper(calls), caps=CAPS)
    assert rc == 0 and calls and "prompt" not in calls[-1] and "aspects" not in calls[-1]
    assert client.get(f"/api/jobs/{plain['id']}", headers=h).json()["status"] == "done"
