"""Encrypted off-site copies of the SaaS database, kept on the website (edge/functions/_lib/backup.js).

If the laptop dies, users, credits and payments must survive. Every SAAS_OFFSITE_BACKUP_EVERY_HOURS (6) the web process
(scripts/saas_serve.py) takes a consistent snapshot (saas.jobs.backup, SQLite's online backup API), zips it with the
SaaS env file (without SAAS_SECRET_KEY the restored database's sealed 2FA secrets cannot be read) and a manifest of
row counts, encrypts the zip with AES-256-GCM, and uploads it to the site in small chunks. `scripts/update-live.ps1`
runs one too, before every update (`saas_manage.py backup --offsite`). `saas_manage.py restore-offsite` reads one back.

Settings (SAAS_ env vars or the SaaS env file, like saas.config):
    SAAS_OFFSITE_BACKUP_TOKEN   the site's BACKUP_TOKEN secret (32+ characters); off while it is missing
    SAAS_OFFSITE_BACKUP_KEY     32 random bytes, urlsafe base64. Generated into the env file the first time the server
                                starts (or a backup runs) without one. Copy it off the laptop: the admin panel's
                                "Download recovery kit" holds it, the token, the site's address and the restore command
    SAAS_OFFSITE_BACKUP_URL     default SAAS_SITE_URL + /api/backup
    SAAS_OFFSITE_BACKUP_EVERY_HOURS (6), _RETRY_MINUTES (30), _ALERT_HOURS (24), _CHUNK_KB (48)

The site only ever holds ciphertext. Each file starts with a format tag and the key's fingerprint (never the key), so a
restore with the wrong key says so instead of reporting corruption. The backup's id is bound into the encryption, so a
file cannot be passed off as another backup.

Failures never stop the server: an upload that fails is logged once a day (the admin panel's Backups card shows it
every time), retried every SAAS_OFFSITE_BACKUP_RETRY_MINUTES, resumed chunk by chunk from the same encrypted file, and
after SAAS_OFFSITE_BACKUP_ALERT_HOURS without a good backup the owner gets one alert (saas.alerts, ntfy) a day.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import logging
import math
import os
import re
import secrets
import socket
import sqlite3
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..config import settings

log = logging.getLogger("saas.offsite")

FORMAT = "dsb1-zip"
MAGIC = b"DSBAK\x00\x01\x00"  # 8 bytes: format tag and version
KEY_ENV = "SAAS_OFFSITE_BACKUP_KEY"
TOKEN_ENV = "SAAS_OFFSITE_BACKUP_TOKEN"
URL_ENV = "SAAS_OFFSITE_BACKUP_URL"
API_PATH = "/api/backup"
STATE_ID = "offsite"
MIN_TOKEN = 32
ENV_NAME_IN_BUNDLE = ".env.saas"
MAX_SIZE = 24 * 1024 * 1024  # the site's per-backup cap (edge/functions/_lib/backup.js MAX_SIZE)


class OffsiteSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SAAS_OFFSITE_BACKUP_",
                                      env_file=os.environ.get("SAAS_ENV_FILE", ".env.saas") or None,
                                      env_file_encoding="utf-8", extra="ignore")

    url: str = ""
    token: str = ""
    key: str = ""
    every_hours: float = 6.0
    retry_minutes: float = 30.0
    alert_hours: float = 24.0
    chunk_kb: int = 48  # far under D1's limits whatever the encoding; the site accepts up to 512
    timeout_s: float = 60.0
    include_env: bool = True


offsite_settings = OffsiteSettings()
_run_lock = threading.Lock()
_transport: Optional[httpx.BaseTransport] = None  # tests put an httpx.MockTransport here


class OffsiteError(RuntimeError):
    """A failure whose message is safe to log and show: never a key, a token or a row."""


class WrongKey(OffsiteError):
    pass


# ---- the env file: where the key lives ----------------------------------------------------------------------------
def env_file() -> Optional[Path]:
    name = os.environ.get("SAAS_ENV_FILE", ".env.saas")
    if not name:
        return None
    return Path(name).expanduser().resolve()


def _read_env(path: Optional[Path]) -> dict[str, str]:
    if path is None or not path.is_file():
        return {}
    from dotenv import dotenv_values

    return {k: (v or "") for k, v in dotenv_values(path).items()}


def _value(name: str, attr: str, kit: Optional[dict] = None) -> str:
    """Kit file, then the process environment, then the env file as it is now, then the settings object."""
    for source in (kit or {}, os.environ, _read_env(env_file())):
        v = (source.get(name) or "").strip()
        if v:
            return v
    return str(getattr(offsite_settings, attr) or "").strip()


@contextlib.contextmanager
def _file_lock(path: Path, wait_s: float = 15.0) -> Iterator[None]:
    """A lock file next to the env file: the server and `saas_manage.py backup` may both start at once, and two
    generated keys would leave one process encrypting with a key that is on no disk."""
    lock = path.with_name(path.name + ".lock")
    deadline = time.monotonic() + wait_s
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except PermissionError:
            # Windows: a concurrent creator/deleter can make the create itself fail (Errno 13)
            # instead of FileExistsError — treat it as contention and retry until the deadline.
            if time.monotonic() > deadline:
                raise OffsiteError("the env file is locked by another process")
            time.sleep(0.1)
            continue
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > 60:  # left by a crashed process
                    lock.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() > deadline:
                raise OffsiteError("the env file is locked by another process")
            time.sleep(0.1)
    try:
        yield
    finally:
        try:
            lock.unlink(missing_ok=True)
        except PermissionError:
            pass  # another process already replaced it; never mask the body's result


def write_env_value(path: Path, name: str, value: str, comment: str = "") -> None:
    """Set NAME=value in the env file (atomic replace, other lines untouched, no BOM). Never prints the value."""
    if path.name == ".env":
        raise OffsiteError("refusing to write the owner's .env; the SaaS env file is .env.saas")
    text = path.read_bytes().decode("utf-8-sig") if path.is_file() else ""  # bytes: keep its own line endings
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = [ln for ln in text.splitlines() if not re.match(rf"\s*(export\s+)?{re.escape(name)}\s*=", ln)]
    while lines and not lines[-1].strip():
        lines.pop()
    if comment:
        lines.append(f"# {comment}")
    lines.append(f"{name}={value}")
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(nl.join(lines) + nl, encoding="utf-8", newline="")
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def new_key_text() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")


def ensure_key(path: Optional[Path] = None) -> Optional[str]:
    """The backup key, generated into the env file the first time (like REVIEW_TOKEN in scripts/run.py).

    None when there is no env file to keep a new key in (tests, a bare dev run): a key that lives only in memory would
    make backups nobody can open.
    """
    existing = _value(KEY_ENV, "key")
    if existing:
        return existing
    path = path or env_file()
    if path is None:
        return None
    with _file_lock(path):
        current = (_read_env(path).get(KEY_ENV) or "").strip()  # read again under the lock: another process may have
        if not current:
            current = new_key_text()
            write_env_value(path, KEY_ENV, current,
                            "Encrypts the off-site database backups (saas/jobs/offsite.py). Keep the recovery kit "
                            "from the admin panel somewhere off this laptop.")
            log.warning("generated a new off-site backup key in %s (not shown)", path.name)
    os.environ[KEY_ENV] = current
    return current


# ---- crypto ---------------------------------------------------------------------------------------------------------
def parse_key(text: str) -> bytes:
    try:
        raw = base64.urlsafe_b64decode(text.strip() + "=" * (-len(text.strip()) % 4))
    except (ValueError, TypeError):
        raw = b""
    if len(raw) != 32:
        raise OffsiteError(f"{KEY_ENV} must be 32 bytes in urlsafe base64")
    return raw


def key_id(key: bytes) -> str:
    return hashlib.sha256(b"doomscroller-offsite-key-id\x00" + key).hexdigest()[:16]


def seal(plain: bytes, key: bytes, backup_id: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = secrets.token_bytes(12)
    header = MAGIC + bytes.fromhex(key_id(key)) + nonce
    return header + AESGCM(key).encrypt(nonce, plain, header + backup_id.encode("utf-8"))


def seal_file(src: Path, dst: Path, key: bytes, backup_id: str) -> None:
    """B-N2: stream-encrypt src -> dst in the same .dsb wire format as seal()
    (MAGIC + key-id + nonce + AES-GCM ciphertext+tag, AAD = header + backup_id),
    via the raw Cipher API so a multi-GB bundle never sits whole in RAM."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    nonce = secrets.token_bytes(12)
    header = MAGIC + bytes.fromhex(key_id(key)) + nonce
    enc = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    enc.authenticate_additional_data(header + backup_id.encode("utf-8"))
    with open(dst, "wb") as out:
        out.write(header)
        with open(src, "rb") as f:
            while True:
                block = f.read(1 << 20)
                if not block:
                    break
                out.write(enc.update(block))
        out.write(enc.finalize())
        out.write(enc.tag)


def blob_key_id(blob: bytes) -> Optional[str]:
    return blob[8:16].hex() if len(blob) >= 28 and blob[:8] == MAGIC else None


def unseal(blob: bytes, key: bytes, backup_id: str) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(blob) < 28 + 16 or blob[:8] != MAGIC:
        raise OffsiteError("not a doomscroller backup file")
    if blob_key_id(blob) != key_id(key):
        raise WrongKey(f"this backup was made with key {blob_key_id(blob)}; the key given is {key_id(key)}")
    try:
        return AESGCM(key).decrypt(blob[16:28], blob[28:], blob[:28] + backup_id.encode("utf-8"))
    except InvalidTag:
        raise OffsiteError("the backup failed its authenticity check (damaged, or not the backup it claims to be)")


# ---- the bundle -----------------------------------------------------------------------------------------------------
def table_counts(db_path: Path) -> dict[str, int]:
    con = sqlite3.connect(str(db_path))
    try:
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {n: int(con.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0]) for n in names}
    finally:
        con.close()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def build_bundle(snapshot: Path, *, env_path: Optional[Path] = None, include_env: Optional[bool] = None,
                 dest: Optional[Path] = None) -> bytes:
    """A zip of the snapshot, the SaaS env file and a manifest (row counts per table, for the restore's check).

    B-N2 (2026-12-25 audit): with `dest` given the zip streams to disk (a multi-GB DB must not
    sit whole in web-process RAM); without it, returns the bytes in memory (tests/small DBs).
    """
    include_env = offsite_settings.include_env if include_env is None else include_env
    env_path = env_path if env_path is not None else env_file()
    with_env = bool(include_env and env_path is not None and env_path.is_file() and env_path.name != ".env")
    manifest = {"format": FORMAT, "made_at": _iso(datetime.now(timezone.utc)), "db_bytes": snapshot.stat().st_size,
                "db_sha256": _sha256_file(snapshot), "tables": table_counts(snapshot), "env_included": with_env}

    def _fill(zf: zipfile.ZipFile) -> None:
        zf.writestr("manifest.json", json.dumps(manifest, indent=1, sort_keys=True))
        zf.write(snapshot, "saas.db")
        if with_env:
            zf.write(env_path, ENV_NAME_IN_BUNDLE)

    if dest is not None:
        with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            _fill(zf)
        return b""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        _fill(zf)
    return buf.getvalue()


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# ---- the site -------------------------------------------------------------------------------------------------------
def endpoint(kit: Optional[dict] = None) -> str:
    raw = _value(URL_ENV, "url", kit) or ((settings.site_url or "").rstrip("/") + API_PATH if settings.site_url else "")
    if not raw:
        return ""
    parts = urlsplit(raw)
    path = parts.path.rstrip("/") if parts.path not in ("", "/") else API_PATH
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


@dataclass
class Creds:
    url: str
    token: str
    key_text: str

    @property
    def key(self) -> bytes:
        return parse_key(self.key_text)


def creds(kit: Optional[dict] = None, *, generate_key: bool = False) -> Creds:
    key_text = _value(KEY_ENV, "key", kit) or ((ensure_key() or "") if generate_key and not kit else "")
    return Creds(url=endpoint(kit), token=_value(TOKEN_ENV, "token", kit), key_text=key_text)


def problem(c: Optional[Creds] = None) -> Optional[str]:
    """Why off-site backups cannot run, in a sentence for the admin card; None when they can."""
    c = c or creds()
    url = c.url
    if not url:
        return f"no site address (set SAAS_SITE_URL or {URL_ENV})"
    if not (url.startswith("https://") or (not settings.is_prod and url.startswith("http://"))) or not urlsplit(url).netloc:
        return f"{URL_ENV} must be an https address"
    if len(c.token) < MIN_TOKEN:
        return f"no {TOKEN_ENV} (the site's BACKUP_TOKEN)"
    if not c.key_text:
        return f"no {KEY_ENV} yet (the server makes one at its next start)"
    try:
        parse_key(c.key_text)
    except OffsiteError as exc:
        return str(exc)
    return None


def configured() -> bool:
    return problem() is None


def _refusal(r: httpx.Response) -> str:
    code = ""
    try:
        body = r.json()
        if isinstance(body, dict):
            code = str(body.get("error") or "")[:40]
    except ValueError:
        pass
    return f"site answered {r.status_code}{' ' + code if code else ''}"


class Remote:
    """The site's /api/backup routes. Errors become OffsiteError with the status and error code only."""

    def __init__(self, c: Creds, transport: Optional[httpx.BaseTransport] = None):
        self.base = c.url.rstrip("/")
        self.client = httpx.Client(
            timeout=offsite_settings.timeout_s, follow_redirects=False, transport=transport or _transport,
            trust_env=False,  # B-S8: the endpoint is operator-fixed; never route the bearer via env proxies
            headers={"Authorization": f"Bearer {c.token}", "User-Agent": "doomscroller-backup/1",
                     "Accept": "application/json"})

    def __enter__(self) -> "Remote":
        return self

    def __exit__(self, *exc) -> None:
        self.client.close()

    def _call(self, method: str, path: str, ok=(200, 201), **kw) -> httpx.Response:
        try:
            r = self.client.request(method, self.base + path, **kw)
        except httpx.HTTPError as exc:
            raise OffsiteError(f"site unreachable ({type(exc).__name__})") from None
        if r.status_code not in ok:
            raise OffsiteError(_refusal(r))
        return r

    def _json(self, method: str, path: str, **kw) -> dict:
        try:
            data = self._call(method, path, **kw).json()
        except ValueError:
            raise OffsiteError("unreadable reply from the site") from None
        if not isinstance(data, dict):
            raise OffsiteError("unreadable reply from the site")
        return data

    def begin(self, meta: dict) -> dict:
        return self._json("POST", "", json=meta)

    def put(self, backup_id: str, idx: int, data: bytes) -> None:
        self._call("PUT", f"/{quote(backup_id)}/{idx}", content=data,
                   headers={"Content-Type": "application/octet-stream",
                            "X-Content-SHA256": hashlib.sha256(data).hexdigest()})

    def complete(self, backup_id: str) -> dict:
        return self._json("POST", f"/{quote(backup_id)}/complete")

    def list(self) -> list[dict]:
        rows = self._json("GET", "").get("backups")
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def manifest(self, backup_id: str) -> dict:
        return self._json("GET", f"/{quote(backup_id)}")

    def chunk(self, backup_id: str, idx: int) -> tuple[bytes, str]:
        r = self._call("GET", f"/{quote(backup_id)}/{idx}", ok=(200,), headers={"Accept": "application/octet-stream"})
        return r.content, (r.headers.get("x-content-sha256") or "").lower()


# ---- one upload -----------------------------------------------------------------------------------------------------
def _pending_dir(db_file: Optional[Path] = None) -> Path:
    from . import backup

    db_file = db_file or backup.sqlite_path()
    if db_file is None:
        raise OffsiteError("off-site backups are built in for SQLite only")
    d = backup.backup_dir(db_file) / "offsite"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _new_id(now: datetime) -> str:
    return f"saas-{now.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"


def prepare(c: Creds, *, snapshot: Optional[Path] = None, pending_dir: Optional[Path] = None) -> dict:
    """Snapshot, bundle and encrypt to a pending file on disk; returns its metadata. The same file is resumed until
    it is uploaded, so a retry sends the same bytes the site already has part of."""
    from . import backup

    key = c.key
    now = datetime.now(timezone.utc)
    d = pending_dir or _pending_dir()
    backup_id = _new_id(now)
    chunk = max(4, min(512, int(offsite_settings.chunk_kb))) * 1024
    # B-N2: bundle to a temp FILE, seal to the pending FILE — no whole-DB bytes in RAM.
    # (seal() below still encrypts in memory per chunk of the AES-GCM stream via seal_file.)
    with tempfile.TemporaryDirectory(prefix="saas-offsite-") as tmp:
        snap = snapshot if snapshot is not None else backup.run_backup(dest=Path(tmp), keep=1)
        bundled = Path(tmp) / "bundle.zip"
        build_bundle(snap, dest=bundled)
        out_path = d / f"{backup_id}.dsb"
        seal_file(bundled, out_path, key, backup_id)
    size = out_path.stat().st_size
    if size > MAX_SIZE:
        out_path.unlink(missing_ok=True)
        raise OffsiteError(_too_large(size))
    meta = {"id": backup_id, "created_at": _iso(now), "size": size,
            "sha256": _sha256_file(out_path),
            "chunk_size": chunk, "chunks": math.ceil(size / chunk),
            "key_id": key_id(key), "format": FORMAT}
    (d / f"{backup_id}.json").write_text(json.dumps(meta), encoding="utf-8")
    return meta


def _too_large(size: int) -> str:
    return (f"DB too large for off-site backup: {size / (1024 * 1024):.1f} MB encrypted "
            f"is over the site's {MAX_SIZE // (1024 * 1024)} MB limit")


def _pending(d: Path, c: Creds) -> Optional[dict]:
    """The newest pending upload still worth finishing (younger than the backup interval, same key); older ones go."""
    keep: Optional[dict] = None
    limit = timedelta(hours=max(0.5, offsite_settings.every_hours))
    try:
        kid = key_id(c.key)
    except OffsiteError:
        kid = ""
    for meta_file in sorted(d.glob("*.json"), reverse=True):
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            made = datetime.fromisoformat(str(meta["created_at"]).replace("Z", "+00:00"))
            fresh = (datetime.now(timezone.utc) - made < limit and meta.get("key_id") == kid
                     and (d / f"{meta['id']}.dsb").is_file())
        except (ValueError, KeyError, OSError):
            meta, fresh = None, False
        if fresh and keep is None:
            keep = meta
            continue
        _discard(d, meta_file.stem)
    return keep


def _discard(d: Path, backup_id: str) -> None:
    for suffix in (".dsb", ".json"):
        (d / f"{backup_id}{suffix}").unlink(missing_ok=True)


def upload(c: Creds, meta: dict, path: Path, *, transport: Optional[httpx.BaseTransport] = None) -> dict:
    """Send one encrypted file: begin (or resume), the chunks the site lacks, complete. Returns the site's answer."""
    size = path.stat().st_size
    if size != int(meta["size"]) or _sha256_file(path) != meta["sha256"]:
        raise OffsiteError("the pending backup file changed on disk; it will be made again")
    if size > MAX_SIZE:
        raise OffsiteError(_too_large(size))
    with Remote(c, transport) as site:
        started = site.begin({k: meta[k] for k in ("id", "created_at", "size", "sha256", "chunk_size", "chunks",
                                                    "key_id", "format")})
        have = {int(i) for i in started.get("have") or [] if isinstance(i, int) or str(i).isdigit()}
        if not started.get("complete"):
            chunk = int(meta["chunk_size"])
            with path.open("rb") as f:
                for idx in range(int(meta["chunks"])):
                    if idx not in have:
                        f.seek(idx * chunk)
                        site.put(meta["id"], idx, f.read(chunk))
        done = site.complete(meta["id"])
        if not done.get("complete"):
            raise OffsiteError("the site did not keep the backup")
        return done


# ---- state, scheduling, alerts --------------------------------------------------------------------------------------
def _now() -> datetime:
    return datetime.now(timezone.utc)


def _state(db):
    from ..models.ops import OffsiteBackupState

    st = db.get(OffsiteBackupState, STATE_ID)
    if st is None:
        st = OffsiteBackupState(id=STATE_ID, created_at=_now())
        db.add(st)
        db.flush()
    return st


@contextlib.contextmanager
def _state_session() -> Iterator[Any]:
    """A session on the state row; the table is made on the spot (a CLI run on a database the server has not migrated
    yet), and a failure to record never fails the backup itself."""
    from ..db import SessionLocal, engine
    from ..models.ops import OffsiteBackupState

    OffsiteBackupState.__table__.create(bind=engine, checkfirst=True)
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception as exc:
        db.rollback()
        log.warning("off-site backup: could not record the run (%s)", type(exc).__name__)
    finally:
        db.close()


def due(st, now: Optional[datetime] = None) -> bool:
    now = now or _now()
    if st.last_error and st.last_attempt_at and now - st.last_attempt_at < timedelta(
            minutes=max(1.0, offsite_settings.retry_minutes)):
        return False
    return st.last_ok_at is None or now - st.last_ok_at >= timedelta(hours=max(0.5, offsite_settings.every_hours))


def run_once(*, force: bool = False, snapshot: Optional[Path] = None,
             transport: Optional[httpx.BaseTransport] = None) -> dict:
    """One off-site backup when due (or `force`). Returns a summary; never raises."""
    c = creds(generate_key=True)
    why = problem(c)
    if why:
        return {"skipped": f"off: {why}"}
    if not _run_lock.acquire(blocking=False):
        return {"skipped": "already running"}
    try:
        with _state_session() as db:
            st = _state(db)
            if not force and not due(st):
                return {"skipped": "not due"}
            st.last_attempt_at = _now()
        out: dict[str, Any] = {}
        meta: Optional[dict] = None
        try:
            d = _pending_dir()
            meta = _pending(d, c)
            if meta is not None and snapshot is not None:  # a fresh snapshot was handed in: it wins
                _discard(d, meta["id"])
                meta = None
            out["resumed"] = meta is not None
            if meta is None:
                meta = prepare(c, snapshot=snapshot, pending_dir=d)
            try:
                done = upload(c, meta, d / f"{meta['id']}.dsb", transport=transport)
            except OffsiteError as exc:
                if (str(exc).startswith(("the pending backup file changed", "DB too large for off-site backup"))
                        or "409 conflict" in str(exc)):
                    _discard(d, meta["id"])
                raise
            _discard(d, meta["id"])
            out.update(id=meta["id"], size=meta["size"], kept=done.get("kept"), keep=done.get("keep"))
        except OffsiteError as exc:
            out["error"] = str(exc)[:200]
        except Exception as exc:  # type only: a database error's message can quote a row
            out["error"] = f"off-site backup failed ({type(exc).__name__})"
        _record(out, meta_created=meta)
        return out
    finally:
        _run_lock.release()


def _record(out: dict, meta_created: Optional[dict] = None) -> None:
    now = _now()
    with _state_session() as db:
        st = _state(db)
        if out.get("error"):
            st.last_error = out["error"]
            st.failing_since = st.failing_since or now
            today = now.strftime("%Y-%m-%d")
            if st.error_logged_on != today:  # once a day, not per attempt (the card shows every one)
                st.error_logged_on = today
                out["logged"] = True
                log.warning("off-site backup failed: %s (retrying every %s min)", out["error"],
                            int(offsite_settings.retry_minutes))
        else:
            st.last_ok_at = now
            st.last_ok_id = out.get("id")
            st.last_ok_size = out.get("size")
            if meta_created:
                with contextlib.suppress(ValueError, KeyError):
                    st.last_ok_snapshot_at = datetime.fromisoformat(str(meta_created["created_at"]).replace("Z", "+00:00"))
                st.key_id = meta_created.get("key_id")
            st.kept = out.get("kept") if isinstance(out.get("kept"), int) else st.kept
            st.keep = out.get("keep") if isinstance(out.get("keep"), int) else st.keep
            st.last_error = None
            st.failing_since = None
            st.alerted_at = None


def check_alert(now: Optional[datetime] = None) -> Optional[str]:
    """Alert the owner (once a day) when no off-site backup has succeeded for SAAS_OFFSITE_BACKUP_ALERT_HOURS."""
    from .. import alerts

    now = now or _now()
    if problem() is not None:
        return None
    hours = max(1.0, offsite_settings.alert_hours)
    with _state_session() as db:
        st = _state(db)
        since = st.last_ok_at or st.created_at
        if since is None or now - since < timedelta(hours=hours):
            return None
        if st.alerted_at is not None and now - st.alerted_at < timedelta(hours=hours):
            return None
        st.alerted_at = now
        ago = int((now - since).total_seconds() // 3600)
        what = f"last good one {ago} h ago" if st.last_ok_at else f"none in the {ago} h since they were switched on"
        msg = (f"No off-site backup of the app's database: {what}. Last error: {st.last_error or 'none recorded'}. "
               f"Backups card: {settings.public_url.rstrip('/')}/admin")
        sent = alerts.send("doomscroller: off-site backup overdue", msg)
        log.warning("off-site backup overdue (%s); owner alert %s", what, "sent" if sent else "not configured")
        return msg


def run_forever(stop: threading.Event, every: float = 600.0) -> None:
    """Started by scripts/saas_serve.py. Checks every 10 minutes; prints (that process has no logging set up) a line
    for a good backup and for the first failure of a day."""
    if stop.wait(30):  # let the server come up first
        return
    while not stop.is_set():
        try:
            out = run_once()
            if out.get("id"):
                print(f"[saas] off-site backup stored: {out['size']} bytes, {out.get('kept')} kept on the site",
                      flush=True)
            elif out.get("logged"):
                print(f"[saas] OFF-SITE BACKUP FAILED: {out['error']} (retries by itself; logged once a day)", flush=True)
            check_alert()
        except Exception as exc:
            print(f"[saas] off-site backup loop error: {type(exc).__name__}", flush=True)
        stop.wait(max(5.0, every))


# ---- the admin card and the recovery kit ----------------------------------------------------------------------------
def status(db) -> dict:
    """For the admin panel's Backups card. No secrets in here."""
    from ..models.ops import OffsiteBackupState

    c = creds()
    why = problem(c)
    try:
        st = db.get(OffsiteBackupState, STATE_ID)
    except Exception:
        db.rollback()
        st = None
    try:
        current = key_id(c.key) if c.key_text else None
    except OffsiteError:
        current = None
    now = _now()
    overdue = bool(why is None and st is not None and (st.last_ok_at or st.created_at)
                   and now - (st.last_ok_at or st.created_at) >= timedelta(hours=max(1.0, offsite_settings.alert_hours)))
    return {"on": why is None, "problem": why, "every_hours": offsite_settings.every_hours,
            "site": urlsplit(c.url).netloc if c.url else None,
            "last_ok_at": st.last_ok_at if st else None, "snapshot_at": st.last_ok_snapshot_at if st else None,
            "size": st.last_ok_size if st else None, "kept": st.kept if st else None, "keep": st.keep if st else None,
            "last_error": st.last_error if st else None, "failing_since": st.failing_since if st else None,
            "overdue": overdue, "key_id": current,
            "kit_downloaded_at": st.kit_downloaded_at if st else None,
            "kit_current": bool(st and st.kit_key_id and st.kit_key_id == current)}


def recovery_kit(db) -> str:
    """The text the owner keeps off the laptop. Records that it was downloaded (for the card), never the contents.
    Never mints a backup key: a GET must not write settings; the server or a backup run creates one."""
    c = creds()
    why = problem(c)
    if why:
        raise OffsiteError(f"off-site backups are off: {why}")
    kid = key_id(c.key)
    st = _state(db)
    st.kit_downloaded_at = _now()
    st.kit_key_id = kid
    db.commit()
    site = urlsplit(c.url)
    lines = [
        f"{settings.brand_name} recovery kit",
        f"Made {_now():%Y-%m-%d %H:%M} UTC. Key fingerprint {kid}.",
        "Anyone with this file can read the app's backups. Keep it private, off the laptop.",
        "",
        "The app's database (users, credits, payments) and its settings file are backed up, encrypted, to",
        f"{site.scheme}://{site.netloc} every {offsite_settings.every_hours:g} hours. These three lines open them:",
        "",
        f"{URL_ENV}={c.url}",
        f"{TOKEN_ENV}={c.token}",
        f"{KEY_ENV}={c.key_text}",
        "",
        "To restore, in a copy of the app's code with its .venv-saas (Windows paths shown), save this file there as",
        "recovery-kit.txt and run:",
        "",
        "  .venv-saas\\Scripts\\python.exe scripts\\saas_manage.py restore-offsite --kit recovery-kit.txt --list",
        "  .venv-saas\\Scripts\\python.exe scripts\\saas_manage.py restore-offsite --kit recovery-kit.txt "
        "--out saas.db --env-out .env.saas",
        "",
        "The second command takes the newest backup (--id <id> for another), checks it, and writes the database and",
        "the settings file. It never overwrites an existing file unless you add --replace, and it refuses to replace",
        "the database of a running app. Then start the app as usual.",
        "",
    ]
    return "\n".join(lines)


def parse_kit(path: Path) -> dict:
    vals: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        m = re.match(rf"\s*({URL_ENV}|{TOKEN_ENV}|{KEY_ENV})\s*=\s*(\S+)\s*$", line)
        if m:
            vals[m.group(1)] = m.group(2)
    if not vals.get(TOKEN_ENV) or not vals.get(KEY_ENV):
        raise OffsiteError(f"{path.name} is not a recovery kit (no {TOKEN_ENV} / {KEY_ENV} lines)")
    return vals


# ---- restore --------------------------------------------------------------------------------------------------------
def remote_list(c: Creds, *, transport: Optional[httpx.BaseTransport] = None) -> list[dict]:
    with Remote(c, transport) as site:
        return site.list()


def download(c: Creds, backup_id: Optional[str] = None, *,
             transport: Optional[httpx.BaseTransport] = None) -> tuple[dict, bytes]:
    """The newest completed backup (or `backup_id`), every chunk and the whole file checked against its hashes."""
    with Remote(c, transport) as site:
        if backup_id is None:
            rows = site.list()
            if not rows:
                raise OffsiteError("the site holds no completed backups")
            backup_id = str(rows[0]["id"])
        m = site.manifest(backup_id)
        b = m.get("backup") or {}
        if not b.get("complete"):
            raise OffsiteError(f"backup {backup_id} is not complete")
        chunks = sorted(m.get("chunks") or [], key=lambda x: int(x["idx"]))
        if [int(x["idx"]) for x in chunks] != list(range(int(b["chunks"]))):
            raise OffsiteError(f"backup {backup_id} is missing chunks on the site")
        parts = []
        for x in chunks:
            data, sent_hash = site.chunk(backup_id, int(x["idx"]))
            got = hashlib.sha256(data).hexdigest()
            if got != str(x["sha256"]).lower() or (sent_hash and sent_hash != got):
                raise OffsiteError(f"chunk {x['idx']} of {backup_id} does not match its hash")
            parts.append(data)
    blob = b"".join(parts)
    if len(blob) != int(b["size"]) or hashlib.sha256(blob).hexdigest() != str(b["sha256"]).lower():
        raise OffsiteError(f"backup {backup_id} does not match its recorded size and hash")
    return b, blob


def app_running(host: Optional[str] = None, port: Optional[int] = None) -> bool:
    with contextlib.suppress(OSError):
        with socket.create_connection((host or settings.host or "127.0.0.1", int(port or settings.port)), timeout=1.0):
            return True
    return False


def _verify_db(path: Path) -> dict[str, int]:
    try:
        con = sqlite3.connect(str(path))
        try:
            ok = con.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            con.close()
        if ok != "ok":
            raise OffsiteError(f"the restored database failed its integrity check: {str(ok)[:120]}")
        return table_counts(path)
    except OffsiteError:
        raise
    except sqlite3.Error as exc:  # #107: garbage bytes are not a database — clean refusal, no traceback
        raise OffsiteError(f"the restored database is not a readable SQLite database ({type(exc).__name__})") from None


def _set_aside(path: Path) -> Optional[Path]:
    """Move an existing database out of the way (its WAL folded in first), so a restore never destroys anything."""
    if not path.exists():
        return None
    with contextlib.suppress(sqlite3.Error):
        con = sqlite3.connect(str(path))
        try:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            con.close()
    aside = path.with_name(f"{path.stem}.pre-restore-{_now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}{path.suffix}")
    os.replace(path, aside)
    for suffix in ("-wal", "-shm"):  # a stale WAL would replay onto the restored file
        Path(str(path) + suffix).unlink(missing_ok=True)
    return aside


def restore(*, out: Path, c: Creds, backup_id: Optional[str] = None, replace: bool = False,
            env_out: Optional[Path] = None, transport: Optional[httpx.BaseTransport] = None) -> dict:
    """Download, verify, decrypt and write one backup's database (and, with env_out, its settings file)."""
    from . import backup

    out = out.expanduser().resolve()
    live = backup.sqlite_path()
    is_live = live is not None and out == live
    if out.exists() and not replace:
        raise OffsiteError(f"{out} exists; pass --replace to replace it (the old file is kept beside it)")
    if is_live and app_running():
        raise OffsiteError("the app is running; stop it first (edge-app\\scripts\\studio-autostart.ps1 stop)")
    if env_out is not None and env_out.exists() and not replace:
        raise OffsiteError(f"{env_out} exists; pass --replace to replace it (the old file is kept beside it)")
    meta, blob = download(c, backup_id, transport=transport)
    plain = unseal(blob, c.key, str(meta["id"]))
    try:
        with zipfile.ZipFile(io.BytesIO(plain)) as zf:
            try:
                manifest_raw = zf.read("manifest.json")
                db_bytes = zf.read("saas.db")
            except KeyError as exc:  # #107: authenticated bundle missing a required member
                raise OffsiteError(f"the backup bundle is missing {exc.args[0]}") from None
            env_bytes = zf.read(ENV_NAME_IN_BUNDLE) if ENV_NAME_IN_BUNDLE in zf.namelist() else None
        manifest = json.loads(manifest_raw)
    except OffsiteError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, OSError):
        raise OffsiteError("the backup bundle is not a readable zip archive") from None
    except (ValueError, UnicodeDecodeError):
        raise OffsiteError("the backup bundle's manifest is not valid JSON") from None
    if not isinstance(manifest, dict):
        raise OffsiteError("the backup bundle's manifest is not valid JSON")
    if hashlib.sha256(db_bytes).hexdigest() != manifest.get("db_sha256"):
        raise OffsiteError("the database inside the backup does not match its manifest")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.name}.{uuid.uuid4().hex}.restore-part")  # #190: unique per restore, never shared
    tmp.write_bytes(db_bytes)
    try:
        counts = _verify_db(tmp)
        if counts != manifest.get("tables"):
            raise OffsiteError("the restored database's row counts differ from the backup's manifest")
        if is_live and app_running():  # #190: the app may have started during the download/verify
            raise OffsiteError("the app is running; stop it first (edge-app\\scripts\\studio-autostart.ps1 stop)")
        aside = _set_aside(out)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    result = {"id": meta["id"], "created_at": meta.get("created_at"), "out": str(out), "tables": counts,
              "rows": sum(counts.values()), "integrity": "ok", "set_aside": str(aside) if aside else None,
              "env_written": None}
    if env_out is not None:
        if env_bytes is None:
            result["env_written"] = "not in this backup"
        else:
            env_out = env_out.expanduser().resolve()
            tmp_env = env_out.with_name(f"{env_out.name}.{uuid.uuid4().hex}.tmp")
            tmp_env.write_bytes(env_bytes)
            try:
                if env_out.exists():
                    os.replace(env_out, env_out.with_name(
                        f"{env_out.name}.pre-restore-{_now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}"))
                os.replace(tmp_env, env_out)  # #190: atomic swap, a crash never leaves a truncated env file
            finally:
                tmp_env.unlink(missing_ok=True)
            result["env_written"] = str(env_out)
    return result
