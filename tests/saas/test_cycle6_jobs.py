"""Cycle-6 jobs fixes: #213 parallel no-length uploads stay within quota, #215 zero headroom is
refused before reading, #214 chunked create_session sees in-flight single uploads, #216 the orphan
sweep never deletes an active single-request stream temp."""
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


def test_parallel_no_length_uploads_never_exceed_quota(client, core, saas_db, monkeypatch):
    """#213: three parallel no-length uploads near quota cannot all commit past quota."""
    import anyio

    from saas.auth.errors import ApiError
    from saas.jobs import chunked, uploads

    u = make_user(saas_db, "c6par@example.com", plan="pro")
    _held_upload(saas_db, u.id, 1_000_000)
    monkeypatch.setattr(core, "max_upload_mb", 1)  # cap 1 MiB
    monkeypatch.setattr(core, "upload_quota_gb", 3 / 1024)  # 3 MiB quota, 1,000,000 B already held
    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: 100 * chunked.GiB)
    quota = 3_145_728
    assert int(core.upload_quota_gb * GiB) == quota
    data = MP4 + b"\x00" * (980_000 - len(MP4))
    assert len(data) == 980_000
    body = _mp_body(data)
    release = anyio.Event()
    seen = {"arrived": 0, "refused": 0, "accepted": []}

    async def gated_inspect(path, original):
        seen["arrived"] += 1
        await release.wait()
        return "mp4", dict(INFO)

    monkeypatch.setattr(uploads, "inspect", gated_inspect)

    async def scenario():
        async def one():
            req = _StreamRequest(body, content_length=None)
            try:
                up = await uploads.receive(req, saas_db, u)
            except ApiError as exc:
                assert (exc.status, exc.code) == (413, "upload_quota"), (exc.status, exc.code)
                seen["refused"] += 1
            else:
                seen["accepted"].append(up.size_bytes)

        async with anyio.create_task_group() as tg:
            for _ in range(3):
                tg.start_soon(one)
            for _ in range(2000):
                if seen["arrived"] + seen["refused"] >= 3:
                    break
                await anyio.sleep(0.01)
            assert seen["arrived"] + seen["refused"] >= 3, seen
            release.set()

    anyio.run(scenario)
    total = 1_000_000 + sum(seen["accepted"])
    assert seen["refused"] == 1 and len(seen["accepted"]) == 2, seen
    assert total <= quota, f"accepted {total} bytes over the {quota} quota: {seen}"
    assert chunked.quota_used(saas_db, u.id) <= quota
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes
    assert u.id not in uploads._inflight_quota


def test_no_length_upload_with_zero_headroom_is_refused_before_reading(client, core, saas_db, monkeypatch):
    """#215: held == quota refuses a no-length upload before reading any body."""
    import anyio

    from saas.auth.errors import ApiError
    from saas.jobs import chunked, storage, uploads

    u = make_user(saas_db, "c6zero@example.com", plan="pro")
    quota = 3_145_728
    _held_upload(saas_db, u.id, quota)
    monkeypatch.setattr(core, "max_upload_mb", 2)
    monkeypatch.setattr(core, "upload_quota_gb", quota / GiB)
    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: 100 * chunked.GiB)
    req = _StreamRequest(_mp_body(MP4[:300_000]), content_length=None)
    with pytest.raises(ApiError) as exc:
        anyio.run(uploads.receive, req, saas_db, u)
    assert (exc.value.status, exc.value.code) == (413, "upload_quota")
    assert not req.opened and req.consumed == 0, "zero headroom must refuse before reading the body"
    assert list(storage.uploads_dir(u.id).glob("*.part")) == []
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes
    assert u.id not in uploads._inflight_quota


def test_chunked_create_session_counts_inflight_single_upload(client, core, saas_db, monkeypatch):
    """#214: create_session sees a single upload parked in inspect and cannot over-commit the shared quota."""
    import anyio

    from saas.auth.errors import ApiError
    from saas.jobs import chunked, uploads

    u = make_user(saas_db, "c6mix@example.com", plan="pro")
    _held_upload(saas_db, u.id, 1_000_000)
    monkeypatch.setattr(core, "max_upload_mb", 2)  # cap 2 MiB
    monkeypatch.setattr(core, "upload_quota_gb", 3 / 1024)  # 3 MiB quota
    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: 100 * chunked.GiB)
    quota = 3_145_728
    body = _mp_body(MP4[:300_000])
    entered = anyio.Event()
    release = anyio.Event()
    seen = {}

    async def gated_inspect(path, original):
        seen["inflight"] = uploads._inflight_bytes.get(u.id)
        entered.set()
        await release.wait()
        return "mp4", dict(INFO)

    monkeypatch.setattr(uploads, "inspect", gated_inspect)

    async def scenario():
        async def single():
            seen["up"] = await uploads.receive(_StreamRequest(body, content_length=None), saas_db, u)

        async with anyio.create_task_group() as tg:
            tg.start_soon(single)
            await entered.wait()
            assert seen["inflight"] == 2 * MiB
            try:
                seen["session"] = chunked.create_session(saas_db, u, chunked.SessionIn(name="big.mp4", size=2_000_000))
            except ApiError as exc:
                seen["error"] = exc
            release.set()

    anyio.run(scenario)
    err = seen.get("error")
    assert err is not None and (err.status, err.code) == (413, "upload_quota"), seen
    assert "session" not in seen
    assert seen["up"].size_bytes == 300_000
    assert chunked.quota_used(saas_db, u.id) == 1_300_000 <= quota
    assert u.id not in uploads._inflight and u.id not in uploads._inflight_bytes
    assert u.id not in uploads._inflight_quota


def test_sweep_orphan_parts_skips_active_stream_temp(client, core, saas_db, monkeypatch):
    """#216: an old-looking temp still streaming in this process is never swept on age."""
    import anyio

    from saas.jobs import chunked, storage, uploads

    u = make_user(saas_db, "c6sweep@example.com", plan="pro")
    monkeypatch.setattr(core, "max_upload_mb", 1)
    monkeypatch.setattr(chunked, "free_disk_bytes", lambda: 100 * chunked.GiB)

    async def quick_inspect(path, original):
        return "mp4", dict(INFO)

    monkeypatch.setattr(uploads, "inspect", quick_inspect)
    body = _mp_body(MP4[:100_000])
    started = anyio.Event()
    release = anyio.Event()
    seen = {}

    class Slow(_StreamRequest):
        async def stream(self):
            self.opened = True
            started.set()
            await release.wait()
            for i in range(0, len(self._body), 64 * 1024):
                c = self._body[i:i + 64 * 1024]
                self.consumed += len(c)
                yield c

    async def scenario():
        async def run():
            seen["upload"] = await uploads.receive(Slow(body, content_length=None), saas_db, u)

        async with anyio.create_task_group() as tg:
            tg.start_soon(run)
            await started.wait()
            folder = storage.uploads_dir(u.id)
            tmp = None
            for _ in range(200):
                parts = list(folder.glob(".*.part"))
                if parts:
                    tmp = parts[0]
                    break
                await anyio.sleep(0.01)
            assert tmp is not None
            seen["registered"] = tmp in uploads._active_temps
            old = time.time() - 7 * 3600
            os.utime(tmp, (old, old))
            seen["swept"] = uploads.sweep_orphan_parts(saas_db, u.id)
            seen["alive"] = tmp.is_file()
            seen["tmp"] = tmp
            release.set()

    anyio.run(scenario)
    assert seen["registered"], "stream_file registers its active temp"
    assert seen["swept"] == 0 and seen["alive"], "an active stream temp is never swept on age"
    assert seen["upload"].size_bytes == 100_000
    assert seen["tmp"] not in uploads._active_temps

    # Direct guard check (independent of OS file-lock behaviour): active paths skip, released ones sweep.
    folder = storage.uploads_dir(u.id)
    folder.mkdir(parents=True, exist_ok=True)
    stale = folder / f".{'a' * 32}.part"
    stale.write_bytes(b"x")
    os.utime(stale, (time.time() - 7 * 3600,) * 2)
    uploads._active_temps.add(stale)
    try:
        assert uploads.sweep_orphan_parts(saas_db, u.id) == 0
        chunked.cleanup_abandoned(saas_db)
        assert stale.is_file(), "the hourly sweep skips an active stream temp too"
    finally:
        uploads._active_temps.discard(stale)
    assert uploads.sweep_orphan_parts(saas_db, u.id) == 1
    assert not stale.exists()
