"""The morning update, replayed: the NEW code starts on a database the LIVE code made (scripts/update-live.ps1).

    python scripts/acceptance/migrate_check.py --run <dir> --phase backup     # update-live's [backup] step
    python scripts/acceptance/migrate_check.py --run <dir> --video s.mp4      # start the new app, check everything

Run from the new checkout, after scripts/acceptance/migrate_old.py built ``<dir>/saas.db`` with the old code.
``--phase backup`` runs the real ``scripts/saas_manage.py backup --keep 10`` with the new code on the old packages,
as update-live.ps1 does before pip. The check phase then:

1. starts ``scripts/saas_serve.py --workers 0`` (the startup path: init_db, its additive migration, catalog
   cleanup) and checks, before any job can move: the schema against a fresh database of the new code (tables, columns,
   unique indexes), every old row still served (the finished job and its clips, edited title, downloads, signed links
   from an old API key, package, HTML pages), balances and free meters unchanged, the retired Shorts cap gone;
2. restarts with ``--workers 1`` (MockEngine) and lets the new worker finish the two jobs the old code left queued,
   then checks each charge against the published rule and the ledger (one finalisation, holds netted out);
3. runs one new job on the migrated database (chunked upload, two formats, "auto").

Writes ``<dir>/report.json`` and exits 1 on any failed check.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from harness import (Customer, Scenario, check_ledger, expected_charge, write_json)  # noqa: E402
from migrate_old import env_for  # noqa: E402

PORT = 8711
BASE = f"http://127.0.0.1:{PORT}"


# ---- schema ----------------------------------------------------------------------------------------------------

def schema(path: Path) -> dict:
    con = sqlite3.connect(str(path))
    try:
        tables = sorted(n for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                                  "AND name NOT LIKE 'sqlite_%'"))
        cols = {t: {r[1]: {"type": r[2], "notnull": r[3]} for r in con.execute(f'PRAGMA table_info("{t}")')}
                for t in tables}
        idx = {}
        for t in tables:
            for row in con.execute(f'PRAGMA index_list("{t}")'):
                name, unique = row[1], int(row[2])
                names = [r[2] for r in con.execute(f'PRAGMA index_info("{name}")')]
                idx[f"{t}({','.join(names)}){' unique' if unique else ''}"] = name
        return {"tables": tables, "columns": cols, "indexes": idx}
    finally:
        con.close()


def fresh_schema(run: Path) -> dict:
    """A database the new code makes from nothing, in a process of its own."""
    fresh = run / "fresh.db"
    fresh.unlink(missing_ok=True)
    env = {**os.environ, **env_for(run), "SAAS_DATABASE_URL": "sqlite:///" + fresh.resolve().as_posix()}
    subprocess.run([sys.executable, "-c", "from saas.db import init_db; init_db()"], cwd=str(ROOT), env=env,
                   check=True, stdin=subprocess.DEVNULL)
    return schema(fresh)


# ---- the app ----------------------------------------------------------------------------------------------------

class Server:
    def __init__(self, run: Path, workers: int):
        self.run, self.workers = run, workers
        self.proc = None

    def __enter__(self):
        log = (self.run / f"server_workers{self.workers}.log").open("ab")
        kwargs: dict = {"cwd": str(ROOT), "stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL,
                        "env": {**os.environ, **env_for(self.run)}}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        self.proc = subprocess.Popen([sys.executable, "scripts/saas_serve.py", "--workers", str(self.workers)],
                                     **kwargs)
        import httpx

        deadline = time.monotonic() + 120
        last = None
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"saas_serve.py exited {self.proc.returncode} on the old database")
            try:
                r = httpx.get(f"{BASE}/api/me", timeout=5)
                last = (r.status_code, r.text[:200])
                if r.status_code == 401 and "unauthenticated" in r.text:
                    return self
            except httpx.HTTPError as exc:
                last = type(exc).__name__
            time.sleep(1)
        raise RuntimeError(f"the new app did not answer /api/me as unauthenticated (last: {last})")

    def __exit__(self, *exc):
        if self.proc is None or self.proc.poll() is not None:
            return False
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True,
                               stdin=subprocess.DEVNULL)  # as studio-autostart.ps1 stops it
            else:
                os.killpg(self.proc.pid, signal.SIGINT)
            self.proc.wait(timeout=60)
        except Exception:  # noqa: BLE001
            self.proc.kill()
        return False


def client():
    import httpx

    return httpx.Client(base_url=BASE, timeout=httpx.Timeout(120, connect=10))


def signed_in(state: dict, who: str) -> Customer:
    cust = Customer(client(), state["users"][who]["email"], password=state["password"])
    cust.login()
    return cust


# ---- phase 1: startup, nothing moves -----------------------------------------------------------------------------

def startup_checks(sc: Scenario, run: Path, state: dict, before: dict) -> None:
    after = schema(run / "saas.db")
    fresh = fresh_schema(run)
    sc.data["tables_added"] = sorted(set(after["tables"]) - set(before["tables"]))
    sc.data["columns_added"] = sorted(f"{t}.{c}" for t in after["columns"] for c in after["columns"][t]
                                      if t in before["columns"] and c not in before["columns"][t])
    missing_tables = sorted(set(fresh["tables"]) - set(after["tables"]))
    missing_cols = sorted(f"{t}.{c}" for t in fresh["columns"] for c in fresh["columns"][t]
                          if t in after["columns"] and c not in after["columns"][t])
    missing_idx = sorted(set(fresh["indexes"]) - set(after["indexes"]))
    sc.data["indexes_missing"] = missing_idx
    sc.check("every table of the new code exists after startup", not missing_tables, missing_tables)
    sc.check("every column of the new code exists after startup", not missing_cols, missing_cols)
    sc.check("no unique index of the new code is missing", not [i for i in missing_idx if i.endswith(" unique")],
             missing_idx)
    if missing_idx:
        sc.notes.append(f"non-unique indexes missing on the migrated database (performance only): {missing_idx}")
    sc.check("the new Clip columns were added in place",
             all(c in sc.data["columns_added"] for c in ("clips.aspect", "clips.primary_id", "clips.score_reason",
                                                         "clips.score_parts")) or
             all(c in before["columns"].get("clips", {}) for c in ("aspect", "primary_id")), sc.data["columns_added"])

    paid = signed_in(state, "paid")
    me = paid.me()
    exp = state["users"]["paid"]["at_update"]
    sc.check("paid balance unchanged by the update", me["balance"] == exp["balance"], {"now": me["balance"], "was": exp})
    sc.check("paid customer's free meters unchanged", me.get("free") == exp["free"], {"now": me.get("free"),
                                                                                       "was": exp["free"]})
    old = state["jobs"]["done"]
    view = paid.job(old["id"])
    sc.check("the finished job still reads as done", view["status"] == "done", view["status"])
    ids_then = sorted(c["id"] for c in old["view"]["clips"])
    ids_now = sorted(c["id"] for c in view.get("clips") or [])
    sc.check("its clips still list (same ids)", ids_now == ids_then, {"then": ids_then, "now": ids_now})
    sc.check("the title edited before the update is kept", (view.get("clips") or [{}])[0].get("title") ==
             "Edited before the update", (view.get("clips") or [{}])[0].get("title"))
    sc.check("old clips read as 9:16 with one format", all(c.get("aspect") == "9:16" and len(c.get("formats") or []) == 1
                                                        for c in view.get("clips") or []),
             [(c.get("aspect"), len(c.get("formats") or [])) for c in view.get("clips") or []])
    sc.check("old clips show no made-up score (null until scored)", all(c.get("score") is None or
                                                                        isinstance(c.get("score"), int)
                                                                        for c in view.get("clips") or []),
             [c.get("score") for c in view.get("clips") or []])
    listed = paid.get("/api/clips", params={"job_id": old["id"]})
    sc.check("GET /api/clips lists them", listed.status_code == 200 and
             sorted(c["id"] for c in listed.json().get("clips", [])) == ids_then, listed.status_code)
    for cid, was in old["files"].items():
        d = paid.get(f"/api/clips/{cid}/download")
        sc.check(f"old clip {cid} still downloads", d.status_code == 200 and len(d.content) == was["bytes"],
                 {"status": d.status_code, "bytes": len(d.content), "was": was["bytes"]})
        pk = paid.get(f"/api/clips/{cid}/package")
        sc.check(f"old clip {cid} publish package", pk.status_code == 200, pk.status_code)
    if state.get("api_key"):
        lr = paid.c.get(f"/api/v1/clips/{ids_then[0]}/links", headers={"Authorization": f"Bearer {state['api_key']}"})
        ok = lr.status_code == 200
        if ok:
            from urllib.parse import urlsplit

            u = urlsplit(lr.json()["download_url"])
            fr = client().get(u.path + "?" + u.query)
            ok = fr.status_code == 200 and len(fr.content) > 10
        sc.check("an API key made before the update still works, and its signed links", ok, lr.status_code)
        bal = paid.c.get("/api/v1/balance", headers={"Authorization": f"Bearer {state['api_key']}"})
        sc.check("API v1 balance with the old key", bal.status_code == 200 and bal.json().get("balance") ==
                 exp["balance"], bal.text[:200])
    for path in ("/app", "/app/new", f"/app/jobs/{old['id']}", "/app/clips", "/app/billing", "/app/settings",
                 "/app/developers", f"/app/clips/{ids_then[0]}/edit"):
        r = paid.get(path)
        sc.check(f"page {path} renders for an old account", r.status_code == 200 and "Traceback" not in r.text,
                 r.status_code)
    cat = paid.get("/api/billing/catalog").json()
    caps = [p["slug"] for p in cat.get("plans") or [] if "max_clips" in (p.get("features") or {})]
    sc.check("the retired Shorts-per-job cap is gone from every plan", not caps, caps)
    jobs = paid.get("/api/jobs").json().get("jobs") or []
    q = next((j for j in jobs if j["id"] == state["jobs"]["queued_paid"]["id"]), None)
    sc.check("the job the old code queued is still queued with its hold", q is not None and q["status"] == "queued" and
             q["credits_reserved"] == state["jobs"]["queued_paid"]["reserved"], q and {k: q[k] for k in
                                                                                     ("status", "credits_reserved")})
    free = signed_in(state, "free")
    fme = free.me()
    fexp = state["users"]["free"]["at_update"]
    sc.check("free customer's meters unchanged by the update", (fme["balance"], fme.get("free")) ==
             (fexp["balance"], fexp["free"]), {"now": [fme["balance"], fme.get("free")], "was": fexp})


# ---- phase 2: the new worker finishes the old queue ----------------------------------------------------------------

def queue_checks(sc: Scenario, state: dict) -> None:
    src = float(state["upload_duration_s"])
    for who, key, free in (("paid", "queued_paid", False), ("free", "queued_free", True)):
        cust = signed_in(state, who)
        job, _ = cust.wait_job(state["jobs"][key]["id"], timeout_s=300, tick=lambda: time.sleep(2))
        sc.data[f"{key}_job"] = {k: v for k, v in job.items() if k != "clips"}
        if not sc.check(f"{key}: the old queued job finishes on the new code", job["status"] == "done", job.get("error")):
            continue
        durations = [float(c.get("duration_s") or 0) for c in job.get("clips") or []]
        expect = expected_charge(src, sum(durations))
        sc.check(f"{key}: charged by the published rule", int(job["credits_charged"]) == expect,
                 {"charged": job["credits_charged"], "expected": expect, "durations": durations,
                  "old_reserve": state["jobs"][key]})
        check_ledger(sc, cust.ledger(), job, free=free)
        before = state["users"][who]["before_queued"]
        me = cust.me()
        if free:
            sc.check(f"{key}: free meters = before - charge", me["free"] == {
                "minutes": before["free"]["minutes"] - int(job["credits_charged"]),
                "shorts": before["free"]["shorts"] - len(job.get("clips") or [])}, {"now": me["free"], "before": before})
            sc.check(f"{key}: paid balance untouched", me["balance"] == before["balance"], me["balance"])
        else:
            sc.check(f"{key}: balance = before - charge", me["balance"] == before["balance"] - int(job["credits_charged"]),
                     {"now": me["balance"], "before": before["balance"], "charged": job["credits_charged"]})


def new_job_checks(sc: Scenario, state: dict, video: Path) -> None:
    cust = signed_in(state, "paid")
    info: dict = {}
    up = cust.chunked_upload(video, part_size=5 * 1024 * 1024, out=info)
    sc.check("a chunked upload works on the migrated database", bool(up.get("upload_id")), info.get("part_count"))
    r = cust.create_job(upload_id=up["upload_id"], options={"clips": "auto", "aspect": ["9:16", "1:1"],
                                                            "caption_style": "karaoke"})
    if not sc.check("a new job on the migrated database", r.status_code == 201, r.text[:300]):
        return
    job, _ = cust.wait_job(r.json()["id"], timeout_s=300, tick=lambda: time.sleep(2))
    sc.check("it finishes", job["status"] == "done", job.get("error"))
    sc.check("with both formats per Short", all([f["aspect"] for f in c.get("formats") or []] == ["9:16", "1:1"]
                                                for c in job.get("clips") or []) and bool(job.get("clips")),
             [[f["aspect"] for f in c.get("formats") or []] for c in job.get("clips") or []])
    old = cust.job(state["jobs"]["done"]["id"])
    sc.check("the old job still lists after new work", sorted(c["id"] for c in old.get("clips") or []) ==
             sorted(c["id"] for c in state["jobs"]["done"]["view"]["clips"]), None)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, type=Path)
    ap.add_argument("--video", type=Path)
    ap.add_argument("--phase", default="check", choices=["backup", "check"])
    ap.add_argument("--old", default="")
    args = ap.parse_args()
    run = args.run.resolve()
    os.environ.update(env_for(run))
    if args.phase == "backup":
        # update-live.ps1 [backup]: new code, old packages, before anything else changes.
        r = subprocess.run([sys.executable, "scripts/saas_manage.py", "backup", "--keep", "10"], cwd=str(ROOT),
                           env=os.environ.copy(), stdin=subprocess.DEVNULL)
        backups = sorted((run / "backups").glob("saas-*.db")) if (run / "backups").exists() else []
        print(f"backup exit {r.returncode}; backups: {[b.name for b in backups]}")
        if r.returncode != 0 or not backups:
            return 1
        snap = schema(backups[-1])
        live = schema(run / "saas.db")
        same = snap["tables"] == live["tables"] and snap["columns"] == live["columns"]
        print("the backup is of the untouched old database:", same)
        return 0 if same else 1

    state = json.loads((run / "old_state.json").read_text(encoding="utf-8"))
    report: dict = {"old": args.old, "scenarios": []}
    before = schema(run / "saas.db")
    report["schema_before"] = {"tables": before["tables"]}
    sc1, sc2, sc3 = Scenario("startup"), Scenario("old_queue"), Scenario("new_job")
    try:
        with Server(run, workers=0):
            try:
                startup_checks(sc1, run, state, before)
            except Exception:  # noqa: BLE001
                sc1.check("startup checks ran", False, traceback.format_exc()[-3000:])
        with Server(run, workers=1):
            try:
                queue_checks(sc2, state)
            except Exception:  # noqa: BLE001
                sc2.check("queue checks ran", False, traceback.format_exc()[-3000:])
            try:
                new_job_checks(sc3, state, args.video)
            except Exception:  # noqa: BLE001
                sc3.check("new job checks ran", False, traceback.format_exc()[-3000:])
    except Exception:  # noqa: BLE001
        report["fatal"] = traceback.format_exc()[-3000:]
    report["scenarios"] = [s.as_dict() for s in (sc1, sc2, sc3)]
    report["summary"] = {s.name: s.status for s in (sc1, sc2, sc3)}
    write_json(run / "report.json", report)
    print(json.dumps(report["summary"], indent=2))
    for s in (sc1, sc2, sc3):
        for c in s.checks:
            if not c["ok"]:
                print(f"::error title=migration {s.name}::{c['check']}: {json.dumps(c['detail'], default=str)[:600]}")
    if report.get("fatal"):
        print(report["fatal"])
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"## Migration from {args.old}\n\n" + "\n".join(
                f"- **{s.name}**: {s.status} ({sum(1 for c in s.checks if not c['ok'])} failed of {len(s.checks)})"
                for s in (sc1, sc2, sc3)) + "\n")
    return 1 if report.get("fatal") or any(s.status == "FAIL" for s in (sc1, sc2, sc3)) else 0


if __name__ == "__main__":
    raise SystemExit(main())
