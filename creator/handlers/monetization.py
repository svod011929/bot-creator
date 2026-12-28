"""Owner workspace: reports, current bot catalog, connection conditions. No mutations."""
from __future__ import annotations

import asyncio
import re
import sqlite3

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from creator import income_center
from creator import monetization as m
from creator.handlers.access import own_private_chat, private_admin
from creator.handlers.mgram import minimum
from creator.integration_keys import value
from creator.money import rub
from creator.platform_config import allowed
from creator.services import Ctx
from creator.ui import btn, ikb, screen
from creator.withdrawals import available

router = Router(name="monetization")
BOT = re.compile(r"(?:b:([1-9][0-9]{0,18}):g:earn|mon:(bot|terms):([1-9][0-9]{0,18}):(7|30|all))")
HOME = re.compile(r"mon:home:(7|30|all)")
LIST = re.compile(r"mon:list:(7|30|all):([0-9]{1,9})")
DENIED = "Бот не найден или действие устарело."
ACTIVE = "Завершите текущую настройку или нажмите /cancel."
FIN_NOTE = ("Начисления по дате записи и корректировки по дате списания. Это не доступный баланс, "
            "не выплаты рекламной сети и не чистая прибыль. Доход от рассылок не включён.")


def _period_row(prefix: str, selected: str):
    return [btn(("• " if period == selected else "") + label, f"{prefix}:{period}")
            for period, label in m.PERIODS.items()]


def _configured(ctx: Ctx) -> dict[str, bool]:
    # Only booleans are returned. No probes or calls to remote networks.
    return {"tgrass": ctx.tgrass is not None, "piarflow": ctx.piarflow is not None,
            "mgram": bool(value(ctx.cfg, "mgram_partner"))}


def _home_view(ctx: Ctx, uid: int, period: str):
    report, center = income_center.snapshot(ctx.db, uid, period)
    count = ctx.db.scalar("SELECT COUNT(*) FROM bots WHERE owner_id=? AND deleted=0", uid)
    funds = available(ctx.db, uid)
    text = screen(f"📈 Монетизация 2.0 · {m.PERIODS[period]}", f"Ботов в управлении: {count}",
                  f"Баланс: {rub(funds.balance)} · доступно к выводу: {rub(funds.available)}",
                  *m.report_lines(report), *income_center.lines(center), details_lines=m.hold_lines(report.holds) + [
                      "Доступно к выводу — по прежним правилам общего баланса; архивные удержания Boostly "
                      "не увеличивают эту сумму автоматически. Сумма доступности не зависит от выбранного периода.",
                      "Личная история включает начисления и удержания ранее проданных или удалённых ботов, "
                      "если получателем были вы.", FIN_NOTE], expandable=True)
    return text, ikb(_period_row("mon:home", period),
                     [btn("🤖 Выбрать бота", f"mon:list:{period}:0", "primary")],
                     [btn("🌐 Сеть Креатора", "net:home")],
                     *[[btn(f"{i}. {b['label']} · {b['net']}", f"mon:bot:{b['id']}:{period}")]
                       for i, b in enumerate(center['top'], 1)],
                     [btn("💼 Баланс и вывод", "cab:main"), btn("📜 История операций", "cab:history")],
                     [btn("🔄 Обновить", f"mon:home:{period}")], [btn("🏠 Главная", "home:main")])


def _list_view(ctx: Ctx, uid: int, period: str, page: int):
    bots, page, pages, total = m.bot_page(ctx.db, uid, page)
    lines = [f"Текущих ботов: {total} · страница {page + 1}/{pages}"]
    if not bots:
        lines.append("У вас пока нет действующих карточек ботов. Личная история начислений сохранена в общем отчёте.")
    buttons = [[btn(f"{b.label} · #{b.id}" if b.username and m.USERNAME.fullmatch(b.username) else b.label,
                    f"mon:bot:{b.id}:{period}")] for b in bots]
    nav = []
    if page:
        nav.append(btn("⬅️", f"mon:list:{period}:{page - 1}"))
    if page + 1 < pages:
        nav.append(btn("➡️", f"mon:list:{period}:{page + 1}"))
    return screen("🤖 Монетизация / Мои боты", *lines), ikb(*buttons, nav, [btn("⬅️ К отчёту", f"mon:home:{period}")])


def _bot_view(ctx: Ctx, b: m.OwnedBot, uid: int, period: str, *, terms: bool):
    configured = _configured(ctx)
    statuses = (("tgrass", "TGrass", b.tgrass), ("piarflow", "PiarFlow", b.piarflow))
    if terms:
        users, _ = m.read_child_activity(ctx.sup.bot_dir(b.id) / "bot.db", period, microtasks=b.template == "microtasks")
        users_label = "нет данных" if users is None else str(users)
        lines = [f"{b.label} · ID {b.id}", f"Пользователей в базе: {users_label}"]
        details = []
        for key, name, status in statuses:
            rate, need = ctx.price(f"{key.upper()}_REWARD"), ctx.price(f"{key.upper()}_MIN_USERS")
            accept = allowed(ctx.db, key, b.template)
            hint = m.admission_hint(status, configured[key], accept, users, need)
            lines.append(f"<b>{name}</b> · {m.recorded_status(status)}\n"
                         f"{rub(rate)} за зачтённое задание · минимум {need}\n{hint}")
        broadcast_hint = ("регистрация записана" if b.broadcasts else
                          m.admission_hint(None, configured["mgram"], allowed(ctx.db, "mgram", b.template), users, minimum(ctx)))
        lines.append(f"<b>Рассылки</b> · минимум {minimum(ctx)}\n{broadcast_hint}")
        details.append("Условия отражают текущую конфигурацию. Реальная выдача заданий и доход не гарантированы.")
        network = []
        if b.template in ("clicker", "starbot", "refbot", "microtasks"):
            lines.append("Сеть Креатора · владельцу 20% за задания и 80% за платные ОП. ОП включаются отдельно.")
            network = [btn("🌐 Сеть и ОП", f"net:site:{b.id}")]
        kb = ikb(network, [btn("TGrass", f"b:{b.id}:tgr"), btn("PiarFlow", f"b:{b.id}:pf")],
                 [btn("📢 Рассылки", f"b:{b.id}:mgram")],
                 [btn("⬅️ К заработку", f"mon:bot:{b.id}:{period}")])
        return screen("🎚 Условия подключения", *lines, details_lines=details, expandable=True), kb

    report, center = income_center.snapshot(ctx.db, uid, period, b.id)
    details = m.hold_lines(report.holds) + [f"{name}: {m.recorded_status(status)}; "
                                         f"{'настроена' if configured[key] else 'не настроена'} в креаторе."
                                         for key, name, status in statuses]
    details += [f"Рассылки: {'регистрация записана' if b.broadcasts else 'нет записи о регистрации'}. "
                "Сумма дохода неизвестна.", FIN_NOTE, "В отчёт входят только ваши начисления, не доход предыдущего владельца."]
    text = screen(f"💰 Заработок · {m.PERIODS[period]}", f"{b.label} · ID {b.id}", *m.report_lines(report),
                  *income_center.lines(center),
                  details_lines=details, expandable=True)
    rows = [_period_row(f"mon:bot:{b.id}", period), [btn("🎚 Условия подключения", f"mon:terms:{b.id}:{period}", "primary")],
            [btn("📢 Заработок на рассылках", f"b:{b.id}:mgram")]]
    if b.template in ("clicker","refbot","starbot","microtasks"):
        rows.append([btn("🌐 Сеть Креатора",f"net:site:{b.id}")])
    if ctx.extra_earn or b.tgrass is not None or b.piarflow is not None:
        rows.append([btn("💸 Доп заработок", f"b:{b.id}:tg")])
    extras = []
    if b.template == "starbot":
        extras.append(btn("⚡ Автовыплаты", f"c29:{b.id}:home"))
    if b.template in {"clicker", "refbot", "microtasks", "gram"}:
        extras.append(btn("💳 LavePay выплаты", f"olp:{b.id}"))
    elif b.template == "digishop":
        extras.append(btn("💳 LavePay оплата", f"olp:{b.id}"))
    if ctx.unsub and (b.tgrass is not None or b.piarflow is not None):
        extras.append(btn("🔗 Вебхуки", f"b:{b.id}:wh"))
    rows.extend((extras, [btn("📈 Все мои боты", f"mon:home:{period}"), btn("⬅️ К карточке", f"b:{b.id}:open")]))
    return text, ikb(*rows)


async def _edit(cb: CallbackQuery, text: str, kb) -> bool:
    # Never fall back to another message on a failed private financial view.
    try:
        await cb.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
        return True
    except TelegramBadRequest as exc:
        if "message is not modified" in exc.message.lower():
            return True
    except TelegramAPIError:
        pass
    return False


@router.callback_query(F.data.startswith("mon:"))
@router.callback_query(F.data.regexp(r"^b:[^:]+:g:earn$"))
async def open_center(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    if not own_private_chat(cb):
        await cb.answer(DENIED, show_alert=True)
        return
    snapshot = await state.get_state(), await state.get_data()
    if snapshot[0] is not None:
        await cb.answer(ACTIVE, show_alert=True)
        return
    uid = cb.from_user.id
    data = cb.data or ""
    bot_id = None
    try:
        if match := HOME.fullmatch(data):
            text, kb = await asyncio.to_thread(_home_view, ctx, uid, match[1])
        elif match := LIST.fullmatch(data):
            text, kb = await asyncio.to_thread(_list_view, ctx, uid, match[1], int(match[2]))
        elif match := BOT.fullmatch(data):
            bot_id = int(match[1] or match[3])
            b = m.owned_bot(ctx.db, uid, bot_id)
            if b is None:
                raise LookupError
            text, kb = await asyncio.to_thread(_bot_view, ctx, b, uid, match[4] or "30", terms=match[2] == "terms")
        else:
            raise LookupError
    except (ValueError, LookupError):
        await cb.answer(DENIED, show_alert=True)
        return
    except (sqlite3.Error, OSError, TypeError, ArithmeticError):
        await cb.answer(m.UNAVAILABLE, show_alert=True)
        return
    if ((await state.get_state(), await state.get_data()) != snapshot
            or (bot_id is not None and m.owned_bot(ctx.db, uid, bot_id) is None)):
        await cb.answer(DENIED, show_alert=True)
        return
    if not await _edit(cb, text, kb):
        await cb.answer(m.UNAVAILABLE, show_alert=True)
        return
    if ((await state.get_state(), await state.get_data()) != snapshot
            or (bot_id is not None and m.owned_bot(ctx.db, uid, bot_id) is None)):
        await _edit(cb, DENIED, None)
        await cb.answer(DENIED, show_alert=True)
        return
    await cb.answer()


@router.callback_query(F.data == "a:mon:terms")
async def admin_terms(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    if not private_admin(cb, ctx):
        await cb.answer("Нет доступа", show_alert=True)
        return
    if await state.get_state() is not None:
        await cb.answer(ACTIVE, show_alert=True)
        return
    try:
        configured = _configured(ctx)
        lines = []
        for key, name, _ in m.NETWORKS:
            if key not in ("tgrass", "piarflow"):
                continue
            lines.append(f"{name}: {rub(ctx.price(key.upper() + '_REWARD'))} · от {ctx.price(key.upper() + '_MIN_USERS')} чел.\n"
                         f"{'настроена' if configured[key] else 'не настроена'}; "
                         f"новые заявки {'разрешены глобально' if allowed(ctx.db, key) else 'приостановлены глобально'}")
        lines.append(f"MGRAM / рассылки: от {minimum(ctx)} чел.; "
                     f"{'Partner API настроен' if configured['mgram'] else 'Partner API не настроен'}; "
                     f"новые подключения {'разрешены глобально' if allowed(ctx.db, 'mgram') else 'приостановлены глобально'}")
        lines.append("Сеть · задания 75% исполнителю, 20% площадке, 5% Креатору. ОП · 80% площадке, 20% Креатору.")
        text = screen("🎚 Монетизация / Условия сетей", *lines,
                      details_lines=["Ставки владельцам, а не цена рекламодателя или маржа креатора. "
                                     "Допуск также зависит от шаблона и аудитории; состояние API не проверено."], expandable=True)
    except (sqlite3.Error, OSError, TypeError, ValueError, ArithmeticError):
        await cb.answer(m.UNAVAILABLE, show_alert=True)
        return
    if not private_admin(cb, ctx):
        await cb.answer("Нет доступа", show_alert=True)
        return
    kb = ikb([btn("Биржа", "ad:settings"), btn("Сеть и ОП", "net:admin")],
             [btn("💰 Ставки и тарифы", "a:prices"), btn("🎚 Допуск заявок", "cf:scope:all")],
             [btn("🔑 Ключи", "ik:home"), btn("🩺 Состояние API", "a:diag:providers")],
             [btn("⬅️ Монетизация", "a:g:integ"), btn("🏠 Админ-панель", "a:main")])
    if await _edit(cb, text, kb):
        await cb.answer()
    else:
        await cb.answer(m.UNAVAILABLE, show_alert=True)


@router.callback_query(F.data.regexp(r"^b:[0-9]+:bl(?:apply)?$"))
async def retired_network(cb: CallbackQuery) -> None:
    await cb.answer("Эта сеть отключена. Откройте раздел монетизации.", show_alert=True)
