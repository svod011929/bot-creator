"""Voluntary TGrass tasks, owner-funded internal rewards, and durable reservations."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from child.money import as_minor, to_minor
from child.sponsor_rotation import MAX_SPONSORS, SponsorOffer, link_identity, select_offers
from child.tgrass_contract import confirmed_fake, observed_price, valid_offers

SUPPORTED = frozenset({'starbot', 'clicker', 'refbot', 'microtasks', 'digishop', 'gram'})
REWARD_KEY = 'tgrass_task_reward'
BUDGET_KEY = 'tgrass_task_budget'
OPEN = 'tc:open'
HISTORY = 'tc:history'
TTL = 1800
REFRESH_TTL = 60
CHECK_TTL = 10
MAX_BUDGET = 10**12  # minor units, bounds aggregate SQLite sums

SCHEMA = """
CREATE TABLE IF NOT EXISTS voluntary_tgrass (
    user_id INTEGER NOT NULL,
    offer_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    link TEXT NOT NULL,
    observed_price TEXT,
    reward INTEGER NOT NULL CHECK(reward>0),
    issued_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    checked_at INTEGER NOT NULL DEFAULT 0,
    finished_at INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK(status IN ('pending','paid','rejected','expired')),
    PRIMARY KEY(user_id,offer_id)
);
CREATE INDEX IF NOT EXISTS ix_voluntary_status_expiry ON voluntary_tgrass(status,expires_at);
CREATE INDEX IF NOT EXISTS ix_voluntary_issued ON voluntary_tgrass(issued_at);
CREATE INDEX IF NOT EXISTS ix_voluntary_finished ON voluntary_tgrass(status,finished_at);
CREATE TABLE IF NOT EXISTS voluntary_tgrass_refresh (
    user_id INTEGER PRIMARY KEY,
    next_at INTEGER NOT NULL
);
"""


@dataclass(frozen=True)
class Policy:
    reward: int = 0
    budget: int = 0

    @property
    def enabled(self) -> bool:
        return 0 < self.reward <= self.budget <= MAX_BUDGET


def policy(settings: dict) -> Policy:
    try:
        return Policy(to_minor(settings.get(REWARD_KEY, 0)), to_minor(settings.get(BUDGET_KEY, 0)))
    except (ValueError, TypeError):
        return Policy()


class TaskCenter:
    def __init__(self, gate, router, current_policy: Callable[[], Policy], *,
                 clock=time.time, user_allowed: Callable[[int], bool] = lambda uid: True):
        self.gate, self.db, self.router = gate, gate.db, router
        self.credit = self.db.add_balance
        self.current_policy, self.clock, self.user_allowed = current_policy, clock, user_allowed
        # Share the gate's per-user serialization and provider concurrency limit.
        with self.db.lock:
            self.db.conn.executescript(SCHEMA)

    def _now(self) -> int:
        return int(self.clock())

    def _eligible(self, uid: int) -> bool:
        return self.user_allowed(uid) and self.db.one(
            'SELECT 1 FROM users WHERE id=? AND banned=0 AND blocked=0', uid) is not None

    def _gate_clear(self, uid: int) -> bool:
        return self.router.voluntary_allowed(uid)

    def pending(self, uid: int):
        return self.db.all('SELECT * FROM voluntary_tgrass WHERE user_id=? AND status=\'pending\' AND expires_at>? '
                           'ORDER BY issued_at,offer_id LIMIT ?', uid, self._now(), MAX_SPONSORS)

    def history(self, uid: int):
        return self.db.all('SELECT *,CASE WHEN status=\'pending\' AND expires_at<=? THEN \'expired\' ELSE status END '
                           'AS display_status FROM voluntary_tgrass WHERE user_id=? '
                           'ORDER BY issued_at DESC,offer_id DESC LIMIT 10',
                           self._now(), uid)

    def spent(self) -> int:
        return as_minor(self.db.scalar('SELECT COALESCE(SUM(reward),0) FROM voluntary_tgrass WHERE status=\'paid\' '
                                       'OR (status=\'pending\' AND expires_at>?)', self._now()))

    def _expire(self, uid: int, ts: int) -> None:
        self.db.exec('UPDATE voluntary_tgrass SET status=\'expired\',finished_at=? '
                     'WHERE user_id=? AND status=\'pending\' AND expires_at<=?', ts, uid, ts)

    def _reserve(self, uid: int, offers: list[dict], *, preview=False):
        ts = self._now()
        p = self.current_policy()
        if not p.enabled:
            return []
        with self.db.tx():
            if not preview and (not self._eligible(uid) or not self._gate_clear(uid)):
                return []
            self._expire(uid, ts)
            if self.pending(uid):
                return self.pending(uid)
            limit = min(MAX_SPONSORS, max(0, (p.budget - self.spent()) // p.reward))
            if not limit:
                return []
            candidates = []
            by_id = {}
            # Never pay for a previously displayed mandatory or voluntary offer.
            shown = self.db.all('SELECT offer_link FROM tgrass_shown WHERE user_id=?', uid)
            links = {link_identity(r['offer_link']) for r in shown}
            links.update(link_identity(r['link']) for r in self.db.all(
                'SELECT link FROM voluntary_tgrass WHERE user_id=?', uid))
            # Also exclude known PiarFlow links, if that network has been initialized.
            if self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pf_shown'"):
                links.update(link_identity(r['link']) for r in self.db.all('SELECT link FROM pf_shown WHERE user_id=?', uid))
            for o in offers:
                oid, link = o['offer_id'], o.get('link')
                if o['subscribed'] or link_identity(link) is None or link_identity(link) in links:
                    continue
                if self.db.one('SELECT 1 FROM tgrass_shown WHERE user_id=? AND offer_id=?', uid, oid) or self.db.one(
                        'SELECT 1 FROM tgrass_done WHERE user_id=? AND offer_id=?', uid, oid) or self.db.one(
                        'SELECT 1 FROM voluntary_tgrass WHERE user_id=? AND offer_id=?', uid, oid):
                    continue
                title = o.get('name')
                if not isinstance(title, str) or not title.strip():
                    title = 'Задание TGrass'
                title = ' '.join(title.split())[:100] or 'Задание TGrass'
                cid = o.get('channel_id')
                target = str(cid) if o.get('type') == 'channel' and type(cid) in (str, int) else ''
                candidates.append(SponsorOffer(oid, link, title, target))
                by_id[oid] = o
            selected = select_offers(candidates, limit)
            if preview:
                return [dict(title=o.title, link=o.link, reward=p.reward, offer_id=o.key) for o in selected]
            for o in selected:
                price = observed_price(by_id[o.key].get('price'))
                self.db.exec('INSERT INTO voluntary_tgrass(user_id,offer_id,title,link,observed_price,reward,issued_at,'
                             'expires_at,status) VALUES(?,?,?,?,?,?,?,?,\'pending\')',
                             uid, o.key, o.title, o.link, price, p.reward, ts, ts + TTL)
                self.db.exec('INSERT INTO tgrass_shown(user_id,offer_id,shown_at,offer_link,observed_price) VALUES(?,?,?,?,?)',
                             uid, o.key, ts, o.link, price)
            return self.pending(uid)

    async def fetch(self, user, *, preview=False):
        uid = int(user.id)
        async with self.router.user_lock(uid):
            if not preview and (not self._eligible(uid) or not self._gate_clear(uid)):
                return 'gate', []
            rows = self.pending(uid)
            if rows:
                return 'offers', rows
            p = self.current_policy()
            if not p.enabled:
                return 'disabled', []
            if p.budget - self.spent() < p.reward:
                return 'budget', []
            ts = self._now()
            with self.db.tx():
                old = self.db.scalar('SELECT next_at FROM voluntary_tgrass_refresh WHERE user_id=?', uid)
                if old is not None and old > ts:
                    return 'cooldown', []
                self.db.exec('INSERT INTO voluntary_tgrass_refresh(user_id,next_at) VALUES(?,?) '
                             'ON CONFLICT(user_id) DO UPDATE SET next_at=excluded.next_at', uid, ts + REFRESH_TTL)
            async with self.router.provider_slot('tgrass'):
                data, http, _ = await self.gate._post('/tasks', self.gate.user_body(user) | {'offers_limit': MAX_SPONSORS})
            if http in (401, 403):
                return 'auth', []
            if http == 429:
                return 'cooldown', []
            offers = valid_offers(data)
            if offers is None:
                return 'error', []
            rows = self._reserve(uid, offers, preview=preview)
            return ('offers' if rows else 'empty'), rows

    def _finish(self, uid: int, oid: int, data: object) -> tuple[str, int]:
        ts = self._now()
        fake = confirmed_fake(data)
        with self.db.tx():
            row = self.db.one('SELECT * FROM voluntary_tgrass WHERE user_id=? AND offer_id=?', uid, oid)
            if row is None:
                return 'missing', 0
            if row['status'] != 'pending':
                return row['status'], 0
            if row['expires_at'] <= ts:
                self._expire(uid, ts)
                return 'expired', 0
            if not self._eligible(uid) or not self._gate_clear(uid):
                return 'gate', 0
            # A revocation deletes the shared shown record. Do not resurrect it from a stale callback.
            if not self.db.one('SELECT 1 FROM tgrass_shown WHERE user_id=? AND offer_id=? AND offer_link=?',
                               uid, oid, row['link']):
                self.db.exec("UPDATE voluntary_tgrass SET status='rejected',finished_at=? WHERE user_id=? AND offer_id=?",
                             ts, uid, oid)
                return 'rejected', 0
            status = data.get('status') if isinstance(data, dict) else None
            if status in ('offer_not_found', 'offer_expired'):
                self.db.exec("UPDATE voluntary_tgrass SET status='expired',finished_at=? WHERE user_id=? AND offer_id=?",
                             ts, uid, oid)
                return 'expired', 0
            if fake is None:
                return ('pending' if status == 'not_subscribed' else 'error'), 0
            # Creator owner settlement continues to use the existing UNIQUE completion log.
            self.db.exec('INSERT OR IGNORE INTO tgrass_done(user_id,offer_id,fake,created_at,offer_link,observed_price) '
                         'VALUES(?,?,?,?,?,?)', uid, oid, int(fake), ts, row['link'], row['observed_price'])
            done = self.db.one('SELECT fake,offer_link FROM tgrass_done WHERE user_id=? AND offer_id=?', uid, oid)
            if fake or done['fake'] != 0 or done['offer_link'] != row['link']:
                self.db.exec("UPDATE voluntary_tgrass SET status='rejected',finished_at=? WHERE user_id=? AND offer_id=?",
                             ts, uid, oid)
                return 'rejected', 0
            reward = as_minor(row['reward'])
            if reward <= 0:
                raise ValueError('Invalid reserved reward')
            self.credit(uid, reward)
            self.db.exec("UPDATE voluntary_tgrass SET status='paid',finished_at=? WHERE user_id=? AND offer_id=?", ts, uid, oid)
            return 'paid', reward

    async def check(self, user, oid: int) -> tuple[str, int]:
        uid = int(user.id)
        async with self.router.user_lock(uid):
            if not self._eligible(uid) or not self._gate_clear(uid):
                return 'gate', 0
            ts = self._now()
            with self.db.tx():
                row = self.db.one('SELECT * FROM voluntary_tgrass WHERE user_id=? AND offer_id=?', uid, oid)
                if row is None:
                    return 'missing', 0
                if row['status'] != 'pending':
                    return row['status'], 0
                if row['expires_at'] <= ts:
                    self._expire(uid, ts)
                    return 'expired', 0
                if row['checked_at'] and row['checked_at'] + CHECK_TTL > ts:
                    return 'cooldown', 0
                self.db.exec('UPDATE voluntary_tgrass SET checked_at=? WHERE user_id=? AND offer_id=?', ts, uid, oid)
            async with self.router.provider_slot('tgrass'):
                path = '/task-check' if self.gate.proxy is not None else '/check'
                data, _, _ = await self.gate._post(path, {'tg_user_id': uid, 'offer_id': oid})
            return self._finish(uid, oid, data)
