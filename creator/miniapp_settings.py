"""Admin-only settings projection and confirmed changes to existing tariff keys.

The shared kv store remains authoritative. Never serialize integration credentials.
"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING

from creator import integration_keys
from creator.config import MONEY_KEYS, PRICE_KEYS
from creator.money import parse_rub, rub

if TYPE_CHECKING:
    from creator.config import Config
    from creator.db import DB

GROUPS = {
    "templates": ("Шаблоны", ("PRICE_CLICKER", "PRICE_REFBOT", "PRICE_STARBOT", "PRICE_MICROTASKS", "PRICE_DIGISHOP",
                             "PRICE_GRAM")),
    "hosting": ("Хостинг и VIP", ("HOSTING_DAY_PRICE", "START_HOSTING_DAYS", "VIP_PRICE")),
    "fees": ("Комиссии и вывод", ("REF_PERCENT", "RESALE_FEE_PERCENT", "WITHDRAW_MIN", "WITHDRAW_FEE_PERCENT")),
    "payments": ("LavePay", ("LAVE_USD_RUB",)),
    "networks": ("Рекламные сети", ("TGRASS_REWARD", "TGRASS_MIN_USERS", "PIARFLOW_REWARD", "PIARFLOW_MIN_USERS")),
}
PERCENT = frozenset({"REF_PERCENT", "RESALE_FEE_PERCENT", "WITHDRAW_FEE_PERCENT"})
PROVIDERS = ("lavepay", "tgrass_factory", "tgrass_hub", "piarflow", "piarflow_hub", "mgram_partner")
ORIGINS = {"env": "Конфигурация запуска", "admin": "Настроено администратором", "file": "Локальная конфигурация",
           "unset": "Не задано", "error": "Хранилище недоступно"}
AUDIT = re.compile(r"old=(default|[0-9]{1,11});new=(default|[0-9]{1,11})")
LEGACY = re.compile(r"new=([0-9]{1,11})")


class SettingsError(ValueError):
    """Fixed safe message, no raw inputs."""


def require_admin(cfg: Config, actor: int) -> None:
    if type(actor) is not int or actor not in cfg.admin_ids:
        raise SettingsError("Нет права изменять тарифы")


def valid_value(key: str, value: int) -> bool:
    if type(value) is not int or value < 0:
        return False
    if key in MONEY_KEYS:
        return value <= 99_999_999_999
    if key in PERCENT:
        return value <= 100
    if key == "LAVE_USD_RUB":
        return 1 <= value <= 999_999_999
    return value <= 999_999_999


def parse_value(key: str, text: str) -> int:
    if key not in PRICE_KEYS or not isinstance(text, str) or len(text) > 24 or not text.isascii():
        raise SettingsError("Некорректное значение")
    value = parse_rub(text) if key in MONEY_KEYS else (int(text) if re.fullmatch(r"[0-9]{1,9}", text) else None)
    if value is None or not valid_value(key, value):
        raise SettingsError("Значение вне допустимого диапазона")
    return value


def _stored(raw: str | None) -> int | None:
    return int(raw) if raw is not None and re.fullmatch(r"[0-9]{1,11}", raw) else None


def source_label(raw: str | None) -> str:
    if raw is None:
        return "Конфигурация запуска"
    return "БД" if _stored(raw) is not None else "Проверьте сохранённое значение"


def effective(db: DB, cfg: Config, key: str) -> int | None:
    # Match the existing Ctx.price_or_none semantics, even for old unusual values.
    raw = db.kv_get(f"price:{key}")
    if raw is not None and raw.lstrip("-").isdigit():
        return int(raw)
    return cfg.prices.get(key)


def display(key: str, value: int | None) -> str:
    if value is None:
        return "Не задано"
    if key in MONEY_KEYS:
        return rub(value)
    return f"{value}%" if key in PERCENT else str(value)


def _latest(db: DB, key: str) -> list:
    return db.all("SELECT id,admin_id,detail,created_at FROM admin_actions WHERE action='price' AND target=? "
                  "ORDER BY id DESC LIMIT 12", key)


def _previous(raw: str | None, rows: list) -> tuple[bool, int | None]:
    if not rows:
        return False, None
    match = AUDIT.fullmatch(rows[0]["detail"] or "")
    if not match:
        return False, None
    old, new = match.groups()
    if (None if new == "default" else new) != raw:
        return False, None
    return True, None if old == "default" else int(old)


def inspect(db: DB, cfg: Config, key: str) -> dict:
    if key not in PRICE_KEYS:
        raise SettingsError("Неизвестный тариф")
    raw = db.kv_get(f"price:{key}")
    rows = _latest(db, key)
    undo, previous = _previous(raw, rows)
    history = []
    for row in rows:
        detail = row["detail"] or ""
        match = AUDIT.fullmatch(detail)
        legacy = LEGACY.fullmatch(detail)
        if match:
            old, new = match.groups()
        elif legacy:
            old, new = "unknown", legacy.group(1)
        else:
            continue
        history.append({"at": row["created_at"], "actor": str(row["admin_id"]), "action": "Тариф",
                        "old": display(key, int(old)) if old.isdigit() else ("По умолчанию" if old == "default" else "—"),
                        "new": display(key, int(new)) if new.isdigit() else "По умолчанию"})
    options = [{"action": "set", "value": "", "label": "Установить значение"}]
    if raw is not None and _stored(raw) is not None:
        options.append({"action": "default", "value": "", "label": "Вернуть конфигурацию запуска"})
    if undo and (previous is None or valid_value(key, previous)):
        options.append({"action": "undo", "value": "", "label": "Восстановить предыдущее"})
    return {"title": PRICE_KEYS[key], "revision": rows[0]["id"] if rows else 0,
            "current": display(key, effective(db, cfg, key)),
            "effective": source_label(raw),
            "hint": ("Сумма в ₽, например 4,50" if key in MONEY_KEYS else
                     "Целое число (0–100)" if key in PERCENT else "Целое число"),
            "options": options, "history": history}


def projection(db: DB, cfg: Config) -> dict:
    groups = [{"key": group, "title": title, "items": [
        {"key": key, "title": PRICE_KEYS[key], "current": display(key, effective(db, cfg, key)),
         "source": source_label(db.kv_get(f"price:{key}"))}
        for key in keys]} for group, (title, keys) in GROUPS.items()]
    integrations = []
    for key in PROVIDERS:
        try:
            state = integration_keys.resolve(cfg, key)
            present, origin = state.present, state.origin
        except (integration_keys.KeyErrorSafe, OSError, ValueError):
            present, origin = False, "error"
        integrations.append({"title": integration_keys.spec(key).title, "present": present,
                             "source": ORIGINS.get(origin, "Нет данных"), "unknown": origin == "error"})
    return {"tariffs": groups, "integrations": integrations}


@dataclass(frozen=True)
class Draft:
    actor: int
    key: str
    old_raw: str | None
    old_effective: int | None
    revision: int
    value: int | None
    new_effective: int | None
    nonce: str


def preview(db: DB, cfg: Config, actor: int, key: str, action: str, text: str, revision: int) -> Draft:
    require_admin(cfg, actor)
    current = inspect(db, cfg, key)
    if revision != current["revision"]:
        raise SettingsError("Тариф уже изменён. Откройте его заново")
    raw = db.kv_get(f"price:{key}")
    if raw is not None and _stored(raw) is None:
        raise SettingsError("Нестандартное сохранённое значение. Проверьте тариф в Telegram")
    if action == "set":
        value = parse_value(key, text)
    elif action == "default" and text == "":
        value = None
    elif action == "undo" and text == "":
        ok, value = _previous(raw, _latest(db, key))
        if not ok:
            raise SettingsError("Предыдущая версия недоступна")
    else:
        raise SettingsError("Неизвестное действие")
    new_effective = cfg.prices.get(key) if value is None else value
    unset_template = key.startswith("PRICE_") and value is None and key not in cfg.prices
    if not unset_template and (new_effective is None or not valid_value(key, new_effective)):
        raise SettingsError("Значение вне допустимого диапазона")
    if (None if value is None else str(value)) == raw:
        raise SettingsError("Значение уже установлено")
    return Draft(actor, key, raw, effective(db, cfg, key), revision, value, new_effective, secrets.token_urlsafe(18))


def confirm(db: DB, cfg: Config, actor: int, draft: Draft) -> None:
    require_admin(cfg, actor)
    if draft.actor != actor:
        raise SettingsError("Подтверждение устарело")
    with db.tx() as c:
        current = inspect(db, cfg, draft.key)
        if (current["revision"] != draft.revision or db.kv_get(f"price:{draft.key}") != draft.old_raw
                or effective(db, cfg, draft.key) != draft.old_effective
                or (draft.value is None and cfg.prices.get(draft.key) != draft.new_effective)):
            raise SettingsError("Тариф уже изменён. Откройте его заново")
        new = "default" if draft.value is None else str(draft.value)
        if draft.value is None:
            c.execute("DELETE FROM kv WHERE key=?", (f"price:{draft.key}",))
        else:
            db.kv_set(f"price:{draft.key}", new)
        db.log_admin(actor, "price", target=draft.key, detail=f"old={draft.old_raw or 'default'};new={new}")
