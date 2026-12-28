"""Synthetic scalability, report admission, SQLite contention and restore-drill regressions."""
from __future__ import annotations

import asyncio
import gc
import json
import sqlite3
import threading
from contextlib import closing
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from creator import miniapp
from creator import miniapp_analytics as analytics
from creator.config import Config
from creator.db import DB
from creator.supervisor import Supervisor
from creator.tgrass import child_users_for_card
from deploy import backup
from tests import test_miniapp as fixtures


@pytest.fixture
def runtime(tmp_path):
    cfg = Config(data_dir=tmp_path, bot_token=fixtures.TOKEN, admin_ids={fixtures.ADMIN},
                 miniapp_url=fixtures.ORIGIN + miniapp.PATH)
    with closing(DB(cfg.db_path)) as db:
        for uid in (fixtures.UID, fixtures.OTHER, fixtures.ADMIN):
            db.upsert_user(uid, None, 'fixture')
        bid = fixtures.new_bot(db)
        yield cfg, db, bid


def test_indexes_and_fleet_projection(runtime):
    cfg, db, bid = runtime
    db.update_bot(bid, desired=1)
    db.enqueue_runtime('fixture-job', bid, 'start')
    db.change_balance(fixtures.UID, 12345, 'topup')
    queries = {
        'ix_runtime_jobs_bot_pending': 'SELECT * FROM bot_runtime_jobs WHERE completed_at IS NULL AND bot_id=1 '
                                       'ORDER BY id LIMIT 100',
        'ix_bots_desired_live': 'SELECT id FROM bots WHERE desired=1 AND deleted=0 ORDER BY id',
    }
    for index in queries:
        db.conn.execute(f'DROP INDEX {index}')
    with closing(DB(cfg.db_path)) as reopened:
        for index, query in queries.items():
            assert any(index in r['detail'] for r in reopened.all('EXPLAIN QUERY PLAN ' + query))
        assert [dict(r) for r in reopened.bots_to_run()] == [{'id': bid}]
        assert reopened.runtime_pending(bid)[0]['source_key'] == 'fixture-job'
        assert reopened.user(fixtures.UID)['balance'] == 12345
        assert reopened.scalar('PRAGMA quick_check') == 'ok'


def test_inactive_locks_do_not_accumulate(runtime):
    cfg, db, _ = runtime
    sup = Supervisor(db, cfg)
    for i in range(10_000):
        sup._bot_lock(i)
    gc.collect()
    assert len(sup._locks) == 0
    held = sup._bot_lock(1)
    assert sup._bot_lock(1) is held


async def test_bot_lock_keeps_waiters_serialized(runtime):
    cfg, db, bid = runtime
    sup = Supervisor(db, cfg)
    passed = []

    async def waiter():
        async with sup._bot_lock(bid):
            passed.append(1)

    async with sup._bot_lock(bid):
        task = asyncio.create_task(waiter())
        await asyncio.sleep(0)
        assert not passed
    await task
    assert passed == [1]


async def test_large_shared_status_reply(runtime):
    cfg, db, _ = runtime
    cfg.child_runtime = 'shared'
    sup = Supervisor(db, cfg)
    sup._worker = SimpleNamespace(returncode=None)
    ids = list(range(1, 20001))
    payload = (json.dumps({'ok': True, 'running': ids, 'exits': []}) + '\n').encode()
    assert len(payload) > 65536

    async def reply(reader, writer):
        assert json.loads(await reader.readline()) == {'cmd': 'status'}
        writer.write(payload)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    address = '\0bc6h3-' + str(id(sup))
    sup._worker_sock = address
    server = await asyncio.start_unix_server(reply, path=address)
    try:
        assert (await sup._worker_cmd({'cmd': 'status'}))['running'] == ids
    finally:
        server.close()
        await server.wait_closed()


async def test_report_pool_rejects_overload_and_holds_slot_on_cancel(monkeypatch):
    pool = analytics.ReportPool(limit=1)
    entered, finish = threading.Event(), threading.Event()

    def slow(_request):
        entered.set()
        assert finish.wait(5)
        return {'result': 1}

    monkeypatch.setattr(analytics, 'calculate_report', slow)
    task = asyncio.create_task(pool.run(None))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        with pytest.raises(analytics.ReportBusy):
            await pool.run(None)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(analytics.ReportBusy):
            await pool.run(None)
    finally:
        finish.set()
        await pool.close()
    assert not pool._active
    with pytest.raises(analytics.ReportBusy):
        await pool.run(None)


async def test_analytics_http_responsive_and_transfer_rechecked(runtime, monkeypatch):
    cfg, db, bid = runtime
    entered, finish = threading.Event(), threading.Event()
    both = threading.Barrier(2)
    orig = analytics.calculate_report
    loop_thread = threading.get_ident()

    def slow(request):
        assert threading.get_ident() != loop_thread
        both.wait(3)
        entered.set()
        assert finish.wait(5)
        return orig(request)

    async def gate(_uid):
        return True

    monkeypatch.setattr(analytics, 'calculate_report', slow)
    async with TestClient(TestServer(miniapp.make_app(db, cfg, gate))) as client:
        headers = {'Origin': fixtures.ORIGIN}
        signed = fixtures.signed()
        body = {'init_data': signed, 'bot_id': str(bid), 'period': '7'}
        tasks = [asyncio.create_task(client.post('/miniapp/analytics', json=body, headers=headers)) for _ in range(2)]
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            response = await asyncio.wait_for(client.post('/miniapp/analytics', json=body, headers=headers), 2)
            assert response.status == 429
            await response.read()
            response = await asyncio.wait_for(client.post('/miniapp/api', json={'init_data': signed, 'view': 'home'},
                                                         headers=headers), 2)
            assert response.status == 200
            await response.read()
            db.update_bot(bid, owner_id=fixtures.OTHER)
        finally:
            finish.set()
            results = await asyncio.gather(*tasks)
        assert [r.status for r in results] == [403, 403]
        for response in results:
            await response.read()


def test_card_count_fast_failure_under_lock(tmp_path):
    path = tmp_path / 'bot.db'
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute('CREATE TABLE users(id INTEGER PRIMARY KEY)')
        db.execute('INSERT INTO users VALUES(1)')
        assert child_users_for_card(tmp_path, timeout=0.1) == 1
        db.execute('BEGIN EXCLUSIVE')
        try:
            assert child_users_for_card(tmp_path, timeout=0.01) is None
        finally:
            db.execute('ROLLBACK')
        assert child_users_for_card(tmp_path, timeout=0.1) == 1


@pytest.fixture
def backup_fixture(tmp_path):
    data = tmp_path / 'data'
    child = data / 'bots' / '1'
    child.mkdir(parents=True)
    main = data / 'creator.db'
    with closing(sqlite3.connect(main)) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('CREATE TABLE wallet(balance INTEGER)')
        db.execute('INSERT INTO wallet VALUES(12345)')
        db.commit()
        with closing(sqlite3.connect(child / 'bot.db')) as c:
            c.execute('CREATE TABLE users(id INTEGER PRIMARY KEY)')
            c.execute('INSERT INTO users VALUES(9)')
            c.commit()
        (child / 'settings.json').write_text('{"hello":"fixture"}')
        yield data, tmp_path / 'backups', db


def test_hot_backup_restores_wal_rows_and_settings(backup_fixture, tmp_path):
    data, out, db = backup_fixture
    archive = backup.create_backup(data, out)
    assert archive.stat().st_mode & 0o777 == 0o600
    assert out.stat().st_mode & 0o777 == 0o700
    assert backup.verify_restore(archive) == 3
    restored = tmp_path / 'drill'
    restored.mkdir()
    assert backup.verify_archive(archive, restore_dir=restored) == 3
    with closing(sqlite3.connect(restored / 'data/creator.db')) as copy:
        assert copy.execute('SELECT balance FROM wallet').fetchone() == (12345,)
    assert (restored / 'data/bots/1/settings.json').read_text() == '{"hello":"fixture"}'
    db.execute('UPDATE wallet SET balance=20')
    db.commit()
    assert backup.verify_restore(archive) == 3
    assert db.execute('SELECT balance FROM wallet').fetchone() == (20,)
    assert not list(out.glob('.backup-*')) and not list(out.glob('.verify-*'))


def test_failed_backup_does_not_rotate_old_archives(backup_fixture, monkeypatch):
    data, out, _ = backup_fixture
    first = backup.create_backup(data, out, keep=1)

    def fail(_src, _dst):
        raise backup.BackupError('fixture failure')

    monkeypatch.setattr(backup, 'copy_db', fail)
    with pytest.raises(backup.BackupError):
        backup.create_backup(data, out, keep=1)
    assert list(out.glob('*.tar.gz')) == [first]
    assert backup.verify_restore(first) == 3
    assert not list(out.glob('.backup-*'))


def test_backup_rotation_only_after_verified_publication(backup_fixture):
    data, out, _ = backup_fixture
    first = backup.create_backup(data, out, keep=1)
    second = backup.create_backup(data, out, keep=1)
    assert first != second and not first.exists() and second.exists()
    assert backup.verify_restore(second) == 3


def test_backup_lock_rejects_concurrent_run(backup_fixture):
    data, out, _ = backup_fixture
    out.mkdir()
    with backup.exclusive(out), pytest.raises(BlockingIOError):
        backup.create_backup(data, out)
    assert not list(out.glob('*.tar.gz'))


@pytest.mark.parametrize('bad_name', ['../escape.db', '/data/creator.db', 'data/../evil.db', 'data/bots/1/config.json'])
def test_backup_rejects_unsafe_paths(bad_name):
    with pytest.raises(backup.BackupError):
        backup.safe_member(bad_name)


def test_backup_rejects_symlink_source(backup_fixture):
    data, out, _ = backup_fixture
    (data / 'symlink.db').symlink_to(data / 'creator.db')
    with pytest.raises(backup.BackupError):
        backup.create_backup(data, out)
    assert not list(out.glob('*.tar.gz'))


def test_restore_rejects_truncated_gzip(backup_fixture, tmp_path):
    data, out, _ = backup_fixture
    archive = backup.create_backup(data, out)
    damaged = tmp_path / 'truncated.tar.gz'
    damaged.write_bytes(archive.read_bytes()[:-6])
    with pytest.raises((EOFError, OSError, backup.BackupError)):
        backup.verify_restore(damaged)


async def test_independent_analytics_snapshot_does_not_block_writer(runtime):
    cfg, db, _ = runtime
    entered, finish = threading.Event(), threading.Event()
    db.change_balance(fixtures.UID, 100, 'topup')

    def reader():
        with analytics.snapshot(cfg.db_path) as c:
            before = c.execute('SELECT balance FROM users WHERE id=?', (fixtures.UID,)).fetchone()[0]
            entered.set()
            assert finish.wait(3)
            after = c.execute('SELECT balance FROM users WHERE id=?', (fixtures.UID,)).fetchone()[0]
            return before, after

    task = asyncio.create_task(asyncio.to_thread(reader))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        db.change_balance(fixtures.UID, 23, 'topup')
    finally:
        finish.set()
    assert await task == (100, 100)
    assert db.user(fixtures.UID)['balance'] == 123
