"""Seed a scratch SaaS database for the app-UI screenshots (.github/workflows/app-ui-preview.yml).

Never the owner's data: SAAS_DATABASE_URL and SAAS_DATA_DIR must name a scratch location (the workflow uses the
runner's temp dir); the script refuses anything else. Jobs run through the real Worker with a mock engine whose
clips are the three committed Shorts (saas/web/static/media/d), so every player, poster and title on the
screenshots is this product's own output, and the ledger, free meters and statuses are the real code's.

    SAAS_DATABASE_URL=sqlite:///$TMP/preview.db SAAS_DATA_DIR=$TMP/data ... python scripts/app_preview/seed.py $TMP

Writes <out>/seed.json: session cookies per account and the ids the capture script visits.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MEDIA = ROOT / "saas" / "web" / "static" / "media" / "d"
os.environ.setdefault("DOOMSCROLLER_ENV_FILE", "")
os.environ.setdefault("SAAS_ENV_FILE", "")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# The real source the committed Shorts were cut from (film.json's "source"; docs/saas/landing-d-sources.md), used
# with permission. Two jobs cut the same video with different options, as a customer re-running one would. The
# thumbnail is the one a YouTube link really carries (yt-dlp's "thumbnail"), so the job pages show what they will
# in production: a remote image, drawn with no referrer. The length is kept under the free plan's 10-minute cap.
_MB = "6C-xmYnZ_Rc"
_MB_TITLE = "Drive Around Earth In Lamborghini, Keep It!"
_MB_THUMB = f"https://i.ytimg.com/vi/{_MB}/maxresdefault.jpg"
SOURCES = [
    {"url": f"https://www.youtube.com/watch?v={_MB}", "title": _MB_TITLE, "thumbnail": _MB_THUMB,
     "duration_s": 596.0, "shorts": [0, 1], "tags": ["#lamborghini", "#challenge", "#roadtrip", "#mrbeast"]},
    {"url": f"https://youtu.be/{_MB}", "title": _MB_TITLE, "thumbnail": _MB_THUMB,
     "duration_s": 596.0, "shorts": [2], "tags": ["#lamborghini", "#police", "#roadtrip", "#mrbeast"]},
]


def _scratch_roots() -> list[Path]:
    """Where a scratch database may live: the runner's temp dir on Actions, else the system temp dir."""
    import tempfile

    roots = [Path(tempfile.gettempdir())]
    if os.environ.get("RUNNER_TEMP"):
        roots.insert(0, Path(os.environ["RUNNER_TEMP"]))
    return [r.resolve() for r in roots]


def _inside(path: Path, roots: list[Path]) -> bool:
    path = path.resolve()
    return any(path == r or r in path.parents for r in roots)


def _guard() -> None:
    """Only ever a fresh database in a temp dir: never the owner's saas.db, never an existing file."""
    url = os.environ.get("SAAS_DATABASE_URL", "")
    data = os.environ.get("SAAS_DATA_DIR", "")
    if not url.startswith("sqlite:///") or not data:
        raise SystemExit("refusing: set SAAS_DATABASE_URL=sqlite:///<temp>/x.db and SAAS_DATA_DIR=<temp>/data")
    db_file = Path(url[len("sqlite:///"):])
    roots = _scratch_roots()
    if not _inside(db_file, roots) or not _inside(Path(data), roots):
        raise SystemExit(f"refusing: the database and data dir must be under {', '.join(map(str, roots))}")
    if db_file.exists():
        raise SystemExit(f"refusing: {db_file} already exists; the preview seeds a new database only")
    if os.environ.get("SAAS_ENGINE", "mock") != "mock":
        raise SystemExit("refusing: the preview runs the mock engine only")


def _shorts() -> list[dict]:
    return json.loads((MEDIA / "shorts.json").read_text(encoding="utf-8"))["shorts"]


def main(out_dir: str) -> int:
    _guard()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    import pyotp

    from saas.auth import keys, sessions, totp
    from saas.auth import service as auth_service
    from saas.billing import catalog, ledger
    from saas.common import utcnow
    from saas.db import SessionLocal, init_db
    from saas.jobs import probe, service, ssrf
    from saas.jobs.engine import EngineError, MockEngine
    from saas.jobs.worker import Worker
    from saas.models.core import User

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import editor_seed

    init_db()
    db = SessionLocal()
    catalog.seed_catalog(db)
    db.commit()

    shorts = _shorts()
    by_url = {s["url"]: s for s in SOURCES}

    # No network: a link's metadata is the source it names; DNS answers a public address.
    ssrf.resolve_host = lambda host, port: ["142.250.190.78"]

    def fake_meta(url: str) -> dict:
        src = by_url.get(url) or SOURCES[0]
        return {"title": src["title"], "duration_s": src["duration_s"], "thumbnail": src["thumbnail"], "webpage_url": url,
                "extractor": "Youtube", "uploader": "MrBeast"}

    probe.ytdlp_metadata = fake_meta

    class ShortsEngine(MockEngine):
        """The mock engine's rows and bundles, with the committed Shorts as the clip files. With `editor`, the first
        clip's bundle is a real one (scripts/app_preview/editor_seed.py), for the editor's screenshots."""

        def __init__(self, source: dict, *, editor: bool = False, **kw):
            super().__init__(source_duration_s=source["duration_s"], **kw)
            self.source = source
            self.editor = editor

        def run(self, **kw) -> dict:
            result = super().run(**kw)
            picks = self.source["shorts"]
            result["clips"] = result["clips"][:len(picks)]
            result["moments_found"] = len(picks)  # the strong moments this source holds
            for clip, n in zip(result["clips"], picks):
                s = shorts[n]
                shutil.copyfile(MEDIA / s["file"], clip["path"])
                shutil.copyfile(MEDIA / s["poster"], clip["thumbnail_path"])
                shutil.copyfile(MEDIA / s["file"], clip["source_excerpt_path"])
                manifest = Path(clip["manifest_path"])
                m = json.loads(manifest.read_text(encoding="utf-8"))
                m["duration_s"] = s["duration"]
                m["edit"]["segments"] = [[0.0, s["duration"]]]
                m["moment"] = {"hook": s["hook"], "title": s["title"]}
                manifest.write_text(json.dumps(m), encoding="utf-8")
                clip.update(duration_s=s["duration"], end_s=clip["start_s"] + s["duration"], title=s["title"],
                            # "Can you eat 10,000 calories?" keeps its own mark, never "calories?."
                            description=s["hook"] + ("" if s["hook"][-1:] in ".?!" else ".")
                            + (f"\n\nCredit: {s['credit']}" if s.get("credit") else ""),
                            hashtags=self.source["tags"] + ["#shorts"])
                if self.editor and n == picks[0]:
                    editor_seed.rewrite_bundle(clip, MEDIA / s["file"], MEDIA / s["poster"], s["hook"])
                else:
                    editor_seed.fill_formats(clip, MEDIA / s["file"], MEDIA / s["poster"])
            result["source"] = {"title": self.source["title"], "duration_s": self.source["duration_s"],
                                "author": "MrBeast"}
            return result

    def user(email: str, name: str, *, role: str = "user", plan: str = "free") -> User:
        u = User(email=email, email_canonical=auth_service.canonical_email(email), name=name, role=role,
                 status="active", plan_slug=plan, referral_code=email.split("@")[0][:8] + "01",
                 email_verified_at=utcnow(), signup_risk={"grant_free_credits": True}, flags={},
                 timezone="Asia/Kolkata")
        db.add(u)
        db.flush()
        ledger.ensure_account(db, u.id)
        ledger.grant_free(db, u.id, 10, 10, idempotency_key=f"preview:free:{u.id}")
        u.free_credits_granted_at = utcnow()
        db.commit()
        return u

    def cookie(u: User, *, mfa: bool = False, ua: str = "") -> str:
        sess, raw = sessions.create(db, u, None, method="google", mfa=mfa)
        sess.user_agent = ua or ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                 "Chrome/131.0 Safari/537.36")
        sess.ip = "203.0.113.24"
        db.commit()
        return raw

    def run_job(u: User, src: dict, *, clips: int, fail: EngineError | None = None, aspect: list | None = None,
                editor: bool = False) -> str:
        options = {"clips": clips, "max_clip_seconds": 45, **({"aspect": aspect} if aspect else {})}
        job = service.create_job(db, u, source_url=src["url"], options=options)
        job_id = job.id
        db.commit()
        Worker(engine=ShortsEngine(src, fail_with=fail, editor=editor)).run_one()
        db.expire_all()
        return job_id

    # ---- the main account: a pack bought, two finished jobs, one that failed, one still running ----------------
    main_user = user("asha@example.com", "Asha Rao")
    ledger.grant(db, main_user.id, 250, kind="purchase", idempotency_key=f"preview:pack:{main_user.id}",
                 note="250 minutes (₹99)")
    db.commit()
    # Three frames of each clip; the first clip carries a real editing bundle (the editor's screenshots).
    done_a = run_job(main_user, SOURCES[0], clips=2, aspect=["9:16", "1:1", "16:9"], editor=True)
    done_b = run_job(main_user, SOURCES[1], clips=3)  # one strong moment: "This video had 1 strong moment."
    failed = run_job(main_user, SOURCES[1], clips=1,
                     fail=EngineError("no_speech", "We couldn't find any speech to cut on in that video."))
    # A video from a prompt whose script waits for review (the mock engine's sample script and check; no AI). Before
    # the running job: the free plan runs one job at a time, and a script in review is not one.
    review_id = service.create_job(db, main_user, options={
        "output": "motion", "seconds": 45, "template": "facts",
        "prompt": "What would happen if the Moon disappeared"}).id
    Worker(engine=MockEngine()).run_one()
    db.expire_all()
    # A job frozen mid-render: created for real (credits reserved), then left at a stage with no worker.
    running = service.create_job(db, main_user, source_url=SOURCES[0]["url"], options={"clips": 3, "max_clip_seconds": 45})
    running.status = running.stage = "rendering"
    running.progress = 0.62
    running.started_at = utcnow() - timedelta(minutes=3)
    running.heartbeat_at = utcnow()
    running_id = running.id
    db.commit()

    from saas.models.jobs import Clip

    # One row per Short (a Short's other formats are rows of their own, under primary_id).
    clips = [c.id for c in db.query(Clip).filter(Clip.user_id == main_user.id, Clip.primary_id.is_(None))
             .order_by(Clip.created_at, Clip.idx)]
    editor_clip = (db.query(Clip.id).filter(Clip.job_id == done_a, Clip.primary_id.is_(None)).order_by(Clip.idx)
                   .first()[0])
    try:
        keys.create(db, main_user, "Laptop", ["jobs:read", "jobs:write", "clips:read"])
        db.commit()
    except Exception as exc:  # the free plan may not allow keys; the page then shows its empty state
        db.rollback()
        print(f"[seed] no API key: {exc}")
    try:  # two webhook endpoints: one delivering, one switched off after failing (the notice the page shows)
        from saas.common import new_id
        from saas.models.webhooks import WebhookEndpoint
        from saas.webhooks import service as webhooks

        for url, note, events, failing in (
                ("https://hooks.example.com/shorts/ready", "Production", list(webhooks.DEFAULT_EVENTS), False),
                ("https://staging.example.com/webhooks/doomscroller-clips-staging-environment", "Staging",
                 ["job.completed", "clip.ready", "credits.low"], True)):
            endpoint = WebhookEndpoint(id=new_id("whe_"), user_id=main_user.id, url=url, description=note,
                                       events=events, status="disabled" if failing else "active")
            webhooks._set_secret(endpoint, webhooks.new_secret())
            if failing:
                endpoint.disabled_reason, endpoint.disabled_at = "failing", utcnow() - timedelta(hours=1)
                endpoint.consecutive_failures, endpoint.failing_since = 20, utcnow() - timedelta(hours=9)
                endpoint.last_failure_at, endpoint.last_error = utcnow() - timedelta(hours=1), "http_error"
            else:
                endpoint.last_success_at = utcnow() - timedelta(minutes=12)
            db.add(endpoint)
        db.commit()
    except Exception as exc:
        db.rollback()
        print(f"[seed] no webhook endpoints: {exc}")
    main_sid = cookie(main_user)
    cookie(main_user, ua="Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
                         "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1")

    # ---- a brand-new account: nothing yet -------------------------------------------------------------------
    fresh = user("dev@example.com", "Dev Mehta")
    fresh_sid = cookie(fresh)

    # ---- the owner: admin with 2FA on this session -----------------------------------------------------------
    admin = user("owner@example.com", "Owner", role="admin")
    setup = totp.begin_setup(db, admin)
    totp.confirm_setup(db, admin, pyotp.TOTP(setup["secret"]).now())
    db.commit()
    admin_sid = cookie(admin, mfa=True)

    # ---- the waitlist: an invite to show the invited sign-up page --------------------------------------------
    invite = ""
    try:
        sys.path.insert(0, str(ROOT / "scripts"))
        import saas_manage

        for n, mail in enumerate(["meera@example.com", "kabir@example.com", "zoya@example.com"]):
            saas_manage._invite_link(db, mail, add=True)
        from saas.models.waitlist import WaitlistEntry

        entry = db.query(WaitlistEntry).filter(WaitlistEntry.email == "meera@example.com").one()
        invite = entry.invite_code or ""
        db.commit()
    except Exception as exc:
        db.rollback()
        print(f"[seed] no waitlist invite: {exc}")

    data = {"cookies": {"main": main_sid, "fresh": fresh_sid, "admin": admin_sid},
            "jobs": {"done": done_a, "done_b": done_b, "failed": failed, "running": running_id, "review": review_id},
            "clips": clips, "editor_clip": editor_clip, "admin_user": main_user.id, "invite": invite}
    (out / "seed.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in data.items() if k != "cookies"}, indent=1))
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "preview-out"))
