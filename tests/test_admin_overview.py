"""Read-only admin reporting tests against the real SQLite schema (no Telegram dependency)."""
from __future__ import annotations

import pytest

from creator.admin_overview import (
    attention_page,
    finance_summary,
    mgram_registrations,
    parse_attention_request,
    period_start,
    provider_summaries,
)
from creator.db import DB

NOW = 1_800_000_000
DAY = 86400


@pytest.fixture
def db():
    database = DB(":memory:")
    try:
        yield database
    finally:
        database.close()


def seed_bot(db, status="error", hosting=0, deleted=0):
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO bots(owner_id,template,token,username,status,hosting_balance,deleted,created_at) "
            "VALUES(1,'clicker','FAKE_TOKEN','fake_bot',?,?,?,?)", (status, hosting, deleted, NOW),
        )
        return cur.lastrowid


@pytest.mark.parametrize("data,expected", [
    ("a:attention", (0, "all")), ("a:attention:3", (3, "all")),
    ("a:attention:4:hosting", (4, "hosting")), ("a:attention:0:stopped", (0, "stopped")),
    ("a:attention:0:error", (0, "error")), ("a:attention:0:all", (0, "all")),
    ("a:attention:", None), ("a:attention:x", None), ("a:attention:-1", None),
    ("a:attention:3:bad", None), ("a:attention:1:all:extra", None),
    ("a:attention:99999999999", None), ("a:attention:٣", None),
])
def test_parse_attention_request(data, expected):
    assert parse_attention_request(data) == expected


def test_attention_whole_catalog_and_page_projection(db):
    ids = [seed_bot(db) for _ in range(515)]
    seed_bot(db, status="running", hosting=1000)
    seed_bot(db, deleted=1)
    before = db.conn.total_changes
    first = attention_page(db, True)
    assert (first.total, first.errors, first.stopped, first.hosting, first.pages) == (515, 515, 0, 515, 52)
    assert [r["id"] for r in first.rows] == ids[-10:][::-1]
    assert set(first.rows[0].keys()) == {"id", "username", "status", "hosting_balance"}
    last = attention_page(db, True, 999)
    assert last.page == 51 and [r["id"] for r in last.rows] == ids[:5][::-1]
    assert db.conn.total_changes == before


@pytest.mark.parametrize("paid,counts", [(True, (3, 1, 1, 2)), (False, (2, 1, 1, 0))])
def test_attention_overlapping_reasons_and_filters(db, paid, counts):
    err = seed_bot(db, "error", 0)
    stop = seed_bot(db, "stopped", 100)
    empty = seed_bot(db, "running", 0)
    seed_bot(db, "running", 100)
    seed_bot(db, "error", 0, deleted=1)
    whole = attention_page(db, paid)
    assert (whole.total, whole.errors, whole.stopped, whole.hosting) == counts
    assert [r["id"] for r in attention_page(db, paid, flt="error").rows] == [err]
    assert [r["id"] for r in attention_page(db, paid, flt="stopped").rows] == [stop]
    result = attention_page(db, paid, flt="hosting")
    assert [r["id"] for r in result.rows] == ([empty, err] if paid else [])
    assert result.filtered_total == (2 if paid else 0)
    assert result.total == counts[0]


def test_empty_and_invalid_filter(db):
    data = attention_page(db, True, -7)
    assert (data.total, data.page, data.pages, data.rows) == (0, 0, 1, [])
    with pytest.raises(ValueError):
        attention_page(db, True, flt="' OR 1=1 --")


@pytest.mark.parametrize("days,expected", [(7, NOW - 7 * DAY), (30, NOW - 30 * DAY), (0, 0)])
def test_period(days, expected):
    assert period_start(days, NOW) == expected


def test_invalid_period():
    with pytest.raises(ValueError):
        period_start(8, NOW)


def test_finance_empty(db):
    data = finance_summary(db, 7, NOW)
    assert data.payment_total == data.payment_count == data.pending_withdrawal_net == 0
    assert data.user_positive_balances == data.hosting_positive_balances == 0
    assert data.pending_withdrawals == data.pending_payment_jobs == 0
    assert data.payment_kinds == {}


def test_finance_period_payment_once_and_balance_snapshots(db):
    for uid in (1, 2, 3):
        db.upsert_user(uid, None, "fake")
    seed_bot(db, hosting=700)
    seed_bot(db, hosting=500, deleted=1)
    seed_bot(db, hosting=-100)
    with db.tx() as c:
        c.execute("UPDATE users SET balance=1000 WHERE id=1")
        c.execute("UPDATE users SET balance=-900 WHERE id=2")
        c.executemany("INSERT INTO payments VALUES(?,1,?,?,?)", [
            ("lave:1", 1200, "topup:1200", NOW),
            ("lave:2", 200, "host:1:200", NOW - 7 * DAY),
            ("lave:3", 300, "create:1", NOW - 8 * DAY),
            ("lave:4", 400, "vip:1", NOW - 31 * DAY),
            ("lave:5", 100, "FAKE_SECRET", NOW),
        ])
        c.execute("INSERT INTO lave_invoices(invoice_id,user_id,payload,amount,usd,status,created_at) "
                  "VALUES('1',1,'topup:1200',1200,'1','paid',?)", (NOW,))
        c.execute("INSERT INTO payment_jobs(local_id,status,received_at) VALUES(1,'received',?)", (NOW,))
        c.executemany("INSERT INTO withdrawal_requests(user_id,amount,fee,net,method,details,status,created_at) "
                      "VALUES(?,100,5,95,'card','FAKE_DETAILS',?,?)", [(1, 'pending', NOW), (2, 'paid', NOW)])
    before = db.conn.total_changes
    recent = finance_summary(db, 7, NOW)
    assert (recent.payment_count, recent.payment_total) == (3, 1500)
    assert recent.payment_kinds == {"topup": 1200, "host": 200, "other": 100}
    month = finance_summary(db, 30, NOW)
    assert (month.payment_count, month.payment_total) == (4, 1800)
    all_time = finance_summary(db, 0, NOW)
    assert (all_time.payment_count, all_time.payment_total) == (5, 2200)
    for data in (recent, month, all_time):
        assert data.user_positive_balances == 1000 and data.hosting_positive_balances == 700
        assert (data.pending_withdrawals, data.pending_withdrawal_net, data.pending_payment_jobs) == (1, 95, 1)
        assert "FAKE_SECRET" not in repr(data) and "FAKE_DETAILS" not in repr(data)
    assert db.conn.total_changes == before


def test_provider_statuses_current_and_historical_credits(db):
    first, second, deleted = seed_bot(db), seed_bot(db), seed_bot(db, deleted=1)
    with db.tx() as c:
        c.executemany("INSERT INTO tgrass_bots(bot_id,applicant_id,status,api_key,applied_at) VALUES(?,1,?,'FAKE_KEY',?)",
                      [(first, "approved", NOW), (second, "pending", NOW), (deleted, "approved", NOW)])
        c.execute("INSERT INTO pf_bots(bot_id,applicant_id,status,applied_at) VALUES(?,1,'rejected',?)", (first, NOW))
        c.execute("INSERT INTO boostly_bots(bot_id,status) VALUES(?,'disabled')", (first,))
        c.executemany("INSERT INTO tgrass_ops(bot_id,tg_user_id,offer_id,owner_id,reward_kop,created_at) VALUES(?,2,3,1,?,?)",
                      [(first, 50, NOW), (second, 70, NOW - 8 * DAY), (deleted, 30, NOW)])
        c.execute("INSERT INTO pf_ops(bot_id,tg_user_id,link,owner_id,reward_kop,created_at) "
                  "VALUES(?,2,'fake',1,20,?)", (first, NOW))
        c.execute("INSERT INTO boostly_ops(bot_id,tg_user_id,task_id,owner_id,reward_kop,created_at) "
                  "VALUES(?,2,'fake',1,80,?)", (first, NOW))
        c.executemany("INSERT INTO mgram_bots(bot_id,registered_at) VALUES(?,?)", [(first, NOW), (deleted, NOW)])
    before = db.conn.total_changes
    tg, pf, bl = provider_summaries(db, 7, NOW)
    assert (tg.name, tg.approved, tg.pending, tg.count, tg.gross_credits) == ("TGrass", 1, 1, 2, 80)
    assert (pf.name, pf.rejected, pf.count, pf.gross_credits) == ("PiarFlow", 1, 1, 20)
    assert (bl.name, bl.disabled, bl.count, bl.gross_credits) == ("Boostly", 1, 1, 80)
    assert provider_summaries(db, 30, NOW)[0].gross_credits == 150
    assert mgram_registrations(db) == 1
    assert "FAKE_KEY" not in repr(tg)
    assert db.conn.total_changes == before
