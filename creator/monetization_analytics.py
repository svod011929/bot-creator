"""Local aggregate-only sponsor funnel and voluntary rewards, independent of financial settlement."""
from __future__ import annotations

import sqlite3
from datetime import datetime

from child.money import fmt


def _cohort(conn, tables, name, uid, start, now):
    if name == 'tgrass':
        shown, done, key = 'tgrass_shown', 'tgrass_done', 'offer_id'
        confirmed, rejected = 'd.fake=0', 'd.fake<>0'
        # Voluntary tasks share the TGrass settlement tables but are not mandatory sponsors.
        exclude = (' AND NOT EXISTS(SELECT 1 FROM voluntary_tgrass v WHERE v.user_id=s.user_id '
                   'AND v.offer_id=s.offer_id)') if 'voluntary_tgrass' in tables else ''
    else:
        shown, done, key = 'pf_shown', 'pf_done', 'link'
        confirmed, rejected = 'd.counted=1', 'd.counted<>1'
        exclude = ''
    if not {shown, done} & tables:
        return {'status': 'not_started'}
    if not {shown, done} <= tables:
        return {'status': 'error'}
    n, ok, other = conn.execute(
        f'SELECT COUNT(*),COALESCE(SUM(CASE WHEN {confirmed} THEN 1 ELSE 0 END),0),'
        f'COALESCE(SUM(CASE WHEN {rejected} THEN 1 ELSE 0 END),0) '
        f'FROM {shown} s LEFT JOIN {done} d ON d.user_id=s.user_id AND d.{key}=s.{key} '
        'AND d.created_at>=s.shown_at AND d.created_at<=? '
        'WHERE s.shown_at BETWEEN ? AND ? AND s.user_id<>?' + exclude, (now, start, now, uid)).fetchone()
    return {'status': 'ok', 'issued': n, 'counted': ok, 'other': other,
            'conversion_pct': round(100 * ok / n, 1) if n else None}


def _rotation(conn, tables, dates, now, tz):
    required = {'sponsor_metrics_meta', 'sponsor_metrics_daily'}
    if not required & tables:
        return {'status': 'not_started'}
    if not required <= tables:
        return {'status': 'error'}
    row = conn.execute('SELECT started_at FROM sponsor_metrics_meta WHERE id=1').fetchone()
    if not row or not 0 <= row[0] <= now:
        return {'status': 'error'}
    started = datetime.fromtimestamp(row[0], tz).date()
    networks = []
    for key, name in (('tgrass', 'TGrass'), ('piarflow', 'PiarFlow')):
        rows = conn.execute('SELECT operation,outcome,SUM(calls),SUM(offers),SUM(duration_ms) '
                            'FROM sponsor_metrics_daily WHERE provider=? AND day BETWEEN ? AND ? GROUP BY 1,2',
                            (key, max(started, dates[0]).isoformat(), dates[-1].isoformat())).fetchall()
        fetch = sum(n for op, outcome, n, _, _ in rows if op == 'fetch' and outcome != 'backoff')
        calls = sum(n for _, outcome, n, _, _ in rows if outcome != 'backoff')
        supplied = sum(n for op, outcome, n, _, _ in rows if op == 'fetch' and outcome == 'offers')
        errors = sum(n for _, outcome, n, _, _ in rows if outcome == 'error')
        blocked = sum(n for _, outcome, n, _, _ in rows if outcome == 'backoff')
        elapsed = sum(ms for _, outcome, _, _, ms in rows if outcome != 'backoff')
        networks.append({'name': name, 'calls': calls, 'fetch': fetch, 'with_offers': supplied,
                         'errors': errors, 'backoff': blocked, 'mean_ms': round(elapsed / calls) if calls else None})
    return {'status': 'ok', 'started_at': row[0], 'partial': started >= dates[0], 'networks': networks}


def _tasks(conn, tables, uid, start, now):
    if 'voluntary_tgrass' not in tables:
        return {'status': 'not_started'}
    issued, converted = conn.execute('SELECT COUNT(*),COALESCE(SUM(status=\'paid\' AND finished_at<=?),0) '
                                     'FROM voluntary_tgrass WHERE issued_at BETWEEN ? AND ? AND user_id<>?',
                                     (now, start, now, uid)).fetchone()
    paid, rewards = conn.execute("SELECT COUNT(*),COALESCE(SUM(reward),0) FROM voluntary_tgrass WHERE status='paid' "
                                 'AND finished_at BETWEEN ? AND ? AND user_id<>?', (start, now, uid)).fetchone()
    pending, reserved = conn.execute("SELECT COUNT(*),COALESCE(SUM(reward),0) FROM voluntary_tgrass WHERE status='pending' "
                                     'AND issued_at<=? AND expires_at>? AND user_id<>?', (now, now, uid)).fetchone()
    return {'status': 'ok', 'issued': issued, 'converted': converted, 'paid': paid, 'reward': fmt(rewards),
            'pending': pending, 'reserved': fmt(reserved)}


def report(path, uid, dates, start, now, snapshot, tz):
    if path is None or not path.is_file():
        return {'status': 'unavailable'}
    try:
        with snapshot(path) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            networks = [{'name': title, **_cohort(conn, tables, name, uid, start, now)}
                        for name, title in (('tgrass', 'TGrass'), ('piarflow', 'PiarFlow'))]
            return {'status': 'ok', 'networks': networks, 'rotation': _rotation(conn, tables, dates, now, tz),
                    'tasks': _tasks(conn, tables, uid, start, now)}
    except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError):
        return {'status': 'error'}
