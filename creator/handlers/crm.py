"""Private CRM workspace, with explicit confirmation and bounded catalog views."""
from __future__ import annotations

import html
import re
import secrets
import sqlite3
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from creator import bot_broadcast as bcb
from creator import crm
from creator.handlers.access import private_admin
from creator.keyboards import btn, ikb, pager, status_icon
from creator.money import rub
from creator.platform_config import TEMPLATES, allowed
from creator.services import Ctx
from creator.staff_access import parse_uid, reserved
from creator.states import CRM
from creator.ui import copy_btn, grid, screen, show

router = Router(name="crm")
STAGES = {"all": "Все", **crm.STAGES}
TEMPLATE_FILTERS = {"all": "Все", **TEMPLATES}
FIELD_LABELS = {"stage": "CRM-статус", "flag": "Условие", "status": "Состояние", "template": "Шаблон"}
NONCE_RE = r"[0-9a-f]{12}"


@dataclass(frozen=True)
class Catalog:
    kind: str
    nonce: str
    stage: str = "all"
    flag: str = "all"
    status: str = "all"
    template: str = "all"
    owner: int = 0
    query: str = ""


def _nonce() -> str:
    return secrets.token_hex(6)


def _fields(view: Catalog) -> dict:
    if view.kind == "clients":
        return {"stage": STAGES, "flag": crm.CLIENT_FLAGS}
    if view.kind == "bots":
        return {"status": crm.BOT_STATUS, "template": TEMPLATE_FILTERS, "flag": crm.BOT_FLAGS}
    raise crm.CRMError("Кнопка устарела")


def _new_catalog(kind: str, owner: int = 0) -> Catalog:
    view = Catalog(kind, _nonce(), owner=owner)
    _fields(view)
    return view


def _username(value) -> str:
    return "@" + value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_]{1,32}", value) else "—"


def _name(value, limit=48) -> str:
    return html.escape(str(value or "—")[:limit])


def _date(value: int) -> str:
    return datetime.fromtimestamp(value, timezone.utc).strftime("%d.%m.%Y %H:%M UTC")


def _home():
    return screen("🗂 CRM и каталог ботов", "Клиентские статусы, обращения и индивидуальный допуск новых заказов.",
                  "Каталог ботов с совместными фильтрами и поиском.",
                  details_lines=["CRM-статус — внутренняя отметка, не блокировка и не тариф.",
                                 "Настройки существующих ботов и принятые платежи сохраняются."], expandable=True), ikb(
        [btn("👥 Клиенты", "crm:open:clients", ButtonStyle.PRIMARY), btn("🤖 Боты", "crm:open:bots")],
        [btn("📜 Журнал CRM", "a:alog:0:crm"), btn("🏠 Панель", "a:main")])


def _catalog_view(ctx: Ctx, view: Catalog, page: int):
    fields = _fields(view)
    if view.kind == "clients":
        data = crm.clients(ctx.db, view.stage, view.flag, view.query, page)
        header = "👥 CRM · Клиенты"
    else:
        data = crm.bots(ctx.db, view.status, view.template, view.flag, view.owner, view.query, page)
        header = "🤖 CRM · Боты"
    prefix = f"crm:list:{view.nonce}:"
    rows = []
    details = []
    for row in data.rows:
        uid = row["id"]
        if view.kind == "clients":
            name = _username(row["username"])
            if name == "—":
                name = str(row["full_name"] or uid)[:28]
            mark = "🚫" if row["banned"] else "⏸" if row["orders_paused"] else "👤"
            rows.append([btn(f"{mark} {uid} · {name} · {row['bots']} б.", f"crm:client:{uid}")])
            details.append(f"{uid} · {html.escape(name)} · {crm.STAGES[row['stage']]}")
        else:
            name = _username(row["username"])
            rows.append([btn(f"{status_icon(row['status'])} ID {uid} · {name}", f"a:bot:{uid}")])
            details.append(f"ID {uid} · {html.escape(name)} · {TEMPLATES.get(row['template'], '—')}"
                           f" · {rub(row['hosting_balance'])}")
    nav = pager(data.page, data.pages, lambda n: prefix + str(n))
    rows += [nav]
    rows += [[btn(f"{FIELD_LABELS[key]}: {options[getattr(view, key)]}", f"crm:fields:{view.nonce}:{key}")]
             for key, options in fields.items()]
    rows.append([btn("🔎 Поиск", f"crm:search:{view.nonce}"), btn("Сброс фильтров", f"crm:reset:{view.nonce}")])
    if view.owner:
        rows.append([btn("⬅️ К клиенту", f"crm:client:{view.owner}"), btn("🏠 Панель", "a:main")])
    else:
        label = "⬅️ Клиенты" if view.kind == "clients" else "⬅️ Боты"
        rows.append([btn(label, f"a:g:{view.kind}"), btn("🏠 Панель", "a:main")])
    lines = [f"Всего: {data.total} · стр. {data.page + 1}/{data.pages}"]
    if view.owner:
        lines.append(f"Владелец: <code>{view.owner}</code>")
    if view.query:
        lines.append("Поиск активен")
    active = [f"{FIELD_LABELS[key]}: {options[getattr(view, key)]}" for key, options in fields.items()
              if getattr(view, key) != "all"]
    if active:
        lines.append(" · ".join(active))
    return screen(header, *lines, details_lines=details or ["По этим условиям ничего нет."], expandable=True), ikb(*rows)


def _filter_view(view: Catalog, key: str):
    fields = _fields(view)
    if key not in fields:
        raise crm.CRMError("Неизвестный фильтр")
    rows = grid([btn(("✅ " if value == getattr(view, key) else "") + label,
                     f"crm:filter:{view.nonce}:{key}:{value}") for value, label in fields[key].items()])
    return screen(f"🎚 {FIELD_LABELS[key]}", "Фильтры применяются совместно с поиском."), ikb(
        *rows, [btn("⬅️ Назад", f"crm:list:{view.nonce}:0")])


def _profile(ctx: Ctx, uid: int):
    with ctx.db.tx():
        user = ctx.db.one("SELECT id,username,full_name,banned,created_at FROM users WHERE id=?", uid)
        if not user:
            raise crm.CRMError("Клиент не найден")
        profile = crm.profile(ctx.db, uid)
        summary = crm.client_summary(ctx.db, uid)
        global_open = allowed(ctx.db, "orders")
    lines = [f"{_name(user['full_name'])} · {_username(user['username'])}", f"ID: <code>{uid}</code>",
             f"CRM: <b>{crm.STAGES[profile.stage]}</b> · версия {profile.revision}",
             f"Аккаунт: {'заблокирован' if user['banned'] else 'не заблокирован'}",
             f"Персональный допуск новых заказов: {'пауза' if profile.orders_paused else 'разрешён'}",
             f"Глобальный допуск: {'разрешён' if global_open else 'пауза'}"]
    detail = [f"Регистрация: {_date(user['created_at'])}",
              f"Ботов: {summary['total']} · запущено: {summary['running']} · ошибок: {summary['errors']}",
              f"VIP: {summary['vip']} · суммарный остаток хостинга: {rub(summary['hosting'])}",
              "Цена, блокировка, глобальные и шаблонные правила действуют отдельно."]
    rows = [[btn("🎚 CRM-статус", f"crm:stage:{uid}"), btn("📝 Отметить обращение", f"crm:note:{uid}")]]
    if not reserved(ctx.cfg, uid) or profile.orders_paused:
        action = "0" if profile.orders_paused else "1"
        rows.append([btn("▶️ Возобновить новые заказы" if profile.orders_paused else "⏸ Приостановить новые заказы",
                         f"crm:edit:{uid}:orders:{action}",
                         ButtonStyle.SUCCESS if profile.orders_paused else ButtonStyle.DANGER)])
    rows += [[btn("📜 История CRM", f"crm:hist:{uid}:0"), btn("🤖 Боты клиента", f"crm:owner:{uid}")],
             [btn("👤 Основная карточка", f"a:user:{uid}"), copy_btn("ID", str(uid))],
             [btn("⬅️ Клиенты", "crm:open:clients")]]
    return screen("👤 Карточка клиента · CRM", *lines, details_lines=detail, expandable=True), ikb(*rows)


def _choices(ctx: Ctx, uid: int, action: str):
    if not ctx.db.user(uid):
        raise crm.CRMError("Клиент не найден")
    profile = crm.profile(ctx.db, uid)
    options = crm.STAGES if action == "stage" else crm.NOTES
    rows = [[btn(("✅ " if action == "stage" and profile.stage == value else "") + label,
                 f"crm:edit:{uid}:{action}:{value}")] for value, label in options.items()]
    return screen("🎚 CRM-статус" if action == "stage" else "📝 Отметка обращения", f"Клиент: <code>{uid}</code>",
                  "Отметки видны только главным администраторам. Не меняют баланс, тариф или блокировку."), ikb(
        *rows, [btn("⬅️ Карточка", f"crm:client:{uid}")])


def _label(action: str, value: str | None) -> str:
    if value is None:
        return "—"
    return {"stage": crm.STAGES, "note": crm.NOTES, "orders": {"0": "Разрешено", "1": "Пауза"}}[action][value]


def _preview(draft: crm.Draft):
    detail = ["Подтверждение действует 10 минут. Изменения записываются в журнал."]
    if draft.action == "orders":
        detail.append("Только новые заказы на создание. Существующие боты, хостинг, выставленные счета, "
                      "монетизация и выводы сохраняются.")
    return screen("⚠️ Подтвердите изменение", f"Клиент: <code>{draft.uid}</code>",
                  f"Было: {_label(draft.action, draft.old)}", f"Будет: <b>{_label(draft.action, draft.value)}</b>",
                  f"Версия карточки: {draft.revision}", details_lines=detail, expandable=True), ikb(
        [btn("✅ Подтвердить", f"crm:confirm:{draft.nonce}", ButtonStyle.SUCCESS)],
        [btn("⬅️ Без сохранения", f"crm:client:{draft.uid}")])


def _history(ctx: Ctx, uid: int, page: int):
    if not ctx.db.user(uid):
        raise crm.CRMError("Клиент не найден")
    result = crm.history(ctx.db, uid, page)
    lines = []
    for row in result.rows:
        action = row["action"]
        lines.append(f"{_date(row['created_at'])} · версия {row['revision']} · админ {row['actor']}\n"
                     f"{_label(action, row['old_value'])} → {_label(action, row['new_value'])}")
    nav = []
    if result.page:
        nav.append(btn("⬅️", f"crm:hist:{uid}:{result.page - 1}"))
    if result.page + 1 < result.pages:
        nav.append(btn("➡️", f"crm:hist:{uid}:{result.page + 1}"))
    return screen("📜 История CRM", f"Клиент: <code>{uid}</code> · стр. {result.page + 1}/{result.pages}",
                  details_lines=lines or ["Записей пока нет."], expandable=True), ikb(
        nav, [btn("⬅️ Карточка", f"crm:client:{uid}")])


async def _discard(state: FSMContext, ctx: Ctx, actor: int) -> None:
    ctx.discard_pending_secrets(actor)
    bcb.clear_payload(actor)
    await state.clear()


async def _store_catalog(state: FSMContext, view: Catalog, *, searching: bool = False) -> None:
    await state.set_state(CRM.search if searching else CRM.catalog)
    await state.set_data({"crm_catalog": asdict(view)})


async def _catalog_state(state: FSMContext, nonce: str) -> Catalog:
    if await state.get_state() not in (CRM.catalog.state, CRM.search.state):
        raise crm.CRMError("Каталог устарел. Откройте его заново")
    data = (await state.get_data()).get("crm_catalog")
    if not isinstance(data, dict):
        raise crm.CRMError("Каталог устарел. Откройте его заново")
    view = Catalog(**data)
    if nonce != view.nonce:
        raise crm.CRMError("Каталог устарел. Откройте его заново")
    return view


@router.callback_query(F.data.startswith("crm:"))
async def callbacks(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    if not private_admin(cb, ctx):
        await cb.answer("Нет доступа", show_alert=True)
        return
    actor = cb.from_user.id
    parts = (cb.data or "").split(":")
    try:
        action = parts[1] if len(parts) >= 2 else ""
        if len(parts) == 3 and action == "confirm":
            if await state.get_state() != CRM.confirm.state:
                raise crm.CRMError("Подтверждение устарело")
            data = (await state.get_data()).get("crm_draft")
            if not isinstance(data, dict) or not private_admin(cb, ctx):
                raise crm.CRMError("Подтверждение устарело")
            profile = crm.confirm(ctx.db, ctx.cfg, actor, parts[2], crm.Draft(**data))
            await state.clear()
            await show(cb, *_profile(ctx, profile.user_id))
            await cb.answer("✅ Сохранено")
            return
        if len(parts) == 3 and action == "open" and parts[2] in ("clients", "bots"):
            await _discard(state, ctx, actor)
            view = _new_catalog(parts[2])
            text, kb = _catalog_view(ctx, view, 0)
            await _store_catalog(state, view)
        elif action in ("list", "fields", "filter", "reset", "search") and len(parts) >= 3:
            if not re.fullmatch(NONCE_RE, parts[2]):
                raise crm.CRMError("Кнопка устарела")
            view = await _catalog_state(state, parts[2])
            if not private_admin(cb, ctx):
                raise crm.CRMError("Нет доступа")
            if action == "list" and len(parts) == 4 and re.fullmatch(r"[0-9]{1,9}", parts[3]):
                text, kb = _catalog_view(ctx, view, int(parts[3]))
            elif action == "fields" and len(parts) == 4:
                text, kb = _filter_view(view, parts[3])
            elif action == "filter" and len(parts) == 5 and parts[3] in _fields(view) and parts[4] in _fields(view)[parts[3]]:
                view = replace(view, nonce=_nonce(), **{parts[3]: parts[4]})
                text, kb = _catalog_view(ctx, view, 0)
            elif action == "reset" and len(parts) == 3:
                view = _new_catalog(view.kind, view.owner)
                text, kb = _catalog_view(ctx, view, 0)
            elif action == "search" and len(parts) == 3:
                await _store_catalog(state, view, searching=True)
                await show(cb, screen("🔎 Поиск", "Введите ID, username или фрагмент имени/названия.",
                                      "До 64 символов, без токенов, ссылок и других секретов."), ikb(
                    [btn("⬅️ Без поиска", f"crm:list:{view.nonce}:0")]))
                await cb.answer()
                return
            else:
                raise crm.CRMError("Кнопка устарела")
            await _store_catalog(state, view)
            if action == "list":
                await state.update_data(crm_page=int(parts[3]))
        elif parts == ["crm", "home"]:
            await _discard(state, ctx, actor)
            text, kb = _home()
        elif action in ("client", "owner", "stage", "note", "hist", "edit") and len(parts) >= 3:
            uid = parse_uid(parts[2])
            if uid is None or not ctx.db.one("SELECT 1 FROM users WHERE id=?", uid):
                raise crm.CRMError("Клиент не найден")
            previous = await state.get_data() if await state.get_state() == CRM.catalog.state else {}
            await _discard(state, ctx, actor)
            if not private_admin(cb, ctx):
                raise crm.CRMError("Нет доступа")
            if action == "client" and len(parts) == 3:
                text, kb = _profile(ctx, uid)
                catalog = previous.get("crm_catalog")
                if catalog and catalog["kind"] == "clients":
                    await _store_catalog(state, Catalog(**catalog))
                    page = previous.get("crm_page", 0)
                    await state.update_data(crm_page=page)
                    kb.inline_keyboard[-1] = [btn("← К результатам", f"crm:list:{catalog['nonce']}:{page}"),
                                              btn("🏠 Панель", "a:main")]
            elif action == "owner" and len(parts) == 3:
                view = _new_catalog("bots", uid)
                text, kb = _catalog_view(ctx, view, 0)
                await _store_catalog(state, view)
            elif action in ("stage", "note") and len(parts) == 3:
                text, kb = _choices(ctx, uid, action)
            elif action == "hist" and len(parts) == 4 and re.fullmatch(r"[0-9]{1,9}", parts[3]):
                text, kb = _history(ctx, uid, int(parts[3]))
            elif action == "edit" and len(parts) == 5:
                draft = crm.preview(ctx.db, ctx.cfg, actor, uid, parts[3], parts[4])
                await state.set_state(CRM.confirm)
                await state.set_data({"crm_draft": asdict(draft)})
                text, kb = _preview(draft)
            else:
                raise crm.CRMError("Кнопка устарела")
        else:
            raise crm.CRMError("Кнопка устарела")
    except crm.CRMError as exc:
        await cb.answer(str(exc), show_alert=True)
        return
    except (sqlite3.Error, TypeError, ValueError, KeyError, OverflowError):
        await cb.answer("CRM временно недоступна. Откройте раздел заново.", show_alert=True)
        return
    if not private_admin(cb, ctx):
        await cb.answer("Нет доступа", show_alert=True)
        return
    await show(cb, text, kb)
    await cb.answer()


@router.message(CRM.search, F.text)
async def search_input(message: Message, state: FSMContext, ctx: Ctx) -> None:
    if not private_admin(message, ctx):
        await state.clear()
        return
    try:
        query = crm.normalize_query(message.text)
        data = (await state.get_data()).get("crm_catalog")
        if not isinstance(data, dict) or not private_admin(message, ctx):
            raise crm.CRMError("Каталог устарел. Откройте его заново")
        view = replace(Catalog(**data), query=query, nonce=_nonce())
        text, kb = _catalog_view(ctx, view, 0)
        await _store_catalog(state, view)
    except crm.CRMError as exc:
        await message.answer(str(exc))
        return
    except (sqlite3.Error, TypeError, ValueError, KeyError, OverflowError):
        await message.answer("CRM временно недоступна. Откройте раздел заново.")
        return
    if private_admin(message, ctx):
        await show(message, text, kb)
