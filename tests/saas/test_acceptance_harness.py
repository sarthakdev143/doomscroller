"""The release-acceptance scenarios (scripts/acceptance/scenarios.py) against TestClient and MockEngine.

The real run (.github/workflows/release-acceptance.yml) drives scripts/saas_serve.py with the real clipper and real AI
on a GitHub runner; an AI run is expensive, so the same scenario code runs here first with the mock engine. That keeps
the harness in step with the API (a renamed field fails here, not an hour into a runner) and checks the billing
arithmetic it asserts: the per-Short holds, the stop notes, the free meters never mixed with paid credits.
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "acceptance"))

SOURCE_S = 312.0  # the NASA talk the real run uses


@pytest.fixture()
def accept(monkeypatch, tmp_path, saas_db, client):
    from saas.auth import compat, mailer
    from saas.billing import catalog
    from saas.config import settings
    from saas.db import SessionLocal
    from saas.jobs import chunked, probe
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker
    from saas.models.jobs import Job

    monkeypatch.setattr(settings, "hibp_enabled", False)
    monkeypatch.setattr(settings, "launch_mode", "open")
    monkeypatch.setattr(settings, "auth_google_only", False)
    monkeypatch.setattr(settings, "data_dir", str(tmp_path / "data"))
    monkeypatch.setattr(settings, "turnstile_secret_key", "")
    monkeypatch.setattr(settings, "engine", "mock")
    monkeypatch.setattr(settings, "finished_minute_multiplier", 3)  # the published rule, as production runs it
    monkeypatch.setattr(mailer, "_SYNC_FOR_TESTS", True)
    compat._local.reset()
    from saas.security import limits

    limits.reset_state()
    monkeypatch.setattr(compat, "assess_signup", lambda *a, **k: {"score": 0, "reasons": [], "block": False,
                                                                   "grant_free_credits": True})
    catalog.ensure_seeded(saas_db)  # the real price list, not the test catalog
    saas_db.commit()
    monkeypatch.setattr(chunked, "MIN_PART", 1024)
    monkeypatch.setattr(probe, "ffprobe", lambda path: {"duration_s": SOURCE_S, "format_name": "mov,mp4",
                                                        "width": 1920, "height": 1080, "has_video": True,
                                                        "has_audio": True})

    class TalkEngine(MockEngine):
        """Five strong moments; a prompt about pizza matches none, any other prompt matches two."""

        def run(self, *, options, **kw):
            prompt = str(options.get("prompt") or "")
            self.prompt_matches = (0 if "pizza" in prompt.lower() else 2) if prompt else None
            self.source_duration_s = SOURCE_S
            return super().run(options=options, **kw)

    worker = Worker(engine=TalkEngine(moments=5), session_factory=SessionLocal)
    source = tmp_path / "talk.mp4"
    source.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + random.Random(3).randbytes(700_000))

    import e2e
    import scenarios as S

    def meter(job_id):
        db = SessionLocal()
        try:
            job = db.get(Job, job_id)
            return dict(job.meter or {}) if job else None
        finally:
            db.close()

    ctx = S.Ctx(make_client=lambda: _fresh(client), seed_user=e2e.seed_user, source=source, source_s=SOURCE_S,
                tick=lambda: worker.run_one(), engine="mock", part_size=150_000, timeout_s=30,
                data_dir=tmp_path / "data", job_meter=meter)
    return S, ctx


def _fresh(client):
    """A second browser on the same app: its own cookie jar."""
    from fastapi.testclient import TestClient

    return TestClient(client.app)


def _failed(sc) -> list:
    return [c for c in sc.checks if not c["ok"]]


def test_main_scenario_passes_on_the_mock_engine(accept):
    S, ctx = accept
    sc = S.main(ctx)
    assert sc.status == "PASS", _failed(sc)
    assert sc.data["job"]["credits_charged"] == 6  # 312 s source, 30 + 31 s of Shorts: max(6, 3 x 2)
    assert len(sc.data["clips"]) == 2 and all(len(c["formats"]) == 2 for c in sc.data["clips"])


def test_no_match_scenario_refunds_everything(accept):
    S, ctx = accept
    sc = S.no_match(ctx)
    assert sc.status == "PASS", _failed(sc)


def test_low_balance_scenario_stops_where_the_balance_does(accept):
    S, ctx = accept
    sc = S.low_balance(ctx)
    # 6 credits: Short 1 (30 s) and Short 2 (31 s) fit max(6, 3 x 2); a third at 60 s would need 3 x 3 = 9.
    assert sc.status == "PASS", _failed(sc)
    assert len(sc.data["clips"]) == 2
    assert sc.data["job"]["notes"][0] == "Your balance covered 2 Shorts, so the job stopped there."


def test_free_scenario_stops_at_the_free_meter_and_never_mixes_paid(accept):
    S, ctx = accept
    sc = S.free(ctx)
    assert sc.status == "PASS", _failed(sc)
    assert sc.data["after"]["balance"] == S.FREE_USER_PAID
    assert sc.data["after"]["free_shorts"] == 0


def test_expected_charge_is_the_published_rule():
    from harness import expected_charge, gate_allows, start_hold

    assert expected_charge(312, 0) == 6
    assert expected_charge(312, 61) == 6
    assert expected_charge(312, 121) == 9
    assert expected_charge(300, 600) == 30
    assert start_hold(312, 60) == 6
    assert start_hold(40, 60) == 3  # a 40 s video: its whole length as the first Short, 3 x 1 minute
    assert gate_allows(312, [30.0], 60, 6) and not gate_allows(312, [30.0, 31.0], 60, 6)
