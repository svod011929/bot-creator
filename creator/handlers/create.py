"""🔨 Создать бота: шаблон → токен → оплата → запуск."""
from __future__ import annotations

import re
import sqlite3

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from child import templates
from creator.db import InsufficientFunds
from creator.handlers.access import own_private_chat
from creator.keyboards import BTN_CREATE, btn, cancel_kb, ikb
from creator.money import rub
from creator.services import Ctx
from creator.states import CreateBot
from creator.template_selection import CONDITIONS_UNAVAILABLE, comparison_text, detail_kb, detail_text
from creator.workspace import PUBLIC_WELCOME, checkout_text

router = Router(name="create")

TOKEN_RE = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{30,50}$")

RENDER_ERRORS = (KeyError, ValueError, TypeError, OverflowError, sqlite3.Error)
STALE_SELECTION = "Действие устарело. Завершите текущую настройку или нажмите /cancel."
EDIT_UNAVAILABLE = "Не удалось обновить экран. Откройте «Создать бота» заново."


async def _selection_snapshot(cb: CallbackQuery, state: FSMContext) -> tuple[str | None, dict] | None:
    if isinstance(cb.message, Message) and not own_private_chat(cb):
        await cb.answer("Откройте личный чат с ботом.", show_alert=True)
        return None
    current = await state.get_state()
    if current not in (None, CreateBot.token.state):
        await cb.answer(STALE_SELECTION, show_alert=True)
        return None
    return current, await state.get_data()


async def _selection_unchanged(cb: CallbackQuery, state: FSMContext, snapshot: tuple[str | None, dict]) -> bool:
    # An edit is a network await: never overwrite a wizard opened while it was pending.
    if (await state.get_state(), await state.get_data()) != snapshot:
        await cb.answer(STALE_SELECTION, show_alert=True)
        return False
    return True


async def _edit_screen(cb: CallbackQuery, text: str, reply_markup: InlineKeyboardMarkup) -> bool:
    if isinstance(cb.message, Message):
        try:
            await cb.message.edit_text(text, reply_markup=reply_markup)
            return True
        except TelegramBadRequest as exc:
            if "message is not modified" in exc.message.lower():
                return True
        except TelegramAPIError:
            pass
    await cb.answer(EDIT_UNAVAILABLE, show_alert=True)
    return False


def templates_kb(ctx: Ctx | None = None, uid: int | None = None):
    """Template buttons. With ctx, templates without a price set by the owner are hidden (not on sale)."""
    infos = [t for t in templates.all_infos() if ctx is None or ctx.template_on_sale(t.key, uid)]
    rows = [[btn(t.button, f"tpl:{t.key}", ButtonStyle.PRIMARY)] for t in infos]
    if not rows:
        rows.append([btn("🔄 Обновить", "create")])
    return ikb(*rows, [btn("🏠 Главная", "home:main")])


@router.message(F.text == BTN_CREATE)
async def choose(message: Message, ctx: Ctx) -> None:
    if not own_private_chat(message):
        await message.answer(PUBLIC_WELCOME)
        return
    try:
        text = comparison_text(ctx, message.from_user.id)
    except RENDER_ERRORS:
        await message.answer(CONDITIONS_UNAVAILABLE)
        return
    await message.answer(text, reply_markup=templates_kb(ctx, message.from_user.id))


@router.callback_query(F.data == "create")
async def choose_cb(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    snapshot = await _selection_snapshot(cb, state)
    if snapshot is None:
        return
    try:
        text = comparison_text(ctx, cb.from_user.id)
    except RENDER_ERRORS:
        await cb.answer(CONDITIONS_UNAVAILABLE, show_alert=True)
        return
    if not await _edit_screen(cb, text, templates_kb(ctx, cb.from_user.id)):
        return
    if not await _selection_unchanged(cb, state, snapshot):
        return
    await state.clear()
    await cb.answer()


@router.callback_query(F.data.startswith("tpl:"))
async def template_selected(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    snapshot = await _selection_snapshot(cb, state)
    if snapshot is None:
        return
    key = cb.data.split(":", 1)[1]
    if key not in templates.TEMPLATE_MODULES:
        await cb.answer("Шаблон не найден. Откройте «Создать бота» заново.", show_alert=True)
        return
    try:
        on_sale = ctx.template_on_sale(key, cb.from_user.id)
    except RENDER_ERRORS:
        await cb.answer(CONDITIONS_UNAVAILABLE, show_alert=True)
        return
    if not on_sale:
        await cb.answer("Этот шаблон пока недоступен для заказа.", show_alert=True)
        return
    try:
        text = detail_text(ctx, key)
    except RENDER_ERRORS:
        await cb.answer(CONDITIONS_UNAVAILABLE, show_alert=True)
        return
    if not await _edit_screen(cb, text, detail_kb(key)):
        return
    if not await _selection_unchanged(cb, state, snapshot):
        return
    await state.set_state(CreateBot.token)
    await state.update_data(template=key)
    await cb.answer()


@router.message(CreateBot.token, F.text)
async def token_received(message: Message, state: FSMContext, ctx: Ctx) -> None:
    if not own_private_chat(message):
        await message.answer("Отправляйте токен только в личный чат. Если он был опубликован, перевыпустите его в @BotFather.")
        return
    snapshot = await state.get_state(), await state.get_data()
    if snapshot[0] != CreateBot.token.state:
        return
    token = message.text.strip()
    # Токен — секрет: удаляем сообщение из чата
    try:
        await message.delete()
    except Exception:  # noqa: BLE001
        pass
    if (await state.get_state(), await state.get_data()) != snapshot:
        return
    if not TOKEN_RE.fullmatch(token):
        await message.answer(
            "❌ Это не похоже на токен. Скопируйте его целиком из @BotFather "
            "(обычно начинается с цифр и двоеточия).",
            reply_markup=cancel_kb(),
        )
        return
    if ctx.db.token_in_use(token):
        await message.answer("❌ Этот бот уже подключён к конструктору.", reply_markup=cancel_kb())
        return
    checking = await message.answer("⏳ Шаг 2/3 · Проверяю токен…")
    me = await ctx.validate_token(token)
    if (await state.get_state(), await state.get_data()) != snapshot:
        await checking.edit_text("Настройка изменилась. Откройте «Создать бота» заново.")
        return
    if me is None:
        await checking.edit_text(
            "❌ Токен недействителен. Проверьте в @BotFather, что бот активен, и пришлите токен ещё раз.",
            reply_markup=cancel_kb(),
        )
        return
    username, title = me
    await state.clear()
    key = snapshot[1].get("template")
    try:
        # Admit a new draft and read its displayed price in the same transaction.
        with ctx.db.tx():
            if key in templates.TEMPLATE_MODULES and ctx.template_on_sale(key, message.from_user.id):
                t = templates.info(key)
                price = ctx.template_price(key)
                draft_id = ctx.db.create_draft(message.from_user.id, key, token, username, title)
            else:
                draft_id = None
    except RENDER_ERRORS:
        draft_id = None
    if draft_id is None:
        await checking.edit_text("Этот шаблон пока недоступен для заказа. Откройте «Создать бота» заново.")
        return
    balance = ctx.db.user(message.from_user.id)["balance"]
    rows = []
    if ctx.lave is not None and ctx.lave.enabled and price > 0:
        rows.append([btn(f"💳 Оплатить {rub(price)} (LavePay)", f"lp:c:{draft_id}", ButtonStyle.PRIMARY)])
    if balance >= price:
        label = "✅ Создать бесплатно" if price == 0 else f"💼 Оплатить с баланса ({rub(balance)})"
        rows.append([btn(label, f"bal:create:{draft_id}", ButtonStyle.SUCCESS)])
    else:
        rows.append([btn("➕ Пополнить баланс", "cab:topup", ButtonStyle.PRIMARY)])
    rows.append([btn("❌ Отмена", "cancel")])
    await checking.edit_text(
        checkout_text(username, title, t.button, price, balance, token=token),
        reply_markup=ikb(*rows),
    )


@router.callback_query(F.data.startswith("bal:create:"))
async def balance_create(cb: CallbackQuery, ctx: Ctx) -> None:
    if not own_private_chat(cb):
        await cb.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    raw = (cb.data or "").rsplit(":", 1)[-1]
    if not raw.isascii() or not raw.isdigit() or len(raw) > 19 or not 0 < int(raw) <= 2 ** 63 - 1:
        await cb.answer("Заказ недоступен. Откройте «Создать бота» заново.", show_alert=True)
        return
    draft_id = int(raw)
    try:
        bot_id = await ctx.create_bot_from_balance(cb.from_user.id, draft_id)
    except InsufficientFunds:
        await cb.answer("Недостаточно средств на балансе", show_alert=True)
        return
    if bot_id is None:
        await cb.answer("Этот заказ уже использован или устарел. Списание не выполнено. Создайте бота заново.", show_alert=True)
        return
    b = ctx.db.bot(bot_id)
    template = b["template"] if b else "clicker"
    text = (
        f"✅ <b>Бот ID {bot_id} создан и запускается!</b>\n\n"
        "Что дальше:\n"
        "1. Откройте карточку бота\n"
        "2. Нажмите «📋 Первый запуск» — там короткая инструкция\n"
        "3. Настройте оформление и контент по желанию\n"
        "4. Запустите, если ещё не запущен\n\n"
        "Управление — в «🤖 Мои боты»."
    )
    kb = ikb(
        [btn("📋 Открыть карточку", f"b:{bot_id}:open")],
        [btn("🚀 Первый запуск", f"setup:{bot_id}:{template}:ready")],
        [btn("⬅️ К списку ботов", "mybots")],
    )
    await cb.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    await cb.answer()
