"""The editor across a clip's formats, and editing by transcript, against the rerender seam (MockEngine).

Every format of a clip opens in the editor and shows the same edit; saving renders every format from that one spec,
each billed exactly as any re-render is (its own free re-renders, then the credit cost), all queued or none. One save
counts once against the per-account limit on edits rendering, and a format rendering blocks a second save of any of
them. The edit view carries the transcript the page cuts by, and the clean excerpt the preview plays.
"""
from __future__ import annotations

import pytest

from core_fixtures import core, csrf, login, make_user  # noqa: F401
from test_jobs_lifecycle import URL, sources, worker  # noqa: F401

FRAMES = ["9:16", "1:1", "16:9"]


@pytest.fixture()
def made(client, core, saas_db, sources):
    """A Pro user with 20 credits and one finished clip in three frames: (clip view, headers, engine)."""
    from saas.jobs.engine import MockEngine

    make_user(saas_db, "frames@example.com", plan="pro", credits=20)
    h = login(client, "frames@example.com")
    r = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 1, "aspect": FRAMES}}, headers=h)
    assert r.status_code == 201, r.text
    eng = MockEngine()
    worker(eng).run_one()
    clip = client.get(f"/api/jobs/{r.json()['id']}").json()["clips"][0]
    assert [f["aspect"] for f in clip["formats"]] == FRAMES
    return clip, h, eng


def _run_all(eng):
    w = worker(eng)
    done = []
    while (job_id := w.run_one()) is not None:
        done.append(job_id)
    return done


def test_every_format_opens_with_the_same_edit_its_transcript_and_a_clean_preview(client, core, saas_db, made):
    clip, _h, _eng = made
    first, square, wide = (f["clip_id"] for f in clip["formats"])
    view = client.get(f"/api/clips/{square}/edit").json()
    assert view["aspect"] == "1:1" and view["clip_id"] == square
    assert [(f["aspect"], f["opened"], f["in_step"]) for f in view["formats"]] == \
        [("9:16", False, True), ("1:1", True, True), ("16:9", False, True)]
    assert view["formats"][0]["clip_id"] == first and view["formats"][2]["clip_id"] == wide
    t = view["transcript"]
    # Every word of the excerpt, numbered: a sentence before the cut, the cut's four words, a sentence after.
    assert [w["text"] for w in t["words"]][3:9] == ["tried.", "this", "is", "the", "moment", "And"]
    assert t["cut"] == [[4, 7]] and t["sentences"] == [[0, 3], [4, 7], [8, 11]]
    assert [w["i"] for w in t["words"][4:8]] == [0, 1, 2, 3] and t["words"][0]["i"] is None
    assert t["timed"] is True and t["speed"] == 1.0 and t["gap_s"] == 0.12 and t["max_s"] == 60.0
    assert view["caption_style"] == "bold" and view["caption_styles"][0] == "bold" and len(view["caption_styles"]) == 6
    assert view["preview"]["url"] == f"/api/clips/{square}/edit/source"
    assert client.get(f"/api/clips/{first}/edit").json()["spec"] == view["spec"] == {}
    src = client.get(view["preview"]["url"])
    assert src.status_code == 200 and src.headers["content-type"] == "video/mp4"
    assert src.headers["cache-control"] == "private, max-age=3600"


def test_the_source_and_every_format_are_the_owners_alone(client, core, saas_db, made):
    clip, _h, _eng = made
    make_user(saas_db, "nosy2@example.com", plan="pro", credits=20)
    login(client, "nosy2@example.com")
    for f in clip["formats"]:
        assert client.get(f"/api/clips/{f['clip_id']}/edit/source").status_code == 404
        assert client.get(f"/api/clips/{f['clip_id']}/edit").status_code == 404


def test_a_save_renders_every_format_from_the_same_edit(client, core, saas_db, made):
    from saas.models.jobs import Clip

    clip, h, eng = made
    square = clip["formats"][1]["clip_id"]
    spec = {"cut": {"keep": [[3, 7]]}, "captions": {"style": "karaoke"}}
    r = client.post(f"/api/clips/{square}/render", json={"spec": spec}, headers=h)
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["clip_id"] == square and [f["aspect"] for f in body["formats"]] == FRAMES
    assert all(f["funding"] == "included" for f in body["formats"])
    assert len(_run_all(eng)) == 3
    # The first format renders on its own canvas; each other one gets its frame. One spec for all.
    assert [(r_["aspect"], r_["spec"]) for r_ in eng.rerenders] == \
        [(None, {**spec, "watermark_text": ""}), ("1:1", {**spec, "watermark_text": ""}),
         ("16:9", {**spec, "watermark_text": ""})]
    saas_db.expire_all()
    rows = [saas_db.get(Clip, f["clip_id"]) for f in clip["formats"]]
    assert [row.version for row in rows] == [2, 2, 2] and all(row.spec == spec for row in rows)
    assert rows[0].path.endswith("_v2.mp4") and rows[1].path.endswith("_1x1_v2.mp4")
    assert rows[2].path.endswith("_16x9_v2.mp4")
    view = client.get(f"/api/clips/{square}/edit").json()
    assert view["spec"] == spec and all(f["in_step"] for f in view["formats"])


def test_each_format_is_billed_as_its_own_rerender_and_all_or_none_are_queued(client, core, saas_db, made,
                                                                             monkeypatch):
    from saas.billing import ledger
    from saas.models.core import User
    from saas.models.jobs import Job

    clip, h, eng = made
    first = clip["formats"][0]["clip_id"]
    monkeypatch.setattr(core, "rerender_free_per_clip", 1)
    monkeypatch.setattr(core, "rerender_credit_cost", 2)
    user = saas_db.query(User).filter_by(email="frames@example.com").one()
    start = ledger.balance(saas_db, user.id)
    # Inside the free re-renders: every format included.
    r = client.post(f"/api/clips/{first}/render", json={"spec": {}}, headers=h)
    assert [f["credits_reserved"] for f in r.json()["formats"]] == [0, 0, 0]
    _run_all(eng)
    view = client.get(f"/api/clips/{first}/edit").json()
    assert view["limits"]["save_cost"] == 6 and [f["cost"] for f in view["formats"]] == [2, 2, 2]
    # Past them: each format reserves the credit cost, charged when it renders.
    r = client.post(f"/api/clips/{first}/render", json={"spec": {"sfx": {"enabled": False}}}, headers=h)
    assert [f["funding"] for f in r.json()["formats"]] == ["credits"] * 3
    saas_db.expire_all()
    assert ledger.balance(saas_db, user.id) == start - 6
    _run_all(eng)
    saas_db.expire_all()
    assert ledger.balance(saas_db, user.id) == start - 6
    # A balance that covers one format but not all three queues none of them.
    ledger.debit(saas_db, user.id, ledger.balance(saas_db, user.id) - 3, kind="admin_adjust", idempotency_key="trim")
    saas_db.commit()
    jobs_before = saas_db.query(Job).count()
    r = client.post(f"/api/clips/{first}/render", json={"spec": {}}, headers=h)
    assert r.status_code == 402 and r.json()["error"] == "insufficient_credits"
    assert r.json()["needed"] == 6 and r.json()["balance"] == 3
    saas_db.expire_all()
    assert saas_db.query(Job).count() == jobs_before and ledger.balance(saas_db, user.id) == 3


def test_a_failed_format_releases_its_credit_and_shows_out_of_step(client, core, saas_db, made, monkeypatch):
    from saas.billing import ledger
    from saas.jobs.engine import EngineError, MockEngine
    from saas.models.core import User

    clip, h, eng = made
    first = clip["formats"][0]["clip_id"]
    monkeypatch.setattr(core, "rerender_free_per_clip", 0)
    monkeypatch.setattr(core, "rerender_credit_cost", 1)
    user = saas_db.query(User).filter_by(email="frames@example.com").one()
    start = ledger.balance(saas_db, user.id)
    client.post(f"/api/clips/{first}/render", json={"spec": {"hook": {"text": "New"}}}, headers=h)
    w = worker(eng)
    w.run_one()
    worker(MockEngine(rerender_fail_with=EngineError("render_failed", "ffmpeg said no"))).run_one()
    w.run_one()
    saas_db.expire_all()
    assert ledger.balance(saas_db, user.id) == start - 2, "the failed format's credit comes back"
    view = client.get(f"/api/clips/{first}/edit").json()
    assert [(f["aspect"], f["in_step"], f["last_failed"]) for f in view["formats"]] == \
        [("9:16", True, False), ("1:1", False, True), ("16:9", True, False)]
    # Rendering only the format that failed.
    r = client.post(f"/api/clips/{first}/render", json={"spec": {"hook": {"text": "New"}}, "formats": ["1:1"]},
                    headers=h)
    assert r.status_code == 202 and [f["aspect"] for f in r.json()["formats"]] == ["1:1"]
    assert client.post(f"/api/clips/{first}/render", json={"spec": {}, "formats": ["3:2"]}, headers=h).status_code \
        in (400, 409)


def test_one_save_counts_once_and_blocks_every_format_until_done(client, core, saas_db, sources, monkeypatch):
    from saas.jobs import editor
    from saas.jobs.engine import MockEngine

    make_user(saas_db, "busy@example.com", plan="pro", credits=40)
    h = login(client, "busy@example.com")
    r = client.post("/api/jobs", json={"source_url": URL, "options": {"clips": 3, "aspect": FRAMES}}, headers=h)
    worker(MockEngine()).run_one()
    clips = client.get(f"/api/jobs/{r.json()['id']}").json()["clips"]
    assert len(clips) == 3
    monkeypatch.setattr(editor, "MAX_ACTIVE_PER_USER", 2)
    one = client.post(f"/api/clips/{clips[0]['id']}/render", json={"spec": {}}, headers=h)
    assert one.status_code == 202 and len(one.json()["formats"]) == 3
    # Any format of a clip already rendering is refused.
    sibling = clips[0]["formats"][2]["clip_id"]
    assert client.post(f"/api/clips/{sibling}/render", json={"spec": {}}, headers=h).json()["error"] == \
        "rerender_in_progress"
    # Three formats rendering are one edit, so a second clip's save still goes.
    assert client.post(f"/api/clips/{clips[1]['id']}/render", json={"spec": {}}, headers=h).status_code == 202
    assert client.post(f"/api/clips/{clips[2]['id']}/render", json={"spec": {}}, headers=h).json()["error"] == \
        "too_many_rerenders"


def test_a_cut_needs_a_transcript(client, core, saas_db, made):
    from saas.jobs import storage
    from saas.models.jobs import Clip

    clip, h, _eng = made
    first = clip["formats"][0]["clip_id"]
    manifest = storage.resolve(saas_db.get(Clip, first).manifest_path)
    import json

    doc = json.loads(manifest.read_text(encoding="utf-8"))
    manifest.write_text(json.dumps({**doc, "words": []}), encoding="utf-8")
    assert client.get(f"/api/clips/{first}/edit").json()["transcript"] is None
    r = client.post(f"/api/clips/{first}/render", json={"spec": {"cut": {"keep": [[0, 1]]}}}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "invalid_spec"


def test_the_preview_gets_the_clips_cutaways_and_only_from_its_own_folder(client, core, saas_db, made):
    import json

    from saas.jobs import storage
    from saas.models.jobs import Clip

    clip, _h, _eng = made
    first, square = clip["formats"][0]["clip_id"], clip["formats"][1]["clip_id"]
    manifest = storage.resolve(saas_db.get(Clip, first).manifest_path)
    assets = manifest.with_name(manifest.name.replace("_manifest.json", "_assets"))
    (assets / "broll_0.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    doc["edit"]["cutaways"] = [{"at": 3.5, "seconds": 2.0, "query": "car", "clip": {"path": f"{assets.name}/broll_0.mp4"}},
                               {"at": 9.0, "seconds": 2.0, "query": "escape", "clip": {"path": "../../secret.mp4"}}]
    manifest.write_text(json.dumps(doc), encoding="utf-8")
    view = client.get(f"/api/clips/{square}/edit").json()
    assert view["preview"]["broll"] == [{"at": 3.5, "seconds": 2.0, "url": f"/api/clips/{square}/edit/broll/0"}]
    r = client.get(f"/api/clips/{square}/edit/broll/0")
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
    assert client.get(f"/api/clips/{square}/edit/broll/1").status_code == 404, "never outside the clip's folder"
    assert client.get(f"/api/clips/{square}/edit/broll/7").status_code == 404


def test_when_the_first_format_fails_the_others_edit_is_the_one_shown_and_retried(client, core, saas_db, made):
    from saas.jobs.engine import EngineError, MockEngine

    clip, h, eng = made
    first = clip["formats"][0]["clip_id"]
    spec = {"hook": {"text": "Newer"}}
    client.post(f"/api/clips/{first}/render", json={"spec": spec}, headers=h)
    worker(MockEngine(rerender_fail_with=EngineError("render_failed", "ffmpeg said no"))).run_one()
    w = worker(eng)
    w.run_one()
    w.run_one()
    view = client.get(f"/api/clips/{first}/edit").json()
    # The newest render is what was asked for last: the page edits from it, and only the first format is behind.
    assert view["spec"] == spec
    assert [(f["aspect"], f["in_step"], f["last_failed"]) for f in view["formats"]] == \
        [("9:16", False, True), ("1:1", True, False), ("16:9", True, False)]


def test_the_preview_plays_the_bundles_light_copy_when_it_has_one(client, core, saas_db, made):
    import json

    from saas.jobs import storage
    from saas.models.jobs import Clip

    clip, _h, _eng = made
    first = clip["formats"][0]["clip_id"]
    manifest = storage.resolve(saas_db.get(Clip, first).manifest_path)
    assets = manifest.with_name(manifest.name.replace("_manifest.json", "_assets"))
    light = b"\x00\x00\x00\x18ftypmp42" + b"light" * 40
    (assets / "preview.mp4").write_bytes(light)
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    manifest.write_text(json.dumps({**doc, "preview": f"{assets.name}/preview.mp4"}), encoding="utf-8")
    assert client.get(f"/api/clips/{first}/edit/source").content == light
    manifest.write_text(json.dumps({**doc, "preview": "../elsewhere.mp4"}), encoding="utf-8")
    assert client.get(f"/api/clips/{first}/edit/source").content != light, "never a file outside the clip's folder"
