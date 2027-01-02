"""Remote rendering on GitHub Actions: the GitHub client (failover, rate limits), the balancer (load, per-account
cap, health), the hand-off from the worker, the monitor (run lookup, pickup timeout, missing and dead runs,
cancels) and every path back to a local render. GitHub is a fake (render_fixtures.FakeGitHub)."""
from __future__ import annotations

from datetime import timedelta

import httpx
import pytest

from core_fixtures import core, login, make_user  # noqa: F401
from render_fixtures import CODE_REF, TARGETS, FakeGitHub, create_job, dispatch_of, gha, sources, worker  # noqa: F401


def _gh(fake: FakeGitHub, tokens="tok1,tok2"):
    from saas.render import github

    return github.GitHub(tokens, "https://api.github.test", transport=fake.transport())


# ---- the GitHub client -------------------------------------------------------------------------------------

def test_dispatch_fails_over_to_the_next_token_on_401_and_remembers():
    from saas.render import github

    github.reset_state()
    fake = FakeGitHub()
    fake.bad_tokens = {"tok1"}
    gh = _gh(fake)
    gh.dispatch("acct-a/render-1", "render.yml", "main", {"corr": "rd_" + "1" * 32})
    assert [c[2] for c in fake.calls] == ["tok1", "tok2"]
    gh.dispatch("acct-a/render-1", "render.yml", "main", {"corr": "rd_" + "2" * 32})
    assert fake.calls[-1][2] == "tok2" and len(fake.calls) == 3  # the refused token goes last now
    github.reset_state()


def test_a_token_blind_to_one_repo_is_skipped_only_there():
    from saas.render import github

    github.reset_state()
    fake = FakeGitHub()
    fake.blind = {"tok1": {"acct-b/render-3"}}
    gh = _gh(fake)
    gh.dispatch("acct-b/render-3", "render.yml", "main", {"corr": "rd_" + "1" * 32})
    gh.dispatch("acct-a/render-1", "render.yml", "main", {"corr": "rd_" + "2" * 32})
    assert [c[2] for c in fake.calls] == ["tok1", "tok2", "tok1"]
    github.reset_state()


@pytest.mark.parametrize("status,headers,body", [
    (429, {"retry-after": "120"}, {"message": "Too many requests"}),
    (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "9999999999"}, {"message": "API rate limit exceeded"}),
    (403, {}, {"message": "You have exceeded a secondary rate limit. Please wait a few minutes."}),
])
def test_rate_limits_rest_the_token_and_never_hammer(status, headers, body):
    from saas.render import github

    github.reset_state()
    fake = FakeGitHub()
    fake.dispatch_fail["acct-a/render-1"] = (status, body, headers)
    gh = _gh(fake, "tok1")
    with pytest.raises(github.GitHubError) as err:
        gh.dispatch("acct-a/render-1", "render.yml", "main", {"corr": "rd_" + "1" * 32})
    assert err.value.kind == "rate_limited" and err.value.retry_after >= 5
    assert not err.value.blocks_target
    n = len(fake.calls)
    with pytest.raises(github.GitHubError) as again:  # resting: no request at all
        gh.dispatch("acct-a/render-2", "render.yml", "main", {"corr": "rd_" + "2" * 32})
    assert again.value.kind == "rate_limited" and len(fake.calls) == n
    assert gh.resting_until() > 0
    github.reset_state()


def test_plain_403_and_422_block_the_target():
    from saas.render import github

    github.reset_state()
    fake = FakeGitHub()
    fake.dispatch_fail["acct-a/render-1"] = (403, {"message": "Actions has been disabled for this user."}, {})
    fake.dispatch_fail["acct-a/render-2"] = (422, {"message": "Workflow does not have 'workflow_dispatch' trigger"}, {})
    gh = _gh(fake)
    with pytest.raises(github.GitHubError) as e1:
        gh.dispatch("acct-a/render-1", "render.yml", "main", {})
    assert e1.value.kind == "forbidden" and e1.value.blocks_target and len(fake.calls) == 2  # both tokens tried
    with pytest.raises(github.GitHubError) as e2:
        gh.dispatch("acct-a/render-2", "render.yml", "main", {})
    assert e2.value.kind == "invalid" and e2.value.blocks_target
    github.reset_state()


def test_runs_are_listed_and_matched_by_correlation_id():
    from saas.render import github

    github.reset_state()
    fake = FakeGitHub()
    gh = _gh(fake)
    gh.dispatch("acct-a/render-1", "render.yml", "main", {"corr": "rd_" + "a" * 32})
    from saas.common import utcnow

    runs = gh.list_runs("acct-a/render-1", "render.yml", utcnow() - timedelta(minutes=5))
    assert github.correlation_of(runs[0]) == "rd_" + "a" * 32
    assert gh.count_active("acct-a/render-1") == 1
    assert gh.cancel_run("acct-a/render-1", runs[0]["id"]) and gh.cancel_run("acct-a/render-1", runs[0]["id"])
    assert gh.count_active("acct-a/render-1") == 0
    github.reset_state()


# ---- the balancer ------------------------------------------------------------------------------------------

def test_plan_picks_the_least_loaded_account_and_target(gha, saas_db):
    from saas.models.render import RenderDispatch
    from saas.render import dispatcher

    p = dispatcher.plan(saas_db)
    assert p.action == "remote" and p.target in TARGETS
    for i in range(3):
        saas_db.add(RenderDispatch(job_id=f"job_{i}", user_id="u", target="acct-a/render-1", account="acct-a",
                                   state="running"))
    saas_db.commit()
    assert dispatcher.plan(saas_db).target == "acct-b/render-3"  # the other account is idle


def test_equally_busy_runners_take_turns_and_a_soft_cap_waits_never_local(gha, saas_db, monkeypatch):
    from app.config import settings as app_settings
    from saas.render import dispatcher

    picked = []
    for _ in range(6):
        target = dispatcher.plan(saas_db).target
        picked.append(target)
        dispatcher.record_success(saas_db, target, dispatched=True)
    assert sorted(picked) == sorted(TARGETS * 2)  # spread evenly, not drained one repo at a time
    monkeypatch.setattr(app_settings, "balance_caps", '{"render-runners": {"hour": 2}}')
    monkeypatch.setattr(dispatcher.render_settings, "gha_overflow", "local")
    p = dispatcher.plan(saas_db)
    assert p.action == "wait" and p.reason == "at_capacity"  # every repo at its soft cap: queue, not this machine


def test_the_per_account_cap_is_backpressure_not_a_fallback(gha, saas_db, monkeypatch):
    from saas.models.render import RenderDispatch
    from saas.render import dispatcher
    from saas.render.config import render_settings

    monkeypatch.setattr(render_settings, "gha_account_cap", 2)
    for i, t in enumerate(["acct-a/render-1", "acct-a/render-2", "acct-b/render-3", "acct-b/render-3"]):
        saas_db.add(RenderDispatch(job_id=f"job_{i}", user_id="u", target=t, account=t.split("/")[0], state="dispatched"))
    saas_db.commit()
    assert dispatcher.plan(saas_db).action == "wait"
    assert dispatcher.plan(saas_db, ignore_cap=True).action == "remote"  # a claimed job still goes (GitHub queues it)
    monkeypatch.setattr(render_settings, "gha_overflow", "local")
    assert dispatcher.plan(saas_db).action == "local"


def test_githubs_own_count_raises_a_targets_load(gha, saas_db):
    from saas.common import utcnow
    from saas.models.render import RenderTarget
    from saas.render import dispatcher

    dispatcher.target_rows(saas_db)
    for name, n in (("acct-a/render-1", 0), ("acct-a/render-2", 0), ("acct-b/render-3", 14)):
        row = saas_db.get(RenderTarget, name)
        row.gh_active, row.gh_checked_at = n, utcnow()
    saas_db.commit()
    assert dispatcher.plan(saas_db).target.startswith("acct-a/")


def test_disabled_targets_are_skipped_and_all_disabled_means_local(gha, saas_db):
    from saas.common import utcnow
    from saas.models.render import RenderTarget
    from saas.render import dispatcher

    dispatcher.target_rows(saas_db)
    for name in TARGETS[:2]:
        saas_db.get(RenderTarget, name).disabled_until = utcnow() + timedelta(minutes=30)
    saas_db.commit()
    assert dispatcher.plan(saas_db).target == "acct-b/render-3"
    saas_db.get(RenderTarget, TARGETS[2]).disabled_until = utcnow() + timedelta(minutes=30)
    saas_db.commit()
    p = dispatcher.plan(saas_db)
    assert p.action == "local" and p.reason == "targets_disabled"


def test_an_unset_code_ref_pins_the_running_commit():
    """SAAS_GHA_CODE_REF was a by-hand step nobody took, so every job rendered locally ("no_code_ref", 2026-12-01)."""
    import subprocess
    from pathlib import Path

    from saas.render import config

    root = Path(__file__).resolve().parents[2]
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
    assert config.running_commit() == head and len(head) == 40


def test_the_pinned_running_commit_counts_as_on_github_without_asking(monkeypatch):
    """Once the code repo was hidden from other accounts, GitHub told the render account's token the commit did not
    exist, and every job rendered on the laptop ("code_ref_not_on_github", 2026-12-05)."""
    from saas.render import dispatcher

    class NotFound:
        def commit_exists(self, repo, ref):
            return False

    monkeypatch.setattr(dispatcher, "github", lambda: NotFound())
    monkeypatch.setattr(dispatcher.render_settings, "gha_code_repo", "owner/code")
    monkeypatch.setattr(dispatcher, "_code_check", {})
    monkeypatch.setattr(dispatcher, "PINNED_RUNNING_COMMIT", "a" * 40)
    assert dispatcher.code_ref_on_github("a" * 40)
    assert not dispatcher.code_ref_on_github("b" * 40)  # a hand-set ref is still checked


def test_misconfiguration_renders_locally(gha, saas_db, monkeypatch):
    from saas.render import dispatcher
    from saas.render.config import render_settings

    for field, value, reason in (("gha_token", "", "no_token"), ("gha_code_ref", "", "no_code_ref"),
                                 ("gha_targets", "not a repo", "no_targets")):
        with monkeypatch.context() as m:
            m.setattr(render_settings, field, value)
            p = dispatcher.plan(saas_db)
            assert (p.action, p.reason) == ("local", reason)
    monkeypatch.setattr(render_settings, "render_backend", "local")
    assert dispatcher.plan(saas_db).action == "local"


def test_target_lists_accept_json_or_commas():
    from saas.render.config import parse_list

    assert parse_list('["a/x", "b/y", "a/x"]') == ["a/x", "b/y"]
    assert parse_list("a/x, b/y ;c/z") == ["a/x", "b/y", "c/z"]
    assert parse_list("../x,https://github.com/a/b,a/b/c") == []


# ---- the hand-off from the worker --------------------------------------------------------------------------

def test_a_claimed_job_is_fetched_here_and_dispatched(client, core, saas_db, sources, gha):
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine
    from saas.render import tokens

    u = make_user(saas_db, "gha@example.com", plan="pro", credits=20)
    h = login(client, "gha@example.com")
    job = create_job(client, h)
    eng = MockEngine()
    assert worker(eng).run_one() == job["id"]
    assert eng.prepares and not eng.calls  # fetched here, not rendered here
    d = dispatch_of(saas_db, job["id"])
    assert d.state == "dispatched" and d.target in TARGETS and d.code_ref == CODE_REF
    assert d.source_meta["title"] == "Mock source" and d.capabilities["deepgram"] is True
    sent = gha.dispatches[0]
    assert sent["ref"] == "main" and sent["inputs"]["corr"] == d.id and sent["inputs"]["job"] == job["id"]
    assert "rt1." not in str(sent) and "app.example" not in str(sent)  # nothing readable in the inputs
    opened = tokens.open_ticket(d.target, sent["inputs"]["ticket"])
    assert opened["u"] == "https://app.example" and opened["j"] == job["id"] and opened["t"].startswith("rt1.")
    with pytest.raises(Exception):
        tokens.open_ticket("acct-b/other", sent["inputs"]["ticket"])  # bound to its repo
    body = client.get(f"/api/jobs/{job['id']}", headers=h).json()
    assert body["status"] == "fetching" and body["credits_reserved"] == 5
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 15  # reserved, nothing settled yet
    from saas.jobs import storage

    assert (storage.job_dir(u.id, job["id"]) / "work" / "long" / "source.mp4").is_file()  # kept for the runner


def test_dispatch_refused_everywhere_falls_back_to_a_local_render(client, core, saas_db, sources, gha):
    from saas.billing import ledger
    from saas.jobs.engine import MockEngine
    from saas.models.render import RenderEvent, RenderTarget

    for t in TARGETS:
        gha.dispatch_fail[t] = (403, {"message": "Repository access blocked"}, {})
    u = make_user(saas_db, "fb@example.com", plan="pro", credits=20)
    h = login(client, "fb@example.com")
    job = create_job(client, h)
    eng = MockEngine()
    worker(eng).run_one()
    body = client.get(f"/api/jobs/{job['id']}", headers=h).json()
    assert body["status"] == "done" and len(body["clips"]) == 2
    assert eng.calls[0]["prepared"]["title"] == "Mock source"  # rendered from the fetched source, not refetched
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 15
    kinds = [e.kind for e in saas_db.query(RenderEvent).all()]
    assert kinds.count("dispatch_failed") == 3 and "fallback" in kinds and "target_disabled" in kinds
    assert all(saas_db.get(RenderTarget, t).disabled_until for t in TARGETS)


def test_a_fetch_failure_fails_the_job_as_a_local_one_would(client, core, saas_db, sources, gha):
    from saas.billing import ledger
    from saas.jobs.engine import EngineError, MockEngine

    u = make_user(saas_db, "ff@example.com", plan="pro", credits=20)
    h = login(client, "ff@example.com")
    job = create_job(client, h)
    worker(MockEngine(prepare_fail_with=EngineError("fetch_failed", "We couldn't download that video."))).run_one()
    body = client.get(f"/api/jobs/{job['id']}", headers=h).json()
    assert body["status"] == "failed" and body["error"]["code"] == "fetch_failed"
    assert not gha.dispatches
    saas_db.expire_all()
    assert ledger.balance(saas_db, u.id) == 20


def test_local_backend_never_calls_github(client, core, saas_db, sources, gha, monkeypatch):
    from saas.jobs.engine import MockEngine
    from saas.render.config import render_settings

    monkeypatch.setattr(render_settings, "render_backend", "local")
    make_user(saas_db, "loc@example.com", plan="pro", credits=20)
    h = login(client, "loc@example.com")
    job = create_job(client, h)
    eng = MockEngine()
    worker(eng).run_one()
    assert client.get(f"/api/jobs/{job['id']}", headers=h).json()["status"] == "done"
    assert not eng.prepares and eng.calls[0]["prepared"] is None and not gha.calls


def test_may_claim_holds_jobs_back_when_full(client, core, saas_db, sources, gha, monkeypatch):
    from saas.render import dispatcher
    from saas.render.config import render_settings

    monkeypatch.setattr(render_settings, "gha_account_cap", 1)
    make_user(saas_db, "cap@example.com", plan="studio", credits=50)
    h = login(client, "cap@example.com")
    w = worker()
    for _ in range(2):
        create_job(client, h)
        w.run_one()
    assert dispatcher.may_claim(w) is False  # both accounts have one run
    create_job(client, h)
    from saas.models.jobs import Job

    saas_db.expire_all()
    assert saas_db.query(Job).filter(Job.status == "queued").count() == 1


# ---- the monitor -------------------------------------------------------------------------------------------

def _monitor():
    from saas.render.monitor import Monitor

    return Monitor(holder="test-monitor")


def _age(db, d, minutes: float):
    from saas.common import utcnow
    from saas.models.render import RenderDispatch

    row = db.get(RenderDispatch, d.id)
    row.dispatched_at = utcnow() - timedelta(minutes=minutes)
    row.created_at = utcnow() - timedelta(minutes=minutes)
    db.commit()


def _dispatched(client, saas_db, email="mon@example.com"):
    make_user(saas_db, email, plan="pro", credits=20)
    h = login(client, email)
    job = create_job(client, h)
    worker().run_one()
    return job, h, dispatch_of(saas_db, job["id"])


def test_monitor_finds_the_run_and_keeps_the_job_alive(client, core, saas_db, sources, gha):
    from saas.models.jobs import Job

    job, _, d = _dispatched(client, saas_db)
    j = saas_db.get(Job, job["id"])
    j.heartbeat_at = j.heartbeat_at - timedelta(minutes=9)
    saas_db.commit()
    old = j.heartbeat_at
    out = _monitor().tick()
    assert out["lease"] and out["fallbacks"] == 0
    d = dispatch_of(saas_db, job["id"])
    assert d.run_id == gha.run_for(d.id)["id"] and d.run_status == "queued" and d.run_url
    saas_db.expire_all()
    assert saas_db.get(Job, job["id"]).heartbeat_at > old
    from saas.render.monitor import Monitor

    assert Monitor(holder="another-box").tick()["lease"] is False  # one poller while the lease lives


def test_a_run_nobody_picks_up_is_cancelled_and_rendered_here(client, core, saas_db, sources, gha):
    from saas.render import dispatcher

    job, h, d = _dispatched(client, saas_db)
    _age(saas_db, d, 16)
    assert _monitor().tick()["fallbacks"] == 1
    d = dispatch_of(saas_db, job["id"])
    assert d.state == "fallback" and d.reason == "not_picked_up"
    assert gha.run_for(d.id)["conclusion"] == "cancelled"
    from saas.jobs.engine import MockEngine

    eng = MockEngine()
    assert dispatcher.run_fallback(worker(eng)) is True
    assert eng.calls[0]["prepared"]["title"] == "Mock source"
    assert client.get(f"/api/jobs/{job['id']}", headers=h).json()["status"] == "done"
    assert dispatch_of(saas_db, job["id"]).state == "closed"
    assert dispatcher.run_fallback(worker(eng)) is False


def test_a_run_that_never_appears_falls_back(client, core, saas_db, sources, gha):
    job, _, d = _dispatched(client, saas_db)
    gha.runs.clear()
    _age(saas_db, d, 4)
    _monitor().tick()
    assert dispatch_of(saas_db, job["id"]).reason == "run_missing"


def test_a_run_that_ended_without_reporting_falls_back(client, core, saas_db, sources, gha):
    job, _, d = _dispatched(client, saas_db)
    run = gha.run_for(d.id)
    run.update(status="completed", conclusion="failure", updated_at="2020-01-01T00:00:00Z")
    _monitor().tick()
    d = dispatch_of(saas_db, job["id"])
    assert d.state == "fallback" and d.reason == "run_failure_without_result"


def test_cancel_finishes_the_job_and_cancels_the_run(client, core, saas_db, sources, gha):
    from saas.billing import ledger
    from saas.models.core import User

    job, h, d = _dispatched(client, saas_db, "cx@example.com")
    from core_fixtures import csrf

    r = client.post(f"/api/jobs/{job['id']}/cancel", headers={**h, **csrf(client)})
    assert r.status_code == 200
    out = _monitor().tick()
    assert out["canceled"] == 1
    assert client.get(f"/api/jobs/{job['id']}", headers=h).json()["status"] == "canceled"
    assert dispatch_of(saas_db, job["id"]).state == "canceled"
    _monitor().tick()  # the orphaned run is cancelled on the next look
    assert gha.run_for(d.id)["conclusion"] == "cancelled"
    saas_db.expire_all()
    u = saas_db.query(User).filter(User.email == "cx@example.com").one()
    assert ledger.balance(saas_db, u.id) == 20


def test_a_requeued_job_supersedes_its_old_hand_off(client, core, saas_db, sources, gha):
    from saas.models.jobs import Job

    job, _, d = _dispatched(client, saas_db, "rq@example.com")
    j = saas_db.get(Job, job["id"])
    j.status, j.stage, j.attempts = "queued", "queued", 1
    saas_db.commit()
    worker().run_one()  # claimed again: the old hand-off dies before the new one starts
    saas_db.expire_all()
    from saas.models.render import RenderDispatch

    states = sorted(r.state for r in saas_db.query(RenderDispatch).filter(RenderDispatch.job_id == job["id"]))
    assert states == ["dispatched", "superseded"]


def test_monitor_counts_active_runs_for_the_balancer(client, core, saas_db, sources, gha):
    from saas.models.render import RenderTarget

    gha.active_extra["acct-b/render-3"] = 7
    _monitor().tick()
    saas_db.expire_all()
    assert saas_db.get(RenderTarget, "acct-b/render-3").gh_active == 7


def _stale_finishing(saas_db, d, *, hours: float):
    """A dispatch whose finish handler flipped it to `finishing` and then died (#345)."""
    from saas.common import utcnow
    from saas.models.render import RenderDispatch

    row = saas_db.get(RenderDispatch, d.id)
    row.state = "finishing"
    row.updated_at = utcnow() - timedelta(hours=hours)
    saas_db.commit()
    saas_db.expire_all()
    return saas_db.get(RenderDispatch, d.id)


def test_a_dispatch_stranded_in_finishing_is_reaped_by_the_monitor(client, core, saas_db, sources, gha):
    from saas.jobs import storage
    from saas.models.jobs import Job

    job, _, d = _dispatched(client, saas_db, "fin@example.com")
    _stale_finishing(saas_db, d, hours=2)
    stage = storage.job_dir(d.user_id, job["id"]) / "work" / "gha" / d.id
    (stage / "out").mkdir(parents=True)
    (stage / "out" / "clip.mp4").write_bytes(b"x")
    before = (saas_db.get(Job, job["id"]).status, saas_db.get(Job, job["id"]).credits_reserved)

    out = _monitor().tick()
    saas_db.expire_all()
    row = dispatch_of(saas_db, job["id"])
    assert row.state == "abandoned" and row.finished_at is not None and out["reaped"] == 1
    assert not stage.exists()  # the staged tree goes with the row, not at job retention
    j = saas_db.get(Job, job["id"])  # the job itself was already settled elsewhere: never touched here
    assert (j.status, j.credits_reserved) == before


def test_the_finishing_race_is_won_exactly_once_whichever_side_is_first(client, core, saas_db, sources, gha):
    from saas.common import utcnow
    from saas.models.render import RenderDispatch
    from saas.render import dispatcher

    # A live handler (just flipped) is never reaped; its exit transition wins and the monitor then no-ops.
    job, _, d = _dispatched(client, saas_db, "race1@example.com")
    _stale_finishing(saas_db, d, hours=0)
    _monitor().tick()
    assert dispatch_of(saas_db, job["id"]).state == "finishing"
    assert dispatcher._guarded(saas_db, d.id, ("finishing",), state="done", finished_at=utcnow()) is True
    row = saas_db.get(RenderDispatch, d.id)  # ageing a finished row must not resurrect it into the sweep
    row.updated_at = utcnow() - timedelta(hours=2)
    saas_db.commit()
    _monitor().tick()
    assert dispatch_of(saas_db, job["id"]).state == "done"

    # The monitor reaps first: the late handler's exit loses the guarded race and changes nothing.
    job, _, d = _dispatched(client, saas_db, "race2@example.com")
    _stale_finishing(saas_db, d, hours=2)
    _monitor().tick()
    assert dispatch_of(saas_db, job["id"]).state == "abandoned"
    assert dispatcher._guarded(saas_db, d.id, ("finishing",), state="done", finished_at=utcnow()) is False
    saas_db.expire_all()
    assert saas_db.get(RenderDispatch, d.id).state == "abandoned"


def test_status_snapshot_reports_backend_targets_and_events(client, core, saas_db, sources, gha):
    from saas.render import status

    _dispatched(client, saas_db, "st@example.com")
    snap = status.snapshot(saas_db)
    assert snap["backend"] == "gha" and len(snap["targets"]) == 3 and snap["active"][0]["state"] == "dispatched"
    assert any(e["kind"] == "dispatched" for e in snap["events"])
    text = status.text(snap)
    assert "render backend: gha" in text and "acct-a/render-1" in text


def test_render_status_cli(gha, saas_db, monkeypatch, capsys):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "saas_manage_cli", Path(__file__).resolve().parents[2] / "scripts" / "saas_manage.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rc = mod.main(["render-status", "--json"])
    import json

    snap = json.loads(capsys.readouterr().out)
    assert snap["backend"] == "gha" and rc in (0, 1)


def test_admin_render_page_and_api(client, core, saas_db, sources, gha):
    from types import SimpleNamespace

    from saas.admin import guard

    job, _, d = _dispatched(client, saas_db, "adm@example.com")
    client.app.dependency_overrides[guard.require_admin] = lambda: SimpleNamespace(
        id="admin1", email="owner@example.com", role="admin", status="active")
    r = client.get("/admin/render")
    assert r.status_code == 200 and "acct-a/render-1" in r.text and job["id"] in r.text and "Render" in r.text
    assert 'href="/admin/render"' in client.get("/admin").text  # in the nav
    snap = client.get("/admin/api/render").json()
    assert snap["backend"] == "gha" and snap["active"][0]["dispatch"] == d.id
    client.app.dependency_overrides.clear()
    assert client.get("/admin/api/render").status_code in (401, 403)


def test_clipper_engine_prepares_and_renders_from_the_fetched_file(core, tmp_path, monkeypatch):
    """The real engine seam with a stubbed pipeline: prepare() describes the fetch, and run(prepared=) renders that
    file (never the link again) with the source's own description."""
    import sys
    import types

    import app.clipper as clipper_pkg

    from saas.jobs.engine import ClipperEngine, EngineError

    seen: dict = {}
    fetched = tmp_path / "work" / "long" / "abc.mp4"

    class ClipError(RuntimeError):
        def __init__(self, code, message):
            super().__init__(message)
            self.code, self.message = code, message

    def prepare_source(source, cache_dir):
        if source == "bad":
            raise ClipError("fetch_failed", "download failed")
        fetched.parent.mkdir(parents=True, exist_ok=True)
        fetched.write_bytes(b"v")
        return {"path": str(fetched), "title": "Big Talk", "keywords": ["k"], "duration_s": 61.0, "size_bytes": 1}

    def clip_to_directory(source, out_dir, **kw):
        seen.update(source=source, **kw)
        return {"source": {"title": "Big Talk"}, "clips": []}

    fake = types.ModuleType("app.clipper.standalone")
    fake.prepare_source, fake.clip_to_directory, fake.ClipError = prepare_source, clip_to_directory, ClipError
    fake.capabilities = lambda: {"ai": True}
    monkeypatch.setitem(sys.modules, "app.clipper.standalone", fake)
    monkeypatch.setattr(clipper_pkg, "standalone", fake, raising=False)
    eng = ClipperEngine()
    prepared = eng.prepare(source="https://www.youtube.com/watch?v=abc", work_dir=tmp_path / "work")
    assert prepared["title"] == "Big Talk" and prepared["capabilities"] == {"ai": True} and "meter" in prepared
    eng.run(source="https://www.youtube.com/watch?v=abc", out_dir=tmp_path / "out", options={}, brand_name=None,
            watermark_text=None, recent_memes=(), on_stage=lambda s, p: None, prepared=prepared)
    assert seen["source"] == str(fetched)  # not the link: a fallback must not depend on a second download
    assert seen["prepared"] == {"title": "Big Talk", "keywords": ["k"]}
    fetched.unlink()
    eng.run(source="https://www.youtube.com/watch?v=abc", out_dir=tmp_path / "out", options={}, brand_name=None,
            watermark_text=None, recent_memes=(), on_stage=lambda s, p: None, prepared=prepared)
    assert seen["source"].startswith("https://")  # the fetched file is gone: the link, fetched again
    with pytest.raises(EngineError) as err:
        eng.prepare(source="bad", work_dir=tmp_path / "work")
    assert err.value.code == "fetch_failed"


def test_a_full_backend_still_runs_editor_rerenders(client, core, saas_db, sources, gha, monkeypatch):
    import threading

    from saas.models.jobs import Job
    from saas.render import dispatcher
    from saas.render.config import render_settings

    monkeypatch.setattr(render_settings, "gha_account_cap", 1)
    u = make_user(saas_db, "rr@example.com", plan="studio", credits=50)
    h = login(client, "rr@example.com")
    w = worker()
    for _ in range(2):
        create_job(client, h)
        w.run_one()
    waiting = create_job(client, h)
    rerender = Job(user_id=u.id, kind="rerender", clip_id="clp_gone", source_kind="clip", status="queued",
                   options={"spec": {}})
    saas_db.add(rerender)
    saas_db.commit()
    assert dispatcher.may_claim(w) is False
    w.stop = threading.Event()
    w.maintenance = lambda **k: None
    waits = []
    w.stop.wait = lambda s=None: (waits.append(s), w.stop.set())[-1] or True
    w.run_forever()
    saas_db.expire_all()
    assert saas_db.get(Job, waiting["id"]).status == "queued"  # the clip job waits for GitHub capacity
    assert saas_db.get(Job, rerender.id).status == "failed"  # the edit was taken (its clip is gone in this test)


def test_local_mode_survives_a_broken_render_module(client, core, saas_db, sources, gha, monkeypatch):
    from saas.render import dispatcher
    from saas.render.config import render_settings

    monkeypatch.setattr(render_settings, "render_backend", "local")

    def boom(*a, **k):
        raise RuntimeError("render tables missing")

    monkeypatch.setattr(dispatcher, "supersede_active", boom)
    make_user(saas_db, "brk@example.com", plan="pro", credits=20)
    h = login(client, "brk@example.com")
    job = create_job(client, h)
    worker().run_one()
    assert client.get(f"/api/jobs/{job['id']}", headers=h).json()["status"] == "done"

    class Broken:
        def query(self, *a, **k):
            raise RuntimeError("render tables missing")

        def rollback(self):
            pass

        def close(self):
            pass

    w = worker()
    w.sessions = Broken
    assert dispatcher.run_fallback(w) is False  # logged, never in the way of claiming


def test_a_hand_off_error_after_its_row_ends_it_before_a_local_render(client, core, saas_db, sources, gha, monkeypatch):
    from saas.jobs.engine import MockEngine
    from saas.models.render import ORPHANED, RenderDispatch
    from saas.render import dispatcher

    u = make_user(saas_db, "he@example.com", plan="pro", credits=20)
    h = login(client, "he@example.com")
    job = create_job(client, h)

    def boom(worker, job_id, user_id, prepared, **kw):
        db = worker.sessions()
        try:
            db.add(RenderDispatch(job_id=job_id, user_id=user_id, origin="saas", target=TARGETS[0],
                                  account=TARGETS[0].split("/")[0], state="dispatched"))
            db.commit()
        finally:
            db.close()
        raise RuntimeError("after the row")

    monkeypatch.setattr(dispatcher, "_dispatch", boom)
    worker(MockEngine()).run_one()
    saas_db.expire_all()
    rows = saas_db.query(RenderDispatch).filter(RenderDispatch.job_id == job["id"]).all()
    assert rows and all(r.state in ORPHANED for r in rows), [r.state for r in rows]
    assert client.get(f"/api/jobs/{job['id']}", headers=h).json()["status"] == "done"  # it rendered here
