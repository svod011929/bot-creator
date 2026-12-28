"""Read-only growth reports, actual SQLite data, scope and HTTP authorization."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta

import pytest
from aiohttp.test_utils import TestClient, TestServer

from child.files import write_config
from creator import miniapp, miniapp_views
from creator import miniapp_analytics as analytics
from creator.config import Config
from creator.db import DB
from tests import test_miniapp as fixtures

UID, OTHER, ADMIN = fixtures.UID, fixtures.OTHER, fixtures.ADMIN
NOW = int(datetime(2026, 12, 13, 12, tzinfo=analytics.TZ).timestamp())


def day(offset):
    return (datetime.fromtimestamp(NOW, analytics.TZ).date() + timedelta(days=offset)).isoformat()


@pytest.fixture
def setup(tmp_path):
    cfg = Config(data_dir=tmp_path, bot_token=fixtures.TOKEN, admin_ids={ADMIN},
                 miniapp_url=fixtures.ORIGIN + miniapp.PATH, miniapp_port=8098)
    with closing(DB(cfg.db_path)) as db:
        for uid in (UID, OTHER, ADMIN):
            db.upsert_user(uid, None, 'Fixture')
        bid = fixtures.new_bot(db)
        db.conn.execute('UPDATE bots SET created_at=? WHERE id=?', (NOW - 40 * 86400, bid))
        path = cfg.bots_dir / str(bid)
        path.mkdir(parents=True)
        write_config(path, {**{k: db.bot(bid)[k] for k in ('owner_id', 'template', 'token', 'username')}, 'bot_id': bid})
        child = path / 'bot.db'
        with closing(sqlite3.connect(child)) as c:
            c.executescript('''CREATE TABLE engagement_meta(id INTEGER PRIMARY KEY,version INTEGER,started_at INTEGER);
            CREATE TABLE engagement_people(user_id INTEGER PRIMARY KEY,first_at INTEGER,first_day TEXT,registered_here INTEGER);
            CREATE TABLE engagement_activity(user_id INTEGER,day TEXT,first_at INTEGER,PRIMARY KEY(user_id,day));''')
            c.execute('INSERT INTO engagement_meta VALUES(1,1,?)', (NOW - 10 * 86400,))
            for uid, offset, registered in [(UID, -9, 1), (101, -9, 1), (102, -9, 0), (103, -1, 1), (104, 0, 1)]:
                c.execute('INSERT INTO engagement_people VALUES(?,?,?,?)', (uid, NOW + offset * 86400, day(offset), registered))
                c.execute('INSERT INTO engagement_activity VALUES(?,?,?)', (uid, day(offset), NOW + offset * 86400))
            for uid, offset in [(101, -8), (101, -2), (102, 0), (103, 0)]:
                c.execute('INSERT INTO engagement_activity VALUES(?,?,?)', (uid, day(offset), NOW + offset * 86400))
            c.commit()
        for uid, offset, value, user in [(UID, -5, 1200, 101), (UID, -1, 200, 102), (OTHER, -1, 9000, 103),
                                         (UID, 0, 300, 104), (UID, 1, 9900, 105)]:
            db.conn.execute('INSERT INTO tgrass_ops(bot_id,tg_user_id,offer_id,owner_id,reward_kop,created_at) '
                            'VALUES(?,?,?,?,?,?)',
                            (bid, user, user, uid, value, NOW + offset * 86400))
        db.conn.execute('INSERT INTO unsubscribe_penalties(provider,bot_id,op_id,tg_user_id,offer_key,amount,owner_id,created_at)'
                        'VALUES(?,?,?,?,?,?,?,?)', ('tgrass', bid, 1, 101, 'fixture', 500, UID, NOW - 86400))
        yield db, cfg, bid, child


def read(setup, uid=UID, period='30'):
    db, cfg, bid, _ = setup
    return analytics.report(db, cfg, uid, {'bot_id': str(bid), 'period': period}, now=NOW)


def test_calendar_and_retention(setup):
    a = read(setup)['audience']
    assert a['active'] == {'1': 3, '7': 4, '30': 4}
    assert a['retention'] == {'1': {'eligible': 2, 'returned': 1}, '7': {'eligible': 2, 'returned': 1}}
    assert len(a['points']) == 30
    assert a['points'][0]['active'] is None
    assert a['points'][-11]['partial'] and a['points'][-11]['active'] == 0
    assert a['points'][-10]['observed'] == 2 and a['points'][-10]['registered'] == 1
    assert a['points'][-1]['active'] == 3 and a['points'][-1]['partial']
    assert len(read(setup, period='7')['audience']['points']) == 7
    assert read(setup, period='7')['audience']['retention'] == a['retention']
    assert a['observed'] == 4 and a['registered'] == 3


def test_finance_scope_negative_day_and_no_writes(setup):
    db, _, _, child = setup
    before = db.conn.total_changes, child.read_bytes()
    result = read(setup)
    f = result['finance']
    assert f['net'] == '12 ₽'
    assert f['points'][-2]['net_kop'] == -300
    assert f['points'][-1]['net_kop'] == 300
    assert f['networks'][0] == {'name': 'TGrass', 'count': 3, 'credited': '17 ₽', 'penalties': '5 ₽', 'net': '12 ₽'}
    assert f['scenario']['days'] == 29
    assert before == (db.conn.total_changes, child.read_bytes())
    assert 'fixture-private' not in json.dumps(result)


@pytest.mark.parametrize('uid', [OTHER, ADMIN])
def test_foreign_even_admin_denied(setup, uid):
    with pytest.raises(miniapp_views.AccessDenied):
        read(setup, uid)


@pytest.mark.parametrize('period', ['all', '0', 7, None, [], '31'])
def test_invalid_period(setup, period):
    with pytest.raises(miniapp_views.InvalidRequest):
        read(setup, period=period)


def test_transfer_isolated_and_stale_config(setup):
    db, _, bid, _ = setup
    db.conn.execute('UPDATE bots SET owner_id=? WHERE id=?', (OTHER, bid))
    with pytest.raises(miniapp_views.AccessDenied):
        read(setup)
    d = read(setup, OTHER)
    assert d['finance']['net'] == '90 ₽'
    assert d['audience']['status'] == 'unavailable'


def test_missing_or_corrupt_child_not_zero(setup):
    _, _, _, child = setup
    child.unlink()
    assert read(setup)['audience']['status'] == 'missing'
    child.write_bytes(b'bad sqlite file')
    assert read(setup)['audience']['status'] == 'error'


def test_symlink_is_not_read(setup, tmp_path):
    _, _, _, child = setup
    target = tmp_path / 'outside.db'
    child.rename(target)
    child.symlink_to(target)
    assert read(setup)['audience']['status'] == 'unavailable'


def test_no_scenario_for_recent_bot(setup):
    db, _, bid, _ = setup
    db.conn.execute('UPDATE bots SET created_at=? WHERE id=?', (NOW, bid))
    assert read(setup)['finance']['scenario'] is None


def test_transfer_during_read_is_rechecked(setup, monkeypatch):
    db, _, bid, _ = setup
    original = analytics.audience

    def race(*args):
        result = original(*args)
        db.conn.execute('UPDATE bots SET owner_id=? WHERE id=?', (OTHER, bid))
        return result

    monkeypatch.setattr(analytics, 'audience', race)
    with pytest.raises(miniapp_views.AccessDenied):
        read(setup)


async def test_real_http(setup):
    db, cfg, bid, _ = setup
    allowed = True

    async def gate(uid):
        return allowed

    async with TestClient(TestServer(miniapp.make_app(db, cfg, gate))) as client:
        async def req(uid=UID, **extra):
            body = {'init_data': fixtures.signed(uid), 'bot_id': str(bid), 'period': '30', **extra}
            return await client.post('/miniapp/analytics', json=body, headers={'Origin': fixtures.ORIGIN})

        res = await req()
        assert res.status == 200 and (await res.json())['bot_id'] == str(bid)
        assert res.headers['Cache-Control'] == 'no-store, private'
        assert (await req(OTHER)).status == 403
        assert (await req(ADMIN)).status == 403
        assert (await req(uid_override=OTHER)).status == 400
        assert (await req(init_data=fixtures.signed(stamp=int(time.time()) - 901))).status == 401
        allowed = False
        assert (await req()).status == 403
