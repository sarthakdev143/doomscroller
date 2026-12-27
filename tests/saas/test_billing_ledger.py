"""Credit ledger: idempotency, one finalisation per job, buckets, never negative under concurrency.

Concurrency tests use a temp-file SQLite engine: the shared in-memory engine is a single connection,
so threads on it would prove nothing.
"""
from __future__ import annotations

import threading
import uuid

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import sessionmaker

from core_fixtures import core, make_user  # noqa: F401


def test_grant_reserve_settle_release_and_idempotency(core, saas_db):
    from saas.billing import ledger

    u = make_user(saas_db)
    assert ledger.grant(saas_db, u.id, 100, kind="purchase", idempotency_key="p1") is not None
    assert ledger.grant(saas_db, u.id, 100, kind="purchase", idempotency_key="p1") is None  # replay
    ledger.reserve(saas_db, u.id, "job_a", 40)
    ledger.reserve(saas_db, u.id, "job_a", 40)  # idempotent per job
    assert ledger.balance(saas_db, u.id) == 60
    assert ledger.settle(saas_db, "job_a", 25) is not None
    assert ledger.balance(saas_db, u.id) == 75  # 15 unused credits returned
    assert ledger.settle(saas_db, "job_a", 0) is None  # double settle: no-op
    assert ledger.release(saas_db, "job_a") is None  # release after settle: no-op
    ledger.reserve(saas_db, u.id, "job_b", 30)
    assert ledger.release(saas_db, "job_b") is not None
    assert ledger.settle(saas_db, "job_b", 30) is None  # settle after release: no-op
    assert ledger.balance(saas_db, u.id) == 75
    saas_db.commit()
    audit = ledger.audit(saas_db, u.id)
    assert audit["ledger_sum"] == audit["balance"] == 75


def test_settle_never_charges_more_than_reserved(core, saas_db):
    from saas.billing import ledger

    u = make_user(saas_db, credits=10)
    ledger.reserve(saas_db, u.id, "job_c", 10)
    ledger.settle(saas_db, "job_c", 999)
    assert ledger.balance(saas_db, u.id) == 0
    # Same-microsecond rows sort by random id, so find the settle entry instead of assuming it is first.
    e = next(x for x in ledger.entries(saas_db, u.id) if x.kind == "settle")
    assert e.meta["charged"] == 10


def test_reserve_refuses_to_go_negative(core, saas_db):
    from saas.billing import ledger

    u = make_user(saas_db, credits=5)
    with pytest.raises(ledger.InsufficientCredits):
        ledger.reserve(saas_db, u.id, "job_d", 6)
    assert ledger.balance(saas_db, u.id) == 5


def test_debit_clamps_and_records_shortfall(core, saas_db):
    from saas.billing import ledger

    u = make_user(saas_db, credits=10)
    e = ledger.debit(saas_db, u.id, 25, kind="refund", idempotency_key="r1")
    assert e.amount == -10 and e.meta["shortfall"] == 15
    assert ledger.balance(saas_db, u.id) == 0


def test_subscription_bucket_spent_first_and_rollover_cap(core, saas_db):
    from saas.billing import ledger
    from saas.models.billing import CreditAccount

    u = make_user(saas_db)
    ledger.grant(saas_db, u.id, 50, kind="purchase", idempotency_key="pack")
    ledger.grant(saas_db, u.id, 100, kind="subscription_grant", idempotency_key="sub1", bucket="sub")
    ledger.reserve(saas_db, u.id, "job_e", 30)
    acct = saas_db.get(CreditAccount, u.id)
    saas_db.refresh(acct)
    assert (acct.balance, acct.sub_balance) == (120, 70)
    ledger.release(saas_db, "job_e")  # returned to the bucket it came from
    saas_db.refresh(acct)
    assert (acct.balance, acct.sub_balance) == (150, 100)
    ledger.expire_subscription_excess(saas_db, u.id, 40, idempotency_key="exp1")
    saas_db.refresh(acct)
    assert (acct.balance, acct.sub_balance) == (90, 40)  # pack credits never expire


def test_entries_rejects_unknown_or_foreign_cursor_and_stays_tie_safe(core, saas_db):
    from saas.auth.errors import ApiError
    from saas.billing import ledger
    from saas.common import utcnow

    u = make_user(saas_db, credits=10)
    other = make_user(saas_db, credits=10)
    ledger.grant(saas_db, u.id, 5, kind="purchase", idempotency_key="cur:u")
    ledger.grant(saas_db, other.id, 5, kind="purchase", idempotency_key="cur:o")
    saas_db.commit()
    with pytest.raises(ApiError) as exc:
        ledger.entries(saas_db, u.id, before="nope")
    assert exc.value.status == 400 and exc.value.code == "bad_cursor"
    foreign = ledger.entries(saas_db, other.id)[0].id
    with pytest.raises(ApiError) as exc:
        ledger.entries(saas_db, u.id, before=foreign)
    assert exc.value.status == 400 and exc.value.code == "bad_cursor"
    rows = ledger.entries(saas_db, u.id)
    assert len(rows) == 2
    ts = utcnow()
    for e in rows:
        e.created_at = ts
    saas_db.commit()
    first = ledger.entries(saas_db, u.id, limit=1)[0]
    second = ledger.entries(saas_db, u.id, limit=1, before=first.id)
    assert len(second) == 1 and second[0].id != first.id
    assert {first.id, second[0].id} == {r.id for r in rows}


def test_balance_check_constraint_backstops_the_code(core, saas_db):
    from sqlalchemy import update

    from saas.models.billing import CreditAccount

    u = make_user(saas_db, credits=1)
    with pytest.raises(IntegrityError):
        saas_db.execute(update(CreditAccount).where(CreditAccount.user_id == u.id).values(balance=-5))
        saas_db.flush()
    saas_db.rollback()


# ---- concurrency on a real file database ---------------------------------------------------------

@pytest.fixture()
def file_db(tmp_path):
    from saas import models  # noqa: F401
    from saas.db import Base, _make_engine

    eng = _make_engine(f"sqlite:///{(tmp_path / 'ledger.db').as_posix()}")
    Base.metadata.create_all(eng)
    factory = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
    yield factory
    eng.dispose()


def _user_in(factory, credits: int) -> str:
    from saas.billing import ledger
    from saas.models.core import User

    db = factory()
    u = User(email=f"{uuid.uuid4().hex}@x.com", referral_code=uuid.uuid4().hex[:8], flags={}, signup_risk={})
    db.add(u)
    db.flush()
    ledger.ensure_account(db, u.id)
    if credits:
        ledger.grant(db, u.id, credits, kind="admin_adjust", idempotency_key=f"seed:{u.id}")
    db.commit()
    db.close()
    return u.id


def _run_threads(n, fn):
    barrier = threading.Barrier(n)
    results = [None] * n

    def worker(i):
        barrier.wait()
        results[i] = fn(i)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return results


def test_concurrent_reservations_never_overdraw(file_db):
    from saas.billing import ledger

    uid = _user_in(file_db, 50)

    def attempt(i):
        db = file_db()
        try:
            ledger.reserve(db, uid, f"job_{i}", 10)
            db.commit()
            return "ok"
        except ledger.InsufficientCredits:
            db.rollback()
            return "short"
        except OperationalError:
            db.rollback()
            return "busy"
        finally:
            db.close()

    results = _run_threads(12, attempt)
    db = file_db()
    try:
        bal = ledger.balance(db, uid)
        audit = ledger.audit(db, uid)
    finally:
        db.close()
    assert results.count("ok") == 5
    assert bal == 0 and audit["ledger_sum"] == 0


def test_concurrent_double_settle_charges_once(file_db):
    from saas.billing import ledger

    uid = _user_in(file_db, 30)
    db = file_db()
    ledger.reserve(db, uid, "job_x", 30)
    db.commit()
    db.close()

    def attempt(i):
        db = file_db()
        try:
            out = ledger.settle(db, "job_x", 10) if i % 2 == 0 else ledger.release(db, "job_x")
            db.commit()
            return "applied" if out is not None else "noop"
        except IntegrityError:
            db.rollback()
            return "lost_race"
        finally:
            db.close()

    results = _run_threads(6, attempt)
    db = file_db()
    try:
        bal = ledger.balance(db, uid)
        audit = ledger.audit(db, uid)
    finally:
        db.close()
    assert results.count("applied") == 1
    assert bal in (20, 30)  # settled (charged 10) or released (charged 0), never both
    assert audit["ledger_sum"] == bal


def test_concurrent_duplicate_webhooks_grant_once(file_db, core, monkeypatch, saas_db):
    from saas.billing import ledger, service, webhooks
    from saas.models.billing import Payment

    uid = _user_in(file_db, 0)
    db = file_db()
    p = Payment(user_id=uid, provider="stripe", kind="pack", item_slug="pack-60", currency="USD", amount_minor=900,
                credits=60, status="pending", provider_order_id="cs_race")
    db.add(p)
    db.commit()
    pid = p.id
    db.close()
    monkeypatch.setattr(webhooks, "SessionLocal", file_db)

    def handler(dbs, payload):
        pay = dbs.get(Payment, pid)
        return service.fulfil_one_time(dbs, pay, amount_minor=900, currency="usd", provider_payment_id="pi_1"), pid

    results = _run_threads(6, lambda i: webhooks.process_event("stripe", "evt_same", "checkout.session.completed",
                                                                handler, {}).status_code)
    db = file_db()
    try:
        assert ledger.balance(db, uid) == 60
    finally:
        db.close()
    assert all(code == 200 for code in results), results


# ---- per-Short holds (no cap on Shorts per job) ---------------------------------------------------------------------

def test_hold_tops_up_only_the_difference_and_settle_counts_every_hold(core, saas_db):
    from saas.billing import ledger

    u = make_user(saas_db, credits=30)
    ledger.grant(saas_db, u.id, 20, kind="subscription_grant", idempotency_key="sub:h", bucket="sub")
    ledger.reserve(saas_db, u.id, "job_h", 5)
    assert ledger.hold(saas_db, "job_h", 9) and ledger.hold(saas_db, "job_h", 9)  # the second needs nothing
    assert ledger.hold(saas_db, "job_h", 12)
    assert ledger.held(saas_db, "job_h") == {"minutes": 12, "shorts": 0, "source": "credits"}
    assert ledger.balance(saas_db, u.id) == 38
    assert ledger.hold(saas_db, "job_h", 60) is False and ledger.balance(saas_db, u.id) == 38  # short: nothing taken
    ledger.settle(saas_db, "job_h", 7)
    saas_db.commit()
    assert ledger.balance(saas_db, u.id) == 43  # 12 held, 7 charged
    assert ledger.hold(saas_db, "job_h", 20) is False  # finalised: no hold leaks past the settlement
    audit = ledger.audit(saas_db, u.id)
    assert audit["ledger_sum"] == audit["balance"] == 43
    from saas.models.billing import CreditAccount

    acct = saas_db.get(CreditAccount, u.id)
    assert 0 <= acct.sub_balance <= acct.balance  # the buckets survive several holds


def test_free_holds_take_a_short_each_and_never_mix_with_paid_credits(core, saas_db):
    from saas.billing import ledger

    u = make_user(saas_db, credits=100)
    ledger.grant_free(saas_db, u.id, 10, 2, idempotency_key="free:h")
    # The free meters cover the whole job (cover), so they fund it, even though paid credits could too.
    entry = ledger.reserve(saas_db, u.id, "job_f", 3, shorts=1, cover=(6, 2))
    assert entry.meta["source"] == "free" and ledger.free_balance(saas_db, u.id) == (7, 1)
    assert ledger.hold(saas_db, "job_f", 6, shorts=2)
    assert ledger.hold(saas_db, "job_f", 6, shorts=3) is False  # no free Short left; paid credits are never used
    assert ledger.balance(saas_db, u.id) == 100 and ledger.free_balance(saas_db, u.id) == (4, 0)
    ledger.settle(saas_db, "job_f", 6, shorts=2)
    saas_db.commit()
    assert ledger.free_balance(saas_db, u.id) == (4, 0)
    # Not covered whole: paid credits fund it.
    assert ledger.reserve(saas_db, u.id, "job_g", 3, shorts=1, cover=(30, 10)).meta["source"] == "credits"


def test_concurrent_holds_of_two_jobs_never_overdraw(file_db):
    """Two jobs on one balance, each topping up Short after Short in its own thread."""
    from saas.billing import ledger

    uid = _user_in(file_db, 40)
    db = file_db()
    ledger.reserve(db, uid, "job_p", 5)
    ledger.reserve(db, uid, "job_q", 5)
    db.commit()
    db.close()

    def attempt(i):
        job = "job_p" if i % 2 == 0 else "job_q"
        made = 0
        for target in range(6, 40, 3):
            db = file_db()
            try:
                ok = ledger.hold(db, job, target)
                db.commit()
            except (IntegrityError, OperationalError):
                db.rollback()
                ok = None
            finally:
                db.close()
            if ok is False:
                break
            made += 1
        return made

    _run_threads(4, attempt)
    db = file_db()
    try:
        bal = ledger.balance(db, uid)
        total = ledger.held(db, "job_p")["minutes"] + ledger.held(db, "job_q")["minutes"]
        audit = ledger.audit(db, uid)
        ledger.release(db, "job_p")
        ledger.release(db, "job_q")
        db.commit()
        after = ledger.balance(db, uid)
    finally:
        db.close()
    assert bal >= 0 and bal + total == 40 and audit["ledger_sum"] == bal
    assert after == 40  # every hold came back


def test_a_hold_racing_the_release_never_strands_credits(file_db):
    """A lost worker topping up while recovery releases the job: whichever wins, nothing stays held."""
    from saas.billing import ledger

    uid = _user_in(file_db, 50)
    db = file_db()
    ledger.reserve(db, uid, "job_r", 5)
    db.commit()
    db.close()

    def attempt(i):
        db = file_db()
        try:
            if i % 2 == 0:
                out = ledger.hold(db, "job_r", 5 + 3 * (i + 1))
            else:
                out = ledger.release(db, "job_r") is not None
            db.commit()
            return out
        except (IntegrityError, OperationalError):
            db.rollback()
            return "lost_race"
        finally:
            db.close()

    _run_threads(6, attempt)
    db = file_db()
    try:
        assert ledger.is_finalised(db, "job_r")
        assert ledger.balance(db, uid) == 50
        audit = ledger.audit(db, uid)
        assert audit["ledger_sum"] == 50
    finally:
        db.close()


def test_expire_excess_locks_the_bucket_before_reading_under_concurrent_spend(file_db, monkeypatch):
    """#106: a spend committing between excess' bucket read and debit must not make expiry eat the rollover cap.
    With the lock held before the read, a 50-credit reservation either wins outright (expire then trims 40) or
    fails short after expiry trims 90; both leave the customer's 10-credit cap intact."""
    from saas.billing import ledger
    from saas.models.billing import CreditAccount

    uid = _user_in(file_db, 0)
    db = file_db()
    ledger.grant(db, uid, 100, kind="subscription_grant", idempotency_key="sub:seed", bucket="sub")
    db.commit()
    db.close()

    spend_go, spend_done = threading.Event(), threading.Event()
    original_debit = ledger.debit

    def debit_after_spend(db, user_id, amount, **kw):
        if threading.current_thread().name == "expire":
            spend_go.set()
            spend_done.wait(timeout=2.0)
        return original_debit(db, user_id, amount, **kw)

    monkeypatch.setattr(ledger, "debit", debit_after_spend)
    results: dict[str, str] = {}

    def expire():
        db = file_db()
        try:
            ledger.expire_subscription_excess(db, uid, 10, idempotency_key="exp:race")
            db.commit()
            results["expire"] = "ok"
        except Exception as exc:  # pragma: no cover - failure path
            db.rollback()
            results["expire"] = repr(exc)
        finally:
            db.close()

    def spend():
        spend_go.wait(timeout=5)
        db = file_db()
        try:
            ledger.reserve(db, uid, "job_race", 50)
            db.commit()
            results["spend"] = "ok"
        except ledger.InsufficientCredits:
            db.rollback()
            results["spend"] = "short"
        except Exception as exc:  # pragma: no cover - failure path
            db.rollback()
            results["spend"] = repr(exc)
        finally:
            db.close()
            spend_done.set()

    threads = [threading.Thread(target=expire, name="expire"), threading.Thread(target=spend, name="spend")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads)
    assert results.get("expire") == "ok", results
    db = file_db()
    try:
        acct = db.get(CreditAccount, uid)
        bal, sub = acct.balance, acct.sub_balance
        audit = ledger.audit(db, uid)
    finally:
        db.close()
    assert (bal, sub) == (10, 10), results
    assert audit["ledger_sum"] == 10
