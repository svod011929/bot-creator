"""Admin-only scoped runtime commands; real SQLite, HTTP and supervisor locks."""
from __future__ import annotations

import asyncio
import json
import sys
import time
from contextlib import closing
from dataclasses import replace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from creator import miniapp, miniapp_admin_runtime, miniapp_runtime, miniapp_views
from creator.config import Config
from creator.db import DB, RuntimeBusy
from creator.supervisor import Supervisor
from tests import test_miniapp as fixtures

ADMIN, UID, OTHER = fixtures.ADMIN, fixtures.UID, fixtures.OTHER


@pytest.fixture
def setup(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path, bot_token=fixtures.TOKEN, admin_ids={ADMIN},
                 miniapp_url=fixtures.ORIGIN + miniapp.PATH, miniapp_port=8098)
    with closing(DB(cfg.db_path)) as db:
        for uid in (ADMIN, UID, OTHER):
            db.upsert_user(uid, None, 'Fixture')
        bids = [fixtures.new_bot(db, uid=uid, username=f'bot_{i}') for i, uid in enumerate((UID, OTHER, UID))]
        for bid in bids:
            db.update_bot(bid, hosting_balance=4500, desired=0, status='stopped')
        sup = Supervisor(db, cfg, cmd=[sys.executable, '-c', 'import time; time.sleep(120)'])

        def write_files(bid):
            path = sup.bot_dir(bid)
            path.mkdir(parents=True, exist_ok=True)
            return path

        monkeypatch.setattr(sup, 'write_files', write_files)
        yield db, cfg, bids, sup, miniapp_admin_runtime.Manager(sup)


async def call(setup, op, *, uid=ADMIN, session='session', **fields):
    db, cfg, _, _, manager = setup
    return await manager.handle(db, cfg, uid, {'op': op, **fields}, session)


async def preview(setup, action='start', bids=None, **fields):
    return await call(setup, 'preview', bot_ids=[str(b) for b in (bids or setup[2][:1])], action=action, **fields)


async def test_card_admin_only_no_secrets_and_owner_filter(setup):
    db, cfg, bids, _, _ = setup
    bid = bids[0]
    db.update_bot(bid, last_error='fixture-secret-error')
    card = await call(setup, 'inspect', bot_id=str(bid))
    assert card['owner_id'] == str(UID) and card['users'] is None and card['live'] is False
    assert 'fixture-private' not in json.dumps(card) and 'fixture-secret' not in json.dumps(card)
    for actor in (UID, OTHER):
        with pytest.raises(miniapp_views.AccessDenied):
            await call(setup, 'inspect', uid=actor, bot_id=str(bid))
        with pytest.raises(miniapp_views.AccessDenied):
            await preview(setup, uid=actor)
    body = {'view': 'admin_bots', 'owner_id': str(UID)}
    assert {r['id'] for r in miniapp_views.project(db, cfg, ADMIN, body)['data']['items']} == {str(bids[0]), str(bids[2])}
    with pytest.raises(miniapp_views.AccessDenied):
        miniapp_views.project(db, cfg, UID, body)
    with pytest.raises(miniapp_views.InvalidRequest):
        miniapp_views.project(db, cfg, ADMIN, {'view': 'bots', 'owner_id': str(OTHER)})


async def test_real_lifecycle_and_separate_audit(setup):
    db, _, bids, sup, manager = setup
    bid = bids[0]
    before = db.user(UID)['balance'], db.bot(bid)['hosting_balance'], db.scalar('SELECT COUNT(*) FROM transactions')
    try:
        for action in ('start', 'restart', 'stop'):
            manager.last_attempt.clear()
            d = await preview(setup, action)
            assert d['items'][0]['owner_id'] == str(UID)
            result = await call(setup, 'confirm', nonce=d['nonce'])
            assert result == {'complete': True, 'items': [{'id': str(bid), 'result': 'processed'}]}
            assert sup.is_running(bid) is (action != 'stop')
            with pytest.raises(miniapp_runtime.Conflict):
                await call(setup, 'confirm', nonce=d['nonce'])
        assert before == (db.user(UID)['balance'], db.bot(bid)['hosting_balance'], db.scalar('SELECT COUNT(*) FROM transactions'))
        rows = db.all('SELECT actor,owner_id,action,result FROM miniapp_admin_runtime_audit ORDER BY id')
        assert [(r['actor'], r['owner_id'], r['action'], r['result']) for r in rows] == [
            (ADMIN, UID, action, 'processed') for action in ('start', 'restart', 'stop')]
        assert db.scalar('SELECT COUNT(*) FROM miniapp_runtime_audit') == 0
        assert len((await call(setup, 'inspect', bot_id=str(bid)))['history']) == 3
    finally:
        await sup.shutdown()


@pytest.mark.parametrize('change', ['transfer', 'deleted', 'sale', 'token', 'balance', 'status', 'vip', 'banned', 'jobs', 'role'])
async def test_stale_confirm_never_acts(setup, change):
    db, cfg, bids, sup, _ = setup
    bid = bids[0]
    d = await preview(setup)
    if change == 'transfer':
        db.transfer_bot(bid, OTHER)
    elif change == 'deleted':
        db.delete_bot(bid)
    elif change == 'banned':
        db.set_banned(UID, True)
    elif change == 'jobs':
        db.conn.execute("INSERT INTO bot_runtime_jobs(source_key,bot_id,action,created_at) VALUES('test',?,'start',1)", (bid,))
    elif change == 'role':
        cfg.admin_ids = set()
    else:
        changes = {'sale': {'sale_price': 1}, 'token': {'token': 'changed'}, 'balance': {'hosting_balance': 1},
                   'status': {'status': 'error'}, 'vip': {'vip': 1}}
        db.update_bot(bid, **changes[change])
    with pytest.raises((miniapp_runtime.Conflict, miniapp_views.AccessDenied)):
        await call(setup, 'confirm', nonce=d['nonce'])
    assert not sup.is_running(bid) and db.scalar('SELECT COUNT(*) FROM miniapp_admin_runtime_audit') == 0


async def test_session_cancel_expiry_and_limits(setup):
    _, _, bids, _, manager = setup
    d = await preview(setup)
    with pytest.raises(miniapp_runtime.Conflict):
        await call(setup, 'confirm', session='other', nonce=d['nonce'])
    assert await call(setup, 'cancel', nonce=d['nonce']) == {'cancelled': True}
    with pytest.raises(miniapp_runtime.Conflict):
        await call(setup, 'confirm', nonce=d['nonce'])
    d = await preview(setup)
    manager.pending[ADMIN] = replace(manager.pending[ADMIN], expires=time.monotonic() - 1)
    with pytest.raises(miniapp_runtime.Conflict):
        await call(setup, 'confirm', nonce=d['nonce'])
    for ids, action in [([], 'restart'), ([str(bids[0])]*2, 'restart'), ([str(bids[0])]*9, 'restart'),
                        ([str(b) for b in bids], 'stop'), ([1], 'start'), (['1'], 'delete')]:
        with pytest.raises(miniapp_views.InvalidRequest):
            await call(setup, 'preview', bot_ids=ids, action=action)


async def test_batch_preflight_and_partial_results(setup, monkeypatch):
    db, _, bids, sup, manager = setup
    for bid in bids:
        db.update_bot(bid, desired=1, status='running')
    d = await preview(setup, 'restart', bids)
    db.update_bot(bids[-1], sale_price=100)
    with pytest.raises(miniapp_runtime.Conflict):
        await call(setup, 'confirm', nonce=d['nonce'])
    assert db.scalar('SELECT COUNT(*) FROM miniapp_admin_runtime_audit') == 0
    db.update_bot(bids[-1], sale_price=None)
    actions = []

    async def simulated(bid, action, guard):
        with guard():
            actions.append((bid, action))
            return bid == bids[0]

    monkeypatch.setattr(sup, 'web_action', simulated)
    manager.last_attempt.clear()
    d = await preview(setup, 'restart', bids)
    result = await call(setup, 'confirm', nonce=d['nonce'])
    assert not result['complete']
    assert [r['result'] for r in result['items']] == ['processed', 'unknown', 'skipped']
    assert actions == [(bids[0], 'restart'), (bids[1], 'restart')]
    assert db.scalar('SELECT COUNT(*) FROM miniapp_admin_runtime_audit') == 2


async def test_recheck_between_batch_items(setup, monkeypatch):
    db, _, bids, sup, _ = setup
    for bid in bids:
        db.update_bot(bid, desired=1, status='running')
    actions = []

    async def simulated(bid, action, guard):
        with guard():
            actions.append(bid)
            db.transfer_bot(bids[1], UID)
            return True

    monkeypatch.setattr(sup, 'web_action', simulated)
    d = await preview(setup, 'restart', bids)
    result = await call(setup, 'confirm', nonce=d['nonce'])
    assert actions == [bids[0]]
    assert [r['result'] for r in result['items']] == ['processed', 'skipped', 'skipped']


async def test_audit_failure_and_busy_pin(setup, monkeypatch):
    db, _, bids, sup, manager = setup
    bid = bids[0]
    db.conn.execute("CREATE TEMP TRIGGER fail_admin_runtime BEFORE INSERT ON miniapp_admin_runtime_audit "
                    "BEGIN SELECT RAISE(ABORT,'fixture'); END")
    d = await preview(setup)
    assert (await call(setup, 'confirm', nonce=d['nonce']))['items'][0]['result'] == 'skipped'
    assert not sup.is_running(bid)
    db.conn.execute('DROP TRIGGER fail_admin_runtime')
    manager.last_attempt.clear()
    entered, finish = asyncio.Event(), asyncio.Event()
    original = sup._start

    async def delayed(*args, **kwargs):
        entered.set()
        await finish.wait()
        await original(*args, **kwargs)

    monkeypatch.setattr(sup, '_start', delayed)
    d = await preview(setup)
    task = asyncio.create_task(call(setup, 'confirm', nonce=d['nonce']))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert not db.conn.in_transaction
        with pytest.raises(RuntimeBusy):
            db.transfer_bot(bid, OTHER)
        with pytest.raises(RuntimeBusy):
            db.delete_bot(bid)
        finish.set()
        assert (await task)['complete']
    finally:
        finish.set()
        await asyncio.gather(task, return_exceptions=True)
        await sup.shutdown()


async def test_real_http_auth_and_revoked_role(setup):
    db, cfg, bids, sup, _ = setup

    async def gate(_uid):
        return True

    async with TestClient(TestServer(miniapp.make_app(db, cfg, gate, supervisor=sup))) as client:
        sign = fixtures.session_signer()

        async def post(body, uid=ADMIN, origin=fixtures.ORIGIN):
            return await client.post('/miniapp/admin-runtime', json={'init_data': sign(uid), **body},
                                     headers={'Origin': origin})

        body = {'op': 'inspect', 'bot_id': str(bids[0])}
        assert (await post(body, UID)).status == 403
        assert (await post(body, origin='https://other.test')).status == 403
        assert (await post(body)).status == 200
        d = await (await post({'op': 'preview', 'bot_ids': [str(bids[0])], 'action': 'start'})).json()
        cfg.admin_ids = set()
        assert (await post({'op': 'confirm', 'nonce': d['nonce']})).status == 403
        assert not sup.is_running(bids[0])


async def test_worker_uncertainty_never_retries(setup, monkeypatch):
    db, _, bids, sup, _ = setup
    bid = bids[0]
    sup.shared = True
    commands = []

    async def lost(payload):
        commands.append(payload['cmd'])
        raise TimeoutError('private fixture')

    monkeypatch.setattr(sup, '_worker_cmd', lost)
    d = await preview(setup)
    assert (await call(setup, 'confirm', nonce=d['nonce']))['items'][0]['result'] == 'unknown'
    assert commands == ['start'] and db.runtime_uncertain(bid)
    card = await call(setup, 'inspect', bot_id=str(bid))
    assert not any(o['enabled'] for o in card['options'])
    with pytest.raises(miniapp_runtime.Conflict):
        await preview(setup, 'restart')
    assert db.scalar('SELECT result FROM miniapp_admin_runtime_audit') == 'unknown'


def test_additive_schema_preserves_data(setup):
    db, cfg, bids, _, _ = setup
    db.change_balance(UID, 123, 'admin', 'fixture')
    db.conn.execute('DROP TABLE miniapp_admin_runtime_audit')
    with closing(DB(cfg.db_path)) as reopened:
        assert reopened.user(UID)['balance'] == 123 and reopened.bot(bids[0])['hosting_balance'] == 4500
        assert reopened.scalar('SELECT COUNT(*) FROM miniapp_admin_runtime_audit') == 0


async def test_selection_excludes_blocked_sale_and_unfunded(setup):
    db, cfg, bids, _, _ = setup
    for bid in bids:
        db.update_bot(bid, status='running', desired=1)
    db.update_bot(bids[1], sale_price=1)
    db.update_bot(bids[2], hosting_balance=0)
    data = miniapp_views.project(db, cfg, ADMIN, {'view': 'admin_bots'})['data']
    assert {r['id'] for r in data['items'] if r['selectable']} == {str(bids[0])}
    db.set_banned(UID, True)
    data = miniapp_views.project(db, cfg, ADMIN, {'view': 'admin_bots'})['data']
    assert not any(r['selectable'] for r in data['items'])
