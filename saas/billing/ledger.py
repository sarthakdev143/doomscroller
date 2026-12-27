"""The credit ledger. 1 credit = 1 minute of source video.

Invariants
* Append-only: `credit_ledger` rows are inserted, never changed. `credit_accounts.balance` is the
  running total, and a CHECK keeps it >= 0.
* Never negative under concurrency: every debit is one guarded statement,
  `UPDATE credit_accounts SET balance = balance - :n WHERE user_id = :u AND balance >= :n`, and the
  rowcount decides. That UPDATE row-locks on Postgres and takes SQLite's write lock, so the follow-up
  reads in the same transaction see a stable row.
* Idempotent: every entry has a unique `idempotency_key`. Applying a key twice returns None the second
  time; if two transactions race on the same key, the loser's INSERT raises IntegrityError and its
  whole transaction (balance change included) rolls back. Callers treat that as "already applied".
* One finalisation per reservation: settle and release share the key `job:<id>:final`, so a double
  settle, a settle after a release, or a recovery release after a settle are all no-ops.
* A job's hold grows, never shrinks, until it is finalised. `reserve` holds what the job needs to start
  (its first Short); `hold` tops it up before each further Short, by one guarded debit of the difference.
  Every hold row is kind "reserve" with the job's id, and finalising sums them all. `hold` and the
  finalisation both take the account row lock before they read the job's holds, so they serialise: a
  top-up after the final row is refused, and a settle never misses a top-up committed before it.
* Functions flush, never commit. The caller commits, so a webhook's event row, its order transition
  and its grant are one transaction.

Buckets: `sub_balance` is the part of the balance that came from subscription grants and is subject to
the rollover cap; it is spent first. Everything else (packs, promo, referral) never expires.

Free tier: the one-time free grant is two meters on the account, `free_minutes` (source minutes) and
`free_shorts` (finished clips). A job is funded entirely by the free meters or entirely by paid credits,
never both (see `reserve` for the order). Its holds come from the meters that fund it; settling a free job
charges the minutes used and the clips actually produced and returns the rest, so the free tier ends when
either meter runs out. Ledger rows carry the meter changes in `free_minutes` / `free_shorts`.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from ..auth.errors import ApiError
from ..common import utcnow
from ..models.billing import CreditAccount, CreditEntry

GRANT_KINDS = {"grant", "purchase", "subscription_grant", "promo", "referral", "admin_adjust"}
DEBIT_KINDS = {"refund", "expire", "admin_adjust"}


class InsufficientCredits(Exception):
    def __init__(self, needed: int, available: int):
        super().__init__(f"needs {needed} credits, has {available}")
        self.needed = needed
        self.available = available


def ensure_account(db: Session, user_id: str) -> None:
    dialect = db.get_bind().dialect.name
    values = {"user_id": user_id, "balance": 0, "sub_balance": 0, "free_minutes": 0, "free_shorts": 0,
              "updated_at": utcnow()}
    if dialect == "postgresql":
        stmt = postgresql.insert(CreditAccount).values(**values).on_conflict_do_nothing(index_elements=["user_id"])
    elif dialect == "sqlite":
        stmt = sqlite.insert(CreditAccount).values(**values).on_conflict_do_nothing(index_elements=["user_id"])
    else:  # pragma: no cover - other backends
        if db.get(CreditAccount, user_id) is None:
            db.add(CreditAccount(**values))
            db.flush()
        return
    db.execute(stmt)


def balance(db: Session, user_id: str) -> int:
    row = db.execute(select(CreditAccount.balance).where(CreditAccount.user_id == user_id)).first()
    return int(row[0]) if row else 0


def free_balance(db: Session, user_id: str) -> tuple[int, int]:
    """(free minutes, free shorts) left from the one-time free grant."""
    row = db.execute(select(CreditAccount.free_minutes, CreditAccount.free_shorts)
                     .where(CreditAccount.user_id == user_id)).first()
    return (int(row[0]), int(row[1])) if row else (0, 0)


def _amounts(db: Session, user_id: str) -> tuple[int, int]:
    row = db.execute(select(CreditAccount.balance, CreditAccount.sub_balance)
                     .where(CreditAccount.user_id == user_id)).first()
    return (int(row[0]), int(row[1])) if row else (0, 0)


def _applied(db: Session, key: str) -> Optional[CreditEntry]:
    return db.execute(select(CreditEntry).where(CreditEntry.idempotency_key == key)).scalar_one_or_none()


def _insert(db: Session, user_id: str, *, kind: str, amount: int, key: str, job_id: Optional[str] = None,
            payment_id: Optional[str] = None, actor_id: Optional[str] = None, note: str = "",
            meta: Optional[dict] = None, free_minutes: int = 0, free_shorts: int = 0) -> CreditEntry:
    bal, _sub = _amounts(db, user_id)
    entry = CreditEntry(user_id=user_id, kind=kind, amount=amount, balance_after=bal, idempotency_key=key,
                        free_minutes=free_minutes, free_shorts=free_shorts,
                        job_id=job_id, payment_id=payment_id, actor_id=actor_id, note=note[:300], meta=meta or {},
                        created_at=utcnow())
    db.add(entry)
    db.flush()  # a duplicate key raises IntegrityError here; the caller's transaction rolls back
    return entry


def grant(db: Session, user_id: str, amount: int, *, kind: str, idempotency_key: str, note: str = "",
          actor_id: Optional[str] = None, payment_id: Optional[str] = None, bucket: str = "other",
          meta: Optional[dict] = None) -> Optional[CreditEntry]:
    """Add credits. Returns None if this key was already applied."""
    if amount <= 0:
        raise ValueError("grant amount must be positive")
    if kind not in GRANT_KINDS:
        raise ValueError(f"not a grant kind: {kind}")
    if _applied(db, idempotency_key) is not None:
        return None
    ensure_account(db, user_id)
    sub_add = amount if bucket == "sub" else 0
    db.execute(update(CreditAccount).where(CreditAccount.user_id == user_id)
               .values(balance=CreditAccount.balance + amount, sub_balance=CreditAccount.sub_balance + sub_add,
                       updated_at=utcnow()))
    return _insert(db, user_id, kind=kind, amount=amount, key=idempotency_key, actor_id=actor_id,
                   payment_id=payment_id, note=note, meta={**(meta or {}), "bucket": bucket})


def grant_free(db: Session, user_id: str, minutes: int, shorts: int, *, idempotency_key: str,
               note: str = "Free tier") -> Optional[CreditEntry]:
    """Fill the free meters (the one-time free tier). None if this key was already applied."""
    if minutes < 0 or shorts < 0 or (minutes == 0 and shorts == 0):
        raise ValueError("free grant needs positive meters")
    if _applied(db, idempotency_key) is not None:
        return None
    ensure_account(db, user_id)
    db.execute(update(CreditAccount).where(CreditAccount.user_id == user_id)
               .values(free_minutes=CreditAccount.free_minutes + minutes,
                       free_shorts=CreditAccount.free_shorts + shorts, updated_at=utcnow()))
    return _insert(db, user_id, kind="grant", amount=0, key=idempotency_key, note=note, free_minutes=minutes,
                   free_shorts=shorts, meta={"bucket": "free"})


def _debit_rows(db: Session, user_id: str, amount: int, *, sub_first: bool) -> Optional[int]:
    """Guarded debit; returns how much came out of the subscription bucket, or None if short."""
    res = db.execute(update(CreditAccount)
                     .where(CreditAccount.user_id == user_id, CreditAccount.balance >= amount)
                     .values(balance=CreditAccount.balance - amount, updated_at=utcnow()))
    if res.rowcount != 1:
        return None
    # The row is now locked by this transaction; keep 0 <= sub_balance <= balance.
    bal, sub = _amounts(db, user_id)
    if sub_first:
        from_sub = min(sub, amount)
        new_sub = sub - from_sub
    else:
        new_sub = min(sub, bal)
        from_sub = sub - new_sub
    if new_sub > bal:
        new_sub = bal
    if new_sub != sub:
        db.execute(update(CreditAccount).where(CreditAccount.user_id == user_id).values(sub_balance=new_sub))
    return from_sub


def debit(db: Session, user_id: str, amount: int, *, kind: str, idempotency_key: str, note: str = "",
          actor_id: Optional[str] = None, payment_id: Optional[str] = None, clamp: bool = True,
          meta: Optional[dict] = None) -> Optional[CreditEntry]:
    """Take credits back (refund reversal, expiry, negative admin adjustment).

    With clamp=True the debit stops at the current balance and records the shortfall in meta; the
    balance never goes negative. Returns None if this key was already applied.
    """
    if amount <= 0:
        raise ValueError("debit amount must be positive")
    if kind not in DEBIT_KINDS:
        raise ValueError(f"not a debit kind: {kind}")
    if _applied(db, idempotency_key) is not None:
        return None
    ensure_account(db, user_id)
    # Lock the row first (no-op update) so the read below is stable.
    db.execute(update(CreditAccount).where(CreditAccount.user_id == user_id)
               .values(updated_at=utcnow()))
    bal, _ = _amounts(db, user_id)
    take = min(amount, bal) if clamp else amount
    if take > bal:
        raise InsufficientCredits(amount, bal)
    shortfall = amount - take
    from_sub = 0
    if take > 0:
        got = _debit_rows(db, user_id, take, sub_first=(kind == "expire"))
        if got is None:  # cannot happen while we hold the row lock
            raise InsufficientCredits(take, bal)
        from_sub = got
    return _insert(db, user_id, kind=kind, amount=-take, key=idempotency_key, actor_id=actor_id,
                   payment_id=payment_id, note=note,
                   meta={**(meta or {}), "requested": amount, "shortfall": shortfall, "sub": from_sub})


def reserve(db: Session, user_id: str, job_id: str, amount: int, *, shorts: int = 0,
            cover: Optional[tuple[int, int]] = None) -> CreditEntry:
    """Hold `amount` source minutes for a job: what it needs to start. Raises InsufficientCredits.

    With `shorts` (Shorts held now, normally the first) the free meters can fund the job. Funding, in order:
    1. the free meters, when they cover `cover` = (minutes, Shorts): the most the whole job can use
       (default: `amount` and `shorts`);
    2. paid credits, when the balance covers `amount`;
    3. the free meters, when they cover `amount` and `shorts`: the job then stops where they run out.
    Only `amount` minutes and `shorts` Shorts are held now; `hold` adds the rest one Short at a time.
    Idempotent per job; `entry.meta["source"]` says which paid for it ("free" | "credits")."""
    if amount <= 0:
        raise ValueError("reserve amount must be positive")
    key = f"job:{job_id}:reserve"
    existing = _applied(db, key)
    if existing is not None:
        return existing
    ensure_account(db, user_id)
    want_m, want_s = cover if cover is not None else (amount, shorts)

    def from_free(need_m: int, need_s: int) -> Optional[CreditEntry]:
        res = db.execute(update(CreditAccount)
                         .where(CreditAccount.user_id == user_id, CreditAccount.free_minutes >= need_m,
                                CreditAccount.free_shorts >= need_s)
                         .values(free_minutes=CreditAccount.free_minutes - amount,
                                 free_shorts=CreditAccount.free_shorts - shorts, updated_at=utcnow()))
        if res.rowcount != 1:
            return None
        return _insert(db, user_id, kind="reserve", amount=0, key=key, job_id=job_id, free_minutes=-amount,
                       free_shorts=-shorts, note="Reserved from the free tier",
                       meta={"source": "free", "minutes": amount, "shorts": shorts})

    if shorts > 0:
        entry = from_free(max(amount, int(want_m)), max(shorts, int(want_s)))
        if entry is not None:
            return entry
    from_sub = _debit_rows(db, user_id, amount, sub_first=True)
    if from_sub is not None:
        return _insert(db, user_id, kind="reserve", amount=-amount, key=key, job_id=job_id,
                       note="Reserved for a clip job", meta={"source": "credits", "sub": from_sub})
    if shorts > 0:
        entry = from_free(amount, shorts)
        if entry is not None:
            return entry
    raise InsufficientCredits(amount, balance(db, user_id))


def _lock(db: Session, user_id: str) -> None:
    """Take the account row lock (a no-op UPDATE) before reading a job's holds, so readers serialise."""
    db.execute(update(CreditAccount).where(CreditAccount.user_id == user_id).values(updated_at=utcnow()))


def _holds(db: Session, job_id: str) -> list[CreditEntry]:
    return list(db.execute(select(CreditEntry).where(CreditEntry.job_id == job_id, CreditEntry.kind == "reserve")
                           .order_by(CreditEntry.created_at)).scalars())


def held(db: Session, job_id: str) -> dict:
    """What a job holds now: {"minutes", "shorts", "source"} (minutes and Shorts from the free meters for a free job,
    paid credits otherwise; shorts is 0 for a paid job). All zero for a job with no reservation."""
    rows = _holds(db, job_id)
    if not rows:
        return {"minutes": 0, "shorts": 0, "source": None}
    source = next(((r.meta or {}).get("source") for r in rows if (r.meta or {}).get("source")), "credits")
    if source == "free":
        return {"minutes": -sum(int(r.free_minutes) for r in rows), "shorts": -sum(int(r.free_shorts) for r in rows),
                "source": "free"}
    return {"minutes": -sum(int(r.amount) for r in rows), "shorts": 0, "source": source}


def hold(db: Session, job_id: str, minutes: int, *, shorts: int = 0) -> bool:
    """Make a job hold at least `minutes` (and, for a job the free meters fund, at least `shorts` Shorts).

    Debits only the difference, in one guarded statement, from whatever funds the job; never mixes the two.
    True when the job now holds that much; False when the balance (or a free meter) can't cover the difference,
    or the job has no reservation or is already finalised (a lost worker's late top-up must not leave credits
    held forever). Each top-up is its own reserve row, keyed by the totals it brings the hold to."""
    first = _applied(db, f"job:{job_id}:reserve")
    if first is None:
        return False
    user_id = first.user_id
    _lock(db, user_id)
    if _applied(db, f"job:{job_id}:final") is not None:
        return False
    now = held(db, job_id)
    free = now["source"] == "free"
    need_m = max(0, int(minutes) - now["minutes"])
    need_s = max(0, int(shorts) - now["shorts"]) if free else 0
    if need_m == 0 and need_s == 0:
        return True
    key = f"job:{job_id}:hold:{now['minutes'] + need_m}:{now['shorts'] + need_s}"
    if free:
        res = db.execute(update(CreditAccount)
                         .where(CreditAccount.user_id == user_id, CreditAccount.free_minutes >= need_m,
                                CreditAccount.free_shorts >= need_s)
                         .values(free_minutes=CreditAccount.free_minutes - need_m,
                                 free_shorts=CreditAccount.free_shorts - need_s, updated_at=utcnow()))
        if res.rowcount != 1:
            return False
        _insert(db, user_id, kind="reserve", amount=0, key=key, job_id=job_id, free_minutes=-need_m,
                free_shorts=-need_s, note="Held from the free tier for another Short",
                meta={"source": "free", "minutes": need_m, "shorts": need_s, "top_up": True})
        return True
    from_sub = _debit_rows(db, user_id, need_m, sub_first=True)
    if from_sub is None:
        return False
    _insert(db, user_id, kind="reserve", amount=-need_m, key=key, job_id=job_id,
            note="Held for another Short", meta={"source": "credits", "sub": from_sub, "top_up": True})
    return True


def _finalise_free(db: Session, rows: list[CreditEntry], job_id: str, key: str, charged: Optional[int],
                   shorts: Optional[int], *, note: str) -> CreditEntry:
    user_id = rows[0].user_id
    reserved_m = -sum(int(r.free_minutes) for r in rows)
    reserved_s = -sum(int(r.free_shorts) for r in rows)
    charge_m = 0 if charged is None else max(0, min(int(charged), reserved_m))
    charge_s = 0 if charged is None else max(0, min(reserved_s if shorts is None else int(shorts), reserved_s))
    back_m, back_s = reserved_m - charge_m, reserved_s - charge_s
    db.execute(update(CreditAccount).where(CreditAccount.user_id == user_id)
               .values(free_minutes=CreditAccount.free_minutes + back_m,
                       free_shorts=CreditAccount.free_shorts + back_s, updated_at=utcnow()))
    return _insert(db, user_id, kind="settle" if charged is not None else "release", amount=0, key=key,
                   job_id=job_id, note=note, free_minutes=back_m, free_shorts=back_s,
                   meta={"source": "free", "reserved": [reserved_m, reserved_s], "charged": [charge_m, charge_s]})


def _finalise(db: Session, job_id: str, charged: Optional[int], *, note: str,
              shorts: Optional[int] = None) -> Optional[CreditEntry]:
    key = f"job:{job_id}:final"
    first = _applied(db, f"job:{job_id}:reserve")
    if first is None:
        return None
    _lock(db, first.user_id)  # before reading the holds: a top-up committed before this is counted
    if _applied(db, key) is not None:
        return None
    rows = _holds(db, job_id)
    if (first.meta or {}).get("source") == "free":
        return _finalise_free(db, rows, job_id, key, charged, shorts, note=note)
    reserved = -sum(int(r.amount) for r in rows)
    from_sub = sum(int((r.meta or {}).get("sub", 0)) for r in rows)
    charge = 0 if charged is None else max(0, min(int(charged), reserved))
    refund = reserved - charge
    # Consumption takes subscription credits first, so the unused remainder is the non-sub part first.
    refund_other = min(refund, reserved - from_sub)
    refund_sub = refund - refund_other
    if refund > 0:
        db.execute(update(CreditAccount).where(CreditAccount.user_id == first.user_id)
                   .values(balance=CreditAccount.balance + refund,
                           sub_balance=CreditAccount.sub_balance + refund_sub, updated_at=utcnow()))
    return _insert(db, first.user_id, kind="settle" if charged is not None else "release", amount=refund, key=key,
                   job_id=job_id, note=note, meta={"reserved": reserved, "charged": charge})


def settle(db: Session, job_id: str, actual: int, *, shorts: Optional[int] = None) -> Optional[CreditEntry]:
    """Charge `actual` minutes (capped at the reservation) and, for a free-tier job, `shorts` clips;
    return the rest. No-op once finalised."""
    return _finalise(db, job_id, actual, note="Job finished", shorts=shorts)


def release(db: Session, job_id: str, note: str = "Job did not run to completion") -> Optional[CreditEntry]:
    """Return the whole reservation. No-op once finalised."""
    return _finalise(db, job_id, None, note=note)


def is_finalised(db: Session, job_id: str) -> bool:
    return _applied(db, f"job:{job_id}:final") is not None


def expire_subscription_excess(db: Session, user_id: str, cap: int, *, idempotency_key: str) -> Optional[CreditEntry]:
    """Trim subscription credits above the rollover cap before a new period's grant."""
    _lock(db, user_id)  # #106: read the bucket under the account lock so a concurrent spend is respected
    _bal, sub = _amounts(db, user_id)
    excess = sub - max(0, cap)
    if excess <= 0:
        return None
    return debit(db, user_id, excess, kind="expire", idempotency_key=idempotency_key, clamp=True,
                 note="Unused subscription credits above the rollover cap expired")


def entries(db: Session, user_id: str, *, limit: int = 50, before: Optional[str] = None) -> list[CreditEntry]:
    """Newest first, paged by (created_at, id): the id tiebreaker keeps same-timestamp rows reachable
    (universe-03 F3 — a strict created_at < anchor skipped every tied row past the page boundary)."""
    q = select(CreditEntry).where(CreditEntry.user_id == user_id)
    if before:
        anchor = db.execute(select(CreditEntry.created_at, CreditEntry.id)
                            .where(CreditEntry.id == before, CreditEntry.user_id == user_id)).first()
        if anchor is None:
            raise ApiError(400, "bad_cursor", "That page cursor is not valid. Reload your ledger.")
        q = q.where(or_(CreditEntry.created_at < anchor[0],
                        and_(CreditEntry.created_at == anchor[0], CreditEntry.id < anchor[1])))
    q = q.order_by(CreditEntry.created_at.desc(), CreditEntry.id.desc()).limit(max(1, min(limit, 200)))
    return list(db.execute(q).scalars())


def public_entry(e: CreditEntry) -> dict:
    return {"id": e.id, "kind": e.kind, "amount": e.amount, "balance_after": e.balance_after,
            "free_minutes": e.free_minutes, "free_shorts": e.free_shorts, "note": e.note,
            "job_id": e.job_id, "created_at": e.created_at.isoformat()}


def audit(db: Session, user_id: str) -> dict:
    """Ledger sum vs account balance (admin consistency check)."""
    total, fm, fs = db.execute(select(func.coalesce(func.sum(CreditEntry.amount), 0),
                                      func.coalesce(func.sum(CreditEntry.free_minutes), 0),
                                      func.coalesce(func.sum(CreditEntry.free_shorts), 0))
                               .where(CreditEntry.user_id == user_id)).one()
    minutes, shorts = free_balance(db, user_id)
    return {"ledger_sum": int(total), "balance": balance(db, user_id), "free_minutes_sum": int(fm),
            "free_minutes": minutes, "free_shorts_sum": int(fs), "free_shorts": shorts}

