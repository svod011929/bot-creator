"""Owner-scoped confirmed runtime actions; real SQLite, HTTP and subprocess supervision."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import time
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from aiohttp.test_utils import TestClient, TestServer

from creator import miniapp, miniapp_runtime, miniapp_views
from creator.config import Config
from creator.db import DB, RuntimeBusy
from creator.supervisor import Supervisor
from tests import test_miniapp as fixtures

UID, OTHER, ADMIN = fixtures.UID, fixtures.OTHER, fixtures.ADMIN
SESSION = "session"


@pytest.fixture
def setup(tmp_path):
    cfg = Config(data_dir=tmp_path, bot_token=fixtures.TOKEN, admin_ids={ADMIN},
                 miniapp_url=fixtures.ORIGIN + miniapp.PATH, miniapp_port=8098)
    with closing(DB(cfg.db_path)) as db:
        for uid in (UID, OTHER, ADMIN):
            db.upsert_user(uid, None, "Fixture")
        bid = fixtures.new_bot(db)
        db.update_bot(bid, hosting_balance=4500, desired=0, status="stopped")
        yield db, cfg, bid


@pytest.fixture
def runtime(setup, monkeypatch):
    db, cfg, _ = setup
    sup = Supervisor(db, cfg, cmd=[sys.executable, "-c", "import time; time.sleep(120)"])

    def write_files(bid):
        path = sup.bot_dir(bid)
        path.mkdir(parents=True, exist_ok=True)
        return path

    monkeypatch.setattr(sup, "write_files", write_files)
    return sup, miniapp_runtime.Manager(sup)


async def call(setup, manager, op, *, uid=UID, session=SESSION, **kwargs):
    db, cfg, _ = setup
    return await manager.handle(db, cfg, uid, {"op": op, **kwargs}, session)


async def preview(setup, manager, action="start", **kwargs):
    return await call(setup, manager, "preview", bot_id=str(setup[2]), action=action, **kwargs)


async def test_real_process_lifecycle_and_money_unchanged(setup, runtime):
    db, _, bid = setup
    sup, manager = runtime
    before = db.user(UID)["balance"], db.bot(bid)["hosting_balance"], db.scalar("SELECT COUNT(*) FROM transactions")
    try:
        for action, expected in (("start", True), ("restart", True), ("stop", False)):
            draft = await preview(setup, manager, action)
            manager.last_attempt.clear()  # simulated passage of the action cooldown
            old = sup.children.get(bid)
            assert (await call(setup, manager, "confirm", nonce=draft["nonce"])) == {"processed": True}
            assert sup.is_running(bid) is expected
            assert bool(db.bot(bid)["desired"]) is expected
            if action == "restart":
                assert sup.children[bid] is not old
            with pytest.raises(miniapp_runtime.Conflict):
                await call(setup, manager, "confirm", nonce=draft["nonce"])
        assert (db.user(UID)["balance"], db.bot(bid)["hosting_balance"], db.scalar("SELECT COUNT(*) FROM transactions")) == before
        history = await call(setup, manager, "inspect", bot_id=str(bid))
        assert [x["action"] for x in history["history"]] == ["Остановить", "Перезапустить", "Запустить"]
        assert all(x["result"] == miniapp_runtime.RESULTS["processed"] for x in history["history"])
    finally:
        await sup.shutdown()


@pytest.mark.parametrize("uid", [OTHER, ADMIN])
async def test_foreign_bot_even_admin_denied(setup, runtime, uid):
    _, manager = runtime
    with pytest.raises(miniapp_views.AccessDenied):
        await preview(setup, manager, uid=uid)
    with pytest.raises(miniapp_views.AccessDenied):
        await call(setup, manager, "inspect", uid=uid, bot_id=str(setup[2]))


@pytest.mark.parametrize("change", ["transfer", "deleted", "banned", "price", "balance", "status", "desired", "token"])
async def test_stale_confirmation_fails_before_action(setup, runtime, change):
    db, _, bid = setup
    sup, manager = runtime
    draft = await preview(setup, manager)
    if change == "transfer":
        db.transfer_bot(bid, OTHER)
    elif change == "deleted":
        db.delete_bot(bid)
    elif change == "banned":
        db.set_banned(UID, True)
    elif change == "price":
        db.kv_set("price:HOSTING_DAY_PRICE", "999")
    else:
        fields = {"balance": {"hosting_balance": 0}, "status": {"status": "error"},
                  "desired": {"desired": 1}, "token": {"token": "new-private-fixture"}}
        db.update_bot(bid, **fields[change])
    with pytest.raises((miniapp_views.AccessDenied, miniapp_runtime.Conflict, LookupError)):
        await call(setup, manager, "confirm", nonce=draft["nonce"])
    assert not sup.is_running(bid)
    assert db.scalar("SELECT COUNT(*) FROM miniapp_runtime_audit") == 0


async def test_cancel_session_expiry_and_replaced_nonce(setup, runtime):
    _, manager = runtime
    d = await preview(setup, manager)
    with pytest.raises(miniapp_runtime.Conflict):
        await call(setup, manager, "confirm", session="other-session", nonce=d["nonce"])
    assert (await call(setup, manager, "cancel", nonce=d["nonce"])) == {"cancelled": True}
    with pytest.raises(miniapp_runtime.Conflict):
        await call(setup, manager, "confirm", nonce=d["nonce"])
    d = await preview(setup, manager)
    other = await preview(setup, manager)
    with pytest.raises(miniapp_runtime.Conflict):
        await call(setup, manager, "confirm", nonce=d["nonce"])
    manager.pending[UID] = replace(manager.pending[UID], expires=time.monotonic() - 1)
    with pytest.raises(miniapp_runtime.Conflict):
        await call(setup, manager, "confirm", nonce=other["nonce"])


@pytest.mark.parametrize("bad", [1, "0", "-1", "01", "9223372036854775808", "x", [], None])
async def test_invalid_bot_ids(setup, runtime, bad):
    _, manager = runtime
    with pytest.raises(miniapp_views.InvalidRequest):
        await call(setup, manager, "inspect", bot_id=bad)


async def test_unknown_action_and_no_hosting(setup, runtime):
    db, _, bid = setup
    _, manager = runtime
    with pytest.raises(miniapp_views.InvalidRequest):
        await preview(setup, manager, "delete")
    db.update_bot(bid, hosting_balance=0)
    with pytest.raises(miniapp_runtime.Conflict):
        await preview(setup, manager)
    db.update_bot(bid, desired=1)
    with pytest.raises(miniapp_runtime.Conflict):
        await preview(setup, manager, "restart")
    assert (await preview(setup, manager, "stop"))["nonce"]
    db.kv_set("price:HOSTING_DAY_PRICE", "0")
    assert (await preview(setup, manager, "restart"))["nonce"]


async def test_busy_supervisor_never_queues_stale_action(setup, runtime):
    db, _, bid = setup
    sup, manager = runtime
    draft = await preview(setup, manager)
    async with sup._bot_lock(bid):
        with pytest.raises(miniapp_runtime.Conflict):
            await call(setup, manager, "confirm", nonce=draft["nonce"])
    assert db.scalar("SELECT COUNT(*) FROM miniapp_runtime_audit") == 0


async def test_pin_blocks_transfer_sale_delete_while_awaiting(setup, runtime, monkeypatch):
    db, _, bid = setup
    sup, manager = runtime
    db.update_bot(bid, sale_price=100)
    db.change_balance(OTHER, 500, "admin", "fixture")
    entered, finish = asyncio.Event(), asyncio.Event()
    original = sup._start

    async def delayed(*args, **kwargs):
        entered.set()
        await finish.wait()
        await original(*args, **kwargs)

    monkeypatch.setattr(sup, "_start", delayed)
    d = await preview(setup, manager)
    task = asyncio.create_task(call(setup, manager, "confirm", nonce=d["nonce"]))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert not db.conn.in_transaction
        with pytest.raises(RuntimeBusy):
            db.transfer_bot(bid, OTHER)
        with pytest.raises(RuntimeBusy):
            db.buy_bot(OTHER, bid, 5)
        with pytest.raises(RuntimeBusy):
            db.delete_bot(bid)
        assert db.user(OTHER)["balance"] == 500
        assert db.bot(bid)["owner_id"] == UID
        finish.set()
        assert (await task)["processed"]
        db.transfer_bot(bid, OTHER)
        card = await call(setup, manager, "inspect", uid=OTHER, bot_id=str(bid))
        assert card["history"] == []
    finally:
        finish.set()
        await asyncio.gather(task, return_exceptions=True)
        await sup.shutdown()


@pytest.mark.parametrize("ack", [{"ok": True}, {"ok": False}, {}, None])
async def test_shared_worker_ack_and_ambiguous_pin(setup, runtime, monkeypatch, ack):
    db, _, bid = setup
    sup, manager = runtime
    sup.shared = True
    sup._worker = SimpleNamespace(returncode=None)
    cmds = []

    async def worker(payload):
        cmds.append(payload["cmd"])
        if ack is None:
            raise TimeoutError("private error fixture")
        return ack

    monkeypatch.setattr(sup, "_worker_cmd", worker)
    d = await preview(setup, manager)
    if ack and type(ack.get("ok")) is bool:
        assert (await call(setup, manager, "confirm", nonce=d["nonce"]))["processed"] is ack["ok"]
        assert not db.runtime_uncertain(bid)
    else:
        with pytest.raises(miniapp_runtime.Conflict, match="не подтверждён"):
            await call(setup, manager, "confirm", nonce=d["nonce"])
        assert db.runtime_uncertain(bid)
        with pytest.raises(RuntimeBusy):
            db.transfer_bot(bid, OTHER)
        card = await call(setup, manager, "inspect", bot_id=str(bid))
        assert not any(o["enabled"] for o in card["options"])
    assert cmds == ["start"]
    result = db.scalar("SELECT result FROM miniapp_runtime_audit")
    assert result == ("processed" if ack == {"ok": True} else "unknown")


async def test_shared_stop_restart_commands_reuse_worker(setup, runtime, monkeypatch):
    db, _, bid = setup
    sup, manager = runtime
    sup.shared = True
    sup._worker = SimpleNamespace(returncode=None)
    db.update_bot(bid, desired=1, status="running")
    sup._shared_running.add(bid)
    commands = []

    async def worker(payload):
        commands.append(payload["cmd"])
        return {"ok": True}

    monkeypatch.setattr(sup, "_worker_cmd", worker)
    for action in ("restart", "stop"):
        manager.last_attempt.clear()
        d = await preview(setup, manager, action)
        assert (await call(setup, manager, "confirm", nonce=d["nonce"]))["processed"]
    assert commands == ["restart", "stop"]
    assert not sup.is_running(bid) and db.bot(bid)["desired"] == 0


async def test_audience_unknown_and_scoped_history(setup, runtime):
    db, cfg, bid = setup
    _, manager = runtime
    card = await call(setup, manager, "inspect", bot_id=str(bid))
    assert card["users"] is None and card["active_today"] is None
    path = cfg.bots_dir / str(bid) / "bot.db"
    assert not path.exists()
    path.parent.mkdir(parents=True)
    today = datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()
    with closing(sqlite3.connect(path)) as c:
        c.executescript("CREATE TABLE users(id INTEGER); INSERT INTO users VALUES (10),(20),(30);"
                        "CREATE TABLE engagement_meta(id INTEGER,version INTEGER); INSERT INTO engagement_meta VALUES (1,1);"
                        "CREATE TABLE engagement_activity(user_id INTEGER,day TEXT,first_at INTEGER);")
        c.executemany("INSERT INTO engagement_activity VALUES(?,?,?)", [(u, today, int(time.time())) for u in (UID, OTHER)])
        c.commit()
    with db.tx() as c:
        c.execute("INSERT INTO miniapp_runtime_audit(bot_id,owner_id,action,result,created_at) VALUES(?,?, 'stop','processed',1)",
                  (bid, OTHER))
    before = path.read_bytes()
    card = await call(setup, manager, "inspect", bot_id=str(bid))
    assert card["users"] == 3 and card["active_today"] == 1 and card["history"] == []
    assert path.read_bytes() == before and "fixture-private" not in json.dumps(card)


async def test_real_http_auth_preview_confirm_and_no_repeat(setup, runtime):
    db, cfg, bid = setup
    sup, _ = runtime
    state = {"member": True}

    async def gate(_uid):
        return state["member"]

    raw = fixtures.signed()
    try:
        async with TestClient(TestServer(miniapp.make_app(db, cfg, gate, supervisor=sup))) as client:
            async def post(body, data=raw, origin=fixtures.ORIGIN):
                return await client.post("/miniapp/runtime", json={"init_data": data, **body}, headers={"Origin": origin})

            inspect = {"op": "inspect", "bot_id": str(bid)}
            assert (await post(inspect, origin="https://other.test")).status == 403
            assert (await post(inspect, data="invalid")).status == 401
            assert (await post(inspect, data=fixtures.signed(OTHER))).status == 403
            assert (await post(inspect, data=fixtures.signed(ADMIN))).status == 403
            assert (await post(inspect)).status == 200
            body = {"op": "preview", "bot_id": str(bid), "action": "start"}
            d = await (await post(body)).json()
            state["member"] = False
            assert (await post({"op": "confirm", "nonce": d["nonce"]})).status == 403
            assert not sup.is_running(bid)
            state["member"] = True
            confirm = {"op": "confirm", "nonce": d["nonce"]}
            result = await post(confirm)
            assert result.status == 200 and (await result.json())["processed"]
            assert (await post(confirm)).status == 409
    finally:
        await sup.shutdown()


def test_audit_schema_additive(setup):
    db, cfg, bid = setup
    db.change_balance(UID, 123, "admin", "fixture")
    db.conn.execute("DROP TABLE miniapp_runtime_audit")
    with closing(DB(cfg.db_path)) as reopened:
        assert reopened.user(UID)["balance"] == 123 and reopened.bot(bid)["hosting_balance"] == 4500
        assert reopened.scalar("SELECT COUNT(*) FROM miniapp_runtime_audit") == 0


async def test_audit_failure_never_starts_bot(setup, runtime):
    db, _, bid = setup
    sup, manager = runtime
    db.conn.execute("CREATE TEMP TRIGGER fail_runtime BEFORE INSERT ON miniapp_runtime_audit "
                    "BEGIN SELECT RAISE(ABORT,'fixture'); END")
    d = await preview(setup, manager)
    with pytest.raises(miniapp_runtime.Conflict):
        await call(setup, manager, "confirm", nonce=d["nonce"])
    assert not sup.is_running(bid) and db.bot(bid)["desired"] == 0
    db.transfer_bot(bid, OTHER)


async def test_rate_limit_new_confirm_and_failed_receipt(setup, runtime, monkeypatch):
    db, _, bid = setup
    sup, manager = runtime

    async def unavailable(*_args, **_kwargs):
        raise OSError("private fixture")

    monkeypatch.setattr(sup, "_spawn", unavailable)
    d = await preview(setup, manager)
    with pytest.raises(miniapp_runtime.Conflict, match="не подтверждён"):
        await call(setup, manager, "confirm", nonce=d["nonce"])
    assert db.scalar("SELECT result FROM miniapp_runtime_audit") == "unknown"
    # The supervisor may have committed the desired flag before the failure.
    d = await preview(setup, manager, "stop")
    with pytest.raises(miniapp_runtime.Conflict, match="частые"):
        await call(setup, manager, "confirm", nonce=d["nonce"])
    assert db.scalar("SELECT COUNT(*) FROM miniapp_runtime_audit") == 1
    assert not sup.is_running(bid)
