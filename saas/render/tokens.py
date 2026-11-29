"""Credentials for a render runner. Everything derives from SAAS_SECRET_KEY (saas.auth.crypto), per purpose.

* **Job token** `rt1.<dispatch_id>.<exp>.<sig>`: what the runner sends as `Authorization: Bearer`. The signature
  covers the dispatch id, its job id and the expiry, so it is scoped to one hand-off of one job. A re-dispatch or a
  fallback leaves the old token dead even before it expires, because the routes also require the dispatch to be the
  job's live one. Never logged and never put in a URL.
* **Ticket**: the only secret that travels in the `workflow_dispatch` inputs, and it is sealed (AES-256-GCM) with a
  key held only by this app and the render repo's `RENDER_TICKET_KEY` secret. Inputs of a public repo may be
  visible to anyone; the sealed ticket is useless without that secret. The key is per target and the ticket is
  bound to its repo (associated data), so one repo's secret opens nothing sent to another.
* **Selftest token** `rs1.<nonce>.<exp>.<sig>`: accepted by `GET /_render/v1/ping` only, for the setup script's
  test dispatch.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import time
from dataclasses import dataclass
from typing import Optional

from ..auth.crypto import derive_key, sign, verify_sig

TICKET_PREFIX = "t1."
_JOB = "render-job"
_SELFTEST = "render-selftest"


@dataclass(frozen=True)
class JobToken:
    dispatch_id: str
    exp: int
    sig: str


def mint_job_token(dispatch_id: str, job_id: str, exp: int) -> str:
    return f"rt1.{dispatch_id}.{int(exp)}.{sign(_JOB, f'{dispatch_id}:{job_id}:{int(exp)}')}"


def parse_job_token(raw: Optional[str]) -> Optional[JobToken]:
    """The token's parts when it is well formed; the signature is checked against the dispatch's job later."""
    parts = (raw or "").strip().split(".")
    if len(parts) != 4 or parts[0] != "rt1" or not parts[1].startswith("rd_") or len(parts[1]) > 40:
        return None
    try:
        exp = int(parts[2])
    except ValueError:
        return None
    if not parts[3] or len(parts[3]) > 64:
        return None
    return JobToken(parts[1], exp, parts[3])


def job_token_valid(token: JobToken, job_id: str) -> bool:
    """Constant-time signature check (hmac.compare_digest inside verify_sig)."""
    return verify_sig(_JOB, f"{token.dispatch_id}:{job_id}:{token.exp}", token.sig)


def mint_selftest_token(ttl_s: int = 3600) -> str:
    nonce = secrets.token_hex(8)
    exp = int(time.time()) + int(ttl_s)
    return f"rs1.{nonce}.{exp}.{sign(_SELFTEST, f'{nonce}:{exp}')}"


def selftest_token_valid(raw: Optional[str]) -> bool:
    parts = (raw or "").strip().split(".")
    if len(parts) != 4 or parts[0] != "rs1" or len(parts[1]) > 32:
        return False
    try:
        exp = int(parts[2])
    except ValueError:
        return False
    return exp >= time.time() and verify_sig(_SELFTEST, f"{parts[1]}:{exp}", parts[3])


# ---- tickets ------------------------------------------------------------------------------------

def ticket_key(target: str) -> bytes:
    """The 32-byte key a target's RENDER_TICKET_KEY secret holds (scripts/gha_render_setup.py sets it)."""
    return derive_key(f"gha-ticket:{target.strip().lower()}")


def ticket_key_secret(target: str) -> str:
    """RENDER_TICKET_KEY's value: the key, base64url without padding."""
    return base64.urlsafe_b64encode(ticket_key(target)).decode("ascii").rstrip("=")


def _aad(target: str) -> bytes:
    return f"rt1:{target.strip().lower()}".encode("utf-8")


def seal_ticket(target: str, payload: dict) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ct = AESGCM(ticket_key(target)).encrypt(nonce, body, _aad(target))
    return TICKET_PREFIX + base64.urlsafe_b64encode(nonce + ct).decode("ascii").rstrip("=")


def open_ticket(target: str, ticket: str, key: Optional[bytes] = None) -> dict:
    """The inverse of seal_ticket (the runner has its own copy in render/gha/run_job.py; tests keep them equal)."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not ticket.startswith(TICKET_PREFIX):
        raise ValueError("not a ticket")
    raw = ticket[len(TICKET_PREFIX):]
    blob = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    body = AESGCM(key or ticket_key(target)).decrypt(blob[:12], blob[12:], _aad(target))
    out = json.loads(body)
    if not isinstance(out, dict):
        raise ValueError("bad ticket")
    return out
