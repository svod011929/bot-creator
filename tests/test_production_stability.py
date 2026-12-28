"""Production safety checks on synthetic SQLite and a loopback-only HTTP fixture."""
from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from creator import miniapp, miniapp_views
from creator.config import Config
from creator.db import DB
from deploy import update_release as updater
from tests.test_miniapp import ADMIN, ORIGIN, TOKEN, UID


@pytest.fixture
def database(tmp_path):
    with closing(DB(tmp_path / 'creator.db')) as db:
        db.upsert_user(UID, 'fixture', 'Fixture')
        db.upsert_user(ADMIN, 'admin', 'Admin')
        yield db


def test_read_snapshot_does_not_reserve_writer_and_is_consistent(database):
    db = database
    db.change_balance(UID, 100, 'topup')
    with closing(sqlite3.connect(db.path, isolation_level=None, timeout=.1)) as writer:
        with db.read_snapshot():
            assert db.user(UID)['balance'] == 100
            writer.execute('BEGIN IMMEDIATE')
            writer.execute('UPDATE users SET balance=200 WHERE id=?', (UID,))
            writer.execute('COMMIT')
            with db.read_snapshot():
                assert db.user(UID)['balance'] == 100
                assert db.scalar('PRAGMA query_only') == 1
            assert db.scalar('PRAGMA query_only') == 1
        assert db.user(UID)['balance'] == 200
    assert db.scalar('PRAGMA query_only') == 0 and not db.conn.in_transaction


def test_read_snapshot_rejects_mutation_and_restores_connection(database):
    db = database
    with pytest.raises(sqlite3.OperationalError, match='readonly'):
        with db.read_snapshot():
            db.conn.execute('UPDATE users SET balance=500 WHERE id=?', (UID,))
    assert not db.conn.in_transaction and db.scalar('PRAGMA query_only') == 0
    assert db.user(UID)['balance'] == 0
    db.change_balance(UID, 25, 'topup')
    assert db.user(UID)['balance'] == 25


def test_nested_read_does_not_commit_outer_transaction(database):
    db = database
    with pytest.raises(RuntimeError, match='fixture rollback'):
        with db.tx() as c:
            c.execute('UPDATE users SET balance=17 WHERE id=?', (UID,))
            with db.read_snapshot():
                assert db.user(UID)['balance'] == 17
            assert db.conn.in_transaction
            assert db.scalar('PRAGMA query_only') == 0
            raise RuntimeError('fixture rollback')
    assert db.user(UID)['balance'] == 0


@pytest.mark.parametrize('view', list(miniapp_views.FIELDS))
def test_all_projections_use_read_snapshot_and_restore_connection(database, view):
    db = database
    cfg = Config(admin_ids={ADMIN})
    changes = db.conn.total_changes
    result = miniapp_views.project(db, cfg, ADMIN, {'view': view})
    assert result['view'] == view
    assert db.conn.total_changes == changes
    assert not db.conn.in_transaction and db.scalar('PRAGMA query_only') == 0


REPORT_INDEXES = {
    'ix_payments_report_date': 'SELECT charge_id FROM payments WHERE created_at>=1 AND created_at<10 '
                               'ORDER BY created_at DESC,charge_id DESC LIMIT 12',
    'ix_payment_jobs_received_date': "SELECT local_id FROM payment_jobs WHERE status='received' "
                                     'ORDER BY received_at DESC,local_id DESC LIMIT 12',
    'ix_payment_jobs_applied_date': "SELECT local_id FROM payment_jobs WHERE status='applied' AND applied_at>=1 "
                                    'AND applied_at<10 ORDER BY applied_at DESC,local_id DESC LIMIT 12',
    'ix_withdrawal_report_date': 'SELECT id FROM withdrawal_requests WHERE created_at>=1 AND created_at<10 '
                                 'ORDER BY created_at DESC,id DESC LIMIT 12',
    'ix_withdrawal_status_date': "SELECT id FROM withdrawal_requests WHERE status='pending' "
                                 'ORDER BY created_at DESC,id DESC LIMIT 12',
}


def test_report_indexes_additive_and_reopen_preserves_financial_rows(database):
    db = database
    db.change_balance(UID, 12345, 'topup')
    db.register_payment('fixture-payment', UID, 100, 'fixture')
    for name in REPORT_INDEXES:
        db.conn.execute(f'DROP INDEX {name}')
    with closing(DB(db.path)) as reopened:
        assert reopened.user(UID)['balance'] == 12345
        assert reopened.scalar("SELECT amount FROM payments WHERE charge_id='fixture-payment'") == 100
        for name, query in REPORT_INDEXES.items():
            plan = reopened.all('EXPLAIN QUERY PLAN ' + query)
            assert any(name in r['detail'] for r in plan), (name, [r['detail'] for r in plan])
    with closing(DB(db.path)) as reopened:
        assert reopened.scalar("SELECT COUNT(*) FROM payments WHERE charge_id='fixture-payment'") == 1
        assert reopened.scalar('PRAGMA quick_check') == 'ok'


@pytest.mark.parametrize('fault', [None, 'css', 'js', 'redirect', 'auth', 'auth_format', 'missing_header', 'missing_api_header'])
async def test_release_health_checks_real_routes(database, monkeypatch, fault):
    cfg = Config(bot_token=TOKEN, admin_ids={ADMIN}, miniapp_url=ORIGIN + miniapp.PATH, miniapp_port=8098)
    monkeypatch.setattr(updater, 'APP', Path(__file__).resolve().parents[1])
    monkeypatch.setattr(updater, 'MINIAPP_URL', cfg.miniapp_url)
    calls = []

    async def gate(_uid):
        raise AssertionError('Health probe must never invoke a Telegram membership lookup')

    @web.middleware
    async def inject(request, handler):
        calls.append((request.method, request.path))
        if fault == 'css' and request.path.endswith('/style.css'):
            return web.Response(text='corrupt asset', content_type='text/css')
        if fault == 'js' and request.path.endswith('/app.js'):
            return web.Response(body=(miniapp.ASSETS / 'app.js').read_bytes(), content_type='text/html')
        if fault == 'redirect' and request.path == miniapp.PATH:
            raise web.HTTPFound(miniapp.PATH + 'index.html')
        if fault == 'auth' and request.path.endswith('/admin-runtime'):
            return web.json_response({'result': 'fixture'})
        if fault == 'auth_format' and request.path.endswith('/manage'):
            return web.Response(text='not a JSON error', status=401)
        response = await handler(request)
        if fault == 'missing_header' and request.path == miniapp.PATH:
            response.headers.pop('Content-Security-Policy', None)
        if fault == 'missing_api_header' and request.path.endswith('/manage'):
            response.headers.pop('Cache-Control', None)
        return response

    app = miniapp.make_app(database, cfg, gate)
    app.middlewares.insert(0, inject)
    changes = database.conn.total_changes
    async with TestServer(app) as server:
        url = str(server.make_url(miniapp.PATH))
        assert await asyncio.to_thread(updater.miniapp_probe, url, updater.RELEASE) is (fault is None)
    assert database.conn.total_changes == changes
    if fault is None:
        assert calls == [('GET', miniapp.PATH), ('GET', miniapp.PATH + 'app.js'), ('GET', miniapp.PATH + 'style.css'),
                         *[('POST', miniapp.PATH + route) for route in
                           ('api', 'manage', 'runtime', 'admin-runtime', 'design', 'analytics')]]
