"""💼 Мой кабинет и 👥 Партнёры."""
from __future__ import annotations

import html
import sqlite3
import time

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from creator import ops_history, showcase, withdrawals
from creator.handlers.access import own_private_chat
from creator.keyboards import BTN_CABINET, BTN_PARTNERS
from creator.money import rub
from creator.services import Ctx
from creator.ui import btn, copy_btn, grid, ikb, screen, show
from creator.workspace import CABINET_UNAVAILABLE, PUBLIC_WELCOME, cabinet_funds, owner_summary, status_line

router = Router(name="cabinet")

KIND_TEXT = {
    "topup": "Пополнение", "create": "Создание бота", "hosting": "Хостинг", "vip": "VIP", "ref": "Партнёрские",
    "resale_buy": "Покупка бота", "resale_sell": "Продажа бота", "refund": "Возврат", "admin": "Корректировка",
    "tgrass": "TGrass ОП", "piarflow": "PiarFlow задания", "boostly": "Boostly ОП",
    "tgrass_penalty": "Штраф TGrass за отписку", "piarflow_penalty": "Штраф PiarFlow за отписку",
    "withdraw": "Вывод заработанного", "withdraw_refund": "Возврат по заявке на вывод",
}


def cabinet_text(ctx: Ctx, uid: int) -> str:
    summary = owner_summary(ctx.db, uid)
    if summary is None:
        return CABINET_UNAVAILABLE
    try:
        a = withdrawals.available(ctx.db, uid)
        referrals = ctx.db.referrals_count(uid)
    except sqlite3.Error:
        return CABINET_UNAVAILABLE
    return screen(
        "💼 Мой кабинет",
        *cabinet_funds(a),
        f"🤖 Ботов: {summary.total} · {status_line(summary)}",
        details_lines=[
            f"🆔 ID: <code>{uid}</code>",
            f"📅 С нами с: {time.strftime('%d.%m.%Y', time.localtime(summary.created_at))}",
            f"👥 Рефералов: {referrals}, заработано {rub(summary.ref_earned)}",
            "Доступность заявки зависит от минимума вывода и уже открытых заявок.",
        ],
        expandable=True,
    )


def cabinet_kb(uid: int | None = None):
    rows = [
        [btn("➕ Пополнить баланс", "cab:topup", style="primary")],
        [btn("💸 Вывести заработанное", "cab:wd")],
        [btn("📜 История операций", "cab:history"), btn("📄 Мои заявки на вывод", "cab:wdl:0")],
        [btn("📈 Монетизация", "mon:home:30", style="primary")],
        [btn("🚀 Продвижение", "cab:promo"), btn("👥 Партнёры", "home:partners")],
    ]
    if uid is not None:
        rows.append([copy_btn("📋 Скопировать ID", str(uid))])
    rows.append([btn("🏠 Главная", "home:main")])
    return ikb(*rows)


def cabinet_view(ctx: Ctx, uid: int):
    text = cabinet_text(ctx, uid)
    if text == CABINET_UNAVAILABLE:
        return text, ikb([btn("🔄 Обновить", "cab:main")], [btn("🏠 Главная", "home:main")])
    return text, cabinet_kb(uid)


@router.message(F.text == BTN_CABINET)
async def cabinet(message: Message, ctx: Ctx) -> None:
    if not own_private_chat(message):
        await message.answer(PUBLIC_WELCOME)
        return
    await show(message, *cabinet_view(ctx, message.from_user.id))


@router.callback_query(F.data == "cab:main")
async def cabinet_cb(cb: CallbackQuery, ctx: Ctx, state: FSMContext) -> None:
    if not own_private_chat(cb):
        await cb.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    await state.clear()
    ctx.discard_pending_secrets(cb.from_user.id)
    await show(cb, *cabinet_view(ctx, cb.from_user.id))
    await cb.answer()


def _private(cb: CallbackQuery) -> bool:
    return isinstance(cb.message, Message) and cb.message.chat.type == "private" and cb.message.chat.id == cb.from_user.id


def kind_text(kind: str) -> str:
    return html.escape(KIND_TEXT.get(kind, kind))


def signed(amount: int) -> str:
    return ("+" if amount > 0 else "") + rub(amount)


async def show_history(cb: CallbackQuery, ctx: Ctx, flt: str, number: int) -> None:
    rows, total, number = ops_history.page(ctx.db, cb.from_user.id, flt, number)
    pages = max(1, -(-total // ops_history.PAGE))
    title = ops_history.FILTERS[flt][0]
    lines = [f"Стр. {number + 1}/{pages} · всего {total}"]
    for r in rows:
        lines.append(f"№{r['id']} · {ops_history.when(r['created_at'])[:10]} | {signed(r['amount'])} | {kind_text(r['kind'])}")
    if not rows:
        lines.append("Операций пока нет." if flt == "all" else "В этом разделе операций нет.")
    hint = "Нажмите номер, чтобы открыть операцию. Суммы — в рублях баланса конструктора."
    text = screen(f"История операций · {title}", *lines[:6],
                  details_lines=(lines[6:] + [hint]) if len(lines) > 6 else [hint])
    filters = [btn(("• " if key == flt else "") + name, f"cab:h:{key}:0") for key, (name, _) in ops_history.FILTERS.items()]
    numbers = [btn(f"№{r['id']}", f"cab:tx:{r['id']}:{flt}:{number}") for r in rows]
    nav = []
    if number > 0:
        nav.append(btn("⬅️", f"cab:h:{flt}:{number - 1}"))
    if number + 1 < pages:
        nav.append(btn("➡️", f"cab:h:{flt}:{number + 1}"))
    kb = ikb(*grid(filters, 3), *grid(numbers, 5), nav, [btn("⬅️ В кабинет", "cab:main")])
    await show(cb, text, kb)


@router.callback_query(F.data == "cab:history")
async def history(cb: CallbackQuery, ctx: Ctx) -> None:
    if not _private(cb):
        await cb.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    await cb.answer()
    await show_history(cb, ctx, "all", 0)


@router.callback_query(F.data.startswith("cab:h:") | F.data.startswith("cab:tx:"))
async def history_nav(cb: CallbackQuery, ctx: Ctx) -> None:
    parts = (cb.data or "").split(":")
    try:
        if parts[1] == "h" and len(parts) == 4:
            flt, number, tx_id = parts[2], int(parts[3]), None
        elif parts[1] == "tx" and len(parts) == 5:
            tx_id, flt, number = int(parts[2]), parts[3], int(parts[4])
        else:
            raise ValueError
        if flt not in ops_history.FILTERS or not 0 <= number < 10**6 or (tx_id is not None and tx_id <= 0):
            raise ValueError
    except (ValueError, IndexError):
        await cb.answer("Кнопка устарела — откройте историю заново.", show_alert=True)
        return
    if not _private(cb):
        await cb.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    if tx_id is None:
        await cb.answer()
        await show_history(cb, ctx, flt, number)
        return
    r = ops_history.operation(ctx.db, cb.from_user.id, tx_id)
    if r is None:
        await cb.answer("Операция недоступна.", show_alert=True)
        return
    await cb.answer()
    await cb.message.edit_text(
        f"🧾 <b>Операция №{r['id']}</b>\n\nДата: {ops_history.when(r['created_at'])}\n"
        f"Сумма: <b>{signed(r['amount'])}</b>\nТип: {kind_text(r['kind'])}\n"
        f"Описание: {ops_history.description(r['kind'], r['comment'])}\n\n"
        "Если с операцией что-то не так — сообщите через «⛔ Оповестить о проблеме», указав её номер.",
        reply_markup=ikb([btn("⛔ Оповестить о проблеме", "info:report")],
                         [btn("⬅️ К списку", f"cab:h:{flt}:{number}")], [btn("⬅️ В кабинет", "cab:main")]))


PROMO_STUB_LABELS = {"channel": "Канал", "chat": "Чат", "bot": "Бот", "orders": "Мои заказы"}


@router.callback_query(F.data == "cab:promo")
async def promo(cb: CallbackQuery) -> None:
    """Витрина продвижения в стиле конкурентов (Pulsar / трафик)."""
    text = (
        "🚀 <b>Продвижение</b>\n\n"
        "Цена: <b>0.01 USDT</b> за выполнение.\n"
        "Доступно: <b>0 USDT</b>\n\n"
        "Что продвигаем?"
    )
    kb = ikb(
        [btn("📢 Канал", "cab:promo:channel"), btn("💬 Чат", "cab:promo:chat"), btn("🤖 Бот", "cab:promo:bot")],
        [btn("📋 Мои заказы", "cab:promo:orders")],
        [btn("ℹ️ Как это работает", "cab:promo:how")],
        [btn("⬅️ В кабинет", "cab:main")],
    )
    await show(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data == "cab:promo:how")
async def promo_how(cb: CallbackQuery, ctx: Ctx) -> None:
    text = (
        "ℹ️ <b>Как это работает</b>\n\n"
        "1. Ты создаёшь бота и становишься его админом.\n"
        "2. Люди выполняют задания в твоём боте, доход считается по каждой выполненной задаче.\n"
        "3. Тебе начисляется <b>85%</b> дохода в USDT, остальное получает платформа.\n"
        "4. Начисления становятся доступными для вывода через <b>24 ч</b> "
        "(время на проверку). Если человек заблокирует бота в течение 7 дней, "
        "начисление за него списывается.\n"
        f"5. Вывод от <b>{rub(ctx.price('WITHDRAW_MIN'))}</b> на банковскую карту, через СБП или USDT TRC-20.\n\n"
        "⚠️ Накрутка, мультиаккаунты и нарушение правил сетей: блокировка бота без выплат."
    )
    await show(cb, text, ikb([btn("⬅️ Назад", "cab:promo")]))
    await cb.answer()


@router.callback_query(F.data.startswith("cab:promo:"))
async def promo_stub(cb: CallbackQuery) -> None:
    kind = (cb.data or "").split(":")[-1]
    label = PROMO_STUB_LABELS.get(kind)
    if label is None:
        await cb.answer()
        return
    text = (
        f"🚀 <b>{label}</b>\n\n"
        "Раздел в разработке. Скоро здесь можно будет создавать заказы на продвижение "
        "и видеть статистику через Pulsar Ads."
    )
    await show(cb, text, ikb([btn("⬅️ Назад", "cab:promo")]))
    await cb.answer()


def partner_view(ctx: Ctx, uid: int):
    u = ctx.db.user(uid)
    link = f"https://t.me/{ctx.bot_username}?start=ref{uid}"
    s = showcase.partner_summary(ctx.db, uid)
    if s["count"]:
        accruals = (f"🧾 Начислений: {s['count']} на {rub(s['total'])}, за 30 дней: {rub(s['last30'])}\n"
                    f"Последнее: {ops_history.when(s['last'])}\n")
    else:
        accruals = "🧾 Начислений пока нет.\n"
    text = (
        "👥 <b>Партнёрская программа</b>\n\n"
        f"Приглашайте пользователей и получайте <b>{ctx.price('REF_PERCENT')}%</b> с каждой их оплаты "
        "— навсегда. Начисления приходят на баланс, им можно оплачивать ботов, "
        "хостинг и VIP.\n<i>Процент — текущая настройка; уже начисленное не пересчитывается.</i>\n\n"
        "💡 Как это работает: отправьте ссылку другу. Когда он зарегистрируется и оплатит создание бота, "
        "хостинг или VIP — вы получите процент автоматически.\n\n"
        f"👤 Приглашено: {ctx.db.referrals_count(uid)}\n"
        f"💰 Заработано: {rub(u['ref_earned'])}\n{accruals}\n"
        f"🔗 Ваша ссылка:\n<code>{html.escape(link)}</code>"
    )
    return text, ikb([copy_btn("📋 Скопировать ссылку", link)],
                     [btn("📜 Партнёрские начисления", "cab:h:ref:0")],
                     [btn("🏠 Главная", "home:main")])


@router.message(F.text == BTN_PARTNERS)
async def partners(message: Message, ctx: Ctx) -> None:
    if not own_private_chat(message):
        await message.answer(PUBLIC_WELCOME)
        return
    await show(message, *partner_view(ctx, message.from_user.id))
