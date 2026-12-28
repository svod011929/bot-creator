"""6H.2 recovery regressions: synthetic data and mocked providers only."""
from __future__ import annotations

import asyncio
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from child import mgram_proxy
from child.db import ChildDB
from child.money import MAX_MINOR, MIN_MINOR, as_minor, to_minor
from creator import mgram_tasks
from creator.config import Config
from creator.db import DB
from creator.supervisor import Supervisor


@pytest.fixture
def child_db(tmp_path):
    db = ChildDB(tmp_path / "bot.db")
    try:
        db.upsert_user(10, None, "Fixture", None)
        yield db
    finally:
        db.conn.close()


@pytest.fixture
def runtime(tmp_path):
    cfg = Config(data_dir=tmp_path)
    with closing(DB(cfg.db_path)) as db:
        db.upsert_user(1, None, "Owner")
        bot_id = db.materialize_draft(db.create_draft(1, "microtasks", "1:fixture", "fixture_bot", "Fixture"), 100)
        yield db, cfg, bot_id


@pytest.mark.parametrize("value", [True, False, None, "NaN", "sNaN", "Infinity", "-Infinity", "1e100", 2**63, -(2**63)-1])
def test_invalid_minor_rejected(value):
    with pytest.raises(ValueError):
        as_minor(value)


@pytest.mark.parametrize("value", [True, False, None, "NaN", "Infinity", "-Infinity", "1e100", "92233720368547758.08"])
def test_invalid_major_rejected(value):
    with pytest.raises(ValueError):
        to_minor(value)


def test_money_boundaries_are_exact():
    assert to_minor("92233720368547758.07") == MAX_MINOR
    assert to_minor("-92233720368547758.08") == MIN_MINOR
    assert as_minor(MAX_MINOR) == MAX_MINOR
    assert as_minor(MIN_MINOR) == MIN_MINOR
    assert to_minor("0.005") == 1


@pytest.mark.parametrize("old,delta", [(MAX_MINOR, 1), (MIN_MINOR, -1)])
def test_child_balance_overflow_is_rolled_back(child_db, old, delta):
    child_db.exec("UPDATE users SET balance=? WHERE id=10", old)
    with pytest.raises(ValueError):
        child_db.add_balance(10, delta, clicks=1)
    assert child_db.user(10)["balance"] == old
    assert child_db.user(10)["clicks"] == 0
    assert child_db.scalar("SELECT typeof(balance) FROM users WHERE id=10") == "integer"


def test_child_click_overflow_is_rolled_back(child_db):
    child_db.exec("UPDATE users SET clicks=? WHERE id=10", MAX_MINOR)
    with pytest.raises(ValueError):
        child_db.add_balance(10, 10, clicks=1)
    assert child_db.user(10)["balance"] == 0
    assert child_db.user(10)["clicks"] == MAX_MINOR


def test_daily_claim_atomic_on_overflow_and_retry(child_db):
    child_db.add_balance(10, MAX_MINOR)
    with pytest.raises(ValueError):
        child_db.claim_daily(10, 1, ts=100, cooldown=10)
    assert child_db.user(10)["last_daily"] == 0
    child_db.add_balance(10, -10)
    assert child_db.claim_daily(10, 1, ts=100, cooldown=10)
    assert not child_db.claim_daily(10, 1, ts=100, cooldown=10)
    assert child_db.user(10)["balance"] == MAX_MINOR - 9


def test_mgram_credit_marker_rolls_back_on_overflow(child_db):
    child_db.add_balance(10, MAX_MINOR)
    with pytest.raises(ValueError):
        child_db.credit_mgram_task(10, 123, 1)
    assert child_db.scalar("SELECT COUNT(*) FROM micro_mgram_done") == 0
    child_db.add_balance(10, -1)
    assert child_db.credit_mgram_task(10, 123, 1) == 1
    assert child_db.credit_mgram_task(10, 123, 1) is None
    assert child_db.user(10)["balance"] == MAX_MINOR


def test_referral_marker_rolls_back_on_overflow(child_db):
    child_db.upsert_user(20, None, "Referred", 10)
    child_db.add_balance(10, MAX_MINOR)
    with pytest.raises(ValueError):
        child_db.reward_referrer_once(20, 1)
    assert child_db.user(20)["ref_rewarded"] == 0
    assert child_db.user(10)["balance"] == MAX_MINOR


def test_withdrawal_refund_rolls_back_on_overflow(child_db):
    child_db.add_balance(10, 10)
    wid = child_db.create_withdrawal(10, 10, "fixture", currency="RUB")
    child_db.add_balance(10, MAX_MINOR)
    with pytest.raises(ValueError):
        child_db.resolve_withdrawal(wid, False)
    assert child_db.withdrawal(wid)["status"] == "pending"
    assert child_db.user(10)["balance"] == MAX_MINOR


@pytest.mark.parametrize("delta", [1, True, 0.1, 2**63])
def test_creator_balance_rejects_bad_delta(runtime, delta):
    db, _, _ = runtime
    db.change_balance(1, MAX_MINOR, "test")
    with pytest.raises(ValueError):
        db.change_balance(1, delta, "test")
    assert db.user(1)["balance"] == MAX_MINOR
    assert len(db.history(1)) == 1


def test_hosting_overflow_does_not_debit_wallet(runtime):
    db, _, bid = runtime
    db.change_balance(1, 100, "test")
    db.update_bot(bid, hosting_balance=MAX_MINOR)
    with pytest.raises(ValueError):
        db.hosting_from_balance(1, bid, 1)
    assert db.user(1)["balance"] == 100
    assert db.bot(bid)["hosting_balance"] == MAX_MINOR
    assert len(db.history(1)) == 1


def test_hosting_rejects_other_owner_and_negative_amount(runtime):
    db, _, bid = runtime
    db.upsert_user(2, None, "Other")
    db.change_balance(2, 100, "test")
    with pytest.raises(ValueError):
        db.hosting_from_balance(2, bid, 10)
    with pytest.raises(ValueError):
        db.hosting_from_balance(1, bid, -10)
    assert db.user(2)["balance"] == 100
    assert db.bot(bid)["hosting_balance"] == 100


def test_creator_referral_total_overflow_rolls_back(runtime):
    db, _, _ = runtime
    db.upsert_user(2, None, "Referred", referrer_id=1)
    db.conn.execute("UPDATE users SET ref_earned=? WHERE id=1", (MAX_MINOR,))
    with pytest.raises(ValueError):
        db.credit_referrer(2, 10, 10)
    assert db.user(1)["balance"] == 0
    assert db.user(1)["ref_earned"] == MAX_MINOR
    assert not db.history(1)


@pytest.mark.parametrize("value", [True, False, -1, 0, 1.5, 1.0, "1.5", "-1", "1e3", "١", 2**63])
def test_mgram_rejects_invalid_id(value):
    assert mgram_tasks._task_id(value) is None


@pytest.mark.parametrize("reward", [True, False, "NaN", "Infinity", -1, "1e100", "garbage"])
def test_mgram_rejects_explicit_invalid_reward(reward):
    row = {"id": 123, "status": "completed", "reward": reward}
    result = mgram_tasks.completion_of({"ok": True, "data": {"tasks": [row]}}, 123)
    assert not result.confirmed and result.reward is None


def test_mgram_deleted_or_wrong_template_token_rejected(runtime):
    db, _, bid = runtime
    token = db.mgram_proxy_token(bid)
    assert db.mgram_proxy_bot(token) == bid
    db.update_bot(bid, template="clicker")
    assert db.mgram_proxy_bot(token) is None
    db.update_bot(bid, template="microtasks")
    db.delete_bot(bid)
    assert db.mgram_proxy_bot(token) is None


@pytest.mark.parametrize("link", ["javascript:alert(1)", "file:///etc/passwd", "https://user:pass@example.com/", "https://[bad"])
def test_mgram_unsafe_link_hidden(link):
    row = {"id": 123, "status": "pending", "reward": "0.77", "link": link}
    assert mgram_tasks.pending_tasks({"ok": True, "tasks": [row]}) == []


@pytest.mark.parametrize("reply", [
    {"ok": "true", "confirmed": True, "task_id": 123},
    {"ok": True, "confirmed": "false", "task_id": 123},
    {"ok": True, "confirmed": True, "task_id": 124},
    {"ok": True, "confirmed": True, "task_id": 123, "reward": "NaN"},
    {"ok": True, "confirmed": True, "task_id": 123, "reward": False},
])
async def test_mgram_child_rejects_invalid_confirmation(monkeypatch, reply):
    async def post(*args):
        return reply

    monkeypatch.setattr(mgram_proxy, "_post", post)
    assert not (await mgram_proxy.check_completion({}, 1, 10, 123)).confirmed


async def test_mgram_proxy_rejects_deleted_bot_during_provider_call(runtime):
    db, cfg, _ = runtime
    cfg.mgram_hub_api_key = "synthetic-key"
    async with TestClient(TestServer(mgram_tasks.build_app(cfg, db))) as client:
        response = await client.post("/check", json={"bot_id": 1, "user_id": 10, "task_id": 123})
        assert response.status == 404


@pytest.mark.parametrize("operation", ["start_all", "restart_all"])
async def test_bulk_recovery_rechecks_desired(runtime, monkeypatch, operation):
    db, cfg, bid = runtime
    sup = Supervisor(db, cfg, cmd=[sys.executable, "-c", "import time; time.sleep(30)"])
    original = db.bots_to_run

    def stale_snapshot():
        rows = original()
        db.update_bot(bid, desired=0, status="stopped")
        return rows

    monkeypatch.setattr(db, "bots_to_run", stale_snapshot)
    assert await getattr(sup, operation)() == 0
    assert not sup.is_running(bid)
    assert db.bot(bid)["desired"] == 0
    await sup.shutdown()


async def test_shared_exit_does_not_override_manual_stop(runtime, monkeypatch):
    db, cfg, bid = runtime
    cfg.child_runtime = "shared"
    sup = Supervisor(db, cfg)
    entered, finish = asyncio.Event(), asyncio.Event()
    original_sleep = asyncio.sleep

    async def sleep(delay):
        if delay >= 2:
            entered.set()
            await finish.wait()
        else:
            await original_sleep(delay)

    monkeypatch.setattr("creator.supervisor.asyncio.sleep", sleep)
    calls = []

    async def command(payload):
        calls.append(payload["cmd"])
        return {"ok": True}

    monkeypatch.setattr(sup, "_worker_cmd", command)
    recovery = asyncio.create_task(sup._handle_shared_exit(bid, 1))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await sup.stop(bid)
        finish.set()
        await asyncio.wait_for(recovery, 2)
        assert db.bot(bid)["desired"] == 0
        assert db.bot(bid)["status"] == "stopped"
        assert "start" not in calls
    finally:
        finish.set()
        await asyncio.gather(recovery, return_exceptions=True)


async def test_shared_status_does_not_wait_for_backoff(runtime, monkeypatch):
    db, cfg, bid = runtime
    cfg.child_runtime = "shared"
    sup = Supervisor(db, cfg)
    sup._worker = SimpleNamespace(returncode=None)
    entered, finish = asyncio.Event(), asyncio.Event()

    async def recovery(bot_id, code):
        entered.set()
        await finish.wait()

    async def command(payload):
        return {"ok": True, "running": [bid + 1], "exits": [{"id": bid, "code": 1}]}

    monkeypatch.setattr(sup, "_handle_shared_exit", recovery)
    monkeypatch.setattr(sup, "_worker_cmd", command)
    try:
        await asyncio.wait_for(sup._sync_shared(), 1)
        await asyncio.wait_for(entered.wait(), 1)
        assert sup.live_bot_ids() == {bid + 1}
        first = sup._shared_recovery[bid]
        await sup._sync_shared()
        assert sup._shared_recovery[bid] is first
    finally:
        finish.set()
        await asyncio.gather(*sup._shared_recovery.values(), return_exceptions=True)


async def test_shared_stop_failure_does_not_claim_not_running(runtime, monkeypatch):
    db, cfg, bid = runtime
    cfg.child_runtime = "shared"
    sup = Supervisor(db, cfg)
    sup._worker = SimpleNamespace(returncode=None)
    sup._shared_running.add(bid)

    async def command(payload):
        return {"ok": False}

    monkeypatch.setattr(sup, "_worker_cmd", command)
    await sup.stop(bid)
    assert sup.is_running(bid)
    assert db.bot(bid)["status"] == "error"
    assert db.bot(bid)["desired"] == 0
