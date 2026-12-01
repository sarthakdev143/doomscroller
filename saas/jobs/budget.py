"""Paying for each Short as it is made: the billing half of "no cap on Shorts per video".

A job reserves what it needs to start, one Short at its longest (service.job_quote's `credits`). Before the engine
renders each further Short it calls `ClipGate` (the engine's `allow_clip`), which tops the hold up with one guarded
debit (ledger.hold) so that it covers charge_for(source, finished so far + this Short at its longest). When the
balance, or a free meter for a free job, can't cover that, or the job is near its time limit, the engine stops there
and keeps the Shorts it has made.

`fit` runs when the job is saved, for every render, local or not: the hold must cover the real charge. It is topped
up as far as the balance goes (an ending sting can hold the last frame a moment past the limit, and a render on
another machine never asked before each Short); otherwise only the Shorts the hold pays for are kept, in order. So a
job never finishes owing more than was held, and settlement (one per job) charges exactly charge_for of what it kept.
"""
from __future__ import annotations

import logging
import time
from typing import Callable, Optional, Sequence

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..billing import ledger
from ..config import settings
from ..models.jobs import Job
from .service import charge_for, clip_ceiling, finished_credits, shorts_covered

log = logging.getLogger("saas.jobs.budget")

# A Short may end a moment past max_clip_seconds (its ending sting holds the last frame); that is on us, not a reason
# to drop a Short the customer saw being made.
TOLERANCE_S = 2.0

AllowClip = Callable[[int, float], bool]


class ClipGate:
    """`gate(index, finished_s)`: may the engine make the job's `index`-th Short (1 for the first; counting the Shorts
    made, not attempts that failed), with `finished_s` seconds of Shorts made so far? Holds what that Short could cost
    first. `stopped` says why it last said no: "balance" | "free" | "time" | "error" | None."""

    def __init__(self, sessions, job_id: str, *, source_s: float, max_clip_seconds: int, free: bool,
                 started: Optional[float] = None, limit_s: Optional[float] = None, margin_s: Optional[float] = None):
        self.sessions = sessions
        self.job_id = job_id
        self.source_s = float(source_s or 0)
        self.max_clip_seconds = int(max_clip_seconds)
        self.free = bool(free)
        self.started = time.monotonic() if started is None else started
        self.limit_s = float(settings.job_timeout_minutes * 60 if limit_s is None else limit_s)
        self.margin_s = float(settings.job_clip_margin_minutes * 60 if margin_s is None else margin_s)
        self.stopped: Optional[str] = None
        self.asked = 0  # the highest Short number the engine asked for
        self._last: Optional[float] = None
        self._slowest = 0.0  # the longest gap between two asks: about one Short's render

    def __call__(self, index: int, finished_s: float) -> bool:
        now = time.monotonic()
        if self._last is not None:
            self._slowest = max(self._slowest, now - self._last)
        self._last = now
        if self.stopped:
            return False
        self.asked = max(self.asked, int(index))
        # The first Short always gets its chance (the heartbeat's hard limit still applies); later ones only start
        # with room left for one more render, so a long job keeps its Shorts instead of timing out with none.
        if int(index) > 1 and (now - self.started) + max(self.margin_s, 1.5 * self._slowest) > self.limit_s:
            self.stopped = "time"
            return False
        # A Short runs at most max_clip_seconds, and never longer than the video (as job_quote assumes).
        longest = float(self.max_clip_seconds)
        if self.source_s > 0:
            longest = min(longest, self.source_s)
        minutes = charge_for(self.source_s, max(0.0, float(finished_s or 0)) + max(1.0, longest))[0]
        held = self._hold(minutes, int(index) if self.free else 0)
        if held is None:
            self.stopped = "error"
            return False
        if not held:
            self.stopped = "free" if self.free else "balance"
            return False
        return True

    def _hold(self, minutes: int, shorts: int) -> Optional[bool]:
        """True: held; False: the balance can't cover it; None: the database failed (the job keeps what it made)."""
        for _ in range(2):
            db: Session = self.sessions()
            try:
                ok = ledger.hold(db, self.job_id, minutes, shorts=shorts)
                if ok:
                    now = ledger.held(db, self.job_id)
                    db.execute(update(Job).where(Job.id == self.job_id)
                               .values(credits_reserved=now["minutes"], shorts_reserved=now["shorts"]))
                db.commit()
                return ok
            except IntegrityError:  # another top-up of this job took the same totals first: read the hold again
                db.rollback()
            except Exception:
                db.rollback()
                log.exception("job %s: could not hold credits for the next Short", self.job_id)
                return None
            finally:
                db.close()
        return None


def affordable(db: Session, job: Job, max_clip_seconds: int) -> int:
    """How many Shorts at their longest the job can pay for now: what it holds plus what is left in whatever funds
    it (free meters for a free job). For a render elsewhere, which can't ask before each Short: it is sent this many
    at most, so it does not make Shorts that `fit` would then drop. At least 1 (the reservation covers the first)."""
    now = ledger.held(db, job.id)
    if now["source"] == "free":
        free_m, free_s = ledger.free_balance(db, job.user_id)
        minutes, shorts = now["minutes"] + free_m, now["shorts"] + free_s
    else:
        minutes, shorts = now["minutes"] + ledger.balance(db, job.user_id), None
    source_s = float(job.source_duration_s or 0)
    k = shorts_covered(source_s, max_clip_seconds, minutes, limit=clip_ceiling(source_s))
    if shorts is not None:
        k = min(k, shorts)
    return max(1, k)


def fit(db: Session, job_id: str, durations: Sequence[float], source_s: float, *, free: bool) -> tuple[int, int, str]:
    """-> (Shorts kept, credits to charge, basis) for Shorts of these lengths, in order. Called inside the transaction
    that settles the job. Keeps the most Shorts, first to last, that the job can pay for: the hold is topped up to
    their real charge when the balance (or free meter) allows, or they already fit inside it give or take
    TOLERANCE_S each. A source that ran longer than its probe never costs a Short: only finished minutes are trimmed
    on, and the charge never goes above the hold."""
    lengths = [max(0.0, float(d or 0)) for d in durations]
    count = len(lengths)
    if count == 0:
        return 0, 0, "source"
    for kept in range(count, 0, -1):
        finished = sum(lengths[:kept])
        charge, basis = charge_for(source_s, finished)
        if ledger.hold(db, job_id, charge, shorts=kept if free else 0):
            return kept, charge, basis
        now = ledger.held(db, job_id)
        if (finished_credits(max(0.0, finished - TOLERANCE_S * kept)) <= now["minutes"]
                and (not free or kept <= now["shorts"])):
            return kept, min(charge, now["minutes"]), basis
        log.info("job %s: the hold does not cover %d of its Shorts", job_id, kept)
    charge, basis = charge_for(source_s, lengths[0])  # the first Short is what the job reserved to start
    return 1, min(charge, ledger.held(db, job_id)["minutes"]), basis


def _shorts(n: int) -> str:
    return f"{n} Short" if n == 1 else f"{n} Shorts"


def _moments(n: int) -> str:
    return f"{n} strong moment" if n == 1 else f"{n} strong moments"


def shortfall_note(*, asked, found: int, made: int, stopped: Optional[str]) -> Optional[str]:
    """The one plain sentence a job's page leads with when it made fewer Shorts than it could have, or, for "As many
    as possible", how many the video held. None when there is nothing to say."""
    if stopped == "balance":
        return f"Your balance covered {_shorts(made)}, so the job stopped there."
    if stopped == "free":
        return f"Your free tier covered {_shorts(made)}, so the job stopped there."
    if stopped == "time":
        return f"The job stopped at {_shorts(made)} to finish inside its time limit."
    if stopped == "error":
        return f"The job stopped at {_shorts(made)} after a problem on our side."
    if stopped == "ai":
        return f"Our AI ran out of capacity after {_shorts(made)}, so the job stopped there."
    if asked == "auto":
        return f"This video had {_moments(found)}."
    try:
        if found < int(asked):
            return f"This video had {_moments(found)}."
    except (TypeError, ValueError):
        pass
    return None
