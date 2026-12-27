"""Outgoing webhooks: endpoints, secrets shown once and sealed, signed deliveries over a real socket, retries,
switching a failing endpoint off, SSRF refusals (at validation and at connect time), and the docs' own snippets."""
from __future__ import annotations

import json
import shutil
import socket
import subprocess
import threading
import time
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from core_fixtures import core, csrf, login, make_key, make_user  # noqa: F401


# ---- a real HTTP listener on 127.0.0.1 ---------------------------------------------------------------------------

class Listener:
    """Records every request; answers with `self.answer(path, headers, body) -> (status, body, headers)`."""

    def __init__(self):
        self.requests: list[dict] = []
        self.answer = lambda path, headers, body: (200, b'{"ok":true}', {})
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                outer.requests.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                                       "body": body})
                status, out, extra = outer.answer(self.path, self.headers, body)
                self.send_response(status)
                for k, v in extra.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *args):  # quiet
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/hooks/in"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def listener():
    srv = Listener()
    yield srv
    srv.close()


@pytest.fixture()
def hooks(monkeypatch, core):
    from saas.webhooks.config import webhook_settings

    monkeypatch.setattr(webhook_settings, "allow_insecure_localhost", True)
    monkeypatch.setattr(webhook_settings, "timeout_s", 5.0)
    monkeypatch.setattr(webhook_settings, "connect_timeout_s", 2.0)
    return webhook_settings


def _dispatcher():
    from saas.webhooks.dispatcher import Dispatcher

    return Dispatcher(workers=1)


def _endpoint(db, user, url, events=None):
    from saas.webhooks import service

    endpoint, secret = service.create_endpoint(db, user, url, events=events)
    db.commit()
    return endpoint, secret


def _job(db, user, status="done", clips=2, kind="clip", clip_id=None):
    from saas.common import utcnow
    from saas.models.jobs import Clip, Job

    job = Job(user_id=user.id, status=status, stage=status, kind=kind, source_kind="url" if kind == "clip" else "clip",
              source_url="https://www.youtube.com/watch?v=abc", source_title="Talk", source_duration_s=600.0,
              options={"clips": clips}, finished_at=utcnow(), clip_id=clip_id,
              error_code=None if status == "done" else ("canceled" if status == "canceled" else "no_clips"),
              error_message=None if status == "done" else "Nothing.")
    db.add(job)
    db.flush()
    rows = []
    if status == "done" and kind == "clip":
        for i in range(clips):
            rows.append(Clip(job_id=job.id, user_id=user.id, idx=i, path=f"{user.id}/jobs/{job.id}/out/c{i}.mp4",
                             duration_s=20.0 + i, title=f"Clip {i}", hashtags=["#a"]))
        db.add_all(rows)
        db.flush()
        db.add(Clip(job_id=job.id, user_id=user.id, idx=0, path=f"{user.id}/jobs/{job.id}/out/c0_sq.mp4",
                    duration_s=20.0, aspect="1:1", primary_id=rows[0].id))
    db.commit()
    return job, rows


def _verify(body: bytes, header: str, secret: str) -> bool:
    """The docs' own Python snippet, run as written."""
    from saas.webhooks import docs

    ns: dict = {}
    exec(docs.VERIFY_PYTHON, ns)  # noqa: S102 - our own documentation
    return ns["verify"](body, header, secret)


# ---- endpoints and secrets ---------------------------------------------------------------------------------------

def test_creating_needs_a_paid_plan_and_the_secret_is_shown_once_and_sealed(client, hooks, saas_db, listener):
    from saas.models.webhooks import WebhookEndpoint
    from saas.webhooks import service

    make_user(saas_db, "free@example.com")
    h = login(client, "free@example.com")
    r = client.post("/api/webhooks", json={"url": listener.url}, headers=h)
    assert r.status_code == 403 and r.json()["error"] == "plan_required"

    make_user(saas_db, "pro@example.com", plan="studio")
    h = login(client, "pro@example.com")
    r = client.post("/api/webhooks", json={"url": listener.url, "description": "prod"}, headers=h)
    assert r.status_code == 201, r.text
    secret = r.json()["secret"]
    assert secret.startswith("whsec_") and len(secret) > 40
    assert r.json()["endpoint"]["events"] == ["job.completed", "job.failed", "job.canceled"]
    row = saas_db.query(WebhookEndpoint).one()
    assert secret not in row.secret_sealed and row.secret_sealed.startswith("v1.")
    assert service.signing_secrets(row) == [secret]
    listed = client.get("/api/webhooks").json()
    assert secret not in json.dumps(listed)
    assert listed["endpoints"][0]["secret_fingerprint"] == service.fingerprint(secret)
    assert {e["type"] for e in listed["events"]} == set(service.EVENT_TYPES)

    # A sealed blob copied onto another endpoint does not open there.
    from saas.models.core import User

    other, _ = _endpoint(saas_db, saas_db.get(User, row.user_id), listener.url.replace("/hooks/in", "/b"))
    other.secret_sealed = row.secret_sealed
    assert service.signing_secrets(other) == []


def test_without_csrf_the_app_route_refuses(client, hooks, saas_db, listener):
    make_user(saas_db, "c@example.com", plan="studio")
    login(client, "c@example.com")
    r = client.post("/api/webhooks", json={"url": listener.url})  # no X-CSRF-Token
    assert r.status_code == 403


@pytest.mark.parametrize("url, why", [
    ("http://hooks.example.com/x", "https"),
    ("https://user:pw@hooks.example.com/x", "user names"),
    ("https://10.0.0.5/x", "IP address"),
    ("https://[::1]/x", "IP address"),
    ("https://localhost/x", "public internet"),
    ("https://printer.local/x", "public internet"),
    ("https://metadata.google.internal/x", "public internet"),
    ("https://hooks.example.com:22/x", "port"),
    ("file:///etc/passwd", "https"),
    ("ftp://hooks.example.com/x", "https"),
    ("https://hooks.example.com/ü", "ASCII"),
    ("https://private.example.com/x", "private address"),
    ("https://127.0.0.1.nip.io/x", "private address"),
])
def test_urls_off_the_public_internet_are_refused(monkeypatch, core, url, why):
    from saas.auth.errors import ApiError
    from saas.jobs import ssrf
    from saas.webhooks import transport

    answers = {"hooks.example.com": ["93.184.216.34"], "private.example.com": ["93.184.216.34", "192.168.1.10"],
               "127.0.0.1.nip.io": ["127.0.0.1"]}
    monkeypatch.setattr(ssrf, "resolve_host", lambda host, port: answers.get(host, ["93.184.216.34"]))
    with pytest.raises(ApiError) as err:
        transport.validate_url(url)
    assert err.value.code == "invalid_url" and why.lower() in err.value.message.lower(), err.value.message


def test_a_public_https_url_is_rebuilt_clean(monkeypatch, core):
    from saas.config import settings
    from saas.jobs import ssrf
    from saas.webhooks import transport

    monkeypatch.setattr(ssrf, "resolve_host", lambda host, port: ["93.184.216.34"])
    # A-S7 (2026-12-25 audit): non-443 ports are refused outright (port-oracle hardening).
    with pytest.raises(Exception):
        transport.validate_url("HTTPS://Hooks.Example.com:8443/in?x=1#frag")
    assert transport.validate_url("https://hooks.example.com:443/in") == "https://hooks.example.com/in"
    assert transport.validate_url("HTTPS://Hooks.Example.com/in?x=1#frag") == "https://hooks.example.com/in?x=1"
    monkeypatch.setattr(settings, "public_url", "https://studio.example.com")
    with pytest.raises(Exception):
        transport.validate_url("https://studio.example.com/api/hook")  # this service's own address


def test_http_localhost_is_only_for_tests_and_never_in_prod(monkeypatch, hooks):
    from saas.auth.errors import ApiError
    from saas.config import settings
    from saas.webhooks import transport

    assert transport.validate_url("http://127.0.0.1:9999/x") == "http://127.0.0.1:9999/x"
    monkeypatch.setattr(settings, "env", "prod")
    with pytest.raises(ApiError):
        transport.validate_url("http://127.0.0.1:9999/x")


def test_endpoints_are_capped_rate_limited_and_private_to_their_owner(client, hooks, saas_db, listener, monkeypatch):
    make_user(saas_db, "cap@example.com", plan="studio")
    h = login(client, "cap@example.com")
    monkeypatch.setattr(hooks, "max_endpoints_per_user", 2)
    assert client.post("/api/webhooks", json={"url": listener.url + "1"}, headers=h).status_code == 201
    r = client.post("/api/webhooks", json={"url": listener.url + "1"}, headers=h)
    assert r.status_code == 409 and r.json()["error"] == "endpoint_exists"
    assert client.post("/api/webhooks", json={"url": listener.url + "2"}, headers=h).status_code == 201
    r = client.post("/api/webhooks", json={"url": listener.url + "3"}, headers=h)
    assert r.status_code == 409 and r.json()["error"] == "too_many_endpoints"
    eid = client.get("/api/webhooks").json()["endpoints"][0]["id"]

    make_user(saas_db, "other@example.com", plan="studio")
    h2 = login(client, "other@example.com")
    assert client.get(f"/api/webhooks/{eid}").status_code == 404
    assert client.delete(f"/api/webhooks/{eid}", headers=h2).status_code == 404
    assert client.post(f"/api/webhooks/{eid}/test", headers=h2).status_code == 404

    monkeypatch.setattr(hooks, "max_endpoints_per_user", 100)
    monkeypatch.setattr(hooks, "create_per_hour", 3)
    codes = [client.post("/api/webhooks", json={"url": f"{listener.url}x{i}"}, headers=h2).status_code
             for i in range(5)]
    assert codes[:3] == [201, 201, 201] and codes[3] == 429


def test_unknown_events_are_refused(client, hooks, saas_db, listener):
    make_user(saas_db, "ev@example.com", plan="studio")
    h = login(client, "ev@example.com")
    r = client.post("/api/webhooks", json={"url": listener.url, "events": ["job.exploded"]}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "invalid_events"
    r = client.post("/api/webhooks", json={"url": listener.url, "events": []}, headers=h)
    assert r.status_code == 400


# ---- delivery ----------------------------------------------------------------------------------------------------

def test_a_finished_job_is_delivered_once_signed_with_fresh_links(hooks, saas_db, listener):
    from saas.models.webhooks import WebhookDelivery
    from saas.webhooks import service

    user = make_user(saas_db, "d@example.com", plan="studio")
    endpoint, secret = _endpoint(saas_db, user, listener.url)
    job, clips = _job(saas_db, user)
    d = _dispatcher()
    out = d.tick(wait=True)
    assert out["events"] == 1 and out["sent"] == 1
    assert len(listener.requests) == 1
    req = listener.requests[0]
    assert req["path"] == "/hooks/in"
    sig = req["headers"]["webhook-signature"]
    assert sig.startswith("t=") and ",v1=" in sig
    assert _verify(req["body"], sig, secret), "the docs' Python snippet accepts our signature"
    assert not _verify(req["body"] + b" ", sig, secret) and not _verify(req["body"], sig, "whsec_wrong")
    body = json.loads(req["body"])
    assert body["type"] == "job.completed" and body["object"] == "event" and body["test"] is False
    assert req["headers"]["idempotency-key"] == body["id"] == req["headers"]["webhook-event-id"]
    assert req["headers"]["content-type"] == "application/json"
    shown = body["data"]["job"]
    assert shown["id"] == job.id and shown["status"] == "done" and len(shown["clips"]) == 2
    first = shown["clips"][0]
    assert "/files/clips/" in first["download_url"] and "sig=" in first["download_url"]
    assert first["links_expire_at"] > time.time() + 60
    assert [f["aspect"] for f in first["formats"]] == ["9:16", "1:1"]
    row = saas_db.query(WebhookDelivery).one()
    saas_db.refresh(row)
    assert row.status == "succeeded" and row.attempts == 1 and row.response_status == 200
    assert row.response_excerpt == '{"ok":true}' and row.request_excerpt.startswith('{"id":')
    saas_db.refresh(endpoint)
    assert endpoint.last_success_at is not None and endpoint.consecutive_failures == 0

    # Looking again (the overlap re-reads recent jobs) records nothing new and sends nothing.
    out = d.tick(wait=True)
    assert out["events"] == 0 and out["sent"] == 0 and len(listener.requests) == 1
    assert service.verify_signature(sig, req["body"], secret)


def test_failed_and_canceled_jobs_and_clip_ready_follow_each_endpoints_events(hooks, saas_db, listener):
    user = make_user(saas_db, "f@example.com", plan="studio")
    _endpoint(saas_db, user, listener.url, events=["job.failed", "clip.ready"])
    _job(saas_db, user, status="failed")
    _job(saas_db, user, status="canceled")  # not subscribed
    done, clips = _job(saas_db, user, status="done", clips=2)
    rerender, _ = _job(saas_db, user, status="done", kind="rerender", clip_id=clips[0].id)
    d = _dispatcher()
    for _ in range(5):
        d.tick(wait=True)
    types = sorted(json.loads(r["body"])["type"] for r in listener.requests)
    assert types == ["clip.ready", "clip.ready", "clip.ready", "job.failed"]
    ready = [json.loads(r["body"])["data"] for r in listener.requests if json.loads(r["body"])["type"] == "clip.ready"]
    assert {r["clip"]["id"] for r in ready} == {clips[0].id, clips[1].id}, "one per Short, never per extra frame"
    assert {r["job_id"] for r in ready} == {done.id, rerender.id}, "an editor version is its own clip.ready"
    failed = next(json.loads(r["body"]) for r in listener.requests if json.loads(r["body"])["type"] == "job.failed")
    assert failed["data"]["job"]["error"]["code"] == "no_clips" and failed["data"]["job"]["clips"] == []


def test_jobs_that_finished_before_the_endpoint_existed_are_not_sent(hooks, saas_db, listener):
    from saas.common import utcnow
    from saas.models.jobs import Job

    user = make_user(saas_db, "old@example.com", plan="studio")
    old, _ = _job(saas_db, user)
    old.finished_at = utcnow() - timedelta(minutes=2)
    saas_db.commit()
    _endpoint(saas_db, user, listener.url)
    assert _dispatcher().tick(wait=True)["sent"] == 0 and listener.requests == []
    assert saas_db.query(Job).count() == 1


def test_a_failing_endpoint_is_retried_on_schedule_then_switched_off(hooks, saas_db, listener, monkeypatch):
    from saas.common import utcnow
    from saas.models.webhooks import WebhookDelivery, WebhookEndpoint

    monkeypatch.setattr(hooks, "disable_after_failures", 3)
    listener.answer = lambda *a: (500, b"boom", {})
    user = make_user(saas_db, "fail@example.com", plan="studio")
    endpoint, _ = _endpoint(saas_db, user, listener.url)
    _job(saas_db, user)
    d = _dispatcher()
    before = utcnow()
    d.tick(wait=True)
    row = saas_db.query(WebhookDelivery).one()
    saas_db.refresh(row)
    assert row.status == "pending" and row.attempts == 1 and row.error == "http_error" and row.response_status == 500
    wait = (row.next_attempt_at - before).total_seconds()
    assert 50 <= wait <= 70, "the first retry waits about a minute"
    assert d.tick(wait=True)["sent"] == 0, "not due yet"

    def due():
        saas_db.query(WebhookDelivery).update({"next_attempt_at": utcnow() - timedelta(seconds=1)})
        saas_db.commit()

    for _ in range(3):
        due()
        d.tick(wait=True)
    saas_db.refresh(endpoint)
    assert endpoint.consecutive_failures == 4 and endpoint.status == "active", "too soon to give up (under 6 h)"
    endpoint.failing_since = utcnow() - timedelta(hours=7)
    saas_db.commit()
    due()
    d.tick(wait=True)
    saas_db.expire_all()
    endpoint = saas_db.get(WebhookEndpoint, endpoint.id)
    assert endpoint.status == "disabled" and endpoint.disabled_reason == "failing"
    from saas.webhooks import service

    assert "Turned off after" in service.notice(endpoint)
    sent = len(listener.requests)
    due()
    assert d.tick(wait=True)["sent"] == 0 and len(listener.requests) == sent, "an endpoint that is off gets nothing"

    # Fixed and switched back on: the waiting delivery goes out.
    listener.answer = lambda *a: (204, b"", {})
    endpoint.status, endpoint.disabled_reason = "active", None
    saas_db.commit()
    due()
    d.tick(wait=True)
    row = saas_db.query(WebhookDelivery).one()
    saas_db.refresh(row)
    assert row.status == "succeeded" and row.attempts == 6
    assert [e["status"] for e in row.attempt_log][-1] == 204 and len(row.attempt_log) == 6


def test_the_last_attempt_fails_the_delivery(hooks, saas_db, listener, monkeypatch):
    from saas.common import utcnow
    from saas.models.webhooks import WebhookDelivery

    monkeypatch.setattr(hooks, "retry_schedule", "60,60")
    listener.answer = lambda *a: (503, b"", {})
    user = make_user(saas_db, "last@example.com", plan="studio")
    _endpoint(saas_db, user, listener.url)
    _job(saas_db, user, status="canceled")
    d = _dispatcher()
    for _ in range(4):
        saas_db.query(WebhookDelivery).update({"next_attempt_at": utcnow() - timedelta(seconds=1)})
        saas_db.commit()
        d.tick(wait=True)
    row = saas_db.query(WebhookDelivery).one()
    saas_db.refresh(row)
    assert row.status == "failed" and row.attempts == 3 and len(listener.requests) == 3


def test_a_redirect_is_never_followed(hooks, saas_db, listener):
    from saas.models.webhooks import WebhookDelivery

    listener.answer = lambda *a: (302, b"", {"Location": "http://169.254.169.254/latest/meta-data/"})
    user = make_user(saas_db, "redir@example.com", plan="studio")
    _endpoint(saas_db, user, listener.url)
    _job(saas_db, user)
    _dispatcher().tick(wait=True)
    row = saas_db.query(WebhookDelivery).one()
    saas_db.refresh(row)
    assert row.error == "redirect" and row.response_status == 302 and len(listener.requests) == 1


def test_a_private_address_is_refused_before_and_at_connect_time(hooks, saas_db, listener, monkeypatch):
    """DNS that points a public-looking name at this machine: refused by the resolver check, and, with that check out
    of the way (a rebinding race), by app.clipper.netguard at the socket. The listener hears nothing either way."""
    from saas.jobs import ssrf
    from saas.models.webhooks import WebhookDelivery, WebhookEndpoint
    from saas.webhooks import service, transport

    monkeypatch.setattr(hooks, "allow_insecure_localhost", False)
    user = make_user(saas_db, "ssrf@example.com", plan="studio")
    # A-S7: non-443 ports are refused at validation now; use 443 so the DNS/socket layers are
    # what actually get exercised here.
    endpoint = WebhookEndpoint(id="whe_ssrf", user_id=user.id, url="https://hooks.example.com/in",
                               events=list(service.DEFAULT_EVENTS))
    service._set_secret(endpoint, service.new_secret())
    saas_db.add(endpoint)
    saas_db.commit()
    monkeypatch.setattr(ssrf, "resolve_host", lambda host, port: ["127.0.0.1"])
    result = transport.post(endpoint.url, b"{}", {})
    assert not result.ok and result.error == "blocked_address" and "127.0.0.1" not in result.message

    real = ssrf.is_public_address
    monkeypatch.setattr(ssrf, "is_public_address", lambda a: True)  # only the socket guard is left
    result = transport.post(endpoint.url, b"{}", {})
    assert not result.ok and result.error == "blocked_address"
    monkeypatch.setattr(ssrf, "is_public_address", real)

    _job(saas_db, user)
    _dispatcher().tick(wait=True)
    row = saas_db.query(WebhookDelivery).one()
    saas_db.refresh(row)
    assert row.error == "blocked_address" and listener.requests == []


def test_a_trickling_endpoint_is_cut_off_at_the_deadline(hooks, monkeypatch):
    from saas.webhooks import transport

    monkeypatch.setattr(hooks, "timeout_s", 1.0)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def trickle():
        conn, _ = srv.accept()
        conn.recv(65536)
        for ch in b"HTTP/1.1 200 OK\r\nX-Slow: " + b"a" * 200:
            if stop.is_set():
                break
            try:
                conn.send(bytes([ch]))
            except OSError:
                break
            time.sleep(0.05)
        conn.close()

    threading.Thread(target=trickle, daemon=True).start()
    started = time.monotonic()
    result = transport.post(f"http://127.0.0.1:{port}/x", b"{}", {})
    took = time.monotonic() - started
    stop.set()
    srv.close()
    assert not result.ok and result.error == "timeout" and took < 2.5, (result, took)


def test_a_huge_answer_is_read_only_up_to_the_cap(hooks, saas_db, listener, monkeypatch):
    from saas.webhooks import transport

    monkeypatch.setattr(hooks, "max_response_bytes", 4096)
    listener.answer = lambda *a: (200, b"x" * 3_000_000, {})
    result = transport.post(listener.url, b"{}", {})
    assert result.ok and result.status == 200 and len(result.body) == 4096


def test_proxy_settings_never_route_a_delivery(hooks, listener, monkeypatch):
    from saas.webhooks import transport

    monkeypatch.setenv("HTTP_PROXY", "http://10.0.0.1:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://10.0.0.1:3128")
    result = transport.post(listener.url, b"{}", {})
    assert result.ok and len(listener.requests) == 1


# ---- configuration ------------------------------------------------------------------------------------------------

def test_webhook_lease_must_outlive_the_sender_timeout():
    from pydantic import ValidationError

    from saas.webhooks.config import WebhookSettings

    defaults = WebhookSettings(_env_file=None)
    assert defaults.lease_seconds > defaults.timeout_s  # defaults stay unchanged and safe
    with pytest.raises(ValidationError) as exc:
        WebhookSettings(_env_file=None, lease_seconds=10, timeout_s=10)
    assert "lease" in str(exc.value).lower() and "timeout" in str(exc.value).lower()
    with pytest.raises(ValidationError):
        WebhookSettings(_env_file=None, lease_seconds=12, timeout_s=10)  # too little margin
    assert WebhookSettings(_env_file=None, lease_seconds=16, timeout_s=10).lease_seconds == 16


# ---- tests, the log, resend, rotation ----------------------------------------------------------------------------

def test_delivery_cursor_rejects_bogus_or_foreign_cursor(client, hooks, saas_db, listener):
    make_user(saas_db, "cur@example.com", plan="studio")
    h = login(client, "cur@example.com")
    first = client.post("/api/webhooks", json={"url": listener.url}, headers=h).json()["endpoint"]["id"]
    second = client.post("/api/webhooks", json={"url": listener.url + "/two"}, headers=h).json()["endpoint"]["id"]
    other_delivery = client.post(f"/api/webhooks/{second}/test", headers=h).json()["delivery"]["id"]

    def deliveries(endpoint, before):
        return client.get(f"/api/webhooks/{endpoint}/deliveries?before={before}", headers=h)

    r = deliveries(first, "nope")
    assert r.status_code == 400 and r.json()["error"] == "bad_cursor"
    r = deliveries(first, other_delivery)  # another endpoint's delivery is not a cursor here either
    assert r.status_code == 400 and r.json()["error"] == "bad_cursor"
    assert deliveries(second, other_delivery).status_code == 200


def test_a_test_event_is_sent_now_and_shows_in_the_log(client, hooks, saas_db, listener):
    make_user(saas_db, "t@example.com", plan="studio")
    h = login(client, "t@example.com")
    created = client.post("/api/webhooks", json={"url": listener.url}, headers=h).json()
    eid, secret = created["endpoint"]["id"], created["secret"]
    r = client.post(f"/api/webhooks/{eid}/test", json={"type": "job.completed"}, headers=h)
    assert r.status_code == 200, r.text
    delivery = r.json()["delivery"]
    assert delivery["status"] == "succeeded" and delivery["response_status"] == 200
    assert delivery["event"]["test"] is True and delivery["event"]["type"] == "job.completed"
    body = json.loads(listener.requests[0]["body"])
    assert body["test"] is True and body["data"]["job"]["id"].startswith("job_test_")
    assert _verify(listener.requests[0]["body"], listener.requests[0]["headers"]["webhook-signature"], secret)
    log = client.get(f"/api/webhooks/{eid}/deliveries").json()["deliveries"]
    assert [d["id"] for d in log] == [delivery["id"]]
    r = client.post(f"/api/webhooks/{eid}/deliveries/{delivery['id']}/resend", headers=h)
    assert r.status_code == 200 and r.json()["delivery"]["status"] == "succeeded"
    assert len(listener.requests) == 2
    assert json.loads(listener.requests[1]["body"])["id"] == body["id"], "a resend keeps the event id"
    for kind in ("job.failed", "job.canceled", "clip.ready", "credits.low"):
        assert client.post(f"/api/webhooks/{eid}/test", json={"type": kind}, headers=h).json()["delivery"]["status"] \
            == "succeeded"
    assert client.post(f"/api/webhooks/{eid}/test", json={"type": "nope"}, headers=h).status_code == 400


def test_a_failed_test_says_why_and_never_counts_against_the_endpoint(client, hooks, saas_db, listener):
    from saas.models.webhooks import WebhookEndpoint

    listener.answer = lambda *a: (401, b"bad signature", {})
    make_user(saas_db, "t2@example.com", plan="studio")
    h = login(client, "t2@example.com")
    eid = client.post("/api/webhooks", json={"url": listener.url}, headers=h).json()["endpoint"]["id"]
    delivery = client.post(f"/api/webhooks/{eid}/test", headers=h).json()["delivery"]
    assert delivery["status"] == "failed" and delivery["error"]["code"] == "http_error"
    assert delivery["response_body"] == "bad signature" and "401" in delivery["error"]["message"]
    row = saas_db.get(WebhookEndpoint, eid)
    saas_db.refresh(row)
    assert row.consecutive_failures == 0 and row.status == "active"


def test_rotation_signs_with_both_secrets_until_the_overlap_ends(client, hooks, saas_db, listener):
    make_user(saas_db, "rot@example.com", plan="studio")
    h = login(client, "rot@example.com")
    created = client.post("/api/webhooks", json={"url": listener.url}, headers=h).json()
    eid, old = created["endpoint"]["id"], created["secret"]
    r = client.post(f"/api/webhooks/{eid}/rotate", json={"expire_previous_after_hours": 24}, headers=h)
    new = r.json()["secret"]
    assert new != old and r.json()["endpoint"]["previous_secret_expires_at"]
    client.post(f"/api/webhooks/{eid}/test", headers=h)
    req = listener.requests[-1]
    header = req["headers"]["webhook-signature"]
    assert header.count("v1=") == 2 and _verify(req["body"], header, new) and _verify(req["body"], header, old)
    newest = client.post(f"/api/webhooks/{eid}/rotate", json={"expire_previous_after_hours": 0}, headers=h).json()
    client.post(f"/api/webhooks/{eid}/test", headers=h)
    req = listener.requests[-1]
    header = req["headers"]["webhook-signature"]
    assert header.count("v1=") == 1 and _verify(req["body"], header, newest["secret"])
    assert not _verify(req["body"], header, new)
    r = client.post(f"/api/webhooks/{eid}/rotate", json={"expire_previous_after_hours": 48}, headers=h)
    assert r.status_code == 422


def test_turning_off_and_on_from_the_app(client, hooks, saas_db, listener):
    make_user(saas_db, "toggle@example.com", plan="studio")
    h = login(client, "toggle@example.com")
    eid = client.post("/api/webhooks", json={"url": listener.url}, headers=h).json()["endpoint"]["id"]
    r = client.patch(f"/api/webhooks/{eid}", json={"enabled": False, "events": ["job.completed", "credits.low"]},
                     headers=h)
    shown = r.json()["endpoint"]
    assert shown["enabled"] is False and shown["disabled_reason"] == "owner" and shown["notice"]
    assert shown["events"] == ["job.completed", "credits.low"]
    shown = client.patch(f"/api/webhooks/{eid}", json={"enabled": True}, headers=h).json()["endpoint"]
    assert shown["enabled"] is True and shown["notice"] is None
    assert client.delete(f"/api/webhooks/{eid}", headers=h).json() == {"ok": True}
    assert client.get("/api/webhooks").json()["endpoints"] == []


# ---- the API, plans, accounts, credits ---------------------------------------------------------------------------

def test_the_v1_api_needs_the_opt_in_scopes(client, hooks, saas_db, listener):
    from saas.auth import keys

    assert "webhooks:write" not in keys.DEFAULT_SCOPES and "webhooks:write" in keys.ALL_SCOPES
    user = make_user(saas_db, "api@example.com", plan="studio")
    plain = {"Authorization": f"Bearer {make_key(saas_db, user)}"}
    r = client.post("/api/v1/webhooks", json={"url": listener.url}, headers=plain)
    assert r.status_code == 403 and r.json()["error"] == "insufficient_scope"
    assert client.get("/api/v1/webhooks", headers=plain).status_code == 403
    auth = {"Authorization": f"Bearer {make_key(saas_db, user, ['webhooks:read', 'webhooks:write'])}"}
    r = client.post("/api/v1/webhooks", json={"url": listener.url, "events": ["job.completed"]}, headers=auth)
    assert r.status_code == 201 and r.json()["secret"].startswith("whsec_")
    eid = r.json()["endpoint"]["id"]
    assert [e["id"] for e in client.get("/api/v1/webhooks", headers=auth).json()["endpoints"]] == [eid]
    assert client.post(f"/api/v1/webhooks/{eid}/test", headers=auth).json()["delivery"]["status"] == "succeeded"
    assert len(client.get(f"/api/v1/webhooks/{eid}/deliveries", headers=auth).json()["deliveries"]) == 1
    assert client.post(f"/api/v1/webhooks/{eid}/rotate", headers=auth).json()["secret"].startswith("whsec_")
    assert client.patch(f"/api/v1/webhooks/{eid}", json={"description": "ci"}, headers=auth).json()["endpoint"][
        "description"] == "ci"
    assert client.delete(f"/api/v1/webhooks/{eid}", headers=auth).status_code == 200


def test_a_plan_without_the_api_holds_deliveries_and_records_no_new_events(hooks, saas_db, listener):
    from saas.common import utcnow
    from saas.models.webhooks import OutboundEvent, WebhookDelivery

    user = make_user(saas_db, "lapse@example.com", plan="studio")
    _endpoint(saas_db, user, listener.url)
    _job(saas_db, user)
    d = _dispatcher()
    d.notice()  # recorded while the plan had the API
    user.plan_slug = "free"
    saas_db.commit()
    d.dispatch(wait=True)
    row = saas_db.query(WebhookDelivery).one()
    saas_db.refresh(row)
    assert row.status == "pending" and row.attempts == 0 and row.error == "plan_required"
    assert row.next_attempt_at > utcnow() + timedelta(minutes=50) and listener.requests == []
    _job(saas_db, user)
    d.tick(wait=True)
    assert saas_db.query(OutboundEvent).count() == 1


def test_deleting_the_account_forgets_every_endpoint(client, hooks, saas_db, listener):
    from saas.auth import service as auth_service
    from saas.models.webhooks import OutboundEvent, WebhookDelivery, WebhookEndpoint

    user = make_user(saas_db, "bye@example.com", plan="studio")
    _endpoint(saas_db, user, listener.url)
    _job(saas_db, user)
    _dispatcher().notice()
    assert saas_db.query(WebhookDelivery).count() == 1
    auth_service.delete_account(saas_db, user)
    saas_db.commit()
    assert saas_db.query(WebhookEndpoint).count() == 0 and saas_db.query(OutboundEvent).count() == 0
    assert saas_db.query(WebhookDelivery).count() == 0


def test_credits_low_fires_once_per_drop(hooks, saas_db, listener, monkeypatch):
    from saas.billing import ledger
    from saas.common import utcnow
    from saas.webhooks import dispatcher

    monkeypatch.setattr(hooks, "credits_low_threshold", 50)
    user = make_user(saas_db, "low@example.com", plan="studio", credits=100)
    _endpoint(saas_db, user, listener.url, events=["credits.low"])
    now = utcnow()
    assert dispatcher.check_credits(saas_db, now) == 0
    ledger.debit(saas_db, user.id, 70, kind="admin_adjust", idempotency_key="t1", note="spend")
    saas_db.commit()
    assert dispatcher.check_credits(saas_db, now) == 1
    assert dispatcher.check_credits(saas_db, now + timedelta(minutes=1)) == 0, "once per drop"
    ledger.grant(saas_db, user.id, 100, kind="admin_adjust", idempotency_key="t2")
    saas_db.commit()
    assert dispatcher.check_credits(saas_db, now + timedelta(minutes=2)) == 0
    ledger.debit(saas_db, user.id, 120, kind="admin_adjust", idempotency_key="t3", note="spend")
    saas_db.commit()
    assert dispatcher.check_credits(saas_db, now + timedelta(hours=1)) == 0, "never twice in 12 hours"
    assert dispatcher.check_credits(saas_db, now + timedelta(hours=13)) == 1
    saas_db.commit()
    d = _dispatcher()
    assert d.dispatch(wait=True) == 1, "one delivery in flight per endpoint"
    assert d.dispatch(wait=True) == 1
    bodies = [json.loads(r["body"]) for r in listener.requests]
    assert [b["type"] for b in bodies] == ["credits.low", "credits.low"]
    assert bodies[0]["data"]["threshold"] == 50 and bodies[0]["data"]["balance"] == 30


def test_old_deliveries_expire_and_are_pruned(hooks, saas_db, listener):
    from saas.common import utcnow
    from saas.models.webhooks import OutboundEvent, WebhookDelivery, WebhookEndpoint
    from saas.webhooks import dispatcher

    user = make_user(saas_db, "exp@example.com", plan="studio")
    endpoint, _ = _endpoint(saas_db, user, listener.url)
    _job(saas_db, user)
    _dispatcher().notice()
    endpoint = saas_db.get(WebhookEndpoint, endpoint.id)
    endpoint.status = "disabled"
    row = saas_db.query(WebhookDelivery).one()
    row.created_at = utcnow() - timedelta(hours=73)
    saas_db.commit()
    assert dispatcher.maintenance(saas_db)["expired"] == 1
    saas_db.refresh(row)
    assert row.status == "failed" and row.error == "expired"
    row.created_at = utcnow() - timedelta(days=31)
    saas_db.query(OutboundEvent).update({"created_at": utcnow() - timedelta(days=31)})
    saas_db.commit()
    assert dispatcher.maintenance(saas_db)["pruned"] == 1
    assert saas_db.query(OutboundEvent).count() == 0


# ---- the docs ----------------------------------------------------------------------------------------------------

def test_the_docs_list_every_webhook_route_and_scope():
    import re

    from fastapi.routing import APIRoute

    from saas.auth import keys
    from saas.webhooks import docs, routes

    served = {(m, re.sub(r"\{[^}]+\}", "{}", r.path)) for r in routes.v1_router.routes if isinstance(r, APIRoute)
              for m in r.methods}
    listed = {(m, "/api/v1" + re.sub(r"\{[^}]+\}", "{}", p)) for m, p, _w, _s in docs.ENDPOINTS}
    assert listed == served
    assert {s for s, _w in docs.SCOPES} <= set(keys.OPT_IN_SCOPES)
    session = {(m, re.sub(r"\{[^}]+\}", "{}", r.path).replace("/api/", "/api/v1/", 1))
               for r in routes.router.routes if isinstance(r, APIRoute) and not r.path.startswith("/api/v1/")
               for m in r.methods}
    assert session == served, "the app and the API manage webhooks the same way"


def test_the_api_page_explains_webhooks(client, core):
    page = client.get("/docs/api/").text
    assert "Webhook-Signature" in page and "hmac.compare_digest" in page and "crypto.timingSafeEqual" in page
    assert "job.completed" in page and "Idempotency-Key" in page and "5 minutes" in page


def test_the_node_snippet_accepts_a_real_signature(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed here (CI runs it)")
    from saas.webhooks import docs, service

    secret, body, t = service.new_secret(), json.dumps({"id": "evt_x", "type": "job.completed"}).encode(), \
        int(time.time())
    header = service.signature_header([secret], t, body)
    (tmp_path / "verify.mjs").write_text(docs.VERIFY_JS, encoding="utf-8")
    (tmp_path / "run.mjs").write_text(
        'import { verify } from "./verify.mjs";\n'
        f'const body = Buffer.from({json.dumps(body.decode())});\n'
        f'const ok = verify(body, {json.dumps(header)}, {json.dumps(secret)});\n'
        f'const bad = verify(Buffer.concat([body, Buffer.from(" ")]), {json.dumps(header)}, {json.dumps(secret)});\n'
        f'const old = verify(body, {json.dumps(service.signature_header([secret], t - 301, body))}, '
        f'{json.dumps(secret)});\n'
        'console.log(JSON.stringify([ok, bad, old]));\n', encoding="utf-8")
    out = subprocess.run([node, str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=60,
                         stdin=subprocess.DEVNULL)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == [True, False, False]


def test_one_endpoints_backlog_never_holds_back_another(hooks, saas_db):
    """A 30-Short job with clip.ready queues 31 deliveries at once: the next pick still serves every endpoint."""
    from saas.common import utcnow
    from saas.webhooks import dispatcher, service

    user_a = make_user(saas_db, "busy@example.com", plan="studio")
    user_b = make_user(saas_db, "quiet@example.com", plan="studio")
    a, _ = _endpoint(saas_db, user_a, "http://127.0.0.1:9/a")
    b, _ = _endpoint(saas_db, user_b, "http://127.0.0.1:9/b")
    for i in range(25):
        service.record_event(saas_db, user_a.id, "job.completed", f"t:a:{i}", data={}, endpoints=[a])
    service.record_event(saas_db, user_b.id, "job.completed", "t:b:0", data={}, endpoints=[b])
    saas_db.commit()
    from saas.models.webhooks import WebhookDelivery

    picked = dispatcher._due(saas_db, utcnow(), 2, set())
    owners = {saas_db.get(WebhookDelivery, d).endpoint_id for d in picked}
    assert owners == {a.id, b.id}
    assert dispatcher.claim(saas_db, picked[0])
    again = dispatcher._due(saas_db, utcnow(), 4, set())
    assert len(again) == 1, "an endpoint with a delivery in flight gets no second one"


def test_an_event_is_recorded_once_however_often_it_is_offered(hooks, saas_db):
    from saas.models.webhooks import OutboundEvent, WebhookDelivery
    from saas.webhooks import service

    user = make_user(saas_db, "once@example.com", plan="studio")
    endpoint, _ = _endpoint(saas_db, user, "http://127.0.0.1:9/once")
    first = service.record_event(saas_db, user.id, "job.completed", "job.completed:job_x", job_id="job_x",
                                 endpoints=[endpoint])
    second = service.record_event(saas_db, user.id, "job.completed", "job.completed:job_x", job_id="job_x",
                                  endpoints=[endpoint])
    saas_db.commit()
    assert first is not None and second is None
    assert saas_db.query(OutboundEvent).count() == 1 and saas_db.query(WebhookDelivery).count() == 1
