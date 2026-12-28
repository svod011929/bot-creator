"""Private CRM metadata and bounded catalogues; no secrets or monetary writes."""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING

from creator.db import now
from creator.platform_config import TEMPLATES
from creator.staff_access import MAX_ID, reserved

if TYPE_CHECKING:
    from creator.config import Config
    from creator.db import DB

STAGES = {"normal": "Без отметки", "followup": "Нужна связь", "priority": "Приоритет", "resolved": "Решено"}
NOTES = {"contact": "Связались с клиентом", "awaiting": "Ожидаем ответ клиента", "technical": "Технический вопрос",
         "payment": "Вопрос по оплате", "resolved": "Вопрос решён", "feedback": "Получена обратная связь"}
BOT_STATUS = {"all": "Все", "running": "Запущены", "stopped": "Остановлены", "error": "Ошибки",
              "restarting": "Перезапуск"}
BOT_FLAGS = {"all": "Все", "vip": "VIP", "sale": "На продаже", "empty": "Нет остатка хостинга"}
CLIENT_FLAGS = {"all": "Все", "paused": "Заказы на паузе", "banned": "Заблокированы", "withbots": "Есть боты"}
WEB_CLIENT_FLAGS = {**CLIENT_FLAGS, "withoutbots": "Нет ботов", "errors": "Есть ошибки", "vip": "Есть VIP"}
PAGE = 8
TTL = 600
MAX_SQL_ID = 2**63 - 1


class CRMError(ValueError):
    """Fixed safe messages; never include the submitted input."""


def _uid(uid: int) -> bool:
    return type(uid) is int and 1 <= uid <= MAX_ID


def ensure_schema(db: DB) -> None:
    with db.tx() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS crm_clients (
                user_id INTEGER PRIMARY KEY,
                stage TEXT NOT NULL CHECK(stage IN ('normal','followup','priority','resolved')),
                orders_paused INTEGER NOT NULL CHECK(orders_paused IN (0,1)),
                revision INTEGER NOT NULL CHECK(revision>0)
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS crm_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                revision INTEGER NOT NULL,
                action TEXT NOT NULL CHECK(action IN ('stage','orders','note')),
                old_value TEXT,
                new_value TEXT NOT NULL,
                actor INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(user_id,revision)
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS ix_crm_stage ON crm_clients(stage,user_id)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_crm_pause ON crm_clients(orders_paused,user_id)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_crm_history ON crm_history(user_id,id DESC)")


@dataclass(frozen=True)
class Profile:
    user_id: int
    stage: str = "normal"
    orders_paused: int = 0
    revision: int = 0


def profile(db: DB, uid: int) -> Profile:
    if not _uid(uid):
        raise CRMError("Некорректный ID клиента")
    row = db.one("SELECT * FROM crm_clients WHERE user_id=?", uid)
    return Profile(**dict(row)) if row else Profile(uid)


def orders_allowed(db: DB, uid: int) -> bool:
    """Personal admission only; it never supersedes a global/template deny."""
    return _uid(uid) and not bool(profile(db, uid).orders_paused)


def _validate(cfg: Config, actor: int, uid: int, action: str, value: str) -> None:
    if not _uid(actor) or actor not in cfg.admin_ids:
        raise CRMError("Нет доступа")
    if not _uid(uid):
        raise CRMError("Некорректный ID клиента")
    if not isinstance(action, str) or not isinstance(value, str):
        raise CRMError("Некорректное действие")
    if (action == "stage" and value in STAGES) or (action == "note" and value in NOTES):
        return
    if action == "orders" and value in ("0", "1"):
        if value == "1" and reserved(cfg, uid):
            raise CRMError("Персональная пауза недоступна для главного администратора и согласующего")
        return
    raise CRMError("Неизвестное действие")


def _old(p: Profile, action: str) -> str | None:
    return {"stage": p.stage, "orders": str(p.orders_paused), "note": None}[action]


def change(db: DB, cfg: Config, actor: int, uid: int, action: str, value: str, revision: int) -> Profile:
    """Versioned profile and structured notes. Both audit trails are atomic."""
    _validate(cfg, actor, uid, action, value)
    if type(revision) is not int or revision < 0:
        raise CRMError("Некорректная версия")
    with db.tx() as c:
        _validate(cfg, actor, uid, action, value)
        if not db.user(uid):
            raise CRMError("Клиент не найден")
        p = profile(db, uid)
        if p.revision != revision:
            raise CRMError("Карточка уже изменена. Откройте её заново")
        old = _old(p, action)
        if old == value:
            return p
        result = Profile(uid, value if action == "stage" else p.stage,
                         int(value) if action == "orders" else p.orders_paused, p.revision + 1)
        c.execute("""
            INSERT INTO crm_clients(user_id,stage,orders_paused,revision) VALUES(?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET stage=excluded.stage,
                orders_paused=excluded.orders_paused,revision=excluded.revision
        """, (uid, result.stage, result.orders_paused, result.revision))
        c.execute("INSERT INTO crm_history(user_id,revision,action,old_value,new_value,actor,created_at) VALUES(?,?,?,?,?,?,?)",
                  (uid, result.revision, action, old, value, actor, now()))
        db.log_admin(actor, "crm_" + action, str(uid), f"{old}->{value};rev={result.revision}")
        return result


@dataclass(frozen=True)
class Draft:
    actor: int
    uid: int
    action: str
    value: str
    old: str | None
    revision: int
    nonce: str
    expires: int


def preview(db: DB, cfg: Config, actor: int, uid: int, action: str, value: str, *, ts: int | None = None) -> Draft:
    _validate(cfg, actor, uid, action, value)
    with db.read_snapshot():
        if not db.user(uid):
            raise CRMError("Клиент не найден")
        p = profile(db, uid)
        old = _old(p, action)
        if old == value:
            raise CRMError("Значение уже установлено")
        stamp = now() if ts is None else ts
        return Draft(actor, uid, action, value, old, p.revision, secrets.token_urlsafe(12), stamp + TTL)


def confirm(db: DB, cfg: Config, actor: int, nonce: str, draft: Draft, *, ts: int | None = None) -> Profile:
    stamp = now() if ts is None else ts
    if (not isinstance(draft, Draft) or draft.actor != actor or nonce != draft.nonce or draft.expires <= stamp):
        raise CRMError("Подтверждение устарело")
    return change(db, cfg, actor, draft.uid, draft.action, draft.value, draft.revision)


@dataclass(frozen=True)
class Page:
    rows: list
    page: int
    pages: int
    total: int


def _page(db: DB, fields: str, source: str, where: str, args: list, order: str, page: int) -> Page:
    if type(page) is not int or page < 0:
        raise CRMError("Некорректная страница")
    with db.read_snapshot():
        total = db.scalar(f"SELECT COUNT(*) FROM {source} WHERE {where}", *args)
        pages = max(1, (total + PAGE - 1) // PAGE)
        page = min(page, pages - 1)
        rows = db.all(f"SELECT {fields} FROM {source} WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
                      *args, PAGE, page * PAGE)
    return Page(rows, page, pages, total)


def history(db: DB, uid: int, page: int = 0) -> Page:
    if not _uid(uid):
        raise CRMError("Некорректный ID клиента")
    return _page(db, "revision,action,old_value,new_value,actor,created_at", "crm_history", "user_id=?", [uid], "id DESC", page)


def normalize_query(raw: str) -> str:
    if not isinstance(raw, str) or len(raw) > 65:
        raise CRMError("Введите ID, username или фрагмент имени (до 64 символов, без токенов и ссылок)")
    query = " ".join(raw.strip().removeprefix("@").split()).casefold()
    if not re.fullmatch(r"[a-z0-9_а-яё\- ]{1,64}", query):
        raise CRMError("Введите ID, username или фрагмент имени (до 64 символов, без токенов и ссылок)")
    if re.fullmatch(r"-[0-9]+", query):
        raise CRMError("Некорректный ID")
    if query.isascii() and query.isdigit():
        if len(query) > 19 or not 1 <= int(query) <= MAX_SQL_ID:
            raise CRMError("Некорректный ID")
        query = str(int(query))
    return query


def _search(db: DB, query: str, alias: str, name: str) -> tuple[str, list]:
    if query == "":
        return "1=1", []
    text = normalize_query(query)
    if text.isascii() and text.isdigit():
        return f"{alias}.id=?", [int(text)]
    # Python casefold for Cyrillic; SQLite LOWER/NOCASE only understand ASCII.
    # Register a deterministic function on this connection under the DB lock.
    db.conn.create_function("crm_fold", 1, lambda value: str(value or "").casefold(), deterministic=True)
    return f"(instr(crm_fold({alias}.username),?)>0 OR instr(crm_fold({alias}.{name}),?)>0)", [text, text]


def clients(db: DB, stage: str = "all", flag: str = "all", query: str = "", page: int = 0,
            *, extended: bool = False) -> Page:
    flags = WEB_CLIENT_FLAGS if extended else CLIENT_FLAGS
    if not isinstance(stage, str) or not isinstance(flag, str) or stage not in ("all", *STAGES) or flag not in flags:
        raise CRMError("Неизвестный фильтр")
    where, args = ["1=1"], []
    if stage != "all":
        where.append("COALESCE(p.stage,'normal')=?")
        args.append(stage)
    where.append({"all": "1=1", "paused": "p.orders_paused=1", "banned": "u.banned=1",
                  "withbots": "EXISTS(SELECT 1 FROM bots b WHERE b.owner_id=u.id AND b.deleted=0)",
                  "withoutbots": "NOT EXISTS(SELECT 1 FROM bots b WHERE b.owner_id=u.id AND b.deleted=0)",
                  "errors": "EXISTS(SELECT 1 FROM bots b WHERE b.owner_id=u.id AND b.deleted=0 AND b.status='error')",
                  "vip": "EXISTS(SELECT 1 FROM bots b WHERE b.owner_id=u.id AND b.deleted=0 AND b.vip=1)"}[flag])
    with db.read_snapshot():
        predicate, params = _search(db, query, "u", "full_name")
        where.append(predicate)
        fields = ("u.id,u.username,u.full_name,u.banned,COALESCE(p.stage,'normal') AS stage,"
                  "COALESCE(p.orders_paused,0) AS orders_paused,"
                  "(SELECT COUNT(*) FROM bots b WHERE b.owner_id=u.id AND b.deleted=0) AS bots")
        if extended:
            fields += (",u.created_at,"
                       "(SELECT COUNT(*) FROM bots b WHERE b.owner_id=u.id AND b.deleted=0 AND b.status='running') AS running,"
                       "(SELECT COUNT(*) FROM bots b WHERE b.owner_id=u.id AND b.deleted=0 AND b.status='error') AS errors,"
                       "(SELECT COUNT(*) FROM bots b WHERE b.owner_id=u.id AND b.deleted=0 AND b.vip=1) AS vip")
        return _page(db, fields, "users u LEFT JOIN crm_clients p ON p.user_id=u.id", " AND ".join(where),
                     args + params, "u.id DESC", page)


def bots(db: DB, status: str = "all", template: str = "all", flag: str = "all", owner: int = 0,
         query: str = "", page: int = 0) -> Page:
    if (not all(isinstance(value, str) for value in (status, template, flag))
            or status not in BOT_STATUS or template not in ("all", *TEMPLATES) or flag not in BOT_FLAGS):
        raise CRMError("Неизвестный фильтр")
    if type(owner) is not int or (owner != 0 and not _uid(owner)):
        raise CRMError("Некорректный владелец")
    where, args = ["b.deleted=0"], []
    for key, value in (("status", status), ("template", template), ("owner_id", owner)):
        if value not in ("all", 0):
            where.append(f"b.{key}=?")
            args.append(value)
    where.append({"all": "1=1", "vip": "b.vip=1", "sale": "b.sale_price IS NOT NULL",
                  "empty": "b.hosting_balance<=0"}[flag])
    with db.read_snapshot():
        predicate, params = _search(db, query, "b", "title")
        where.append(predicate)
        fields = "b.id,b.owner_id,b.template,b.username,b.title,b.status,b.vip,b.sale_price,b.hosting_balance"
        return _page(db, fields, "bots b", " AND ".join(where), args + params, "b.id DESC", page)


def client_summary(db: DB, uid: int):
    if not _uid(uid):
        raise CRMError("Некорректный ID клиента")
    return db.one("SELECT COUNT(*) AS total,COALESCE(SUM(status='running'),0) AS running,"
                  "COALESCE(SUM(status='error'),0) AS errors,COALESCE(SUM(vip=1),0) AS vip,"
                  "COALESCE(SUM(hosting_balance),0) AS hosting FROM bots WHERE deleted=0 AND owner_id=?", uid)
