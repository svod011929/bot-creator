"""Actual SQLite/file design publication, authenticated HTTP and draft guards."""
from __future__ import annotations

import json
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from child import design, templates
from child.files import write_config
from creator import miniapp, miniapp_design, miniapp_views
from creator.config import Config
from creator.db import DB
from tests import test_miniapp as fixtures

UID, OTHER, ADMIN = fixtures.UID, fixtures.OTHER, fixtures.ADMIN
ROWS = [['A', 'B'], ['C', 'D'], ['E']]


@pytest.fixture
def studio(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path, bot_token=fixtures.TOKEN, admin_ids={ADMIN},
                 miniapp_url=fixtures.ORIGIN + miniapp.PATH, miniapp_port=8098)
    with closing(DB(cfg.db_path)) as db:
        for uid in (UID, OTHER, ADMIN):
            db.upsert_user(uid, None, 'Fixture')
        bid = fixtures.new_bot(db)
        sup = SimpleNamespace(bot_dir=lambda bid: cfg.bots_dir / str(bid))
        path = sup.bot_dir(bid)
        path.mkdir(parents=True)
        write_config(path, {**{k: db.bot(bid)[k] for k in ('owner_id', 'template', 'token', 'username')}, 'bot_id': bid})
        (path / 'settings.json').write_text('{"fixture": "secret settings"}')
        monkeypatch.setattr(miniapp_design, 'rows_for', lambda template: ROWS)
        yield db, cfg, bid, path, sup, miniapp_design.Manager(sup)


def call(studio, op, *, uid=UID, session='session', **kwargs):
    db, cfg, _, _, _, manager = studio
    return manager.handle(db, cfg, uid, {'op': op, **kwargs}, session)


def inspect(studio):
    return call(studio, 'inspect', bot_id=str(studio[2]))


def preview(studio, data=None):
    data = data or inspect(studio)
    value = data['current']
    value.update(mode='focus', order=list(reversed(value['order'])), enabled=True,
                 pages=[{'title': 'FAQ', 'text': '<b>Plain text</b>'}, None, None])
    return call(studio, 'preview', nonce=data['nonce'], value=value)


def test_publish_restore_and_no_unrelated_changes(studio):
    db, _, bid, path, _, _ = studio
    original = (path / 'config.json').read_bytes(), (path / 'settings.json').read_bytes(), dict(db.bot(bid))
    data = inspect(studio)
    assert not (path / design.FILE).exists()
    assert 'fixture-private-token' not in json.dumps(data)
    draft = preview(studio, data)
    assert not (path / design.FILE).exists()
    assert draft['menu'] == [['E'], ['D', 'C'], ['B', 'A'], [design.BTN_PAGES]]
    result = call(studio, 'confirm', nonce=draft['nonce'])
    assert result['published']
    with pytest.raises(design.DesignError):
        call(studio, 'confirm', nonce=draft['nonce'])
    fresh = inspect(studio)
    assert fresh['current'] == draft['value'] and fresh['revision'] == result['revision']
    restore = call(studio, 'preview', nonce=fresh['nonce'], value=fresh['history'][0]['design'])
    call(studio, 'confirm', nonce=restore['nonce'])
    assert inspect(studio)['current'] == design.default_design(ROWS)
    assert (path / 'config.json').read_bytes() == original[0]
    assert (path / 'settings.json').read_bytes() == original[1]
    assert dict(db.bot(bid)) == original[2]


@pytest.mark.parametrize('uid', [OTHER, ADMIN])
def test_foreign_even_admin_denied(studio, uid):
    with pytest.raises(miniapp_views.AccessDenied):
        call(studio, 'inspect', uid=uid, bot_id=str(studio[2]))


@pytest.mark.parametrize('op', ['confirm', 'cancel', 'preview'])
def test_nonce_session_bound(studio, op):
    draft = preview(studio)
    extra = {'value': draft['value']} if op == 'preview' else {}
    with pytest.raises(design.DesignError):
        call(studio, op, nonce=draft['nonce'], session='other', **extra)
    assert not (studio[3] / design.FILE).exists()


def test_cancel_and_inspect_cannot_publish(studio):
    data = inspect(studio)
    with pytest.raises(design.DesignError):
        call(studio, 'confirm', nonce=data['nonce'])
    draft = preview(studio, data)
    assert call(studio, 'cancel', nonce=draft['nonce']) == {'cancelled': True}
    with pytest.raises(design.DesignError):
        call(studio, 'confirm', nonce=draft['nonce'])
    assert not (studio[3] / design.FILE).exists()


@pytest.mark.parametrize('change', ['transfer', 'ban', 'config', 'revision', 'expire'])
def test_stale_preview_never_writes(studio, change, monkeypatch):
    db, _, bid, path, _, _ = studio
    draft = preview(studio)
    if change == 'transfer':
        db.transfer_bot(bid, OTHER)
    elif change == 'ban':
        db.conn.execute('UPDATE users SET banned=1 WHERE id=?', (UID,))
    elif change == 'config':
        (path / 'config.json').write_text('{}')
    elif change == 'revision':
        from creator import design as store
        ctx = SimpleNamespace(db=db, cfg=studio[1], sup=studio[4])
        _, binding, doc = store.document(ctx, UID, bid, ROWS)
        value = doc['current']
        value['mode'] = 'compact'
        store.publish(ctx, UID, bid, ROWS, expected=doc['revision'], binding=binding, value=value)
    else:
        clock = time.monotonic() + miniapp_design.TTL + 1
        monkeypatch.setattr(miniapp_design.time, 'monotonic', lambda: clock)
    before = (path / design.FILE).read_bytes() if (path / design.FILE).exists() else None
    with pytest.raises((miniapp_views.AccessDenied, design.DesignError)):
        call(studio, 'confirm', nonce=draft['nonce'])
    assert ((path / design.FILE).read_bytes() if (path / design.FILE).exists() else None) == before


@pytest.mark.parametrize('value', [None, {}, {'mode': 'wrong'}, {'mode': 'focus', 'order': [], 'enabled': False, 'pages': []}])
def test_invalid_design(studio, value):
    data = inspect(studio)
    with pytest.raises(design.DesignError):
        call(studio, 'preview', nonce=data['nonce'], value=value)


def test_private_token_rejected(studio):
    data = inspect(studio)
    value = data['current']
    value['pages'][0] = {'title': 'FAQ', 'text': 'fixture-private-token'}
    with pytest.raises(design.DesignError):
        call(studio, 'preview', nonce=data['nonce'], value=value)


async def test_real_http_design(studio):
    db, cfg, bid, path, sup, _ = studio
    async def gate(uid):
        return uid == UID
    async with TestClient(TestServer(miniapp.make_app(db, cfg, gate, supervisor=sup))) as client:
        sign = fixtures.session_signer()

        async def post(body, uid=UID, origin=fixtures.ORIGIN):
            return await client.post('/miniapp/design', json={**body, 'init_data': sign(uid)},
                                     headers={'Origin': origin})
        payload = {'op': 'inspect', 'bot_id': str(bid)}
        assert (await post(payload, origin='https://wrong.example')).status == 403
        assert (await post(payload, uid=OTHER)).status == 403
        assert (await post(payload, uid=ADMIN)).status == 403
        # Keep the Telegram session exactly constant across requests.
        raw = sign()
        async def own(body):
            return await client.post('/miniapp/design', json={**body, 'init_data': raw}, headers={'Origin': fixtures.ORIGIN})
        response = await own(payload)
        assert response.status == 200
        data = await response.json()
        value = data['current']
        value['mode'] = 'compact'
        response = await own({'op': 'preview', 'nonce': data['nonce'], 'value': value})
        assert response.status == 200
        draft = await response.json()
        assert not (path / design.FILE).exists()
        assert (await own({'op': 'confirm', 'nonce': draft['nonce']})).status == 200
        assert (await own({'op': 'confirm', 'nonce': draft['nonce']})).status == 409
        assert design.read_document(path, 'clicker', ROWS)['current']['mode'] == 'compact'


@pytest.mark.parametrize('template', list(templates.TEMPLATE_MODULES))
def test_native_template_rows(template):
    pytest.importorskip('aiogram')
    rows = miniapp_design.rows_for(template)
    assert rows and design.menu_rows(rows, design.default_design(rows)) == rows
