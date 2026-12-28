"""Rotation invariants, exercising real provider adapters with offline wire fixtures."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from child.db import ChildDB
from child.piarflow import PiarFlowGate
from child.sponsor_rotation import (
    BATCH_TTL,
    EMPTY_TTL,
    ERROR_TTL,
    MAX_SPONSORS,
    PASS_TTL,
    BatchResult,
    SponsorOffer,
    SponsorRouter,
    link_identity,
    select_offers,
)
from child.tgrass import TGrassGate


class Clock:
    def __init__(self):
        self.now = 10000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def user(uid=100):
    return SimpleNamespace(id=uid, is_premium=False, language_code='ru', username=None)


def offer(name):
    link = f'https://t.me/{name}'
    return SponsorOffer(1 if name == 'tg' else link, link, name)


class Network:
    def __init__(self, name):
        self.items = (offer(name),)
        self.fetch = BatchResult('offers', self.items)
        self.verify = BatchResult('offers', self.items)
        self.calls = []

    async def rotation_fetch(self, u, limit):
        assert limit == MAX_SPONSORS
        self.calls.append(('fetch', u.id))
        await asyncio.sleep(0)
        return self.fetch

    async def rotation_verify(self, u, pending):
        self.calls.append(('verify', u.id, pending))
        await asyncio.sleep(0)
        return self.verify


@pytest.fixture
def router_env(tmp_path):
    db = ChildDB(tmp_path / 'bot.db')
    clock = Clock()
    tg, pf = Network('tg'), Network('pf')
    gates = {'tgrass': tg, 'piarflow': pf}
    router = SponsorRouter(db, gates, clock=clock)
    yield db, clock, tg, pf, router
    db.conn.close()


async def test_alternates_only_after_completed_pass(router_env):
    _, clock, tg, pf, router = router_env
    u = user()
    assert (await router.route(u)).provider == 'tgrass'
    assert not pf.calls
    tg.verify = BatchResult('complete')
    assert await router.route(u, callback_provider='tgrass') is None
    n = len(tg.calls)
    assert await router.route(u, callback_provider='tgrass') is None
    assert await router.route(u) is None
    assert len(tg.calls) == n and not pf.calls
    clock.advance(PASS_TTL)
    assert (await router.route(u)).provider == 'piarflow'
    pf.verify = BatchResult('complete')
    assert await router.route(u) is None
    clock.advance(PASS_TTL)
    assert (await router.route(u)).provider == 'tgrass'


async def test_first_provider_distributed_between_users(router_env):
    _, _, tg, pf, router = router_env
    assert (await router.route(user(100))).provider == 'tgrass'
    assert (await router.route(user(101))).provider == 'piarflow'
    assert tg.calls == [('fetch', 100)]
    assert pf.calls == [('fetch', 101)]


@pytest.mark.parametrize('status', ['empty', 'error'])
async def test_fallback_when_first_cannot_show(router_env, status):
    _, _, tg, pf, router = router_env
    tg.fetch = BatchResult(status, unavailable=status == 'error')
    assert (await router.route(user())).provider == 'piarflow'
    assert len(tg.calls) == len(pf.calls) == 1
    assert (await router.route(user(), callback_provider='tgrass')).provider == 'piarflow'
    assert len(tg.calls) == len(pf.calls) == 1


async def test_empty_cooldown_and_retry(router_env):
    _, clock, tg, pf, router = router_env
    tg.fetch = pf.fetch = BatchResult('empty')
    assert await router.route(user()) is None
    assert await router.route(user(), callback_provider='tgrass') is None
    assert len(tg.calls) == len(pf.calls) == 1
    clock.advance(EMPTY_TTL)
    pf.fetch = BatchResult('offers', pf.items)
    assert (await router.route(user())).provider == 'piarflow'


async def test_outage_backoff_scoped_to_network_and_bot(router_env):
    _, clock, tg, pf, router = router_env
    tg.fetch = BatchResult('error', unavailable=True)
    assert (await router.route(user(100))).provider == 'piarflow'
    assert (await router.route(user(102))).provider == 'piarflow'
    assert len(tg.calls) == 1
    tg.fetch = BatchResult('offers', tg.items)
    clock.advance(31)
    assert (await router.route(user(104))).provider == 'tgrass'


async def test_active_batch_persists_across_restart(router_env):
    db, clock, tg, pf, router = router_env
    first = await router.route(user())
    new_router = SponsorRouter(db, {'tgrass': tg, 'piarflow': pf}, clock=clock)
    assert await new_router.route(user(), callback_provider='piarflow') == first
    assert len(tg.calls) == 1 and not pf.calls
    assert await new_router.route(user(), callback_provider='tgrass') == first
    assert tg.calls[-1] == ('verify', 100, first.offers)


async def test_both_down_preserve_pending_and_resume(router_env):
    db, clock, tg, pf, router = router_env
    first = await router.route(user())
    tg.verify = BatchResult('error', unavailable=True)
    pf.fetch = BatchResult('error', unavailable=True)
    assert await router.route(user()) is None
    assert db.one('SELECT active_provider FROM sponsor_rotation WHERE user_id=100')[0] == 'tgrass'
    calls = len(tg.calls) + len(pf.calls)
    assert await router.route(user(), callback_provider='tgrass') is None
    assert len(tg.calls) + len(pf.calls) == calls
    clock.advance(ERROR_TTL)
    tg.verify = BatchResult('offers', tg.items)
    assert await router.route(user()) == first


async def test_active_unavailable_switches_without_marking_complete(router_env):
    _, _, tg, pf, router = router_env
    assert (await router.route(user())).provider == 'tgrass'
    tg.verify = BatchResult('error', unavailable=True)
    assert (await router.route(user(), callback_provider='tgrass')).provider == 'piarflow'
    assert pf.calls == [('fetch', 100)]


async def test_expired_batch_can_switch_without_verification(router_env):
    _, clock, tg, pf, router = router_env
    await router.route(user())
    clock.advance(BATCH_TTL)
    assert (await router.route(user())).provider == 'piarflow'
    assert tg.calls == [('fetch', 100)]


async def test_reset_bypasses_success_cache_and_is_consumed_only_on_valid_fetch(router_env):
    db, clock, tg, pf, router = router_env
    await router.route(user())
    tg.verify = BatchResult('complete')
    assert await router.route(user()) is None
    db.exec('INSERT INTO sponsor_gate_reset VALUES(?,?,?)', 100, 'tgrass', 10001)
    tg.fetch = BatchResult('error', unavailable=True)
    pf.fetch = BatchResult('empty')
    assert await router.route(user()) is None
    assert db.one('SELECT 1 FROM sponsor_gate_reset') is not None
    clock.advance(ERROR_TTL)
    tg.fetch = BatchResult('offers', tg.items)
    assert (await router.route(user())).provider == 'tgrass'
    assert db.one('SELECT 1 FROM sponsor_gate_reset') is None


async def test_active_provider_reset_keeps_priority(router_env):
    db, _, tg, pf, router = router_env
    await router.route(user(101))
    for name in ('tgrass', 'piarflow'):
        db.exec('INSERT INTO sponsor_gate_reset VALUES(?,?,?)', 101, name, 10001)
    assert (await router.route(user(101))).provider == 'piarflow'
    assert not tg.calls and len(pf.calls) == 2
    assert db.one('SELECT provider FROM sponsor_gate_reset')[0] == 'tgrass'


async def test_concurrent_callbacks_do_not_create_two_batches(router_env):
    _, _, tg, pf, router = router_env
    results = await asyncio.gather(*(router.route(user()) for _ in range(12)))
    assert all(r == results[0] for r in results)
    assert sum(c[0] == 'fetch' for c in tg.calls) == 1
    assert not pf.calls
    tg.verify = BatchResult('complete')
    assert all(r is None for r in await asyncio.gather(*(router.route(user(), callback_provider='tgrass') for _ in range(12))))
    assert not pf.calls


async def test_unconfigured_and_retired_provider_never_called(router_env):
    db, clock, tg, pf, _ = router_env
    router = SponsorRouter(db, {'boostly': tg, 'mgram': pf, 'pulsar': pf}, clock=clock)
    assert await router.route(user()) is None
    assert not tg.calls and not pf.calls
    router = SponsorRouter(db, {'piarflow': pf}, clock=clock)
    assert (await router.route(user())).provider == 'piarflow'
    assert not tg.calls


@pytest.mark.parametrize('bad', [None, '', 'javascript:alert(1)', 'https://', 'https://a@t.me/x', 'https://t.me/x\n'])
def test_invalid_urls_rejected(bad):
    assert link_identity(bad) is None


def test_dedup_without_changing_original_tracking_links():
    offers = [SponsorOffer(1, 'https://t.me/Public', 'one'), SponsorOffer(2, 'http://telegram.me/public/', 'duplicate'),
              SponsorOffer(3, 'https://t.me/public?start=Unique', 'deep'), SponsorOffer(4, 'https://t.me/+AbC', 'invite'),
              SponsorOffer(5, 'https://t.me/+abc', 'distinct'), SponsorOffer(6, 'https://t.me/x', 'x', '-10'),
              SponsorOffer(7, 'https://t.me/y', 'same channel', '-10'), SponsorOffer(8, 'https://t.me/z', 'z')]
    assert [o.key for o in select_offers(offers, 20)] == [1, 3, 4, 5, 6, 8]
    assert len(select_offers(offers)) == MAX_SPONSORS
    assert select_offers(offers)[0].link == offers[0].link


class Wire:
    def __init__(self):
        self.tg_rows = []
        self.tg_checks = {}
        self.pf_rows = []
        self.pf_checks = {}
        self.calls = []

    async def tg_offers(self, req):
        body = await req.json()
        self.calls.append(('tg_offers', body))
        assert req.headers['Auth'] == 'tg-secret' and body['offers_limit'] == MAX_SPONSORS
        status = 'no_offers' if not self.tg_rows else ('ok' if all(o['subscribed'] for o in self.tg_rows) else 'not_ok')
        return web.json_response({'status': status, 'offers': self.tg_rows})

    async def tg_check(self, req):
        body = await req.json()
        self.calls.append(('tg_check', body))
        return web.json_response(self.tg_checks.get(body['offer_id'], {'status': 'not_subscribed', 'is_fake': False}))

    async def pf_offers(self, req):
        body = await req.json()
        self.calls.append(('pf_offers', body))
        assert req.headers['Authorization'] == 'Bearer pf-secret' and body['max_sponsors'] == MAX_SPONSORS
        return web.json_response({'status': 'ok', 'sponsors': self.pf_rows})

    async def pf_check(self, req):
        body = await req.json()
        self.calls.append(('pf_check', body))
        return web.json_response({'status': 'ok', 'sponsors': [
            {'link': link, 'status': status} for link, status in self.pf_checks.items() if link in body['links']]})


def tg_row(oid, link, *, subscribed=False, **kw):
    return {'offer_id': oid, 'link': link, 'subscribed': subscribed, 'type': 'channel', 'price': '1.50'} | kw


@pytest.fixture
async def wire_env(tmp_path):
    wire = Wire()
    app = web.Application()
    app.router.add_post('/offers', wire.tg_offers)
    app.router.add_post('/check', wire.tg_check)
    app.router.add_post('/sponsors', wire.pf_offers)
    app.router.add_post('/sponsors/check', wire.pf_check)
    async with TestServer(app) as server:
        db = ChildDB(tmp_path / 'bot.db')
        url = str(server.make_url('')).rstrip('/')
        tg, pf = TGrassGate('tg-secret', db, url), PiarFlowGate('pf-secret', db, url)
        try:
            yield db, wire, tg, pf
        finally:
            await tg.close()
            await pf.close()
            db.conn.close()


async def test_tgrass_dedup_only_presented_can_be_paid_and_new_offer_not_added(wire_env):
    db, wire, tg, _ = wire_env
    wire.tg_rows = [tg_row(1, 'https://t.me/One'), tg_row(2, 'https://telegram.me/one/'),
                    tg_row(3, 'https://t.me/three', subscribed=True)]
    batch = await tg.rotation_fetch(user(), MAX_SPONSORS)
    assert [o.key for o in batch.offers] == [1]
    assert [r['offer_id'] for r in db.all('SELECT * FROM tgrass_shown')] == [1]
    wire.tg_rows = [tg_row(1, 'https://t.me/One', subscribed=True), tg_row(2, 'https://telegram.me/one/', subscribed=True),
                    tg_row(4, 'https://t.me/new')]
    wire.tg_checks[1] = {'status': 'subscribed', 'is_fake': False}
    result = await tg.rotation_verify(user(), batch.offers)
    assert result.status == 'complete'
    await tg.rotation_verify(user(), batch.offers)
    rows = db.all('SELECT offer_id,fake,observed_price FROM tgrass_done')
    assert [tuple(r) for r in rows] == [(1, 0, '1.50')]
    assert not db.one('SELECT 1 FROM tgrass_shown WHERE offer_id=4')


async def test_tgrass_malformed_confirmation_never_credits(wire_env):
    db, wire, tg, _ = wire_env
    wire.tg_rows = [tg_row(1, 'https://t.me/one')]
    batch = await tg.rotation_fetch(user(), MAX_SPONSORS)
    wire.tg_rows[0]['subscribed'] = True
    wire.tg_checks[1] = {'status': 'subscribed'}
    assert (await tg.rotation_verify(user(), batch.offers)).status == 'error'
    assert not db.one('SELECT 1 FROM tgrass_done')
    wire.tg_checks[1] = {'status': 'subscribed', 'is_fake': True}
    assert (await tg.rotation_verify(user(), batch.offers)).status == 'complete'
    assert db.one('SELECT fake FROM tgrass_done')[0] == 1


async def test_tgrass_expired_offer_switches_without_payment(wire_env):
    db, wire, tg, pf = wire_env
    wire.tg_rows = [tg_row(1, 'https://t.me/one')]
    wire.pf_rows = [{'link': 'https://t.me/pf', 'status': 'unsubscribed'}]
    router = SponsorRouter(db, {'tgrass': tg, 'piarflow': pf}, clock=Clock())
    assert (await router.route(user())).provider == 'tgrass'
    wire.tg_rows = []
    wire.tg_checks[1] = {'status': 'offer_expired'}
    assert (await router.route(user())).provider == 'piarflow'
    assert not db.one('SELECT 1 FROM tgrass_done')


async def test_piarflow_partial_missing_and_not_counted(wire_env):
    db, wire, _, pf = wire_env
    a, b = 'https://t.me/one', 'https://t.me/two'
    wire.pf_rows = [{'link': link, 'status': 'unsubscribed'} for link in (a, b, 'https://telegram.me/one/')]
    batch = await pf.rotation_fetch(user(), MAX_SPONSORS)
    assert [o.key for o in batch.offers] == [a, b]
    wire.pf_checks = {a: 'not_counted'}
    partial = await pf.rotation_verify(user(), batch.offers)
    assert partial.status == 'offers' and [o.key for o in partial.offers] == [b]
    assert [tuple(r) for r in db.all('SELECT link,counted FROM pf_done')] == [(a, 0)]
    wire.pf_checks = {b: 'subscribed'}
    assert (await pf.rotation_verify(user(), partial.offers)).status == 'complete'
    await pf.rotation_verify(user(), partial.offers)
    assert [tuple(r) for r in db.all('SELECT link,counted FROM pf_done ORDER BY id')] == [(a, 0), (b, 1)]


@pytest.mark.parametrize('data', [None, {'status': 'error', 'sponsors': []}, {'status': 'ok', 'sponsors': {}},
    {'status': 'ok', 'sponsors': [{'link': 'https://t.me/x', 'status': 'unknown'}]},
    {'status': 'ok', 'sponsors': [{'link': 'https://t.me/x', 'status': 'subscribed'},
                                  {'link': 'https://t.me/x', 'status': 'unsubscribed'}]}])
def test_piarflow_malformed_responses_are_not_success(data):
    assert PiarFlowGate._rotation_items(data) is None
