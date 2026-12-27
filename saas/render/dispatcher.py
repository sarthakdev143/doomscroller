"""Hand a claimed job to a GitHub Actions runner, or render it here.

The worker calls three things (saas/jobs/worker.py), and nothing else in the worker knows about remote rendering:

* `offer(worker, job_id, ...)` from `Worker.process`, after the claim. Any earlier hand-off of the job is
  superseded first (a re-claim after a worker died must never meet a live runner). With `SAAS_RENDER_BACKEND=gha`
  it fetches the source here (`engine.prepare`: yt-dlp from this machine's address, which YouTube does not block),
  picks a target and dispatches. It returns `dispatched=True` when a runner now owns the render; otherwise the
  worker renders locally, from the already fetched source.
* `may_claim(worker)` before each claim: false when every healthy target is at its cap or resting after a rate
  limit. That is backpressure, not a failure: jobs wait in the queue instead of landing on this machine.
* `run_fallback(worker)`: renders here one job whose hand-off failed after dispatch (the monitor or the runner moved
  it to `fallback`), taking it with a guarded UPDATE so two workers never both do.

Credits never move here: the job was reserved at creation and is settled or released by the worker's own
`_succeed` / `_fail` / `_finish_without_clips`, whichever side finishes it.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Callable, Optional

from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..common import utcnow
from ..config import settings
from ..jobs import storage
from ..models.jobs import RUNNING_STATUSES, Job
from ..models.render import HELD, REMOTE_ACTIVE, RenderDispatch, RenderEvent, RenderTarget
from . import tokens
from .config import PINNED_RUNNING_COMMIT, parse_list, render_settings
from .github import GitHub, GitHubError, parse_tokens

log = logging.getLogger("saas.render")

PROTOCOL = 1
RUNNER_POOL = "render-runners"
# A dispatch's token outlives the slowest path: waiting for a runner, the source download, the run's own timeout.
_TOKEN_SLACK_MIN = 30
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass
class Outcome:
    dispatched: bool
    prepared: Optional[dict] = None
    reason: str = ""


@dataclass
class Plan:
    action: str  # remote | wait | local
    target: Optional[str] = None
    reason: str = ""


# ---- the GitHub client ----------------------------------------------------------------------------
_client_lock = threading.Lock()
_client: Optional[GitHub] = None
# Tests (and nothing else) replace this to talk to a fake GitHub.
client_factory: Optional[Callable[[], GitHub]] = None


def github() -> GitHub:
    global _client
    if client_factory is not None:
        return client_factory()
    with _client_lock:
        if _client is None or _client.tokens != parse_tokens(render_settings.gha_token):
            _client = GitHub(render_settings.gha_token, render_settings.gha_api_base,
                             timeout=render_settings.gha_timeout_s)
        return _client


def enabled() -> bool:
    return render_settings.gha_enabled


def account_of(target: str) -> str:
    return target.split("/", 1)[0].lower()


def app_url() -> str:
    return (render_settings.render_app_url or settings.public_url).rstrip("/")


# ---- events ---------------------------------------------------------------------------------------

def event(db: Session, kind: str, *, target: str = "", job_id: Optional[str] = None,
          dispatch_id: Optional[str] = None, detail: str = "") -> None:
    db.add(RenderEvent(kind=kind[:32], target=target[:200], job_id=job_id, dispatch_id=dispatch_id,
                       detail=str(detail or "")[:500]))
    log.info("render %s%s%s%s", kind, f" target={target}" if target else "", f" job={job_id}" if job_id else "",
             f": {detail}" if detail else "")


# ---- targets --------------------------------------------------------------------------------------

def targets() -> list[str]:
    return parse_list(render_settings.gha_targets)


def target_rows(db: Session) -> dict[str, RenderTarget]:
    names = targets()
    rows = {r.target: r for r in db.query(RenderTarget).filter(RenderTarget.target.in_(names)).all()} if names else {}
    missing = [n for n in names if n not in rows]
    for n in missing:
        row = RenderTarget(target=n)
        db.add(row)
        rows[n] = row
    if missing:
        try:
            db.commit()
        except IntegrityError:  # another process added it first
            db.rollback()
            rows = {r.target: r for r in db.query(RenderTarget).filter(RenderTarget.target.in_(names)).all()}
    return rows


def _target(db: Session, name: str) -> RenderTarget:
    return target_rows(db).get(name) or db.get(RenderTarget, name) or RenderTarget(target=name)


def target_ready(row: RenderTarget, now) -> bool:
    return not ((row.disabled_until and row.disabled_until > now) or (row.backoff_until and row.backoff_until > now))


def local_load(db: Session) -> dict[str, int]:
    rows = (db.query(RenderDispatch.target, func.count()).filter(RenderDispatch.state.in_(REMOTE_ACTIVE))
            .group_by(RenderDispatch.target).all())
    return {t: int(n) for t, n in rows}


def loads(db: Session, rows: dict[str, RenderTarget], now) -> dict[str, int]:
    """Each target's load: our own live dispatches, or what GitHub last counted (queued + in progress) when that is
    fresh and higher (a run of another workflow, a selftest, a dispatch another box made)."""
    ours = local_load(db)
    fresh = timedelta(seconds=max(120, 3 * render_settings.gha_poll_s))
    out = {}
    for name, row in rows.items():
        gh = row.gh_active if row.gh_checked_at and now - row.gh_checked_at < fresh else 0
        out[name] = max(ours.get(name, 0), int(gh or 0))
    return out


def record_failure(db: Session, target: str, err: GitHubError | str, *, job_id: Optional[str] = None) -> None:
    """A target's failure: a block (auth, forbidden, missing, invalid) rests it at once; anything else rests it after
    SAAS_GHA_FAILURES_TO_DISABLE in a row. A rate limit only pauses it until GitHub's reset."""
    now = utcnow()
    row = _target(db, target)
    kind = err.kind if isinstance(err, GitHubError) else "infra"
    message = err.message if isinstance(err, GitHubError) else str(err)
    row.last_error_at = now
    row.last_error = f"{kind}: {message}"[:300]
    if kind == "rate_limited":
        wait = getattr(err, "retry_after", None) or 60.0
        row.backoff_until = now + timedelta(seconds=float(wait))
        event(db, "rate_limited", target=target, job_id=job_id, detail=f"resting {int(wait)}s")
    else:
        row.consecutive_failures = int(row.consecutive_failures or 0) + 1
        blocked = isinstance(err, GitHubError) and err.blocks_target
        if blocked or row.consecutive_failures >= max(1, render_settings.gha_failures_to_disable):
            minutes = render_settings.gha_disable_minutes * (4 if blocked else 1)
            row.disabled_until = now + timedelta(minutes=minutes)
            row.disabled_reason = row.last_error
            event(db, "target_disabled", target=target, job_id=job_id, detail=f"{minutes} min: {row.last_error}")
    db.add(row)
    db.commit()


def record_success(db: Session, target: str, *, dispatched: bool = False) -> None:
    row = _target(db, target)
    row.consecutive_failures = 0
    row.last_ok_at = utcnow()
    if row.disabled_until and row.disabled_until <= utcnow():
        row.disabled_until, row.disabled_reason = None, None
    if dispatched:
        row.dispatched_total = int(row.dispatched_total or 0) + 1
        from app import balance

        balance.record(RUNNER_POOL, target)
    db.add(row)
    db.commit()


# ---- the pinned code ------------------------------------------------------------------------------
_code_check: dict[str, tuple[bool, float]] = {}


def code_ref_on_github(ref: str) -> bool:
    """Whether the runner's checkout target exists (checked hourly; an error checking counts as yes)."""
    repo = (render_settings.gha_code_repo or "").strip()
    if not repo:
        return True
    # The running commit is on GitHub by construction (config.running_commit). Asking the API with the render
    # account's token wrongly said no once the code repo was hidden from other accounts, and every job rendered here.
    if ref and ref == PINNED_RUNNING_COMMIT:
        return True
    key = f"{repo}@{ref}"
    hit = _code_check.get(key)
    if hit and time.monotonic() - hit[1] < 3600:
        return hit[0]
    try:
        ok = github().commit_exists(repo, ref)
    except GitHubError:
        ok = True
    _code_check[key] = (ok, time.monotonic())
    return ok


# ---- planning -------------------------------------------------------------------------------------

def plan(db: Session, *, exclude: tuple[str, ...] = (), ignore_cap: bool = False, network: bool = True) -> Plan:
    """What to do with the next job: remote (to `target`), wait (full or rate limited), or local. `network=False`
    (the admin page) skips the hourly check that the pinned commit is on GitHub."""
    if not enabled():
        return Plan("local", reason="backend_local")
    names = [t for t in targets() if t not in exclude]
    if not targets():
        return Plan("local", reason="no_targets")
    if not parse_tokens(render_settings.gha_token):
        return Plan("local", reason="no_token")
    if not render_settings.code_ref_ok():
        return Plan("local", reason="no_code_ref")
    if not names:
        return Plan("local", reason="targets_exhausted")
    now = utcnow()
    rows = target_rows(db)
    ready = [t for t in names if target_ready(rows[t], now)]
    if not ready:
        resting = [t for t in names if not (rows[t].disabled_until and rows[t].disabled_until > now)]
        return Plan("wait", reason="rate_limited") if resting else Plan("local", reason="targets_disabled")
    if network and github().resting_until():
        return Plan("wait", reason="rate_limited")
    if network and not code_ref_on_github(render_settings.gha_code_ref.strip()):
        return Plan("local", reason="code_ref_not_on_github")
    load = loads(db, rows, now)
    per_account: dict[str, int] = {}
    for name, n in load.items():
        per_account[account_of(name)] = per_account.get(account_of(name), 0) + n
    cap = max(1, render_settings.gha_account_cap)
    open_ = [t for t in ready if per_account.get(account_of(t), 0) < cap]
    if not open_:
        if not ignore_cap:
            return Plan("local" if render_settings.gha_overflow == "local" else "wait", reason="at_capacity")
        open_ = ready
    from app import balance  # here, not at import: app.config must not load before the worker clears its env file

    # Soft per-repo caps (BALANCE_CAPS "render-runners", in dispatches: Actions minutes) hold the job in the queue,
    # never send it to this machine.
    free = [t for t in open_ if balance.wait(RUNNER_POOL, [t]) <= 0]
    if not free:
        return Plan("wait", reason="at_capacity")

    def busy(t: str) -> tuple[int, int]:
        return per_account.get(account_of(t), 0), load.get(t, 0)

    least = min(map(busy, free))
    # Among the least busy, the one with the fewest dispatches this hour (app/balance.py).
    return Plan("remote", target=balance.pick(RUNNER_POOL, [t for t in free if busy(t) == least]))


def may_claim(worker) -> bool:
    """Before a claim: False only when the backend is healthy but full (or resting), so clip jobs stay queued."""
    if not enabled():
        return True
    db = worker.sessions()
    try:
        return plan(db).action != "wait"
    except Exception:
        log.exception("render plan failed; claiming for a local render")
        return True
    finally:
        db.close()


# ---- the hand-off ---------------------------------------------------------------------------------

def supersede_active(db: Session, job_id: str, *, keep: Optional[str] = None) -> int:
    """End every earlier hand-off of this job (a re-claim after a worker died, or a requeue). The monitor cancels
    their runs; their tokens stop working at once because the routes require a live dispatch."""
    cond = [RenderDispatch.job_id == job_id, RenderDispatch.state.in_(HELD + ("local",))]
    if keep:
        cond.append(RenderDispatch.id != keep)
    res = db.execute(update(RenderDispatch).where(*cond).values(state="superseded", finished_at=utcnow(),
                                                                reason="the job was claimed again"))
    db.commit()
    return int(res.rowcount or 0)


def _relative_in_user(path: Optional[str], user_id: str) -> Optional[str]:
    if not path:
        return None
    p = Path(path)
    if not p.is_file() or not storage.within(p, storage.user_dir(user_id)):
        return None
    return storage.relative(p)


def _assets(user_id: str, logo_path: Optional[str], custom_memes) -> list[dict]:
    out = []
    items = ([("logo", logo_path)] if logo_path else []) + [("meme", m) for m in (custom_memes or [])]
    for n, (kind, path) in enumerate(items):
        rel = _relative_in_user(path, user_id)
        if rel is None:
            continue
        p = Path(path)
        name = _SAFE_NAME.sub("_", p.name)[-120:] or f"{kind}{p.suffix.lower()}"
        out.append({"id": f"a{n}", "kind": kind, "path": rel, "name": name, "size": p.stat().st_size})
    return out


def _guarded(db: Session, dispatch_id: str, frm: tuple[str, ...], **values) -> bool:
    res = db.execute(update(RenderDispatch).where(RenderDispatch.id == dispatch_id, RenderDispatch.state.in_(frm))
                     .values(**values))
    db.commit()
    return res.rowcount == 1


def offer(worker, job_id: str, *, source: str, options: dict, watermark_text: Optional[str], recent_memes,
          logo_path: Optional[str], custom_memes, work_dir: Path, on_stage) -> Outcome:
    """Try to hand this claimed job to a runner. EngineError from fetching the source propagates (the job fails as a
    local fetch would); every other problem means a local render, never a failed job."""
    db = worker.sessions()
    try:
        supersede_active(db, job_id)
        job = db.get(Job, job_id)
        if job is None or job.kind != "clip" or not enabled():
            return Outcome(False)
        if job.source_urls:  # highlights from several links: each fetched here, so it renders here too
            event(db, "local", job_id=job_id, detail="several_sources")
            db.commit()
            return Outcome(False, reason="several_sources")
        first = plan(db, ignore_cap=True)  # claimed already: a full target only means GitHub queues the run
        if first.action != "remote":
            event(db, "local", job_id=job_id, detail=first.reason)
            db.commit()
            return Outcome(False, reason=first.reason)
        user_id = job.user_id
    except Exception:  # remote rendering must never be the reason a job fails: render it here
        db.rollback()
        log.exception("render hand-off check for %s failed; rendering locally", job_id)
        return Outcome(False, reason="handoff_error")
    finally:
        db.close()

    prepared = worker.engine.prepare(source=source, work_dir=work_dir)  # EngineError propagates
    on_stage("fetching", 0.1)  # may raise JobCanceled
    try:
        return _dispatch(worker, job_id, user_id, prepared, options=options, watermark_text=watermark_text,
                         recent_memes=recent_memes, logo_path=logo_path, custom_memes=custom_memes)
    except Exception:
        log.exception("render hand-off of %s failed; rendering locally", job_id)
        db = worker.sessions()  # a row made before the error would otherwise leave a second, remote render alive
        try:
            supersede_active(db, job_id)
        except Exception:
            db.rollback()
            log.exception("could not end the hand-off row of %s", job_id)
        finally:
            db.close()
        return Outcome(False, prepared, reason="handoff_error")


def offer_motion(worker, job_id: str, *, options: dict, script: dict, watermark_text: Optional[str]) -> Outcome:
    """Hand a confirmed "Prompt to video" job to a runner. There is no source to fetch: the script travels in the
    spec, so the runner needs no secret. It requires the `motion` capability (a runner whose workflow did not install
    the motion stack, or whose code is older, refuses it), and the workflow installs that stack only for `mode`
    motion. Not dispatched means the worker keeps the job waiting for a runner: it never renders on this machine."""
    db = worker.sessions()
    try:
        supersede_active(db, job_id)
        job = db.get(Job, job_id)
        if job is None or not enabled():
            return Outcome(False, reason="backend_local")
        spec = {"options": dict(options or {}), "watermark_text": watermark_text, "script": dict(script or {})}
        row, reason = start_run(db, origin="saas", job_id=job_id, user_id=job.user_id, source_rel="", source_size=0,
                                meta={}, spec=spec, assets=[], capabilities={"motion": True}, mode="motion",
                                owner_worker=worker.worker_id)
        if row is None:
            event(db, "waiting", job_id=job_id, detail=f"motion: {reason}")
            db.commit()
        return Outcome(row is not None, reason=reason)
    finally:
        db.close()


def needed_capabilities(have, options) -> dict:
    """What a runner must have for this job: this machine's capabilities (so a runner without its keys does not make
    worse clips), with prompt search, extra formats, translated captions and highlights required only by a job that
    uses them.
    Of the caption looks,
    only the job's own counts, and not the default ``bold``, which every runner version draws the same; Hindi word
    timing does not count for a job asked for in English, nor the newer languages for one in English or Hindi
    (app/clipper/languages.py). So a runner on older code refuses only the jobs it would
    get wrong, not every job, until ``SAAS_GHA_CODE_REF`` catches up."""
    from ..jobs.engine import search_and_format_kwargs

    caps = dict(have or {})
    options = dict(options or {})
    asked = search_and_format_kwargs(options)
    caps["prompt_search"] = "prompt" in asked
    caps["formats"] = "aspects" in asked
    caps["translated_captions"] = "caption_languages" in asked
    captioned = set(asked.get("caption_languages", ()))
    caps["highlights"] = options.get("output") == "highlights"
    style = str(options.get("caption_style") or "bold")
    for name in [k for k in caps if k.startswith("caption_style_")]:
        if style == "bold" or name != f"caption_style_{style}" or not options.get("captions", True):
            caps.pop(name)
    language = str(options.get("language") or "auto")
    if language == "en":
        caps.pop("sarvam_word_timing", None)
    # English and Hindi every runner version captions; a named language needs only its own key, "auto" every one. A
    # caption language needs its own key too: the runner must know it to translate into it.
    for name in [k for k in caps if k.startswith("language_")]:
        if name[len("language_"):] in captioned:
            continue
        if language in ("en", "hi") or (language != "auto" and name != f"language_{language}"):
            caps.pop(name)
    return caps


def _dispatch(worker, job_id: str, user_id: str, prepared: dict, *, options, watermark_text, recent_memes,
              logo_path, custom_memes) -> Outcome:
    db = worker.sessions()
    try:
        source_rel = _relative_in_user(prepared.get("path"), user_id)
        if source_rel is None:
            event(db, "local", job_id=job_id, detail="prepared source outside the customer's folder")
            db.commit()
            return Outcome(False, None, reason="bad_source_path")
        meta = {k: v for k, v in prepared.items() if k not in ("path", "meter", "capabilities")}
        spec = {"options": dict(options or {}), "watermark_text": watermark_text,
                "recent_memes": [str(m)[:200] for m in list(recent_memes or [])[:60]]}
        row, reason = start_run(db, origin="saas", job_id=job_id, user_id=user_id, source_rel=source_rel,
                                source_size=int(prepared.get("size_bytes") or 0), meta=meta, spec=spec,
                                assets=_assets(user_id, logo_path, custom_memes),
                                capabilities=needed_capabilities(prepared.get("capabilities"), options),
                                prepare_meter=dict(prepared.get("meter") or {}), owner_worker=worker.worker_id)
        if row is not None:
            return Outcome(True, prepared)
        if reason == "superseded":  # the job was claimed again meanwhile: the monitor cancels the run
            return Outcome(False, prepared, reason=reason)
        event(db, "fallback", job_id=job_id, detail=f"rendering here: {reason}")
        db.commit()
        return Outcome(False, prepared, reason=reason)
    finally:
        db.close()


def start_run(db: Session, *, origin: str, job_id: str, user_id: str, source_rel: str, source_size: int, meta: dict,
              spec: dict, assets: list, capabilities: dict, prepare_meter: Optional[dict] = None,
              code_ref: Optional[str] = None, mode: str = "render",
              owner_worker: Optional[str] = None) -> tuple[Optional[RenderDispatch], str]:
    """Dispatch one run to the best target, trying the next one when GitHub refuses. Shared by customer jobs
    (`origin="saas"`) and the owner's channel pipeline (`origin="owner"`, app/clipper/remote.py), so both draw on the
    same targets, caps and health. `mode` is the workflow's input: "motion" also installs the motion stack.
    -> (the dispatched row, "") or (None, why nothing was dispatched)."""
    tried: list[str] = []
    last_reason = "no_target"
    gh = github()
    while True:
        p = plan(db, exclude=tuple(tried), ignore_cap=True)
        if p.action != "remote" or not p.target:
            return None, (p.reason if not tried else last_reason)
        target = p.target
        tried.append(target)
        minutes = render_settings.gha_pickup_minutes + render_settings.gha_run_timeout_minutes + _TOKEN_SLACK_MIN
        exp = int(time.time()) + minutes * 60
        row = RenderDispatch(job_id=job_id, user_id=user_id, origin=origin, target=target, account=account_of(target),
                             state="dispatching", code_ref=(code_ref or render_settings.gha_code_ref).strip(),
                             token_exp=exp, source_path=source_rel, source_meta=meta, source_size=int(source_size or 0),
                             assets=assets, spec=spec, capabilities=dict(capabilities or {}),
                             prepare_meter=dict(prepare_meter or {}), owner_worker=owner_worker,
                             owner_seen_at=utcnow() if origin == "owner" else None)
        db.add(row)
        db.commit()
        token = tokens.mint_job_token(row.id, job_id, exp)
        ticket = tokens.seal_ticket(target, {"v": PROTOCOL, "m": "render", "t": token, "u": app_url(),
                                             "j": job_id, "d": row.id})
        inputs = {"corr": row.id, "job": job_id, "ticket": ticket, "code_ref": row.code_ref, "mode": mode}
        try:
            gh.dispatch(target, render_settings.gha_workflow, render_settings.gha_ref, inputs)
        except GitHubError as exc:
            # Reviewer MEDIUM #10: a lost response (kind "network") is just as ambiguous as a
            # 5xx after the POST — GitHub may have accepted the dispatch. Same handling.
            if exc.kind in ("server", "network"):
                # B-S13 (2026-12-25 audit): a 5xx AFTER the POST may mean GitHub accepted the
                # dispatch and choked answering. Failing over immediately would start a second
                # run for the same job. Mark dispatched-unknown and let the monitor reconcile
                # by correlation id; if no run appears, the lease-expiry path falls back.
                if _guarded(db, row.id, ("dispatching",), state="dispatched", dispatched_at=utcnow()):
                    event(db, "dispatch_unknown", target=target, job_id=job_id, dispatch_id=row.id,
                          detail=f"{exc.kind}: {exc.message}")
                    db.commit()
                    db.refresh(row)
                    return row, ""
                return None, "superseded"
            _guarded(db, row.id, ("dispatching",), state="undelivered", finished_at=utcnow(),
                     reason=f"{exc.kind}: {exc.message}"[:300])
            event(db, "dispatch_failed", target=target, job_id=job_id, dispatch_id=row.id,
                  detail=f"{exc.kind}: {exc.message}")
            record_failure(db, target, exc, job_id=job_id)
            last_reason = f"dispatch_{exc.kind}"
            continue
        if not _guarded(db, row.id, ("dispatching",), state="dispatched", dispatched_at=utcnow()):
            return None, "superseded"
        record_success(db, target, dispatched=True)
        event(db, "dispatched", target=target, job_id=job_id, dispatch_id=row.id,
              detail="owner channel" if origin == "owner" else "")
        db.commit()
        db.refresh(row)
        return row, ""


# ---- fallbacks ------------------------------------------------------------------------------------

def to_fallback(db: Session, dispatch: RenderDispatch, reason: str, *, infra: bool = True) -> bool:
    """Take a live hand-off back for a local render (guarded: loses to a result that is already being saved)."""
    if not _guarded(db, dispatch.id, REMOTE_ACTIVE, state="fallback", reason=reason[:300]):
        return False
    row = _target(db, dispatch.target)
    row.fallbacks_total = int(row.fallbacks_total or 0) + 1
    db.add(row)
    event(db, "fallback", target=dispatch.target, job_id=dispatch.job_id, dispatch_id=dispatch.id, detail=reason)
    db.commit()
    if infra:
        record_failure(db, dispatch.target, reason, job_id=dispatch.job_id)
    return True


def prepared_from(dispatch: RenderDispatch) -> Optional[dict]:
    """The fetched source as the engine takes it, if the file is still there."""
    path = storage.resolve(dispatch.source_path)
    if path is None or not path.is_file():
        return None
    return {**(dispatch.source_meta or {}), "path": str(path)}


def run_fallback(worker) -> bool:
    """Render one fallen-back job here. True when there was one (taken by this worker or by another). An error here
    is logged and reported as "nothing to do", so it can never stop the worker from claiming jobs."""
    db = worker.sessions()
    try:
        row = (db.query(RenderDispatch).filter(RenderDispatch.state == "fallback", RenderDispatch.origin == "saas")
               .order_by(RenderDispatch.created_at.asc()).first())
        if row is None:
            return False
        if not _guarded(db, row.id, ("fallback",), state="local", local_worker=worker.worker_id):
            return True
        # A fallen-back job is rendered here without being claimed: stamp this worker as its owner so its
        # guarded writes/releases pass (a stale worker from before the fallback cannot). Only the claimant that
        # handed it off may be taken over; a job re-claimed after recovery already has a live owner.
        cond = [Job.id == row.job_id, Job.status.in_(RUNNING_STATUSES)]
        if row.owner_worker:  # null on hand-offs from before owner_worker was recorded
            cond.append(Job.worker_id == row.owner_worker)
        res = db.execute(update(Job).where(*cond).values(worker_id=worker.worker_id))
        db.commit()
        job = db.get(Job, row.job_id)
        if res.rowcount != 1 or job is None or job.status not in RUNNING_STATUSES:
            _guarded(db, row.id, ("local",), state="closed", finished_at=utcnow(),
                     reason=("the job has another owner" if job is not None and job.status in RUNNING_STATUSES
                             else "the job had already ended"))
            return True
        prepared = prepared_from(row)
        dispatch_id, job_id = row.id, row.job_id
    except Exception:
        db.rollback()
        log.exception("looking for fallen-back render hand-offs failed")
        return False
    finally:
        db.close()
    try:
        worker.process(job_id, local_only=True, prepared=prepared)
    finally:
        db = worker.sessions()
        try:
            _guarded(db, dispatch_id, ("local",), state="closed", finished_at=utcnow())
        finally:
            db.close()
    return True
