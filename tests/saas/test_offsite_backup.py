"""Encrypted off-site backups (saas/jobs/offsite.py): the encryption, the key file, resumable uploads, failure signals,
the admin card and recovery kit, and the restore's guards.

The site here is an httpx.MockTransport that answers like edge/functions/_lib/backup.js. The real Functions are
driven by the same commands in edge/test/backup.test.mjs (a full backup -> restore round trip).
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import sqlite3
import threading
import zipfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

TOKEN = "t" * 64
KEY = base64.urlsafe_b64encode(b"k" * 32).rstrip(b"=").decode()
URL = "https://site.test/api/backup"
ADMIN = SimpleNamespace(id="usr_admin", email="owner@example.com", role="admin", status="active")
CSRF = "c" * 32


class FakeSite:
    """The backup Function's contract, in memory: two-phase writes, chunk hashes, keep newest N by upload order."""

    def __init__(self, keep=12):
        self.keep = keep
        self.backups: dict[str, dict] = {}
        self.chunks: dict[tuple, bytes] = {}
        self.seq = 0
        self.puts: list[tuple] = []
        self.fail_put_after: int | None = None  # simulate the network dropping mid-upload
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"ok": False, "error": "unauthorized", "message": "x"})
        if self.status != 200:
            return httpx.Response(self.status, json={"ok": False, "error": "unavailable", "message": "x"})
        parts = [p for p in request.url.path.removeprefix("/api/backup").split("/") if p]
        m = request.method
        if not parts and m == "POST":
            b = json.loads(request.content)
            cur = self.backups.get(b["id"])
            if cur:
                if cur["sha256"] != b["sha256"]:
                    return httpx.Response(409, json={"ok": False, "error": "conflict", "message": "x"})
                have = [i for (bid, i) in self.chunks if bid == b["id"]]
                return httpx.Response(200, json={"ok": True, "id": b["id"], "complete": cur["complete"], "have": sorted(have)})
            self.seq += 1
            self.backups[b["id"]] = {**b, "seq": self.seq, "complete": False}
            return httpx.Response(201, json={"ok": True, "id": b["id"], "complete": False, "have": []})
        if not parts and m == "GET":
            rows = sorted((b for b in self.backups.values() if b["complete"]), key=lambda b: -b["seq"])
            return httpx.Response(200, json={"ok": True, "keep": self.keep, "backups": rows})
        bid = parts[0]
        b = self.backups.get(bid)
        if b is None:
            return httpx.Response(404, json={"ok": False, "error": "not_found", "message": "x"})
        if len(parts) == 1:
            ch = [{"idx": i, "sha256": hashlib.sha256(d).hexdigest(), "size": len(d)}
                  for (x, i), d in sorted(self.chunks.items()) if x == bid]
            return httpx.Response(200, json={"ok": True, "backup": b, "chunks": ch})
        if parts[1] == "complete":
            if len([1 for (x, _) in self.chunks if x == bid]) != b["chunks"]:
                return httpx.Response(409, json={"ok": False, "error": "incomplete", "message": "x"})
            b["complete"] = True
            done = sorted((x for x in self.backups.values() if x["complete"]), key=lambda x: -x["seq"])
            pruned = [x["id"] for x in done[self.keep:]]
            for p in pruned:
                del self.backups[p]
            return httpx.Response(200, json={"ok": True, "id": bid, "complete": True, "kept": min(len(done), self.keep),
                                             "keep": self.keep, "pruned": pruned})
        idx = int(parts[1])
        if m == "PUT":
            if self.fail_put_after is not None and len(self.puts) >= self.fail_put_after:
                raise httpx.ConnectError("network down")
            data = request.content
            assert hashlib.sha256(data).hexdigest() == request.headers["x-content-sha256"]
            self.puts.append((bid, idx))
            self.chunks[(bid, idx)] = data
            return httpx.Response(200, json={"ok": True, "idx": idx})
        data = self.chunks[(bid, idx)]
        return httpx.Response(200, content=data, headers={"x-content-sha256": hashlib.sha256(data).hexdigest()})


def make_db(path: Path, users: int = 30) -> Path:
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT)")
    con.execute("CREATE TABLE payments (id INTEGER PRIMARY KEY, amount INTEGER)")
    con.executemany("INSERT INTO users (email) VALUES (?)", [(f"u{i}@example.com",) for i in range(users)])
    con.executemany("INSERT INTO payments (amount) VALUES (?)", [(i,) for i in range(users * 3)])
    con.commit()
    con.close()
    return path


@pytest.fixture()
def off(monkeypatch, tmp_path, saas_db):
    from saas.jobs import backup, offsite

    for name in (offsite.URL_ENV, offsite.TOKEN_ENV, offsite.KEY_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SAAS_ENV_FILE", "")
    monkeypatch.setattr(offsite.offsite_settings, "url", URL)
    monkeypatch.setattr(offsite.offsite_settings, "token", TOKEN)
    monkeypatch.setattr(offsite.offsite_settings, "key", KEY)
    monkeypatch.setattr(offsite.offsite_settings, "chunk_kb", 4)
    site = FakeSite()
    monkeypatch.setattr(offsite, "_transport", httpx.MockTransport(site))
    pending = tmp_path / "offsite"
    pending.mkdir()
    monkeypatch.setattr(offsite, "_pending_dir", lambda db_file=None: pending)
    source = make_db(tmp_path / "source.db")

    def fake_run_backup(dest=None, keep=None, db_url=None):  # the snapshot step, on a file database
        out = Path(dest) / "saas-snap.db"
        out.write_bytes(source.read_bytes())
        return out

    monkeypatch.setattr(backup, "run_backup", fake_run_backup)
    return SimpleNamespace(mod=offsite, site=site, pending=pending, source=source, tmp=tmp_path)


def _state(db):
    from saas.models.ops import OffsiteBackupState

    db.expire_all()
    return db.get(OffsiteBackupState, "offsite")


# ---- crypto and the key ---------------------------------------------------------------------------------------------
def test_seal_round_trip_and_what_it_refuses():
    from saas.jobs import offsite

    key, other = b"a" * 32, b"b" * 32
    blob = offsite.seal(b"hello database", key, "saas-1")
    assert blob[:8] == offsite.MAGIC and b"hello" not in blob
    assert offsite.unseal(blob, key, "saas-1") == b"hello database"
    with pytest.raises(offsite.WrongKey, match="made with key"):
        offsite.unseal(blob, other, "saas-1")
    with pytest.raises(offsite.OffsiteError, match="authenticity"):
        offsite.unseal(blob, key, "saas-2")  # the id is bound in: a file cannot pose as another backup
    tampered = bytearray(blob)
    tampered[-1] ^= 1
    with pytest.raises(offsite.OffsiteError, match="authenticity"):
        offsite.unseal(bytes(tampered), key, "saas-1")
    with pytest.raises(offsite.OffsiteError):
        offsite.parse_key("too-short")


def test_key_is_generated_once_into_the_env_file_and_never_replaced(tmp_path, monkeypatch):
    from saas.jobs import offsite

    monkeypatch.delenv(offsite.KEY_ENV, raising=False)
    monkeypatch.setattr(offsite.offsite_settings, "key", "")
    env = tmp_path / ".env.saas"
    env.write_bytes(b"SAAS_BRAND_NAME=x\r\nSAAS_SECRET_KEY=abc\r\n")
    monkeypatch.setenv("SAAS_ENV_FILE", str(env))
    keys = []
    threads = [threading.Thread(target=lambda: keys.append(offsite.ensure_key())) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    text = env.read_bytes().decode("utf-8")
    assert len(set(keys)) == 1, "every process uses the key that is on disk"
    assert text.count(offsite.KEY_ENV + "=") == 1 and "SAAS_SECRET_KEY=abc" in text and "\r\n" in text
    assert len(offsite.parse_key(keys[0])) == 32
    monkeypatch.delenv(offsite.KEY_ENV, raising=False)
    assert offsite.ensure_key() == keys[0]


def test_never_writes_the_owners_env(tmp_path):
    from saas.jobs import offsite

    with pytest.raises(offsite.OffsiteError, match="owner's .env"):
        offsite.write_env_value(tmp_path / ".env", offsite.KEY_ENV, "x")


def test_without_an_env_file_no_key_is_made(monkeypatch):
    from saas.jobs import offsite

    monkeypatch.delenv(offsite.KEY_ENV, raising=False)
    monkeypatch.setattr(offsite.offsite_settings, "key", "")
    monkeypatch.setenv("SAAS_ENV_FILE", "")
    assert offsite.ensure_key() is None


def test_off_until_configured(off, monkeypatch, saas_db):
    monkeypatch.setattr(off.mod.offsite_settings, "token", "short")
    assert off.mod.run_once(force=True)["skipped"].startswith("off: no SAAS_OFFSITE_BACKUP_TOKEN")
    monkeypatch.setattr(off.mod.offsite_settings, "token", TOKEN)
    monkeypatch.setattr(off.mod.offsite_settings, "url", "ftp://site.test/x")
    assert "https" in off.mod.problem()


# ---- uploads --------------------------------------------------------------------------------------------------------
def test_upload_stores_ciphertext_and_records_the_run(off, saas_db):
    out = off.mod.run_once()
    assert out.get("id") and not out.get("error"), out
    st = _state(saas_db)
    assert st.last_ok_id == out["id"] and st.last_ok_size == out["size"] and st.kept == 1 and st.key_id
    assert list(off.pending.iterdir()) == [], "the pending file goes once the site has it"
    stored = off.site.backups[out["id"]]
    assert stored["complete"] and stored["key_id"] == off.mod.key_id(off.mod.parse_key(KEY))
    joined = b"".join(d for (bid, _), d in sorted(off.site.chunks.items()) if bid == out["id"])
    assert b"SQLite format 3" not in joined and b"u1@example.com" not in joined
    assert off.mod.run_once() == {"skipped": "not due"}


def test_a_dropped_upload_resumes_with_only_the_missing_chunks(off, saas_db, monkeypatch):
    import os

    con = sqlite3.connect(str(off.source))  # incompressible rows, so the upload takes several 4 KB chunks
    con.execute("CREATE TABLE noise (b BLOB)")
    con.executemany("INSERT INTO noise VALUES (?)", [(os.urandom(1000),) for _ in range(20)])
    con.commit()
    con.close()
    off.site.fail_put_after = 1
    first = off.mod.run_once(force=True)
    assert "site unreachable (ConnectError)" in first["error"]
    pending = sorted(p.name for p in off.pending.iterdir())
    assert len(pending) == 2, "the encrypted file waits on disk for the retry"
    sent_before = list(off.site.puts)
    off.site.fail_put_after = None
    second = off.mod.run_once(force=True)
    assert second.get("id") and second["resumed"] is True
    again = off.site.puts[len(sent_before):]
    assert sent_before[0] not in again, "a chunk the site has is not sent twice"
    assert len(off.site.backups) == 1


def test_a_backup_bigger_than_the_sites_limit_is_refused_clearly(off, saas_db, monkeypatch):
    monkeypatch.setattr(off.mod, "MAX_SIZE", 1024)
    with pytest.raises(off.mod.OffsiteError, match="DB too large for off-site backup"):
        off.mod.prepare(off.mod.creds())
    assert list(off.pending.iterdir()) == [], "an oversized pending backup is not left on disk"
    out = off.mod.run_once(force=True)
    assert "DB too large for off-site backup" in (out.get("error") or ""), out
    st = _state(saas_db)
    assert "DB too large for off-site backup" in (st.last_error or "")
    assert "DB too large for off-site backup" in (off.mod.status(saas_db)["last_error"] or "")


def test_upload_streams_the_pending_file_in_chunks_without_reading_it_whole(off, saas_db, monkeypatch):
    from pathlib import Path

    real_read_bytes = Path.read_bytes

    def guarded(self):
        if self.suffix == ".dsb":
            raise AssertionError("the whole pending backup was read into memory")
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", guarded)
    site = off.site
    seen = []

    def spy(request):
        if request.method == "PUT":
            seen.append(len(request.content))
        return site(request)

    monkeypatch.setattr(off.mod, "_transport", httpx.MockTransport(spy))
    out = off.mod.run_once(force=True)
    assert out.get("id") and not out.get("error"), out
    assert seen and max(seen) <= 4096 and sum(seen) == out["size"], seen
    assert off.site.backups[out["id"]]["complete"]


def test_failures_are_logged_once_a_day_and_retried_on_their_own_clock(off, saas_db, caplog):
    off.site.status = 503
    caplog.set_level(logging.WARNING, logger="saas.offsite")
    first = off.mod.run_once()
    assert first["error"] == "site answered 503 unavailable" and first.get("logged") is True
    assert off.mod.run_once() == {"skipped": "not due"}, "the retry waits SAAS_OFFSITE_BACKUP_RETRY_MINUTES"
    second = off.mod.run_once(force=True)
    assert second.get("error") and not second.get("logged")
    assert sum("off-site backup failed" in r.getMessage() for r in caplog.records) == 1
    st = _state(saas_db)
    assert st.last_error == "site answered 503 unavailable" and st.failing_since is not None
    assert TOKEN not in caplog.text and KEY not in caplog.text


def test_a_good_upload_clears_the_failure(off, saas_db):
    off.site.status = 503
    off.mod.run_once(force=True)
    off.site.status = 200
    assert off.mod.run_once(force=True).get("id")
    st = _state(saas_db)
    assert st.last_error is None and st.failing_since is None


def test_old_backups_are_pruned_by_the_site_and_the_card_shows_the_count(off, saas_db):
    off.site.keep = 2
    for _ in range(3):
        assert off.mod.run_once(force=True).get("id")
    assert len([b for b in off.site.backups.values() if b["complete"]]) == 2
    s = off.mod.status(saas_db)
    assert s["on"] and s["kept"] == 2 and s["keep"] == 2 and s["site"] == "site.test"


def test_alert_after_a_day_without_a_good_backup_once_a_day(off, saas_db, monkeypatch):
    from saas import alerts
    from saas.common import utcnow

    sent = []
    monkeypatch.setattr(alerts, "send", lambda title, msg, **k: sent.append((title, msg)) or True)
    off.site.status = 503
    off.mod.run_once(force=True)
    assert off.mod.check_alert() is None, "not yet a day"
    later = utcnow() + timedelta(hours=25)
    assert off.mod.check_alert(later) and len(sent) == 1
    assert "overdue" in sent[0][0] and "site answered 503" in sent[0][1] and TOKEN not in sent[0][1]
    assert off.mod.check_alert(later + timedelta(hours=1)) is None, "once a day"
    assert off.mod.check_alert(later + timedelta(hours=26)) and len(sent) == 2


def test_ntfy_alert_sender(monkeypatch):
    from saas import alerts

    got = []
    monkeypatch.setattr(alerts.alert_settings, "ntfy_topic", "secret-topic-name")
    monkeypatch.setattr(alerts, "_transport", httpx.MockTransport(
        lambda r: got.append(r) or httpx.Response(200, json={})))
    assert alerts.send("Title\nwith newline", "body") is True
    assert got[0].url.path == "/secret-topic-name" and got[0].headers["title"] == "Title with newline"
    monkeypatch.setattr(alerts.alert_settings, "ntfy_topic", "")
    assert alerts.send("t", "b") is False


# ---- the admin card and the recovery kit ----------------------------------------------------------------------------
def _admin(client):
    from saas.admin import guard

    client.app.dependency_overrides[guard.require_admin] = lambda: ADMIN
    client.cookies.set("sid", "s")
    client.cookies.set("csrf", CSRF)


def test_backups_card_and_recovery_kit(off, client, saas_db):
    from saas.models.security import AuditLog

    _admin(client)
    page = client.get("/admin").text
    assert "Backups" in page and "Download the recovery kit" in page and "No off-site backup yet" in page
    off.mod.run_once(force=True)
    kit = client.get("/admin/backups/recovery-kit.txt")
    assert kit.status_code == 200 and kit.headers["cache-control"] == "no-store"
    assert "attachment" in kit.headers["content-disposition"]
    vals = off.mod.parse_kit(_write(off.tmp / "kit.txt", kit.text))
    assert vals == {off.mod.URL_ENV: URL, off.mod.TOKEN_ENV: TOKEN, off.mod.KEY_ENV: KEY}
    assert "restore-offsite --kit recovery-kit.txt --out saas.db" in kit.text
    audit = saas_db.query(AuditLog).filter_by(action="backup_recovery_kit").one()
    assert TOKEN not in json.dumps(audit.detail) and KEY not in json.dumps(audit.detail)
    page = client.get("/admin").text
    assert "Recovery kit downloaded" in page and "kept on site.test" in page


def test_card_says_why_backups_are_off(off, client, monkeypatch):
    monkeypatch.setattr(off.mod.offsite_settings, "token", "")
    _admin(client)
    assert "Off-site backups are off: no SAAS_OFFSITE_BACKUP_TOKEN" in client.get("/admin").text
    assert client.get("/admin/backups/recovery-kit.txt").status_code == 409


def test_recovery_kit_failure_is_audited_and_never_mints_a_key(off, client, monkeypatch, saas_db, tmp_path):
    """#75: a failed kit download leaves an audit row and does not write a new backup key."""
    from saas.models.security import AuditLog

    env = tmp_path / ".env.saas"
    env.write_text("SAAS_SECRET_KEY=abc\n", encoding="utf-8")
    monkeypatch.setenv("SAAS_ENV_FILE", str(env))
    monkeypatch.delenv(off.mod.KEY_ENV, raising=False)
    monkeypatch.setattr(off.mod.offsite_settings, "key", "")
    monkeypatch.setattr(off.mod.offsite_settings, "token", "")
    _admin(client)
    r = client.get("/admin/backups/recovery-kit.txt")
    assert r.status_code == 409
    assert env.read_text(encoding="utf-8") == "SAAS_SECRET_KEY=abc\n"
    row = saas_db.query(AuditLog).filter_by(action="backup_recovery_kit").one()
    assert row.actor_email == ADMIN.email and row.detail.get("ok") is False and row.detail.get("error")


def test_recovery_kit_needs_the_admin(off, client):
    r = client.get("/admin/backups/recovery-kit.txt", headers={"Accept": "application/json"}, follow_redirects=False)
    assert r.status_code in (401, 403, 303) and KEY not in r.text


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


# ---- restore --------------------------------------------------------------------------------------------------------
def test_restore_round_trip_with_the_fake_site(off, saas_db):
    off.mod.run_once(force=True)
    c = off.mod.creds()
    out = off.tmp / "restored.db"
    res = off.mod.restore(out=out, c=c)
    assert res["integrity"] == "ok" and res["tables"] == {"users": 30, "payments": 90}
    assert out.read_bytes() == off.source.read_bytes()


def test_restore_never_overwrites_and_never_replaces_a_running_apps_db(off, saas_db, monkeypatch):
    from saas.jobs import backup

    off.mod.run_once(force=True)
    c = off.mod.creds()
    live = make_db(off.tmp / "live.db", users=3)
    with pytest.raises(off.mod.OffsiteError, match="pass --replace"):
        off.mod.restore(out=live, c=c)
    monkeypatch.setattr(backup, "sqlite_path", lambda url=None: live.resolve())
    monkeypatch.setattr(off.mod, "app_running", lambda *a, **k: True)
    with pytest.raises(off.mod.OffsiteError, match="app is running"):
        off.mod.restore(out=live, c=c, replace=True)
    assert off.mod.table_counts(live)["users"] == 3
    monkeypatch.setattr(off.mod, "app_running", lambda *a, **k: False)
    Path(str(live) + "-wal").write_bytes(b"stale")
    res = off.mod.restore(out=live, c=c, replace=True)
    assert off.mod.table_counts(live)["users"] == 30
    assert not Path(str(live) + "-wal").exists(), "a stale WAL would replay onto the restored file"
    assert off.mod.table_counts(Path(res["set_aside"]))["users"] == 3, "the old database is kept"


def test_restore_rechecks_app_running_immediately_before_swap(off, saas_db, monkeypatch):
    """#190: the app can start during the download; it is checked again right before the live DB is swapped."""
    from saas.jobs import backup

    off.mod.run_once(force=True)
    c = off.mod.creds()
    live = make_db(off.tmp / "live.db", users=3)
    monkeypatch.setattr(backup, "sqlite_path", lambda url=None: live.resolve())
    calls = []

    def app_running(*a, **k):
        calls.append(1)
        return len(calls) > 1  # stopped at the early check, started by swap time

    monkeypatch.setattr(off.mod, "app_running", app_running)
    with pytest.raises(off.mod.OffsiteError, match="app is running"):
        off.mod.restore(out=live, c=c, replace=True)
    assert len(calls) == 2
    assert off.mod.table_counts(live)["users"] == 3
    assert not list(off.tmp.glob("live.pre-restore-*"))
    assert not list(off.tmp.glob("*.restore-part"))


def test_restore_uses_a_unique_temp_name(off, saas_db, monkeypatch):
    """#190: two restores into the same folder must not share one predictable .restore-part file."""
    off.mod.run_once(force=True)
    c = off.mod.creds()
    real_verify = off.mod._verify_db
    seen = []

    def spy(path):
        seen.extend(p.name for p in path.parent.glob("*.restore-part"))
        return real_verify(path)

    monkeypatch.setattr(off.mod, "_verify_db", spy)
    off.mod.restore(out=off.tmp / "r.db", c=c)
    assert seen and all(n != "r.db.restore-part" for n in seen), seen


def test_two_restores_in_the_same_second_keep_both_pre_restore_copies(off, saas_db, monkeypatch):
    """#190: same-second restores keep distinct pre-restore safety copies instead of overwriting the earlier one."""
    from datetime import datetime, timezone

    from saas.jobs import backup

    off.mod.run_once(force=True)
    c = off.mod.creds()
    live = make_db(off.tmp / "live.db", users=3)
    monkeypatch.setattr(backup, "sqlite_path", lambda url=None: live.resolve())
    monkeypatch.setattr(off.mod, "app_running", lambda *a, **k: False)
    monkeypatch.setattr(off.mod, "_now", lambda: datetime(2026, 12, 27, 12, 0, 0, tzinfo=timezone.utc))
    first = off.mod.restore(out=live, c=c, replace=True)
    second = off.mod.restore(out=live, c=c, replace=True)
    assert first["set_aside"] and second["set_aside"]
    assert first["set_aside"] != second["set_aside"]
    assert off.mod.table_counts(Path(first["set_aside"]))["users"] == 3, "the original database is still kept"
    assert off.mod.table_counts(live)["users"] == 30


def test_restore_writes_env_atomically_with_unique_same_second_asides(off, saas_db, tmp_path, monkeypatch):
    """#190: the settings file is replaced from a temp file and same-second restores keep distinct env asides."""
    from datetime import datetime, timezone

    from saas.jobs import offsite

    c = off.mod.creds()
    db_bytes = off.source.read_bytes()
    manifest = json.dumps({"db_sha256": hashlib.sha256(db_bytes).hexdigest(),
                           "tables": {"users": 30, "payments": 90}}).encode()

    def publish_env(backup_id, env_bytes):
        bundle = _zip({"manifest.json": manifest, "saas.db": db_bytes, offsite.ENV_NAME_IN_BUNDLE: env_bytes})
        _publish(off, c, backup_id, bundle)

    monkeypatch.setattr(off.mod, "_now", lambda: datetime(2026, 12, 27, 12, 0, 0, tzinfo=timezone.utc))
    publish_env("saas-env1", b"ENV=one\n")
    publish_env("saas-env2", b"ENV=two\n")
    env_out = tmp_path / ".env.saas"
    env_out.write_bytes(b"OLD=1\n")
    out = off.tmp / "restored-env.db"

    off.mod.restore(out=out, c=c, backup_id="saas-env1", env_out=env_out, replace=True)
    assert env_out.read_bytes() == b"ENV=one\n"
    off.mod.restore(out=out, c=c, backup_id="saas-env2", env_out=env_out, replace=True)
    assert env_out.read_bytes() == b"ENV=two\n"
    asides = sorted(tmp_path.glob(".env.saas.pre-restore-*"))
    assert len(asides) == 2, asides
    assert sorted(p.read_bytes() for p in asides) == [b"ENV=one\n", b"OLD=1\n"], "the original env safety copy is kept"
    assert not list(tmp_path.glob(".env.saas.*.tmp*")), "no temp file is left behind"


def test_restore_detects_a_damaged_chunk(off, saas_db):
    out = off.mod.run_once(force=True)
    key = next(k for k in off.site.chunks if k[0] == out["id"])
    off.site.chunks[key] = b"x" + off.site.chunks[key][1:]
    with pytest.raises(off.mod.OffsiteError):
        off.mod.restore(out=off.tmp / "r.db", c=off.mod.creds())
    assert not (off.tmp / "r.db").exists()


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _publish(off, c, backup_id: str, bundle: bytes) -> None:
    """Seal any bundle with the real key and upload it like a (buggy) producer would."""
    blob = off.mod.seal(bundle, c.key, backup_id)
    path = off.pending / f"{backup_id}.dsb"
    path.write_bytes(blob)
    chunk = 4096
    meta = {"id": backup_id, "created_at": "2026-12-27T00:00:00Z", "size": len(blob),
            "sha256": hashlib.sha256(blob).hexdigest(), "chunk_size": chunk,
            "chunks": -(-len(blob) // chunk), "key_id": off.mod.key_id(c.key), "format": off.mod.FORMAT}
    off.mod.upload(c, meta, path)


def test_restore_reports_malformed_authenticated_bundles_as_offsite_error(off, saas_db):
    """Issue #107: a validly-sealed bundle with a broken zip/manifest/database is an OffsiteError, never a raw
    KeyError/BadZipFile/DatabaseError, and never touches the target."""
    from saas.jobs import offsite

    c = off.mod.creds()
    garbage = b"this is definitely not a sqlite database"
    manifest = json.dumps({"db_sha256": hashlib.sha256(garbage).hexdigest(), "tables": {}}).encode()
    cases = {
        "saas-badzip": b"PK\x03\x04 definitely not a zip",
        "saas-nodb": _zip({"manifest.json": manifest}),
        "saas-nomanifest": _zip({"saas.db": garbage}),
        "saas-badmanifest": _zip({"manifest.json": b"{not json", "saas.db": garbage}),
        "saas-garbage": _zip({"manifest.json": manifest, "saas.db": garbage}),
    }
    for backup_id, bundle in cases.items():
        _publish(off, c, backup_id, bundle)
        out = off.tmp / f"{backup_id}.db"
        with pytest.raises(offsite.OffsiteError):
            off.mod.restore(out=out, c=c, backup_id=backup_id)
        assert not out.exists()
        assert not list(off.tmp.glob(f"{backup_id}.pre-restore-*"))
