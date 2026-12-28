"""Main-admin bot operations, separately audited and guarded by the existing supervisor."""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from creator import miniapp_runtime as runtime
from creator import miniapp_views as views
from creator.db import RuntimeBusy
from creator.money import rub

if TYPE_CHECKING:
    from creator.config import Config
    from creator.db import DB
    from creator.supervisor import Supervisor

log = logging.getLogger(__name__)
MAX_BATCH = 8


def require_admin(db: DB, cfg: Config, uid: int) -> None:
    if not views.authorize(db, cfg, uid):
        raise views.AccessDenied


def _row(db: DB, bid: int):
    row = db.one("SELECT b.id,b.owner_id,b.username,b.template,b.status,b.desired,b.hosting_balance,b.vip,"
                 "b.sale_price,b.token,b.next_charge_at, u.banned AS owner_banned FROM bots b "
                 "LEFT JOIN users u ON u.id=b.owner_id WHERE b.id=? AND b.deleted=0", bid)
    if row is None:
        raise views.AccessDenied
    return row


def _jobs(db: DB, bid: int) -> int:
    return db.scalar("SELECT COUNT(*) FROM bot_runtime_jobs WHERE bot_id=? AND completed_at IS NULL", bid)


def _revision(row, day: int) -> str:
    base = runtime._revision(row, day)
    return hashlib.sha256(f'{base}:{row["vip"]}:{row["owner_banned"]}:{row["next_charge_at"]}'.encode()).hexdigest()


def _options(db: DB, row, day: int, supervisor) -> dict:
    allowed = runtime._options(row, day)
    blocked = (supervisor is None or row['sale_price'] is not None or db.runtime_uncertain(row['id'])
               or _jobs(db, row['id']) > 0)
    return {action: enabled and not blocked and (action == 'stop' or row['owner_banned'] == 0)
            for action, enabled in allowed.items()}


@dataclass(frozen=True)
class Target:
    bid: int
    owner: int
    revision: str


@dataclass(frozen=True)
class Draft:
    targets: tuple[Target, ...]
    action: str
    nonce: str
    session: str
    expires: float


class Manager:
    def __init__(self, supervisor: Supervisor | None):
        self.supervisor = supervisor
        self.pending: OrderedDict[int, Draft] = OrderedDict()
        self.last_attempt: OrderedDict[int, float] = OrderedDict()
        self.executing: set[int] = set()

    def _card(self, db: DB, cfg: Config, bid: int) -> dict:
        row = _row(db, bid)
        day = runtime._day_price(db, cfg)
        live, shared = None, None
        if self.supervisor is not None:
            shared = self.supervisor.shared
            age = self.supervisor.shared_status_age()
            if not shared or age is not None and age <= 30:
                live = self.supervisor.is_running(bid)
        total, active = runtime._audience(cfg, bid, row['owner_id'])
        opts = _options(db, row, day, self.supervisor)
        history = db.all("SELECT actor,owner_id,action,result,created_at FROM miniapp_admin_runtime_audit "
                         "WHERE bot_id=? ORDER BY id DESC LIMIT 10", bid)
        return {**views._bot(row, admin=True), 'desired': bool(row['desired']), 'live': live, 'shared': shared,
                'uncertain': db.runtime_uncertain(bid), 'pending_jobs': _jobs(db, bid),
                'owner_blocked': row['owner_banned'] != 0, 'users': total, 'active_today': active,
                'hosting_price': rub(day), 'hosting_days': max(0, row['hosting_balance'] // day) if day else None,
                'free_hosting': day == 0, 'next_charge_at': row['next_charge_at'],
                'options': [{'action': a, 'label': label, 'enabled': opts[a]} for a, label in runtime.ACTIONS.items()],
                'history': [{'actor': str(r['actor']), 'owner_id': str(r['owner_id']),
                             'action': runtime.ACTIONS[r['action']], 'result': runtime.RESULTS[r['result']],
                             'at': r['created_at']} for r in history]}

    def _eligible(self, db: DB, cfg: Config, uid: int, bid: int, action: str, *, batch: bool):
        require_admin(db, cfg, uid)
        row = _row(db, bid)
        day = runtime._day_price(db, cfg)
        if not _options(db, row, day, self.supervisor)[action] or (batch and row['status'] != 'running'):
            raise runtime.Conflict('Действие недоступно: проверьте состояние, продажу, хостинг и очередь запуска.')
        return row, day

    def _check(self, db: DB, cfg: Config, uid: int, target: Target, draft: Draft) -> None:
        row, day = self._eligible(db, cfg, uid, target.bid, draft.action, batch=len(draft.targets) > 1)
        if (time.monotonic() >= draft.expires or row['owner_id'] != target.owner
                or _revision(row, day) != target.revision):
            raise runtime.Conflict('Состояние изменилось. Создайте новое подтверждение.')

    async def handle(self, db: DB, cfg: Config, uid: int, body: dict, session: str) -> dict:
        require_admin(db, cfg, uid)
        op = body.get('op')
        fields = {'inspect': {'bot_id'}, 'preview': {'bot_ids', 'action'}, 'confirm': {'nonce'}, 'cancel': {'nonce'}}
        if not isinstance(op, str) or op not in fields or set(body) != {'op', *fields[op]}:
            raise views.InvalidRequest
        now = time.monotonic()
        for actor, item in list(self.pending.items()):
            if item.expires <= now:
                del self.pending[actor]
        if op == 'inspect':
            return self._card(db, cfg, views._id(body, 'bot_id'))
        if uid in self.executing:
            raise runtime.Conflict('Команда уже выполняется. Дождитесь результата.')
        if op in {'confirm', 'cancel'}:
            item, nonce = self.pending.get(uid), body['nonce']
            if (not item or not isinstance(nonce, str) or not nonce.isascii() or len(nonce) > 64
                    or not hmac.compare_digest(item.nonce, nonce) or item.session != session):
                raise runtime.Conflict('Подтверждение устарело. Откройте карточку заново.')
            del self.pending[uid]
            if op == 'cancel':
                return {'cancelled': True}
            if now - self.last_attempt.get(uid, -1000) < 3:
                raise runtime.Conflict('Слишком частые команды. Обновите карточку.')
            # Validate the entire selection before any side effect, and again under each bot lock.
            for target in item.targets:
                self._check(db, cfg, uid, target, item)
                try:
                    db.assert_runtime_mutable(target.bid)
                except RuntimeBusy:
                    raise runtime.Conflict('Один из ботов занят. Обновите список.') from None
            self.last_attempt[uid] = now
            self.last_attempt.move_to_end(uid)
            if len(self.last_attempt) > runtime.MAX_PENDING:
                self.last_attempt.popitem(last=False)
            self.executing.add(uid)
            try:
                return await self._execute(db, cfg, uid, item)
            finally:
                self.executing.discard(uid)
        action, raw = body['action'], body['bot_ids']
        if (not isinstance(action, str) or action not in runtime.ACTIONS or not isinstance(raw, list)
                or not 1 <= len(raw) <= MAX_BATCH or (len(raw) > 1 and action != 'restart')):
            raise views.InvalidRequest
        ids = [views._id({'id': value}, 'id') for value in raw]
        if len(set(ids)) != len(ids):
            raise views.InvalidRequest
        targets, summaries = [], []
        for bid in ids:
            row, day = self._eligible(db, cfg, uid, bid, action, batch=len(ids) > 1)
            try:
                db.assert_runtime_mutable(bid)
            except RuntimeBusy:
                raise runtime.Conflict('Бот занят. Обновите карточку.') from None
            targets.append(Target(bid, row['owner_id'], _revision(row, day)))
            summaries.append(views._bot(row, admin=True))
        draft = Draft(tuple(targets), action, secrets.token_urlsafe(24), session, now + runtime.TTL)
        self.pending[uid] = draft
        self.pending.move_to_end(uid)
        if len(self.pending) > runtime.MAX_PENDING:
            self.pending.popitem(last=False)
        return {'nonce': draft.nonce, 'title': runtime.ACTIONS[action], 'items': summaries, 'ttl': runtime.TTL,
                'effect': ('Боты могут кратковременно не отвечать. Штатный биллинг сохраняется. '
                           'Операции последовательны; при сбое оставшиеся команды не выполняются.'
                           if action != 'stop' else 'Бот перестанет отвечать пользователям. Данные не удаляются.')}

    async def _execute(self, db: DB, cfg: Config, uid: int, draft: Draft) -> dict:
        results = []
        for target in draft.targets:
            require_admin(db, cfg, uid)
            result = await self._one(db, cfg, uid, target, draft)
            results.append({'id': str(target.bid), 'result': result})
            if result != 'processed':
                break
        require_admin(db, cfg, uid)
        results.extend({'id': str(t.bid), 'result': 'skipped'} for t in draft.targets[len(results):])
        return {'items': results, 'complete': all(r['result'] == 'processed' for r in results)}

    async def _one(self, db: DB, cfg: Config, uid: int, target: Target, draft: Draft) -> str:
        receipt = None
        requested_at = time.monotonic()

        @contextmanager
        def guard():
            nonlocal receipt
            if time.monotonic() - requested_at > 1:
                raise runtime.Conflict('Бот был занят.')
            with db.runtime_owner_pin(target.bid, target.owner):
                self._check(db, cfg, uid, target, draft)
                with db.tx() as c:
                    receipt = c.execute("INSERT INTO miniapp_admin_runtime_audit(bot_id,owner_id,actor,action,result,created_at) "
                                        "VALUES(?,?,?,?,'accepted',?)",
                                        (target.bid, target.owner, uid, draft.action, int(time.time()))).lastrowid
                yield

        try:
            ok = await self.supervisor.web_action(target.bid, draft.action, guard)
            result = 'processed' if ok else 'unknown'
        except views.AccessDenied:
            raise
        except (RuntimeBusy, LookupError, runtime.Conflict):
            result = 'unknown' if receipt is not None else 'skipped'
        except Exception:  # noqa: BLE001 - never disclose provider errors or retry uncertain operations
            log.warning('Admin Mini App runtime command not confirmed')
            result = 'unknown' if receipt is not None else 'skipped'
        if receipt is not None:
            try:
                with db.tx() as c:
                    c.execute('UPDATE miniapp_admin_runtime_audit SET result=? WHERE id=?', (result, receipt))
            except Exception:  # noqa: BLE001 - the durable accepted receipt remains for investigation
                log.warning('Admin Mini App runtime receipt not finalized')
                result = 'unknown'
        return result
