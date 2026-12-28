"""Financial setting previews use the original kv store and an atomic audit."""
from __future__ import annotations

from urllib.parse import parse_qsl, urlencode

import pytest
from aiohttp.test_utils import TestClient, TestServer

from creator import miniapp, miniapp_settings, platform_config
from creator.config import MONEY_KEYS, PRICE_KEYS
from tests.test_miniapp import ADMIN, ORIGIN, UID, env, session_signer, signed  # noqa: F401


@pytest.fixture
async def settings_web(env, tmp_path):  # noqa: F811
    db, cfg = env
    cfg.data_dir = tmp_path

    async def gate(uid):
        return True

    async with TestClient(TestServer(miniapp.make_app(db, cfg, gate))) as client:
        yield client, session_signer()


async def request(web, op, *, raw=None, **fields):
    client, sign = web
    return await client.post('/miniapp/manage', json={'init_data': sign(ADMIN) if raw is None else raw, 'op': op, **fields},
                             headers={'Origin': ORIGIN})


async def preview(client, key, revision=0, action='set', value='4,50'):
    response = await request(client, 'preview', kind='tariff', target=key, revision=revision, action=action, value=value)
    assert response.status == 200, await response.text()
    return await response.json()


@pytest.mark.parametrize('key', list(PRICE_KEYS))
async def test_tariff_roundtrip(env, settings_web, key):  # noqa: F811
    db, cfg = env
    raw = '1,23' if key in MONEY_KEYS else '2'
    expected = 123 if key in MONEY_KEYS else 2
    before = cfg.prices.get(key)
    result = await preview(settings_web, key, value=raw)
    assert db.kv_get(f'price:{key}') is None
    response = await request(settings_web, 'confirm', nonce=result['nonce'])
    assert response.status == 200, await response.text()
    assert miniapp_settings.effective(db, cfg, key) == expected
    assert (await request(settings_web, 'confirm', nonce=result['nonce'])).status == 409
    data = await (await request(settings_web, 'inspect', kind='tariff', target=key)).json()
    assert data['current'] == miniapp_settings.display(key, expected)
    assert data['effective'] == 'БД' and len(data['history']) == 1
    assert db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='price'") == 1
    result = await preview(settings_web, key, data['revision'], 'undo', '')
    response = await request(settings_web, 'confirm', nonce=result['nonce'])
    assert response.status == 200, await response.text()
    assert db.kv_get(f'price:{key}') is None
    assert miniapp_settings.effective(db, cfg, key) == before


@pytest.mark.parametrize('key,value', [('REF_PERCENT', '101'), ('LAVE_USD_RUB', '0'), ('HOSTING_DAY_PRICE', '-1'),
                                      ('HOSTING_DAY_PRICE', '1.001'), ('BOOSTLY_MIN_USERS', '1e3'),
                                      ('VIP_PRICE', '9999999999'), ('WITHDRAW_FEE_PERCENT', '9.5'),
                                      ('PRICE_CLICKER', 'NaN'), ('PRICE_CLICKER', '1\n2')])
def test_invalid_price(key, value):
    with pytest.raises(miniapp_settings.SettingsError):
        miniapp_settings.parse_value(key, value)


async def test_stale_session_role_and_concurrent_write(env, settings_web):  # noqa: F811
    db, cfg = env
    key = 'HOSTING_DAY_PRICE'
    _, sign = settings_web
    result = await preview(settings_web, key, value='7.50')
    assert (await request(settings_web, 'confirm', nonce=result['nonce'], raw=sign(ADMIN, query_id='other'))).status == 409
    assert (await request(settings_web, 'confirm', nonce=result['nonce'], raw=sign(UID))).status == 403
    with db.tx():
        db.kv_set(f'price:{key}', '900')
        db.log_admin(ADMIN, 'price', target=key, detail='new=900')
    assert (await request(settings_web, 'confirm', nonce=result['nonce'])).status == 409
    assert db.kv_get(f'price:{key}') == '900'
    data = await (await request(settings_web, 'inspect', kind='tariff', target=key)).json()
    assert not any(o['action'] == 'undo' for o in data['options'])
    result = await preview(settings_web, key, data['revision'], value='6')
    cfg.admin_ids.clear()
    assert (await request(settings_web, 'confirm', nonce=result['nonce'])).status == 403
    assert db.kv_get(f'price:{key}') == '900'


async def test_tariff_cancel_and_tamper(env, settings_web):  # noqa: F811
    db, _ = env
    result = await preview(settings_web, 'PRICE_CLICKER')
    assert (await request(settings_web, 'cancel', nonce=result['nonce'])).status == 200
    assert (await request(settings_web, 'confirm', nonce=result['nonce'])).status == 409
    assert db.kv_get('price:PRICE_CLICKER') is None
    parts = dict(parse_qsl(settings_web[1](ADMIN)))
    parts['hash'] = '0' * 64
    assert (await request(settings_web, 'inspect', kind='tariff', target='PRICE_CLICKER', raw=urlencode(parts))).status == 401
    assert (await request(settings_web, 'inspect', kind='tariff', target='BOT_TOKEN')).status == 400


async def test_tariff_auth_date_change_rejects_other_session(env, settings_web):  # noqa: F811
    db, _ = env
    _, sign = settings_web
    key = 'START_HOSTING_DAYS'
    result = await preview(settings_web, key, value='2')
    raw = sign(ADMIN)
    stamp = int(dict(parse_qsl(raw))['auth_date'])
    # The same Telegram user with a newly signed auth_date is a different session.
    reissued = signed(ADMIN, stamp=stamp + 1)
    assert reissued != raw
    response = await request(settings_web, 'confirm', nonce=result['nonce'], raw=reissued)
    assert response.status == 409, await response.text()
    assert db.kv_get(f'price:{key}') is None
    assert db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='price'") == 0
    # Rejecting another session must not consume the real session's draft.
    response = await request(settings_web, 'confirm', nonce=result['nonce'])
    assert response.status == 200, await response.text()
    assert db.kv_get(f'price:{key}') == '2'
    assert (await request(settings_web, 'confirm', nonce=result['nonce'])).status == 409


def test_rollback_on_audit_failure(env, monkeypatch):  # noqa: F811
    db, cfg = env
    draft = miniapp_settings.preview(db, cfg, ADMIN, 'PRICE_CLICKER', 'set', '12', 0)

    def fail(*args, **kwargs):
        raise RuntimeError('fixture')

    monkeypatch.setattr(db, 'log_admin', fail)
    with pytest.raises(RuntimeError):
        miniapp_settings.confirm(db, cfg, ADMIN, draft)
    assert db.kv_get('price:PRICE_CLICKER') is None


async def test_projection_is_readonly_no_credentials(env, settings_web, tmp_path):  # noqa: F811
    db, cfg = env
    cfg.data_dir = tmp_path
    cfg.lavepay_api_key = 'fixture-secret-not-for-web'
    cfg.tgrass_factory_token = 'fixture-secret-factory'

    client, sign = settings_web

    def body(uid):
        return {'init_data': sign(uid), 'view': 'admin_settings'}

    headers = {'Origin': ORIGIN}
    response = await client.post('/miniapp/api', json=body(UID), headers=headers)
    assert response.status == 403
    response = await client.post('/miniapp/api', json=body(ADMIN), headers=headers)
    assert response.status == 200
    assert 'fixture-secret' not in await response.text()
    data = (await response.json())['data']
    assert {item['key'] for group in data['tariffs'] for item in group['items']} == set(PRICE_KEYS)
    assert any(item['present'] for item in data['integrations'])
    assert len(data['global_rules']) + sum(len(item['rules']) for item in data['items']) == len(platform_config.KEYS)
    assert db.scalar("SELECT COUNT(*) FROM admin_actions") == 0
