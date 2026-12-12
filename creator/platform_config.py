"""Allowlisted creator admission policies. No credentials, balances or child settings.

An explicit deny at either platform or template scope wins. Existing bots,
accepted applications and verified invoice fulfilment are intentionally untouched.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING

from child.templates import TEMPLATE_MODULES
from creator.db import now

if TYPE_CHECKING:
    from creator.config import Config
    from creator.db import DB

FEATURES = {
    "orders": "Новые заказы ботов",
    "tgrass": "Новые заявки TGrass",
    "piarflow": "Новые заявки PiarFlow",
    "boostly": "Новые заявки Boostly",
    "mgram": "Новые подключения MGRAM (рассылки)",
}
_TEMPLATE_LABELS = {
    "clicker": "Кликер", "refbot": "Реф. бот", "starbot": "Звёздный бот",
    "microtasks": "Задания", "digishop": "Цифровой магазин",
}
TEMPLATES = {key: _TEMPLATE_LABELS.get(key, key) for key in TEMPLATE_MODULES}
KEYS = frozenset({"ideas.all"} | {
    f"{feature}.{scope}" for feature in FEATURES for scope in ("all", *TEMPLATE_MODULES)
})
CONFIRM_TTL = 600
PAUSED = "Приём новых заявок для этого шаблона временно приостановлен."
IDEAS_PAUSED = "Приём новых идей временно приостановлен."


class PolicyError(ValueError):
    """Fixed safe message, never includes raw input."""


class AdmissionClosed(PolicyError):
    pass


@dataclass(frozen=True)
class Setting:
    key: str
    value: int | None = None  # NULL = built-in default (allow)
    revision: int = 0

    @property
    def enabled(self) -> bool:
        return self.value is None or self.value == 1


def _check_key(key: str) -> None:
    if not isinstance(key, str) or key not in KEYS:
        raise PolicyError("Неизвестная настройка")


def ensure_schema(db: DB) -> None:
    with db.tx() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS platform_config (
                key TEXT PRIMARY KEY,
                value INTEGER CHECK(value IS NULL OR (typeof(value)='integer' AND value IN (0,1))),
                revision INTEGER NOT NULL CHECK(revision>0)
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS platform_config_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT NOT NULL,
                revision INTEGER NOT NULL CHECK(revision>0),
                old_value INTEGER CHECK(old_value IS NULL OR old_value IN (0,1)),
                new_value INTEGER CHECK(new_value IS NULL OR new_value IN (0,1)),
                actor INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(key, revision)
            )
        """)


def get(db: DB, key: str) -> Setting:
    _check_key(key)
    row = db.one("SELECT value,revision FROM platform_config WHERE key=?", key)
    return Setting(key, row["value"], row["revision"]) if row else Setting(key)


def allowed(db: DB, feature: str, template: str | None = None) -> bool:
    """Read both scopes in a single SQLite snapshot. Unknown features fail closed."""
    if not isinstance(feature, str) or (template is not None and not isinstance(template, str)):
        return False
    if feature == "ideas" and template is None:
        keys = ("ideas.all", "ideas.all")
    elif feature in FEATURES and (template is None or template in TEMPLATE_MODULES):
        keys = (f"{feature}.all", f"{feature}.{template or 'all'}")
    else:
        return False
    return not bool(db.scalar("SELECT EXISTS(SELECT 1 FROM platform_config WHERE key IN (?,?) AND value=0)", *keys))


def change(db: DB, cfg: Config, actor: int, key: str, value: int | None, expected_revision: int) -> Setting:
    """Optimistic version check and both audit journals in one write transaction."""
    _check_key(key)
    if type(actor) is not int or actor not in cfg.admin_ids:
        raise PolicyError("Нет права изменять конфигурацию")
    if value is not None and (type(value) is not int or value not in (0, 1)):
        raise PolicyError("Некорректное значение")
    if type(expected_revision) is not int or expected_revision < 0:
        raise PolicyError("Некорректная версия")
    with db.tx() as c:
        if actor not in cfg.admin_ids:
            raise PolicyError("Полномочия изменились")
        old = get(db, key)
        if old.revision != expected_revision:
            raise PolicyError("Настройка уже изменена. Откройте её заново")
        if old.value == value:
            return old
        item = Setting(key, value, old.revision + 1)
        c.execute("""
            INSERT INTO platform_config(key,value,revision) VALUES(?,?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value,revision=excluded.revision
        """, (key, value, item.revision))
        stamp = now()
        c.execute("""
            INSERT INTO platform_config_history(key,revision,old_value,new_value,actor,created_at)
            VALUES(?,?,?,?,?,?)
        """, (key, item.revision, old.value, value, actor, stamp))
        db.log_admin(actor, "platform_config", target=key,
                     detail=f"{old.value}->{value};rev={item.revision}")
        return item


def history(db: DB, key: str, page: int = 0, size: int = 6) -> tuple[list, int, int]:
    _check_key(key)
    if type(page) is not int or page < 0 or type(size) is not int or not 1 <= size <= 20:
        raise PolicyError("Некорректная страница")
    total = db.scalar("SELECT COUNT(*) FROM platform_config_history WHERE key=?", key)
    pages = max(1, (total + size - 1) // size)
    page = min(page, pages - 1)
    rows = db.all("SELECT revision,old_value,new_value,actor,created_at FROM platform_config_history "
                  "WHERE key=? ORDER BY revision DESC LIMIT ? OFFSET ?", key, size, page * size)
    return rows, page, pages


def previous(db: DB, key: str, revision: int) -> int | None:
    """Restore only the last committed version, with the same CAS on confirmation."""
    _check_key(key)
    with db.tx():
        if revision <= 0 or get(db, key).revision != revision:
            raise PolicyError("Нет актуальной версии для отката")
        row = db.one("SELECT old_value FROM platform_config_history WHERE key=? AND revision=?", key, revision)
        if row is None:
            raise PolicyError("Предыдущая версия недоступна")
        return row["old_value"]


def submit_application(db: DB, feature: str, bot_id: int, uid: int, users: int) -> bool:
    """Atomically admit a new local request with fresh ownership and policy checks."""
    methods = {"tgrass": db.tgrass_apply, "piarflow": db.pf_apply, "boostly": db.boostly_apply}
    if feature not in methods:
        raise PolicyError("Неизвестная сеть")
    with db.tx():
        bot = db.bot(bot_id)
        if not bot or bot["owner_id"] != uid:
            raise PolicyError("Бот не найден")
        if not allowed(db, feature, bot["template"]):
            raise AdmissionClosed(PAUSED)
        return methods[feature](bot_id, uid, users)


def submit_idea(db: DB, uid: int, text: str) -> int:
    with db.tx():
        if not allowed(db, "ideas"):
            raise AdmissionClosed(IDEAS_PAUSED)
        return db.idea_add(uid, text)


@dataclass(frozen=True)
class Draft:
    actor: int
    key: str
    value: int | None
    old_value: int | None
    revision: int
    nonce: str
    expires: int


def preview(db: DB, cfg: Config, actor: int, key: str, action: str, *, ts: int | None = None) -> Draft:
    _check_key(key)
    if type(actor) is not int or actor not in cfg.admin_ids:
        raise PolicyError("Нет права изменять конфигурацию")
    with db.tx():
        old = get(db, key)
        if action == "undo":
            value = previous(db, key, old.revision)
        elif action in ("on", "off", "default"):
            value = {"on": 1, "off": 0, "default": None}[action]
        else:
            raise PolicyError("Неизвестное действие")
        if value == old.value:
            raise PolicyError("Значение уже установлено")
        stamp = now() if ts is None else ts
        return Draft(actor, key, value, old.value, old.revision, secrets.token_urlsafe(12), stamp + CONFIRM_TTL)


def confirm(db: DB, cfg: Config, actor: int, nonce: str, draft: Draft, *, ts: int | None = None) -> Setting:
    stamp = now() if ts is None else ts
    if (not isinstance(draft, Draft) or draft.actor != actor or not isinstance(nonce, str)
            or nonce != draft.nonce or draft.expires <= stamp):
        raise PolicyError("Подтверждение устарело. Откройте настройку заново")
    return change(db, cfg, actor, draft.key, draft.value, draft.revision)
