"""Build a SaaS database the way the LIVE version does, with the live version's own code, for the migration check.

    cd <old checkout>
    python <new checkout>/scripts/acceptance/migrate_old.py --run <dir> --video sample.mp4

Runs inside the old checkout (its ``saas`` package, its venv) against ``<dir>/saas.db`` and ``<dir>/data``:
seeds two customers (a paying one with credits and leftover free meters, and a free-tier one), signs them in through
the old /auth/login, uploads a real video through the old /api/uploads, and lets the old worker (MockEngine) finish a
job into Shorts. It then leaves two more jobs queued with the reservations the old code made (one paid, one on the
free meters), exactly what a restart in the middle of the night finds, plus an API key and an edited clip title.
Everything the new code must still honour is written to ``<dir>/old_state.json``.

Only stable, old-and-new routes and helpers are used, so the same script serves 09fd32f and dfa9c0a.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

PASSWORD = "Acceptance-Horse-Battery-42"
CSRF = "acceptancecsrf0123456789abcdef"


def env_for(run: Path, engine: str = "mock") -> dict:
    return {
        "DOOMSCROLLER_ENV_FILE": "", "SAAS_ENV_FILE": "", "SAAS_ENV": "dev", "SAAS_ENGINE": engine,
        "SAAS_DATABASE_URL": "sqlite:///" + (run / "saas.db").resolve().as_posix(),
        "SAAS_DATA_DIR": str((run / "data").resolve()), "SAAS_SECRET_KEY": "migration-check-secret-key-0123456789abcdef",
        "SAAS_HIBP_ENABLED": "false", "SAAS_BACKGROUND_MAINTENANCE": "false",
        "SAAS_PUBLIC_URL": "http://127.0.0.1:8711", "SAAS_HOST": "127.0.0.1", "SAAS_PORT": "8711",
        "SAAS_WORKER_POLL_S": "1", "SAAS_UPLOAD_DISK_RESERVE_GB": "1",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, type=Path)
    ap.add_argument("--video", required=True, type=Path)
    args = ap.parse_args()
    run = args.run.resolve()
    run.mkdir(parents=True, exist_ok=True)
    os.environ.update(env_for(run))
    sys.path.insert(0, os.getcwd())  # the old checkout

    from fastapi.testclient import TestClient

    from saas.auth import passwords
    from saas.auth import service as auth_service
    from saas.billing import catalog, ledger
    from saas.common import utcnow
    from saas.db import init_db, session_scope
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker
    from saas.main import create_app
    from saas.models.core import User

    init_db()
    with session_scope() as db:
        catalog.ensure_seeded(db)

    def seed(tag: str, *, plan: str, credits: int, free: tuple, paid: bool) -> dict:
        email = f"live-{tag}-{uuid.uuid4().hex[:6]}@example.com"
        with session_scope() as db:
            u = User(email=email, email_canonical=auth_service.canonical_email(email),
                     password_hash=passwords.hash_password(PASSWORD), role="user", status="active", plan_slug=plan,
                     referral_code=uuid.uuid4().hex[:8], email_verified_at=utcnow(),
                     signup_risk={"grant_free_credits": True}, first_paid_at=utcnow() if paid else None, flags={})
            db.add(u)
            db.flush()
            ledger.ensure_account(db, u.id)
            if credits:
                ledger.grant(db, u.id, credits, kind="admin_adjust", idempotency_key=f"live:{u.id}:paid")
            if free[0] or free[1]:
                ledger.grant_free(db, u.id, free[0], free[1], idempotency_key=f"live:{u.id}:free")
            return {"email": email, "id": u.id}

    paid = seed("paid", plan="creator", credits=100, free=(10, 10), paid=True)
    free = seed("free", plan="free", credits=0, free=(10, 10), paid=False)
    video = args.video.read_bytes()
    state: dict = {"password": PASSWORD, "users": {"paid": paid, "free": free}, "jobs": {}, "created": time.time()}

    def login(c, email):
        c.cookies.clear()
        origin = str(getattr(c, "base_url", "http://testserver")).rstrip("/")
        r = c.post("/auth/login", json={"email": email, "password": PASSWORD, "fp": uuid.uuid4().hex,
                                        "ts": int(time.time() * 1000) - 5000, "website": ""},
                   headers={"Origin": origin})
        assert r.status_code == 200 and r.json().get("ok"), r.text
        c.cookies.set("csrf", CSRF)
        return {"X-CSRF-Token": CSRF}

    def upload(c, h):
        r = c.post("/api/uploads", files={"file": ("live sample.mp4", video, "video/mp4")}, headers=h)
        assert r.status_code == 201, r.text
        return r.json()

    def job(c, h, upload_id, **opts):
        r = c.post("/api/jobs", json={"upload_id": upload_id, "options": opts}, headers=h)
        assert r.status_code == 201, r.text
        return r.json()

    def snapshot(c) -> dict:
        me = c.get("/api/me").json()
        return {"balance": me["balance"], "free": me.get("free")}

    with TestClient(create_app()) as c:
        h = login(c, paid["email"])
        up = upload(c, h)
        state["upload_duration_s"] = up["duration_s"]
        done = job(c, h, up["upload_id"], clips=2)
        Worker(engine=MockEngine()).run_one()
        view = c.get(f"/api/jobs/{done['id']}").json()
        assert view["status"] == "done", view
        first = view["clips"][0]["id"]
        r = c.patch(f"/api/clips/{first}", json={"title": "Edited before the update"}, headers=h)
        assert r.status_code == 200, r.text
        view = c.get(f"/api/jobs/{done['id']}").json()
        files = {}
        for clip in view["clips"]:
            d = c.get(f"/api/clips/{clip['id']}/download")
            files[clip["id"]] = {"status": d.status_code, "bytes": len(d.content)}
        state["jobs"]["done"] = {"id": done["id"], "view": view, "files": files}
        kr = c.post("/api/keys", json={"name": "live"}, headers=h)  # the default scopes, billing:read included
        state["api_key"] = kr.json().get("key") if kr.status_code == 201 else None
        state["users"]["paid"]["before_queued"] = snapshot(c)
        up2 = upload(c, h)
        queued = job(c, h, up2["upload_id"], clips=2)  # left queued: the old code's reservation, new code finishes it
        state["jobs"]["queued_paid"] = {"id": queued["id"], "reserved": queued["credits_reserved"],
                                       "funding": queued.get("funding")}
        state["users"]["paid"]["at_update"] = snapshot(c)
        state["users"]["paid"]["ledger"] = c.get("/api/billing/ledger", params={"limit": 100}).json()

        h = login(c, free["email"])
        state["users"]["free"]["before_queued"] = snapshot(c)
        up3 = upload(c, h)
        fq = job(c, h, up3["upload_id"], clips=2)
        state["jobs"]["queued_free"] = {"id": fq["id"], "reserved": fq["credits_reserved"],
                                       "shorts_reserved": fq.get("shorts_reserved"), "funding": fq.get("funding")}
        state["users"]["free"]["at_update"] = snapshot(c)
        state["users"]["free"]["ledger"] = c.get("/api/billing/ledger", params={"limit": 100}).json()

    (run / "old_state.json").write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")
    print(json.dumps({"done_job": state["jobs"]["done"]["id"], "clips": len(state["jobs"]["done"]["view"]["clips"]),
                      "queued": [state["jobs"]["queued_paid"]["id"], state["jobs"]["queued_free"]["id"]],
                      "paid_at_update": state["users"]["paid"]["at_update"],
                      "free_at_update": state["users"]["free"]["at_update"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
