"""Offline contracts for the two active ad networks and broadcast-only MGRAM."""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from child.tgrass_contract import confirmed_fake, date_bounds, observed_price, statistics_rows, valid_offers
from creator import boostly_tasks, diagnostics, integration_keys, mgram_hub, mgram_tasks, miniapp_settings, platform_config
from creator.config import Config
from creator.db import DB
from creator.ops_monitor import JOBS, OpsMonitor
from creator.supervisor import Supervisor
from creator.tgrass import TGrassClient, TGrassError
from creator.unsubscribe_webhooks import UnsubscribeService

ROOT = Path(__file__).resolve().parents[1]
DAY = '2026-12-01'


@pytest.mark.parametrize('bad', [None, {}, {'is_fake': False}, {'status': 'subscribed'},
    {'status': 'subscribed', 'is_fake': 'false'}, {'status': 'subscribed', 'is_fake': 0},
    {'status': 'not_subscribed', 'is_fake': False}, {'status': 'offer_expired', 'is_fake': False}])
def test_no_confirmation_without_explicit_fields(bad):
    assert confirmed_fake(bad) is None


@pytest.mark.parametrize('fake', [False, True])
def test_explicit_confirmation(fake):
    assert confirmed_fake({'status': 'subscribed', 'is_fake': fake}) is fake


@pytest.mark.parametrize('bad', [True, 'NaN', 'Infinity', -1, '1e100', [], '0.0000000000001', None])
def test_price_metadata_rejects_bad_values(bad):
    assert observed_price(bad) is None


def test_price_metadata_preserves_decimal_not_owner_reward():
    assert observed_price('1.2050') == '1.2050'
    assert observed_price(0) == '0'


def row(day=DAY, **changes):
    return dict(date=day, subs_count=3, unsubs_count=1, income=2.5) | changes


@pytest.mark.parametrize('data', [row(), [row()]])
def test_legacy_and_new_statistics(data):
    assert statistics_rows(data, DAY, DAY) == [row(income=Decimal('2.5'))]


def test_statistics_range_preserves_zero_days_and_sorts():
    rows = statistics_rows([row('2026-12-02', subs_count=0, unsubs_count=0, income=0), row()], DAY, '2026-12-02')
    assert rows[0]['date'] == DAY and sum(r['income'] for r in rows) == Decimal('2.5')


@pytest.mark.parametrize('data', [row(), [row()], [row(), row()], [row(), row('2026-12-03')],
    [row(), row('2026-12-02', subs_count=True)], [row(), row('2026-12-02', income='NaN')]])
def test_incomplete_or_corrupt_range_is_not_a_zero_total(data):
    with pytest.raises(ValueError):
        statistics_rows(data, DAY, '2026-12-02')


@pytest.mark.parametrize('start,end', [('2026-12-31', DAY), (DAY, '2026-12-31'), ('20261201', DAY), ('wrong', DAY)])
def test_invalid_period(start, end):
    with pytest.raises(ValueError):
        date_bounds(start, end)


@pytest.mark.parametrize('data', [None, {}, {'status': 'not_ok', 'offers': []}, {'status': 'no_offers', 'offers': [{}]},
    {'status': 'ok', 'offers': [{'offer_id': 2, 'subscribed': False}]},
    {'status': 'not_ok', 'offers': [{'offer_id': True, 'subscribed': False}]},
    {'status': 'not_ok', 'offers': [{'offer_id': 2, 'subscribed': 'false'}]}])
def test_malformed_offers_are_not_rewardable(data):
    assert valid_offers(data) is None


async def test_stats_client_sends_correct_parameters(monkeypatch):
    client = TGrassClient('fixture')
    calls = []

    async def request(method, path, auth, params=None):
        calls.append((method, path, auth, params))
        return [row()] if 'date' in params else [row(), row('2026-12-02')]

    monkeypatch.setattr(client, 'request', request)
    assert (await client.statistics('child-key', DAY))['subs_count'] == 3
    assert len(await client.statistics_range('child-key', DAY, '2026-12-02')) == 2
    assert calls == [('GET', '/statistics', 'child-key', {'date': DAY}),
                     ('GET', '/statistics', 'child-key', {'date_from': DAY, 'date_to': '2026-12-02'})]
    with pytest.raises(TGrassError):
        await client.statistics_range('child-key', DAY, '2026-12-31')
    assert len(calls) == 2


@pytest.fixture
def runtime(tmp_path):
    cfg = Config(data_dir=tmp_path, admin_ids={1}, boostly_hub_api_key='old-boostly', mgram_hub_api_key='old-mgram',
                 mgram_partner_api_key='partner-only')
    db = DB(cfg.db_path)
    db.upsert_user(1, None, 'fixture')
    try:
        yield cfg, db
    finally:
        db.close()


def test_active_credentials_and_admission_only(runtime):
    cfg, db = runtime
    for key in ('boostly_hub', 'pulsar_api', 'pulsar_platform', 'mgram_hub'):
        assert integration_keys.value(cfg, key) == ''
        with pytest.raises(integration_keys.KeyErrorSafe):
            integration_keys.spec(key)
    assert integration_keys.value(cfg, 'mgram_partner') == 'partner-only'
    assert [r.key for r in diagnostics.providers(db, cfg, OpsMonitor())] == ['tgrass', 'piarflow', 'mgram']
    assert 'boostly' not in JOBS
    assert all(not platform_config.allowed(db, name) for name in ('boostly', 'pulsar', 'mgram_tasks'))
    with pytest.raises(platform_config.PolicyError):
        platform_config.submit_application(db, 'boostly', 1, 1, 100)
    assert not any('Boostly' in row['title'] for row in miniapp_settings.projection(db, cfg)['integrations'])
    with pytest.raises(miniapp_settings.SettingsError):
        miniapp_settings.inspect(db, cfg, 'BOOSTLY_REWARD')


async def test_retired_services_cannot_launch_or_settle(runtime):
    cfg, db = runtime
    before = db.conn.total_changes
    assert await mgram_hub.ensure_hub_key(cfg, bot_token='fixture') == 'retired'
    assert await boostly_tasks.poll_events_once(cfg, db) == {'ok': False, 'reason': 'retired'}
    for module in (boostly_tasks, mgram_tasks):
        with pytest.raises(RuntimeError, match='retired'):
            await module.start_proxy(cfg, db)
        async with TestClient(TestServer(module.build_app(cfg, db))) as client:
            assert (await client.post('/tasks', json={})).status == 404
    assert before == db.conn.total_changes


def test_legacy_bot_configs_no_longer_include_retired_routes(runtime):
    cfg, db = runtime
    bid = db.conn.execute("INSERT INTO bots(owner_id,template,token,created_at) VALUES(1,'microtasks','42:FAKE',0)").lastrowid
    db.boostly_apply(bid, 1, 0)
    db.boostly_set(bid, status='approved')
    sup = Supervisor(db, cfg)
    sup.write_files(bid)
    payload = json.loads((sup.bot_dir(bid) / 'config.json').read_text())
    assert not any(k.startswith(('boostly', 'mgram_')) for k in payload)
    assert db.boostly(bid)['status'] == 'approved'  # historical state preserved, not reactivated


def test_completion_webhook_cannot_charge_and_reason_persists(runtime, monkeypatch):
    cfg, db = runtime
    bid = db.conn.execute("INSERT INTO bots(owner_id,template,token,created_at) VALUES(1,'starbot','42:FAKE',0)").lastrowid
    link = 'https://t.me/fixture'
    assert db.tgrass_credit(bid, 10, 20, 50, offer_link=link)
    ctx = SimpleNamespace(db=db, cfg=cfg, sup=Supervisor(db, cfg))
    svc = UnsubscribeService(ctx)
    monkeypatch.setattr(svc, '_try_revert', lambda *args: None)
    assert not svc.apply_once('tgrass', bid, {'tg_user_id': 10, 'offer_id': 20, 'offer_link': link}).applied
    assert db.user(1)['balance'] == 50
    payload = {'tg_user_id': 10, 'offer_link': link, 'status': 'unsubscribed', 'reason': 'wrong_lang'}
    assert svc.apply_once('tgrass', bid, payload).applied
    assert not svc.apply_once('tgrass', bid, payload).applied
    assert db.user(1)['balance'] == 0
    assert db.scalar('SELECT provider_reason FROM unsubscribe_penalties') == 'wrong_lang'


def test_no_retired_runtime_paths():
    main = (ROOT / 'creator/__main__.py').read_text()
    core = (ROOT / 'child/core.py').read_text()
    assert 'BoostlyService' not in main and 'mgram_hub' not in main
    assert 'child.boostly' not in core and 'self.boostly' not in core
