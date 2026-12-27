"""Autopilot (saas/autopilot): plan limits, the feed watcher (dedupe, one job, restart-safe), running out of credits, the
channel brain's pace and pause, posting off vs on, the API, MCP and the page. Everything is faked: the YouTube feed,
yt-dlp, the engine (MockEngine) and the platforms (the publish mock provider). No network, AI or payment."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

import pytest

from core_fixtures import core, csrf, login, make_key, make_user  # noqa: F401
from publish_fixtures import YT_OPTS, connected, pub  # noqa: F401
from test_jobs_lifecycle import sources, worker  # noqa: F401
from test_mcp_server import tool

CHANNEL = "UCabcdefghijklmnopqrstuv"
WRITER = ["jobs:read", "jobs:write", "clips:read", "publish:write"]  # changing Autopilot needs publish:write too


def _atom(title: str, entries: list[dict]) -> str:
    rows = "".join(
        f"<entry><yt:videoId>{e['id']}</yt:videoId><title>{escape(e.get('title', 'Upload'))}</title>"
        f"<published>{e['at'].isoformat()}</published><media:group><media:community>"
        f"<media:statistics views=\"{e.get('views', 0)}\"/></media:community></media:group></entry>" for e in entries)
    return ('<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" '
            'xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/">'
            f"<title>{title}</title>{rows}</feed>")


class FakeYouTube:
    """The only network Autopilot uses (saas.autopilot.feed.get), served from memory."""

    def __init__(self):
        self.entries: list[dict] = []
        self.shorts: set[str] = set()
        self.calls: list[str] = []
        self.down = False

    def get(self, url, *, method="GET"):
        from saas.autopilot import feed

        self.calls.append(url)
        if self.down:
            raise feed.FeedError("down")
        if url == feed.FEED_URL.format(CHANNEL):
            return 200, _atom("My Channel", self.entries)
        if "/shorts/" in url:
            return (200 if url.rsplit("/", 1)[1] in self.shorts else 303), ""
        if url == "https://www.youtube.com/@mychannel":
            return 200, f'<html><link rel="canonical" href="https://www.youtube.com/channel/{CHANNEL}"></html>'
        return 404, ""

    def upload(self, vid: str, *, ago=timedelta(hours=1), views=0, title="New upload"):
        self.entries.insert(0, {"id": vid, "at": datetime.now(timezone.utc) - ago, "views": views, "title": title})


@pytest.fixture()
def yt(monkeypatch):
    from saas.autopilot import feed

    fake = FakeYouTube()
    monkeypatch.setattr(feed, "get", fake.get)
    return fake


def give_plan(db, user, *, channels=1, daily=3):
    """The Autopilot plan's features on a plan of the test catalog's (core_catalog.json has none)."""
    from saas.models.billing import Plan

    slug = f"ap{channels}x{daily}"
    if db.query(Plan).filter_by(slug=slug).one_or_none() is None:
        db.add(Plan(slug=slug, name="Autopilot", monthly_credits=3000, published=True, public=True,
                    features={"api": True, "mcp": True, "priority": 1, "watermark": False, "max_source_minutes": 180,
                              "concurrency": 2, "daily_jobs": 50, "max_upload_mb": 2048,
                              "autopilot_channels": channels, "autopilot_daily_posts": daily}))
    user.plan_slug = slug
    db.commit()


def tick(db, now=None):
    from saas.autopilot import runner

    db.expire_all()
    return runner.tick(db, now or datetime.now(timezone.utc))


def channel_row(db):
    from saas.models.autopilot import AutopilotChannel

    db.expire_all()
    return db.query(AutopilotChannel).one()


def videos(db):
    from saas.models.autopilot import AutopilotVideo

    db.expire_all()
    return {v.video_id: v for v in db.query(AutopilotVideo)}


def items(db):
    from saas.models.autopilot import AutopilotItem

    db.expire_all()
    return db.query(AutopilotItem).order_by(AutopilotItem.created_at, AutopilotItem.id).all()


def autopilot_jobs(db):
    from saas.models.jobs import Job

    db.expire_all()
    return db.query(Job).filter(Job.via == "autopilot").all()


def connect_youtube(client, channel_id: str = CHANNEL) -> dict:
    """Connect a YouTube account (the publish mock provider) whose channel is `channel_id`: as at a real connect, the
    connection's account_id is the channel id YouTube's channels.list(mine=true) answered."""
    from saas.publish.providers.mock import MockProvider

    MockProvider.accounts["youtube"] = channel_id
    return connected(client, "youtube")


@pytest.fixture()
def ready(client, core, saas_db, yt, sources, pub):
    """A verified customer on the Autopilot plan, signed in, their own YouTube channel connected (YouTube connecting is
    live), and that channel added and switched on. The feed held two uploads before Autopilot looked: the baseline,
    never clipped."""
    u = make_user(saas_db, "ap@example.com", credits=200)
    give_plan(saas_db, u)
    yt.upload("old00000001", ago=timedelta(days=3))
    yt.upload("old00000002", ago=timedelta(days=2))
    h = login(client, "ap@example.com")
    conn = connect_youtube(client)
    r = client.post("/api/autopilot/channels", json={"channel": "https://www.youtube.com/@mychannel", "enabled": True,
                                                     "options": {"clips": 2}}, headers=h)
    assert r.status_code == 201, r.text
    return {"user": u, "h": h, "channel": r.json(), "conn": conn}


def _later(minutes: int) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


# ---- the feed ---------------------------------------------------------------------------------------------------

def test_feed_parses_and_channels_resolve(yt):
    from saas.auth.errors import ApiError
    from saas.autopilot import feed

    yt.upload("abcdefghijk", views=42, title="Episode <1> & more")
    out = feed.read(CHANNEL)
    assert out["title"] == "My Channel" and out["entries"][0]["title"] == "Episode <1> & more"
    assert out["entries"][0]["video_id"] == "abcdefghijk" and out["entries"][0]["views"] == 42
    assert feed.resolve(CHANNEL) == CHANNEL
    assert feed.resolve(f"https://www.youtube.com/channel/{CHANNEL}") == CHANNEL
    assert feed.resolve("@mychannel") == CHANNEL and feed.resolve("youtube.com/@mychannel") == CHANNEL
    for bad in ("https://evil.example/@mychannel", "not a channel", "@x"):
        with pytest.raises(ApiError) as e:
            feed.resolve(bad)
        assert e.value.code == "invalid_channel"
    with pytest.raises(ApiError) as e:
        feed.resolve("@someoneelse")
    assert e.value.code == "channel_not_found"
    assert all(c.startswith("https://www.youtube.com/") for c in yt.calls)  # never another host


# ---- the plan ---------------------------------------------------------------------------------------------------

def test_plan_limits_are_enforced_on_the_server(client, core, saas_db, yt, pub):
    u = make_user(saas_db, "pro@example.com", plan="pro", credits=10)
    h = login(client, "pro@example.com")
    connect_youtube(client)
    r = client.post("/api/autopilot/channels", json={"channel": CHANNEL}, headers=h)
    assert r.status_code == 403 and r.json()["error"] == "plan_required"
    assert client.get("/api/autopilot").json()["plan"] == {"channels": 0, "daily_posts": 0, "included": False}

    give_plan(saas_db, u, channels=1, daily=3)
    for body, code in (({"channel": CHANNEL, "daily_posts": 4}, "invalid_settings"),
                       ({"channel": CHANNEL, "daily_posts": 3, "post_times": ["12:00"]}, "invalid_settings"),
                       ({"channel": CHANNEL, "post_times": ["25:00", "12:00", "13:00"]}, "invalid_settings"),
                       ({"channel": CHANNEL, "options": {"output": "highlights"}}, "invalid_options"),
                       ({"channel": CHANNEL, "options": {"nope": 1}}, "invalid_options")):
        r = client.post("/api/autopilot/channels", json=body, headers=h)
        assert r.status_code == 400 and r.json()["error"] == code, (body, r.text)
    r = client.post("/api/autopilot/channels", json={"channel": CHANNEL}, headers=h)
    assert r.status_code == 201, r.text
    ch = r.json()
    assert ch["daily_posts"] == 3 and ch["post_times"] == ["12:00", "15:00", "19:00"] and ch["enabled"] is False
    assert client.post("/api/autopilot/channels", json={"channel": CHANNEL}, headers=h).json()["error"] == "plan_limit"
    r = client.patch(f"/api/autopilot/channels/{ch['id']}", json={"daily_posts": 5}, headers=h)
    assert r.status_code == 400 and r.json()["max_daily_posts"] == 3

    # A plan that loses Autopilot turns the channel off with a plain notice at the next round.
    assert client.patch(f"/api/autopilot/channels/{ch['id']}", json={"enabled": True}, headers=h).status_code == 200
    u = saas_db.merge(u)
    u.plan_slug = "pro"
    saas_db.commit()
    tick(saas_db)
    row = channel_row(saas_db)
    assert row.enabled is False and row.notice_code == "plan" and "no longer includes Autopilot" in row.notice


def test_another_customer_sees_nothing(client, core, saas_db, ready):
    other = make_user(saas_db, "other@example.com", credits=10)
    give_plan(saas_db, other)
    h2 = login(client, "other@example.com")
    cid = ready["channel"]["id"]
    assert client.patch(f"/api/autopilot/channels/{cid}", json={"enabled": False}, headers=h2).status_code == 404
    assert client.get(f"/api/autopilot/queue?channel_id={cid}").status_code == 404
    assert client.get("/api/autopilot").json()["channels"] == []


# ---- only the customer's own channel ----------------------------------------------------------------------------

def _ap_customer(client, saas_db, email="own@example.com"):
    u = make_user(saas_db, email, credits=50)
    give_plan(saas_db, u)
    return u, login(client, email)


def test_own_channel_matches_the_connected_youtube_account(client, core, saas_db, yt, pub):
    _u, h = _ap_customer(client, saas_db)
    connect_youtube(client, CHANNEL)
    body = client.get("/api/autopilot").json()
    assert body["youtube"]["connectable"] is True and body["youtube"]["channels"][0]["channel_id"] == CHANNEL
    r = client.post("/api/autopilot/channels", json={"channel": "@mychannel", "enabled": True}, headers=h)
    assert r.status_code == 201 and r.json()["channel_id"] == CHANNEL and r.json()["enabled"] is True


def test_another_channel_is_refused_everywhere(client, core, saas_db, yt, pub):
    u, h = _ap_customer(client, saas_db)
    connect_youtube(client, "UCzzzzzzzzzzzzzzzzzzzzzz")  # their own channel is a different one
    r = client.post("/api/autopilot/channels", json={"channel": CHANNEL}, headers=h)
    assert r.status_code == 400 and r.json() == {
        "error": "channel_not_yours", "message": "Connect this channel's YouTube account first, so we know it's yours."}
    key = make_key(saas_db, saas_db.merge(u), scopes=WRITER)
    client.cookies.clear()
    r = client.post("/api/v1/autopilot/channels", json={"channel": CHANNEL}, headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 400 and r.json()["error"] == "channel_not_yours"
    assert tool(client, key, "set_autopilot", channel=CHANNEL)["_error"]["error"] == "channel_not_yours"
    assert client.get("/api/v1/autopilot", headers={"Authorization": f"Bearer {key}"}).json()["channels"] == []


def test_no_connection_means_no_autopilot(client, core, saas_db, yt, pub):
    _u, h = _ap_customer(client, saas_db)
    r = client.post("/api/autopilot/channels", json={"channel": CHANNEL}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "channel_not_yours" and "Connect this channel" in r.json()["message"]


def test_while_youtube_connecting_is_off_autopilot_cant_be_turned_on(client, core, saas_db, yt, pub, monkeypatch):
    _u, h = _ap_customer(client, saas_db)
    connect_youtube(client, CHANNEL)
    monkeypatch.setattr(pub, "youtube", "off")  # not approved yet: a pasted channel is never trusted instead
    calls = len(yt.calls)
    r = client.post("/api/autopilot/channels", json={"channel": CHANNEL}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "channel_not_yours"
    assert "once connecting YouTube is live" in r.json()["message"] and len(yt.calls) == calls  # refused before a lookup
    body = client.get("/api/autopilot").json()
    assert body["youtube"] == {"connectable": False, "channels": [], "message": r.json()["message"]}


@pytest.mark.parametrize("how", ["revoked", "mismatch"])
def test_a_revoked_or_changed_connection_pauses_autopilot(client, core, saas_db, ready, yt, how):
    cid, h = ready["channel"]["id"], ready["h"]
    if how == "revoked":
        assert client.delete(f"/api/publish/connections/{ready['conn']['id']}", headers=h).status_code == 200
    else:
        _expire_connection(saas_db, ready["conn"]["id"], "mismatch")  # re-authorised as another channel
    yt.upload("new00000001")
    tick(saas_db)
    row = channel_row(saas_db)
    assert row.enabled is False and row.notice_code == "not_yours" and "Autopilot paused" in row.notice
    assert autopilot_jobs(saas_db) == []
    r = client.patch(f"/api/autopilot/channels/{cid}", json={"enabled": True}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "channel_not_yours"
    # Turning it off, or changing a setting while off, never needs the connection.
    assert client.patch(f"/api/autopilot/channels/{cid}", json={"daily_posts": 1}, headers=h).status_code == 200
    connect_youtube(client, CHANNEL)  # the right account again
    r = client.patch(f"/api/autopilot/channels/{cid}", json={"enabled": True}, headers=h)
    assert r.status_code == 200 and r.json()["enabled"] is True and r.json()["notice"] is None


# ---- the watcher ------------------------------------------------------------------------------------------------

def test_new_uploads_make_one_job_each_and_survive_a_restart(client, core, saas_db, ready, yt):
    tick(saas_db)
    assert {v: r.status for v, r in videos(saas_db).items()} == {"old00000001": "seen", "old00000002": "seen"}
    assert autopilot_jobs(saas_db) == []  # the baseline is never clipped

    yt.upload("new00000001")
    yt.upload("short000001", ago=timedelta(minutes=30))
    yt.shorts.add("short000001")
    tick(saas_db)
    assert autopilot_jobs(saas_db) == []  # the feed is read every 15 minutes, not every round
    tick(saas_db, _later(16))
    jobs = autopilot_jobs(saas_db)
    # newest first: the customer's own Short is skipped, never clipped
    assert len(jobs) == 0 and videos(saas_db)["short000001"].status == "skipped"
    tick(saas_db, _later(17))
    jobs = autopilot_jobs(saas_db)
    assert len(jobs) == 1 and jobs[0].source_url.endswith("v=new00000001")
    assert jobs[0].options["clips"] == 2 and jobs[0].options["output"] == "shorts"

    # Same feed again, twice: no second row, no second job.
    for minutes in (40, 60):
        tick(saas_db, _later(minutes))
    assert len(videos(saas_db)) == 4 and len(autopilot_jobs(saas_db)) == 1

    # A round that died after creating the job but before recording it: found by its link, never made twice.
    v = videos(saas_db)["new00000001"]
    v.status, v.job_id = "starting", None
    saas_db.commit()
    tick(saas_db)
    assert videos(saas_db)["new00000001"].status == "starting"  # not stale yet
    from saas.autopilot import runner

    tick(saas_db, _later(61) + runner.STARTING_STALE + timedelta(minutes=1))
    v = videos(saas_db)["new00000001"]
    assert v.status == "job" and v.job_id == jobs[0].id and len(autopilot_jobs(saas_db)) == 1


def test_running_out_of_credits_stops_cleanly_and_says_so(client, core, saas_db, ready, yt):
    from saas.billing import ledger

    tick(saas_db)
    u = saas_db.merge(ready["user"])
    ledger.debit(saas_db, u.id, ledger.balance(saas_db, u.id), kind="admin_adjust", idempotency_key="drain")
    saas_db.commit()
    yt.upload("new00000001")
    tick(saas_db, _later(16))
    assert autopilot_jobs(saas_db) == [] and videos(saas_db)["new00000001"].status == "new"
    row = channel_row(saas_db)
    assert row.notice_code == "credits" and "out of minutes" in row.notice
    assert "out of minutes" in client.get("/api/autopilot").json()["channels"][0]["notice"]

    ledger.grant(saas_db, u.id, 100, kind="admin_adjust", idempotency_key="topup")
    saas_db.commit()
    tick(saas_db, _later(17))
    assert len(autopilot_jobs(saas_db)) == 1 and channel_row(saas_db).notice is None


def test_a_failed_job_uses_no_credits(client, core, saas_db, ready, yt):
    from saas.billing import ledger
    from saas.jobs.engine import EngineError, MockEngine

    tick(saas_db)
    before = ledger.balance(saas_db, ready["user"].id)
    yt.upload("new00000001")
    tick(saas_db, _later(16))
    worker(MockEngine(fail_with=EngineError("no_moments", "Nothing worth a Short."))).run_one()
    tick(saas_db, _later(17))
    v = videos(saas_db)["new00000001"]
    assert v.status == "failed" and v.message.endswith("It used no minutes.")
    saas_db.expire_all()
    assert ledger.balance(saas_db, ready["user"].id) == before and items(saas_db) == []


def test_a_broke_channel_does_not_probe_ytdlp_or_loop(client, core, saas_db, ready, yt, monkeypatch):
    """#66: a channel out of minutes refuses before yt-dlp, and repeated rounds do not probe again."""
    from saas.billing import ledger
    from saas.jobs import probe

    tick(saas_db)
    u = saas_db.merge(ready["user"])
    ledger.debit(saas_db, u.id, ledger.balance(saas_db, u.id), kind="admin_adjust", idempotency_key="drain")
    saas_db.commit()
    calls = []
    answer = probe.ytdlp_metadata
    monkeypatch.setattr(probe, "ytdlp_metadata", lambda url: (calls.append(url), answer(url))[1])
    yt.upload("new00000001")
    for minutes in (16, 17, 18):
        tick(saas_db, _later(minutes))
    assert calls == [] and autopilot_jobs(saas_db) == []
    assert videos(saas_db)["new00000001"].status == "new"
    row = channel_row(saas_db)
    assert row.notice_code == "credits" and "out of minutes" in row.notice

    ledger.grant(saas_db, u.id, 100, kind="admin_adjust", idempotency_key="topup")
    saas_db.commit()
    tick(saas_db, _later(19))
    assert len(calls) == 1 and len(autopilot_jobs(saas_db)) == 1
    assert videos(saas_db)["new00000001"].status == "job" and channel_row(saas_db).notice is None


def test_a_channel_short_of_credits_does_not_probe_again_until_topped_up(client, core, saas_db, ready, yt,
                                                                          sources, monkeypatch):
    """#66: a quote above the balance keeps the upload waiting without re-probing every minute."""
    from saas.billing import ledger
    from saas.jobs import probe

    tick(saas_db)
    sources["meta"]["duration_s"] = 3600.0  # 60 source minutes -> a 60-credit quote
    u = saas_db.merge(ready["user"])
    ledger.debit(saas_db, u.id, ledger.balance(saas_db, u.id) - 10, kind="admin_adjust",
                 idempotency_key="leave-10")
    saas_db.commit()
    calls = []
    answer = probe.ytdlp_metadata
    monkeypatch.setattr(probe, "ytdlp_metadata", lambda url: (calls.append(url), answer(url))[1])
    yt.upload("new00000001")
    tick(saas_db, _later(16))
    assert len(calls) == 1 and autopilot_jobs(saas_db) == []
    assert videos(saas_db)["new00000001"].status == "new" and channel_row(saas_db).notice_code == "credits"
    for minutes in (17, 18, 19):
        tick(saas_db, _later(minutes))
    assert len(calls) == 1 and autopilot_jobs(saas_db) == []
    assert videos(saas_db)["new00000001"].status == "new"
    ledger.grant(saas_db, u.id, 20, kind="admin_adjust", idempotency_key="small-topup")
    saas_db.commit()
    tick(saas_db, _later(20))
    assert len(calls) == 1 and autopilot_jobs(saas_db) == []
    ledger.grant(saas_db, u.id, 30, kind="admin_adjust", idempotency_key="full-topup")
    saas_db.commit()
    tick(saas_db, _later(21))
    assert len(calls) == 2 and len(autopilot_jobs(saas_db)) == 1
    assert videos(saas_db)["new00000001"].status == "job" and channel_row(saas_db).notice is None


# ---- queue and posting ------------------------------------------------------------------------------------------

def _made_shorts(saas_db, yt, start=16):
    tick(saas_db)
    yt.upload("new00000001")
    tick(saas_db, _later(start))
    assert worker().run_one() is not None
    tick(saas_db, _later(start + 1))
    return items(saas_db)


def test_queue_limit_is_bounded_and_zero_is_not_a_silent_default(client, core, saas_db, ready, yt):
    from saas.autopilot import service

    _made_shorts(saas_db, yt)
    h = ready["h"]
    for bad in ("0", "-5", "201", "99999", "abc"):
        assert client.get(f"/api/autopilot/queue?limit={bad}", headers=h).status_code == 422
    assert len(client.get("/api/autopilot/queue?limit=1", headers=h).json()["items"]) == 1
    assert len(client.get("/api/autopilot/queue?limit=200", headers=h).json()["items"]) == 2
    user = saas_db.merge(ready["user"])
    assert len(service.queue(saas_db, user, limit=0)["items"]) == 1  # explicit 0 clamps to 1, never defaults to 100
    assert len(service.queue(saas_db, user, limit=None)["items"]) == 2  # explicit None keeps the default
    assert len(service.queue(saas_db, user, limit=9999)["items"]) == 2


def _expire_connection(db, conn_id: str, status: str = "needs_reconnect") -> None:
    from saas.models.publish import PublishConnection

    db.expire_all()
    db.get(PublishConnection, conn_id).status = status
    db.commit()


def test_when_it_cant_post_it_queues_and_never_fakes_a_post(client, core, saas_db, ready, yt):
    """The channel is still the customer's but its token expired (needs_reconnect), so nothing can be posted: the
    Shorts are made, queued, and held for the customer when their time comes."""
    from saas.models.publish import PublishPost

    _expire_connection(saas_db, ready["conn"]["id"])
    made = _made_shorts(saas_db, yt)
    assert len(made) == 2 and all(i.status == "queued" for i in made)
    # Planned in the posting times, in order, the brain's gentle start for a new channel (2 a day of the plan's 3).
    slots = [i.slot_at for i in made]
    assert all(s is not None for s in slots) and slots == sorted(slots)
    assert {s.astimezone(timezone.utc).strftime("%H:%M") for s in slots} <= {"12:00", "15:00", "19:00"}
    body = client.get("/api/autopilot").json()
    assert body["posting"]["on"] is False and body["posting"]["code"] == "no_account"
    assert body["channels"][0]["enabled"] is True  # still theirs: an expired token doesn't pause Autopilot
    assert body["channels"][0]["brain"]["state"] == "new" and body["channels"][0]["brain"]["cap"] == 2
    assert "Getting to know your channel" in body["channels"][0]["status"]

    queue = client.get("/api/autopilot/queue").json()["items"]
    assert [q["status"] for q in queue] == ["queued", "queued"] and queue[0]["can_post_now"] is False
    r = client.post(f"/api/autopilot/queue/{queue[0]['id']}/post-now", headers=ready["h"])
    assert r.status_code == 409 and r.json()["error"] == "no_account"

    tick(saas_db, slots[0] + timedelta(minutes=1))
    first = items(saas_db)[0]
    assert first.status == "held" and "Connect an account" in first.message
    assert saas_db.query(PublishPost).count() == 0  # nothing pretends to have gone out
    # A held Short frees the queue: the next upload gets its job.
    yt.upload("new00000002")
    tick(saas_db, slots[0] + timedelta(minutes=20))
    assert len(autopilot_jobs(saas_db)) == 2


def test_posting_on_hands_the_short_to_the_publish_runner(client, core, saas_db, ready, yt):
    from saas.models.publish import PublishPost

    conn = ready["conn"]
    made = _made_shorts(saas_db, yt)
    state = client.get("/api/autopilot").json()["posting"]
    assert state["on"] is True and state["accounts"][0]["id"] == conn["id"]
    tick(saas_db, made[0].slot_at + timedelta(minutes=1))
    first = items(saas_db)[0]
    assert first.status == "posting" and len(first.post_ids) == 1
    post = saas_db.get(PublishPost, first.post_ids[0])
    assert post.via == "autopilot" and post.platform == "youtube" and post.clip_id == first.clip_id
    assert post.options["privacy"] == "public" and post.options["made_for_kids"] is False

    # The publish runner publishes it (faked here as the runner would leave the row), and the feed reports its views.
    post.status, post.remote_id, post.published_at = "published", "posted00001", datetime.now(timezone.utc)
    saas_db.commit()
    yt.entries.insert(0, {"id": "posted00001", "at": datetime.now(timezone.utc), "views": 321})
    tick(saas_db, made[0].slot_at + timedelta(minutes=30))
    first = items(saas_db)[0]
    assert first.status == "posted" and first.remote_id == "posted00001" and first.views == 321
    assert "posted00001" not in videos(saas_db)  # our own Short is never taken for a new upload

    # Post now: the second one goes at once.
    second = client.get("/api/autopilot/queue").json()["items"][0]
    assert second["status"] == "queued" and second["can_post_now"] is True
    r = client.post(f"/api/autopilot/queue/{second['id']}/post-now", headers=ready["h"])
    assert r.status_code == 200 and r.json()["status"] == "posting"


def test_a_channels_shorts_go_only_to_that_channel_on_youtube(client, core, saas_db, ready, yt):
    """A customer with a second YouTube channel connected: Autopilot on the first never posts its Shorts to the
    second (each channel's own uploads become its own Shorts)."""
    from saas.models.publish import PublishPost

    other = connect_youtube(client, "UCzzzzzzzzzzzzzzzzzzzzzz")
    made = _made_shorts(saas_db, yt)
    tick(saas_db, made[0].slot_at + timedelta(minutes=1))
    first = items(saas_db)[0]
    posts = [saas_db.get(PublishPost, p) for p in first.post_ids]
    assert first.status == "posting" and [p.connection_id for p in posts] == [ready["conn"]["id"]]
    assert saas_db.query(PublishPost).filter_by(connection_id=other["id"]).count() == 0
    # A second hand-off of the same Short (a round racing "Post now") is a no-op, never a "failed" over a live post.
    from saas.autopilot import runner

    runner.post_item(saas_db, saas_db.merge(ready["user"]), first, channel_row(saas_db))
    again = items(saas_db)[0]
    assert again.status == "posting" and again.post_ids == first.post_ids and again.message is None

    # Only the other channel connected (this one's token expired): held for the customer, never sent elsewhere.
    _expire_connection(saas_db, ready["conn"]["id"])
    tick(saas_db, made[1].slot_at + timedelta(minutes=1))
    second = items(saas_db)[1]
    assert second.status == "held" and "Connect" in second.message
    assert saas_db.query(PublishPost).filter_by(connection_id=other["id"]).count() == 0


def test_a_short_deleted_from_its_clip_page_leaves_the_queue_at_once(client, core, saas_db, ready, yt):
    """Deleting a queued Short where its clip lives frees its place: it neither holds a posting time nor keeps the
    next upload from being made until its time would have come."""
    made = _made_shorts(saas_db, yt)
    assert len(made) == 2 and all(i.status == "queued" for i in made)  # a new channel's cap: 2 a day
    assert client.delete(f"/api/clips/{made[1].clip_id}", headers=ready["h"]).status_code == 200
    yt.upload("new00000002")
    tick(saas_db, _later(40))
    gone = {i.id: i for i in items(saas_db)}[made[1].id]
    assert gone.status == "failed" and gone.slot_at is None and "deleted" in gone.message
    assert len(autopilot_jobs(saas_db)) == 2


def test_skip_and_edit_a_queued_short(client, core, saas_db, ready, yt):
    _made_shorts(saas_db, yt)
    a, b = client.get("/api/autopilot/queue").json()["items"]
    h = ready["h"]
    at = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0)
    r = client.patch(f"/api/autopilot/queue/{b['id']}", json={"title": "Better title", "at": at.isoformat()}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["title"] == "Better title" and r.json()["pinned"] is True
    assert datetime.fromisoformat(r.json()["slot_at"]) == at
    assert client.patch(f"/api/autopilot/queue/{b['id']}", json={"at": "2020-01-01T00:00:00+00:00"},
                        headers=h).json()["error"] == "time_in_past"
    r = client.post(f"/api/autopilot/queue/{a['id']}/skip", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "skipped"
    assert client.post(f"/api/autopilot/queue/{a['id']}/skip", headers=h).status_code == 409
    # #183: a title/description edit after the Short left the queue is refused and does not touch the clip.
    from saas.models.jobs import Clip

    before = saas_db.get(Clip, a["clip_id"]).title
    r = client.patch(f"/api/autopilot/queue/{a['id']}", json={"title": "After skip"}, headers=h)
    assert r.status_code == 409 and r.json()["error"] == "already_started"
    saas_db.expire_all()
    assert saas_db.get(Clip, a["clip_id"]).title == before
    tick(saas_db, _later(30))
    assert {i.id: i.slot_at for i in items(saas_db)}[b["id"]] == at  # the customer's time is kept


def test_edit_race_rolls_back_the_clip_edit_with_the_lost_slot(client, core, saas_db, ready, yt, monkeypatch):
    """#183: a clip edit is applied only if the same guarded UPDATE still owns the queued item."""
    from sqlalchemy import update as sql_update

    from saas.jobs import service as jobs
    from saas.models.autopilot import AutopilotItem

    _made_shorts(saas_db, yt)
    h = ready["h"]
    a = client.get("/api/autopilot/queue", headers=h).json()["items"][0]
    from saas.models.jobs import Clip

    old = saas_db.get(Clip, a["clip_id"]).title
    real = jobs.update_clip

    def racing_update(db, user_id, clip_id, **kw):
        # Another worker takes the slot between edit_item's read and its guarded UPDATE.
        db.execute(sql_update(AutopilotItem).where(AutopilotItem.id == a["id"]).values(status="skipped"))
        return real(db, user_id, clip_id, **kw)

    monkeypatch.setattr(jobs, "update_clip", racing_update)
    at = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0).isoformat()
    for payload in ({"title": "Racy title", "at": at}, {"title": "Racy title"}):
        r = client.patch(f"/api/autopilot/queue/{a['id']}", json=payload, headers=h)
        assert r.status_code == 409 and r.json()["error"] == "already_started", r.text
        saas_db.expire_all()
        assert saas_db.get(Clip, a["clip_id"]).title == old, "the clip edit rolled back with the lost slot"


# ---- the brain --------------------------------------------------------------------------------------------------

def _posted(db, ch_id, user_id, views: list[int], *, days_ago=3, hours=(12, 15, 19)):
    """Shorts Autopilot posted earlier, each with the views the feed reported."""
    from saas.models.autopilot import AutopilotItem
    from saas.models.jobs import Clip, Job

    job = Job(user_id=user_id, status="done", stage="done", source_kind="url", source_url="https://x", via="autopilot")
    db.add(job)
    db.flush()
    base = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days_ago)
    for n, v in enumerate(views):
        clip = Clip(job_id=job.id, user_id=user_id, idx=n, path=f"x/{n}.mp4", duration_s=20.0 + 20 * (n % 2))
        db.add(clip)
        db.flush()
        when = base - timedelta(days=n // len(hours)) + timedelta(hours=hours[n % len(hours)])
        db.add(AutopilotItem(channel_row_id=ch_id, user_id=user_id, clip_id=clip.id, job_id=job.id, status="posted",
                             slot_at=when, posted_at=when, remote_id=f"p{n:010d}", views=v))
    db.commit()


def test_flat_views_pause_posting_and_say_so_then_resume(client, core, saas_db, ready, yt):
    made = _made_shorts(saas_db, yt)
    _posted(saas_db, ready["channel"]["id"], ready["user"].id, [3, 0, 7, 1, 12, 4])
    yt.upload("new00000002")
    tick(saas_db, _later(40))
    row = channel_row(saas_db)
    assert row.brain["state"] == "flatlined" and row.brain["cap"] == 0
    assert row.notice_code == "flatlined" and "Press Resume" in row.notice
    assert all(i.slot_at is None for i in items(saas_db) if i.status == "queued")  # nothing goes out
    assert videos(saas_db)["new00000002"].status == "new"  # and no more Shorts are made for a paused channel
    assert not any(j.source_url.endswith("new00000002") for j in autopilot_jobs(saas_db))
    view = client.get("/api/autopilot").json()["channels"][0]
    assert view["status"].startswith("Paused: views flatlined")
    assert len(made) == 2

    r = client.patch(f"/api/autopilot/channels/{row.id}", json={"resume": True}, headers=ready["h"])
    assert r.status_code == 200 and r.json()["notice"] is None and r.json()["brain"]["state"] == "recovering"
    tick(saas_db, _later(41))
    row = channel_row(saas_db)
    assert row.brain["state"] == "recovering" and row.brain["cap"] == 1  # one a day until fresh uploads are judged
    queued = [i for i in items(saas_db) if i.status == "queued"]
    assert queued[0].slot_at is not None


def test_mostly_flat_views_slow_down_and_memory_learns_what_worked(client, core, saas_db, ready, yt):
    _posted(saas_db, ready["channel"]["id"], ready["user"].id, [300, 2, 5, 400, 1, 3, 250, 9])
    tick(saas_db)
    row = channel_row(saas_db)
    assert row.brain["state"] == "struggling" and row.brain["cap"] == 1
    assert row.memory["judged"] == 8 and set(row.memory) >= {"works", "fails", "benched_times"}
    view = client.get("/api/autopilot").json()["channels"][0]
    assert view["status"].startswith("Slowed down") and view["memory"]["judged"] == 8


def test_malformed_brain_and_memory_json_fall_back_instead_of_crashing(client, core, saas_db, ready, yt):
    """#73: bad saved brain/memory values fall back to safe defaults; the round still plans, posts and makes Shorts."""
    from types import SimpleNamespace

    from saas.autopilot import runner

    assert runner._cap(SimpleNamespace(daily_posts=3, brain={"cap": "abc"})) == 3
    assert runner._cap(SimpleNamespace(daily_posts=3, brain="nope")) == 3
    assert runner._cap(SimpleNamespace(daily_posts=3, brain={"cap": -2})) == 3
    assert runner._cap(SimpleNamespace(daily_posts=3, brain={"cap": 1})) == 1
    tick(saas_db)  # seed the feed baseline
    _posted(saas_db, ready["channel"]["id"], ready["user"].id, [300, 2, 5, 400, 1, 3, 250, 9])
    ch = channel_row(saas_db)
    ch.brain = {"state": "new", "cap": "abc", "gap_minutes": "oops"}
    ch.memory = {"at": "not-a-date", "benched_times": [["08:00"], {"time": "08:00"}]}
    saas_db.commit()
    runner.plan(saas_db, ch, ZoneInfo("UTC"), _later(1))  # must not raise on bad cap/gap/memory
    yt.upload("new00000001")
    out = tick(saas_db, _later(16))
    assert out["channels"] == 1 and out["jobs"] == 1
    row = channel_row(saas_db)
    assert row.brain["state"] == "struggling" and row.memory["judged"] == 8
    assert videos(saas_db)["new00000001"].status == "job"


def test_slots_follow_cap_gap_times_and_the_customers_zone():
    from types import SimpleNamespace

    from saas.autopilot import runner

    tz = ZoneInfo("Asia/Kolkata")
    now = datetime(2026, 12, 2, 6, 0, tzinfo=timezone.utc)  # 11:30 in Kolkata
    taken = {now.astimezone(tz).date(): [datetime(2026, 12, 2, 9, 0, tzinfo=tz)]}  # one went out this morning
    slots = runner._free_slots(["09:00", "12:00", "12:30", "19:00"], 2, timedelta(minutes=180), taken, tz, now)
    got = [next(slots) for _ in range(3)]
    # Today: 9:00 used, 12:00 is three hours after it, and the cap of 2 is reached. Tomorrow: 9:00, then 12:00.
    assert [g.strftime("%d %H:%M") for g in got] == ["02 12:00", "03 09:00", "03 12:00"]
    ch = SimpleNamespace(daily_posts=3, brain={"cap": 1})
    assert runner._cap(ch) == 1


def test_removing_a_channel_and_deleting_the_account_forget_it(client, core, saas_db, ready, yt):
    from saas.auth import service as auth
    from saas.models.autopilot import AutopilotChannel, AutopilotVideo

    _made_shorts(saas_db, yt)
    user = saas_db.merge(ready["user"])
    exported = auth.export_account(saas_db, user)["autopilot_channels"]
    assert [c["channel_id"] for c in exported] == [CHANNEL]
    auth.delete_account(saas_db, user)
    saas_db.commit()
    assert saas_db.query(AutopilotChannel).count() == 0 and saas_db.query(AutopilotVideo).count() == 0
    assert items(saas_db) == []


def test_remove_channel_route(client, core, saas_db, ready, yt):
    _made_shorts(saas_db, yt)
    cid = ready["channel"]["id"]
    assert client.delete(f"/api/autopilot/channels/{cid}", headers=ready["h"]).json() == {"ok": True}
    assert client.get("/api/autopilot").json()["channels"] == [] and items(saas_db) == []
    assert len(autopilot_jobs(saas_db)) == 1  # the Shorts already made stay the customer's


# ---- API v1, MCP and the page -----------------------------------------------------------------------------------

def test_api_v1_reads_and_sets_with_the_same_rules(client, core, saas_db, ready, yt):
    key = make_key(saas_db, saas_db.merge(ready["user"]), scopes=WRITER)
    auth = {"Authorization": f"Bearer {key}"}
    client.cookies.clear()
    body = client.get("/api/v1/autopilot", headers=auth).json()
    cid = body["channels"][0]["id"]
    assert body["plan"]["channels"] == 1 and body["channels"][0]["channel_id"] == CHANNEL
    r = client.patch(f"/api/v1/autopilot/channels/{cid}", json={"daily_posts": 9}, headers=auth)
    assert r.status_code == 400 and r.json()["error"] == "invalid_settings"
    r = client.patch(f"/api/v1/autopilot/channels/{cid}", json={"daily_posts": 2, "post_times": ["08:00", "20:00"]},
                     headers=auth)
    assert r.status_code == 200 and r.json()["post_times"] == ["08:00", "20:00"]
    assert client.patch(f"/api/v1/autopilot/channels/{cid}", json={"daily_posts": "x"},
                        headers=auth).json()["error"] == "invalid_request"
    assert client.post("/api/v1/autopilot/channels", json={"channel": CHANNEL},
                       headers=auth).json()["error"] == "plan_limit"
    assert client.get("/api/v1/autopilot/queue", headers=auth).json() == {"items": []}
    reader = make_key(saas_db, saas_db.merge(ready["user"]), scopes=["jobs:read"])
    r = client.patch(f"/api/v1/autopilot/channels/{cid}", json={"enabled": False},
                     headers={"Authorization": f"Bearer {reader}"})
    assert r.status_code == 403 and r.json()["error"] == "insufficient_scope"


def test_a_key_without_publish_write_cannot_set_autopilot(client, core, saas_db, ready, yt):
    """Autopilot posts publicly by itself, and posting is opt-in for keys (publish:write is never a default scope): a
    default key may read Autopilot but never turn it on or change it, by the API or by MCP."""
    default = make_key(saas_db, saas_db.merge(ready["user"]))
    auth = {"Authorization": f"Bearer {default}"}
    client.cookies.clear()
    cid = client.get("/api/v1/autopilot", headers=auth).json()["channels"][0]["id"]
    for r in (client.patch(f"/api/v1/autopilot/channels/{cid}", json={"enabled": True}, headers=auth),
              client.post("/api/v1/autopilot/channels", json={"channel": CHANNEL, "enabled": True}, headers=auth)):
        assert r.status_code == 403 and r.json()["error"] == "insufficient_scope", r.text
    assert tool(client, default, "set_autopilot", channel_id=cid, enabled=True)["_error"]["error"] == "insufficient_scope"
    poster = make_key(saas_db, saas_db.merge(ready["user"]), scopes=WRITER)
    r = client.patch(f"/api/v1/autopilot/channels/{cid}", json={"enabled": True},
                     headers={"Authorization": f"Bearer {poster}"})
    assert r.status_code == 200 and r.json()["enabled"] is True


def test_mcp_tools_get_set_and_list(client, core, saas_db, ready, yt):
    key = make_key(saas_db, saas_db.merge(ready["user"]), scopes=WRITER)
    client.cookies.clear()
    got = tool(client, key, "get_autopilot")
    cid = got["channels"][0]["id"]
    assert got["posting"]["on"] is True and got["youtube"]["channels"][0]["channel_id"] == CHANNEL
    changed = tool(client, key, "set_autopilot", channel_id=cid, daily_posts=1, post_times=["18:00"])
    assert changed["daily_posts"] == 1 and changed["post_times"] == ["18:00"]
    bad = tool(client, key, "set_autopilot", channel_id=cid, post_times=["7pm"])
    assert bad["_error"]["error"] == "invalid_settings"
    assert tool(client, key, "set_autopilot")["_error"]["error"] == "invalid_request"
    assert tool(client, key, "set_autopilot", channel=CHANNEL)["_error"]["error"] == "plan_limit"
    assert tool(client, key, "list_autopilot_queue") == {"items": []}


def test_the_page_renders_in_the_apps_style(client, core, saas_db, ready):
    page = client.get("/app/autopilot")
    assert page.status_code == 200
    html = page.text
    assert 'href="/app/autopilot"' in html and 'aria-current="page"' in html
    assert "app-autopilot.js" in html and "data-ap-channel-tpl" in html
    for shared in ('class="switch"', 'class="switches"', 'class="options"', 'class="select"', 'class="row"'):
        assert shared in html
    assert "Community Guidelines" in html  # what turning it on confirms


def test_seed_catalog_sells_autopilot_and_pages_read_it(client, saas_db, monkeypatch):
    from saas.billing import catalog
    from saas.config import settings
    from saas.models.billing import Plan
    from saas.web import routes

    monkeypatch.setattr(settings, "autopilot_on_sale", True)  # /pricing lists the plan once it is on sale

    # A live database seeded before Autopilot: Studio gains the feature keys it lacks, keeping an admin's edit.
    saas_db.add(Plan(slug="studio", name="Studio", features={"priority": 7}, published=True, monthly_credits=10000))
    saas_db.commit()
    added = catalog.seed_catalog(saas_db)
    saas_db.commit()
    assert added["plans"] == 4 and added["features"] >= 2
    studio = catalog.get_plan(saas_db, "studio").features
    assert studio["priority"] == 7 and studio["autopilot_channels"] == 3 and studio["autopilot_daily_posts"] == 3
    assert catalog.seed_catalog(saas_db)["features"] == 0  # idempotent
    cat = catalog.public_catalog(saas_db, None)
    plans = {p["slug"]: p for p in cat["plans"]}
    ap, pro = plans["autopilot"], plans["pro"]
    assert (ap["prices"]["month"]["display"], ap["prices"]["year"]["display"]) == ("$19.99", "$199.90")
    assert ap["prices"]["year"]["amount_minor"] / ap["prices"]["month"]["amount_minor"] == \
        pro["prices"]["year"]["amount_minor"] / pro["prices"]["month"]["amount_minor"]
    assert ap["monthly_credits"] == pro["monthly_credits"]
    assert {k: v for k, v in pro["features"].items() if not k.startswith("autopilot")} == \
        {k: v for k, v in ap["features"].items() if not k.startswith("autopilot")}  # everything in Pro
    assert (ap["features"]["autopilot_channels"], ap["features"]["autopilot_daily_posts"]) == (1, 3)
    assert pro["features"]["autopilot_channels"] == 0 and plans["creator"]["features"]["autopilot_channels"] == 0
    table = routes.plan_table(routes.load_pricing(saas_db, None), routes.upload_limits(saas_db))
    row = dict(table["rows"])["Autopilot"]
    names = [c["name"] for c in table["cols"]]
    assert row[names.index("Autopilot")] == "1 channel, 3 Shorts a day"
    assert row[names.index("Studio")] == "3 channels, 3 Shorts a day each"
    assert row[names.index("Pro")] is False and row[names.index("Free")] is False
    html = client.get("/pricing").text
    assert "1 channel, 3 Shorts a day" in html and "$19.99" in html
    from saas.autopilot import service

    upsell = service.autopilot_plans(saas_db)  # what Creator and Pro customers are pointed to
    assert [(p["name"], p["price"], p["channels"]) for p in upsell] == [("Autopilot", "$19.99", 1), ("Studio", "$39.99", 3)]
    india = service.autopilot_plans(saas_db, "IN")  # the upsell is priced in the visitor's currency
    assert [(p["name"], p["price"]) for p in india] == [("Autopilot", "₹999"), ("Studio", "₹2,499")]
