"""Voluntary tasks are isolated, bounded and only credited after provider verification."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from child.db import ChildDB
from child.money import MAX_MINOR
from child.piarflow import PiarFlowGate
from child.sponsor_rotation import SponsorOffer, SponsorRouter
from child.task_center import CHECK_TTL, REFRESH_TTL, TTL, Policy, TaskCenter, policy
from child.tgrass import TGrassGate
from creator.config import Config
from creator.db import DB
from creator.sponsor_tasks import STATE, build_app, check_path, task_center_allowed


class Clock:
    ts = 10000

    def __call__(self):
        return self.ts

    def advance(self, delta):
        self.ts += delta


def user(uid=100):
    return SimpleNamespace(id=uid, is_premium=False, language_code='ru', username=None)


def offer(oid=1, **fields):
    return {'offer_id': oid, 'link': f'https://t.me/channel{oid}', 'type': 'channel', 'channel_id': str(oid),
            'name': f'Channel {oid}', 'subscribed': False, 'price': 9.99} | fields


class Provider:
    def __init__(self):
        self.rows = [offer()]
        self.check_response = {'status': 'subscribed', 'is_fake': False}
        self.calls = []
        self.check_hook = None

    async def request(self, request):
        body = await request.json()
        self.calls.append((request.path, body))
        if request.path == '/check':
            if self.check_hook:
                self.check_hook()
            return web.json_response(self.check_response)
        return web.json_response({'status': 'not_ok' if self.rows else 'no_offers', 'offers': self.rows})

    def app(self):
        app = web.Application()
        app.router.add_post('/{path}', self.request)
        return app


@pytest.fixture
async def env(tmp_path):
    clock, api = Clock(), Provider()
    db = ChildDB(tmp_path / 'bot.db')
    for uid in (100, 101):
        db.upsert_user(uid, None, f'U{uid}', None)
    async with TestServer(api.app()) as server:
        gate = TGrassGate('test', db, str(server.make_url('')))
        router = SponsorRouter(db, {'tgrass': gate}, clock=clock)
        config = [Policy(25, 100)]
        tc = TaskCenter(gate, router, lambda: config[0], clock=clock)
        try:
            yield db, clock, api, gate, router, tc, config
        finally:
            await gate.close()
            db.conn.close()


@pytest.mark.parametrize('settings', [{}, {'tgrass_task_reward': 'NaN', 'tgrass_task_budget': 100},
    {'tgrass_task_reward': -1, 'tgrass_task_budget': 100}, {'tgrass_task_reward': 100, 'tgrass_task_budget': 1},
    {'tgrass_task_reward': 1, 'tgrass_task_budget': 10**20}, {'tgrass_task_reward': 1, 'tgrass_task_budget': True}])
def test_invalid_or_default_policy_disabled(settings):
    assert not policy(settings).enabled


async def test_real_wire_and_credit_once(env):
    db, _, api, _, _, tc, _ = env
    status, rows = await tc.fetch(user())
    assert status == 'offers' and rows[0]['reward'] == 25
    assert rows[0]['observed_price'] == '9.99'
    assert api.calls == [('/tasks', {'tg_user_id': 100, 'is_premium': False, 'lang': 'ru', 'offers_limit': 5})]
    assert await tc.check(user(101), 1) == ('missing', 0)
    assert await tc.check(user(), 1) == ('paid', 25)
    assert await tc.check(user(), 1) == ('paid', 0)
    assert db.user(100)['balance'] == 25 and db.user(101)['balance'] == 0
    assert db.scalar('SELECT COUNT(*) FROM tgrass_done') == 1
    assert tc.history(100)[0]['display_status'] == 'paid'
    assert not tc.history(101)
    assert api.calls[-1] == ('/check', {'tg_user_id': 100, 'offer_id': 1})


async def test_concurrent_budget_reservation_and_claim(env):
    db, _, api, _, _, tc, config = env
    api.rows = [offer(i) for i in range(1, 8)]
    config[0] = Policy(25, 50)
    result = await asyncio.gather(tc.fetch(user()), tc.fetch(user(101)))
    assert sum(len(rows) for _, rows in result) == 2
    assert tc.spent() == 50
    uid = 100 if result[0][1] else 101
    oid = tc.pending(uid)[0]['offer_id']
    claims = await asyncio.gather(*(tc.check(user(uid), oid) for _ in range(8)))
    assert sum(amount for _, amount in claims) == 25
    assert db.user(uid)['balance'] == 25 and tc.spent() == 50


async def test_snapshot_survives_policy_change_and_reopen(env):
    db, clock, _, gate, router, tc, config = env
    await tc.fetch(user())
    config[0] = Policy()
    reopened = TaskCenter(gate, router, lambda: config[0], clock=clock)
    assert (await reopened.fetch(user()))[1][0]['reward'] == 25
    assert await reopened.check(user(), 1) == ('paid', 25)
    assert db.user(100)['balance'] == 25
    assert await reopened.fetch(user()) == ('disabled', [])


@pytest.mark.parametrize('response,expected', [({'status': 'subscribed'}, 'error'),
    ({'status': 'subscribed', 'is_fake': 'false'}, 'error'), ({'status': 'subscribed', 'is_fake': True}, 'rejected'),
    ({'status': 'not_subscribed', 'is_fake': False}, 'pending'), ({'status': 'offer_expired'}, 'expired'),
    ({'status': 'user_not_found'}, 'error')])
async def test_no_reward_without_explicit_nonfake_confirmation(env, response, expected):
    db, _, api, _, _, tc, _ = env
    await tc.fetch(user())
    api.check_response = response
    assert await tc.check(user(), 1) == (expected, 0)
    assert db.user(100)['balance'] == 0
    assert db.scalar('SELECT COUNT(*) FROM tgrass_done WHERE fake=0') == 0


async def test_mandatory_history_and_cross_network_duplicates_not_rewarded(env):
    db, _, api, _, _, tc, _ = env
    pf = PiarFlowGate('fake', db)
    try:
        db.exec('INSERT INTO tgrass_shown(user_id,offer_id,shown_at,offer_link) VALUES(100,1,1,?)', 'https://t.me/channel1')
        db.exec('INSERT INTO pf_shown(user_id,link,shown_at) VALUES(100,?,1)', 'https://t.me/channel2')
        api.rows = [offer(1), offer(2), offer(3), offer(4, link='https://telegram.me/CHANNEL3'),
                    offer(5, channel_id='3'), offer(6, subscribed=True), offer(7, link='javascript:alert(1)')]
        assert [r['offer_id'] for r in (await tc.fetch(user()))[1]] == [3]
    finally:
        await pf.close()


async def test_pinned_gate_and_reset_prevent_voluntary_access(env):
    db, clock, api, _, router, tc, _ = env
    router._save(100, 'tgrass', active='tgrass', pending=(SponsorOffer(9, 'https://t.me/mandatory', 'Required'),),
                 expires=clock() + TTL)
    assert await tc.fetch(user()) == ('gate', [])
    assert not api.calls
    router._save(100, 'tgrass', passed=clock() + TTL)
    await tc.fetch(user())
    db.exec("INSERT INTO sponsor_gate_reset VALUES(100,'tgrass',?)", clock())
    assert await tc.check(user(), 1) == ('gate', 0)
    assert len(api.calls) == 1


async def test_expiry_releases_budget_but_never_reissues_same_offer(env):
    db, clock, api, _, _, tc, config = env
    config[0] = Policy(25, 25)
    await tc.fetch(user())
    assert await tc.fetch(user(101)) == ('budget', [])
    clock.advance(TTL)
    assert tc.spent() == 0
    assert await tc.check(user(), 1) == ('expired', 0)
    api.rows = [offer(1), offer(2)]
    assert [r['offer_id'] for r in (await tc.fetch(user()))[1]] == [2]
    assert db.user(100)['balance'] == 0


async def test_empty_and_check_throttles_are_persistent(env):
    _, clock, api, gate, router, tc, config = env
    api.rows = []
    assert await tc.fetch(user()) == ('empty', [])
    reopened = TaskCenter(gate, router, lambda: config[0], clock=clock)
    assert await reopened.fetch(user()) == ('cooldown', [])
    clock.advance(REFRESH_TTL)
    api.rows = [offer()]
    await reopened.fetch(user())
    api.check_response = {'status': 'not_subscribed'}
    assert await tc.check(user(), 1) == ('pending', 0)
    assert await reopened.check(user(), 1) == ('cooldown', 0)
    clock.advance(CHECK_TTL)
    api.check_response = {'status': 'subscribed', 'is_fake': False}
    assert await reopened.check(user(), 1) == ('paid', 25)
    assert '/reset_offers' not in [path for path, _ in api.calls]


async def test_credit_rolls_back_completion_and_balance_on_overflow(env):
    db, clock, _, _, _, tc, _ = env
    await tc.fetch(user())
    db.exec('UPDATE users SET balance=? WHERE id=100', MAX_MINOR)
    with pytest.raises(ValueError):
        await tc.check(user(), 1)
    assert db.user(100)['balance'] == MAX_MINOR
    assert db.scalar('SELECT COUNT(*) FROM tgrass_done') == 0
    assert tc.pending(100)[0]['status'] == 'pending'
    db.exec('UPDATE users SET balance=0 WHERE id=100')
    clock.advance(CHECK_TTL)
    assert await tc.check(user(), 1) == ('paid', 25)


@pytest.mark.parametrize('change', ['ban', 'revoke'])
async def test_midcheck_ban_or_revocation_cannot_credit(env, change):
    db, _, api, _, _, tc, _ = env
    await tc.fetch(user())
    if change == 'ban':
        api.check_hook = lambda: db.exec('UPDATE users SET banned=1 WHERE id=100')
    else:
        api.check_hook = lambda: db.exec('DELETE FROM tgrass_shown WHERE user_id=100 AND offer_id=1')
    assert (await tc.check(user(), 1))[1] == 0
    assert db.user(100)['balance'] == 0
    assert db.scalar('SELECT COUNT(*) FROM tgrass_done') == 0


class ProxyAPI:
    def __init__(self):
        self.calls = []

    async def request(self, method, path, auth, body):
        self.calls.append((method, path, auth, body))
        return {'status': 'no_offers', 'offers': []}

    async def close(self):
        pass


async def test_proxy_factory_only_and_narrow_allowlist(tmp_path):
    db = DB(tmp_path / 'creator.db')
    db.upsert_user(10, None, 'Owner')
    bid = db.materialize_draft(db.create_draft(10, 'starbot', '1:test', 'kid_bot', 'Kid'), 0)
    db.tgrass_apply(bid, 10, 0)
    db.tgrass_set(bid, status='approved', api_key='fixture', mode='factory')
    token = db.sponsor_proxy_token(bid)
    app = build_app(Config(data_dir=tmp_path), db)
    api = ProxyAPI()
    app[STATE].clients['tgrass'] = api
    headers = {'Authorization': f'Bearer {token}'}
    try:
        async with TestClient(TestServer(app)) as client:
            assert task_center_allowed(db, bid)
            assert (await client.post('/tgrass/tasks', json={'tg_user_id': 100}, headers=headers)).status == 200
            response = await client.post('/tgrass/task-check', json={'tg_user_id': 100, 'offer_id': 1}, headers=headers)
            assert response.status == 200
            assert api.calls[-1][1] == '/check'
            assert (await client.post('/tgrass/tasks', json={})).status == 404
            other = db.materialize_draft(db.create_draft(10, 'starbot', '2:test', 'other_bot', 'Other'), 0)
            db.tgrass_apply(other, 10, 0)
            db.tgrass_set(other, status='approved', api_key='fixture', mode='relay')
            assert not task_center_allowed(db, bid)
            assert (await client.post('/tgrass/tasks', json={}, headers=headers)).status == 403
            db.tgrass_set(other, status='disabled')
            assert task_center_allowed(db, bid)
            db.tgrass_set(bid, mode='relay')
            assert not task_center_allowed(db, bid)
            for path in ('tasks', 'task-check'):
                assert (await client.post(f'/tgrass/{path}', json={}, headers=headers)).status == 403
            assert (await client.post('/tgrass/offers', json={}, headers=headers)).status == 200
            assert check_path('tgrass', 'reset_offers')[1] == 403
            assert check_path('piarflow', 'tasks')[1] == 403
    finally:
        db.close()


async def test_existing_owner_completion_never_creates_duplicate_owner_credit(env):
    db, _, _, gate, _, tc, _ = env
    await tc.fetch(user())
    # The required gate may independently see the same offer ID from the upstream inventory.
    assert await gate._confirm(100, 1) == ('confirmed', False)
    assert await tc.check(user(), 1) == ('paid', 25)
    assert db.scalar('SELECT COUNT(*) FROM tgrass_done') == 1
    assert db.user(100)['balance'] == 25


async def test_durable_reservation_after_database_reopen(env, tmp_path):
    db, clock, _, gate, _, tc, config = env
    await tc.fetch(user())
    second_db = ChildDB(tmp_path / 'bot.db')
    second_gate = TGrassGate('test', second_db, gate.base_url)
    second_router = SponsorRouter(second_db, {'tgrass': second_gate}, clock=clock)
    second = TaskCenter(second_gate, second_router, lambda: config[0], clock=clock)
    try:
        assert second.pending(100)[0]['reward'] == 25
        results = await asyncio.gather(tc.check(user(), 1), second.check(user(), 1))
        assert sum(amount for _, amount in results) == 25
        assert db.user(100)['balance'] == 25
        assert db.scalar('SELECT COUNT(*) FROM tgrass_done') == 1
    finally:
        await second_gate.close()
        second_db.conn.close()
