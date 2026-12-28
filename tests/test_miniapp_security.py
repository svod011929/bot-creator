"""Security Center HTTP boundary, CAS, redaction and local observations."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from creator import diagnostics, miniapp, miniapp_security, miniapp_views, staff_access
from creator.db import now
from creator.ops_monitor import OpsMonitor
from tests.test_miniapp import ADMIN, ORIGIN, OTHER, UID, env, new_bot, session_signer, signed  # noqa: F401


@pytest.fixture
async def security_web(env, tmp_path):  # noqa: F811
    db, cfg = env
    cfg.data_dir = tmp_path
    ops = OpsMonitor()

    async def gate(uid):
        return True

    async with TestClient(TestServer(miniapp.make_app(db, cfg, gate, ops=ops))) as client:
        yield client, session_signer(), ops


async def call(web, path, body, raw=None):
    client, sign, _ = web
    return await client.post('/miniapp/' + path, json={**body, 'init_data': sign(ADMIN) if raw is None else raw},
                             headers={'Origin': ORIGIN})


async def ok(web, path, body, raw=None):
    response = await call(web, path, body, raw)
    assert response.status == 200, await response.text()
    return await response.json()


async def view(web, section='monitor', **kwargs):
    data = await ok(web, 'api', {'view': 'admin_security', 'section': section, **kwargs})
    assert data['admin'] is True and data['view'] == 'admin_security'
    return data['data']


async def inspect(web, uid=UID):
    return await ok(web, 'manage', {'op': 'inspect', 'kind': 'staff', 'target': str(uid)})


async def preview(web, action='grant', value='5:7d', revision=0, uid=UID):
    return await call(web, 'manage', {'op': 'preview', 'kind': 'staff', 'target': str(uid), 'revision': revision,
                                      'action': action, 'value': value})


async def confirm(web, nonce, raw=None, op='confirm'):
    return await call(web, 'manage', {'op': op, 'nonce': nonce}, raw)


async def test_staff_grant_keep_and_revoke(env, security_web):  # noqa: F811
    db, cfg = env
    assert (await view(security_web, 'team'))['total'] == 0
    before = db.user(UID)['balance']
    response = await preview(security_web)
    assert response.status == 200, await response.text()
    draft = await response.json()
    assert not staff_access.get_grant(db, UID).mask
    response = await confirm(security_web, draft['nonce'])
    assert response.status == 200, await response.text()
    assert (await confirm(security_web, draft['nonce'])).status == 409
    grant = staff_access.get_grant(db, UID)
    assert grant.mask == 5 and grant.revision == 1 and now() < grant.expires_at <= now() + 7 * 86400
    assert staff_access.effective_mask(db, cfg, UID) == 5
    assert (await inspect(security_web))['effective_mask'] == 5
    assert (await view(security_web, 'team'))['items'][0]['state'] == 'active'
    response = await preview(security_web, value='15:keep', revision=1)
    assert response.status == 200, await response.text()
    assert (await confirm(security_web, (await response.json())['nonce'])).status == 200
    assert staff_access.get_grant(db, UID).expires_at == grant.expires_at
    response = await preview(security_web, action='revoke', value='', revision=2)
    assert response.status == 200, await response.text()
    assert (await confirm(security_web, (await response.json())['nonce'])).status == 200
    assert staff_access.effective_mask(db, cfg, UID) == 0
    assert (await view(security_web, 'team'))['items'][0]['state'] == 'revoked'
    assert (await view(security_web, 'audit', category='access'))['total'] == 3
    assert db.user(UID)['balance'] == before and cfg.admin_ids == {ADMIN}


@pytest.mark.parametrize('value', ['0:7d', '16:7d', '5:keep', '5:never', '05:7d', '1:7d\n', '5:7d:more'])
async def test_invalid_grants(env, security_web, value):  # noqa: F811
    db, _ = env
    assert (await preview(security_web, value=value)).status == 409
    assert db.admin_actions_count() == 0


async def test_protected_banned_and_missing_staff(env, security_web):  # noqa: F811
    db, cfg = env
    cfg.withdraw_approver_id = OTHER
    assert not (await inspect(security_web, ADMIN))['editable']
    assert not (await inspect(security_web, OTHER))['editable']
    assert (await preview(security_web, uid=ADMIN)).status == 409
    assert (await preview(security_web, uid=OTHER)).status == 409
    assert (await preview(security_web, uid=9999)).status == 409
    db.conn.execute('UPDATE users SET banned=1 WHERE id=?', (UID,))
    assert not (await inspect(security_web))['can_grant']
    assert (await preview(security_web)).status == 409
    assert db.admin_actions_count() == 0


async def test_staff_cas_session_cancel_and_role_revocation(env, security_web):  # noqa: F811
    db, cfg = env
    response = await preview(security_web)
    assert response.status == 200, await response.text()
    draft = await response.json()
    _, sign, _ = security_web
    assert (await confirm(security_web, draft['nonce'], sign(ADMIN, query_id='other'))).status == 409
    assert (await confirm(security_web, draft['nonce'], sign(UID))).status == 403
    assert (await confirm(security_web, draft['nonce'], op='cancel')).status == 200
    assert (await confirm(security_web, draft['nonce'])).status == 409
    response = await preview(security_web)
    assert response.status == 200, await response.text()
    draft = await response.json()
    staff_access.save_grant(db, cfg, ADMIN, UID, 2, 0, None)
    assert (await confirm(security_web, draft['nonce'])).status == 409
    assert staff_access.get_grant(db, UID).mask == 2
    response = await preview(security_web, revision=1)
    assert response.status == 200, await response.text()
    draft = await response.json()
    cfg.admin_ids.clear()
    assert (await confirm(security_web, draft['nonce'])).status == 403
    assert staff_access.get_grant(db, UID).mask == 2


async def test_ban_or_reserved_change_between_preview_confirm(env, security_web):  # noqa: F811
    db, cfg = env
    response = await preview(security_web)
    draft = await response.json()
    db.conn.execute('UPDATE users SET banned=1 WHERE id=?', (UID,))
    assert (await confirm(security_web, draft['nonce'])).status == 409
    db.conn.execute('UPDATE users SET banned=0 WHERE id=?', (UID,))
    response = await preview(security_web)
    draft = await response.json()
    cfg.admin_ids.add(UID)
    assert (await confirm(security_web, draft['nonce'])).status == 409
    assert db.admin_actions_count() == 0


async def test_admin_only_even_with_all_delegated_rights(env, security_web):  # noqa: F811
    db, cfg = env
    staff_access.save_grant(db, cfg, ADMIN, UID, staff_access.ALL, 0, None)
    _, sign, _ = security_web
    for section in miniapp_security.SECTIONS:
        assert (await call(security_web, 'api', {'view': 'admin_security', 'section': section}, sign(UID))).status == 403
    for kind, target in [('staff', str(OTHER)), ('alerts', 'diagnostics')]:
        assert (await call(security_web, 'manage', {'op': 'inspect', 'kind': kind, 'target': target}, sign(UID))).status == 403
    assert (await call(security_web, 'api', {'view': 'admin_security'}, signed(ADMIN, token='bad'))).status == 401


@pytest.mark.parametrize('params', [{'section': 'invalid'}, {'section': 'monitor', 'page': 0}, {'section': 'team', 'page': True},
                                    {'section': 'audit', 'category': 'secret'}, {'section': 'team', 'category': 'all'},
                                    {'section': 'audit', 'page': -1}, {'actor': ADMIN}])
async def test_strict_security_params(security_web, params):
    assert (await call(security_web, 'api', {'view': 'admin_security', **params})).status == 400


async def test_audit_union_pagination_and_secret_redaction(env, security_web):  # noqa: F811
    db, _ = env
    for _ in range(13):
        db.log_admin(ADMIN, 'price', 'secret-target', 'secret-detail')
    db.log_admin(ADMIN, 'secret-unknown-action', 'secret-target', 'secret-detail')
    db.log_admin(ADMIN, 'finance_cash', 'secret-target', 'secret-detail')
    db.conn.execute("INSERT INTO miniapp_admin_runtime_audit(bot_id,owner_id,actor,action,result,created_at) "
                    "VALUES(1,?,?,'restart','unknown',?)", (UID, ADMIN, now() + 1))
    all_rows = await view(security_web, 'audit')
    assert all_rows['total'] == 16 and all_rows['pages'] == 2
    assert all_rows['items'][0]['source'] == 'runtime'
    assert 'secret' not in json.dumps(all_rows)
    assert (await view(security_web, 'audit', page=99))['page'] == 1
    assert (await view(security_web, 'audit', category='config'))['total'] == 13
    assert (await view(security_web, 'audit', category='finance'))['total'] == 1
    other = await view(security_web, 'audit', category='other')
    assert other['total'] == 1 and other['items'][0]['action'] == 'Другая операция'
    assert (await view(security_web, 'audit', category='bots'))['total'] == 1


async def test_alert_settings_and_aba(env, security_web):  # noqa: F811
    db, cfg = env
    data = await ok(security_web, 'manage', {'op': 'inspect', 'kind': 'alerts', 'target': 'diagnostics'})
    request = {'op': 'preview', 'kind': 'alerts', 'target': 'diagnostics', 'revision': data['revision'],
               'action': 'on', 'value': ''}
    draft = await ok(security_web, 'manage', request)
    diagnostics.set_alerts(db, cfg, ADMIN, True)
    diagnostics.set_alerts(db, cfg, ADMIN, False)
    assert (await confirm(security_web, draft['nonce'])).status == 409
    assert not diagnostics.alert_enabled(db)
    data = await ok(security_web, 'manage', {'op': 'inspect', 'kind': 'alerts', 'target': 'diagnostics'})
    draft = await ok(security_web, 'manage', {**request, 'revision': data['revision']})
    assert (await confirm(security_web, draft['nonce'])).status == 200
    assert (await view(security_web))['alerts'] is True
    assert (await confirm(security_web, draft['nonce'])).status == 409
    assert (await view(security_web, 'audit', category='operations'))['total'] == 3


async def test_monitor_uses_local_safe_observations(env, security_web):  # noqa: F811
    db, cfg = env
    _, _, ops = security_web
    cfg.boostly_hub_api_key = 'fixture-secret-key'
    ops.provider_result('tgrass', 'error')
    ops.listener_started('sponsor')
    with ops.cycle('runtime') as tick:
        tick.fail()
    bid = new_bot(db)
    db.conn.execute("INSERT INTO bot_runtime_jobs(source_key,bot_id,action,created_at) "
                    "VALUES('secret-source',?,'start',1)", (bid,))
    before = db.conn.total_changes
    d = await view(security_web)
    assert d['telemetry'] and d['fleet'] is None
    assert any(j['state'] == 'error' for j in d['jobs'])
    assert d['queue']['total'] == 1 and d['queue']['oldest_age'] > 300
    assert any(s['state'] == 'missing' for s in d['sockets'])
    assert d['issues'] and 'secret' not in json.dumps(d)
    assert db.conn.total_changes == before


def test_fleet_shared_stale_is_unknown(env):  # noqa: F811
    db, cfg = env
    bid = new_bot(db)
    db.conn.execute("UPDATE bots SET desired=1,status='running' WHERE id=?", (bid,))
    sup = SimpleNamespace(shared=True, shared_status_age=lambda: 31, live_bot_ids=lambda: {bid})
    body = {'view': 'admin_security'}
    d = miniapp_views.project(db, cfg, ADMIN, body, supervisor=sup)['data']
    assert d['fleet'] is None and d['shared_age'] == 31
    sup.shared_status_age = lambda: 5
    d = miniapp_views.project(db, cfg, ADMIN, body, supervisor=sup)['data']
    assert d['fleet']['live'] == 1 and d['fleet']['desired'] == 1
    sup.live_bot_ids = set
    d = miniapp_views.project(db, cfg, ADMIN, body, supervisor=sup)['data']
    assert d['fleet']['missing'] == 1 and d['fleet']['recorded_missing'] == 1
