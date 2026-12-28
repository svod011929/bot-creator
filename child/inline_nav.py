"""Inline menu entry points; legacy text shortcuts still work during migration."""

from __future__ import annotations

from collections import OrderedDict
from hashlib import sha256
from inspect import signature

from aiogram import F
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, ReplyKeyboardRemove


def menu_callback(label: str) -> str:
    # Stable across restarts and custom menu ordering; always below 64 bytes.
    return "nav:" + sha256(label.encode("utf-8")).hexdigest()[:24]


def entry(router, label: str, *, allow_active: bool = False):
    """Register a private callback for an existing, explicitly whitelisted menu handler.

    This is not a synthetic update: callback filters and middleware run normally.
    The adapter supplies the verified clicking user to the existing screen function.
    """

    def decorate(handler):
        needs_state = "state" in signature(handler).parameters

        async def open_entry(cb: CallbackQuery, state: FSMContext):
            message = cb.message
            if (
                not isinstance(message, Message)
                or message.chat.type != "private"
                or message.chat.id != cb.from_user.id
                or cb.from_user.is_bot
            ):
                await cb.answer("Откройте личный чат с ботом.", show_alert=True)
                return
            if not allow_active and await state.get_state() is not None:
                await cb.answer("Завершите форму или откройте /menu.", show_alert=True)
                return
            await cb.answer()
            view = message.model_copy(update={"from_user": cb.from_user, "text": label}).as_(cb.bot)
            if needs_state:
                await handler(view, state=state)
            else:
                await handler(view)

        router.callback_query.register(open_entry, F.data == menu_callback(label))
        return handler

    return decorate


async def clear_legacy_keyboard(message: Message, uid: int, db=None) -> None:
    """One migration notice per private chat per process; never show a reply keyboard."""
    if message.chat.type != "private" or message.chat.id != uid:
        return
    bot = message.bot
    cache = getattr(bot, "_inline_menu_migrated", None)
    if cache is None:
        cache = OrderedDict()
        bot._inline_menu_migrated = cache
    if uid in cache:
        cache.move_to_end(uid)
        return
    marker = f"inline:seen:{uid}"
    if db is not None and db._meta(marker):
        return
    try:
        await message.answer("Меню обновлено. Используйте кнопки под сообщениями.", reply_markup=ReplyKeyboardRemove())
    except TelegramAPIError:
        return  # Do not prevent opening the menu if the migration notice failed.
    if db is not None:
        db._set_meta(marker, "1")
    cache[uid] = True
    if len(cache) > 8192:
        cache.popitem(last=False)
