"""Session replay: consent-gated, sampled, bounded, never for bots, never for someone else's page."""
from __future__ import annotations

import gzip
import json
import time

import pytest
from sqlalchemy import func, select

CHROME = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/131.0.0.0 Safari/537.36")
H = {"Origin": "http://testserver", "User-Agent": CHROME}
PV = "p_" + "c" * 24


@pytest.fixture(autouse=True)
def _first_party_analytics_on(monkeypatch):
    """These are the tracker's own tests; the tracker is off by default (SAAS_FIRST_PARTY_ANALYTICS)."""
    from saas.config import settings as s

    monkeypatch.setattr(s, "first_party_analytics", True)


def rr_events(n=3):
    t = int(time.time() * 1000)
    evs = [{"type": 4, "timestamp": t, "data": {"href": "http://testserver/reset/" + "Q" * 30 + "?x=1",
                                                "width": 1, "height": 1}}]
    evs += [{"type": 3, "timestamp": t + i, "data": {"source": 1}} for i in range(1, n)]
    return evs


def chunks(db):
    from saas.models.tracking import ReplayChunk

    return db.execute(select(func.count()).select_from(ReplayChunk)).scalar_one()


def start_page(client, *, ua=CHROME, sig=None):
    body = {"v": 1, "pv": PV, "now": time.time() * 1000, "url": "/", "e": [{"t": "pageview"}]}
    if sig:
        body["sig"] = sig
    return client.post("/api/t", json=body, headers={**H, "User-Agent": ua})


@pytest.fixture()
def settings():
    from saas.config import settings as s

    return s


def test_no_replay_stored_without_consent(client, saas_db):
    # eu_strict + unknown country: consent pending, nothing may be recorded.
    r = client.post(f"/api/t/replay?pv={PV}&seq=0", content=gzip.compress(json.dumps(rr_events()).encode()), headers=H)
    assert r.status_code == 403 and r.json()["error"] == "no_consent"
    assert chunks(saas_db) == 0


def test_replay_needs_consent_on_the_visitor_row_too(client, saas_db, settings, monkeypatch):
    """A forged ds_consent cookie for a visitor the server never saw is not enough."""
    client.cookies.set("ds_consent", "granted.x")
    client.cookies.set("vid", "v_" + "9" * 32)
    r = client.post(f"/api/t/replay?pv={PV}&seq=0", content=json.dumps(rr_events()).encode(), headers=H)
    assert r.status_code in (403, 404) and chunks(saas_db) == 0


def test_replay_stored_with_consent_and_redacted(client, saas_db):
    from saas.models.tracking import PageView, ReplayChunk
    from saas.tracking import replay

    client.post("/api/consent", json={"choice": "granted"}, headers=H)
    start_page(client)
    body = gzip.compress(json.dumps(rr_events(5)).encode())
    r = client.post(f"/api/t/replay?pv={PV}&seq=0", content=body, headers=H)
    assert r.status_code == 202, r.text
    row = saas_db.execute(select(ReplayChunk)).scalar_one()
    assert row.n_events == 5 and saas_db.get(PageView, PV).has_replay
    events = replay.load_events(saas_db, PV)
    assert events[0]["data"]["href"] == "/reset/:token"
    # A retried upload of the same sequence number is not stored twice.
    client.post(f"/api/t/replay?pv={PV}&seq=0", content=body, headers=H)
    assert chunks(saas_db) == 1


def test_uncompressed_final_chunk_accepted(client, saas_db):
    client.post("/api/consent", json={"choice": "granted"}, headers=H)
    start_page(client)
    r = client.post(f"/api/t/replay?pv={PV}&seq=1", content=json.dumps(rr_events()).encode(),
                    headers={**H, "Content-Type": "text/plain"})
    assert r.status_code == 202 and chunks(saas_db) == 1


def test_gzip_bomb_rejected(client, saas_db):
    client.post("/api/consent", json={"choice": "granted"}, headers=H)
    start_page(client)
    bomb = gzip.compress(b"[" + b" " * (20 * 1024 * 1024) + b"]")  # ~20 KB on the wire, 20 MB inflated
    assert len(bomb) < 1024 * 1024
    r = client.post(f"/api/t/replay?pv={PV}&seq=0", content=bomb, headers=H)
    assert r.status_code == 413 and chunks(saas_db) == 0


@pytest.mark.parametrize("payload", [b"not json", b"{}", b"[1,2,3]", json.dumps([{"type": "x"}]).encode()])
def test_malformed_chunks_rejected(client, saas_db, payload):
    client.post("/api/consent", json={"choice": "granted"}, headers=H)
    start_page(client)
    r = client.post(f"/api/t/replay?pv={PV}&seq=0", content=payload, headers=H)
    assert r.status_code == 400 and chunks(saas_db) == 0


def test_deeply_nested_chunk_is_bad_json(client, saas_db):
    """#77: deep JSON inside a replay chunk is a 400, not a RecursionError 500."""
    client.post("/api/consent", json={"choice": "granted"}, headers=H)
    start_page(client)
    r = client.post(f"/api/t/replay?pv={PV}&seq=0",
                    content=gzip.compress(b"[" * 120000 + b"]" * 120000), headers=H)
    assert r.status_code == 400 and r.json()["error"] == "bad_json"
    assert chunks(saas_db) == 0


@pytest.mark.parametrize("payload", [
    b'[{"type":3,"timestamp":Infinity,"data":{}}]',
    b'[{"type":3,"timestamp":NaN,"data":{}}]',
    json.dumps([{"type": 3, "timestamp": 10 ** 30, "data": {}}]).encode(),
    json.dumps([{"type": 3, "timestamp": True, "data": {}}]).encode(),
    json.dumps([{"type": 3, "timestamp": -999999999999, "data": {}}]).encode(),
    json.dumps([{"type": 3, "timestamp": -0.5, "data": {}}]).encode(),
    json.dumps([{"type": 3, "timestamp": 1.9e18, "data": {}}]).encode(),
], ids=["infinity", "nan", "10e30", "bool", "negative", "negative_float", "float_huge"])
def test_bad_timestamps_rejected(client, saas_db, payload):
    """#78: non-finite, bool, negative and out-of-range rrweb timestamps are 400 bad_events."""
    client.post("/api/consent", json={"choice": "granted"}, headers=H)
    start_page(client)
    r = client.post(f"/api/t/replay?pv={PV}&seq=0", content=payload, headers=H)
    assert r.status_code == 400 and r.json()["error"] == "bad_events"
    assert chunks(saas_db) == 0


def test_unknown_page_rejected(client, saas_db):
    client.post("/api/consent", json={"choice": "granted"}, headers=H)
    r = client.post(f"/api/t/replay?pv=p_{'d' * 24}&seq=0", content=json.dumps(rr_events()).encode(), headers=H)
    assert r.status_code == 404 and chunks(saas_db) == 0


def test_sampling_enforced_server_side(client, saas_db, settings, monkeypatch):
    monkeypatch.setattr(settings, "replay_sample_rate", 0.0)
    client.post("/api/consent", json={"choice": "granted"}, headers=H)
    start_page(client)
    assert client.get("/api/t/config").json()["replay"] is False
    r = client.post(f"/api/t/replay?pv={PV}&seq=0", content=json.dumps(rr_events()).encode(), headers=H)
    assert r.status_code == 403 and r.json()["error"] == "not_sampled"


def test_bots_are_not_recorded(client, saas_db):
    client.post("/api/consent", json={"choice": "granted"}, headers=H)
    start_page(client, sig={"auto": ["webdriver"]})
    r = client.post(f"/api/t/replay?pv={PV}&seq=0", content=json.dumps(rr_events()).encode(), headers=H)
    assert r.status_code == 403 and chunks(saas_db) == 0


def test_session_byte_cap(client, saas_db, settings, monkeypatch):
    from saas.models.tracking import TrackSession

    client.post("/api/consent", json={"choice": "granted"}, headers=H)
    start_page(client)
    sess = saas_db.execute(select(TrackSession)).scalar_one()
    sess.replay_bytes = settings.replay_max_session_mb * 1024 * 1024
    saas_db.commit()
    r = client.post(f"/api/t/replay?pv={PV}&seq=0", content=json.dumps(rr_events()).encode(), headers=H)
    assert r.status_code == 413


def test_sampling_is_deterministic():
    from saas.tracking import replay

    vid = "v_" + "1" * 32
    assert replay.sampled(vid, 0.5) == replay.sampled(vid, 0.5)
    hits = sum(replay.sampled(f"v_{i:032x}", 0.3) for i in range(2000))
    assert 450 < hits < 750


def test_chunk_that_would_overshoot_cap_is_rejected(client, saas_db, settings):
    """#85: a chunk that pushes the session over the cap is refused, not accepted whole."""
    from saas.models.tracking import ReplayChunk, TrackSession

    client.post("/api/consent", json={"choice": "granted"}, headers=H)
    start_page(client)
    sess = saas_db.execute(select(TrackSession)).scalar_one()
    cap = settings.replay_max_session_mb * 1024 * 1024
    sess.replay_bytes = cap - 10
    saas_db.commit()
    r = client.post(f"/api/t/replay?pv={PV}&seq=0", content=json.dumps(rr_events()).encode(), headers=H)
    assert r.status_code == 413 and r.json()["error"] == "session_full"
    saas_db.expire_all()
    assert saas_db.get(TrackSession, sess.id).replay_bytes == cap - 10
    assert chunks(saas_db) == 0


def test_campaign_rotation_does_not_mint_a_fresh_replay_cap(client, saas_db, settings):
    """#85: rotating utm/referrer starts a new session but the visitor's replay budget is shared."""
    from saas.models.tracking import PageView, ReplayChunk, TrackSession

    client.post("/api/consent", json={"choice": "granted"}, headers=H)
    start_page(client)
    sess = saas_db.execute(select(TrackSession)).scalar_one()
    vid = sess.visitor_id
    cap = settings.replay_max_session_mb * 1024 * 1024
    saas_db.add(ReplayChunk(visitor_id=vid, session_id=sess.id, page_id=PV, seq=90, data=b"x",
                            size_raw=1, size_gz=cap - 10, n_events=1, first_ts=0, last_ts=0))
    saas_db.commit()
    PV2 = "p_" + "e" * 24
    r = client.post("/api/t", json={"v": 1, "pv": PV2, "now": time.time() * 1000, "url": "/?utm_source=alpha",
                                    "ref": "https://example.com/x", "e": [{"t": "pageview"}]}, headers=H)
    assert r.status_code == 202
    sess2 = saas_db.execute(select(TrackSession).where(TrackSession.id != sess.id)).scalar_one()
    assert saas_db.get(PageView, PV2).session_id == sess2.id
    r = client.post(f"/api/t/replay?pv={PV2}&seq=0", content=json.dumps(rr_events()).encode(), headers=H)
    assert r.status_code == 413 and r.json()["error"] == "session_full"
    assert chunks(saas_db) == 1
    saas_db.expire_all()
    assert saas_db.get(TrackSession, sess2.id).replay_bytes == 0
