"""Private configuration center: preview, explicit confirmation, history and rollback."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import asdict
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from child import templates
from creator import bot_broadcast as bcb
from creator import platform_config as policy
from creator.handlers.access import private_admin
from creator.keyboards import btn, ikb
from creator.money import rub
from creator.services import Ctx
from creator.states import PlatformConfig
from creator.ui import grid, screen, show

router = Router(name="platform_config")
SCOPES = {"all": "Весь креатор", **policy.TEMPLATES}
LABELS = {**policy.FEATURES, "ideas": "Приём новых идей"}
ACTIONS = {"on": "Разрешить", "off": "Приостановить", "default": "По умолчанию", "undo": "Откатить"}


def _value(value: int | None) -> str:
    return {None: "По умолчанию (разрешено)", 0: "Приостановлено", 1: "Разрешено"}[value]


def _label(key: str) -> str:
    feature, scope = key.split(".")
    return f"{LABELS[feature]} · {SCOPES[scope]}"


def _effective(ctx: Ctx, key: str) -> bool:
    feature, scope = key.split(".")
    return policy.allowed(ctx.db, feature, None if scope == "all" else scope)


def _mark(value: bool) -> str:
    return "🟢" if value else "⏸"


def _home():
    rows = [[btn("🌐 Глобальные настройки", "cf:scope:all", ButtonStyle.PRIMARY)]]
    rows += grid([btn(label, f"cf:scope:{key}") for key, label in policy.TEMPLATES.items()])
    rows += [[btn("💰 Цены и тарифы", "a:prices"), btn("🔑 Ключи", "ik:home")],
             [btn("📡 Источники ОП", "src:home"), btn("📜 Журнал", "a:alog:0:config")],
             [btn("⬅️ Настройки", "a:g:settings")]]
    text = screen("⚙️ Центр конфигурации", "Управляйте приёмом новых заказов, заявок и идей без деплоя.",
                  "Глобальный запрет имеет приоритет над разрешением для отдельного шаблона.",
                  details_lines=["Действующие боты, уже принятые заявки, ранее выставленные счета и выплаты сохраняются.",
                                 "Это политика приёма, а не диагностика доступности внешних сетей."], expandable=True)
    return text, ikb(*rows)


def _scope(ctx: Ctx, scope: str):
    features = list(policy.FEATURES) + (["ideas"] if scope == "all" else [])
    rows = []
    lines = []
    for feature in features:
        key = f"{feature}.{scope}"
        enabled = _effective(ctx, key)
        lines.append(f"{_mark(enabled)} {LABELS[feature]}: {'разрешено' if enabled else 'пауза'}")
        rows.append([btn(f"{_mark(enabled)} {LABELS[feature]}", f"cf:detail:{key}")])
    rows.append([btn("⬅️ Центр конфигурации", "cf:home")])
    text = screen(f"🎚 {SCOPES[scope]}", *lines,
                  details_lines=["Показаны только правила приёма. Цена, минимальная аудитория, "
                                 "ключи и доступность API — отдельно."])
    return text, ikb(*rows)


def _price_line(ctx: Ctx, key: str, title: str, monetary: bool = True) -> str:
    try:
        price = ctx.price_or_none(key)
    except (ValueError, KeyError, TypeError, OverflowError):
        return f"{title}: не удалось прочитать"
    if price is None:
        return f"{title}: не задано"
    raw = ctx.db.kv_get(f"price:{key}")
    source = "БД" if raw is not None and raw.lstrip("-").isdigit() else "конфигурация запуска"
    return f"{title}: {rub(price) if monetary else price} · {source}"


def _detail(ctx: Ctx, key: str):
    item = policy.get(ctx.db, key)
    feature, scope = key.split(".")
    lines = [f"Сохранённое значение: <b>{_value(item.value)}</b>",
             f"Источник: {'значение по умолчанию' if item.value is None else 'БД креатора'} · версия {item.revision}",
             f"Политика приёма: <b>{'разрешено' if _effective(ctx, key) else 'приостановлено'}</b>"]
    if scope != "all":
        lines.append(f"Глобальное правило: {_value(policy.get(ctx.db, feature + '.all').value)}")
    if feature == "orders" and scope != "all":
        try:
            availability = "доступен" if ctx.template_on_sale(scope) else "недоступен"
        except (ValueError, KeyError, TypeError, OverflowError):
            availability = "не удалось проверить"
        lines += [_price_line(ctx, templates.info(scope).price_key, "Цена создания"),
                  f"Новый заказ: {availability}"]
    if feature in ("tgrass", "piarflow", "boostly"):
        lines += [_price_line(ctx, feature.upper() + "_REWARD", "Награда владельцу"),
                  _price_line(ctx, feature.upper() + "_MIN_USERS", "Минимум пользователей", False),
                  "Служба в процессе: " + ("создана" if getattr(ctx, feature) is not None else "не создана")]
    if feature == "mgram":
        lines.append("Только новые подключения к Partner API рассылок, не задания хаба MGRAM.")
    rows = []
    actions = [("on", 1), ("off", 0), ("default", None)]
    rows += grid([btn(ACTIONS[action], f"cf:edit:{key}:{action}",
                      ButtonStyle.DANGER if action == "off" else None)
                  for action, value in actions if value != item.value])
    if item.revision:
        rows.append([btn("↩️ Восстановить предыдущее значение", f"cf:edit:{key}:undo")])
    rows.append([btn("📜 История", f"cf:hist:{key}:0")])
    if feature in ("orders", "tgrass", "piarflow", "boostly"):
        rows.append([btn("💰 Тарифы и пороги", "a:prices:boostly" if feature == "boostly" else "a:prices")])
    elif feature == "mgram":
        rows.append([btn("🔑 Настройки ключей", "ik:home")])
    elif feature == "ideas":
        rows.append([btn("💡 Награда за идеи", "a:set:reward")])
    rows.append([btn("⬅️ Назад", f"cf:scope:{scope}")])
    return screen(_label(key), *lines), ikb(*rows)


def _preview(draft: policy.Draft):
    text = screen("⚠️ Подтвердите изменение", _label(draft.key),
                  f"Было: {_value(draft.old_value)}", f"Будет: <b>{_value(draft.value)}</b>",
                  f"Ожидаемая версия: {draft.revision}",
                  details_lines=["Меняется только правило приёма новых операций.",
                                 "Глобальный запрет имеет приоритет. Существующие операции не отменяются.",
                                 "Подтверждение действует 10 минут."], expandable=True)
    return text, ikb([btn("✅ Подтвердить", f"cf:confirm:{draft.nonce}", ButtonStyle.SUCCESS)],
                     [btn("⬅️ Без сохранения", f"cf:detail:{draft.key}")])


def _history(ctx: Ctx, key: str, page: int):
    rows, page, pages = policy.history(ctx.db, key, page)
    lines = [f"{_label(key)} · стр. {page + 1}/{pages}"]
    for row in rows:
        when = datetime.fromtimestamp(row["created_at"], timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
        lines.append(f"Версия {row['revision']} · {when} · ID {row['actor']}\n"
                     f"{_value(row['old_value'])} → {_value(row['new_value'])}")
    if not rows:
        lines.append("Изменений ещё нет.")
    nav = []
    if page:
        nav.append(btn("⬅️", f"cf:hist:{key}:{page - 1}"))
    if page + 1 < pages:
        nav.append(btn("➡️", f"cf:hist:{key}:{page + 1}"))
    return screen("📜 История конфигурации", *lines), ikb(nav, [btn("⬅️ К настройке", f"cf:detail:{key}")])


async def _discard(state: FSMContext, ctx: Ctx, uid: int) -> None:
    ctx.discard_pending_secrets(uid)
    bcb.clear_payload(uid)
    await state.clear()


@router.callback_query(F.data.startswith("cf:"))
async def callbacks(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    if not private_admin(cb, ctx):
        await cb.answer("Нет доступа", show_alert=True)
        return
    uid = cb.from_user.id
    parts = cb.data.split(":")
    try:
        if len(parts) == 3 and parts[1] == "confirm":
            if await state.get_state() != PlatformConfig.confirm.state:
                raise policy.PolicyError("Подтверждение устарело")
            data = (await state.get_data()).get("platform_draft")
            if not isinstance(data, dict):
                raise policy.PolicyError("Подтверждение устарело")
            draft = policy.Draft(**data)
            if not private_admin(cb, ctx):
                raise policy.PolicyError("Нет доступа")
            result = policy.confirm(ctx.db, ctx.cfg, uid, parts[2], draft)
            await state.clear()
            text, kb = _detail(ctx, result.key)
            await show(cb, text, kb)
            await cb.answer("✅ Сохранено")
            return
        if len(parts) == 4 and parts[1] == "edit" and parts[2] in policy.KEYS and parts[3] in ACTIONS:
            draft = policy.preview(ctx.db, ctx.cfg, uid, parts[2], parts[3])
            await _discard(state, ctx, uid)
            await state.set_state(PlatformConfig.confirm)
            await state.set_data({"platform_draft": asdict(draft)})
            text, kb = _preview(draft)
        elif parts == ["cf", "home"]:
            await _discard(state, ctx, uid)
            text, kb = _home()
        elif len(parts) == 3 and parts[1] == "scope" and parts[2] in SCOPES:
            await _discard(state, ctx, uid)
            text, kb = _scope(ctx, parts[2])
        elif len(parts) == 3 and parts[1] == "detail" and parts[2] in policy.KEYS:
            await _discard(state, ctx, uid)
            text, kb = _detail(ctx, parts[2])
        elif (len(parts) == 4 and parts[1] == "hist" and parts[2] in policy.KEYS
              and re.fullmatch(r"[0-9]{1,9}", parts[3])):
            await _discard(state, ctx, uid)
            text, kb = _history(ctx, parts[2], int(parts[3]))
        else:
            raise policy.PolicyError("Кнопка устарела")
    except policy.PolicyError as exc:
        await cb.answer(str(exc), show_alert=True)
        return
    except (sqlite3.Error, TypeError, ValueError, KeyError, OverflowError):
        await cb.answer("Настройки временно недоступны. Откройте раздел заново.", show_alert=True)
        return
    await show(cb, text, kb)
    await cb.answer()
