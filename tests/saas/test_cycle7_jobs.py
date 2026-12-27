"""Cycle-7 jobs lane fixes: #228 create_session reserves its declared bytes across the check->commit
window so receive() sees them, #229 every streamed upload is capped at the clamped quota headroom
(held==0 included), #230 the cross-process `.part` sweep waits out the longest legal stream deadline."""
from __future__ import annotations

import os
import time

import pytest

from core_fixtures import core, csrf, login, make_user  # noqa: F401
from test_jobs_uploads import MP4, _StreamRequest, _mp_body

MiB = 1024 * 1024
GiB = 1024 * MiB
INFO = {"duration_s": 100.0, "format_name": "mov,mp4,m4a,3gp,3g2,mj2", "width": 1920, "height": 1080,
        "has_video": True, "has_audio": True}


def _held_upload(db, user_id: str, size: int):
    from saas.models.jobs import Upload

    row = Upload(user_id=user_id, original_name="pre.mp4", path=f"{user_id}/uploads/pre.mp4", size_bytes=size)
    db.add(row)
    db.commit()
    return row


def test_create_session_reserves_bytes_across_check_commit_window(client, core, saas_db, monkeypatch):
    """#228: a streamed receive() arriving inside create_session's check->commit window sees the session's
    declared bytes reserved in the shared registries, so at most one side wins the quota headroom."""
    import anyio

    from saas.auth.errors import ApiError
    from saas.jobs import chunked, uploads

    u = make_user(saas_db, "c7race@example.com", plan="pro")
    _held_upload(saas_db, u.id, 1_000_000)
    monkeypatch.setattr(core, "max_upload_mb", 2)  # request cap 2 MiB
    monkeypatch.setattr(core, "upload_quota_gb", 3 / 1024)  # 3 MiB quota
    quota = 3_145_728
    assert int(core.upload_quota_gb * GiB) == quota
    data = MP4 + b"\x00" * (1_500_000 - len(MP4))
    assert len(data) == 1_500_000
    body = _mp_body(data)
    seen = {}
    fired = {"n": 0}

    async def quick_inspect(path, original):
        return "mp4", dict(INFO)

    monkeypatch.setattr(uploads, "inspect", quick_inspect)
    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: 100 * GiB)
    real_utcnow = chunked.utcnow

    def gated_utcnow():
        # Fires after create_session's checks and (when fixed) its reservation, before the insert/flush;
        # the concurrent streamed receive() runs here against the same DB session (no pending row yet).
        if fired["n"] == 0:
            fired["n"] = 1
            try:
                seen["upload"] = anyio.run(uploads.receive, _StreamRequest(body, content_length=None), saas_db, u)
                seen["receive_refused"] = False
            except ApiError as exc:
                seen["receive_error"] = exc
                seen["receive_refused"] = True
        return real_utcnow()

    monkeypatch.setattr(chunked, "utcnow", gated_utcnow)

    try:
        chunked.create_session(saas_db, u, chunked.SessionIn(name="big.mp4", size=1_500_000))
        seen["create_refused"] = False
    except ApiError as exc:
        seen["create_error"] = exc
        seen["create_refused"] = True

    assert fired["n"] == 1, "the gate fired inside create_session's window"
    assert seen["receive_refused"] != seen["create_refused"], f"exactly one side must lose the headroom: {seen}"
    loser = seen.get("receive_error") if seen["receive_refused"] else seen.get("create_error")
    assert (loser.status, loser.code) == (413, "upload_quota")
    assert chunked.quota_used(saas_db, u.id) <= quota
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes
    assert u.id not in uploads._inflight_quota


def test_create_session_releases_reservation_on_failure_and_reuse(client, core, saas_db, monkeypatch):
    """#228: the reservation is released on a failed commit path and never taken (or leaked) on reuse."""
    from saas.jobs import chunked, uploads

    u = make_user(saas_db, "c7rel@example.com", plan="pro")
    monkeypatch.setattr(core, "max_upload_mb", 2)
    monkeypatch.setattr(core, "upload_quota_gb", 10.0)
    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: 100 * GiB)
    real_data_path = chunked.data_path

    def boom(s):
        raise OSError("disk hiccup")

    monkeypatch.setattr(chunked, "data_path", boom)
    with pytest.raises(OSError):
        chunked.create_session(saas_db, u, chunked.SessionIn(name="fail.mp4", size=1_000_000))
    saas_db.rollback()
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes
    assert u.id not in uploads._inflight_quota

    monkeypatch.setattr(chunked, "data_path", real_data_path)
    first = chunked.create_session(saas_db, u, chunked.SessionIn(name="same.mp4", size=1_000_000))
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes
    assert u.id not in uploads._inflight_quota
    again = chunked.create_session(saas_db, u, chunked.SessionIn(name="same.mp4", size=1_000_000))
    assert again.id == first.id, "the empty session is reused, not duplicated"
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes
    assert u.id not in uploads._inflight_quota


def test_streamed_upload_clamps_stream_to_quota_when_held_is_zero(client, core, saas_db, monkeypatch):
    """#229: quota < cap with held==0 aborts the stream around quota instead of reading the full cap."""
    import anyio

    from saas.auth.errors import ApiError
    from saas.jobs import chunked, uploads

    u = make_user(saas_db, "c7clamp@example.com", plan="pro")
    quota = MiB
    monkeypatch.setattr(core, "max_upload_mb", 2)  # cap 2 MiB > quota 1 MiB
    monkeypatch.setattr(core, "upload_quota_gb", quota / GiB)
    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: 100 * GiB)
    data = MP4 + b"\x00" * (1_500_000 - len(MP4))
    body = _mp_body(data)
    assert len(body) > quota + 200_000
    req = _StreamRequest(body, content_length=None)
    with pytest.raises(ApiError) as exc:
        anyio.run(uploads.receive, req, saas_db, u)
    assert (exc.value.status, exc.value.code) == (413, "upload_quota")
    assert req.opened and req.consumed < len(body), "the stream is cut at the quota headroom, not read whole"
    assert req.consumed <= quota + 64 * 1024 + 1024, "the read stops within one body chunk of the clamped cap"
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes
    assert u.id not in uploads._inflight_quota


def test_part_sweep_age_outlasts_max_stream_deadline(client, core):
    """#230: the sweep threshold is at least the longest legal single-upload stream deadline."""
    from saas.jobs import uploads

    assert uploads.stream_deadline_s(95 * MiB) < 6 * 3600
    assert uploads.part_sweep_age_s(95 * MiB) == 6 * 3600, "prod 95 MB cap keeps the 6h window"
    deadline_2g = uploads.stream_deadline_s(2048 * MiB)
    assert deadline_2g > 6 * 3600
    age_2g = uploads.part_sweep_age_s(2048 * MiB)
    assert age_2g == deadline_2g + uploads.PART_SWEEP_MARGIN_S and age_2g > deadline_2g


def test_cleanup_abandoned_waits_out_a_live_large_cap_stream_temp(client, core, saas_db, monkeypatch):
    """#230: with a cap whose deadline exceeds 6h, a 7h-old temp is not swept (a live stream could own it);
    a temp past the derived threshold is."""
    from saas.jobs import chunked, storage, uploads

    u = make_user(saas_db, "c7sweepbig@example.com", plan="pro")
    monkeypatch.setattr(core, "max_upload_mb", 2048)
    folder = storage.uploads_dir(u.id)
    folder.mkdir(parents=True, exist_ok=True)
    age = uploads.part_sweep_age_s()
    assert age > 6 * 3600
    young = folder / ".0123456789abcdef0123456789abcdef.part"
    young.write_bytes(b"x")
    os.utime(young, (time.time() - 7 * 3600,) * 2)
    out = chunked.cleanup_abandoned(saas_db)
    assert out["orphans"] == 0 and young.is_file(), "7h old is younger than the 2048 MB stream deadline"
    os.utime(young, (time.time() - age - 60,) * 2)
    out = chunked.cleanup_abandoned(saas_db)
    assert out["orphans"] == 1 and not young.exists()


def test_sweep_orphan_parts_uses_the_same_derived_age_as_cleanup_abandoned(client, core, saas_db, monkeypatch):
    """I2/#230: the in-process sweep waits out the configured cap's stream deadline too."""
    from saas.jobs import storage, uploads

    u = make_user(saas_db, "c7sweepderived@example.com", plan="pro")
    monkeypatch.setattr(core, "max_upload_mb", 2048)
    folder = storage.uploads_dir(u.id)
    folder.mkdir(parents=True, exist_ok=True)
    age = uploads.part_sweep_age_s()
    assert age > 6 * 3600
    young = folder / ".0123456789abcdef0123456789abcdef.part"
    young.write_bytes(b"x")
    os.utime(young, (time.time() - 7 * 3600,) * 2)
    assert uploads.sweep_orphan_parts(saas_db, u.id) == 0 and young.is_file()
    os.utime(young, (time.time() - age - 60,) * 2)
    assert uploads.sweep_orphan_parts(saas_db, u.id) == 1 and not young.exists()
