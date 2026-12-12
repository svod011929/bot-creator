"""Finance center tests with real SQLite, independent of Telegram and network access."""
from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest

from creator.db import DB
from creator.finance_center import (
    CASH_CATEGORIES,
    MAX_AMOUNT,
    StaleRevision,
    activity_report,
    cash_history,
    cash_report,
    mgram_child_count,
    month_bounds,
    parse_amount,
    save_cash_entry,
    shift_month,
    usd_minor,
)

MONTH = "2026-11"
NOW = int(datetime(2026, 12, 12, tzinfo=timezone.utc).timestamp())
START, END = month_bounds(MONTH, ts=NOW)


@pytest.fixture
def db():
    database = DB(":memory:")
    try:
        yield database
    finally:
        database.close()


def save(db, category, amount, revision=0, admin=99, month=MONTH):
    return save_cash_entry(db, month, category, amount, admin_id=admin, expected_revision=revision, ts=NOW)


@pytest.mark.parametrize("raw,expected", [("0", 0), ("0,01", 1), ("123.45", 12345), ("  2,5 ", 250),
                                         ("-", None), ("999999999.99", MAX_AMOUNT)])
def test_parse_amount(raw, expected):
    assert parse_amount(raw) == expected


@pytest.mark.parametrize("raw", ["", "-1", "+5", "1.001", "1e4", "nan", "inf", "1 000", "1,2.3", "1234567890", "١٢"])
def test_parse_amount_rejects_malformed(raw):
    with pytest.raises(ValueError):
        parse_amount(raw)


@pytest.mark.parametrize("month", ["2026-13", "2026-1", "2027-01", "1999-12", "0000-01", "2026-00", "2026-11:extra"])
def test_invalid_month(month):
    with pytest.raises(ValueError):
        month_bounds(month, ts=NOW)


def test_utc_calendar_and_leap_month():
    assert shift_month("2026-01", -1) == "2025-12"
    assert shift_month("2026-12", 1) == "2027-01"
    a, b = month_bounds("2024-02", ts=NOW)
    assert b - a == 29 * 86400
    assert START == int(datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp())
    assert END - START == 30 * 86400


def test_empty_is_not_zero_and_read_only(db):
    before = db.conn.total_changes
    report = cash_report(db, MONTH, ts=NOW)
    assert len(report.missing) == len(CASH_CATEGORIES)
    assert report.net is None and report.known_in == report.known_out == 0
    assert cash_history(db, MONTH, ts=NOW) == ([], 0, 1)
    assert db.conn.total_changes == before
    save(db, "tgrass", 0)
    report = cash_report(db, MONTH, ts=NOW)
    assert "tgrass" not in report.missing and report.entries["tgrass"].amount == 0
    assert report.net is None


def test_complete_cash_report_and_not_balance(db):
    db.upsert_user(10, None, "Owner")
    db.change_balance(10, 12345, "topup")
    baseline = tuple(db.user(10))
    baseline_tx = db.scalar("SELECT COUNT(*) FROM transactions")
    for key in CASH_CATEGORIES:
        save(db, key, {"tgrass": 30000, "mgram": 1000, "client": 10000, "payouts": 35000,
                       "operations": 10000}.get(key, 0))
    report = cash_report(db, MONTH, ts=NOW)
    assert not report.missing
    assert report.known_in == 41000 and report.known_out == 45000 and report.net == -4000
    assert tuple(db.user(10)) == baseline and db.scalar("SELECT COUNT(*) FROM transactions") == baseline_tx
    assert db.scalar("SELECT COUNT(*) FROM payments") == 0
    assert db.scalar("SELECT COUNT(*) FROM withdrawal_requests") == 0
    assert db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='finance_cash'") == len(CASH_CATEGORIES)
    assert cash_report(db, "2026-10", ts=NOW).net is None


def test_revision_stale_retry_and_unknown(db):
    first = save(db, "boostly", 12345)
    assert save(db, "boostly", 12345, first) == first
    with pytest.raises(StaleRevision):
        save(db, "boostly", 12345)
    second = save(db, "boostly", 900, first, admin=100)
    third = save(db, "boostly", None, second)
    assert first < second < third
    assert cash_report(db, MONTH, ts=NOW).entries["boostly"].revision == third
    assert "boostly" in cash_report(db, MONTH, ts=NOW).missing
    rows, page, pages = cash_history(db, MONTH, ts=NOW)
    assert (page, pages) == (0, 1)
    assert [(r["amount_kop"], r["old_amount"], r["admin_id"]) for r in rows] == [
        (None, 900, 99), (900, 12345, 100), (12345, None, 99),
    ]
    assert save(db, "client", None) == 0
    assert db.scalar("SELECT COUNT(*) FROM finance_cash_revisions") == 3


@pytest.mark.parametrize("category,amount,admin,revision", [("fake", 0, 1, 0), ("tgrass", -1, 1, 0),
                                                           ("tgrass", True, 1, 0), ("tgrass", 1.0, 1, 0),
                                                           ("tgrass", MAX_AMOUNT + 1, 1, 0),
                                                           ("tgrass", 1, 0, 0), ("tgrass", 1, 1, -1),
                                                           ("tgrass", 1, 1, True)])
def test_validation_at_storage_boundary(db, category, amount, admin, revision):
    with pytest.raises(ValueError):
        save(db, category, amount, revision, admin)
    assert db.scalar("SELECT COUNT(*) FROM finance_cash_revisions") == 0


def test_revision_and_admin_log_atomic(db):
    db.conn.execute("CREATE TRIGGER fail_log BEFORE INSERT ON admin_actions "
                    "BEGIN SELECT RAISE(ABORT,'test failure'); END")
    with pytest.raises(sqlite3.IntegrityError):
        save(db, "mgram", 500)
    assert db.scalar("SELECT COUNT(*) FROM finance_cash_revisions") == 0
    assert db.scalar("SELECT COUNT(*) FROM admin_actions") == 0


def test_history_pagination(db):
    rev = 0
    for n in range(19):
        rev = save(db, "client", n, rev)
    rows, page, pages = cash_history(db, MONTH, 1000, ts=NOW)
    assert (page, pages) == (2, 3) and [r["amount_kop"] for r in rows] == [2, 1, 0]
    rows, page, pages = cash_history(db, MONTH, -3, ts=NOW)
    assert (page, pages) == (0, 3) and [r["amount_kop"] for r in rows] == list(range(18, 10, -1))


def test_migration_existing_db_and_competing_writers(tmp_path):
    path = tmp_path / "creator.db"
    db = DB(path)
    db.upsert_user(10, None, "Owner")
    db.change_balance(10, 500, "topup")
    db.conn.execute("DROP TABLE finance_cash_revisions")  # emulate previous release
    db.close()
    db = DB(path)
    other = DB(path)
    try:
        assert db.user(10)["balance"] == 500

        def attempt(conn, amount):
            try:
                return save(conn, "client", amount)
            except StaleRevision:
                return None

        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(attempt, db, 100)
            b = pool.submit(attempt, other, 200)
            results = [a.result(), b.result()]
        assert sum(r is not None for r in results) == 1
        assert db.scalar("SELECT COUNT(*) FROM finance_cash_revisions") == 1
        assert db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='finance_cash'") == 1
    finally:
        db.close()
        other.close()
    reopened = DB(path)
    try:
        assert cash_report(reopened, MONTH, ts=NOW).entries["client"].amount in (100, 200)
        assert reopened.user(10)["balance"] == 500
    finally:
        reopened.close()


def seed_bot(db, owner=10, deleted=0):
    db.upsert_user(owner, None, "Owner")
    with db.tx() as c:
        cur = c.execute("INSERT INTO bots(owner_id,template,token,created_at,deleted) VALUES(?,?,?,?,?)",
                        (owner, "microtasks", "FAKE", START, deleted))
        return cur.lastrowid


def penalty(db, provider, bot, op, amount, ts, owner=10):
    db.conn.execute("INSERT INTO unsubscribe_penalties(provider,bot_id,op_id,tg_user_id,offer_key,amount,owner_id,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?)", (provider, bot, op, 1, "fake", amount, owner, ts))


def test_activity_dates_penalties_history_and_bot_scope(db):
    a = seed_bot(db)
    b = seed_bot(db, 20, deleted=1)
    for bot, uid, amount, ts in [(a, 11, 100, START), (a, 12, 300, END - 1), (a, 13, 800, END),
                                 (a, 14, 900, START - 1), (b, 15, 700, START)]:
        db.tgrass_credit(bot, uid, 100, amount, ts)
    db.pf_credit(a, 1, "https://t.me/fake", 40, START)
    penalty(db, "tgrass", a, 1, 500, START)
    penalty(db, "tgrass", a, 2, 20, END)
    penalty(db, "piarflow", a, 1, 10, START)
    db.mgram_save(a, 10, "fake", "active", None)
    db.mgram_save(b, 11, "fake", "active", None)
    before = db.conn.total_changes
    report = activity_report(db, MONTH, ts=NOW)
    tg, pf, bl = report.networks
    assert (tg.count, tg.credited, tg.penalty_count, tg.penalties, tg.net) == (3, 1100, 1, 500, 600)
    assert (pf.count, pf.credited, pf.penalties, pf.net) == (1, 40, 10, 30)
    assert bl.count == 0 and report.mgram_registrations == 1
    one = activity_report(db, MONTH, bot_id=a, ts=NOW)
    assert (one.networks[0].count, one.networks[0].net) == (2, -100)
    assert db.conn.total_changes == before


def test_boostly_native_unit_separation(db):
    bot = seed_bot(db)
    rows = [(1, "held", 105, START), (2, "released", 9000, START), (3, "cancelled", 999, END - 1),
            (4, "review", 250, START), (5, "held", None, None), (6, "held", 50, END)]
    for uid, status, minor, ts in rows:
        db.conn.execute("INSERT INTO boostly_rewards(tg_user_id,task_id,bot_id,owner_id,reward_kop,status,"
                        "confirmed_at,eligible_at,paid_at,publisher_minor,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (uid, str(uid), bot, 10, 50, status, START, START, ts, minor, START))
    report = activity_report(db, MONTH, ts=NOW)
    assert (report.boostly_paid_minor, report.boostly_review_minor) == (9105, 1249)
    assert (report.boostly_paid_count, report.boostly_review_count) == (2, 2)
    assert usd_minor(report.boostly_paid_minor) == "0.9105 USD"
    assert usd_minor(10001) == "1.0001 USD"
    assert cash_report(db, MONTH, ts=NOW).known_in == 0


def test_mgram_child_count_does_not_create_or_migrate(tmp_path):
    path = tmp_path / "child with spaces #.db"
    assert mgram_child_count(path, MONTH, ts=NOW) is None and not path.exists()
    path.write_text("broken")
    assert mgram_child_count(path, MONTH, ts=NOW) is None
    path.unlink()
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE unrelated(x INTEGER)")
    assert mgram_child_count(path, MONTH, ts=NOW) is None
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE micro_mgram_done(user_id INTEGER,task_id INTEGER,reward INTEGER,created_at INTEGER)")
        c.executemany("INSERT INTO micro_mgram_done VALUES(?,?,?,?)", [(1, 1, 100, START), (1, 2, 0, END - 1),
                                                                       (1, 3, 999, END), (1, 4, 100, START - 1)])
    before = path.read_bytes()
    assert mgram_child_count(path, MONTH, ts=NOW) == 2
    assert mgram_child_count(path, "2026-09", ts=NOW) == 0
    assert path.read_bytes() == before
