"""The clip editor API against the rerender seam (MockEngine stands in for app.clipper.standalone)."""
from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from core_fixtures import core, csrf, login, make_user  # noqa: F401
from test_jobs_lifecycle import URL, sources, worker  # noqa: F401


def _gif() -> bytes:
    frames = [Image.new("RGB", (32, 32), (i * 80, 0, 0)) for i in range(2)]
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
    return buf.getvalue()


@pytest.fixture()
def made(client, core, saas_db, sources):
    """User A (Pro, 20 credits) with a finished 2-clip job; returns (clip_id, headers, engine)."""
    from saas.jobs.engine import MockEngine

    make_user(saas_db, "editor@example.com", plan="pro", credits=20)
    h = login(client, "editor@example.com")
    r = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 2}}, headers=h)
    eng = MockEngine()
    worker(eng).run_one()
    clips = client.get(f"/api/jobs/{r.json()['id']}").json()["clips"]
    return clips[0]["id"], h, eng


def test_edit_view_shows_words_memes_logo_and_limits(client, core, saas_db, made):
    clip_id, h, _eng = made
    client.post("/api/brand/memes", files={"file": ("lol.gif", _gif(), "image/gif")}, headers=h)
    view = client.get(f"/api/clips/{clip_id}/edit").json()
    assert view["version"] == 1 and view["spec"] == {}
    assert [w["text"] for w in view["words"]] == ["this", "is", "the", "moment"]
    ids = [m["id"] for m in view["memes"]["available"]]
    assert ids[0] == "giphy-mock1" and ids[1].startswith("custom-") and len(ids[1]) == len("custom-") + 20
    assert "path" not in view["memes"]["available"][0]  # internal file paths never leave the server
    assert view["logo"] == {"available": False, "url": None, "in_clip": False, "showing": False}
    assert view["limits"]["free_left"] == core.rerender_free_per_clip and view["limits"]["max_memes"] == 10


def test_rerender_makes_a_new_version_and_keeps_the_old(client, core, saas_db, made):
    from saas.jobs import storage
    from saas.models.jobs import Clip

    clip_id, h, eng = made
    client.post("/api/brand/logo", files={"file": ("logo.png", _png(), "image/png")}, headers=h)
    old_path = saas_db.get(Clip, clip_id).path
    spec = {"hook": {"text": "New hook"}, "trim": {"start_s": 1.0, "end_s": 20.0},
            "memes": [{"id": "giphy-mock1", "start_s": 3.0}]}
    r = client.post(f"/api/clips/{clip_id}/render", json={"spec": spec}, headers=h)
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["kind"] == "rerender" and job["clip_id"] == clip_id and job["funding"] == "included"
    assert client.post(f"/api/clips/{clip_id}/render", json={"spec": {}}, headers=h).json()["error"] == \
        "rerender_in_progress"
    w = worker(eng)
    assert w.run_one() == job["id"]
    # Pro: no watermark, set by the server. The clip was made before the logo existed and the spec doesn't
    # turn one on, so the re-render doesn't get it.
    assert eng.rerenders[0]["spec"] == {**spec, "watermark_text": ""} and eng.rerenders[0]["logo_path"] is None
    assert client.get(f"/api/jobs/{job['id']}").json()["status"] == "done"
    saas_db.expire_all()
    clip = saas_db.get(Clip, clip_id)
    assert clip.version == 2 and clip.path.endswith("_v2.mp4") and clip.duration_s == 19.0 and clip.spec == spec
    vs = client.get(f"/api/clips/{clip_id}/versions").json()
    assert [v["version"] for v in vs["versions"]] == [2, 1] and vs["versions"][0]["current"] is True
    assert storage.resolve(old_path).is_file()
    old = client.get(f"/api/clips/{clip_id}/versions/1/video")
    new = client.get(f"/api/clips/{clip_id}/video")
    assert old.status_code == new.status_code == 200 and old.content != new.content
    assert client.get(f"/api/clips/{clip_id}/edit").json()["spec"] == spec
    assert client.get("/api/jobs").json()["jobs"][0]["kind"] == "clip"  # re-renders don't clutter the job list


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (64, 64), (0, 200, 0, 255)).save(buf, format="PNG")
    return buf.getvalue()


def test_free_rerenders_then_credits(client, core, saas_db, made, monkeypatch):
    from saas.billing import ledger
    from saas.jobs.engine import EngineError, MockEngine
    from saas.models.core import User

    clip_id, h, eng = made
    monkeypatch.setattr(core, "rerender_free_per_clip", 1)
    monkeypatch.setattr(core, "rerender_credit_cost", 2)
    user = saas_db.query(User).filter_by(email="editor@example.com").one()
    start = ledger.balance(saas_db, user.id)
    # A failed re-render (spec the engine refuses) is free and doesn't use up the included one.
    bad = worker(MockEngine(rerender_fail_with=EngineError("invalid_spec", "memes[0].id must be one of the clip's memes")))
    client.post(f"/api/clips/{clip_id}/render", json={"spec": {"memes": [{"id": "nope"}]}}, headers=h)
    bad.run_one()
    failed = client.get("/api/jobs?status=failed").json()["jobs"]
    assert failed == []  # rerender jobs aren't in the default (clip) list
    assert client.get(f"/api/clips/{clip_id}/edit").json()["limits"]["free_left"] == 1
    r = client.post(f"/api/clips/{clip_id}/render", json={"spec": {}}, headers=h)
    assert r.json()["funding"] == "included" and r.json()["credits_reserved"] == 0
    worker(eng).run_one()
    r = client.post(f"/api/clips/{clip_id}/render", json={"spec": {"sfx": {"enabled": False}}}, headers=h)
    assert r.json()["funding"] == "credits" and r.json()["credits_reserved"] == 2
    worker(eng).run_one()
    saas_db.expire_all()
    assert ledger.balance(saas_db, user.id) == start - 2
    user.plan_slug = "pro"
    ledger.debit(saas_db, user.id, ledger.balance(saas_db, user.id), kind="admin_adjust", idempotency_key="zero")
    saas_db.commit()
    r = client.post(f"/api/clips/{clip_id}/render", json={"spec": {}}, headers=h)
    assert r.status_code == 402 and r.json()["error"] == "insufficient_credits"


def test_invalid_specs_are_refused_early(client, core, saas_db, made):
    clip_id, h, _eng = made
    assert client.post(f"/api/clips/{clip_id}/render", json={"spec": {"rm -rf": 1}}, headers=h).json()["error"] == \
        "invalid_spec"
    assert client.post(f"/api/clips/{clip_id}/render", json={"spec": "x"}, headers=h).status_code == 422
    big = {"captions": {"edits": [{"i": 0, "text": "x" * 40}] * 2000}}
    assert client.post(f"/api/clips/{clip_id}/render", json={"spec": big}, headers=h).status_code == 413


def test_editor_has_no_idor(client, core, saas_db, made):
    clip_id, _h, _eng = made
    make_user(saas_db, "nosy@example.com", plan="pro", credits=20)
    h2 = login(client, "nosy@example.com")
    checks = [client.get(f"/api/clips/{clip_id}/edit"),
              client.post(f"/api/clips/{clip_id}/render", json={"spec": {}}, headers=h2),
              client.get(f"/api/clips/{clip_id}/versions"),
              client.get(f"/api/clips/{clip_id}/versions/1/video"),
              client.get(f"/api/clips/{clip_id}/memes/giphy-mock1/file")]
    assert [r.status_code for r in checks] == [404, 404, 404, 404, 404]


def test_delete_removes_versions_and_bundle(client, core, saas_db, made):
    from saas.jobs import storage
    from saas.models.jobs import Clip

    clip_id, h, eng = made
    client.post(f"/api/clips/{clip_id}/render", json={"spec": {}}, headers=h)
    worker(eng).run_one()
    saas_db.expire_all()
    clip = saas_db.get(Clip, clip_id)
    manifest = storage.resolve(clip.manifest_path)
    files = [manifest, storage.resolve(clip.source_path), storage.resolve(clip.path),
             manifest.with_name(manifest.name.replace("_manifest.json", "_assets"))]
    assert all(p.exists() for p in files)
    assert client.delete(f"/api/clips/{clip_id}", headers=h).status_code == 200
    assert not any(p.exists() for p in files)


def test_cancel_during_rerender_ends_canceled_and_refunds(client, core, saas_db, made, monkeypatch):
    """Regression (#20): a cancel landing while a re-render ran was ignored at settle — the job ended done
    and charged. It must end canceled, release the hold, keep v1 and drop the new file."""
    from saas.billing import ledger
    from saas.db import SessionLocal
    from saas.jobs import service
    from saas.jobs.engine import MockEngine
    from saas.models.core import User
    from saas.models.jobs import Clip, ClipVersion

    clip_id, h, _eng = made
    monkeypatch.setattr(core, "rerender_free_per_clip", 0)
    monkeypatch.setattr(core, "rerender_credit_cost", 2)
    user = saas_db.query(User).filter_by(email="editor@example.com").one()
    start = ledger.balance(saas_db, user.id)
    r = client.post(f"/api/clips/{clip_id}/render", json={"spec": {}}, headers=h)
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["credits_reserved"] == 2
    assert ledger.balance(saas_db, user.id) == start - 2

    class CancelsMidRender(MockEngine):
        def rerender(self, **kw):
            out = super().rerender(**kw)
            db = SessionLocal()
            try:
                service.cancel_job(db, user.id, job["id"])
            finally:
                db.close()
            return out

    eng = CancelsMidRender()
    worker(eng).run_one()
    saas_db.expire_all()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "canceled" and body["cancel_requested"] is True
    assert body["credits_charged"] == 0 and body["credits_reserved"] == 0
    assert ledger.balance(saas_db, user.id) == start
    clip = saas_db.get(Clip, clip_id)
    assert clip.version == 1 and not clip.path.endswith("_v2.mp4")
    assert saas_db.query(ClipVersion).filter_by(clip_id=clip_id, version=2).count() == 0
    assert client.get(f"/api/clips/{clip_id}/video").status_code == 200
    out_path = Path(eng.rerenders[0]["out_path"])
    assert not out_path.exists() and not out_path.with_suffix(".jpg").exists()


def test_cancel_seen_at_the_engines_final_stage_still_removes_the_render(client, core, saas_db, made, monkeypatch):
    """Regression (#20): the engine's last stage callback can be what notices the cancel (raises JobCanceled).
    That path must end canceled, refund, and remove the video and thumbnail the engine already wrote."""
    from saas.billing import ledger
    from saas.db import SessionLocal
    from saas.jobs import service
    from saas.jobs.engine import MockEngine
    from saas.models.core import User
    from saas.models.jobs import Clip, ClipVersion

    clip_id, h, _eng = made
    monkeypatch.setattr(core, "rerender_free_per_clip", 0)
    monkeypatch.setattr(core, "rerender_credit_cost", 2)
    user = saas_db.query(User).filter_by(email="editor@example.com").one()
    start = ledger.balance(saas_db, user.id)
    r = client.post(f"/api/clips/{clip_id}/render", json={"spec": {}}, headers=h)
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["credits_reserved"] == 2
    assert ledger.balance(saas_db, user.id) == start - 2

    class CancelsAtFinalStage(MockEngine):
        def rerender(self, **kw):
            out = super().rerender(**kw)
            db = SessionLocal()
            try:
                service.cancel_job(db, user.id, job["id"])
            finally:
                db.close()
            kw["on_stage"]("done", 1.0)  # the engine's last report notices the cancel -> JobCanceled
            return out

    eng = CancelsAtFinalStage()
    worker(eng).run_one()
    saas_db.expire_all()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "canceled" and body["credits_charged"] == 0 and body["credits_reserved"] == 0
    assert ledger.balance(saas_db, user.id) == start
    assert saas_db.get(Clip, clip_id).version == 1
    assert saas_db.query(ClipVersion).filter_by(clip_id=clip_id, version=2).count() == 0
    out_path = Path(eng.rerenders[0]["out_path"])
    assert not out_path.exists() and not out_path.with_suffix(".jpg").exists()


def test_delete_while_rerender_finishes_fails_clip_gone_and_refunds(client, core, saas_db, made, monkeypatch):
    """Regression (#21): a clip deleted while its re-render ran was still settled on the soft-deleted row
    and its v2 file orphaned. It must fail clip_gone, release the hold and remove the produced file."""
    from saas.billing import ledger
    from saas.db import SessionLocal
    from saas.jobs import service
    from saas.jobs.engine import MockEngine
    from saas.models.core import User
    from saas.models.jobs import Clip, ClipVersion

    clip_id, h, _eng = made
    monkeypatch.setattr(core, "rerender_free_per_clip", 0)
    monkeypatch.setattr(core, "rerender_credit_cost", 2)
    user = saas_db.query(User).filter_by(email="editor@example.com").one()
    start = ledger.balance(saas_db, user.id)
    r = client.post(f"/api/clips/{clip_id}/render", json={"spec": {}}, headers=h)
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["credits_reserved"] == 2
    assert ledger.balance(saas_db, user.id) == start - 2

    class DeletesMidRender(MockEngine):
        def rerender(self, **kw):
            out = super().rerender(**kw)
            db = SessionLocal()
            try:
                service.delete_clip(db, user.id, clip_id)
            finally:
                db.close()
            return out

    eng = DeletesMidRender()
    worker(eng).run_one()
    saas_db.expire_all()
    body = client.get(f"/api/jobs/{job['id']}").json()
    assert body["status"] == "failed" and body["error"]["code"] == "clip_gone"
    assert body["credits_charged"] == 0 and body["credits_reserved"] == 0
    assert ledger.balance(saas_db, user.id) == start
    assert saas_db.get(Clip, clip_id).deleted_at is not None
    assert saas_db.query(ClipVersion).filter_by(clip_id=clip_id, version=2).count() == 0
    out_path = Path(eng.rerenders[0]["out_path"])
    assert not out_path.exists() and not out_path.with_suffix(".jpg").exists()


def test_clips_without_a_manifest_are_not_editable(client, core, saas_db, made):
    from saas.models.jobs import Clip

    clip_id, h, _eng = made
    saas_db.get(Clip, clip_id).manifest_path = None
    saas_db.commit()
    assert client.get(f"/api/clips/{clip_id}/edit").json()["error"] == "not_editable"
    assert client.post(f"/api/clips/{clip_id}/render", json={"spec": {}}, headers=h).status_code == 409


def test_limits_mirror_the_pipeline():
    editor = pytest.importorskip("app.clipper.editor")
    from saas.jobs.editor import SPEC_KEYS, SPEC_LIMITS

    assert SPEC_KEYS == set(editor._SPEC_SHAPE)
    assert SPEC_LIMITS["max_memes"] == editor.MAX_MEMES and SPEC_LIMITS["max_caption_chars"] == editor.MAX_CAPTION_CHARS
    assert SPEC_LIMITS["max_hook_chars"] == editor.MAX_HOOK_CHARS
    assert SPEC_LIMITS["max_watermark_chars"] == editor.MAX_WATERMARK_CHARS
    assert SPEC_LIMITS["min_clip_s"] == editor.MIN_CLIP_SEC
    assert tuple(SPEC_LIMITS["meme_duration_s"]) == editor._MEME_SEC_RANGE
    assert tuple(SPEC_LIMITS["logo_scale"]) == editor._LOGO_SCALE_RANGE
    assert tuple(SPEC_LIMITS["music_volume_db"]) == editor._MUSIC_DB_RANGE
    assert SPEC_LIMITS["max_cut_s"] == editor.MAX_CUT_SEC and SPEC_LIMITS["cut_tolerance_s"] == editor.CUT_TOLERANCE_SEC
    assert SPEC_LIMITS["end_hold_s"] == editor.END_HOLD_SEC
    csrf  # noqa: B018


# ---- round 7: what the browser editor needs, and what it must not control ----------------------------

def _job(client, h, clips: int = 1):
    """A finished job made now (so with whatever brand kit the customer has); -> (first clip id, engine)."""
    from saas.jobs.engine import MockEngine

    r = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": clips}}, headers=h)
    assert r.status_code == 201, r.text
    eng = MockEngine()
    assert worker(eng).run_one() == r.json()["id"]
    return client.get(f"/api/jobs/{r.json()['id']}").json()["clips"][0]["id"], eng


def _rerender(client, h, clip_id: str, spec: dict, eng):
    """Post a spec and run it; -> (job id, what the engine was handed)."""
    r = client.post(f"/api/clips/{clip_id}/render", json={"spec": spec}, headers=h)
    assert r.status_code == 202, r.text
    assert worker(eng).run_one() == r.json()["id"]
    assert client.get(f"/api/jobs/{r.json()['id']}").json()["status"] == "done"
    return r.json()["id"], eng.rerenders[-1]


def test_the_watermark_comes_from_the_plan_never_the_spec(client, core, saas_db, sources):
    from saas.common import utcnow
    from saas.models.core import User
    from saas.models.jobs import Clip

    make_user(saas_db, "free@example.com", credits=10)  # granted credits, not bought: still the free tier
    h = login(client, "free@example.com")
    clip_id, eng = _job(client, h)
    for posted in ("", None, "Totally legit"):
        job_id, call = _rerender(client, h, clip_id, {"watermark_text": posted, "sfx": {"enabled": False}}, eng)
        assert call["spec"]["watermark_text"] == core.brand_name, posted  # the free tier keeps its watermark
        assert call["spec"]["sfx"] == {"enabled": False}
        assert client.get(f"/api/jobs/{job_id}").json()["watermark"] is True
    saas_db.expire_all()
    assert saas_db.get(Clip, clip_id).spec == {"sfx": {"enabled": False}}  # never stored, so never re-posted
    assert all("watermark_text" not in v["spec"]
               for v in client.get(f"/api/clips/{clip_id}/versions").json()["versions"])
    # A spec stored before this rule doesn't come back through the editor either.
    saas_db.get(Clip, clip_id).spec = {"watermark_text": "", "hook": {"text": "x"}}
    saas_db.commit()
    view = client.get(f"/api/clips/{clip_id}/edit").json()
    assert view["spec"] == {"hook": {"text": "x"}} and "max_watermark_chars" not in view["limits"]
    # Once they've paid (credits, no subscription) there's no watermark, and their own text isn't one either.
    user = saas_db.query(User).filter_by(email="free@example.com").one()
    user.first_paid_at = utcnow()
    saas_db.commit()
    job_id, call = _rerender(client, h, clip_id, {"watermark_text": "Anything I like"}, eng)
    assert call["spec"]["watermark_text"] == ""
    assert client.get(f"/api/jobs/{job_id}").json()["watermark"] is False


def test_paid_plans_never_get_a_watermark_or_their_own(client, core, saas_db, made, monkeypatch):
    from saas.billing import catalog
    from saas.jobs import editor
    from saas.models.core import User

    clip_id, h, eng = made  # Pro
    for posted in ("Evil Corp", "", None):
        _job_id, call = _rerender(client, h, clip_id, {"watermark_text": posted}, eng)
        assert call["spec"] == {"watermark_text": ""}, posted
    # A plan that doesn't say fails closed.
    user = saas_db.query(User).filter_by(email="editor@example.com").one()
    real = catalog.features_for
    monkeypatch.setattr(catalog, "features_for",
                        lambda db, u: {k: v for k, v in real(db, u).items() if k != "watermark"})
    assert editor.plan_watermark(saas_db, user) == core.brand_name


def test_a_rerender_never_adds_a_logo_nobody_asked_for(client, core, saas_db, made):
    clip_id, h, eng = made  # made before the customer had a logo
    client.post("/api/brand/logo", files={"file": ("logo.png", _png(), "image/png")}, headers=h)
    logo = client.get(f"/api/clips/{clip_id}/edit").json()["logo"]
    assert logo == {"available": True, "url": "/api/brand/logo/file", "in_clip": False, "showing": False}
    _, call = _rerender(client, h, clip_id, {}, eng)
    assert call["logo_path"] is None
    _, call = _rerender(client, h, clip_id, {"logo": {"enabled": True, "position": "top-left"}}, eng)
    assert call["logo_path"].endswith(".png")
    assert client.get(f"/api/clips/{clip_id}/edit").json()["logo"]["showing"] is True
    # A clip made with a logo gets the current one again, unless the spec turns it off.
    clip2, eng2 = _job(client, h)
    assert client.get(f"/api/clips/{clip2}/edit").json()["logo"]["in_clip"] is True
    _, call = _rerender(client, h, clip2, {}, eng2)
    assert call["logo_path"].endswith(".png")
    _, call = _rerender(client, h, clip2, {"logo": {"enabled": False}}, eng2)
    assert call["logo_path"] is None
    assert client.get(f"/api/clips/{clip2}/edit").json()["logo"] == {
        "available": True, "url": "/api/brand/logo/file", "in_clip": True, "showing": False}


def test_logo_specs_that_cannot_render_are_refused_early(client, core, saas_db, made):
    clip_id, h, _eng = made  # no logo in the clip or the brand kit
    for spec in ({"logo": {"enabled": True}}, {"logo": {"position": "top-left"}}, {"logo": "x"}, {"logo": None}):
        r = client.post(f"/api/clips/{clip_id}/render", json={"spec": spec}, headers=h)
        assert r.status_code == 400 and r.json()["error"] == "invalid_spec", spec
    r = client.post(f"/api/clips/{clip_id}/render", json={"spec": {"logo": {"enabled": False}}}, headers=h)
    assert r.status_code == 202


def test_edit_view_has_what_the_editor_needs(client, core, saas_db, made):
    import json

    from saas.jobs import storage
    from saas.models.jobs import Clip

    clip_id, h, eng = made
    client.post("/api/brand/memes", files={"file": ("lol.gif", _gif(), "image/gif")}, headers=h)
    view = client.get(f"/api/clips/{clip_id}/edit").json()
    assert view["options"]["captions"] is True and {"sfx", "music", "broll", "memes"} <= set(view["options"])
    assert set(view["words"][0]) == {"i", "text", "start_s", "end_s"} and view["words"][1]["start_s"] == 0.5
    assert view["beats"][0]["start_s"] == 1.0
    assert view["memes"]["editable"] is True
    lib, custom = view["memes"]["available"]
    assert lib["media_type"] == "image/gif" and lib["thumb_url"] == f"/api/clips/{clip_id}/memes/giphy-mock1/file"
    assert custom["provider"] == "custom" and custom["media_type"] == "image/gif" and custom["url"]
    r = client.get(lib["thumb_url"])
    assert r.status_code == 200 and r.headers["content-type"] == "image/gif" and r.content == b"GIF89a"
    # A reload while a re-render runs finds it and resumes the progress view.
    assert view["active_job_id"] is None
    job = client.post(f"/api/clips/{clip_id}/render", json={"spec": {}}, headers=h).json()
    assert client.get(f"/api/clips/{clip_id}/edit").json()["active_job_id"] == job["id"]
    worker(eng).run_one()
    assert client.get(f"/api/clips/{clip_id}/edit").json()["active_job_id"] is None
    # A clip cut without speech has no edit plan, so memes can't go on it.
    path = storage.resolve(saas_db.get(Clip, clip_id).manifest_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["edit"] = None
    path.write_text(json.dumps(data), encoding="utf-8")
    assert client.get(f"/api/clips/{clip_id}/edit").json()["memes"]["editable"] is False


def test_meme_files_are_only_the_clips_own_library(client, core, saas_db, made):
    import json

    from saas.jobs import storage
    from saas.models.jobs import Clip

    clip_id, h, _eng = made
    path = storage.resolve(saas_db.get(Clip, clip_id).manifest_path)
    (path.parent / "outside.gif").write_bytes(b"GIF89a")
    data = json.loads(path.read_text(encoding="utf-8"))
    clip_file = data["clip"]
    data["memes_available"] += [{"id": "out1", "path": "outside.gif"}, {"id": "out2", "path": "../../../x.gif"},
                                {"id": "out3", "path": clip_file}, {"id": "out4", "path": str(path.parent / "outside.gif")}]
    good = next(m for m in data["memes_available"] if m["id"] == "giphy-mock1")["path"]
    data["memes_available"] += [{"id": "dup", "path": "outside.gif"}, {"id": "dup", "path": good}]
    path.write_text(json.dumps(data), encoding="utf-8")
    view = client.get(f"/api/clips/{clip_id}/edit").json()
    assert [m["thumb_url"] for m in view["memes"]["available"][1:5]] == [None] * 4
    for meme_id in ("out1", "out2", "out3", "out4", "nope", "..%2F..%2Fx.gif"):
        assert client.get(f"/api/clips/{clip_id}/memes/{meme_id}/file").status_code == 404, meme_id
    # #74: a bad duplicate id entry does not hide a later entry with a usable path.
    r = client.get(f"/api/clips/{clip_id}/memes/dup/file")
    assert r.status_code == 200 and r.content == b"GIF89a"


def test_clip_files_are_never_cached_by_the_browser(client, core, saas_db, made):
    from saas.jobs import storage

    clip_id, h, eng = made
    kinds = ("video", "download", "thumbnail")
    before = {k: client.get(f"/api/clips/{clip_id}/{k}") for k in kinds}
    _rerender(client, h, clip_id, {"sfx": {"enabled": False}}, eng)
    after = {k: client.get(f"/api/clips/{clip_id}/{k}") for k in kinds}
    signed = client.get(storage.signed_file_url(clip_id, "video")[0])
    for r in [*before.values(), *after.values(), signed]:
        assert r.status_code == 200 and r.headers["cache-control"] == "private, no-store"
    assert after["video"].content != before["video"].content and signed.content == after["video"].content
    # A numbered version never changes, so it may be cached.
    assert client.get(f"/api/clips/{clip_id}/versions/1/video").headers["cache-control"] == "private, max-age=3600"


# ---- concurrency and live-database migration (#65) ---------------------------------------------------------------

@pytest.mark.parametrize("formats_pair", [(["9:16"], ["9:16"]), (["9:16"], ["1:1"])],
                         ids=["same-format", "disjoint-formats"])
def test_two_concurrent_renders_queue_one_and_refuse_the_other(core, tmp_path, monkeypatch, formats_pair):
    """#65: two saves that both pass the active check race to insert; exactly one queues and reserves credits."""
    import threading
    from pathlib import Path

    from sqlalchemy.orm import sessionmaker

    from saas.auth.errors import ApiError
    from saas.billing import catalog, ledger
    from saas.common import utcnow
    from saas.db import Base, _make_engine
    from saas.jobs import editor
    from saas.models.core import User
    from saas.models.jobs import Clip, Job

    settings = core
    eng = _make_engine(f"sqlite:///{(tmp_path / 'race.db').as_posix()}")
    Base.metadata.create_all(eng)
    factory = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
    db = factory()
    try:
        catalog.seed_catalog(db, Path(__file__).with_name("core_catalog.json"))
        db.commit()
        u = User(email="race@example.com", email_canonical="race@example.com", email_verified_at=utcnow(),
                 status="active", plan_slug="pro", referral_code="race1", flags={}, signup_risk={})
        db.add(u)
        db.flush()
        data = Path(settings.data_dir)
        data.mkdir(parents=True, exist_ok=True)
        (data / "race_source.mp4").write_bytes(b"x")
        (data / "race_manifest.json").write_text("{}", encoding="utf-8")
        first = Job(user_id=u.id, kind="clip", status="done", source_kind="upload")
        db.add(first)
        db.flush()
        clip = Clip(job_id=first.id, user_id=u.id, idx=0, path="race_clip.mp4", title="Race",
                    manifest_path="race_manifest.json", source_path="race_source.mp4")
        db.add(clip)
        db.flush()
        db.add(Clip(job_id=first.id, user_id=u.id, idx=1, path="race_clip_sq.mp4", title="Race", aspect="1:1",
                    primary_id=clip.id, manifest_path="race_manifest.json", source_path="race_source.mp4"))
        ledger.grant(db, u.id, 10, kind="admin_adjust", idempotency_key="race-seed")
        db.commit()
        uid, cid = u.id, clip.id
    finally:
        db.close()
    try:
        monkeypatch.setattr(settings, "rerender_free_per_clip", 0)
        monkeypatch.setattr(settings, "rerender_credit_cost", 2)
        real = editor._save_groups
        barrier = threading.Barrier(2)
        calls = {}
        calls_lock = threading.Lock()

        def synced_groups(session, user_id):
            # Sync only the pre-insert cap check; #184's post-insert recount also calls this helper.
            tid = threading.get_ident()
            with calls_lock:
                n = calls.get(tid, 0)
                calls[tid] = n + 1
            if n == 0:
                barrier.wait(timeout=10)
            return real(session, user_id)

        monkeypatch.setattr(editor, "_save_groups", synced_groups)
        results = []
        lock = threading.Lock()

        def attempt(formats):
            session = factory()
            try:
                user = session.get(User, uid)
                clip_row = session.get(Clip, cid)
                try:
                    queued = editor.queue_rerenders(session, user, clip_row, {}, formats=formats)
                    out = ("ok", [job.id for _row, job in queued])
                except ApiError as exc:
                    session.rollback()
                    out = ("err", exc.status, exc.code)
                except Exception as exc:  # a race that fails differently should fail the test with its name
                    session.rollback()
                    out = ("exc", type(exc).__name__, str(exc))
                with lock:
                    results.append(out)
            finally:
                session.close()

        threads = [threading.Thread(target=attempt, args=(formats,)) for formats in formats_pair]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        assert not any(t.is_alive() for t in threads)
        assert len(results) == 2, results
        ok = [r for r in results if r[0] == "ok"]
        refused = [r for r in results if r[0] == "err"]
        assert len(ok) == 1 and len(ok[0][1]) == 1, results
        assert len(refused) == 1 and refused[0][1:] == (409, "rerender_in_progress"), results
        check = factory()
        try:
            assert check.query(Job).filter(Job.kind == "rerender", Job.user_id == uid).count() == 1
            assert ledger.balance(check, uid) == 8  # one 2-credit hold; the refused save reserved nothing
        finally:
            check.close()
    finally:
        eng.dispose()


def test_two_concurrent_renders_for_different_clips_respect_the_account_cap(core, tmp_path, monkeypatch):
    """#184: two saves for different clips that both pass the cap pre-check race to insert; one rolls back."""
    import threading
    from pathlib import Path

    from sqlalchemy.orm import sessionmaker

    from saas.auth.errors import ApiError
    from saas.billing import catalog, ledger
    from saas.common import utcnow
    from saas.db import Base, _make_engine
    from saas.jobs import editor
    from saas.models.core import User
    from saas.models.jobs import Clip, Job

    settings = core
    eng = _make_engine(f"sqlite:///{(tmp_path / 'race_cap.db').as_posix()}")
    Base.metadata.create_all(eng)
    factory = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
    db = factory()
    try:
        catalog.seed_catalog(db, Path(__file__).with_name("core_catalog.json"))
        db.commit()
        u = User(email="racecap@example.com", email_canonical="racecap@example.com", email_verified_at=utcnow(),
                 status="active", plan_slug="pro", referral_code="racecap1", flags={}, signup_risk={})
        db.add(u)
        db.flush()
        data = Path(settings.data_dir)
        data.mkdir(parents=True, exist_ok=True)
        for tag in ("a", "b"):
            (data / f"race_source_{tag}.mp4").write_bytes(b"x")
        (data / "race_manifest.json").write_text("{}", encoding="utf-8")
        first = Job(user_id=u.id, kind="clip", status="done", source_kind="upload")
        db.add(first)
        db.flush()
        target_ids = []
        for idx, tag in enumerate(("a", "b")):
            clip = Clip(job_id=first.id, user_id=u.id, idx=idx, path=f"race_clip_{tag}.mp4", title="Race",
                        manifest_path="race_manifest.json", source_path=f"race_source_{tag}.mp4")
            db.add(clip)
            db.flush()
            target_ids.append(clip.id)
        # Two other edits are already rendering: the account is one below MAX_ACTIVE_PER_USER.
        for n in range(editor.MAX_ACTIVE_PER_USER - 1):
            db.add(Job(user_id=u.id, kind="rerender", clip_id=f"ghost{n}", status="queued", stage="queued",
                       source_kind="clip", options={"group": f"group-{n}"}))
        ledger.grant(db, u.id, 10, kind="admin_adjust", idempotency_key="race-cap-seed")
        db.commit()
        uid = u.id
    finally:
        db.close()
    try:
        monkeypatch.setattr(settings, "rerender_free_per_clip", 0)
        monkeypatch.setattr(settings, "rerender_credit_cost", 2)
        real = editor._save_groups
        barrier = threading.Barrier(2)
        callers = {}
        calls_lock = threading.Lock()

        def synced_groups(session, user_id):
            tid = threading.get_ident()
            with calls_lock:
                n = callers.get(tid, 0)
                callers[tid] = n + 1
            if n == 0:
                barrier.wait(timeout=10)  # both pass the pre-insert check before either inserts
            return real(session, user_id)

        monkeypatch.setattr(editor, "_save_groups", synced_groups)
        results = []
        lock = threading.Lock()

        def attempt(cid):
            session = factory()
            try:
                user = session.get(User, uid)
                clip_row = session.get(Clip, cid)
                try:
                    queued = editor.queue_rerenders(session, user, clip_row, {}, formats=["9:16"])
                    out = ("ok", [job.id for _row, job in queued])
                except ApiError as exc:
                    session.rollback()
                    out = ("err", exc.status, exc.code)
                except Exception as exc:
                    session.rollback()
                    out = ("exc", type(exc).__name__, str(exc))
                with lock:
                    results.append(out)
            finally:
                session.close()

        threads = [threading.Thread(target=attempt, args=(cid,)) for cid in target_ids]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        assert not any(t.is_alive() for t in threads)
        assert len(results) == 2, results
        ok = [r for r in results if r[0] == "ok"]
        refused = [r for r in results if r[0] == "err"]
        assert len(ok) == 1 and len(ok[0][1]) == 1, results
        assert len(refused) == 1 and refused[0][1:] == (429, "too_many_rerenders"), results
        check = factory()
        try:
            active = check.query(Job).filter(Job.kind == "rerender", Job.user_id == uid,
                                             Job.status.in_(editor.ACTIVE_STATUSES)).all()
            groups = {str((j.options or {}).get("group") or j.clip_id) for j in active}
            assert len(groups) <= editor.MAX_ACTIVE_PER_USER, groups
            assert check.query(Job).filter(Job.kind == "rerender", Job.user_id == uid,
                                          Job.clip_id.in_(target_ids)).count() == 1
            assert ledger.balance(check, uid) == 8  # one 2-credit hold; the rolled-back save reserved nothing
        finally:
            check.close()
    finally:
        eng.dispose()


def test_existing_database_gains_the_active_rerender_index(tmp_path):
    from sqlalchemy import inspect, text
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session

    from saas import models  # noqa: F401
    from saas.common import utcnow
    from saas.db import Base, _make_engine, add_missing_indexes
    from saas.models.core import User
    from saas.models.jobs import Job

    eng = _make_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    Base.metadata.create_all(eng)
    with eng.begin() as conn:
        conn.execute(text('DROP INDEX "uq_jobs_active_rerender"'))
    assert "uq_jobs_active_rerender" not in {ix["name"] for ix in inspect(eng).get_indexes("jobs")}
    assert add_missing_indexes(eng) == ["uq_jobs_active_rerender"]
    assert "uq_jobs_active_rerender" in {ix["name"] for ix in inspect(eng).get_indexes("jobs")}
    # Recreated partial, with its predicate compiled into the DDL: a finished save never blocks the next one, NULL
    # sibling formats don't collide, and a second active save for the same clip group does.
    with Session(eng) as db:
        u = User(email="old@example.com", email_canonical="old@example.com", email_verified_at=utcnow(),
                 status="active", plan_slug="pro", referral_code="old1", flags={}, signup_risk={})
        db.add(u)
        db.flush()
        db.add(Job(user_id=u.id, kind="rerender", clip_id="c1", status="done", source_kind="clip",
                   rerender_claim="group1"))
        db.add(Job(user_id=u.id, kind="rerender", clip_id="c1", status="queued", source_kind="clip",
                   rerender_claim="group1"))
        db.add(Job(user_id=u.id, kind="rerender", clip_id="c2", status="queued", source_kind="clip"))
        db.commit()
        db.add(Job(user_id=u.id, kind="rerender", clip_id="c2", status="queued", source_kind="clip",
                   rerender_claim="group1"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
    eng.dispose()
