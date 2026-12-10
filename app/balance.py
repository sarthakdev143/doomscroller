"""Load balancing for shared resources: API keys, accounts, runners. Calls spread evenly over a pool's members
instead of using one until it fails (owner rule: every shared resource is load-balanced).

    member = balance.pick("opencode", keys)        # None: every member is capped or backing off
    ... use it ...
    balance.record("opencode", member, units=1)    # a success: calls, or tokens, whatever the pool counts
    balance.penalize("opencode", member, 429)      # a refusal: this member backs off, the others carry on
    balance.order("deepgram", keys)                # every member, best first and resting ones last (failover)

``pick`` takes the member with the fewest units in the last hour, then the one used longest ago, then a per-job
rotating order (a GitHub job is a fresh machine with no history, so jobs start at different members). A member at its
soft hourly or daily cap (``BALANCE_CAPS``, else :data:`DEFAULT_CAPS`) is skipped until it cools down. ``penalize``
backs a member off exponentially (60 s, 2 min, 4 min ... at most an hour) and retires it for the day after
:data:`RETIRE_AFTER` failures in a row, or at once on a 401 (a wrong key does not fix itself); a wait the provider named
(``seconds``, a retry-after) replaces that. ``record`` clears it.

State is per process, and shared through ``BALANCE_STATE_FILE`` (JSON) where it is set: the SaaS points it at its
data dir so its workers balance together; a GitHub job keeps it in memory. Members are stored as a hash and never
logged or returned in text: callers log a member by its index.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import os
import threading
import time
from pathlib import Path
from typing import Optional, Sequence

from app.config import settings

log = logging.getLogger(__name__)

# Per member, in the pool's units. OpenCode publishes no limits for its free models: kept well under any plausible one.
DEFAULT_CAPS: dict[str, dict[str, float]] = {"opencode": {"hour": 40, "day": 400},
                                             # GPU minutes a day (scripts/story3d_render.py): Kaggle's ~30 h a week
                                             # free, about one Colab Short a day on top so the unit reserve lasts years.
                                             "render-gpu:kaggle-t4": {"day": 240},
                                             "render-gpu:colab-l4": {"day": 25},
                                             "render-gpu:colab-t4": {"day": 75},
                                             # the story Shorts' vision critic (cartoon/short.vision): ~30 shots a
                                             # judging, a few judgings an hour, well under free vision quotas
                                             "vision": {"hour": 90, "day": 900}}
BACKOFF_BASE_SEC = 60.0
BACKOFF_MAX_SEC = 3600.0
RETIRE_AFTER = 4
RETIRE_SEC = 24 * 3600.0
_HOUR, _DAY = 3600.0, 24 * 3600.0

_lock = threading.Lock()
_state: dict[str, dict[str, dict]] = {}  # pool -> member hash -> {"uses": [[t, units]], "last", "fails", "until"}


def _hash(member: str) -> str:
    return hashlib.sha256(member.encode("utf-8")).hexdigest()[:24]


def _path() -> str:
    return str(getattr(settings, "balance_state_file", "") or "").strip()


def _num(value: object) -> float:
    try:
        out = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return out if math.isfinite(out) else 0.0


def _clean(entry: object, now: float) -> dict:
    entry = entry if isinstance(entry, dict) else {}
    uses = []
    for item in entry.get("uses") or ():
        if isinstance(item, (list, tuple)) and len(item) == 2 and _num(item[0]) > now - _DAY:
            uses.append([_num(item[0]), _num(item[1])])
    return {"uses": uses, "last": _num(entry.get("last")), "fails": int(_num(entry.get("fails"))),
            "until": _num(entry.get("until"))}


def _load(now: float) -> None:
    """Take the shared file's state, which every change is written to. Caller holds _lock."""
    path = _path()
    if not path:
        return
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    for pool, members in (data.items() if isinstance(data, dict) else ()):
        if isinstance(members, dict):
            _state[str(pool)] = {str(h): _clean(e, now) for h, e in members.items()}


@contextlib.contextmanager
def _file_lock(path: str):
    """One writer at a time across processes (the state file is shared by every worker)."""
    fh = open(f"{path}.lock", "a+b")
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
    finally:
        fh.close()


def _merge(disk: object, mine: dict, now: float) -> dict:
    """Two states as one, taking the more cautious side of each entry: every use, the later time, the longer rest."""
    disk = disk if isinstance(disk, dict) else {}
    out = {}
    for pool in set(disk) | set(mine):
        d = disk.get(pool) if isinstance(disk.get(pool), dict) else {}
        m = mine.get(pool) or {}
        rows = {}
        for key in set(d) | set(m):
            a, b = _clean(d.get(key), now), _clean(m.get(key), now)
            uses = sorted([list(u) for u in {tuple(u) for u in a["uses"] + b["uses"]}])
            rows[key] = {"uses": uses, "last": max(a["last"], b["last"]), "fails": max(a["fails"], b["fails"]),
                         "until": max(a["until"], b["until"])}
        out[pool] = rows
    return out


def _save() -> None:
    """Caller holds _lock. Merges with the file under a lock, so a parallel worker's write is not lost."""
    path = _path()
    if not path:
        return
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with _file_lock(path):
            try:
                disk = json.loads(Path(path).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                disk = {}
            merged = _merge(disk, _state, time.time())
            _state.clear()
            _state.update(merged)
            Path(tmp).write_text(json.dumps(_state), encoding="utf-8")
            os.replace(tmp, path)
    except OSError as exc:  # a lost write costs some evenness, nothing more
        log.debug("balance: could not write the state file: %s", type(exc).__name__)
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _entry(pool: str, member: str, now: float) -> dict:
    members = _state.setdefault(pool, {})
    key = _hash(member)
    members[key] = _clean(members.get(key), now)
    return members[key]


def caps(pool: str) -> tuple[float, float]:
    """(hourly, daily) soft cap per member; 0 means none. BALANCE_CAPS is JSON: {"pool": {"hour": n, "day": n}}."""
    raw = str(getattr(settings, "balance_caps", "") or "").strip()
    try:
        configured = json.loads(raw) if raw else {}
    except ValueError:
        configured = {}
    pool_caps = configured.get(pool) if isinstance(configured, dict) else None
    if not isinstance(pool_caps, dict):
        pool_caps = DEFAULT_CAPS.get(pool, {})
    return max(0.0, _num(pool_caps.get("hour"))), max(0.0, _num(pool_caps.get("day")))


def _units(entry: dict, now: float, span: float) -> float:
    return sum(u for t, u in entry["uses"] if t > now - span)


def _blocked_for(entry: dict, pool_caps: tuple[float, float], now: float) -> float:
    """Seconds until this member may be used again; 0 when it may now."""
    waits = [entry["until"] - now] if entry["until"] > now else []
    for cap, span in zip(pool_caps, (_HOUR, _DAY)):
        recent = sorted((t, u) for t, u in entry["uses"] if t > now - span)
        total = sum(u for _, u in recent)
        if cap and total >= cap:
            for t, u in recent:  # wait until enough of the oldest units age out to fall under the cap
                total -= u
                if total < cap:
                    waits.append(t + span - now)
                    break
    return max(waits) if waits else 0.0


def _offset(count: int) -> int:
    """Where this job starts in the pool: from the GitHub run id, so fresh runners spread; 0 elsewhere."""
    run = os.environ.get("GITHUB_RUN_ID", "").strip()
    return int(hashlib.sha256(run.encode("utf-8")).hexdigest()[:8], 16) % count if run and count else 0


def _ranked(pool: str, members: Sequence[str]) -> list[tuple]:
    """(seconds blocked, units this hour, last use, rotation, member), best first."""
    now = time.time()
    start = _offset(len(members))
    with _lock:
        _load(now)
        pool_caps = caps(pool)
        ranked = []
        for index, member in enumerate(members):
            entry = _entry(pool, member, now)
            ranked.append((max(0.0, _blocked_for(entry, pool_caps, now)), _units(entry, now, _HOUR), entry["last"],
                           (index - start) % len(members), member))
    return sorted(ranked)


def pick(pool: str, members: Sequence[str]) -> Optional[str]:
    """The member to use now: least used this hour, then least recently, then this job's rotation. None when every
    member is capped or backing off."""
    ranked = _ranked(pool, members)
    return ranked[0][4] if ranked and ranked[0][0] <= 0 else None


def order(pool: str, members: Sequence[str]) -> list[str]:
    """Every member, in the order to try them: :func:`pick`'s order, then the capped or resting ones, soonest free
    first. For failover over keys, where a lone resting key is still better than no call."""
    return [row[4] for row in _ranked(pool, members)]


def wait(pool: str, members: Sequence[str]) -> float:
    """Seconds until some member may be used; 0 when one may now (or the pool is empty)."""
    now = time.time()
    with _lock:
        _load(now)
        pool_caps = caps(pool)
        waits = [_blocked_for(_entry(pool, m, now), pool_caps, now) for m in members]
    return min(waits) if waits else 0.0


def record(pool: str, member: str, units: float = 1.0) -> None:
    """A success on this member, costing ``units``; it also ends any backoff."""
    now = time.time()
    with _lock:
        _load(now)
        entry = _entry(pool, member, now)
        entry["uses"].append([now, max(0.0, _num(units))])
        entry.update(last=now, fails=0, until=0.0)
        _save()


def penalize(pool: str, member: str, status: int = 429, seconds: float = 0.0) -> float:
    """A refusal on this member (HTTP ``status``): back it off, or retire it for the day. ``seconds``, when the
    provider named its wait (a retry-after), is the rest instead. Returns the seconds."""
    now = time.time()
    with _lock:
        _load(now)
        entry = _entry(pool, member, now)
        entry["fails"] += 1
        if _num(seconds) > 0:
            seconds = _num(seconds)
        elif status == 401 or entry["fails"] >= RETIRE_AFTER:
            seconds = RETIRE_SEC
        else:
            seconds = min(BACKOFF_MAX_SEC, BACKOFF_BASE_SEC * 2 ** (entry["fails"] - 1))
        entry.update(last=now, until=now + seconds)
        _save()
    return seconds


def usage(pool: str, member: str) -> tuple[float, float]:
    """(units this hour, units today) on this member, for log lines that name it by index."""
    now = time.time()
    with _lock:
        _load(now)
        entry = _entry(pool, member, now)
        return _units(entry, now, _HOUR), _units(entry, now, _DAY)


def reset() -> None:
    """Forget everything in this process (tests)."""
    with _lock:
        _state.clear()
