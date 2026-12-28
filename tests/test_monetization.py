"""Owner-scoped monetization snapshots on real SQLite, no aiogram or network."""
from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from creator import monetization as m
from creator.admin_navigation import sections
from creator.boostly_rewards import GUARANTEE_SECONDS, observe, settle_due
from creator.db import DB
from creator.finance_center import ensure_schema

OWNER, OTHER = 10, 20
NOW = 1_800_000_000
DAY = 86400


@pytest.fixture
def db(tmp_path):
    with closing(DB(tmp_path / "creator.db")) as instance:
        for uid in (OWNER, OTHER):
            instance.upsert_user(uid, None, "Fixture")
        yield instance


def bot(db, uid=OWNER, username="fixture_bot", template="clicker"):
    draft = db.create_draft(uid, template, "fake-token-for-tests", username, "Fixture")
    return db.materialize_draft(draft, 100)


def penalty(db, bot_id, uid, amount, ts, provider="tgrass", op_id=1):
    db.conn.execute("INSERT INTO unsubscribe_penalties(provider,bot_id,op_id,tg_user_id,offer_key,amount,owner_id,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?)", (provider, bot_id, op_id, 999, "not displayed", amount, uid, ts))


def reward(db, bot_id, uid, task, amount, status, paid_at=None):
    db.conn.execute("INSERT INTO boostly_rewards(tg_user_id,task_id,bot_id,owner_id,reward_kop,status,confirmed_at,"
                    "eligible_at,paid_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (333, task, bot_id, uid, amount, status, NOW - 40 * DAY, NOW, paid_at, NOW))


def test_empty_report_and_no_writes(db):
    bid = bot(db)
    before = db.conn.total_changes
    for bot_id in (None, bid):
        r = m.report(db, OWNER, "30", bot_id=bot_id, ts=NOW)
        assert r.credited == r.net == r.penalties == 0
        assert r.holds == m.Holds(0, 0, 0, 0, 0, 0)
        assert [n.name for n in r.networks] == ["TGrass", "PiarFlow", "Boostly"]
        assert all(n.count == n.penalty_count == 0 for n in r.networks)
    assert db.conn.total_changes == before


@pytest.mark.parametrize("period,expected", [("7", 101), ("30", 303), ("all", 707)])
def test_windows_inclusive_start_and_now_exclude_future(db, period, expected):
    bid = bot(db)
    for i, (ts, amount) in enumerate(((NOW, 100), (NOW - 7 * DAY, 1), (NOW - 7 * DAY - 1, 200),
                                      (NOW - 30 * DAY, 2), (NOW - 30 * DAY - 1, 400), (1, 4), (NOW + 1, 800))):
        assert db.tgrass_credit(bid, 1000 + i, 100 + i, amount, ts=ts)
    r = m.report(db, OWNER, period, ts=NOW)
    assert r.credited == expected and r.net == expected


def test_three_networks_penalties_exact_kopecks(db):
    bid = bot(db)
    db.tgrass_credit(bid, 1, 1, 101, ts=NOW)
    db.pf_credit(bid, 2, "fake", 203, ts=NOW)
    db.conn.execute("INSERT INTO boostly_ops(bot_id,tg_user_id,task_id,owner_id,reward_kop,created_at) VALUES(?,?,?,?,?,?)",
                    (bid, 3, "legacy", OWNER, 307, NOW))
    penalty(db, bid, OWNER, 101, NOW)
    penalty(db, bid, OWNER, 10, NOW, "piarflow")
    r = m.report(db, OWNER, "7", bot_id=bid, ts=NOW)
    assert (r.credited, r.penalties, r.net) == (611, 111, 500)
    assert [n.net for n in r.networks] == [0, 193, 307]
    assert "5 ₽" in "\n".join(m.report_lines(r))


def test_penalty_window_can_produce_negative_net(db):
    bid = bot(db)
    db.tgrass_credit(bid, 1, 1, 501, ts=NOW - 31 * DAY)
    penalty(db, bid, OWNER, 501, NOW)
    assert m.report(db, OWNER, "7", ts=NOW).net == -501
    assert m.report(db, OWNER, "all", ts=NOW).net == 0


def test_zero_reward_is_counted_not_invented(db):
    bid = bot(db)
    db.pf_credit(bid, 1, "fake", 0, ts=NOW)
    r = m.report(db, OWNER, "7", ts=NOW)
    assert r.networks[1].count == 1 and r.networks[1].credited == 0


def test_transfer_isolates_all_historical_money(db):
    bid = bot(db)
    db.tgrass_credit(bid, 1, 1, 100, ts=NOW)
    db.pf_credit(bid, 2, "a", 200, ts=NOW)
    penalty(db, bid, OWNER, 10, NOW)
    reward(db, bid, OWNER, "hold-old", 300, "held")
    db.transfer_bot(bid, OTHER)
    db.tgrass_credit(bid, 3, 3, 400, ts=NOW)
    db.pf_credit(bid, 4, "b", 500, ts=NOW)
    reward(db, bid, OTHER, "hold-new", 600, "held", NOW)
    old = m.report(db, OWNER, "all", ts=NOW)
    new = m.report(db, OTHER, "all", bot_id=bid, ts=NOW)
    assert (old.credited, old.penalties, old.holds.awaiting_kop, old.holds.held_kop) == (300, 10, 300, 0)
    assert (new.credited, new.penalties, new.holds.awaiting_kop, new.holds.held_kop) == (900, 0, 0, 600)
    assert m.owned_bot(db, OWNER, bid) is None
    assert m.bot_page(db, OWNER)[3] == 0
    assert m.bot_page(db, OTHER)[0][0].id == bid
    with pytest.raises(LookupError):
        m.report(db, OWNER, "all", bot_id=bid, ts=NOW)


@pytest.mark.parametrize("network", ["tgrass", "pf", "boostly"])
def test_legacy_stats_support_recipient_filter(db, network):
    bid = bot(db)
    if network == "tgrass":
        db.tgrass_credit(bid, 1, 1, 123, ts=NOW)
    elif network == "pf":
        db.pf_credit(bid, 1, "fake", 123, ts=NOW)
    else:
        db.conn.execute("INSERT INTO boostly_ops(bot_id,tg_user_id,task_id,owner_id,reward_kop,created_at) "
                        "VALUES(?,?,?,?,?,?)", (bid, 1, "fake", OWNER, 123, NOW))
    db.transfer_bot(bid, OTHER)
    stats = getattr(db, f"{network}_stats")
    assert stats(bid, 0, OWNER) == (1, 123)
    assert stats(bid, 0, OTHER) == (0, 0)
    assert stats(bid) == (1, 123)  # Existing admin aggregates retain historical scope.


def test_deleted_history_not_lost(db):
    bid = bot(db)
    db.pf_credit(bid, 1, "a", 100, ts=NOW)
    db.delete_bot(bid)
    assert m.report(db, OWNER, "all", ts=NOW).credited == 100
    assert m.bot_page(db, OWNER)[3] == 0
    with pytest.raises(LookupError):
        m.report(db, OWNER, "all", bot_id=bid, ts=NOW)


def test_other_bots_not_counted_in_per_bot_report(db):
    first, second = bot(db), bot(db, username="second")
    foreign = bot(db, OTHER, "foreign")
    for bid, amount in ((first, 101), (second, 202), (foreign, 303)):
        db.tgrass_credit(bid, 1, 1, amount, ts=NOW)
    assert m.report(db, OWNER, "all", bot_id=first, ts=NOW).net == 101
    assert m.report(db, OWNER, "all", ts=NOW).net == 303
    assert m.report(db, OTHER, "all", ts=NOW).net == 303


def test_holds_independent_of_report_window_and_no_double_count(db):
    bid = bot(db)
    reward(db, bid, OWNER, "pending", 123, "held")
    reward(db, bid, OWNER, "paid", 234, "held", NOW - 35 * DAY)
    reward(db, bid, OWNER, "cancelled", 345, "cancelled")
    reward(db, bid, OWNER, "review", 456, "review")
    reward(db, bid, OWNER, "released", 567, "released", NOW)
    db.conn.execute("INSERT INTO boostly_ops(bot_id,tg_user_id,task_id,owner_id,reward_kop,created_at) VALUES(?,?,?,?,?,?)",
                    (bid, 333, "released", OWNER, 567, NOW))
    for period in m.PERIODS:
        report = m.report(db, OWNER, period, ts=NOW)
        assert report.holds == m.Holds(1, 123, 1, 234, 1, 1)
        assert report.credited == 567
        assert report.net == 567


def test_real_boostly_transition_never_adds_held_to_credit(db):
    bid = bot(db)
    db.boostly_apply(bid, OWNER, 0)
    db.boostly_set(bid, status="approved")
    db.boostly_remember_shown(bid, 123, ["task"])
    assert observe(db, 123, "task", 123, checked_bot=bid, ts=NOW) == "held"
    assert m.report(db, OWNER, "7", ts=NOW).holds.awaiting_kop == 123
    assert observe(db, 123, "task", 123, event="paid", publisher_minor=456, ts=NOW + 1) == "held"
    r = m.report(db, OWNER, "7", ts=NOW + 1)
    assert r.net == 0 and r.holds.held_kop == 123
    assert settle_due(db, ts=NOW + GUARANTEE_SECONDS) == 1
    r = m.report(db, OWNER, "7", ts=NOW + GUARANTEE_SECONDS)
    assert r.net == 123 and r.holds.held_kop == 0


def test_unattributed_rewards_not_visible_to_any_owner(db):
    bid = bot(db)
    reward(db, bid, None, "ambiguous", 123456, "review")
    assert m.report(db, OWNER, "all", ts=NOW).holds.review == 0
    assert m.report(db, OTHER, "all", ts=NOW).holds.review == 0


def test_page_clamps_and_reads_only_owned_rows(db):
    bids = [bot(db, username=f"fixture_{i}") for i in range(19)]
    bot(db, OTHER, "other_bot")
    db.delete_bot(bids[0])
    first, page, pages, total = m.bot_page(db, OWNER)
    assert (page, pages, total) == (0, 3, 18)
    assert [b.id for b in first] == bids[-8:][::-1]
    final, page, pages, total = m.bot_page(db, OWNER, 100)
    assert (page, pages, total) == (2, 3, 18)
    assert [b.id for b in final] == bids[1:3][::-1]


def test_connection_status_is_fixed_safe_and_secrets_never_selected(db):
    bid = bot(db, username="123456:secret")
    db.tgrass_apply(bid, OWNER, 0)
    db.tgrass_set(bid, status="approved", api_key="NEVER_PRINT", error="NEVER_PRINT")
    db.pf_apply(bid, OWNER, 0)
    db.pf_set(bid, status="NEVER_PRINT", api_key="NEVER_PRINT")
    db.mgram_save(bid, 8, "SECRET", "SECRET", "SECRET")
    b = m.owned_bot(db, OWNER, bid)
    assert b.broadcasts and b.label == f"Бот #{bid}"
    assert m.recorded_status(b.tgrass) == "одобрение записано"
    assert m.recorded_status(b.piarflow) == "статус неизвестен"
    assert not hasattr(b, "token") and not hasattr(b, "api_key")


@pytest.mark.parametrize("status,configured,accepting,users,minimum,expected", [
    ("approved", False, False, None, 50, "новая заявка не нужна"),
    ("pending", True, False, 0, 50, "новая заявка не нужна"),
    (None, False, True, 100, 50, "подключение сети не настроено"),
    (None, True, False, 100, 50, "новые заявки приостановлены"),
    (None, True, True, None, 0, "аудитория не проверена"),
    ("rejected", True, True, 49, 50, "не хватает 1 пользователей"),
    ("disabled", True, True, 50, 50, "порог выполнен; можно открыть условия заявки"),
    (None, True, True, 0, 0, "порог выполнен; можно открыть условия заявки"),
])
def test_admission_hints(status, configured, accepting, users, minimum, expected):
    assert m.admission_hint(status, configured, accepting, users, minimum) == expected


@pytest.mark.parametrize("period", ["", "1", "-1", "31", "7;DROP TABLE bots", "ALL", None])
def test_bad_period(period):
    with pytest.raises(ValueError):
        m.bounds(period, NOW)


@pytest.mark.parametrize("uid", [0, -1, True, 2**63, "10", None])
def test_bad_owner_id(db, uid):
    with pytest.raises(ValueError):
        m.report(db, uid, "7", ts=NOW)


@pytest.mark.parametrize("page", [-1, True, 2**63, "0"])
def test_bad_page(db, page):
    with pytest.raises(ValueError):
        m.bot_page(db, OWNER, page)


@pytest.mark.parametrize("kind", ["missing", "corrupt", "empty", "users_only", "full"])
def test_child_activity_readonly_and_unknown(tmp_path, kind):
    path = tmp_path / "bot.db"
    if kind == "corrupt":
        path.write_bytes(b"not a database")
    elif kind not in {"missing"}:
        with closing(sqlite3.connect(path)) as conn:
            if kind != "empty":
                conn.execute("CREATE TABLE users(id INTEGER PRIMARY KEY)")
                conn.execute("INSERT INTO users VALUES(1)")
            if kind == "full":
                conn.execute("CREATE TABLE micro_mgram_done(created_at INTEGER)")
                conn.executemany("INSERT INTO micro_mgram_done VALUES(?)", [(NOW,), (NOW - 8 * DAY,), (NOW + 1,)])
            conn.commit()
    before = path.read_bytes() if path.exists() else None
    users, done = m.read_child_activity(path, "7", microtasks=True, ts=NOW)
    assert users == (1 if kind in {"users_only", "full"} else None)
    assert done == (1 if kind == "full" else None)
    assert (path.read_bytes() if path.exists() else None) == before
    if kind == "full":
        assert m.read_child_activity(path, "7", ts=NOW) == (1, None)


def test_owner_indexes_idempotent_and_existing_rows_preserved(db):
    bid = bot(db)
    db.tgrass_credit(bid, 1, 1, 100, ts=NOW)
    ensure_schema(db)
    ensure_schema(db)
    indexes = {r[0] for r in db.all("SELECT name FROM sqlite_master WHERE type='index'")}
    for table in ("tgrass_ops", "pf_ops", "boostly_ops", "unsubscribe_penalties"):
        assert f"ix_{table}_owner_date" in indexes
    assert m.report(db, OWNER, "all", ts=NOW).credited == 100


def test_admin_link_does_not_replace_previous_sections():
    groups = sections()
    links = {link.data for row in groups["integ"].rows for link in row}
    assert {"a:mon:terms", "a:monetization:7", "a:g:providers", "a:g:reports"} <= links
    reports = {link.data for row in groups["reports"].rows for link in row}
    providers = {link.data for row in groups["providers"].rows for link in row}
    assert {"a:netfin", "a:blreview:0"} <= reports
    assert {"a:diag:providers", "cf:scope:all"} <= providers
