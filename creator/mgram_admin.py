"""Ручная регистрация ботов в MGRAM администратором, без заявки владельца.

Логика отделена от Telegram-экранов (`creator/handlers/mgram_admin.py`), чтобы её можно было тестировать.
Подходят только работающие боты (`desired=1`, `status='running'`), которых ещё нет в `mgram_bots` и
у которых не меньше `min_users` пользователей. Порог и условия модерации — на стороне MGRAM; здесь
порог нужен, чтобы не отправлять в Partner API заведомо неподходящие боты.

Два режима дохода (кто владелец бота в MGRAM, то есть чей аккаунт получает долю от размещений):
* `platform`: `owner_id` не передаётся, владельцем становится партнёр (аккаунт конструктора);
* `owner`: передаётся Telegram ID владельца дочернего бота.
Токены и ключи в логи и в `detail` журнала админа не попадают.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from creator.db import DB
from creator.mgram_factory import MgramError, MgramFactory
from creator.tgrass import child_users_for_card

log = logging.getLogger("mgram.admin")

PLATFORM = "platform"
OWNER = "owner"
MODES = (PLATFORM, OWNER)
MAX_BATCH = 50          # за один запуск; остальное админ подключает повторным запуском
PAUSE = 0.2             # пауза между запросами к Partner API при пакетном подключении

_inflight: set[int] = set()


@dataclass(frozen=True)
class Candidate:
    bot_id: int
    owner_id: int
    template: str
    username: str
    users: int


@dataclass(frozen=True)
class Scan:
    running: int                          # работающих ботов (участвуют в проверке)
    connected: int                        # из них уже подключено к MGRAM
    eligible: tuple[Candidate, ...]       # не меньше порога, по убыванию аудитории
    small: int                            # меньше порога
    unreadable: int                       # не удалось прочитать базу бота


@dataclass
class Outcome:
    bot_id: int
    ok: bool
    users: int = 0
    status: str = ""
    category: str = ""
    error: str = ""
    code: str = ""
    api_key: str = field(default="", repr=False)


def ids_hash(ids) -> str:
    """Привязка подтверждения к составу списка: если он изменился, подтверждение устарело."""
    return hashlib.sha256(",".join(str(i) for i in sorted(ids)).encode()).hexdigest()[:8]


def _count_users(paths: list[tuple[int, Path]]) -> dict[int, int | None]:
    return {bot_id: child_users_for_card(path) for bot_id, path in paths}


async def scan(db: DB, bot_dir: Callable[[int], Path], min_users: int) -> Scan:
    """Чтение списка ботов идёт в основном потоке, файлы bot.db читаются в отдельном потоке."""
    rows = db.all("SELECT id, owner_id, template, username FROM bots "
                  "WHERE deleted=0 AND desired=1 AND status='running' ORDER BY id")
    connected_ids = {r["bot_id"] for r in db.all("SELECT bot_id FROM mgram_bots")}
    fresh = [r for r in rows if r["id"] not in connected_ids]
    counts = await asyncio.to_thread(_count_users, [(r["id"], bot_dir(r["id"])) for r in fresh])
    eligible: list[Candidate] = []
    small = unreadable = 0
    for r in fresh:
        users = counts.get(r["id"])
        if users is None:
            unreadable += 1
        elif users < min_users:
            small += 1
        else:
            eligible.append(Candidate(r["id"], r["owner_id"], r["template"], r["username"] or "", users))
    eligible.sort(key=lambda c: (-c.users, c.bot_id))
    return Scan(len(rows), len(rows) - len(fresh), tuple(eligible), small, unreadable)


def why_not(db: DB, bot_id: int, users: int | None, min_users: int) -> str:
    """Причина, по которой бота нельзя подключить сейчас (пустая строка, если можно)."""
    bot = db.bot(bot_id)
    if bot is None:
        return "Бот не найден"
    if db.mgram_get(bot_id):
        return "Бот уже подключён"
    if not bot["desired"] or bot["status"] != "running":
        return "Бот не запущен: подключаются только работающие боты"
    if users is None:
        return "Не удалось прочитать число пользователей бота"
    if users < min_users:
        return f"Нужно минимум {min_users} пользователей, сейчас {users}"
    return ""


async def register_one(db: DB, factory: MgramFactory, bot_id: int, *, admin_id: int, mode: str,
                       min_users: int, users_of: Callable[[int], int | None],
                       keep_key: bool = False) -> Outcome:
    """Все условия проверяются заново прямо перед запросом: экран мог устареть."""
    if mode not in MODES:
        return Outcome(bot_id, False, error="Неизвестный режим")
    if bot_id in _inflight:
        return Outcome(bot_id, False, error="Подключение этого бота уже выполняется")
    _inflight.add(bot_id)
    try:
        users = users_of(bot_id)
        reason = why_not(db, bot_id, users, min_users)
        if reason:
            return Outcome(bot_id, False, users=users or 0, error=reason, code="not_eligible")
        bot = db.bot(bot_id)
        owner_id = None if mode == PLATFORM else bot["owner_id"]
        try:
            result = await factory.register_bot(bot["token"], owner_id=owner_id)
        except MgramError as exc:
            log.warning("mgram admin register failed: bot=%s code=%s", bot_id, exc.code)
            db.log_admin(admin_id, "mgram_admin_reg_fail", target=str(bot_id),
                         detail=f"mode={mode} code={exc.code or '-'} http={exc.status or '-'}")
            return Outcome(bot_id, False, users=users, error=str(exc), code=exc.code or "")
        data = result.get("data") or result
        api_key = str(data.get("api_key") or "")
        db.mgram_save(bot_id, data.get("bot_id"), data.get("username"), data.get("status"), data.get("category"),
                      api_key_shown=bool(api_key and keep_key), source="admin", registered_by=admin_id,
                      earn_mode=mode)
        db.log_admin(admin_id, "mgram_admin_reg", target=str(bot_id),
                     detail=f"mode={mode} users={users} status={str(data.get('status') or '-')[:40]}")
        return Outcome(bot_id, True, users=users, status=str(data.get("status") or ""),
                       category=str(data.get("category") or ""), api_key=api_key if keep_key else "")
    finally:
        _inflight.discard(bot_id)


async def register_many(db: DB, factory: MgramFactory, bot_ids: list[int], *, admin_id: int, mode: str,
                        min_users: int, users_of: Callable[[int], int | None],
                        progress: Callable[[int, int], Awaitable[None]] | None = None) -> list[Outcome]:
    """Последовательно, с паузой. Ключи доступа ботов не сохраняются и не показываются."""
    outcomes: list[Outcome] = []
    ids = bot_ids[:MAX_BATCH]
    for n, bot_id in enumerate(ids, 1):
        outcomes.append(await register_one(db, factory, bot_id, admin_id=admin_id, mode=mode,
                                           min_users=min_users, users_of=users_of))
        if progress is not None and n % 10 == 0 and n < len(ids):
            await progress(n, len(ids))
        if n < len(ids) and PAUSE:
            await asyncio.sleep(PAUSE)
    return outcomes
