"""Cohort analytics, task separation, telemetry and no write access in Mini App."""
from contextlib import closing
from datetime import datetime
from types import SimpleNamespace

import pytest

from child import rotation_metrics
from child.db import ChildDB
from child.piarflow import SCHEMA as PF_SCHEMA
from child.sponsor_rotation import BatchResult, SponsorRouter
from child.task_center import SCHEMA as TASK_SCHEMA
from child.tgrass import SCHEMA as TG_SCHEMA
from creator import miniapp_analytics as analytics
from creator.monetization_analytics import report

NOW = int(datetime(2026, 12, 13, 12, tzinfo=analytics.TZ).timestamp())


@pytest.fixture
def child(tmp_path):
    path = tmp_path / 'bot.db'
    with closing(ChildDB(path).conn) as conn:
        conn.executescript(TG_SCHEMA + PF_SCHEMA + TASK_SCHEMA)
    db = ChildDB(path)
    try:
        yield db, path
    finally:
        db.conn.close()


def read(path):
    dates, start = analytics.calendar(NOW, 7)
    return report(path, 1, dates, start, NOW, analytics.snapshot, analytics.TZ)


def test_cohort_excludes_owner_voluntary_future_and_old(child):
    db, path = child
    for uid, oid, ts in ((2, 1, NOW - 10), (3, 2, NOW - 10), (4, 3, NOW - 10), (1, 4, NOW - 10),
                         (2, 5, NOW - 10), (2, 6, NOW + 1), (2, 7, NOW - 10 * 86400)):
        db.exec('INSERT INTO tgrass_shown(user_id,offer_id,shown_at) VALUES(?,?,?)', uid, oid, ts)
    for uid, oid, fake, ts in ((2, 1, 0, NOW), (3, 2, 1, NOW), (4, 3, 0, NOW + 1), (2, 5, 0, NOW)):
        db.exec('INSERT INTO tgrass_done(user_id,offer_id,fake,created_at) VALUES(?,?,?,?)', uid, oid, fake, ts)
    db.exec("INSERT INTO voluntary_tgrass(user_id,offer_id,title,link,reward,issued_at,expires_at,finished_at,status) "
            "VALUES(2,5,'voluntary','https://t.me/a',25,?,?,?,'paid')", NOW - 10, NOW + 10, NOW)
    db.exec("INSERT INTO voluntary_tgrass(user_id,offer_id,title,link,reward,issued_at,expires_at,status) "
            "VALUES(2,8,'pending','https://t.me/b',50,?,?,'pending')", NOW - 10, NOW + 100)
    db.exec("INSERT INTO pf_shown VALUES(3,'https://t.me/a',?)", NOW - 10)
    db.exec("INSERT INTO pf_done(user_id,link,counted,created_at) VALUES(3,'https://t.me/a',0,?)", NOW)
    before = db.conn.total_changes
    d = read(path)
    assert d['networks'][0] == {'name': 'TGrass', 'status': 'ok', 'issued': 3, 'counted': 1, 'other': 1,
                                 'conversion_pct': 33.3}
    assert d['networks'][1]['other'] == 1 and d['networks'][1]['conversion_pct'] == 0
    assert d['tasks'] == {'status': 'ok', 'issued': 2, 'converted': 1, 'paid': 1, 'reward': '0.25',
                          'pending': 1, 'reserved': '0.5'}
    assert d['rotation']['status'] == 'not_started'
    assert db.conn.total_changes == before
    assert 'https://' not in str(d)


def test_rotation_counts_and_unknown_period(child):
    db, path = child
    rotation_metrics.initialize(db, NOW - 60)
    for outcome, duration in (('offers', 12), ('empty', 8), ('error', 10), ('backoff', 0)):
        rotation_metrics.record(db, NOW, 'tgrass', 'fetch', outcome, 0, duration)
    rotation_metrics.record(db, NOW, 'piarflow', 'verify', 'complete', 0, 40)
    d = read(path)['rotation']
    assert d['partial'] and d['started_at'] == NOW - 60
    assert d['networks'][0] == {'name': 'TGrass', 'calls': 3, 'fetch': 3, 'with_offers': 1, 'errors': 1,
                                 'backoff': 1, 'mean_ms': 10}
    assert d['networks'][1]['mean_ms'] == 40


async def test_actual_router_records_outcomes_and_metrics_failure_is_nonfatal(child):
    db, path = child

    class Gate:
        async def rotation_fetch(self, _user, _limit):
            return BatchResult('empty')

    router = SponsorRouter(db, {'tgrass': Gate(), 'piarflow': Gate()}, clock=lambda: NOW)
    assert await router.route(SimpleNamespace(id=2)) is None
    assert read(path)['rotation']['networks'][0]['fetch'] == 1
    db.exec('DROP TABLE sponsor_metrics_daily')
    assert await router.route(SimpleNamespace(id=3)) is None
    assert read(path)['rotation']['status'] == 'error'


def test_missing_or_corrupt_not_zero(tmp_path):
    path = tmp_path / 'missing'
    assert read(path)['status'] == 'unavailable'
    path.write_bytes(b'bad sqlite')
    assert read(path)['status'] == 'error'
