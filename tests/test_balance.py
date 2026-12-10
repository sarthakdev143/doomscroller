"""app/balance.py: calls spread evenly over a pool's members, soft caps hold, one member's backoff leaves the others
alone, fresh GitHub jobs start at different members, and no member appears in the state file in the clear."""
from __future__ import annotations

import json
from collections import Counter

import pytest

from app import balance
from app.config import settings

KEYS = ["k-alpha-secret", "k-bravo-secret", "k-charlie-secret", "k-delta-secret"]


@pytest.fixture
def clock(monkeypatch):
    now = [1_800_000_000.0]
    monkeypatch.setattr(balance.time, "time", lambda: now[0])
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.setattr(settings, "balance_caps", "")
    return now


def _calls(pool, members, n, clock, step=1.0):
    used = Counter()
    for _ in range(n):
        member = balance.pick(pool, members)
        assert member is not None
        balance.record(pool, member)
        used[member] += 1
        clock[0] += step
    return used


def test_calls_spread_evenly_over_every_member(clock):
    used = _calls("test-pool", KEYS, 100, clock)
    assert sorted(used.values()) == [25, 25, 25, 25]
    # Token-weighted: a member that carried a big call waits until the others catch up.
    balance.reset()
    balance.record("tokens", KEYS[0], units=900)
    assert [balance.pick("tokens", KEYS[:2]) for _ in range(1)] == [KEYS[1]]


def test_the_soft_caps_are_respected_and_cool_down(clock, monkeypatch):
    monkeypatch.setattr(settings, "balance_caps", json.dumps({"capped": {"hour": 3, "day": 5}}))
    assert balance.caps("capped") == (3, 5) and balance.caps("opencode") == (40, 400)
    used = Counter()
    for _ in range(6):
        member = balance.pick("capped", KEYS[:2])
        if member:
            balance.record("capped", member)
            used[member] += 1
        clock[0] += 1
    assert sorted(used.values()) == [3, 3]  # 3 an hour each, then no member
    assert balance.pick("capped", KEYS[:2]) is None
    assert 3590 < balance.wait("capped", KEYS[:2]) <= 3600
    clock[0] += 3600  # the hour passes: 2 more each fit under the daily 5
    assert sorted(_calls("capped", KEYS[:2], 4, clock).values()) == [2, 2]
    assert balance.pick("capped", KEYS[:2]) is None and balance.wait("capped", KEYS[:2]) > 3600


def test_backoff_isolates_one_member_and_retires_it_after_repeated_failures(clock):
    assert balance.penalize("p", KEYS[0], 429) == 60
    used = _calls("p", KEYS, 30, clock, step=1.0)
    assert KEYS[0] not in used and sorted(used.values()) == [10, 10, 10]  # the others carry on, evenly
    clock[0] += 60
    assert balance.pick("p", KEYS) == KEYS[0]  # backoff over: least used now
    assert [balance.penalize("p", KEYS[0], 429) for _ in range(3)] == [120, 240, balance.RETIRE_SEC]
    balance.record("p", KEYS[0])  # a success ends a backoff, even a retirement
    assert balance.pick("p", KEYS) == KEYS[0]
    assert balance.penalize("p", KEYS[1], 401) == balance.RETIRE_SEC  # a wrong key is out for the day at once


def test_a_named_wait_replaces_the_backoff_and_order_puts_resting_members_last(clock):
    assert balance.penalize("o", KEYS[0], 429, seconds=578.4) == pytest.approx(578.4)
    balance.penalize("o", KEYS[1], 429, seconds=30)
    balance.record("o", KEYS[2])
    assert balance.order("o", KEYS) == [KEYS[3], KEYS[2], KEYS[1], KEYS[0]]  # free (least used first), then soonest free
    assert balance.order("o", []) == [] and balance.pick("o", KEYS[:2]) is None
    assert balance.wait("o", KEYS[:2]) == pytest.approx(30)


def test_fresh_jobs_start_at_rotating_members(clock, monkeypatch):
    firsts = Counter()
    for run in range(200):
        balance.reset()  # each GitHub job is a fresh machine
        monkeypatch.setenv("GITHUB_RUN_ID", str(47_000_000_000 + run))
        firsts[balance.pick("opencode", KEYS)] += 1
    assert set(firsts) == set(KEYS) and min(firsts.values()) > 25


def test_state_is_shared_through_the_file_without_any_member_in_the_clear(clock, monkeypatch, tmp_path):
    state = tmp_path / "balance.json"
    monkeypatch.setattr(settings, "balance_state_file", str(state))
    balance.record("opencode", KEYS[0])
    balance.reset()  # another process: only the file
    assert balance.usage("opencode", KEYS[0]) == (1, 1)
    assert balance.pick("opencode", KEYS[:2]) == KEYS[1]
    text = state.read_text(encoding="utf-8")
    assert not any(k in text for k in KEYS)
    state.write_text("{not json", encoding="utf-8")  # a broken file is no state, never a crash
    assert balance.pick("opencode", KEYS[:2]) in KEYS[:2]


def test_a_save_merges_a_parallel_workers_state_instead_of_losing_it(tmp_path, monkeypatch):
    import json
    import time

    from app import balance
    from app.config import settings

    monkeypatch.setattr(settings, "balance_state_file", str(tmp_path / "balance.json"))
    balance._state.clear()
    now = time.time()
    balance._state["vision"] = {"k1": {"uses": [[now - 10, 2.0]], "last": now - 10, "fails": 1, "until": 0.0}}
    balance._save()
    disk = json.loads((tmp_path / "balance.json").read_text(encoding="utf-8"))
    disk["vision"]["k2"] = {"uses": [], "last": now - 5, "fails": 0, "until": now + 60}  # another worker's write
    (tmp_path / "balance.json").write_text(json.dumps(disk), encoding="utf-8")
    balance._state["vision"]["k1"]["fails"] = 2
    balance._save()
    saved = json.loads((tmp_path / "balance.json").read_text(encoding="utf-8"))["vision"]
    assert saved["k2"]["until"] == now + 60 and saved["k1"]["fails"] == 2
    assert saved["k1"]["uses"] == [[now - 10, 2.0]]
    balance._state.clear()
