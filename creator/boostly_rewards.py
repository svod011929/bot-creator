"""Conservative settlement for the single Boostly hub, in integer kopecks.

The provider's task confirmation is not a payment. New rewards are held until
an explicit paid event and the guarantee period have passed. Historical credits
are not rewritten; ambiguous attribution and late reversals require review.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from creator.db import now

if TYPE_CHECKING:
    from creator.db import DB

GUARANTEE_SECONDS = 3 * 86400
MALFORMED_KEY = 'events_malformed_financial'
REVIEWED_KEY = 'events_malformed_reviewed'


def ensure_schema(db: DB) -> None:
    with db.tx() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS boostly_rewards (
                tg_user_id INTEGER NOT NULL,
                task_id TEXT NOT NULL,
                bot_id INTEGER,
                owner_id INTEGER,
                reward_kop INTEGER NOT NULL CHECK(reward_kop>=0),
                status TEXT NOT NULL CHECK(status IN ('held','released','cancelled','review')),
                reason TEXT,
                confirmed_at INTEGER NOT NULL,
                eligible_at INTEGER NOT NULL,
                paid_at INTEGER,
                publisher_minor INTEGER,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY(tg_user_id, task_id)
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS ix_boostly_rewards_due ON boostly_rewards(status,eligible_at,paid_at)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_boostly_rewards_owner ON boostly_rewards(owner_id,bot_id)")
        # Non-unique: older versions may have credited the same hub task to multiple bots.
        c.execute("CREATE INDEX IF NOT EXISTS ix_boostly_ops_hub_task ON boostly_ops(tg_user_id,task_id)")


def observe(db: DB, uid: int, task_id: str, reward: int, *, event: str = 'confirmed',
            release_at: int = 0, publisher_minor: int | None = None, checked_bot: int | None = None,
            ts: int | None = None) -> str:
    """Record evidence, never credit money. Called inside the same tx as event receipt."""
    ts = now() if ts is None else ts
    if uid <= 0 or not task_id or event not in {'confirmed', 'paid', 'cancelled'}:
        raise ValueError('invalid Boostly reward observation')
    with db.tx() as c:
        row = c.execute('SELECT * FROM boostly_rewards WHERE tg_user_id=? AND task_id=?', (uid, task_id)).fetchone()
        shown = c.execute(
            'SELECT s.bot_id,b.owner_id,b.deleted,p.status FROM boostly_shown s '
            'LEFT JOIN bots b ON b.id=s.bot_id LEFT JOIN boostly_bots p ON p.bot_id=s.bot_id '
            'WHERE s.tg_user_id=? AND s.task_id=?', (uid, task_id),
        ).fetchall()
        # A child check cannot claim a task that was never issued to that child.
        if checked_bot is not None and not any(s['bot_id'] == checked_bot for s in shown):
            return 'unattributed'
        if row:
            if event == 'cancelled' and row['status'] in {'held', 'released'}:
                state = 'cancelled' if row['status'] == 'held' else 'review'
                reason = 'provider_cancelled' if state == 'cancelled' else 'cancelled_after_release'
                c.execute('UPDATE boostly_rewards SET status=?,reason=?,updated_at=? WHERE tg_user_id=? AND task_id=?',
                          (state, reason, ts, uid, task_id))
                return state
            if row['status'] != 'held':
                return str(row['status'])
            # The amount and attribution are fixed at the first observation. Repeated checks
            # cannot shorten the hold, extend the three-day baseline, or pay again.
            if event == 'paid' and (publisher_minor is None or publisher_minor <= 0):
                c.execute("UPDATE boostly_rewards SET status='review',reason='missing_paid_amount',updated_at=? "
                          'WHERE tg_user_id=? AND task_id=?', (ts, uid, task_id))
                return 'review'
            c.execute('UPDATE boostly_rewards SET eligible_at=MAX(eligible_at,?), '
                      'paid_at=COALESCE(paid_at,?),publisher_minor=COALESCE(?,publisher_minor),updated_at=? '
                      'WHERE tg_user_id=? AND task_id=?',
                      (release_at, ts if event == 'paid' else None,
                       publisher_minor if event == 'paid' else None, ts, uid, task_id))
            return 'held'
        legacy = c.execute('SELECT bot_id,owner_id,reward_kop FROM boostly_ops WHERE tg_user_id=? AND task_id=?',
                           (uid, task_id)).fetchall()
        bot = owner = None
        amount = max(0, int(reward))
        status, reason = 'held', None
        if legacy:
            # Do not recreate or automatically debit old credits, even on a different child.
            if event != 'cancelled':
                return 'legacy'
            status, reason = 'review', 'legacy_cancelled'
            amount = sum(r['reward_kop'] for r in legacy)
            if len(legacy) == 1:
                bot, owner = legacy[0]['bot_id'], legacy[0]['owner_id']
        elif event == 'cancelled':
            status, reason = 'cancelled', 'provider_cancelled'
        elif len(shown) != 1:
            status, reason = 'review', 'ambiguous_attribution' if shown else 'missing_attribution'
        elif shown[0]['owner_id'] is None or shown[0]['deleted'] or shown[0]['status'] != 'approved':
            status, reason = 'review', 'inactive_attribution'
        else:
            bot, owner = shown[0]['bot_id'], shown[0]['owner_id']
            if event == 'paid' and (publisher_minor is None or publisher_minor <= 0):
                status, reason = 'review', 'missing_paid_amount'
        c.execute('INSERT INTO boostly_rewards(tg_user_id,task_id,bot_id,owner_id,reward_kop,status,reason,'
                  'confirmed_at,eligible_at,paid_at,publisher_minor,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                  (uid, task_id, bot, owner, amount, status, reason, ts, max(ts + GUARANTEE_SECONDS, release_at),
                   ts if event == 'paid' else None, publisher_minor if event == 'paid' else None, ts))
        return status


def settle_due(db: DB, *, ts: int | None = None, limit: int = 500) -> int:
    """Credit due rewards once; run only after a successful, fully drained event poll."""
    ts = now() if ts is None else ts
    released = 0
    with db.tx() as c:
        if unreviewed_malformed_count(db):
            return 0
        rows = c.execute("SELECT * FROM boostly_rewards WHERE status='held' AND paid_at IS NOT NULL "
                         'AND eligible_at<=? ORDER BY eligible_at,tg_user_id,task_id LIMIT ?', (ts, limit)).fetchall()
        for row in rows:
            uid, task = row['tg_user_id'], row['task_id']
            if c.execute('SELECT 1 FROM boostly_ops WHERE tg_user_id=? AND task_id=?', (uid, task)).fetchone():
                c.execute("UPDATE boostly_rewards SET status='review',reason='existing_credit',updated_at=? "
                          'WHERE tg_user_id=? AND task_id=?', (ts, uid, task))
                continue
            if not c.execute('SELECT 1 FROM users WHERE id=?', (row['owner_id'],)).fetchone():
                c.execute("UPDATE boostly_rewards SET status='review',reason='missing_owner',updated_at=? "
                          'WHERE tg_user_id=? AND task_id=?', (ts, uid, task))
                continue
            c.execute('INSERT INTO boostly_ops(bot_id,tg_user_id,task_id,owner_id,reward_kop,created_at) VALUES(?,?,?,?,?,?)',
                      (row['bot_id'], uid, task, row['owner_id'], row['reward_kop'], ts))
            if row['reward_kop']:
                db._change_balance(c, row['owner_id'], row['reward_kop'], 'boostly',
                                   f"Boostly: задание в боте ID {row['bot_id']}", allow_negative=True)
            c.execute("UPDATE boostly_rewards SET status='released',updated_at=? WHERE tg_user_id=? AND task_id=?",
                      (ts, uid, task))
            released += 1
    return released


@dataclass(frozen=True)
class RewardSummary:
    awaiting_payment: int
    awaiting_payment_kop: int
    paid_held: int
    paid_held_kop: int
    cancelled: int
    review: int
    released: int
    released_kop: int


def summary(db: DB, *, owner_id: int | None = None, bot_id: int | None = None) -> RewardSummary:
    """Read-only snapshot. An owner query must also scope by the original owner."""
    if (owner_id is None) != (bot_id is None):
        raise ValueError('owner and bot scope must be supplied together')
    where, args = ('', ()) if owner_id is None else (' WHERE owner_id=? AND bot_id=?', (owner_id, bot_id))
    r = db.one("SELECT COALESCE(SUM(status='held' AND paid_at IS NULL),0),"
               "COALESCE(SUM(CASE WHEN status='held' AND paid_at IS NULL THEN reward_kop END),0),"
               "COALESCE(SUM(status='held' AND paid_at IS NOT NULL),0),"
               "COALESCE(SUM(CASE WHEN status='held' AND paid_at IS NOT NULL THEN reward_kop END),0),"
               "COALESCE(SUM(status='cancelled'),0),COALESCE(SUM(status='review'),0),"
               "COALESCE(SUM(status='released'),0),"
               "COALESCE(SUM(CASE WHEN status='released' THEN reward_kop END),0) FROM boostly_rewards" + where, *args)
    return RewardSummary(*map(int, r))


def review_page(db: DB, page: int = 0, size: int = 10) -> tuple[list, int, int]:
    """Bounded admin review queue; no raw payload, task URL or external secret."""
    total = db.scalar("SELECT COUNT(*) FROM boostly_rewards WHERE status='review'") or 0
    pages = max(1, (total + size - 1) // size)
    page = max(0, min(page, pages - 1))
    rows = db.all("SELECT bot_id,owner_id,tg_user_id,task_id,reward_kop,reason,updated_at FROM boostly_rewards "
                  "WHERE status='review' ORDER BY updated_at DESC,tg_user_id,task_id LIMIT ? OFFSET ?", size, page * size)
    return rows, page, pages


def record_poll(db: DB, *, drained: bool, ts: int | None = None) -> None:
    """Store successful poll watermarks atomically with processing (no payload or key)."""
    ts = now() if ts is None else ts
    keys = ('events_last_poll_at', 'events_last_drained_at') if drained else ('events_last_poll_at',)
    with db.tx() as c:
        c.executemany('INSERT INTO boostly_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value '
                      'WHERE CAST(boostly_meta.value AS INTEGER)<CAST(excluded.value AS INTEGER)',
                      [(key, str(ts)) for key in keys])


def poll_health(db: DB) -> tuple[int, int, int]:
    """Last successful poll, last complete poll, and historical duplicate task groups."""
    marks = {r['key']: int(r['value']) for r in db.all(
        "SELECT key,value FROM boostly_meta WHERE key IN ('events_last_poll_at','events_last_drained_at')"
    ) if str(r['value']).isdigit()}
    duplicates = db.scalar('SELECT COUNT(*) FROM (SELECT 1 FROM boostly_ops '
                           'GROUP BY tg_user_id,task_id HAVING COUNT(*)>1)')
    return marks.get('events_last_poll_at', 0), marks.get('events_last_drained_at', 0), duplicates


def record_malformed(db: DB, raw: object, *, kind: str, reason: str, sequence: int | None = None,
                     event_id: str | None = None) -> bool:
    """Journal a malformed financial/unknown event for manual review; never moves money.

    Deduplicated by the provider event id (or a content hash) so re-fetching the
    same row does not inflate the review counter. Stores no raw payload.
    """
    body = event_id or json.dumps(raw, sort_keys=True, default=str, ensure_ascii=True)
    key = 'malformed:' + hashlib.sha256(body.encode('utf-8', 'surrogatepass')).hexdigest()
    with db.tx() as c:
        # Recognize the previous VPS journal format without re-recording raw provider identifiers.
        legacy_body = json.dumps(raw, sort_keys=True, default=str, ensure_ascii=False) if not event_id else None
        legacy = (f'malformed:{event_id}'[:200] if event_id else
                  'malformed:' + hashlib.sha256(legacy_body.encode('utf-8', 'surrogatepass')).hexdigest()[:40])
        try:
            legacy.encode('utf-8')
        except UnicodeEncodeError:
            pass
        else:
            if c.execute('SELECT 1 FROM boostly_events WHERE event_id=?', (legacy,)).fetchone():
                return False
        fresh = db.boostly_record_event(key, sequence, f'invalid:{reason}:{kind}'[:64], None, None)
        if fresh:
            c.execute("INSERT INTO boostly_meta(key,value) VALUES(?,'1') ON CONFLICT(key) DO UPDATE SET "
                      'value=CAST(CAST(boostly_meta.value AS INTEGER)+1 AS TEXT)', (MALFORMED_KEY,))
    return fresh


def malformed_count(db: DB) -> int:
    """Number of malformed financial/unknown events journalled for review."""
    value = db.scalar('SELECT value FROM boostly_meta WHERE key=?', MALFORMED_KEY)
    return int(value) if str(value or '').isdigit() else 0


def unreviewed_malformed_count(db: DB) -> int:
    reviewed = db.scalar('SELECT value FROM boostly_meta WHERE key=?', REVIEWED_KEY)
    total = malformed_count(db)
    reviewed = int(reviewed) if str(reviewed or '').isdigit() else 0
    return total - reviewed if 0 <= reviewed <= total else total


def acknowledge_malformed(db: DB, expected_count: int) -> bool:
    """Explicit operator attestation after reconciliation; no automatic money movement."""
    with db.tx() as c:
        total = malformed_count(db)
        if expected_count <= 0 or total != expected_count or not unreviewed_malformed_count(db):
            return False
        c.executemany('INSERT INTO boostly_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                      [(REVIEWED_KEY, str(total)), ('events_malformed_reviewed_at', str(now()))])
    return True
