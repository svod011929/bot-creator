"""Read-only snapshot of creator reserves, queues and payment inconsistencies."""
from __future__ import annotations

import pytest

from creator.db import DB
from creator.finance_obligations import PAYMENT_DELAY, WITHDRAWAL_DELAY, obligations
from creator.withdrawals import create_request, resolve

NOW = 1_800_000_000


@pytest.fixture
def db():
    obj = DB(":memory:")
    try:
        yield obj
    finally:
        obj.close()


def test_empty_and_read_only(db):
    before = db.conn.total_changes
    report = obligations(db, ts=NOW)
    assert all(value == 0 for value in vars(report).values())
    assert report.balance_reserve_indicator == 0
    assert db.conn.total_changes == before


def test_reserve_does_not_double_count_pending_or_net_negative_balances(db):
    for uid in (10, 20, 30):
        db.upsert_user(uid, None, "Owner")
    db.change_balance(10, 10000, "tgrass")
    db.change_balance(20, 2000, "topup")
    db.change_balance(30, -999, "admin", allow_negative=True)
    request = create_request(db, 10, 4000, "card", "fake", fee_percent=5, minimum=100)
    db.conn.execute("UPDATE withdrawal_requests SET created_at=? WHERE id=?", (NOW - WITHDRAWAL_DELAY, request["id"]))
    db.conn.execute("INSERT INTO bots(owner_id,template,token,hosting_balance,created_at) "
                    "VALUES(10,'clicker','FAKE',500,?)", (NOW,))
    db.conn.execute("INSERT INTO bots(owner_id,template,token,hosting_balance,deleted,created_at) "
                    "VALUES(10,'clicker','FAKE',900,1,?)", (NOW,))
    report = obligations(db, ts=NOW)
    assert (report.positive_users, report.user_balance_kop) == (2, 8000)
    assert (report.negative_users, report.user_negative_kop) == (1, 999)
    assert (report.pending_gross_kop, report.pending_net_kop, report.delayed_withdrawals) == (4000, 3800, 1)
    assert report.balance_reserve_indicator == 12000 and (report.hosting_bots, report.hosting_kop) == (1, 500)
    resolve(db, request["id"], approve=False, by=99)
    refunded = obligations(db, ts=NOW)
    assert refunded.user_balance_kop == 12000 and refunded.pending_gross_kop == 0
    assert refunded.balance_reserve_indicator == report.balance_reserve_indicator


def test_paid_withdrawal_releases_reserve(db):
    db.upsert_user(10, None, "Owner")
    db.change_balance(10, 1000, "tgrass")
    request = create_request(db, 10, 1000, "card", "fake", fee_percent=5, minimum=100)
    assert obligations(db, ts=NOW).balance_reserve_indicator == 1000
    resolve(db, request["id"], approve=True, by=99)
    assert obligations(db, ts=NOW).balance_reserve_indicator == 0


def invoice(db, ref, amount=1000):
    local = db.lave_new(10, "topup:fake", amount, "1")
    db.lave_set_created(local, ref, "https://example.invalid", NOW + 100)
    db.lave_receive(local)
    db.conn.execute("UPDATE payment_jobs SET received_at=? WHERE local_id=?", (NOW - PAYMENT_DELAY, local))
    return local


def test_payment_queue_and_inconsistent_jobs(db):
    one = invoice(db, "fake-1")
    two = invoice(db, "fake-2", 2000)
    three = invoice(db, "fake-3", 3000)
    db.conn.execute("UPDATE payment_jobs SET received_at=? WHERE local_id=?", (NOW - PAYMENT_DELAY + 1, two))
    db.conn.execute("UPDATE lave_invoices SET status='paid' WHERE id=?", (three,))
    db.conn.execute("INSERT INTO payment_jobs(local_id,received_at) VALUES(999,?)", (NOW,))
    stray = invoice(db, "fake-stray")
    db.conn.execute("DELETE FROM payment_jobs WHERE local_id=?", (stray,))
    # A payment already registered, but a job still 'received', will fail normal recovery.
    conflict = invoice(db, "fake-conflict", 500)
    db.register_payment("lave:fake-conflict", 10, 500, "topup:fake")
    report = obligations(db, ts=NOW)
    assert (report.received_jobs, report.received_known_kop, report.delayed_payments) == (5, 3000, 3)
    assert report.payment_inconsistencies == 4
    # An applied job must match both invoice and payment evidence.
    db.conn.execute("UPDATE payment_jobs SET status='applied' WHERE local_id=?", (one,))
    db.conn.execute("UPDATE lave_invoices SET status='paid' WHERE id=?", (one,))
    assert obligations(db, ts=NOW).payment_inconsistencies == 5
    db.register_payment("lave:fake-1", 10, 999, "topup:fake")
    assert obligations(db, ts=NOW).payment_inconsistencies == 5
    db.conn.execute("UPDATE payments SET amount=1000 WHERE charge_id='lave:fake-1'")
    assert obligations(db, ts=NOW).payment_inconsistencies == 4
    assert db.scalar("SELECT COUNT(*) FROM payment_jobs WHERE local_id=?", conflict) == 1


def test_boostly_exposures_separate_from_reserve(db):
    rows = [(1, "held", 100, None), (2, "held", 200, NOW), (3, "released", 300, NOW),
            (4, "review", 400, NOW), (5, "cancelled", 500, NOW)]
    for uid, state, reward, paid_at in rows:
        db.conn.execute("INSERT INTO boostly_rewards(tg_user_id,task_id,reward_kop,status,confirmed_at,eligible_at,paid_at,"
                        "updated_at) VALUES(?,?,?,?,?,?,?,?)", (uid, str(uid), reward, state, NOW, NOW, paid_at, NOW))
    report = obligations(db, ts=NOW)
    assert (report.boostly_waiting_kop, report.boostly_held_kop, report.boostly_review_count) == (100, 200, 1)
    assert report.balance_reserve_indicator == 0
