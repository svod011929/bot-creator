"""Read-only financial planning tests: exact cents, boundaries and real SQLite."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from creator import economics as ec
from creator.admin_navigation import sections
from creator.boostly_rewards import GUARANTEE_SECONDS, observe, settle_due
from creator.db import DB
from creator.finance_center import MAX_AMOUNT, month_bounds, save_cash_entry
from creator.finance_evidence import import_entries, parse_csv
from creator.withdrawals import fee_split

MONTH = "2026-11"
NOW = int(datetime(2026, 12, 12, tzinfo=timezone.utc).timestamp())
START, END = month_bounds(MONTH, ts=NOW)


@pytest.fixture
def db(tmp_path):
    instance = DB(tmp_path / "creator.db")
    try:
        yield instance
    finally:
        instance.close()


def test_hosting_exact_comparison_and_ceil():
    plan = ec.parse_hosting("100; 30; 4,50; 0,50; 5000")
    assert (plan.revenue, plan.costs, plan.net) == (1_350_000, 650_000, 700_000)
    assert plan.break_even_bots == 42
    assert plan.break_even_price == 217
    assert plan.at_price(350).net == 400_000
    assert plan.price == 450


@pytest.mark.parametrize("bots,price,cost,fixed,expected", [
    (0, 100, 0, 100, 1), (10, 0, 0, 100, None), (10, 100, 100, 100, None),
    (10, 99, 100, 100, None), (10, 100, 100, 0, 0), (10, 100, 0, 0, 0),
    (10, 1, 0, 101, 101), (0, 0, 0, 0, 0),
])
def test_hosting_break_even(bots, price, cost, fixed, expected):
    plan = ec.HostingScenario(bots, 1, price, cost, fixed)
    assert plan.break_even_bots == expected
    if bots == 0:
        assert plan.break_even_price is None
    elif plan.break_even_price <= MAX_AMOUNT:
        assert plan.at_price(plan.break_even_price).net >= 0
        if plan.break_even_price:
            assert plan.at_price(plan.break_even_price - 1).net < 0
    if expected is not None and 0 < expected <= ec.MAX_BOTS:
        assert ec.HostingScenario(expected, 1, price, cost, fixed).net >= 0
        assert ec.HostingScenario(expected - 1, 1, price, cost, fixed).net < 0


@pytest.mark.parametrize("raw", ["", "1;2;3", "-1;30;4;1;0", "1;0;4;1;0", "1;367;4;1;0", "1000001;30;4;1;0",
                                "1;30;NaN;1;0", "1;30;4.001;1;0", "1;30;4;1;-", "1;30;4;1;1000000000",
                                "1;30;4;1;0;0", "1;30;<b>;1;0", "１;30;4;1;0", "1" * 161])
def test_hosting_invalid_inputs(raw):
    with pytest.raises(ValueError):
        ec.parse_hosting(raw)


def test_hosting_large_integer_results():
    plan = ec.HostingScenario(ec.MAX_BOTS, 366, MAX_AMOUNT, 0, MAX_AMOUNT)
    assert plan.revenue == ec.MAX_BOTS * 366 * MAX_AMOUNT
    assert type(plan.net) is int


def test_network_comparison_and_thresholds():
    plan = ec.parse_network("1000; 1,20; 0,50; 0,10; 15")
    assert (plan.risk_per_task, plan.adjusted_receipt, plan.contribution, plan.result) == (18, 102, 42, 42_000)
    assert (plan.max_reward, plan.min_receipt) == (92, 71)
    assert plan.at_reward(90).result == 2000
    assert plan.at_reward(93).result == -1000


@pytest.mark.parametrize("receipt,reward,cost,reserve", [(1, 0, 0, 1), (101, 20, 10, 5), (1, 1, 0, 99),
                                                          (100, 0, 0, 100), (100, 1, 0, 100), (0, 0, 1, 0),
                                                          (1, 2, 0, 0), (0, 0, 0, 0), (1000, 999, 1, 1)])
def test_network_rounding_and_thresholds(receipt, reward, cost, reserve):
    plan = ec.NetworkScenario(17, receipt, reward, cost, reserve)
    assert plan.adjusted_receipt == receipt * (100 - reserve) // 100
    assert plan.result == 17 * plan.contribution
    if plan.max_reward is None:
        assert plan.at_reward(0).contribution < 0
    else:
        assert plan.at_reward(plan.max_reward).contribution == 0
        assert plan.at_reward(plan.max_reward + 1).contribution == -1
    if plan.min_receipt is not None:
        required = ec.NetworkScenario(1, plan.min_receipt, reward, cost, reserve)
        assert required.contribution >= 0
        if plan.min_receipt:
            assert ec.NetworkScenario(1, plan.min_receipt - 1, reward, cost, reserve).contribution < 0
    else:
        assert reserve == 100 and reward + cost > 0


@pytest.mark.parametrize("raw", ["1;1;1;1;101", "1;1;1;1;-1", "1;1;1;1;1.5", "1;1;-1;1;0", "100000001;1;1;1;0",
                                "1;0.001;1;1;0", "1;1;1;1;", "1;1;1;1;1000", "1;1;1;1;١", "1;1;1;inf;0"])
def test_network_invalid_inputs(raw):
    with pytest.raises(ValueError):
        ec.parse_network(raw)


def test_zero_volume_network_still_reports_unit_risk():
    plan = ec.NetworkScenario(0, 5, 6, 0, 0)
    assert plan.result == 0 and plan.contribution == -1 and plan.max_reward == 5


@pytest.mark.parametrize("args", [(True, 1, 1, 1, 1), (0, 1, 1.0, 1, 1), (0, 1, 1, -1, 1), (0, 1, 1, 1, 101)])
def test_network_direct_input_validation(args):
    with pytest.raises(ValueError):
        ec.NetworkScenario(*args)


@pytest.mark.parametrize("amount,percent,cost,minimum", [
    (100000, 5, 3000, 3), (100, 0, 0, 0), (1, 1, 0, 0), (1, 100, 1, None), (101, 50, 100, 99),
    (100, 100, 100, None), (101, 1, 2, 1), (999, 10, 1, 1),
])
def test_withdrawal_uses_existing_rounding(amount, percent, cost, minimum):
    plan = ec.WithdrawalScenario(amount, percent, cost)
    assert (plan.fee, plan.net) == fee_split(amount, percent)
    assert plan.contribution == plan.fee - cost
    assert plan.minimum_percent == minimum
    if minimum is not None:
        alternative = plan.at_percent(minimum)
        assert alternative.net > 0 and alternative.contribution >= 0
        if minimum:
            assert plan.at_percent(minimum - 1).contribution < 0


@pytest.mark.parametrize("raw", ["0;5;1", "1;101;1", "1;-1;0", "1;5.5;1", "1;5;-1", "1;5;0;0", "1;5;-"])
def test_invalid_withdrawal_scenario(raw):
    with pytest.raises(ValueError):
        ec.parse_withdrawal(raw)


def test_withdrawal_parse_exact_kopecks():
    assert ec.parse_withdrawal(" 1,01; 10; 0,11 ") == ec.WithdrawalScenario(101, 10, 11)


def bot(db, owner=10):
    db.upsert_user(owner, None, "Fixture")
    with db.tx() as c:
        bid = c.execute("INSERT INTO bots(owner_id,template,token,created_at) VALUES(?,'clicker','FAKE',?)",
                        (owner, START)).lastrowid
    db.boostly_apply(bid, owner, 0)
    db.boostly_set(bid, status="approved")
    return bid


def release(db, bid, task, *, uid=11, reward=50, minor=105, ts=START):
    db.boostly_remember_shown(bid, uid, [task])
    assert observe(db, uid, task, reward, event="paid", publisher_minor=minor, checked_bot=bid, ts=ts) == "held"
    assert settle_due(db, ts=ts + GUARANTEE_SECONDS) == 1


def test_boostly_cohort_empty_is_unknown(db):
    result = ec.boostly_cohort(db, MONTH, ts=NOW)
    assert result == ec.BoostlyCohort(0, 0, 0, 0)
    assert result.minimum_fx_kop is None and result.excluded == 0


def test_boostly_exact_cohort_and_no_write(db):
    bid = bot(db)
    release(db, bid, "a", reward=50, minor=105)
    release(db, bid, "b", reward=80, minor=195)
    before = db.conn.total_changes
    result = ec.boostly_cohort(db, MONTH, ts=NOW)
    assert result == ec.BoostlyCohort(2, 2, 300, 130)
    assert result.minimum_fx_kop == 4334
    assert db.conn.total_changes == before
    assert db.user(10)["balance"] == 130


def test_boostly_cohort_by_release_not_payment_month(db):
    bid = bot(db)
    release(db, bid, "prior-paid", ts=START - GUARANTEE_SECONDS)
    release(db, bid, "future-release", ts=END - GUARANTEE_SECONDS)
    assert ec.boostly_cohort(db, MONTH, ts=NOW).matched == 1
    assert ec.boostly_cohort(db, "2026-10", ts=NOW).total == 0
    assert ec.boostly_cohort(db, "2026-12", ts=NOW).matched == 1


@pytest.mark.parametrize("field,value", [("status", "review"), ("status", "held"), ("status", "cancelled"),
                                        ("publisher_minor", None), ("publisher_minor", 0), ("publisher_minor", 1.5),
                                        ("paid_at", None), ("paid_at", END), ("eligible_at", END),
                                        ("bot_id", 999), ("owner_id", 999), ("reward_kop", 999)])
def test_boostly_inconsistent_match_excluded(db, field, value):
    bid = bot(db)
    release(db, bid, "a")
    # Fixed test-only column names, never user input.
    db.conn.execute(f"UPDATE boostly_rewards SET {field}=?", (value,))
    assert ec.boostly_cohort(db, MONTH, ts=NOW) == ec.BoostlyCohort(1, 0, 0, 0)


def test_boostly_legacy_duplicate_across_month_excluded(db):
    bid = bot(db)
    other = bot(db, 20)
    release(db, bid, "a")
    db.conn.execute("INSERT INTO boostly_ops(bot_id,tg_user_id,task_id,owner_id,reward_kop,created_at) VALUES(?,?,?,?,?,?)",
                    (other, 11, "a", 20, 50, START - 1))
    db.conn.execute("INSERT INTO boostly_ops(bot_id,tg_user_id,task_id,owner_id,reward_kop,created_at) VALUES(?,?,?,?,?,?)",
                    (bid, 12, "legacy", 10, 75, START))
    report = ec.boostly_cohort(db, MONTH, ts=NOW)
    assert report == ec.BoostlyCohort(2, 0, 0, 0)


def test_boostly_late_cancellation_removes_match_without_reversing_credit(db):
    bid = bot(db)
    release(db, bid, "a")
    observe(db, 11, "a", 50, event="cancelled", ts=END)
    assert ec.boostly_cohort(db, MONTH, ts=NOW).excluded == 1
    assert db.user(10)["balance"] == 50


def test_zero_reward_is_valid_match(db):
    bid = bot(db)
    release(db, bid, "a", reward=0)
    report = ec.boostly_cohort(db, MONTH, ts=NOW)
    assert report.matched == 1 and report.minimum_fx_kop == 0


def test_monthly_cash_and_accruals_never_merged(db):
    bid = bot(db)
    db.tgrass_credit(bid, 1, 1, 250, START)
    save_cash_entry(db, MONTH, "tgrass", 1000, admin_id=99, expected_revision=0, ts=NOW)
    save_cash_entry(db, MONTH, "mgram", 0, admin_id=99, expected_revision=0, ts=NOW)
    rows = parse_csv(b"entry_id,revision,source,day,category,amount_kop\n"
                     b"demo,1,bank,2026-11-15,tgrass,900\n", ts=NOW)
    with db.tx() as c:
        import_entries(c, rows, actor_id=99, apply=True, ts=NOW)
    before = db.conn.total_changes
    evidence, activity = ec.network_month(db, MONTH, ts=NOW)
    entries = {item.category: item for item in evidence}
    assert (entries["tgrass"].manual_kop, entries["tgrass"].imported_kop, entries["tgrass"].difference) == (1000, 900, -100)
    assert entries["mgram"].manual_kop == 0 and entries["boostly"].manual_kop is None
    assert activity.networks[0].net == 250
    assert db.user(10)["balance"] == 250 and db.conn.total_changes == before


@pytest.mark.parametrize("month", ["2027-01", "2026-13", "2026-1", "0000-01"])
def test_invalid_month_rejected(db, month):
    with pytest.raises(ValueError):
        ec.boostly_cohort(db, month, ts=NOW)
    with pytest.raises(ValueError):
        ec.network_month(db, month, ts=NOW)


def test_admin_navigation_link_preserves_compact_sections():
    for key in ("fin", "integ"):
        rows = sections(approver=True)[key].rows
        assert sum(link.data == "eco:home" for row in rows for link in row) == 1
        assert len(rows) <= 5
