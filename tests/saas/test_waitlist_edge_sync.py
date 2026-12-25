"""Website waitlist (edge D1, GET /api/waitlist/sync) -> the app's admin waitlist, automatically.

The site is an httpx.MockTransport that answers like edge/functions/_lib/sync.js: bearer token, `seq` cursor,
pages of `limit`, JSON rows with ints and nulls. Nothing reaches the network.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest

from core_fixtures import core  # noqa: F401

TOKEN = "f" * 64
URL = "https://site.test/api/waitlist/sync"
ADMIN = SimpleNamespace(id="usr_admin", email="owner@example.com", role="admin", status="active")


def site_row(seq, email, **kw):
    row = {"seq": seq, "id": f"wl_{seq:024x}", "email": email, "role": "creator", "channel_url": None,
           "status": "joined", "created_at": f"2026-11-30T10:00:{seq:02d}.000Z", "referral_code": f"code{seq:04d}",
           "referrals_counted": 0, "referred_by_seq": None, "referral_status": None, "referral_reason": None,
           "country": "IN", "referrer_host": "news.example", "landing_path": "/", "utm_source": None,
           "utm_medium": None, "utm_campaign": None, "utm_term": None, "utm_content": None, "flagged": 0, "risk": None}
    row.update(kw)
    return row


class FakeSite:
    """The edge endpoint's contract, in memory."""

    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.calls: list[dict] = []
        self.pushes: list[list[dict]] = []  # POST /api/waitlist/status bodies (saas/waitlist/site_status.py)
        self.push_status = 200
        self.status = 200
        self.raise_exc: Exception | None = None

    def _status(self, request: httpx.Request) -> httpx.Response:
        import json

        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"ok": False, "error": "unauthorized", "message": "x"})
        if self.push_status != 200:
            return httpx.Response(self.push_status, json={"ok": False, "error": "not_found", "message": "x"})
        updates = json.loads(request.content)["updates"]
        self.pushes.append(updates)
        by_id = {r["id"]: r for r in self.rows}
        matched = [u["id"] for u in updates if u["id"] in by_id and by_id[u["id"]]["seq"] == u["seq"]]
        for u in updates:
            if u["id"] in matched:
                by_id[u["id"]]["status"] = {"invited": "invited", "redeemed": "invited", "removed": "removed"}.get(
                    u["state"], "joined")
        return httpx.Response(200, json={"ok": True, "matched": matched,
                                         "missing": [u["id"] for u in updates if u["id"] not in matched]})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/waitlist/status":
            return self._status(request)
        self.calls.append({"after": request.url.params.get("after"), "limit": request.url.params.get("limit"),
                           "auth": request.headers.get("authorization")})
        if self.raise_exc is not None:
            raise self.raise_exc
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"ok": False, "error": "unauthorized", "message": "x"})
        if self.status != 200:
            return httpx.Response(self.status, json={"ok": False, "error": "locked_out", "message": "x"},
                                  headers={"Retry-After": "900"})
        after = int(request.url.params.get("after", "0"))
        limit = int(request.url.params.get("limit", "200"))
        page = [r for r in sorted(self.rows, key=lambda r: r["seq"]) if r["seq"] > after][:limit]
        return httpx.Response(200, json={"ok": True, "rows": page, "next_after": page[-1]["seq"] if page else after,
                                         "more": len(page) == limit})


@pytest.fixture()
def sync(monkeypatch, saas_db):
    from saas.waitlist import edge_sync

    monkeypatch.setattr(edge_sync.sync_settings, "url", URL)
    monkeypatch.setattr(edge_sync.sync_settings, "token", TOKEN)
    monkeypatch.setattr(edge_sync.sync_settings, "page_size", 2)  # several pages from a handful of rows
    monkeypatch.setattr(edge_sync, "_last_attempt", 0.0)
    monkeypatch.setattr(edge_sync, "_backoff_until", 0.0)
    site = FakeSite([
        site_row(1, "first@example.com", referrals_counted=1),
        site_row(2, "second@example.com", utm_source="newsletter"),
        site_row(3, "third@example.com", referred_by_seq=1, referral_status="counted"),
        site_row(4, "gone@example.com", status="removed"),
        site_row(5, "vpn@example.com", flagged=1, risk="datacenter_ip,burst"),
        site_row(6, "not-an-email"),
    ])
    monkeypatch.setattr(edge_sync, "_transport", httpx.MockTransport(site))
    return SimpleNamespace(mod=edge_sync, site=site)


def _entry(db, email):
    from saas.models.waitlist import WaitlistEntry

    db.expire_all()
    return db.query(WaitlistEntry).filter_by(email=email).one_or_none()


def _state(db):
    from saas.models.waitlist import WaitlistSyncState

    db.expire_all()
    return db.get(WaitlistSyncState, "edge")


def test_off_until_both_settings_are_set(monkeypatch, saas_db):
    from saas.config import settings
    from saas.waitlist import edge_sync

    site = FakeSite([site_row(1, "a@example.com")])
    monkeypatch.setattr(edge_sync, "_transport", httpx.MockTransport(site))
    for url, token in [("", TOKEN), (URL, ""), (URL, "x" * 31), ("ftp://site.test/x", TOKEN), ("https://", TOKEN)]:
        monkeypatch.setattr(edge_sync.sync_settings, "url", url)
        monkeypatch.setattr(edge_sync.sync_settings, "token", token)
        assert not edge_sync.configured(), (url, token)
        assert "skipped" in edge_sync.sync_once()
        assert edge_sync.sync_on_view() is None
    monkeypatch.setattr(edge_sync.sync_settings, "token", TOKEN)
    monkeypatch.setattr(edge_sync.sync_settings, "url", "http://127.0.0.1:8788/api/waitlist/sync")
    assert edge_sync.configured()  # plain http only outside prod
    monkeypatch.setattr(settings, "env", "prod")
    assert not edge_sync.configured()
    monkeypatch.setattr(edge_sync.sync_settings, "url", "https://site.test")
    assert edge_sync.configured() and edge_sync.endpoint() == URL  # a bare origin gets the sync path
    assert site.calls == []
    assert edge_sync.status(saas_db) is not None
    monkeypatch.setattr(edge_sync.sync_settings, "token", "")
    assert edge_sync.status(saas_db) is None  # the admin page shows nothing about a sync that is off


def test_first_sync_imports_everyone_and_stores_the_cursor(sync, saas_db, core):
    out = sync.mod.sync_once()
    assert "error" not in out, out
    assert out["full"] is True and out["pages"] == 4
    assert {k: out[k] for k in ("rows", "created", "skipped_invalid", "duplicate")} == {
        "rows": 6, "created": 5, "skipped_invalid": 1, "duplicate": 0}
    assert all(c["auth"] == f"Bearer {TOKEN}" for c in sync.site.calls)
    assert [c["after"] for c in sync.site.calls] == ["0", "2", "4", "6"]

    first, second, third = (_entry(saas_db, e) for e in ("first@example.com", "second@example.com", "third@example.com"))
    assert first.status == "confirmed" and first.seq == 1 and first.rank_key == 1 - core.waitlist_referral_bump
    assert third.referred_by_id == first.id and third.referral_status == "counted"
    assert second.source == {"referrer_host": "news.example", "landing_path": "/", "utm_source": "newsletter",
                             "source": "newsletter"}
    assert first.referral_code == "CODE0001" and first.id == "wl_" + "0" * 23 + "1"
    vpn = _entry(saas_db, "vpn@example.com")
    assert vpn.flagged is True and vpn.risk_reasons == ["datacenter_ip", "burst"]  # in, but held from invites
    assert _entry(saas_db, "gone@example.com").status == "removed"

    st = _state(saas_db)
    assert st.cursor == 6 and st.last_full_at is not None and st.last_ok_at is not None and st.last_error is None
    assert st.last_stats["created"] == 5

    # Idempotent: the same rows again change nothing.
    again = sync.mod.sync_once(full=True)
    assert again["created"] == 0 and again["updated"] == 0 and again["unchanged"] == 5


def test_later_runs_ask_only_for_new_rows(sync, saas_db):
    sync.mod.sync_once()
    sync.site.calls.clear()
    sync.site.rows.append(site_row(7, "seventh@example.com"))
    out = sync.mod.sync_once()
    assert out["full"] is False and out["created"] == 1 and out["rows"] == 1
    assert [c["after"] for c in sync.site.calls] == ["6"]
    assert _entry(saas_db, "seventh@example.com").status == "confirmed"
    assert _state(saas_db).cursor == 7
    # Nothing new: one request, nothing written.
    sync.site.calls.clear()
    assert sync.mod.sync_once()["rows"] == 0 and len(sync.site.calls) == 1


def test_full_pass_comes_round_again_for_referral_counts(sync, saas_db, monkeypatch, core):
    from datetime import timedelta

    sync.mod.sync_once()
    # A new referral at the site bumps the *referrer's* row (seq 2), which an after-cursor never re-reads.
    sync.site.rows[1]["referrals_counted"] = 2
    sync.site.rows.append(site_row(7, "friend@example.com", referred_by_seq=2, referral_status="counted"))
    assert sync.mod.sync_once()["full"] is False
    assert _entry(saas_db, "second@example.com").referrals_counted == 0
    st = _state(saas_db)
    st.last_full_at = st.last_full_at - timedelta(minutes=sync.mod.sync_settings.full_minutes + 1)
    saas_db.commit()
    out = sync.mod.sync_once()
    assert out["full"] is True and out["updated"] >= 1
    second = _entry(saas_db, "second@example.com")
    assert second.referrals_counted == 2 and second.rank_key == 2 - 2 * core.waitlist_referral_bump


def test_admin_decisions_survive_every_resync(sync, saas_db, core):
    from saas.waitlist import service as wl

    sync.mod.sync_once()
    first, second, third = (_entry(saas_db, e) for e in ("first@example.com", "second@example.com", "third@example.com"))
    vpn, gone = _entry(saas_db, "vpn@example.com"), _entry(saas_db, "gone@example.com")
    wl.invite(saas_db, first, send=False)
    code = first.invite_code
    second.status = "removed"  # admin: remove
    third.flagged = True  # admin: flag
    vpn.flagged = False  # admin: unflag
    gone.status = "confirmed"  # admin: restore
    saas_db.commit()
    sync.site.rows[0]["status"] = "removed"  # even a removal at the site does not undo an invite here
    sync.site.rows[2]["flagged"] = 0
    sync.site.rows[4]["flagged"] = 1
    for _ in range(2):
        sync.mod.sync_once(full=True)
        first, second, third = (_entry(saas_db, e) for e in ("first@example.com", "second@example.com",
                                                             "third@example.com"))
        assert first.status == "invited" and first.invite_code == code
        assert second.status == "removed"
        assert third.flagged is True
        assert _entry(saas_db, "vpn@example.com").flagged is False
        assert _entry(saas_db, "gone@example.com").status == "confirmed"
    # A redeemed invite (an account) is untouched too.
    first.status = "joined"
    saas_db.commit()
    sync.mod.sync_once(full=True)
    assert _entry(saas_db, "first@example.com").status == "joined"


def test_another_spelling_of_someone_already_here_is_not_added_twice(sync, saas_db):
    from saas.models.waitlist import WaitlistEntry

    saas_db.add(WaitlistEntry(email="joe@gmail.com", email_canonical="joe@gmail.com", status="confirmed", seq=900,
                              rank_key=900, referral_code="APPNATIVE1"))
    saas_db.commit()
    sync.site.rows = [site_row(1, "j.o.e+launch@googlemail.com")]
    out = sync.mod.sync_once()
    assert out["duplicate"] == 1 and out["created"] == 0
    saas_db.expire_all()
    assert saas_db.query(WaitlistEntry).count() == 1
    assert _entry(saas_db, "joe@gmail.com").seq == 900  # and the app's own entry is left alone


def test_refusals_back_off_and_are_recorded_without_secrets(sync, saas_db, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(sync.mod.sync_settings, "token", "e" * 64)  # not the site's token
    out = sync.mod.sync_once()
    assert out["error"] == "site answered 401 unauthorized"
    st = _state(saas_db)
    assert st.last_error == "site answered 401 unauthorized" and st.last_ok_at is None and st.cursor == 0
    # Backing off: the admin page does not ask again (each wrong token counts towards the site's lockout).
    calls = len(sync.site.calls)
    monkeypatch.setattr(sync.mod, "_last_attempt", 0.0)
    assert sync.mod.sync_on_view() is None and len(sync.site.calls) == calls

    monkeypatch.setattr(sync.mod.sync_settings, "token", TOKEN)
    monkeypatch.setattr(sync.mod, "_backoff_until", 0.0)
    sync.site.status = 429
    assert sync.mod.sync_once()["error"] == "site answered 429 locked_out"
    assert sync.mod._backoff_until > 0

    monkeypatch.setattr(sync.mod, "_backoff_until", 0.0)
    sync.site.status = 200
    sync.site.raise_exc = httpx.ConnectError("boom")
    assert sync.mod.sync_once()["error"] == "site unreachable (ConnectError)"
    sync.site.raise_exc = None
    assert "error" not in sync.mod.sync_once()
    assert _state(saas_db).last_error is None

    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "@" not in logged and TOKEN not in logged and "e" * 64 not in logged


def test_bad_replies_never_crash_or_loop(sync, saas_db, monkeypatch):
    replies = iter([httpx.Response(200, text="<html>not json</html>"),
                    httpx.Response(200, json={"ok": True, "rows": "nope"}),
                    httpx.Response(200, json={"ok": True, "rows": [site_row(1, "a@example.com")], "next_after": 0,
                                              "more": True})])
    monkeypatch.setattr(sync.mod, "_transport", httpx.MockTransport(lambda request: next(replies)))
    assert sync.mod.sync_once()["error"] == "unreadable reply from the site"
    assert sync.mod.sync_once()["error"] == "unreadable reply from the site"
    out = sync.mod.sync_once()
    assert out["error"] == "the site's cursor did not advance" and out["created"] == 1
    redirect = httpx.MockTransport(lambda request: httpx.Response(307, headers={"Location": "https://elsewhere.test/"}))
    monkeypatch.setattr(sync.mod, "_transport", redirect)
    assert sync.mod.sync_once()["error"] == "site answered 307"  # redirects are not followed (the token stays home)


def test_one_run_at_a_time(sync, saas_db):
    assert sync.mod._run_lock.acquire(blocking=False)
    try:
        assert sync.mod.sync_once() == {"skipped": "already running"}
    finally:
        sync.mod._run_lock.release()
    assert sync.site.calls == []


def test_admin_waitlist_page_pulls_new_signups_at_most_once_a_minute(sync, client, saas_db):
    from saas.admin import guard

    client.app.dependency_overrides[guard.require_admin] = lambda: ADMIN
    r = client.get("/admin/waitlist")
    assert r.status_code == 200, r.text[:500]
    assert "first@example.com" in r.text and "vpn@example.com" in r.text
    assert "Website sign-ups sync in by themselves" in r.text
    calls = len(sync.site.calls)
    assert calls == 4
    sync.site.rows.append(site_row(7, "late@example.com"))
    r = client.get("/admin/waitlist")
    assert len(sync.site.calls) == calls and "late@example.com" not in r.text  # within the minute: no new pull
    sync.mod._last_attempt = 0.0  # a minute later
    r = client.get("/admin/waitlist")
    assert "late@example.com" in r.text and len(sync.site.calls) == calls + 1


def test_admin_waitlist_page_shows_a_failing_sync(sync, client, saas_db, monkeypatch):
    from saas.admin import guard

    client.app.dependency_overrides[guard.require_admin] = lambda: ADMIN
    monkeypatch.setattr(sync.mod.sync_settings, "token", "e" * 64)
    r = client.get("/admin/waitlist")
    assert r.status_code == 200
    assert "the last sync failed" in r.text and "site answered 401 unauthorized" in r.text
    assert "e" * 64 not in r.text


def test_run_forever_prints_counts_only(sync, saas_db, capsys):
    import threading

    stop = threading.Event()
    orig_wait = stop.wait
    waits = iter([False, True])  # skip the boot delay, run once, then stop

    def fake_wait(_timeout=None):
        try:
            done = next(waits)
        except StopIteration:
            done = True
        if done:
            stop.set()
        return orig_wait(0) if done else False

    stop.wait = fake_wait  # type: ignore[method-assign]
    sync.mod.run_forever(stop, every=1)
    out = capsys.readouterr().out
    assert "[saas] waitlist sync: 5 new, 0 updated (6 rows read, full pass)" in out
    assert "@" not in out and TOKEN not in out


# ---- the other way: the admin panel's decisions, pushed to the site (saas/waitlist/site_status.py) -----------------
def test_an_invite_reaches_the_site_once_by_id_and_seq(sync, saas_db, core):
    from saas.waitlist import service as wl

    sync.mod.sync_once()
    assert sync.site.pushes == [], "nothing to tell the site yet"
    first = _entry(saas_db, "first@example.com")
    wl.invite(saas_db, first, send=False)
    saas_db.commit()
    out = sync.mod.sync_once()
    assert out["pushed"] == 1 and "push_error" not in out
    [[u]] = sync.site.pushes
    assert u == {"id": first.id, "seq": 1, "state": "invited", "invite_code": first.invite_code,
                 "invite_expires_at": first.invite_expires_at.isoformat()}
    assert "email" not in u
    assert sync.site.rows[0]["status"] == "invited"
    assert _entry(saas_db, "first@example.com").site_state.startswith("invited:")
    sync.mod.sync_once()
    assert len(sync.site.pushes) == 1, "acknowledged: not sent again"
    # A renewed link is news; so is the sign-up, and a removal after an invite.
    first = _entry(saas_db, "first@example.com")
    first.invite_expires_at = first.invite_expires_at + timedelta(days=14)
    saas_db.commit()
    sync.mod.sync_once()
    assert sync.site.pushes[-1][0]["state"] == "invited" and len(sync.site.pushes) == 2
    first = _entry(saas_db, "first@example.com")
    first.status = "joined"
    saas_db.commit()
    sync.mod.sync_once()
    assert sync.site.pushes[-1][0]["state"] == "redeemed"
    first = _entry(saas_db, "first@example.com")
    first.status = "removed"
    saas_db.commit()
    sync.mod.sync_once()
    assert sync.site.pushes[-1] == [{"id": first.id, "seq": 1, "state": "removed"}]


def test_expired_invite_is_renewed_before_it_is_pushed(sync, saas_db, core):
    """Regression (2026-12-26): a stale invite was re-pushed forever instead of renewed."""
    from datetime import timedelta

    from saas.common import utcnow
    from saas.waitlist import service as wl

    sync.mod.sync_once()
    first = _entry(saas_db, "first@example.com")
    wl.invite(saas_db, first, send=False)
    saas_db.commit()
    sync.mod.sync_once()
    assert sync.site.pushes[-1][0]["state"] == "invited"

    first = _entry(saas_db, "first@example.com")
    first.invite_expires_at = utcnow() - timedelta(days=1)
    saas_db.commit()

    out = sync.mod.sync_once()
    first = _entry(saas_db, "first@example.com")
    assert first.invite_expires_at > utcnow()
    assert out["pushed"] >= 1
    last = sync.site.pushes[-1][0]
    assert last["state"] == "invited"
    assert last["invite_expires_at"] == first.invite_expires_at.isoformat()


def test_entries_made_here_are_never_pushed(sync, saas_db, core):
    from saas.common import utcnow
    from saas.models.waitlist import WaitlistEntry
    from saas.waitlist import service as wl

    e = WaitlistEntry(email="added@example.com", email_canonical="added@example.com", status="confirmed", seq=1,
                      rank_key=1, referral_code="ADDED001", confirmed_at=utcnow())  # seq 1 is someone else's on the site
    saas_db.add(e)
    saas_db.commit()
    wl.invite(saas_db, e, send=False)
    saas_db.commit()
    sync.mod.sync_once()
    assert sync.site.pushes == []
    assert all(r["status"] != "invited" for r in sync.site.rows)


def test_a_failed_push_is_kept_apart_from_the_pull_and_retried(sync, saas_db, core):
    from saas.waitlist import service as wl

    sync.mod.sync_once()
    wl.invite(saas_db, _entry(saas_db, "second@example.com"), send=False)
    saas_db.commit()
    sync.site.push_status = 404  # a site deployed before the status route
    out = sync.mod.sync_once()
    assert "error" not in out and out["push_error"] == "site answered 404 not_found"
    assert _state(saas_db).last_error is None and _state(saas_db).last_stats["push_error"] == out["push_error"]
    assert _entry(saas_db, "second@example.com").site_state is None
    sync.site.push_status = 200
    assert sync.mod.sync_once()["pushed"] == 1
    assert _entry(saas_db, "second@example.com").site_state is not None
