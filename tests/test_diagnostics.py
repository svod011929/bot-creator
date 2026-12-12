"""Operational views and notification invariants without Telegram or provider accounts."""
from __future__ import annotations

import asyncio
import os
import socket
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from creator import boostly_tasks, mgram_tasks, sponsor_tasks
from creator import diagnostics as diag
from creator.config import Config
from creator.db import DB
from creator.ops_monitor import JOBS, OpsMonitor
from creator.piarflow import PiarFlowService
from creator.supervisor import Supervisor
from creator.tgrass import TGrassError, TGrassService

ROOT = 10
OTHER = 11
SECRET = "fixture_secret_not_for_diagnostics"


@pytest.fixture
def db(tmp_path):
    instance = DB(tmp_path / "creator.db")
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def cfg(tmp_path):
    return Config(data_dir=tmp_path, admin_ids={ROOT, OTHER})


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def job(monitor, name="runtime"):
    return next(row for row in monitor.snapshot() if row.key == name)


def seed(db, *, desired=0, status="stopped", deleted=0):
    with db.tx() as c:
        return c.execute("INSERT INTO bots(owner_id,template,token,desired,status,deleted,last_error,created_at) "
                         "VALUES(1,'clicker',?,?,?,?,?,100)", (SECRET, desired, status, deleted, SECRET)).lastrowid


@pytest.mark.parametrize("name", JOBS)
def test_job_unknown_idle_success_error_and_recovery(name):
    clock = Clock()
    monitor = OpsMonitor(clock)
    assert job(monitor, name).state == "unknown"
    with monitor.cycle(name) as tick:
        tick.idle = True
    assert job(monitor, name).state == "idle"
    assert job(monitor, name).success_age is None
    clock.now += 1
    with monitor.cycle(name):
        assert job(monitor, name).state == "busy"
    assert job(monitor, name).state == "ok"
    clock.now += 7
    with monitor.cycle(name):
        monitor.item_failed(name)
        monitor.item_failed(name)
    assert job(monitor, name).state == "error"
    assert job(monitor, name).failures == 2
    assert job(monitor, name).success_age == 7
    with monitor.cycle(name):
        pass
    assert job(monitor, name).state == "ok"
    assert job(monitor, name).failures == 0


@pytest.mark.parametrize("name", JOBS)
def test_stale_cycle_and_busy_threshold(name):
    clock = Clock()
    monitor = OpsMonitor(clock)
    limit = JOBS[name][1]
    with monitor.cycle(name):
        clock.now = limit - 1
        assert job(monitor, name).state == "busy"
        clock.now = limit
        assert job(monitor, name).state == "stale"
    assert job(monitor, name).state == "ok"
    clock.now += limit
    assert job(monitor, name).state == "stale"


def test_uncaught_failure_propagates_without_retaining_text():
    monitor = OpsMonitor()
    with pytest.raises(RuntimeError, match=SECRET), monitor.cycle("billing"):
        raise RuntimeError(SECRET)
    assert job(monitor, "billing").state == "error"
    assert SECRET not in repr(monitor.snapshot())


def test_failure_outside_cycle_or_other_job_is_ignored():
    monitor = OpsMonitor()
    monitor.item_failed("runtime")
    with monitor.cycle("runtime"):
        monitor.item_failed("billing")
        OpsMonitor().item_failed("runtime")
    assert job(monitor).state == "ok"
    assert job(monitor, "billing").state == "unknown"


async def test_manual_task_failure_does_not_pollute_periodic_cycle():
    monitor = OpsMonitor()
    ready = asyncio.Event()
    finish = asyncio.Event()

    async def periodic():
        with monitor.cycle("runtime"):
            ready.set()
            await finish.wait()
        await asyncio.sleep(3600)

    task = monitor.launch("runtime", periodic())
    try:
        await ready.wait()
        monitor.item_failed("runtime")
        finish.set()
        await asyncio.sleep(0)
        assert job(monitor).state == "ok"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert job(monitor).state == "stopped"
    assert job(monitor).failures == 0


async def test_named_job_exit_is_not_marked_healthy():
    monitor = OpsMonitor()

    async def short():
        with monitor.cycle("runtime"):
            pass

    task = monitor.launch("runtime", short())
    await task
    assert task.get_name() == "creator:runtime"
    assert job(monitor).state == "stopped"


async def test_duplicate_job_and_cancelled_cycle():
    monitor = OpsMonitor()
    ready = asyncio.Event()

    async def task_body():
        with monitor.cycle("runtime"):
            ready.set()
            await asyncio.sleep(3600)

    task = monitor.launch("runtime", task_body())
    try:
        await ready.wait()
        with pytest.raises(RuntimeError):
            monitor.launch("runtime", task_body())
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert job(monitor).state == "stopped"
    assert job(monitor).last_age is None and job(monitor).failures == 0


def test_provider_status_is_fixed_and_ages():
    clock = Clock()
    monitor = OpsMonitor(clock)
    assert monitor.provider("tgrass") is None
    monitor.provider_result("tgrass", "ok")
    clock.now += 10
    assert monitor.provider("tgrass").age == 10
    monitor.provider_result("tgrass", "error")
    assert monitor.provider("tgrass").outcome == "error"
    with pytest.raises(ValueError):
        monitor.provider_result(SECRET, "ok")
    with pytest.raises(ValueError):
        monitor.provider_result("tgrass", SECRET)
    assert SECRET not in repr(monitor._providers)


def test_fleet_discrepancies_read_only_and_deleted(db, cfg):
    a = seed(db, desired=1, status="running")
    b = seed(db, desired=1, status="running")
    c = seed(db, status="error")
    d = seed(db, desired=1, status="restarting")
    e = seed(db, desired=1, status="running", deleted=1)
    db.upsert_user(10, None, SECRET)
    db.upsert_user(11, None, SECRET)
    db.conn.execute("UPDATE users SET banned=1 WHERE id=11")
    sup = SimpleNamespace(live_bot_ids=lambda: {a, c, e, 100000})
    before = db.conn.total_changes
    result = diag.fleet(db, sup)
    assert (result.total, result.deleted, result.desired, result.live) == (4, 1, 3, 2)
    assert (result.users, result.banned, result.errors, result.restarting) == (2, 1, 1, 1)
    assert result.missing == (b, d)
    assert result.unexpected == (c, e, 100000)
    assert result.recorded_missing == (b,)
    assert result.recorded_running == 2
    assert db.conn.total_changes == before
    assert SECRET not in repr(result)


@pytest.mark.parametrize("shared", [False, True])
def test_supervisor_observation_respects_process_or_worker_liveness(db, cfg, shared):
    cfg.child_runtime = "shared" if shared else "process"
    sup = Supervisor(db, cfg)
    sup.children = {1: SimpleNamespace(proc=SimpleNamespace(returncode=None)),
                    2: SimpleNamespace(proc=SimpleNamespace(returncode=1))}
    sup._shared_running = {3, 4}
    sup._worker = SimpleNamespace(returncode=None)
    assert sup.live_bot_ids() == ({3, 4} if shared else {1})
    sup._worker.returncode = 1
    assert sup.live_bot_ids() == (set() if shared else {1})


@pytest.mark.parametrize("page,expected", [(-1, (0, (1, 2))), (1, (1, (3, 4))), (999, (2, (5,)))])
def test_id_page_clamps(page, expected):
    result = diag.id_page((1, 2, 3, 4, 5), page, 2)
    assert (result.page, result.ids) == expected
    assert result.pages == 3 and result.total == 5


def test_queue_counts_entire_backlog_and_safe_pagination(db):
    for i in range(125):
        db.enqueue_runtime(f"{SECRET}:{i}", i + 1, "start" if i % 2 else "sync")
    db.conn.execute("UPDATE bot_runtime_jobs SET created_at=100 WHERE completed_at IS NULL")
    db.runtime_complete(1)
    before = db.conn.total_changes
    queue = diag.runtime_queue(db, 1000)
    assert (queue.pending, queue.start, queue.sync, queue.oldest_age) == (124, 62, 62, 900)
    rows, page, pages, total = diag.pending_page(db, 999)
    assert (page, pages, total, len(rows)) == (15, 16, 124, 4)
    assert set(rows[0].keys()) == {"id", "bot_id", "action", "created_at"}
    assert SECRET not in repr([dict(r) for r in rows])
    assert db.conn.total_changes == before


def test_empty_and_future_queue(db):
    assert diag.runtime_queue(db, 10).oldest_age is None
    assert diag.pending_page(db, 99) == ([], 0, 1, 0)
    db.enqueue_runtime("future", 1, "sync")
    assert diag.runtime_queue(db, 10).oldest_age == 0


def test_socket_file_type_permissions_and_registration(tmp_path):
    path = tmp_path / "proxy.sock"
    assert diag.socket_state(path, False) == "unknown"
    assert diag.socket_state(path, True) == "missing"
    path.write_text(SECRET)
    os.chmod(path, 0o600)
    assert diag.socket_state(path, True) == "unsafe"
    path.unlink()
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
        os.chmod(path, 0o600)
        assert diag.socket_state(path, False) == "unverified"
        assert diag.socket_state(path, True) == "started"
        link = tmp_path / "link.sock"
        link.symlink_to(path)
        assert diag.socket_state(link, True) == "unsafe"
        os.chmod(path, 0o666)
        assert diag.socket_state(path, True) == "unsafe"


def test_integration_keys_and_counts_expose_only_status(db, cfg):
    cfg.tgrass_hub_api_key = SECRET
    cfg.mgram_hub_api_key = SECRET
    cfg.lavepay_api_key = SECRET
    monitor = OpsMonitor()
    bid = seed(db)
    db.tgrass_apply(bid, 1, 10)
    db.tgrass_set(bid, status="approved", api_key=SECRET)
    result = diag.providers(db, cfg, monitor)
    assert len(result) == 4
    assert result[0].keys == (("хаб", "set"), ("фабрика", "unset"))
    assert result[0].approved == 1
    assert result[2].keys[0] == ("хаб заданий", "set")
    assert all(r.observation is None for r in result)
    assert diag.key_state(cfg, "lavepay") == "set"
    assert SECRET not in repr(result)
    assert not (cfg.data_dir / "integration_keys").exists()


def test_corrupt_key_is_error_not_missing(cfg):
    directory = cfg.data_dir / "integration_keys"
    directory.mkdir()
    (directory / "mgram_hub.json").write_text("invalid json " + SECRET)
    assert diag.key_state(cfg, "mgram_hub") == "error"


@pytest.mark.parametrize("actor", [0, -100, 1, True, "10"])
def test_alerts_not_editable_by_other_users(db, cfg, actor):
    cfg.admin_ids.add(-100)
    with pytest.raises(PermissionError):
        diag.set_alerts(db, cfg, actor, True)
    assert not diag.alert_enabled(db)
    assert db.admin_actions_count() == 0


def test_alert_setting_is_idempotent_audited_and_persistent(db, cfg):
    assert not diag.alert_enabled(db)
    assert diag.set_alerts(db, cfg, ROOT, True)
    assert not diag.set_alerts(db, cfg, ROOT, True)
    assert diag.alert_enabled(db)
    second = DB(cfg.db_path)
    try:
        assert diag.alert_enabled(second)
        assert diag.set_alerts(second, cfg, OTHER, False)
        assert not diag.alert_enabled(db)
    finally:
        second.close()
    assert db.admin_actions_count() == 2
    assert [r["detail"] for r in db.admin_actions()] == ["disabled", "enabled"]


def test_alert_setting_rolls_back_if_audit_fails(db, cfg, monkeypatch):
    def fail(*args):
        raise RuntimeError("write failed")

    monkeypatch.setattr(db, "log_admin", fail)
    with pytest.raises(RuntimeError):
        diag.set_alerts(db, cfg, ROOT, True)
    assert not diag.alert_enabled(db)
    assert db.admin_actions_count() == 0


def test_issues_only_report_observed_failures(db, cfg):
    clock = Clock()
    monitor = OpsMonitor(clock)
    assert not diag.issues(monitor.snapshot(), diag.sockets(cfg, monitor), diag.runtime_queue(db))
    monitor.listener_started("mgram")
    with monitor.cycle("billing") as tick:
        tick.fail()
    db.enqueue_runtime(SECRET, 1, "start")
    db.conn.execute("UPDATE bot_runtime_jobs SET created_at=1")
    result = diag.issues(monitor.snapshot(), diag.sockets(cfg, monitor), diag.runtime_queue(db, 1000))
    assert set(result) == {"job:billing", "socket:mgram", "queue"}
    assert SECRET not in repr(result)


def test_alert_debounce_cooldown_recovery_and_revocation():
    tracker = diag.AlertTracker()
    current = {"queue": "queue", "job:runtime": "runtime"}
    assert tracker.candidates(current, {ROOT}, 0) == {}
    due = tracker.candidates(current, {ROOT}, 60)
    assert set(due[ROOT]) == set(current)
    tracker.attempted_send(ROOT, due[ROOT], 60, True)
    assert not tracker.candidates(current, {ROOT}, 120)
    assert not tracker.candidates(current, {ROOT}, 360)
    assert not tracker.candidates(current, {ROOT}, 60 + diag.ALERT_REPEAT - 1)
    assert ROOT in tracker.candidates(current, {ROOT}, 60 + diag.ALERT_REPEAT)
    assert not tracker.candidates({}, {ROOT}, 60 + diag.ALERT_REPEAT + 1)
    assert not tracker.sent
    assert not tracker.candidates(current, set(), 60 + diag.ALERT_REPEAT + 2)
    assert not tracker.attempted


def test_failed_send_retries_only_after_cooldown():
    tracker = diag.AlertTracker()
    current = {"queue": "queue"}
    tracker.candidates(current, {ROOT}, 0)
    due = tracker.candidates(current, {ROOT}, 60)
    tracker.attempted_send(ROOT, due[ROOT], 60, False)
    assert not tracker.sent
    assert not tracker.candidates(current, {ROOT}, 359)
    assert tracker.candidates(current, {ROOT}, 360) == {ROOT: ("queue",)}


async def test_actual_alert_pass_default_off_admin_only_and_no_secret(db, cfg):
    monitor = OpsMonitor()
    monitor.listener_started("mgram")
    ctx = SimpleNamespace(db=db, cfg=cfg, ops=monitor)
    cfg.admin_ids.add(-100123)
    db.upsert_user(500, None, SECRET)
    delivered = []

    async def notify(uid, text):
        delivered.append((uid, text))

    tracker = diag.AlertTracker()
    tracker = await diag.alert_once(ctx, notify, tracker, 0)
    tracker = await diag.alert_once(ctx, notify, tracker, 60)
    assert not delivered
    diag.set_alerts(db, cfg, ROOT, True)
    tracker = await diag.alert_once(ctx, notify, tracker, 120)
    assert not delivered
    cfg.admin_ids.remove(OTHER)
    tracker = await diag.alert_once(ctx, notify, tracker, 180)
    assert [uid for uid, _ in delivered] == [ROOT]
    assert "mgram" in delivered[0][1] and SECRET not in delivered[0][1]
    await diag.alert_once(ctx, notify, tracker, 240)
    assert len(delivered) == 1


@pytest.mark.parametrize("provider,service", [("tgrass", TGrassService), ("piarflow", PiarFlowService)])
def test_existing_sync_item_failure_marked_without_changing_return(db, cfg, provider, service, monkeypatch):
    bid = seed(db)
    if provider == "tgrass":
        db.tgrass_apply(bid, 1, 10)
        db.tgrass_set(bid, status="approved")
    else:
        db.pf_apply(bid, 1, 10)
        db.pf_set(bid, status="approved")
    monitor = OpsMonitor()
    obj = service(SimpleNamespace(db=db, cfg=cfg, ops=monitor), None)

    def fail(_):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(obj, "sync_bot", fail)
    with monitor.cycle(provider):
        assert obj.sync_all() == 0
    assert job(monitor, provider).state == "error"
    assert SECRET not in repr(monitor.snapshot())


async def test_sponsor_proxy_telemetry_only_for_authorized_real_request(db, cfg):
    bid = seed(db)
    db.tgrass_apply(bid, 1, 10)
    db.tgrass_set(bid, status="approved", api_key=SECRET)
    token = db.sponsor_proxy_token(bid)
    monitor = OpsMonitor()
    app = sponsor_tasks.build_app(cfg, db, monitor)
    state = app[sponsor_tasks.STATE]

    class Client:
        fail = False

        async def request(self, *args):
            if self.fail:
                raise TGrassError(SECRET, 401)
            return {"offers": [], "secret_fixture": SECRET}

        async def close(self):
            pass

    upstream = Client()
    state.clients["tgrass"] = upstream
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/tgrass/offers", json={})
        assert response.status == 404
        assert monitor.provider("tgrass") is None
        headers = {"Authorization": f"Bearer {token}"}
        response = await client.post("/tgrass/not_allowed", json={}, headers=headers)
        assert response.status == 403
        assert monitor.provider("tgrass") is None
        response = await client.post("/tgrass/offers", json={}, headers=headers)
        assert response.status == 200 and monitor.provider("tgrass").outcome == "ok"
        upstream.fail = True
        response = await client.post("/tgrass/offers", json={}, headers=headers)
        assert response.status == 502 and monitor.provider("tgrass").outcome == "error"
    assert SECRET not in repr(monitor._providers)


@pytest.mark.parametrize("raw,expected", [(({}, "ok"), "ok"), (({"ok": False}, "ok"), "error"),
                                          ((None, "timeout"), "error"), ((None, "not_configured"), None)])
async def test_mgram_transport_observation_does_not_change_return(raw, expected, monkeypatch):
    client = mgram_tasks.MgramTasksClient(SECRET)
    client.monitor = OpsMonitor()

    async def fake(*args):
        return raw

    monkeypatch.setattr(client, "_post_raw", fake)
    assert await client._post("/tasks", {}) == raw
    value = client.monitor.provider("mgram")
    assert (None if value is None else value.outcome) == expected


@pytest.mark.parametrize("result,state,observation", [({"ok": True}, "ok", "ok"),
    ({"ok": False, "reason": "not_configured"}, "idle", None), ({"ok": False, "reason": "timeout"}, "error", "error")])
async def test_boostly_cycle_distinguishes_not_configured_from_failure(db, cfg, monkeypatch, result, state, observation):
    monitor = OpsMonitor()

    async def poll(*args):
        return result

    monkeypatch.setattr(boostly_tasks, "poll_events_once", poll)
    task = monitor.launch("boostly", boostly_tasks.events_loop(cfg, db, monitor))
    try:
        await asyncio.sleep(0)
        assert job(monitor, "boostly").state == state
        value = monitor.provider("boostly")
        assert (value.outcome if value else None) == observation
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_shared_status_age_tracks_successful_replies_only(db, cfg, monkeypatch):
    cfg.child_runtime = "shared"
    sup = Supervisor(db, cfg)
    sup._worker = SimpleNamespace(returncode=None)
    clock = Clock()
    monkeypatch.setattr("creator.supervisor.time.monotonic", clock)
    reply = {"ok": True, "running": [1, 2]}

    async def command(_):
        return reply

    monkeypatch.setattr(sup, "_worker_cmd", command)
    assert sup.shared_status_age() is None
    await sup._sync_shared()
    assert sup.live_bot_ids() == {1, 2} and sup.shared_status_age() == 0
    clock.now = 12
    reply["ok"] = False
    await sup._sync_shared()
    assert sup.shared_status_age() == 12
    sup._worker.returncode = 1
    assert sup.shared_status_age() is None


def test_socket_wrong_owner_is_not_healthy(tmp_path, monkeypatch):
    path = tmp_path / "proxy.sock"
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
        os.chmod(path, 0o600)
        different_uid = os.geteuid() + 1
        monkeypatch.setattr(diag.os, "geteuid", lambda: different_uid)
        assert diag.socket_state(path, True) == "unsafe"
