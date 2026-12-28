"""Bounded owner-only aggregate reports; no writes, personal rows or provider calls."""
from __future__ import annotations

import asyncio
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from child.files import read_config
from creator import miniapp_views as views
from creator.monetization import NETWORKS
from creator.monetization_analytics import report as monetization_report
from creator.money import rub

TZ = ZoneInfo('Europe/Moscow')


@contextmanager
def snapshot(path: Path):
    with_connection = sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True, timeout=0.25)
    try:
        deadline = time.monotonic() + 0.5
        with_connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        with_connection.execute('PRAGMA query_only=ON')
        with_connection.execute('BEGIN')
        yield with_connection
    finally:
        with_connection.close()


def calendar(now, days):
    today = datetime.fromtimestamp(now, TZ).date()
    dates = [today - timedelta(days=i) for i in range(days - 1, -1, -1)]
    start = int(datetime.combine(dates[0], datetime.min.time(), TZ).timestamp())
    return dates, start


def audience(path, uid, dates, now):
    """Days before observation are unknown; first and current days are marked partial."""
    if not path.is_file():
        return {'status': 'missing'}
    try:
        with snapshot(path) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            required = {'engagement_meta', 'engagement_people', 'engagement_activity'}
            if not required & tables:
                return {'status': 'not_started'}
            if not required <= tables:
                return {'status': 'error'}
            meta = conn.execute('SELECT version,started_at FROM engagement_meta WHERE id=1').fetchone()
            if not meta or meta[0] != 1 or not 0 <= meta[1] <= now:
                return {'status': 'error'}
            started = datetime.fromtimestamp(meta[1], TZ).date()
            first, last = dates[0].isoformat(), dates[-1].isoformat()
            args = (first, last, now, uid)
            daily = dict(conn.execute('SELECT day,COUNT(*) FROM engagement_activity '
                                      'WHERE day BETWEEN ? AND ? AND first_at<=? AND user_id<>? GROUP BY day', args))
            new = {day: (n, reg) for day, n, reg in conn.execute(
                'SELECT first_day,COUNT(*),COALESCE(SUM(registered_here),0) FROM engagement_people '
                'WHERE first_day BETWEEN ? AND ? AND first_at<=? AND user_id<>? GROUP BY first_day', args)}
            active = {}
            for days in (1, 7, 30):
                since = (dates[-1] - timedelta(days=days - 1)).isoformat()
                active[str(days)] = conn.execute('SELECT COUNT(DISTINCT user_id) FROM engagement_activity '
                                                'WHERE day BETWEEN ? AND ? AND first_at<=? AND user_id<>?',
                                                (since, last, now, uid)).fetchone()[0]
            retention = {}
            for lag in (1, 7):
                end = dates[-1] - timedelta(days=lag + 1)
                n, returned = conn.execute(
                    'SELECT COUNT(*),COALESCE(SUM(EXISTS(SELECT 1 FROM engagement_activity a WHERE a.user_id=p.user_id '
                    'AND a.day=date(p.first_day,?) AND a.first_at<=?)),0) FROM engagement_people p '
                    'WHERE p.first_day BETWEEN ? AND ? AND p.first_at<=? AND p.user_id<>?',
                    (f'+{lag} day', now, max(started, dates[-1] - timedelta(days=30)).isoformat(),
                     end.isoformat(), now, uid)).fetchone()
                retention[str(lag)] = {'eligible': n, 'returned': returned}
            points = []
            for day in dates:
                key = day.isoformat()
                n, reg = new.get(key, (0, 0))
                points.append({'day': key, 'active': daily.get(key, 0) if day >= started else None,
                               'observed': n if day >= started else None, 'registered': reg if day >= started else None,
                               'partial': day in (started, dates[-1])})
            return {'status': 'ok', 'started_at': meta[1], 'active': active, 'retention': retention, 'points': points,
                    'observed': sum(p['observed'] or 0 for p in points),
                    'registered': sum(p['registered'] or 0 for p in points)}
    except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError):
        return {'status': 'error'}


def finance(path, uid, bid, dates, start, now, day_price):
    """Personal credits less unsubscribe corrections; not cash flow or business profit."""
    try:
        with snapshot(path) as conn:
            points = {d.isoformat(): 0 for d in dates}
            networks = []
            for key, name, table in NETWORKS:
                # Moscow has a fixed UTC+3 offset over the contemporary report window.
                credits = conn.execute(f"SELECT date(created_at,'unixepoch','+3 hours'),COUNT(*),SUM(reward_kop) FROM {table} "
                                       'WHERE bot_id=? AND owner_id=? AND created_at>=? AND created_at<=? GROUP BY 1',
                                       (bid, uid, start, now)).fetchall()
                penalties = conn.execute("SELECT date(created_at,'unixepoch','+3 hours'),SUM(amount) "
                                         "FROM unsubscribe_penalties "
                                         'WHERE bot_id=? AND owner_id=? AND provider=? AND created_at>=? '
                                         'AND created_at<=? GROUP BY 1',
                                         (bid, uid, key, start, now)).fetchall()
                for day, _, amount in credits:
                    points[day] += amount
                for day, amount in penalties:
                    points[day] -= amount
                gross, deducted = sum(r[2] for r in credits), sum(r[1] for r in penalties)
                networks.append({'name': name, 'count': sum(r[1] for r in credits), 'credited': rub(gross),
                                 'penalties': rub(deducted), 'net': rub(gross - deducted)})
            paid = conn.execute("SELECT date(paid,'unixepoch','+3 hours'),COUNT(*),SUM(publisher) FROM net_sources "
                                "WHERE bot=? AND owner=? AND paid>=? AND paid<=? GROUP BY 1",
                                (bid, uid, start, now)).fetchall()
            for day, _, amount in paid:
                points[day] += amount
            if paid:
                total = rub(sum(r[2] for r in paid))
                networks.append(dict(name="Сеть Креатора", count=sum(r[1] for r in paid),
                                     credited=total, penalties=rub(0), net=total))
            net = sum(points.values())
            # Scenario, not forecast: repeat the mean of the selected closed days.
            closed = list(points.values())[:-1]
            scenario = None
            if closed and day_price is not None and day_price >= 0:
                monthly = sum(closed) * 30 // len(closed)
                scenario = {'credits': rub(monthly), 'hosting': rub(day_price * 30),
                            'difference': rub(monthly - day_price * 30), 'days': len(closed)}
            return {'status': 'ok', 'net': rub(net), 'networks': networks, 'scenario': scenario,
                    'points': [{'day': day, 'net_kop': value, 'net': rub(value)} for day, value in points.items()]}
    except (sqlite3.Error, OSError, TypeError, ValueError, KeyError, OverflowError):
        return {'status': 'error'}


def checked_path(cfg, row):
    path = cfg.bots_dir / str(row['id'])
    try:
        if path.is_symlink() or path.resolve() != cfg.bots_dir.resolve() / str(row['id']):
            return None
        if any((path / n).is_symlink() for n in ('config.json', 'bot.db', 'bot.db-wal', 'bot.db-shm', 'bot.db-journal')):
            return None
        config = read_config(path)
        if not isinstance(config, dict) or type(config.get('owner_id')) is not int:
            return None
        if any(config.get(k) != row[k] for k in ('owner_id', 'template', 'token', 'username')):
            return None
        if 'bot_id' in config and (type(config['bot_id']) is not int or config['bot_id'] != row['id']):
            return None
        return path / 'bot.db'
    except (OSError, ValueError, TypeError):
        return None


@dataclass(frozen=True)
class ReportInput:
    uid: int
    bid: int
    days: int
    stamp: int
    path: Path | None
    main_path: Path
    day_price: int | None
    created_at: int


def prepare_report(db, cfg, uid, body, *, now=None):
    """Authorize on the event loop; do not hand the writer connection or bot token to a thread."""
    views.authorize(db, cfg, uid)
    if set(body) != {'bot_id', 'period'}:
        raise views.InvalidRequest
    bid = views._id(body, 'bot_id')
    days = int(views._enum(body, 'period', ('7', '30'), '30'))
    row = db.bot(bid)
    if row is None or row['owner_id'] != uid:
        raise views.AccessDenied
    stamp = int(time.time()) if now is None else now
    request = ReportInput(uid, bid, days, stamp, checked_path(cfg, row), Path(db.path),
                          views._price(db, cfg, 'HOSTING_DAY_PRICE'), row['created_at'])
    return request, row


def calculate_report(request: ReportInput):
    """Only independent, short-lived, read-only SQLite connections in the worker thread."""
    dates, start = calendar(request.stamp, request.days)
    a = audience(request.path, request.uid, dates, request.stamp) if request.path is not None else {'status': 'unavailable'}
    f = finance(request.main_path, request.uid, request.bid, dates, start, request.stamp, request.day_price)
    if f.get('scenario') and request.created_at > start:
        f['scenario'] = None
    m = monetization_report(request.path, request.uid, dates, start, request.stamp, snapshot, TZ)
    return a, f, m


def finish_report(db, cfg, request: ReportInput, row, calculated):
    # A transfer/deletion or a replaced bot identity cannot leak a stale projection.
    views.authorize(db, cfg, request.uid)
    latest = db.bot(request.bid)
    if latest is None or any(latest[k] != row[k] for k in ('owner_id', 'template', 'token', 'username')):
        raise views.AccessDenied
    a, f, m = calculated
    if request.path is not None and checked_path(cfg, latest) != request.path:
        a = {'status': 'unavailable'}
        m = {'status': 'unavailable'}
    return {'bot_id': str(request.bid), 'username': views._username(row['username']), 'period': str(request.days),
            'audience': a, 'finance': f, 'monetization': m}


def report(db, cfg, uid, body, *, now=None):
    request, row = prepare_report(db, cfg, uid, body, now=now)
    return finish_report(db, cfg, request, row, calculate_report(request))


class ReportBusy(Exception):
    pass


class ReportPool:
    """No unbounded executor queue. A disconnected request does not release a running slot."""

    def __init__(self, limit: int = 2):
        if type(limit) is not int or limit < 1:
            raise ValueError('Invalid report limit')
        self.limit = limit
        self._active: set[asyncio.Task] = set()
        self._closed = False

    def _finished(self, task):
        self._active.discard(task)
        # Retrieve exceptions even when the HTTP client has disconnected.
        if not task.cancelled():
            task.exception()

    async def run(self, request: ReportInput):
        if self._closed or len(self._active) >= self.limit:
            raise ReportBusy
        task = asyncio.create_task(asyncio.to_thread(calculate_report, request))
        self._active.add(task)
        task.add_done_callback(self._finished)
        return await asyncio.shield(task)

    async def close(self):
        self._closed = True
        if self._active:
            await asyncio.gather(*(asyncio.shield(task) for task in tuple(self._active)), return_exceptions=True)
