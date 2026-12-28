"""Owner-scoped bot cards and single-use confirmed operations on the existing supervisor."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import sqlite3
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from creator import miniapp_views as views
from creator.db import RuntimeBusy
from creator.money import rub

if TYPE_CHECKING:
    from creator.config import Config
    from creator.db import DB
    from creator.supervisor import Supervisor

log = logging.getLogger(__name__)
TTL = 120
MAX_PENDING = 256
ACTIONS = {"start": "Запустить", "stop": "Остановить", "restart": "Перезапустить"}
RESULTS = {"accepted": "Принято; итог не записан", "processed": "Обработано супервизором", "unknown": "Итог не подтверждён"}


class Conflict(ValueError):
    pass


def _owned(db: DB, cfg: Config, uid: int, bid: int):
    views.authorize(db, cfg, uid)
    row = db.one("SELECT id,owner_id,username,template,status,desired,hosting_balance,vip,sale_price,token "
                 "FROM bots WHERE id=? AND owner_id=? AND deleted=0", bid, uid)
    if row is None:
        raise views.AccessDenied
    return row


def _day_price(db: DB, cfg: Config) -> int:
    price = views._price(db, cfg, "HOSTING_DAY_PRICE")
    if price is None or price < 0:
        raise Conflict("Тариф хостинга недоступен. Используйте чат с креатором.")
    return price


def _revision(row, day: int) -> str:
    # Token changes also invalidate a draft; the token and digest never go to the browser.
    fields = [row[k] for k in ("id", "owner_id", "status", "desired", "hosting_balance", "sale_price", "template", "token")]
    return hashlib.sha256(json.dumps([*fields, day], ensure_ascii=True).encode()).hexdigest()


def _options(row, day: int) -> dict:
    enough = day == 0 or row["hosting_balance"] >= day
    desired = bool(row["desired"])
    return {"start": not desired and enough, "stop": desired, "restart": desired and enough}


def _audience(cfg: Config, bid: int, uid: int) -> tuple[int | None, int | None]:
    """One read-only child database, bounded time; missing observations are not zero."""
    parent = cfg.bots_dir / str(bid)
    path = parent / "bot.db"
    if parent.is_symlink() or path.is_symlink() or not path.is_file():
        return None, None
    conn = None
    try:
        conn = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)
        until = time.monotonic() + 1
        conn.set_progress_handler(lambda: int(time.monotonic() > until), 1000)
        total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='engagement_meta'").fetchone() is None:
            return total, None
        meta = conn.execute("SELECT version FROM engagement_meta WHERE id=1").fetchone()
        if not meta or meta[0] != 1:
            return total, None
        today = datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()
        active = conn.execute("SELECT COUNT(DISTINCT user_id) FROM engagement_activity "
                              "WHERE day=? AND user_id<>? AND first_at<=?", (today, uid, int(time.time()))).fetchone()[0]
        return total, active
    except (sqlite3.Error, OSError, ValueError):
        return None, None
    finally:
        if conn is not None:
            conn.close()


@dataclass(frozen=True)
class Draft:
    bid: int
    action: str
    revision: str
    nonce: str
    session: str
    expires: float


class Manager:
    def __init__(self, supervisor: Supervisor | None):
        self.supervisor = supervisor
        self.pending: OrderedDict[int, Draft] = OrderedDict()
        self.last_attempt: OrderedDict[int, float] = OrderedDict()

    def _card(self, db: DB, cfg: Config, uid: int, bid: int) -> dict:
        row = _owned(db, cfg, uid, bid)
        day = _day_price(db, cfg)
        total, active = _audience(cfg, bid, uid)
        history = db.all("SELECT action,result,created_at FROM miniapp_runtime_audit "
                         "WHERE owner_id=? AND bot_id=? ORDER BY id DESC LIMIT 10", uid, bid)
        live = None
        shared = None
        uncertain = db.runtime_uncertain(bid)
        if self.supervisor is not None:
            shared = self.supervisor.shared
            age = self.supervisor.shared_status_age()
            if not shared or age is not None and age <= 30:
                live = self.supervisor.is_running(bid)
        return {**views._bot(row, admin=False), "desired": bool(row["desired"]), "users": total, "active_today": active,
                "hosting_days": row["hosting_balance"] // day if day else None, "free_hosting": day == 0,
                "hosting_price": rub(day), "earnings": views._earnings(db, uid, {"bot_id": str(bid), "period": "30"})["net"],
                "live": live, "shared": shared, "uncertain": uncertain, "options": [
                    {"action": key, "label": label,
                     "enabled": self.supervisor is not None and not uncertain and _options(row, day)[key]}
                    for key, label in ACTIONS.items()],
                "history": [{"action": ACTIONS[r["action"]], "result": RESULTS[r["result"]], "at": r["created_at"]}
                            for r in history]}

    async def handle(self, db: DB, cfg: Config, uid: int, body: dict, session: str) -> dict:
        views.authorize(db, cfg, uid)
        fields = {"inspect": {"bot_id"}, "preview": {"bot_id", "action"}, "confirm": {"nonce"}, "cancel": {"nonce"}}
        op = body.get("op")
        if not isinstance(op, str) or op not in fields or set(body) != {"op", *fields[op]}:
            raise views.InvalidRequest
        clock = time.monotonic()
        for actor, item in list(self.pending.items()):
            if item.expires <= clock:
                del self.pending[actor]
        if op in {"confirm", "cancel"}:
            item = self.pending.get(uid)
            nonce = body["nonce"]
            if (not item or not isinstance(nonce, str) or not nonce.isascii() or len(nonce) > 64
                    or not hmac.compare_digest(item.nonce, nonce) or item.session != session):
                raise Conflict("Подтверждение устарело. Откройте карточку заново.")
            del self.pending[uid]
            if op == "cancel":
                return {"cancelled": True}
            return await self._execute(db, cfg, uid, item)
        bid = views._id(body, "bot_id")
        if op == "inspect":
            return self._card(db, cfg, uid, bid)
        row = _owned(db, cfg, uid, bid)
        day = _day_price(db, cfg)
        action = body["action"]
        if not isinstance(action, str) or action not in ACTIONS:
            raise views.InvalidRequest
        if db.runtime_uncertain(bid):
            raise Conflict("Ответ worker потерян. Обратитесь к администратору для проверки и штатного перезапуска креатора.")
        if self.supervisor is None or not _options(row, day)[action]:
            raise Conflict("Действие недоступно: проверьте состояние и остаток хостинга.")
        draft = Draft(bid, action, _revision(row, day), secrets.token_urlsafe(24), session, clock + TTL)
        self.pending[uid] = draft
        self.pending.move_to_end(uid)
        if len(self.pending) > MAX_PENDING:
            self.pending.popitem(last=False)
        effects = {"start": "Бот начнёт работу. Штатный биллинг хостинга продолжит действовать.",
                   "stop": "Бот перестанет отвечать пользователям. Данные не удаляются.",
                   "restart": "Бот кратковременно перестанет отвечать. Данные не удаляются."}
        return {"nonce": draft.nonce, "title": f"{ACTIONS[action]} · бот #{bid}", "effect": effects[action], "ttl": TTL}

    async def _execute(self, db: DB, cfg: Config, uid: int, draft: Draft) -> dict:
        sup = self.supervisor
        if sup is None:
            raise Conflict("Управление временно недоступно.")
        receipt = None
        requested_at = time.monotonic()

        @contextmanager
        def guard():
            nonlocal receipt
            # Called only after taking the existing supervisor lock, with no pending lock wait.
            if time.monotonic() - requested_at > 1:
                raise Conflict("Бот был занят. Обновите карточку и подтвердите заново.")
            with db.runtime_owner_pin(draft.bid, uid):
                row = _owned(db, cfg, uid, draft.bid)
                day = _day_price(db, cfg)
                if (draft.expires <= time.monotonic() or _revision(row, day) != draft.revision
                        or not _options(row, day)[draft.action]):
                    raise Conflict("Состояние изменилось. Обновите карточку и подтвердите заново.")
                clock = time.monotonic()
                if clock - self.last_attempt.get(uid, -1000) < 3:
                    raise Conflict("Слишком частые команды. Обновите карточку и повторите позже.")
                with db.tx() as c:
                    receipt = c.execute("INSERT INTO miniapp_runtime_audit(bot_id,owner_id,action,result,created_at) "
                                        "VALUES(?,?,?,'accepted',?)", (draft.bid, uid, draft.action, int(time.time()))).lastrowid
                self.last_attempt[uid] = clock
                self.last_attempt.move_to_end(uid)
                if len(self.last_attempt) > MAX_PENDING:
                    self.last_attempt.popitem(last=False)
                yield

        def finish(result):
            if receipt is not None:
                with db.tx() as c:
                    c.execute("UPDATE miniapp_runtime_audit SET result=? WHERE id=?", (result, receipt))

        try:
            ok = await sup.web_action(draft.bid, draft.action, guard)
        except RuntimeBusy:
            if db.runtime_uncertain(draft.bid):
                raise Conflict("Ответ worker потерян. Нужна проверка администратором и штатный перезапуск креатора.") from None
            raise Conflict("Бот занят другой командой. Обновите карточку и повторите позже.") from None
        except (views.AccessDenied, LookupError, Conflict):
            raise
        except Exception:  # noqa: BLE001 - never disclose exceptions/credentials; do not retry an uncertain operation
            log.warning("Mini App runtime command outcome unknown")
            finish("unknown")
            if db.runtime_uncertain(draft.bid):
                raise Conflict("Итог не подтверждён. Нужна проверка worker администратором; не повторяйте команду.") from None
            raise Conflict("Итог команды не подтверждён. Обновите карточку; не повторяйте автоматически.") from None
        finish("processed" if ok else "unknown")
        # Never disclose the card to an actor who no longer has access.
        _owned(db, cfg, uid, draft.bid)
        return {"processed": bool(ok)}
