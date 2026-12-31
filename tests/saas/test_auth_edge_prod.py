"""Production mode and edge trust: init-prod secret, SQLite backups, prod refusing to start without a
secret, the SMTP mail test, and SAAS_TRUST_PROXY=edge (signed client IPs, origin refused)."""
from __future__ import annotations

import importlib.util
import ipaddress
import logging
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Request

from core_fixtures import core  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
SECRET = "edge-secret-for-tests-0123456789abcdef"


def _manage():
    spec = importlib.util.spec_from_file_location("saas_manage_t", ROOT / "scripts" / "saas_manage.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---- edge trust -----------------------------------------------------------------------------------

@pytest.fixture()
def edge(client, core, monkeypatch):
    from saas.common import client_ip

    monkeypatch.setattr(core, "trust_proxy", "edge")
    monkeypatch.setattr(core, "edge_secret", SECRET)
    if not any(getattr(r, "path", "") == "/__test_ip" for r in client.app.router.routes):
        @client.app.get("/__test_ip")
        def who(request: Request):
            return {"ip": client_ip(request), "leaked": [h for h in request.headers if h.startswith("x-ds-")]}
    return client


def signed(ip: str, *, secret: str = SECRET, minute_offset: int = 0, at_minute: int | None = None) -> dict:
    from saas.auth import edge as edge_mod

    minute = (int(time.time() // 60) if at_minute is None else at_minute) + minute_offset
    return {"X-DS-Edge-Auth": secret, "X-DS-Client-IP": ip, "X-DS-Client-Sig": edge_mod.client_sig(secret, ip, minute)}


def _freeze_edge_clock(monkeypatch, now: float = 1000 * 60 + 30) -> int:
    """Pin saas.auth.edge's clock to a mid-minute instant so signed offsets are exact (no minute-rollover flake)."""
    from saas.auth import edge as edge_mod

    monkeypatch.setattr(edge_mod, "time", SimpleNamespace(time=lambda: now))
    return int(now // 60)


def test_two_edge_clients_get_their_own_ips(edge):
    a = edge.get("/__test_ip", headers=signed("203.0.113.7")).json()
    b = edge.get("/__test_ip", headers=signed("2001:db8::42")).json()
    assert a == {"ip": "203.0.113.7", "leaked": []} and b["ip"] == "2001:db8::42"
    assert edge.get("/__test_ip", headers=signed("198.51.100.9", minute_offset=-2)).status_code == 200  # clock skew


def test_forged_or_stale_client_ip_is_refused(edge):
    h = signed("203.0.113.7")
    h["X-DS-Client-IP"] = "198.51.100.1"  # someone swapping the IP keeps the old signature
    r = edge.get("/__test_ip", headers=h)
    assert r.status_code == 403 and r.json()["error"] == "bad_client_ip"
    assert edge.get("/__test_ip", headers=signed("203.0.113.7", minute_offset=-12)).status_code == 403
    assert edge.get("/__test_ip", headers=signed("203.0.113.7", minute_offset=12)).status_code == 403
    assert edge.get("/__test_ip", headers=signed("203.0.113.7", secret="wrong-secret")).status_code == 403
    h = signed("203.0.113.7")
    del h["X-DS-Client-Sig"]
    assert edge.get("/__test_ip", headers=h).status_code == 403
    assert edge.get("/__test_ip", headers={**signed("203.0.113.7"), "X-DS-Client-IP": "not-an-ip"}).status_code == 403


def test_mapped_client_ip_accepts_the_folded_signature_form(edge):
    """#258: the proxy folds ::ffff:a.b.c.d to the dotted quad and signs that; the gate printed the mapped
    address in Python's form (::ffff:cb00:7107) and checked only that, so live requests got 403 bad_client_ip.
    A signature over either text form of the same address must pass, and the downstream client IP is the
    Python form of the received header whichever form matched."""
    from saas.auth import edge as edge_mod

    minute = int(time.time() // 60)
    folded = edge_mod.client_sig(SECRET, "203.0.113.7", minute)
    mapped = str(ipaddress.ip_address("::ffff:203.0.113.7"))
    for header in ("::ffff:203.0.113.7", "::FFFF:203.0.113.7", mapped):
        r = edge.get("/__test_ip", headers={"X-DS-Edge-Auth": SECRET, "X-DS-Client-IP": header,
                                            "X-DS-Client-Sig": folded})
        assert r.status_code == 200, header
        assert r.json() == {"ip": mapped, "leaked": []}, header
        # the Python-form signature (what an older proxy or the old gate expected) is accepted over the same header
        r = edge.get("/__test_ip", headers={"X-DS-Edge-Auth": SECRET, "X-DS-Client-IP": header,
                                            "X-DS-Client-Sig": edge_mod.client_sig(SECRET, mapped, minute)})
        assert r.status_code == 200 and r.json()["ip"] == mapped, header
    # the dotted-quad header keeps the dotted-quad downstream identity
    r = edge.get("/__test_ip", headers={"X-DS-Edge-Auth": SECRET, "X-DS-Client-IP": "203.0.113.7",
                                        "X-DS-Client-Sig": folded})
    assert r.status_code == 200 and r.json()["ip"] == "203.0.113.7"


def test_client_ip_accepts_raw_header_text_signature_and_refuses_others(edge):
    """The raw received text as signed (e.g. upper-case IPv6 from an older proxy) and the Python canonical
    form both verify for the same parsed address; a swapped address, other minute or tampered signature does not."""
    from saas.auth import edge as edge_mod

    minute = int(time.time() // 60)
    raw = "2001:DB8::1"
    r = edge.get("/__test_ip", headers={"X-DS-Edge-Auth": SECRET, "X-DS-Client-IP": raw,
                                        "X-DS-Client-Sig": edge_mod.client_sig(SECRET, raw, minute)})
    assert r.status_code == 200 and r.json() == {"ip": "2001:db8::1", "leaked": []}
    h = {"X-DS-Edge-Auth": SECRET, "X-DS-Client-IP": raw,
         "X-DS-Client-Sig": edge_mod.client_sig(SECRET, "2001:db8::1", minute)}
    assert edge.get("/__test_ip", headers=h).status_code == 200
    # tampered / wrong minute / swapped address (signature over the folded form, header a different mapped address)
    folded = edge_mod.client_sig(SECRET, "203.0.113.7", minute)
    bad = folded[:-1] + ("0" if folded[-1] != "0" else "1")
    for hdr in (
        {**h, "X-DS-Client-Sig": bad},
        {**h, "X-DS-Client-Sig": edge_mod.client_sig(SECRET, raw, minute - 12)},
        {"X-DS-Edge-Auth": SECRET, "X-DS-Client-IP": "::ffff:203.0.113.8", "X-DS-Client-Sig": folded},
        {"X-DS-Edge-Auth": SECRET, "X-DS-Client-IP": "198.51.100.9", "X-DS-Client-Sig": folded},
    ):
        r = edge.get("/__test_ip", headers=hdr)
        assert r.status_code == 403 and r.json()["error"] == "bad_client_ip", hdr


def test_verify_client_ip_unit_candidate_forms():
    from saas.auth import edge as edge_mod

    now = 1000 * 60 + 30
    mapped = str(ipaddress.ip_address("::ffff:203.0.113.7"))
    assert mapped != "203.0.113.7"
    # accepted forms for each received header: the folded dotted quad, Python's mapped form, and the header as received
    cases = {
        "::ffff:203.0.113.7": ("203.0.113.7", mapped, "::ffff:203.0.113.7"),
        "::FFFF:203.0.113.7": ("203.0.113.7", mapped, "::FFFF:203.0.113.7"),
        mapped: ("203.0.113.7", mapped),
        "203.0.113.7": ("203.0.113.7",),
    }
    for received, signed_texts in cases.items():
        for signed_text in signed_texts:
            sig = edge_mod.client_sig(SECRET, signed_text, 1000)
            assert edge_mod.verify_client_ip(SECRET, received, sig, now=now), (received, signed_text)
    # #282: a sig over the dotted-mapped text verifies for header `mapped` only when Python spells the mapped
    # address that way itself (the raw received form, 3.12.16+) — before that (3.12.1/3.12.10 hex form) the
    # dotted-mapped spelling is not among the header's accepted forms (raw, canonical, folded dotted quad).
    other = edge_mod.client_sig(SECRET, "::ffff:203.0.113.7", 1000)
    assert edge_mod.verify_client_ip(SECRET, mapped, other, now=now) is (mapped == "::ffff:203.0.113.7")
    sig = edge_mod.client_sig(SECRET, "203.0.113.7", 1000)
    assert len(sig) == 64
    for bad in (sig[:-1] + ("0" if sig[-1] != "0" else "1"), sig.upper(), "f" * 64, sig[:-2], ""):
        expected = bad == sig.upper()
        assert edge_mod.verify_client_ip(SECRET, "::ffff:203.0.113.7", bad, now=now) is expected, bad
    assert edge_mod.verify_client_ip(SECRET, "::ffff:203.0.113.7", sig, now=now + 11 * 60) is False
    assert edge_mod.verify_client_ip(SECRET, "::ffff:203.0.113.8", sig, now=now) is False


def test_verify_client_ip_accepts_skew_up_to_ten_minutes():
    """#258: the gate accepts a signature signed up to ±10 minutes from its own clock (origin drift, not
    tampering) and reports the matched offset; ±11 minutes, tampered signatures and another address are refused."""
    from saas.auth import edge as edge_mod

    now = 1000 * 60 + 30
    ip = "203.0.113.7"
    assert edge_mod.WINDOW_MINUTES == 10
    for off in range(-10, 11):
        sig = edge_mod.client_sig(SECRET, ip, 1000 + off)
        assert edge_mod.verify_client_ip(SECRET, ip, sig, now=now), off
        assert edge_mod.verify_client_ip_offset(SECRET, ip, sig, now=now) == off, off
        bad = sig[:-1] + ("0" if sig[-1] != "0" else "1")
        assert edge_mod.verify_client_ip(SECRET, ip, bad, now=now) is False, off
        assert edge_mod.verify_client_ip(SECRET, "203.0.113.8", sig, now=now) is False, off
    for off in (-11, 11, -120, 120):
        sig = edge_mod.client_sig(SECRET, ip, 1000 + off)
        assert edge_mod.verify_client_ip(SECRET, ip, sig, now=now) is False, off
        assert edge_mod.verify_client_ip_offset(SECRET, ip, sig, now=now) is None, off
    for off in (0, -10, 10):
        sig = edge_mod.client_sig(SECRET, ip, 1000 + off)
        assert edge_mod.verify_client_ip(SECRET, ip, sig, now=now + 21 * 60) is False, off
    assert edge_mod.verify_client_ip("", ip, edge_mod.client_sig(SECRET, ip, 1000), now=now) is False


def test_skewed_client_passes_at_gate_and_logs_clock_skew(edge, caplog, monkeypatch):
    """#258: a signer 5 minutes off the origin clock passes end-to-end; over ±2 minutes the gate warns."""
    minute = _freeze_edge_clock(monkeypatch)
    for off in (-5, 5):
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="saas.auth.edge"):
            r = edge.get("/__test_ip", headers=signed("203.0.113.7", minute_offset=off, at_minute=minute))
        assert r.status_code == 200 and r.json() == {"ip": "203.0.113.7", "leaked": []}, off
        msgs = [rec.getMessage() for rec in caplog.records if rec.levelno == logging.WARNING]
        assert any("clock skew" in m and f"{off:+d}" in m for m in msgs), (off, msgs)
        assert not any("203.0.113.7" in m for m in msgs), msgs
    for off in (0, 2, -2):
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="saas.auth.edge"):
            r = edge.get("/__test_ip", headers=signed("203.0.113.7", minute_offset=off, at_minute=minute))
        assert r.status_code == 200
        assert not any("clock skew" in rec.getMessage() for rec in caplog.records), off
    assert edge.get("/__test_ip", headers=signed("203.0.113.7", minute_offset=-12, at_minute=minute)).status_code == 403


def test_bad_client_ip_denial_logs_redacted_diagnostics(edge, caplog, monkeypatch):
    """#258: a bad_client_ip 403 logs form class, sig length/8-char prefix and any skewed match outside the
    accepted window — never the IP or the full signature."""
    from saas.auth import edge as edge_mod

    minute = _freeze_edge_clock(monkeypatch)
    sig = edge_mod.client_sig(SECRET, "203.0.113.7", minute - 60)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="saas.auth.edge"):
        r = edge.get("/__test_ip", headers={"X-DS-Edge-Auth": SECRET, "X-DS-Client-IP": "::ffff:203.0.113.7",
                                            "X-DS-Client-Sig": sig})
    assert r.status_code == 403 and r.json()["error"] == "bad_client_ip"
    text = caplog.text
    assert "edge bad_client_ip" in text and "ip_form=mapped" in text and "sig_len=64" in text, text
    assert f"sig_prefix={sig[:8]}" in text and "skew_minutes=-60" in text, text
    assert "203.0.113.7" not in text and "::ffff" not in text and sig not in text, text

    wrong = "f" * 64
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="saas.auth.edge"):
        r = edge.get("/__test_ip", headers={"X-DS-Edge-Auth": SECRET, "X-DS-Client-IP": "203.0.113.7",
                                            "X-DS-Client-Sig": wrong})
    assert r.status_code == 403 and r.json()["error"] == "bad_client_ip"
    text = caplog.text
    assert "ip_form=ipv4" in text and f"sig_prefix={wrong[:8]}" in text and "skew_minutes=None" in text, text
    assert "203.0.113.7" not in text and wrong not in text, text


def test_edge_install_warns_about_gate_window_and_time_sync(core, monkeypatch, caplog):
    from fastapi import FastAPI
    from saas.auth import edge as edge_mod

    monkeypatch.setattr(core, "trust_proxy", "edge")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="saas.auth.edge"):
        edge_mod.install(FastAPI())
    msgs = [rec.getMessage() for rec in caplog.records]
    assert any("±10" in m and "w32time" in m for m in msgs), msgs
    caplog.clear()
    monkeypatch.setattr(core, "trust_proxy", "none")
    with caplog.at_level(logging.WARNING, logger="saas.auth.edge"):
        edge_mod.install(FastAPI())
    assert not caplog.records


def test_origin_without_edge_auth_is_refused(edge, core, monkeypatch):
    r = edge.get("/__test_ip")
    assert r.status_code == 403 and r.json()["error"] == "edge_only"
    h = signed("203.0.113.7")
    h["X-DS-Edge-Auth"] = "guess"
    assert edge.get("/__test_ip", headers=h).status_code == 403
    assert edge.post("/auth/login", json={"email": "a@b.com", "password": "x"}).status_code == 403
    monkeypatch.setattr(core, "edge_secret", "")  # edge mode without a secret fails closed
    assert edge.get("/__test_ip", headers=signed("203.0.113.7")).status_code == 403


def test_edge_denials_carry_security_headers(edge, core, monkeypatch):
    """#182: EdgeGate is outermost, so its 403s bypass send_wrapper and must stamp the headers themselves."""
    r = edge.get("/__test_ip")
    assert r.status_code == 403 and r.json()["error"] == "edge_only"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"
    assert "strict-transport-security" not in r.headers
    h = signed("203.0.113.7")
    h["X-DS-Client-IP"] = "198.51.100.1"
    r = edge.get("/__test_ip", headers=h)
    assert r.status_code == 403 and r.json()["error"] == "bad_client_ip"
    assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"
    monkeypatch.setattr(core, "env", "prod")
    r = edge.get("/__test_ip")
    assert r.status_code == 403 and r.headers["strict-transport-security"].startswith("max-age=")


def test_the_proxys_country_is_the_one_billing_prices_in(edge):
    """X-DS-Client-Country (edge-app/src/proxy.js, from Cloudflare) becomes the CF-IPCountry billing reads; a
    CF-IPCountry the request carried itself is dropped, so only the signed proxy names the country."""
    from saas.common import client_country

    if not any(getattr(r, "path", "") == "/__test_cc" for r in edge.app.router.routes):
        @edge.app.get("/__test_cc")
        def cc(request: Request):
            return {"cc": client_country(request)}
    assert edge.get("/__test_cc", headers={**signed("203.0.113.7"), "X-DS-Client-Country": "IN"}).json() == {"cc": "IN"}
    assert edge.get("/__test_cc", headers={**signed("203.0.113.7"), "CF-IPCountry": "IN"}).json() == {"cc": None}
    assert edge.get("/__test_cc", headers={**signed("203.0.113.7"), "X-DS-Client-Country": "I1"}).json() == {"cc": None}


def test_edge_country_non_ascii_pair_is_omitted_not_crash(core, monkeypatch):
    """#290: a two-letter non-ASCII country (éé as raw latin-1 header bytes) passes isalpha()
    but cannot encode as ASCII; the gate must omit cf-ipcountry instead of raising out of the
    gate. Driven as a direct ASGI call because TestClient/httpx cannot encode such a header."""
    import asyncio

    from saas.auth import edge as edge_mod

    monkeypatch.setattr(core, "trust_proxy", "edge")
    monkeypatch.setattr(core, "edge_secret", SECRET)
    seen: dict = {}

    async def app(scope, receive, send):
        seen["headers"] = dict(scope["headers"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(msg):
        seen.setdefault("sent", []).append(msg)

    async def run(value: bytes):
        scope = {"type": "http", "method": "GET", "path": "/", "headers": [
            (b"x-ds-edge-auth", SECRET.encode()), (b"x-ds-client-ip", b"203.0.113.7"),
            (b"x-ds-client-sig", edge_mod.client_sig(SECRET, "203.0.113.7", int(time.time() // 60)).encode()),
            (b"x-ds-client-country", value)]}
        seen.clear()
        await edge_mod.EdgeGate(app)(scope, receive, send)
        assert seen["sent"][0]["status"] == 200  # passed through, no exception
        return seen["headers"].get(b"cf-ipcountry")

    assert asyncio.run(run(b"\xe9\xe9")) is None   # éé: omitted, not a crash
    assert asyncio.run(run(b"IN")) == b"IN"
    assert asyncio.run(run(b"in")) == b"IN"
    assert asyncio.run(run(b"I1")) is None
    assert asyncio.run(run(b"IND")) is None


def test_edge_headers_are_ignored_when_edge_mode_is_off(client, core):
    from saas.common import client_ip

    if not any(getattr(r, "path", "") == "/__test_ip2" for r in client.app.router.routes):
        @client.app.get("/__test_ip2")
        def who(request: Request):
            return {"ip": client_ip(request)}
    assert client.get("/__test_ip2", headers=signed("203.0.113.7")).json()["ip"] != "203.0.113.7"


# ---- production mode --------------------------------------------------------------------------------

def test_init_prod_writes_a_secret_once_and_never_prints_it(tmp_path, monkeypatch, capsys):
    env_file = tmp_path / ".env.saas"
    env_file.write_text("SAAS_PUBLIC_URL=https://example.com\nSAAS_SECRET_KEY=\n", encoding="utf-8")
    monkeypatch.setenv("SAAS_ENV_FILE", str(env_file))
    manage = _manage()
    assert manage.main(["init-prod"]) == 0
    text = env_file.read_text(encoding="utf-8")
    keys = [line.split("=", 1)[1] for line in text.splitlines() if line.startswith("SAAS_SECRET_KEY=")]
    assert len(keys) == 1 and len(keys[0]) >= 48 and "SAAS_PUBLIC_URL=https://example.com" in text
    out = capsys.readouterr()
    assert keys[0] not in out.out + out.err
    with pytest.raises(SystemExit):
        manage.main(["init-prod"])
    assert env_file.read_text(encoding="utf-8") == text  # untouched


def test_prod_refuses_to_start_without_a_secret(core, monkeypatch):
    from saas.auth.crypto import SecretKeyMissing
    from saas.main import create_app

    monkeypatch.setattr(core, "env", "prod")
    monkeypatch.setattr(core, "secret_key", "")
    with pytest.raises(SecretKeyMissing):
        create_app()


def test_sqlite_backup_is_consistent_and_pruned(tmp_path, monkeypatch, core):
    from saas.jobs import backup

    db_file = tmp_path / "live.db"
    con = sqlite3.connect(db_file)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE t (x INTEGER)")
    con.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(500)])
    con.commit()
    url = f"sqlite:///{db_file.as_posix()}"
    dest = tmp_path / "backups"
    made = [backup.run_backup(db_url=url, dest=dest, keep=2) for _ in range(3)]
    con.execute("INSERT INTO t VALUES (999)")  # the live DB keeps working while backed up
    con.commit()
    con.close()
    left = sorted(dest.glob("saas-*.db"))
    assert len(left) == 2 and made[-1] in left and made[0] not in left
    copy = sqlite3.connect(left[-1])
    assert copy.execute("SELECT count(*) FROM t").fetchone()[0] == 500
    copy.close()
    monkeypatch.setattr(core, "database_url", url)
    monkeypatch.setattr(core, "backup_dir", str(dest))
    assert backup.due() is False
    monkeypatch.setattr(core, "backup_every_hours", 0)
    assert backup.due() is True
    with pytest.raises(backup.BackupError):
        backup.run_backup(db_url="postgresql://x/y")


def test_mail_test_reports_smtp_failures_without_secrets(core, monkeypatch, capsys):
    import smtplib

    from saas.auth import mailer

    monkeypatch.setattr(core, "smtp_host", "smtp.gmail.com")
    monkeypatch.setattr(core, "smtp_user", "owner@gmail.com")
    monkeypatch.setattr(core, "smtp_password", "app-password-secret")
    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            sent["addr"] = (host, port)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context=None):
            sent["tls"] = True

        def login(self, user, password):
            if password != "right":
                raise smtplib.SMTPAuthenticationError(535, b"bad")

        def send_message(self, msg):
            sent["to"] = msg["To"]

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    ok, detail = mailer.send_test("me@example.com")
    assert not ok and "App Password" in detail and "app-password-secret" not in detail
    assert sent["addr"] == ("smtp.gmail.com", 587) and sent["tls"] is True
    monkeypatch.setattr(core, "smtp_password", "right")
    assert _manage().main(["mail-test", "me@example.com"]) == 0
    assert sent["to"] == "me@example.com" and "OK: sent via smtp.gmail.com:587" in capsys.readouterr().out


def test_several_smtp_senders_share_the_mail_and_a_refused_one_passes_it_on(core, monkeypatch):
    import smtplib

    from saas.auth import mailer

    monkeypatch.setattr(core, "smtp_host", "smtp-relay.brevo.com")
    monkeypatch.setattr(core, "smtp_user", "a@relay, b@relay")
    monkeypatch.setattr(core, "smtp_password", "key-a,key-b")
    logins = []
    refused = set()

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context=None):
            pass

        def login(self, user, password):
            logins.append((user, password))
            if user in refused:
                raise smtplib.SMTPAuthenticationError(535, b"bad")

        def send_message(self, msg):
            pass

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    for _ in range(4):
        assert mailer.send_test("me@example.com")[0]
    assert sorted(logins) == [("a@relay", "key-a")] * 2 + [("b@relay", "key-b")] * 2  # spread, each its own key
    logins.clear()
    refused.add("a@relay")
    assert mailer.send_test("me@example.com")[0] and mailer.send_test("me@example.com")[0]
    assert [u for u, _ in logins] == ["a@relay", "b@relay", "b@relay"]  # a rests after its refusal
    assert mailer._senders() == {"a@relay": "key-a", "b@relay": "key-b"}
    monkeypatch.setattr(core, "smtp_user", "one@gmail.com")
    monkeypatch.setattr(core, "smtp_password", "abcd efgh, ijkl")
    assert mailer._senders() == {"one@gmail.com": "abcd efgh, ijkl"}  # one sender keeps its password whole
