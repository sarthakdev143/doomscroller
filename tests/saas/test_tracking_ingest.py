"""Tracker config/consent, ingest validation and enrichment, identity links and lead scoring."""
from __future__ import annotations

import gzip
import json
import time

import pytest
from sqlalchemy import func, select

CHROME = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/131.0.0.0 Safari/537.36")
H = {"Origin": "http://testserver", "User-Agent": CHROME}


@pytest.fixture(autouse=True)
def _first_party_analytics_on(monkeypatch):
    """These are the tracker's own tests; the tracker is off by default (SAAS_FIRST_PARTY_ANALYTICS)."""
    from saas.config import settings as s

    monkeypatch.setattr(s, "first_party_analytics", True)


@pytest.fixture()
def settings():
    from saas.config import settings as s

    return s


@pytest.fixture()
def notice(settings, monkeypatch):
    """Notice-only consent: analytics on unless the visitor opts out (the non-EU experience)."""
    monkeypatch.setattr(settings, "consent_mode", "notice_only")


def batch(pv="p_" + "a" * 24, events=None, **extra):
    now = time.time() * 1000
    b = {"v": 1, "pv": pv, "now": now, "url": "/", "title": "Home",
         "e": events if events is not None else [{"t": "pageview", "ts": now}]}
    b.update(extra)
    return b


def count(db, model):
    return db.execute(select(func.count()).select_from(model)).scalar_one()


# ---- consent ------------------------------------------------------------------------------------
def test_eu_strict_unknown_country_must_ask(client):
    r = client.get("/api/t/config")
    body = r.json()
    assert body["consent_required"] is True and body["consent"] == "pending"
    assert "vid" not in body and "vid=" not in r.headers.get("set-cookie", "")


def test_eu_visitor_asked_and_us_visitor_noticed(client, settings, monkeypatch):
    monkeypatch.setattr(settings, "trust_proxy", "cloudflare")
    de = client.get("/api/t/config", headers={"CF-IPCountry": "DE", "CF-Connecting-IP": "198.51.100.4"}).json()
    assert de["consent"] == "pending"
    us = client.get("/api/t/config", headers={"CF-IPCountry": "US", "CF-Connecting-IP": "198.51.100.5"})
    assert us.json()["consent"] == "implied" and us.json()["notice"] is True
    assert "vid=" in us.headers["set-cookie"] and "HttpOnly" in us.headers["set-cookie"]


def test_gpc_means_declined(client, notice):
    assert client.get("/api/t/config", headers={"Sec-GPC": "1"}).json()["consent"] == "denied"


def test_no_events_stored_without_consent(client, saas_db):
    from saas.models.tracking import TrackEvent, Visitor

    r = client.post("/api/t", json=batch(), headers=H)
    assert r.status_code == 202 and r.json()["stored"] == 0 and r.json()["reason"] == "consent"
    assert count(saas_db, TrackEvent) == 0 and count(saas_db, Visitor) == 0


def test_accepting_consent_creates_visitor_and_cookie(client, saas_db):
    from saas.models.tracking import Visitor

    r = client.post("/api/consent", json={"choice": "granted"}, headers=H)
    assert r.status_code == 200 and r.json()["consent"] == "granted"
    assert "ds_consent=granted" in r.headers["set-cookie"] and "vid=" in r.headers["set-cookie"]
    v = saas_db.execute(select(Visitor)).scalar_one()
    assert v.consent == "granted" and v.browser == "Chrome" and v.os == "Windows"
    assert client.post("/api/t", json=batch(), headers=H).json()["stored"] == 1


def test_declining_erases_and_stops(client, saas_db, notice):
    from saas.models.tracking import TrackEvent, Visitor

    client.get("/api/t/config")
    client.post("/api/t", json=batch(), headers=H)
    assert count(saas_db, TrackEvent) == 1
    r = client.post("/api/consent", json={"choice": "denied"}, headers=H)
    assert "vid=" in r.headers["set-cookie"]  # cleared
    saas_db.expire_all()
    assert count(saas_db, TrackEvent) == 0
    assert saas_db.execute(select(Visitor)).scalar_one().consent == "denied"
    assert client.post("/api/t", json=batch(pv="p_" + "b" * 24), headers=H).json()["stored"] == 0


def test_bad_consent_choice(client):
    assert client.post("/api/consent", json={"choice": "maybe"}, headers=H).status_code == 400


def test_withdrawal_erases_behavioural_profile(client, saas_db, notice):
    """#79: opting out wipes the visitor's profile, links and seen signals, not just raw rows."""
    from saas.models.security import SeenSignal
    from saas.models.tracking import PageView, TrackEvent, TrackSession, Visitor, VisitorLink
    from saas.tracking import identity

    now = time.time() * 1000
    events = [{"t": "pageview"}, {"t": "hb", "v": 30000}, {"t": "dwell", "n": "pricing", "v": 70000},
              {"t": "click", "n": "cta-join", "x": 0.5, "y": 0.2, "s": "hero"},
              {"t": "focus", "n": "signup", "d": {"f": "email"}}, {"t": "scroll", "v": 90},
              {"t": "heat", "d": {"p": [[0.1, 0.2], [0.3, 0.4]]}}, {"t": "vital", "n": "LCP", "v": 1234}]
    client.get("/api/t/config")
    client.post("/api/t", json=batch(url="/pricing", events=events, now=now, sig={"sw": 1440, "auto": []},
                                     fp="ef" * 16), headers=H)
    v = saas_db.execute(select(Visitor)).scalar_one()
    assert v.fingerprint == "ef" * 16 and v.client and v.stats and v.lead_score > 0
    assert identity.link(saas_db, v.id, user_id="usr_1") is True
    saas_db.commit()
    assert count(saas_db, VisitorLink) == 1 and count(saas_db, SeenSignal) >= 2

    r = client.post("/api/consent", json={"choice": "denied"}, headers=H)
    assert r.status_code == 200
    saas_db.expire_all()
    v = saas_db.execute(select(Visitor)).scalar_one()
    assert v.consent == "denied"
    assert v.fingerprint is None and v.client is None and v.stats == {}
    assert v.lead_score == 0 and v.lead_label is None
    assert v.lead_reasons is None and v.interests is None and v.risk_flags is None
    assert v.user_id is None and v.last_ip is None and v.user_agent is None
    assert v.sessions == 0 and v.pageviews == 0 and v.events == 0 and v.active_ms == 0
    for model in (TrackEvent, PageView, TrackSession, VisitorLink, SeenSignal):
        assert count(saas_db, model) == 0, model


# ---- ingest validation ---------------------------------------------------------------------------
def test_requires_our_origin(client, notice):
    from fastapi.testclient import TestClient

    assert TestClient(client.app).post("/api/t", json=batch(),
                                        headers={"User-Agent": CHROME}).status_code == 403
    r = client.post("/api/t", json=batch(), headers={"Origin": "https://evil.example", "User-Agent": CHROME})
    assert r.status_code == 403


@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"v":1}', json.dumps({"pv": "bad", "now": 1, "url": "/"}).encode(),
                                  json.dumps(batch(e=[{"t": "x"}] * 301)).encode()])
def test_malformed_batches_rejected(client, notice, body):
    r = client.post("/api/t", content=body, headers={**H, "Content-Type": "text/plain"})
    assert r.status_code == 400 and r.json()["error"] == "bad_payload"


def test_oversized_batch_rejected(client, notice):
    r = client.post("/api/t", content=b"{" + b" " * (65 * 1024) + b"}", headers=H)
    assert r.status_code == 413


@pytest.mark.parametrize("deep", [b"[" * 120000 + b"]" * 120000,
                                  b'{"v":1,"url":' + b"[" * 120000 + b"]" * 120000 + b"}"],
                         ids=["array", "field"])
def test_deeply_nested_json_is_bad_payload(client, notice, deep):
    """#77: a tiny gzip body nested deep enough to blow json.loads' recursion budget is a 400."""
    r = client.post("/api/t", content=gzip.compress(deep), headers=H)
    assert r.status_code == 400 and r.json()["error"] == "bad_payload"


def test_beacon_text_plain_accepted(client, notice):
    r = client.post("/api/t", content=json.dumps(batch()).encode(), headers={**H, "Content-Type": "text/plain"})
    assert r.status_code == 202 and r.json()["stored"] == 1


def test_unknown_event_types_dropped_not_fatal(client, notice):
    r = client.post("/api/t", json=batch(events=[{"t": "pageview"}, {"t": "keylog", "n": "secret"}]), headers=H)
    assert r.json()["stored"] == 1


def test_secret_paths_and_query_strings_are_redacted(client, saas_db, notice):
    from saas.models.tracking import PageView, TrackEvent

    token = "Zx9" * 12
    client.post("/api/t", json=batch(url=f"/reset/{token}?email=a@b.c&utm_source=nl"), headers=H)
    pv = saas_db.execute(select(PageView)).scalar_one()
    assert pv.path == "/reset/:token"
    stored = " ".join(str(x) for x in saas_db.execute(select(TrackEvent.path, TrackEvent.props)).all())
    assert token not in stored and "a@b.c" not in stored


def test_removed_invite_path_is_not_redacted():
    """#19: waitlist/invite are gone; /invite/<segment> is not a secret path any more."""
    from saas.tracking.ingest import clean_path

    assert clean_path("/invite/AbCdEfGhIjKl") == "/invite/AbCdEfGhIjKl"


def test_props_are_capped_primitives(client, saas_db, notice):
    from saas.models.tracking import TrackEvent

    props = {f"k{i}": "v" * 500 for i in range(30)} | {"nested": {"password": "hunter2"}}
    client.post("/api/t", json=batch(events=[{"t": "custom", "n": "x", "d": props}]), headers=H)
    ev = saas_db.execute(select(TrackEvent).where(TrackEvent.type == "custom")).scalar_one()
    assert len(ev.props) <= 12 and all(len(v) <= 120 for v in ev.props.values())
    assert "hunter2" not in json.dumps(ev.props)


def test_pageview_counts_once_per_page_id(client, saas_db, notice):
    from saas.models.tracking import Visitor

    client.post("/api/t", json=batch(), headers=H)
    client.post("/api/t", json=batch(events=[{"t": "pageview"}, {"t": "pageview"}]), headers=H)
    assert saas_db.execute(select(Visitor)).scalar_one().pageviews == 1


def test_foreign_page_id_cannot_be_hijacked(client, saas_db, notice):
    from fastapi.testclient import TestClient

    client.post("/api/t", json=batch(), headers=H)
    other = TestClient(client.app)
    other.get("/api/t/config")
    r = other.post("/api/t", json=batch(events=[{"t": "click", "n": "x"}]), headers=H)
    assert r.json()["stored"] == 0


def test_enrichment_sessions_and_attribution(client, saas_db, notice):
    from saas.models.tracking import TrackSession, Visitor

    client.get("/api/t/config")
    client.post("/api/t", json=batch(url="/pricing?utm_source=newsletter&utm_campaign=launch",
                                     ref="https://news.ycombinator.com/item?id=1", sig={"sw": 1440, "auto": []},
                                     fp="ef" * 16), headers=H)
    v = saas_db.execute(select(Visitor)).scalar_one()
    s = saas_db.execute(select(TrackSession)).scalar_one()
    assert v.device_type == "desktop" and not v.is_bot
    assert v.first_source == "newsletter" and v.first_campaign == "launch" and v.first_landing == "/pricing"
    assert s.referrer_host == "news.ycombinator.com" and s.referrer == "https://news.ycombinator.com/item"
    assert v.fingerprint == "ef" * 16 and v.client["sw"] == 1440


def test_bot_classification(client, saas_db, notice):
    from saas.models.tracking import Visitor

    client.post("/api/t", json=batch(sig={"auto": ["webdriver"]}), headers=H)
    v = saas_db.execute(select(Visitor)).scalar_one()
    assert v.is_bot and "webdriver" in v.bot_reasons and v.lead_label == "bot" and v.lead_score == 0


def test_headless_ua_is_bot(client, saas_db, notice):
    from saas.models.tracking import Visitor

    ua = CHROME.replace("Chrome/", "HeadlessChrome/")
    client.post("/api/t", json=batch(), headers={**H, "User-Agent": ua})
    assert saas_db.execute(select(Visitor)).scalar_one().is_bot


def test_aggregates_feed_lead_score(client, saas_db, notice):
    from saas.models.tracking import Visitor

    now = time.time() * 1000
    events = [{"t": "pageview"}, {"t": "hb", "v": 30000}, {"t": "dwell", "n": "pricing", "v": 70000},
              {"t": "click", "n": "cta-join", "x": 0.5, "y": 0.2, "s": "hero"},
              {"t": "focus", "n": "signup", "d": {"f": "email"}}, {"t": "scroll", "v": 90},
              {"t": "heat", "d": {"p": [[0.1, 0.2], [0.3, 0.4], ["bad"]]}},
              {"t": "vital", "n": "LCP", "v": 1234}, {"t": "vital", "n": "BOGUS", "v": 1}]
    client.post("/api/t", json=batch(url="/pricing", events=events, now=now), headers=H)
    v = saas_db.execute(select(Visitor)).scalar_one()
    assert v.stats["sections"]["pricing"] == 70000 and v.stats["cta"]["cta-join"] == 1
    assert v.stats["forms"]["start"] == 1 and v.stats["scroll"]["/pricing"] == 90
    assert v.lead_score > 30 and any("pricing" in r for r in v.lead_reasons)
    assert v.interests and v.interests[0]["topic"] == "pricing & plans"


def test_identity_link(client, saas_db, notice):
    from saas.models.tracking import Visitor, VisitorLink
    from saas.tracking import identity

    client.post("/api/t", json=batch(), headers=H)
    v = saas_db.execute(select(Visitor)).scalar_one()
    assert identity.link(saas_db, v.id, user_id="usr_1") is True
    assert identity.link(saas_db, v.id, user_id="usr_1") is True  # idempotent
    saas_db.commit()
    assert count(saas_db, VisitorLink) == 1
    assert identity.link(saas_db, "garbage", user_id="usr_1") is False
    assert identity.visitors_for(saas_db, user_id="usr_1") == [v.id]


def test_tracking_disabled_drops_everything(client, saas_db, settings, monkeypatch, notice):
    from saas.models.tracking import TrackEvent

    monkeypatch.setattr(settings, "tracking_enabled", False)
    assert client.post("/api/t", json=batch(), headers=H).json()["stored"] == 0
    assert count(saas_db, TrackEvent) == 0


def test_per_visitor_rate_limit(client, notice):
    client.get("/api/t/config")
    codes = {client.post("/api/t", json=batch(events=[{"t": "custom", "n": "x"}]), headers=H).status_code
             for _ in range(125)}
    assert 429 in codes


def test_csp_reports_are_logged_once(client, saas_db, notice):
    from saas.models.security import SecurityEvent

    rep = {"csp-report": {"violated-directive": "script-src", "blocked-uri": "https://evil.example/x.js",
                          "document-uri": "http://testserver/pricing"}}
    # Browsers always carry Origin on report-uri POSTs; without ours the endpoint now drops the
    # report silently (universe-05 F2), so the dedupe below is exercised with a same-origin Origin.
    for _ in range(3):
        assert client.post("/api/t/csp", json=rep, headers={"Content-Type": "application/csp-report",
                                                            "Origin": "http://testserver"}).status_code == 204
    evs = saas_db.execute(select(SecurityEvent).where(SecurityEvent.kind == "csp_violation")).scalars().all()
    assert len(evs) == 1 and evs[0].detail["page"] == "/pricing"


def test_csp_report_stores_nothing_without_consent(client, saas_db):
    """#80: pending, GPC-denied and cookie-denied visitors get no event stored; granted does."""
    from saas.models.security import SecurityEvent

    rep = {"csp-report": {"violated-directive": "img-src", "blocked-uri": "https://evil.example/consent.png",
                          "document-uri": "http://testserver/consent-gate"}}
    h = {"Content-Type": "application/csp-report", "Origin": "http://testserver"}
    assert client.post("/api/t/csp", json=rep, headers=h).status_code == 204  # EU pending by default
    assert client.post("/api/t/csp", json=rep, headers={**h, "Sec-GPC": "1"}).status_code == 204
    client.cookies.set("ds_consent", "denied.2026-11")
    assert client.post("/api/t/csp", json=rep, headers=h).status_code == 204
    assert count(saas_db, SecurityEvent) == 0
    client.cookies.set("ds_consent", "granted.2026-11")
    assert client.post("/api/t/csp", json=rep, headers=h).status_code == 204
    assert count(saas_db, SecurityEvent) == 1


def test_csp_report_deeply_nested_json_ignored(client, saas_db, notice):
    from saas.models.security import SecurityEvent

    deep = b"[" * 2000 + b"]" * 2000  # valid JSON, deeper than json.loads' recursion budget
    r = client.post("/api/t/csp", content=deep, headers={"Origin": "http://testserver"})
    assert r.status_code == 204 and count(saas_db, SecurityEvent) == 0


def test_retention_cleanup(saas_db):
    from datetime import timedelta

    from saas.common import utcnow
    from saas.models.tracking import ReplayChunk, TrackEvent
    from saas.tracking import retention

    old = utcnow() - timedelta(days=120)
    saas_db.add(TrackEvent(visitor_id="v_x", session_id="ts_x", ts=old, type="click"))
    saas_db.add(TrackEvent(visitor_id="v_x", session_id="ts_x", ts=utcnow(), type="click"))
    saas_db.add(ReplayChunk(visitor_id="v_x", session_id="ts_x", page_id="p_x", seq=0, data=b"x",
                            created_at=utcnow() - timedelta(days=31)))
    saas_db.commit()
    out = retention.cleanup(saas_db)
    saas_db.commit()
    assert out["events"] == 1 and out["replay_chunks"] == 1
    assert count(saas_db, TrackEvent) == 1


# ---- cycle3 tracking lows #82-#91 ----------------------------------------------------------------
def test_withdrawal_while_analytics_off_still_erases(client, saas_db, settings, monkeypatch):
    """#82: denial must erase even when analytics are switched off (visitor_id() is None)."""
    from saas.common import utcnow
    from saas.models.tracking import TrackEvent, Visitor

    monkeypatch.setattr(settings, "first_party_analytics", False)
    vid = "v_" + "7" * 32
    saas_db.add(Visitor(id=vid, created_at=utcnow(), last_seen_at=utcnow(), stats={"paths": {"/": 1}},
                        sessions=1, pageviews=1, events=1, active_ms=0, consent="granted", lead_score=30,
                        fingerprint="ef" * 16, client={"sw": 1440}))
    saas_db.add(TrackEvent(visitor_id=vid, session_id="ts_x", ts=utcnow(), type="click", path="/"))
    saas_db.commit()
    client.cookies.set("vid", vid)
    r = client.post("/api/consent", json={"choice": "denied"}, headers=H)
    assert r.status_code == 200 and r.json()["consent"] == "denied"
    assert "vid=" in r.headers.get("set-cookie", "")
    saas_db.expire_all()
    v = saas_db.get(Visitor, vid)
    assert v.consent == "denied" and v.stats == {} and v.lead_score == 0
    assert v.fingerprint is None and v.client is None
    assert count(saas_db, TrackEvent) == 0


def test_grant_while_analytics_off_creates_no_visitor(client, saas_db, settings, monkeypatch):
    from saas.models.tracking import Visitor

    monkeypatch.setattr(settings, "first_party_analytics", False)
    r = client.post("/api/consent", json={"choice": "granted"}, headers=H)
    assert r.status_code == 200 and r.json()["consent"] == "granted"
    assert count(saas_db, Visitor) == 0


def test_csp_dedupe_bounded_without_global_clear(client, saas_db, notice, monkeypatch):
    """#83: crossing the dedupe cap evicts the oldest key, it does not wipe every key."""
    from saas.models.security import SecurityEvent
    from saas.tracking import routes

    monkeypatch.setattr(routes, "_CSP_MAX_KEYS", 2)
    routes._csp_seen.clear()
    h = {"Content-Type": "application/csp-report", "Origin": "http://testserver"}

    def rep(tag):
        return {"csp-report": {"violated-directive": "script-src", "blocked-uri": f"https://evil.example/{tag}.js",
                               "document-uri": "http://testserver/pricing"}}

    try:
        for tag in ("a", "b", "c"):
            assert client.post("/api/t/csp", json=rep(tag), headers=h).status_code == 204
        n = count(saas_db, SecurityEvent)
        assert n == 3 and len(routes._csp_seen) <= 2
        # "a" was evicted so it reports again; "b" and "c" are still deduped.
        assert client.post("/api/t/csp", json=rep("b"), headers=h).status_code == 204
        assert client.post("/api/t/csp", json=rep("a"), headers=h).status_code == 204
        assert count(saas_db, SecurityEvent) == n + 1
    finally:
        routes._csp_seen.clear()


def test_bot_flag_sticky_across_plain_sig_batch(client, saas_db, notice):
    """#84: a later batch without sig.auto must not shed the visitor's bot flag."""
    from saas.models.tracking import Visitor

    client.post("/api/t", json=batch(sig={"auto": ["webdriver"]}), headers=H)
    v = saas_db.execute(select(Visitor)).scalar_one()
    assert v.is_bot and "webdriver" in v.bot_reasons
    client.post("/api/t", json=batch(events=[{"t": "click", "n": "x"}], sig={"sw": 1440}), headers=H)
    saas_db.expire_all()
    v = saas_db.get(Visitor, v.id)
    assert v.is_bot and "webdriver" in (v.bot_reasons or [])
    assert v.client and v.client.get("sw") == 1440 and v.client.get("auto") == ["webdriver"]


def test_props_list_values_are_scalar_capped(client, saas_db, notice):
    """#86: list props (fields/p) are scalar-capped primitives, never nested dicts or long strings."""
    from saas.models.tracking import TrackEvent

    evil = {"t": "custom", "n": "x", "d": {
        "fields": [{"password": "hunter2EXPOSED"}] + ["y" * 600] * 25,
        "p": [[0.5, 0.5], {"raw": "z" * 600}, ["w" * 600, 1]],
        "good_field": "kept"}}
    r = client.post("/api/t", json=batch(events=[evil]), headers=H)
    assert r.status_code == 202
    ev = saas_db.execute(select(TrackEvent).where(TrackEvent.type == "custom")).scalar_one()
    blob = json.dumps(ev.props)
    assert "hunter2EXPOSED" not in blob and "z" * 600 not in blob and "w" * 600 not in blob
    assert ev.props["fields"] and len(ev.props["fields"]) <= 20
    assert all(isinstance(x, str) and len(x) <= 120 for x in ev.props["fields"])
    assert ev.props["p"] == [[0.5, 0.5]]
    assert ev.props["good_field"] == "kept"


@pytest.mark.parametrize("bad", [{"t": "click", "n": "buy", "v": "abc"}, {"t": "click", "d": [1, 2]},
                                 {"t": "click", "ts": "x"}, "junk", 42])
def test_one_malformed_event_is_skipped_not_the_batch(client, saas_db, notice, bad):
    """#87: per-event validation; a bad field drops that event only."""
    from saas.models.tracking import TrackEvent

    events = [{"t": "pageview"}, bad, {"t": "click", "n": "ok"}]
    r = client.post("/api/t", json=batch(events=events), headers=H)
    assert r.status_code == 202 and r.json()["stored"] == 2
    assert count(saas_db, TrackEvent) == 2


def test_scroll_cap_does_not_create_skipped_key(client, saas_db, notice):
    """#88: the over-cap scroll guard must not add the path it meant to skip."""
    from saas.common import utcnow
    from saas.models.tracking import Visitor

    vid = "v_" + "5" * 32
    scroll = {f"/p{i}": 10 for i in range(60)}
    saas_db.add(Visitor(id=vid, created_at=utcnow(), last_seen_at=utcnow(), stats={"scroll": scroll, "paths": {}},
                        sessions=0, pageviews=0, events=0, active_ms=0, consent="implied"))
    saas_db.commit()
    client.cookies.set("vid", vid)
    r = client.post("/api/t", json=batch(events=[{"t": "scroll", "v": 50}], url="/new-page"), headers=H)
    assert r.status_code == 202
    saas_db.expire_all()
    v = saas_db.get(Visitor, vid)
    assert len(v.stats["scroll"]) == 60 and "/new-page" not in v.stats["scroll"]
    client.post("/api/t", json=batch(events=[{"t": "scroll", "v": 70}], url="/p0"), headers=H)
    saas_db.expire_all()
    assert saas_db.get(Visitor, vid).stats["scroll"]["/p0"] == 70


@pytest.mark.parametrize("stats", [
    {"paths": {"/pricing": "lots"}}, {"cta": {"buy-now": "x"}}, {"hover": {"buy-join": "x"}},
    {"scroll": {"/": "high"}}, {"paths": {"/pricing": None}}, {"sections": {"pricing": "x"}},
    {"page_ms": {"/pricing": "x"}}, {"paths": {"/pricing": "2"}}, {"cta": {"buy": None}},
])
def test_scoring_degrades_on_corrupt_stats(stats):
    """#88: non-numeric stats values must not raise (a poisoned visitor would 500 forever)."""
    from saas.tracking import scoring

    score, label, reasons, ints = scoring.compute(stats)
    assert isinstance(score, int) and 0 <= score <= 100 and isinstance(label, str)
    assert isinstance(reasons, list) and isinstance(ints, list)


def test_clean_path_redacts_dotted_and_encoded_tokens():
    """#91: tokenish dotted filenames and percent-encoded segments are redacted; normal paths unchanged."""
    from saas.tracking.ingest import clean_path

    assert clean_path("/files/AbC12345678901234567890.pdf") == "/files/:token"
    assert clean_path("/files/" + "%41" * 24) == "/files/:token"
    assert clean_path("/files/" + "%41" * 24 + "%2Epdf") == "/files/:token"
    for normal in ("/pricing", "/login", "/blog", "/files/report.pdf", "/files/guide-2026.pdf", "/a/b-c"):
        assert clean_path(normal) == normal


def test_referrer_path_is_redacted_and_normal_kept():
    """#91: external referrer paths go through the same secret-path redaction."""
    from saas.tracking.ingest import referrer_of

    url, host = referrer_of("https://example.com/reset/AbC12345678901234567890secret?x=1", set())
    assert url == "https://example.com/reset/:token" and host == "example.com"
    url, host = referrer_of("https://news.ycombinator.com/item?id=1", set())
    assert url == "https://news.ycombinator.com/item" and host == "news.ycombinator.com"


def test_retention_keeps_flag_for_surviving_chunk_and_cascades_orphans(saas_db):
    """#89: replay flags follow chunk existence; cleanup removes FK-less orphans."""
    from datetime import timedelta

    from saas.common import utcnow
    from saas.models.tracking import (PageView, TrackEvent, TrackSession, Visitor, VisitorLink)
    from saas.tracking import retention

    now = utcnow()
    db = saas_db
    db.add(Visitor(id="v_" + "0" * 32, created_at=now - timedelta(days=500),
                   last_seen_at=now - timedelta(days=401), stats={}, consent="implied"))
    db.add(VisitorLink(visitor_id="v_" + "0" * 32, user_id="usr_9", created_at=now - timedelta(days=500)))
    db.add(TrackSession(id="ts_old", visitor_id="v_x", started_at=now - timedelta(days=100),
                        last_seen_at=now - timedelta(days=100)))
    db.add(TrackSession(id="ts_live", visitor_id="v_x", started_at=now, last_seen_at=now, has_replay=True))
    db.add(PageView(id="p_oldpv", visitor_id="v_x", session_id="ts_old", started_at=now - timedelta(days=40),
                    last_seen_at=now - timedelta(days=40), has_replay=True))
    db.add(PageView(id="p_newpv", visitor_id="v_x", session_id="ts_old", started_at=now, last_seen_at=now))
    # fresh chunk whose pageview (and session) is older than the replay cutoff: flag must stay
    db.add(PageView(id="p_freshpv", visitor_id="v_x", session_id="ts_live", started_at=now - timedelta(days=40),
                    last_seen_at=now, has_replay=True))
    from saas.models.tracking import ReplayChunk
    db.add(ReplayChunk(visitor_id="v_x", session_id="ts_live", page_id="p_freshpv", seq=0, data=b"x",
                       created_at=now))
    # event pointing at a pageview that retention deletes by age
    db.add(TrackEvent(visitor_id="v_x", session_id="ts_live", page_id="p_oldpv", ts=now, type="click"))
    db.commit()

    out = retention.cleanup(db)
    db.commit()
    assert out["events"] >= 1 and out["pageviews"] >= 1
    # surviving chunk keeps its flags
    assert db.get(PageView, "p_freshpv").has_replay is True
    assert db.get(TrackSession, "ts_live").has_replay is True
    # orphans removed: pageview of deleted old session, event of deleted pageview, link of deleted visitor
    assert db.get(PageView, "p_newpv") is None and db.get(PageView, "p_oldpv") is None
    assert db.get(TrackSession, "ts_old") is None
    assert db.get(Visitor, "v_" + "0" * 32) is None
    assert count(db, VisitorLink) == 0
    assert db.execute(select(TrackEvent).where(TrackEvent.page_id == "p_oldpv")).first() is None
