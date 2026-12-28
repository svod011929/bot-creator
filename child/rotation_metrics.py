"""Best-effort daily counters for sponsor routing. No user identifiers or secrets."""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS sponsor_metrics_meta (
    id INTEGER PRIMARY KEY CHECK(id=1), started_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sponsor_metrics_daily (
    day TEXT NOT NULL, provider TEXT NOT NULL, operation TEXT NOT NULL, outcome TEXT NOT NULL,
    calls INTEGER NOT NULL, offers INTEGER NOT NULL, duration_ms INTEGER NOT NULL,
    PRIMARY KEY(day,provider,operation,outcome)
);
"""


def initialize(db, now):
    try:
        with db.lock:
            db.conn.executescript(SCHEMA)
            db.exec('INSERT OR IGNORE INTO sponsor_metrics_meta(id,started_at) VALUES(1,?)', int(now))
    except (sqlite3.Error, ValueError, OverflowError):
        log.debug('sponsor metrics initialization unavailable')


def record(db, now, provider, operation, outcome, offers, duration_ms):
    if (provider not in ('tgrass', 'piarflow') or operation not in ('fetch', 'verify')
            or outcome not in ('offers', 'complete', 'empty', 'error', 'backoff')):
        return
    try:
        day = datetime.fromtimestamp(now, timezone(timedelta(hours=3))).date().isoformat()
        db.exec('INSERT INTO sponsor_metrics_daily(day,provider,operation,outcome,calls,offers,duration_ms) '
                'VALUES(?,?,?,?,1,?,?) ON CONFLICT(day,provider,operation,outcome) DO UPDATE SET '
                'calls=calls+1,offers=offers+excluded.offers,duration_ms=duration_ms+excluded.duration_ms',
                day, provider, operation, outcome, min(5, max(0, offers)), min(600000, max(0, duration_ms)))
    except (sqlite3.Error, ValueError, OverflowError, OSError):
        # Telemetry failure must not change settlement or force a provider retry.
        log.debug('sponsor metrics write unavailable')
