"""One active sponsor batch per user; persistent rotation without financial authority."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import asdict, dataclass
from typing import Literal
from urllib.parse import urlsplit

from child import rotation_metrics

log = logging.getLogger('child.sponsor_rotation')
PROVIDERS = ('tgrass', 'piarflow')
MAX_SPONSORS = 5
PASS_TTL = 600
EMPTY_TTL = 300
ERROR_TTL = 120
BATCH_TTL = 1800
NETWORK_BACKOFF = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS sponsor_rotation (
    user_id INTEGER PRIMARY KEY,
    next_provider TEXT NOT NULL,
    active_provider TEXT,
    pending TEXT NOT NULL DEFAULT '[]',
    expires_at REAL NOT NULL DEFAULT 0,
    pass_until REAL NOT NULL DEFAULT 0,
    retry_until REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sponsor_gate_reset (
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    reset_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, provider)
);
"""


def link_identity(link: object) -> str | None:
    """Normalize only certain URL aliases; retain invite and deep-link parameters."""
    if not isinstance(link, str) or not 1 <= len(link) <= 2048 or any(ord(c) <= 32 for c in link):
        return None
    try:
        url = urlsplit(link)
        if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password:
            return None
        host = url.hostname.lower()
        port = url.port
    except ValueError:
        return None
    if host in ('t.me', 'telegram.me', 'telegram.dog', 'www.t.me') and port is None:
        path = url.path.rstrip('/')
        # Public handles are case insensitive. Private invitation tokens are not.
        if path.startswith('/') and path[1:].isascii() and path[1:].replace('_', '').isalnum():
            path = path.lower()
        return 'telegram:' + path + ('?' + url.query if url.query else '') + ('#' + url.fragment if url.fragment else '')
    return link


@dataclass(frozen=True)
class SponsorOffer:
    key: int | str
    link: str
    title: str
    target: str = ''


def select_offers(offers: list[SponsorOffer], limit: int = MAX_SPONSORS) -> tuple[SponsorOffer, ...]:
    if limit <= 0:
        return ()
    seen_links, seen_targets, seen_keys = set(), set(), set()
    result = []
    for offer in offers:
        link = link_identity(offer.link)
        if link is None or link in seen_links or offer.key in seen_keys or (offer.target and offer.target in seen_targets):
            continue
        seen_links.add(link)
        seen_keys.add(offer.key)
        if offer.target:
            seen_targets.add(offer.target)
        result.append(offer)
        if len(result) >= limit:
            break
    return tuple(result)


@dataclass(frozen=True)
class BatchResult:
    status: Literal['offers', 'complete', 'empty', 'error']
    offers: tuple[SponsorOffer, ...] = ()
    unavailable: bool = False


@dataclass(frozen=True)
class RoutedBatch:
    provider: str
    offers: tuple[SponsorOffer, ...]


def unavailable_http(status: int) -> bool:
    return status in (0, 401, 429) or status >= 500


def other(provider: str) -> str:
    return 'piarflow' if provider == 'tgrass' else 'tgrass'


class SponsorRouter:
    """Pin a batch to its original network until verified, expired or unavailable.

    Locks are fixed-size and local to the one child runtime. SQLite persists pending
    state across restarts. Accounting remains in the provider-specific completion tables.
    """

    def __init__(self, db, providers: dict, *, clock=time.time):
        self.db = db
        self.providers = {name: providers[name] for name in PROVIDERS if providers.get(name) is not None}
        self.clock = clock
        self._locks = [asyncio.Lock() for _ in range(64)]
        self._blocked_until: dict[str, float] = {}
        self._slots = {name: asyncio.Semaphore(4) for name in self.providers}
        with db.lock:
            db.conn.executescript(SCHEMA)
        rotation_metrics.initialize(db, self.clock())

    def _read(self, uid: int):
        return self.db.one('SELECT * FROM sponsor_rotation WHERE user_id=?', uid)

    def _save(self, uid: int, next_provider: str, *, active: str | None = None,
              pending: tuple[SponsorOffer, ...] = (), expires: float = 0,
              passed: float = 0, retry: float = 0) -> None:
        self.db.exec(
            'INSERT INTO sponsor_rotation(user_id,next_provider,active_provider,pending,expires_at,pass_until,retry_until) '
            'VALUES(?,?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET next_provider=excluded.next_provider, '
            'active_provider=excluded.active_provider,pending=excluded.pending,expires_at=excluded.expires_at, '
            'pass_until=excluded.pass_until,retry_until=excluded.retry_until',
            uid, next_provider, active, json.dumps([asdict(o) for o in pending], ensure_ascii=True), expires, passed, retry)

    @staticmethod
    def _pending(row) -> tuple[SponsorOffer, ...]:
        if not row:
            return ()
        try:
            data = json.loads(row['pending'])
            if not isinstance(data, list) or len(data) > MAX_SPONSORS:
                return ()
            items = tuple(SponsorOffer(**o) for o in data)
            if any(type(o.key) not in (int, str) or not isinstance(o.title, str) or not isinstance(o.target, str)
                   or link_identity(o.link) is None for o in items):
                return ()
            if row['active_provider'] == 'tgrass' and any(type(o.key) is not int or o.key <= 0 for o in items):
                return ()
            if row['active_provider'] == 'piarflow' and any(o.key != o.link for o in items):
                return ()
            return items
        except (ValueError, TypeError, KeyError):
            return ()

    def _resets(self, uid: int) -> dict[str, int]:
        return {r['provider']: r['reset_at'] for r in self.db.all(
            'SELECT provider,reset_at FROM sponsor_gate_reset WHERE user_id=?', uid) if r['provider'] in self.providers}

    async def _call(self, name: str, user, pending: tuple[SponsorOffer, ...] = ()) -> BatchResult:
        operation = 'verify' if pending else 'fetch'
        if self._blocked_until.get(name, 0) > self.clock():
            rotation_metrics.record(self.db, self.clock(), name, operation, 'backoff', 0, 0)
            return BatchResult('error', unavailable=True)
        async with self._slots[name]:
            if self._blocked_until.get(name, 0) > self.clock():
                rotation_metrics.record(self.db, self.clock(), name, operation, 'backoff', 0, 0)
                return BatchResult('error', unavailable=True)
            started = time.monotonic()
            try:
                gate = self.providers[name]
                result = await (gate.rotation_verify(user, pending) if pending else gate.rotation_fetch(user, MAX_SPONSORS))
                if (not isinstance(result, BatchResult) or result.status not in ('offers', 'complete', 'empty', 'error')
                        or (result.status == 'offers' and not result.offers)):
                    result = BatchResult('error')
            except Exception:  # noqa: BLE001 -- never log provider response bodies, links, or identifiers
                log.warning('sponsor rotation provider=%s result=error', name)
                result = BatchResult('error', unavailable=True)
            if result.unavailable:
                self._blocked_until[name] = self.clock() + NETWORK_BACKOFF
            rotation_metrics.record(self.db, self.clock(), name, operation, result.status, len(result.offers),
                                    int((time.monotonic() - started) * 1000))
            log.info('sponsor rotation provider=%s result=%s offers=%d', name, result.status, len(result.offers))
            return result

    def _clear_reset(self, uid: int, name: str, resets: dict[str, int]) -> None:
        if name in resets:
            self.db.exec('DELETE FROM sponsor_gate_reset WHERE user_id=? AND provider=? AND reset_at=?',
                         uid, name, resets[name])

    def user_lock(self, uid: int):
        return self._locks[uid % len(self._locks)]

    def provider_slot(self, name: str):
        return self._slots[name]

    def voluntary_allowed(self, uid: int) -> bool:
        row = self._read(uid)
        now = self.clock()
        busy = row and (row['retry_until'] > now or
                        (row['active_provider'] and row['expires_at'] > now and self._pending(row)))
        return not busy and not self._resets(uid)

    async def route(self, user, *, callback_provider: str | None = None) -> RoutedBatch | None:
        if not self.providers:
            return None
        uid = int(user.id)
        async with self.user_lock(uid):
            return await self._route(user, uid, callback_provider)

    async def _route(self, user, uid: int, callback_provider: str | None) -> RoutedBatch | None:
        now = self.clock()
        row = self._read(uid)
        preferred = row['next_provider'] if row else ('tgrass' if uid % 2 == 0 else 'piarflow')
        if preferred not in self.providers:
            preferred = next(iter(self.providers))
        resets = self._resets(uid)
        active = row['active_provider'] if row else None
        pending = self._pending(row)
        expires = row['expires_at'] if row else 0
        if row and row['retry_until'] > now:
            return None
        if row and row['pass_until'] > now and not resets:
            return None
        tried = set()
        errors = False
        suspended = None
        if active in self.providers and pending and expires > now and active not in resets:
            # Old buttons cannot select a different network or force a fresh batch.
            if callback_provider and callback_provider != active:
                return RoutedBatch(active, pending)
            result = await self._call(active, user, pending)
            tried.add(active)
            if result.status == 'offers':
                self._save(uid, preferred, active=active, pending=result.offers, expires=expires)
                return RoutedBatch(active, result.offers)
            if result.status == 'complete':
                self._save(uid, other(active), passed=self.clock() + PASS_TTL)
                return None
            if result.status == 'error':
                errors = True
                suspended = (active, pending, expires)
            # Empty/expired or unavailable: only now try the other network.
            preferred = other(active)
        elif active in self.providers and active in resets:
            preferred = active
        elif not row and callback_provider in self.providers:
            # Legacy pre-rotation callback: first look at the original network.
            preferred = callback_provider
        reset_order = [active] if active in resets else []
        order = list(dict.fromkeys([*reset_order, *(n for n in PROVIDERS if n in resets), preferred, *PROVIDERS]))
        for name in order:
            if name in tried or name not in self.providers:
                continue
            result = await self._call(name, user)
            if result.status == 'error':
                errors = True
                continue
            self._clear_reset(uid, name, resets)
            if result.status == 'offers':
                self._save(uid, other(name), active=name, pending=result.offers, expires=self.clock() + BATCH_TTL)
                return RoutedBatch(name, result.offers)
        if suspended:
            name, items, deadline = suspended
            self._save(uid, other(name), active=name, pending=items, expires=deadline, retry=self.clock() + ERROR_TTL)
        else:
            self._save(uid, other(preferred), passed=self.clock() + (ERROR_TTL if errors else EMPTY_TTL),
                       retry=self.clock() + ERROR_TTL if errors else 0)
        return None
