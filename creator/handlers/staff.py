"""Admin Panel 2.0: grant editor for full admins, isolated read-only staff workspace."""
from __future__ import annotations

import html
import re
from dataclasses import asdict
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from creator import bot_broadcast as bcb
from creator import staff_access as access
from creator import staff_views as views
from creator.admin_overview import finance_summary
from creator.db import now
from creator.finance_center import cash_report, current_month
from creator.finance_obligations import obligations
from creator.handlers.access import own_private_chat, private_admin
from creator.keyboards import BTN_ADMIN, STATUS_TEXT, btn, ikb
from creator.money import rub
from creator.services import Ctx
from creator.states import StaffAccess
from creator.ui import copy_btn, grid, screen, show

router = Router(name="staff")
ROLE_LABELS = {"support": "Поддержка", "ops": "Техподдержка", "finance": "Финансы", "analyst": "Аналитик"}
DURATION_LABELS = {"1d": "1 сутки", "7d": "7 дней", "30d": "30 дней", "forever": "Бессрочно"}
# Known values only. Never display arbitrary database error strings or unknown templates.
TEMPLATE_LABELS = {"clicker": "Кликер", "refbot": "Реф. бот", "starbot": "RefStars",
                   "microtasks": "Задания", "digishop": "Цифровой магазин", "gram": "GRAM Арена"}


def _username(value: str | None) -> str:
    return "@" + value if value and re.fullmatch(r"[A-Za-z0-9_]{1,32}", value) else "—"


def _expiry(value: int | None) -> str:
    return "бессрочно" if value is None else datetime.fromtimestamp(value, timezone.utc).strftime("%d.%m.%Y %H:%M UTC")


def _status(row, ctx: Ctx, ts: int) -> str:
    if access.reserved(ctx.cfg, row["user_id"]):
        return "конфигурация"
    if not row["mask"]:
        return "отозван"
    if row["banned"] is None or row["banned"]:
        return "заблокирован / нет аккаунта"
    if row["expires_at"] is not None and row["expires_at"] <= ts:
        return "истёк"
    return "активен"


def _nav(prefix: str, page: access.Page, suffix: str = "") -> list:
    return ([btn("⬅️", f"{prefix}:{page.page - 1}{suffix}")] if page.page > 0 else []) + (
        [btn("➡️", f"{prefix}:{page.page + 1}{suffix}")] if page.page < page.pages - 1 else [])


async def _reset_admin_drafts(state: FSMContext, ctx: Ctx, uid: int) -> None:
    ctx.discard_pending_secrets(uid)
    bcb.clear_payload(uid)
    await state.clear()


async def _deny(cb: CallbackQuery) -> None:
    await cb.answer("Нет доступа или кнопка устарела", show_alert=True)


def _manage_view(ctx: Ctx, number: int):
    page = access.grant_page(ctx.db, number)
    stamp = now()
    root_ids = sorted(ctx.cfg.admin_ids)
    root_text = ", ".join(str(uid) for uid in root_ids[:8]) or "не заданы"
    if len(root_ids) > 8:
        root_text += f" и ещё {len(root_ids) - 8}"
    lines = [f"Главные администраторы ({len(root_ids)}): <code>{html.escape(root_text)}</code>",
             f"Согласующий выводы: <code>{ctx.cfg.approver or 'не задан'}</code>",
             "Эти полномочия меняются только в конфигурации сервера.",
             f"Записей сотрудников: {page.total} · стр. {page.page + 1}/{page.pages}"]
    rows = [[btn("➕ Назначить / найти по ID", "a:staff:new", ButtonStyle.PRIMARY)]]
    for row in page.rows:
        uid = row["user_id"]
        status = _status(row, ctx, stamp)
        rows.append([btn(f"{uid} · {_username(row['username'])} · {status}", f"a:staff:edit:{uid}")])
    rows += [_nav("a:staff", page), [btn("📜 Журнал доступа", "a:alog:0:access")],
             [btn("🏠 Панель", "a:main")]]
    return screen("👥 Команда и права", *lines,
                  details_lines=["Делегированные права только на чтение.", "Роли можно сочетать и ограничивать по времени."],
                  expandable=True), ikb(*rows)


def _draft_view(ctx: Ctx, draft: access.Draft):
    grant = access.get_grant(ctx.db, draft.uid)
    row = ctx.db.one("SELECT username,banned FROM users WHERE id=?", draft.uid)
    head = f"Сотрудник: <code>{draft.uid}</code> · {_username(row['username']) if row else 'нет аккаунта'}"
    before = [label for bit, label in access.PERMISSIONS.items() if grant.mask & bit]
    after = [label for bit, label in access.PERMISSIONS.items() if draft.mask & bit]
    active = grant.active(now()) and row is not None and not row["banned"]
    lines = [head, f"Текущая версия: {grant.revision} · {'активна' if active else 'неактивна'}",
             "Текущие права: " + ("; ".join(before) or "нет"),
             "<b>После подтверждения:</b> " + ("; ".join(after) or "доступ отозван"),
             "Срок: " + (_expiry(draft.expires_at) if draft.mask else "не применяется"),
             "До сохранения изменения не действуют."]
    if grant.revision != draft.revision:
        lines.append("⚠️ Права изменены другим администратором. Откройте карточку заново.")
    prefix = f"a:staff:d:{draft.nonce}:"
    rows = grid([btn(label, prefix + "preset_" + key) for key, label in ROLE_LABELS.items()])
    rows += [[btn(("✅ " if draft.mask & bit else "▫️ ") + label, prefix + f"toggle_{bit}")]
             for bit, label in access.PERMISSIONS.items()]
    rows += grid([btn(label, prefix + "duration_" + key) for key, label in DURATION_LABELS.items()])
    rows += [[btn("🚫 Снять все права", prefix + "revoke")],
             [btn("✅ Подтвердить изменение" if draft.mask else "⚠️ Подтвердить отзыв доступа",
                  prefix + "save", ButtonStyle.SUCCESS if draft.mask else ButtonStyle.DANGER)],
             [btn("⬅️ Без сохранения", "a:staff:0")]]
    return screen("🔐 Настройка доступа", *lines), ikb(*rows)


async def _begin_draft(target, state: FSMContext, ctx: Ctx, uid: int) -> None:
    if not private_admin(target, ctx):
        return
    if access.reserved(ctx.cfg, uid):
        text = "Права этого аккаунта управляются конфигурацией сервера. Изменение здесь запрещено."
    else:
        user = ctx.db.one("SELECT banned FROM users WHERE id=?", uid)
        grant = access.get_grant(ctx.db, uid)
        # Revocation remains possible for previously granted, now banned/missing staff.
        if grant.revision or (user is not None and not user["banned"]):
            draft = access.new_draft(grant, now())
            await state.set_state(StaffAccess.draft)
            await state.set_data({"staff_draft": asdict(draft)})
            if private_admin(target, ctx):
                await show(target, *_draft_view(ctx, draft))
            return
        text = "Пользователь не найден или заблокирован. Попросите сотрудника запустить бота через /start."
    await state.clear()
    await show(target, screen("🔐 Настройка доступа", text), ikb([btn("⬅️ Команда", "a:staff:0")]))


@router.callback_query(F.data.startswith("a:staff:"))
async def manage(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    if not private_admin(cb, ctx):
        return await _deny(cb)
    raw = cb.data or ""
    match = re.fullmatch(r"a:staff:([0-9]{1,6})", raw)
    if match:
        await _reset_admin_drafts(state, ctx, cb.from_user.id)
        if not private_admin(cb, ctx):
            return await _deny(cb)
        await show(cb, *_manage_view(ctx, int(match[1])))
    elif raw == "a:staff:new":
        await _reset_admin_drafts(state, ctx, cb.from_user.id)
        await state.set_state(StaffAccess.target)
        await show(cb, screen("➕ Назначение сотрудника", "Введите числовой Telegram ID сотрудника.",
                              "Сотрудник должен ранее запустить конструктор."),
                   ikb([btn("⬅️ Отмена", "a:staff:0")]))
    elif raw.startswith("a:staff:edit:"):
        uid = access.parse_uid(raw.removeprefix("a:staff:edit:"))
        if uid is None:
            return await _deny(cb)
        await _reset_admin_drafts(state, ctx, cb.from_user.id)
        await _begin_draft(cb, state, ctx, uid)
    else:
        match = re.fullmatch(r"a:staff:d:([0-9a-f]{16}):([a-z0-9_]+)", raw)
        if not match or await state.get_state() != StaffAccess.draft.state:
            return await _deny(cb)
        data = (await state.get_data()).get("staff_draft")
        if not data:
            return await _deny(cb)
        draft = access.Draft(**data)
        nonce, action = match.groups()
        if not private_admin(cb, ctx):
            return await _deny(cb)
        try:
            if action == "save":
                grant = access.confirm_draft(ctx.db, ctx.cfg, cb.from_user.id, draft, nonce)
                await state.clear()
                await show(cb, screen("✅ Доступ сохранён", f"Telegram ID: <code>{grant.user_id}</code>",
                                      f"Версия: {grant.revision} · права {'назначены' if grant.mask else 'сняты'}"),
                           ikb([btn("⬅️ Команда", "a:staff:0")]))
            else:
                draft = access.edit_draft(draft, nonce, action, now())
                await state.set_data({"staff_draft": asdict(draft)})
                if private_admin(cb, ctx):
                    await show(cb, *_draft_view(ctx, draft))
        except access.GrantError as exc:
            await cb.answer(str(exc), show_alert=True)
            return
    await cb.answer()


@router.message(StaffAccess.target, F.text)
async def target_input(message: Message, state: FSMContext, ctx: Ctx) -> None:
    if not private_admin(message, ctx):
        await state.clear()
        return
    uid = access.parse_uid((message.text or "").strip())
    if uid is None:
        await message.answer("Введите корректный числовой Telegram ID или /cancel.")
        return
    await _begin_draft(message, state, ctx, uid)


def _staff_home(ctx: Ctx, uid: int, mask: int):
    grant = access.get_grant(ctx.db, uid)
    buttons = [(access.SUPPORT, "👤 Клиенты", "staff:users:0:all"),
               (access.OPERATIONS, "🤖 Мониторинг ботов", "staff:bots:0:all"),
               (access.FINANCE, "💰 Финансовые отчёты", "staff:finance:7"),
               (access.ANALYTICS, "📊 Аналитика", "staff:analytics")]
    rows = grid([btn(label, path) for bit, label, path in buttons if mask & bit],2)
    rows.append([btn("🏠 В Креатор", "home:main")])
    return screen("🛠 Рабочая панель сотрудника", "Доступ только на чтение.", f"Срок: {_expiry(grant.expires_at)}",
                  details_lines=[label for bit, label in access.PERMISSIONS.items() if mask & bit]), ikb(*rows)


@router.message(Command("admin"))
@router.message(F.text == BTN_ADMIN)
async def staff_open(message: Message, state: FSMContext, ctx: Ctx) -> None:
    # Full admins are handled by the legacy private-admin router before this router.
    if not own_private_chat(message) or not ctx.staff_mask(message.from_user.id):
        return
    await state.clear()
    ctx.discard_pending_secrets(message.from_user.id)
    if not (mask := ctx.staff_mask(message.from_user.id)):
        return
    await show(message, *_staff_home(ctx, message.from_user.id, mask))


def _label(kind: str, row) -> str:
    if kind == "bots":
        return f"ID {row['id']} · {_username(row['username'])} · {STATUS_TEXT.get(row['status'], 'неизвестно')}"
    return f"ID {row['id']} · {_username(row['username'])} · ботов {row['bots']}"


def _catalog_view(ctx: Ctx, route: access.Route):
    kind = route.kind
    page = views.catalog(ctx.db, kind, route.number, route.filter)
    flts = access.BOT_FILTERS if kind == "bots" else access.USER_FILTERS
    title = "🤖 Мониторинг ботов" if kind == "bots" else "👤 Каталог клиентов"
    rows = [[btn(_label(kind, row), f"staff:{kind[:-1]}:{row['id']}")] for row in page.rows]
    rows += [_nav(f"staff:{kind}", page, f":{route.filter}")]
    rows += grid([btn(("✅ " if flt == route.filter else "") + label, f"staff:{kind}:0:{flt}")
                  for flt, label in flts.items()])
    rows += [[btn("🔎 Найти по ID / @username", f"staff:find:{kind}")], [btn("⬅️ Рабочая панель", "staff:home")]]
    return screen(title, f"Всего: {page.total} · стр. {page.page + 1}/{page.pages}",
                  f"Фильтр: {flts[route.filter]}", "Только записанные данные; без изменений."), ikb(*rows)


def _card_view(ctx: Ctx, kind: str, uid: int):
    row = views.record(ctx.db, kind, uid)
    title = "🤖 Карточка бота" if kind == "bots" else "👤 Карточка клиента"
    rows = [[btn("⬅️ Каталог", f"staff:{kind}:0:all")], [btn("🏠 Рабочая панель", "staff:home")]]
    if row is None:
        return screen(title, "Не найдено."), ikb(*rows)
    lines = [f"ID: <code>{uid}</code> · {_username(row['username'])}"]
    if kind == "bots":
        lines += [f"Шаблон: {TEMPLATE_LABELS.get(row['template'], 'неизвестно')}",
                  f"Статус: {STATUS_TEXT.get(row['status'], 'неизвестно')}",
                  "Запланирован запуск: " + ("да" if row["desired"] else "нет"),
                  "Записанное состояние, не проверка ответа Telegram."]
        if row["status"] == "error":
            from creator import support_link
            error = ctx.db.scalar("SELECT substr(last_error,1,400) FROM bots WHERE id=? AND deleted=0", uid)
            reason, tip = support_link.CAUSES[support_link.classify(error)]
            lines.extend([reason, tip])
    else:
        lines += ["Доступ: " + ("заблокирован" if row["banned"] else "не заблокирован"),
                  f"Действующих записей ботов: {row['bots']}"]
    return screen(title, *lines), ikb([copy_btn("📋 Копировать ID", str(uid))], *rows)


def _finance_view(ctx: Ctx, days: int):
    report = finance_summary(ctx.db, days)
    reserve = obligations(ctx.db)
    cash = cash_report(ctx.db, current_month())
    net = rub(cash.net) if cash.net is not None else "нет полной сверки"
    text = screen("💰 Финансовые отчёты", f"Период: {days} дней" if days else "Период: всё время",
                  f"Записанные платежи: {report.payment_count} · {rub(report.payment_total)}",
                  f"Ориентир резерва: {rub(reserve.balance_reserve_indicator)}",
                  f"Ожидающие выводы: {reserve.pending_withdrawals} · к выплате {rub(reserve.pending_net_kop)}",
                  f"Денежный поток {cash.month} (UTC): {net}",
                  details_lines=[f"Остатки хостинга: {rub(reserve.hosting_kop)}",
                                 f"Boostly на удержании: {rub(reserve.boostly_held_kop)}",
                                 "Это локальные показатели, не банковский остаток и не прибыль. Только чтение."],
                  expandable=True)
    buttons = [btn(("✅ " if days == d else "") + label, f"staff:finance:{d}")
               for d, label in [(7, "7 дней"), (30, "30 дней"), (0, "Всё время")]]
    return text, ikb(buttons, [btn("⬅️ Рабочая панель", "staff:home")])


def _analytics_view(ctx: Ctx):
    users, banned, records = views.analytics(ctx.db)
    totals = dict.fromkeys(TEMPLATE_LABELS, 0)
    other = running = errors = stopped = 0
    for row in records:
        n = row["n"]
        if row["template"] in totals:
            totals[row["template"]] += n
        else:
            other += n
        running += n if row["status"] == "running" else 0
        errors += n if row["status"] == "error" else 0
        stopped += n if row["status"] == "stopped" else 0
    lines = [f"{TEMPLATE_LABELS[key]}: {n}" for key, n in totals.items()]
    if other:
        lines.append(f"Другие: {other}")
    return screen("📊 Общая аналитика", f"Клиентов: {users} · заблокированы: {banned}",
                  f"Ботов: {sum(totals.values()) + other} · запущены: {running}",
                  f"Ошибки: {errors} · остановлены: {stopped}", details_lines=lines), ikb(
                      [btn("🔄 Обновить", "staff:analytics")], [btn("⬅️ Рабочая панель", "staff:home")])


@router.callback_query(F.data.startswith("staff:"))
async def workspace(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    route = access.parse_route(cb.data)
    if not own_private_chat(cb) or not access.allowed(ctx.staff_mask(cb.from_user.id), route):
        return await _deny(cb)
    # Re-check after FSM awaits; no await between the final permission check and data access.
    if route.kind == "find":
        await state.clear()
        await state.set_state(StaffAccess.lookup)
        await state.set_data({"staff_lookup": route.filter, "staff_deadline": now() + access.DRAFT_TTL})
    else:
        await state.clear()
    ctx.discard_pending_secrets(cb.from_user.id)
    mask = ctx.staff_mask(cb.from_user.id)
    if not access.allowed(mask, route):
        return await _deny(cb)
    if route.kind == "home":
        result = _staff_home(ctx, cb.from_user.id, mask)
    elif route.kind in ("bots", "users"):
        result = _catalog_view(ctx, route)
    elif route.kind in ("bot", "user"):
        result = _card_view(ctx, route.kind + "s", route.number)
    elif route.kind == "finance":
        result = _finance_view(ctx, route.number)
    elif route.kind == "analytics":
        result = _analytics_view(ctx)
    else:  # explicit find route
        result = (screen("🔎 Поиск", "Введите ID или @username. Поиск по точному совпадению."),
                  ikb([btn("⬅️ Отмена", f"staff:{route.filter}:0:all")]))
    await show(cb, *result)
    await cb.answer()


@router.message(StaffAccess.lookup, F.text)
async def staff_lookup(message: Message, state: FSMContext, ctx: Ctx) -> None:
    data = await state.get_data()
    kind = data.get("staff_lookup")
    route = access.parse_route(f"staff:find:{kind}")
    if (not own_private_chat(message) or not access.allowed(ctx.staff_mask(message.from_user.id), route)
            or data.get("staff_deadline", 0) <= now()):
        await state.clear()
        return
    try:
        records = views.lookup(ctx.db, kind, message.text or "")
    except ValueError:
        await message.answer("Введите корректный ID или @username, либо /cancel.")
        return
    await state.clear()
    if not access.allowed(ctx.staff_mask(message.from_user.id), route):
        return
    rows = [[btn(_label(kind, row), f"staff:{kind[:-1]}:{row['id']}")] for row in records]
    rows += [[btn("🔎 Повторить поиск", f"staff:find:{kind}")], [btn("⬅️ Каталог", f"staff:{kind}:0:all")]]
    await show(message, screen("🔎 Результаты поиска", f"Совпадений показано: {len(records)} (до {access.PAGE})"), ikb(*rows))
