"""Release acceptance, end to end: the real SaaS app, the real worker, real AI, driven like a customer.

    python scripts/acceptance/e2e.py --source talk.mp4 --out $RUNNER_TEMP/acceptance [--scenarios main,cancel]

Starts ``scripts/saas_serve.py --workers 1`` (uvicorn on 127.0.0.1:8700 plus one worker process, SAAS_ENGINE=clipper)
on a fresh SQLite database and data folder, seeds the test accounts straight into that database (users, paid credits,
free meters: what an admin grant or a payment would leave), signs each one in through /auth/login and from then on
uses only the routes a customer's browser or script uses. See scenarios.py for what each scenario asserts.

Writes ``<out>/upload/``: report.json (every check), one JSON per scenario, the server log, low-bitrate copies of the
Shorts (public-domain NASA footage only), contact sheets and caption-sync frame grabs (scripts/showcase/judge.py).
Exit 1 when any scenario FAILs. The AI/STT keys come from the environment (the workflow maps the repository secrets
into this step only) and are never printed; scripts/showcase/scrub_artifacts.py checks the upload folder afterwards.

This runs on a GitHub-hosted Ubuntu runner, never on the owner's machine, and only on public-domain footage.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import traceback
import uuid
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

PORT = int(os.environ.get("ACCEPT_PORT", "8700"))
BASE = f"http://127.0.0.1:{PORT}"
# A Vimeo page link, which the app now fetches as its player URL (app.clipper.netguard.fetchable_url): 22439234 is
# public, embeddable and not DRM-protected. 76979871 is DRM-only on every format, so its estimate must be refused
# (source_protected) rather than its job failing mid-download; it is tried only if the first one is unavailable.
DEFAULT_LINKS = ["https://vimeo.com/22439234", "https://vimeo.com/76979871"]


def configure_env(run: Path, engine: str) -> dict:
    """The SaaS settings for this run, in os.environ (the server inherits them) before anything imports saas."""
    db = run / "saas.db"
    env = {
        "DOOMSCROLLER_ENV_FILE": "",
        "SAAS_ENV_FILE": "",
        "SAAS_ENV": "dev",  # prod forces Secure cookies, which an http://127.0.0.1 client never sends back
        "SAAS_ENGINE": engine,
        "SAAS_DATABASE_URL": "sqlite:///" + db.as_posix(),
        "SAAS_DATA_DIR": str(run / "data"),
        "SAAS_SECRET_KEY": os.environ.get("SAAS_SECRET_KEY") or secrets.token_urlsafe(48),
        "SAAS_HOST": "127.0.0.1",
        "SAAS_PORT": str(PORT),
        "SAAS_PUBLIC_URL": BASE,
        "SAAS_HIBP_ENABLED": "false",
        "SAAS_LAUNCH_MODE": "open",
        "SAAS_WORKER_POLL_S": "1",
        "SAAS_BACKGROUND_MAINTENANCE": "false",
        "SAAS_RENDER_BACKEND": "local",
        "SAAS_UPLOAD_DISK_RESERVE_GB": "1",
        "PYTHONUNBUFFERED": "1",
    }
    os.environ.update(env)
    return env


class Server:
    def __init__(self, run: Path):
        self.log_path = run / "server.log"
        self.proc: Optional[subprocess.Popen] = None

    def start(self) -> dict:
        log = self.log_path.open("ab")
        kwargs: dict = {"cwd": str(ROOT), "stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        self.proc = subprocess.Popen([sys.executable, "scripts/saas_serve.py", "--workers", "1"], **kwargs)
        import httpx

        deadline = time.monotonic() + 120
        last = None
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"saas_serve.py exited with {self.proc.returncode}; see server.log")
            try:
                r = httpx.get(f"{BASE}/api/me", timeout=5)
                last = (r.status_code, r.text[:200])
                if r.status_code == 401 and "unauthenticated" in r.text:
                    return {"ready_after_s": round(120 - (deadline - time.monotonic()), 1), "me": last}
            except httpx.HTTPError as exc:
                last = type(exc).__name__
            time.sleep(1)
        raise RuntimeError(f"the app did not answer /api/me as unauthenticated within 120 s (last: {last})")

    def stop(self) -> None:
        if self.proc is None or self.proc.poll() is not None:
            return
        try:
            if os.name != "nt":
                os.killpg(self.proc.pid, signal.SIGINT)
            else:  # as studio-autostart.ps1 stops it: the server and its job workers
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True,
                               stdin=subprocess.DEVNULL)
            self.proc.wait(timeout=90)
        except Exception:  # noqa: BLE001
            self.proc.kill()


def seed_user(email: str, *, plan: str = "creator", credits: int = 0, free: tuple = (0, 0), paid: bool = False) -> str:
    """An account as an admin grant or a payment would leave it (email verified, credits, free meters)."""
    from saas.auth import passwords
    from saas.auth import service as auth_service
    from saas.billing import ledger
    from saas.common import utcnow
    from saas.db import session_scope
    from saas.models.core import User
    from harness import PASSWORD

    with session_scope() as db:
        user = User(email=email, email_canonical=auth_service.canonical_email(email),
                    password_hash=passwords.hash_password(PASSWORD), role="user", status="active", plan_slug=plan,
                    referral_code=uuid.uuid4().hex[:8], email_verified_at=utcnow(),
                    signup_risk={"grant_free_credits": True}, first_paid_at=utcnow() if paid else None, flags={})
        db.add(user)
        db.flush()
        ledger.ensure_account(db, user.id)
        if credits:
            ledger.grant(db, user.id, int(credits), kind="admin_adjust", idempotency_key=f"accept:{user.id}:paid",
                         note="acceptance seed")
        if free[0] or free[1]:
            ledger.grant_free(db, user.id, int(free[0]), int(free[1]), idempotency_key=f"accept:{user.id}:free")
        return user.id


def job_meter(db_path: Path, job_id: str) -> Optional[dict]:
    try:
        con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=30)
        try:
            row = con.execute("SELECT meter FROM jobs WHERE id = ?", (job_id,)).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    if not row or row[0] is None:
        return None
    try:
        return json.loads(row[0]) if isinstance(row[0], str) else row[0]
    except ValueError:
        return None


def clip_rows(db_path: Path, job_id: str) -> list[dict]:
    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute("SELECT id, idx, path, manifest_path, aspect, primary_id, duration_s FROM clips "
                           "WHERE job_id = ? AND deleted_at IS NULL ORDER BY idx, aspect", (job_id,)).fetchall()
    finally:
        con.close()
    return [dict(r) for r in rows]


def ffprobe_seconds(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, stdin=subprocess.DEVNULL, check=True).stdout
    return float(out.strip())


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ---- evidence ----------------------------------------------------------------------------------------------------

def _ff(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True, stdin=subprocess.DEVNULL)


def rendition_caps(video: Path, manifest: Path, out: Path, picks: int = 6) -> None:
    """Six full-width frames of a clip's other format, at mid-word times of the clip's own captions, side by side."""
    caps = json.loads(manifest.read_text(encoding="utf-8")).get("captions") or []
    if not caps:
        return
    chosen = [caps[int(k * (len(caps) - 1) / (picks - 1))] for k in range(picks)] if len(caps) >= picks else caps
    tmp = out.parent / f".{out.stem}"
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        frames = []
        for k, c in enumerate(chosen):
            at = (float(c["start_s"]) + float(c["end_s"])) / 2
            frame = tmp / f"{k}.png"
            _ff(["-ss", f"{at:.3f}", "-i", str(video), "-frames:v", "1", "-vf", "scale=540:-2", str(frame)])
            frames.append(frame)
        inputs = [arg for f in frames for arg in ("-i", str(f))]
        _ff([*inputs, "-filter_complex", f"hstack=inputs={len(frames)}", str(out)] if len(frames) > 1
            else [*inputs, str(out)])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def evidence(ctx, db_path: Path, data_dir: Path, up: Path, report: dict) -> None:
    """Low-bitrate copies, contact sheets and caption-sync grabs of the Shorts of public-domain footage."""
    sys.path.insert(0, str(ROOT / "scripts" / "showcase"))
    try:
        from judge import judge_clip
    except Exception as exc:  # noqa: BLE001
        report.setdefault("evidence_errors", []).append(f"judge import: {type(exc).__name__}: {exc}")
        judge_clip = None
    clips_dir, judge_dir = up / "clips", up / "judge"
    clips_dir.mkdir(parents=True, exist_ok=True)
    judge_dir.mkdir(parents=True, exist_ok=True)
    judged: dict = {}
    for name in ("main", "low_balance", "free"):  # link sources are not ours to republish: JSON only
        res = ctx.results.get(name)
        if not res:
            continue
        rows = clip_rows(db_path, res["job"]["id"])
        manifests = {r["id"]: data_dir / r["manifest_path"] for r in rows if r["manifest_path"]}
        for row in rows:
            src = data_dir / row["path"]
            aspect = (row["aspect"] or "9:16").replace(":", "x")
            stem = f"{name}_{row['idx'] + 1:02d}_{aspect}"
            try:
                scale = "scale=540:-2" if aspect == "9x16" else "scale=540:-2"
                _ff(["-i", str(src), "-vf", scale, "-c:v", "libx264", "-preset", "veryfast", "-crf", "31",
                     "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", str(clips_dir / f"{stem}.mp4")])
                rows_n = max(1, int((float(row["duration_s"] or 2) / 2 + 7) // 8))
                _ff(["-i", str(src), "-vf", f"fps=0.5,scale=216:-2,tile=8x{rows_n}", "-frames:v", "1",
                     str(judge_dir / f"{stem}_sheet.jpg")])
            except Exception as exc:  # noqa: BLE001
                report.setdefault("evidence_errors", []).append(f"{stem}: {type(exc).__name__}: {exc}")
            if row["primary_id"] and row["primary_id"] in manifests:
                try:  # another frame of a clip: full-size grabs at the primary's mid-word times (judge.py covers 9:16)
                    rendition_caps(src, manifests[row["primary_id"]], judge_dir / f"{stem}_caps.jpg")
                except Exception as exc:  # noqa: BLE001
                    report.setdefault("evidence_errors", []).append(f"{stem} caps: {type(exc).__name__}: {exc}")
            if row["manifest_path"] and not row["primary_id"]:
                try:  # the edit as made: words, cutaways, beats, framing (public-domain footage only)
                    shutil.copyfile(data_dir / row["manifest_path"], judge_dir / f"{stem}_manifest.json")
                except OSError as exc:
                    report.setdefault("evidence_errors", []).append(f"{stem} manifest: {exc}")
            if judge_clip is not None and row["manifest_path"] and not row["primary_id"]:
                manifest = data_dir / row["manifest_path"]
                try:
                    out = judge_dir / stem
                    out.mkdir(parents=True, exist_ok=True)
                    judged[stem] = judge_clip(manifest, out)
                except Exception as exc:  # noqa: BLE001
                    judged[stem] = {"error": f"{type(exc).__name__}: {str(exc)[-400:]}"}
    (judge_dir / "judge.json").write_text(json.dumps(judged, indent=2, ensure_ascii=False, default=str),
                                          encoding="utf-8")


def log_findings(log_path: Path) -> dict:
    if not log_path.is_file():
        return {}
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    pick = lambda pred: [ln[:400] for ln in lines if pred(ln)]  # noqa: E731
    return {
        "lines": len(lines),
        "errors": pick(lambda ln: " ERROR " in ln or "Traceback" in ln)[:80],
        "clipper_warnings": pick(lambda ln: "standalone:" in ln or " WARNING app.clipper" in ln)[:120],
        "rate_limited": len(pick(lambda ln: " 429" in ln or "rate limit" in ln.lower())),
    }


def write_summary(report: dict) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    rows = ["| scenario | status | failed checks | notes |", "|---|---|---|---|"]
    for sc in report["scenarios"]:
        failed = [c["check"] for c in sc["checks"] if not c["ok"]]
        rows.append(f"| {sc['name']} | **{sc['status']}** | {'; '.join(failed)[:300] or '-'} | "
                    f"{'; '.join(sc['notes'])[:300] or '-'} |")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("## Release acceptance (end to end)\n\n" + "\n".join(rows) + "\n")


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--source", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--scenarios", default="")
    ap.add_argument("--engine", default="clipper")
    ap.add_argument("--timeout-min", type=float, default=60)
    args = ap.parse_args(argv)

    run = args.out.resolve()
    up = run / "upload"
    up.mkdir(parents=True, exist_ok=True)
    configure_env(run, args.engine)
    import scenarios as S  # noqa: E402
    from harness import Scenario, write_json  # noqa: E402

    wanted = [s.strip() for s in args.scenarios.split(",") if s.strip()] or list(S.ALL)
    unknown = [s for s in wanted if s not in S.ALL]
    if unknown:
        raise SystemExit(f"unknown scenarios: {unknown}; choose from {list(S.ALL)}")
    source = args.source.resolve()
    report: dict = {"started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "base": BASE,
                    "platform": platform.platform(), "python": sys.version.split()[0],
                    "git_sha": os.environ.get("GITHUB_SHA", ""), "engine": args.engine,
                    "source": {"name": source.name, "bytes": source.stat().st_size, "sha256": sha256(source)},
                    "ai_settings": {k: os.environ.get(k, "") for k in (
                        "CLIP_AI_BACKEND", "CLIP_AI_API_PROVIDER", "CLIP_AI_API_BASE_URL", "CLIP_AI_API_MODEL",
                        "CLIP_AI_API_VISION_MODEL", "CLIP_STT_PROVIDER", "CLIP_STT_MODEL")},
                    "keys_present": {k: bool(os.environ.get(k)) for k in (
                        "CLIP_AI_API_KEY", "CLIP_STT_API_KEY", "DEEPGRAM_API_KEY", "PIXABAY_API_KEY")},
                    "scenarios": []}
    report["source"]["duration_s"] = source_s = round(ffprobe_seconds(source), 2)

    from saas.billing import catalog  # noqa: E402  (after configure_env)
    from saas.db import init_db, session_scope  # noqa: E402

    init_db()
    with session_scope() as db:
        catalog.ensure_seeded(db)
    server = Server(run)
    import httpx

    try:
        report["server"] = server.start()
        ctx = S.Ctx(make_client=lambda: httpx.Client(base_url=BASE, timeout=httpx.Timeout(300, connect=10)),
                    seed_user=seed_user, source=source, source_s=source_s, tick=lambda: time.sleep(3),
                    engine=args.engine, timeout_s=args.timeout_min * 60, data_dir=run / "data",
                    job_meter=lambda job_id: job_meter(run / "saas.db", job_id),
                    link_candidates=[u for u in os.environ.get("ACCEPT_LINKS", "").split(",") if u.strip()]
                    or DEFAULT_LINKS)
        for name in wanted:
            print(f"[accept] scenario {name} ...", flush=True)
            t0 = time.monotonic()
            try:
                sc = S.ALL[name](ctx)
            except Exception as exc:  # noqa: BLE001 - one scenario's crash never costs the others
                sc = Scenario(name)
                sc.check("scenario ran to the end", False, traceback.format_exc()[-3000:])
            sc.data["seconds"] = round(time.monotonic() - t0, 1)
            report["scenarios"].append(sc.as_dict())
            write_json(up / f"scenario_{name}.json", sc.as_dict())
            write_json(up / "report.json", report)
            print(f"[accept] scenario {name}: {sc.status} in {sc.data['seconds']}s "
                  f"({sum(1 for c in sc.checks if not c['ok'])} failed checks)", flush=True)
        try:
            evidence(ctx, run / "saas.db", run / "data", up, report)
        except Exception:  # noqa: BLE001
            report.setdefault("evidence_errors", []).append(traceback.format_exc()[-2000:])
    except Exception:  # noqa: BLE001
        report["fatal"] = traceback.format_exc()[-4000:]
    finally:
        server.stop()
        report["log"] = log_findings(server.log_path)
        report["finished"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        report["summary"] = {sc["name"]: sc["status"] for sc in report["scenarios"]}
        write_json(up / "report.json", report)
        if server.log_path.is_file():
            (up / "server.log").write_bytes(server.log_path.read_bytes())
        write_summary(report)
    print(json.dumps(report["summary"], indent=2), flush=True)
    if report.get("fatal"):
        print(report["fatal"], flush=True)
        return 1
    return 1 if any(sc["status"] == "FAIL" for sc in report["scenarios"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
