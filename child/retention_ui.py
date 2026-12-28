"""Private reminder controls before subscription gates and data-entry handlers."""
from __future__ import annotations

import asyncio
import sqlite3

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message

from child.retention import DAYS, RetentionError, read_segments
from child.ui import btn, ikb, screen, show
from child.workspace import private_chat

USER_OPEN = "ret:u:show"
USER_OFF = "ret:u:off"
OWNER_OPEN = "ret:a:show"
OWNER_SEGMENTS = "ret:a:segments"
REMINDER = (
    "👋 <b>Напоминание о возвращении</b>\n\n"
    "Вы включили напоминания в этом боте. Если захотите вернуться, откройте /menu.\n\n"
    "Можно отключить их здесь или командой /reminders off."
)
SAFE_ERRORS = (sqlite3.Error, OSError, ValueError, TypeError, OverflowError)


def command_action(text, username):
    parts = (text or "").split(maxsplit=1)
    if not parts:
        return None
    command, _, target = parts[0].partition("@")
    if command != "/reminders" or ("@" in parts[0] and (not target or target.casefold() != (username or "").casefold())):
        return None
    return USER_OFF if len(parts) == 2 and parts[1].strip().lower() == "off" else USER_OPEN


def user_view(app, uid):
    # Always provide an opt-out route, even if the config is temporarily unreadable.
    rows = [[btn("🔕 Отключить напоминания", USER_OFF)]]
    try:
        owner, p = app.retention.current()
        opted = app.retention.opted(uid, p.scope)
        status = "Включены лично вами" if opted else "Выключены"
        if not opted and uid != owner and app.db.one("SELECT 1 FROM users WHERE id=? AND banned=0 AND blocked=0", uid):
            rows.insert(0, [btn("🔔 Согласен получать напоминания", f"ret:u:on:{p.scope}")])
        availability = (f"Владелец включил интервал {p.days} дн." if p.enabled and not app.retention.paused
                        else "Автоматическая отправка сейчас приостановлена.")
    except SAFE_ERRORS:
        status = "Статус недоступен"
        availability = "Настройки временно недоступны; можно отозвать согласие."
    return screen(
        "🔔 Напоминания",
        f"Ваш выбор: <b>{status}</b>", availability,
        "Только обычное напоминание о возвращении, без рекламы, ссылок и наград.",
        details_lines=["Не раньше 7, 14 или 30 суток без личного взаимодействия (интервал выбирает владелец).",
                       "Не более одной попытки до нового визита. Отправка с 10:00 до 20:00 МСК.",
                       "Добровольно. Отказ не влияет на доступ, баланс и выплаты. При смене владельца нужно новое согласие.",
                       "Для отзыва: /reminders off. Это не настройка существующих ручных рассылок."],
        expandable=True,
    ), ikb(*rows)


async def owner_view(app, uid, section):
    owner, p = app.retention.current()
    if owner != uid:
        raise RetentionError("Owner required")
    if section == OWNER_SEGMENTS:
        d = await asyncio.to_thread(read_segments, app.dir / "bot.db", owner, app.retention.now())
        live_owner, live_policy = app.retention.current()
        if (live_owner, live_policy.scope) != (owner, p.scope):
            raise RetentionError("Owner changed")
        return screen(
            "📊 Сегменты аудитории · 5B",
            f"Участников (без владельца, банов и недоступных): <b>{d['total']}</b>",
            f"Сегодня: {d['today']} · 1–6 дней: {d['recent']}",
            f"7–13 дней: {d['week']} · 14–29: {d['fortnight']}",
            f"30+ дней: {d['older']} · нет наблюдений: {d['unknown']}",
            details_lines=["Последнее локально наблюдавшееся действие, календарные дни МСК. "
                           "Старые пользователи без наблюдений не считаются неактивными.",
                           "Сегменты аналитические, они не дают права на автоматическую рассылку. "
                           "Отправка требует отдельного личного согласия."], expandable=True,
        ), ikb([btn("🔄 Обновить", OWNER_SEGMENTS)], [btn("🔔 Напоминания", OWNER_OPEN)],
               [btn("⬅️ Люди", "adm:g:people")])
    p, d, due = app.retention.summary(uid)
    status = "Приостановлено из-за сбоя наблюдений" if app.retention.paused else "Включено" if p.enabled else "Выключено"
    rows = [
        [btn("⏸ Приостановить" if p.enabled else "▶️ Включить", f"ret:a:set:{p.revision}:{int(not p.enabled)}:{p.days}")],
        [btn(("• " if p.days == days else "") + f"{days} дн.", f"ret:a:set:{p.revision}:{int(p.enabled)}:{days}")
         for days in DAYS],
        [btn("📊 Сегменты аудитории", OWNER_SEGMENTS)],
        [btn("🔄 Обновить", OWNER_OPEN), btn("⬅️ Люди", "adm:g:people")],
    ]
    return screen(
        "🔔 Возвращение аудитории · 5B", f"Режим: <b>{status}</b> · {p.days} дн.",
        f"Согласились: {d['opted']} · без банов и блокировок: {d['reachable']}",
        f"Подходят по сроку и согласию: {due}",
        f"Попыток в текущем периоде без визита: {d['attempted']} · подтверждено Telegram: {d['sent']}",
        f"Есть визит после последнего подтверждённого напоминания: {d['returned']}",
        details_lines=["Включение и изменение интервала начинают новый период ожидания. "
                       "Сами пользователи включают напоминания в профиле или через /reminders.",
                       "По одному сообщению до нового личного визита. До пяти попыток за цикл (5 минут), 10–20 МСК. "
                       "Без рекламного текста, повторов при ошибке доставки и начислений.",
                       "Подтверждение Telegram не означает прочтение. Последующий визит не доказывает эффект сообщения."],
        expandable=True,
    ), ikb(*rows)


class ReminderMiddleware(BaseMiddleware):
    """Consume only reserved actions; privacy controls never become payment/proof input."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, handler, event, data):
        app = self.app
        actor = data.get("event_from_user")
        action = None
        if isinstance(event, Message):
            action = command_action(event.text, app.username)
        elif isinstance(event, CallbackQuery) and (event.data or "").startswith("ret:"):
            action = event.data
        message = event.message if isinstance(event, CallbackQuery) else event
        private = (actor is not None and not actor.is_bot and isinstance(message, Message)
                   and private_chat(message.chat.type, message.chat.id, actor.id))
        if not private:
            if action is None:
                return await handler(event, data)
            if isinstance(event, CallbackQuery):
                await event.answer("Откройте личный чат с ботом.", show_alert=True)
            elif isinstance(event, Message):
                await event.answer("Откройте личный чат с ботом.")
            return None
        uid = actor.id
        app.retention.visit(uid)
        if action is None:
            return await handler(event, data)
        try:
            if action.startswith("ret:u:"):
                if action == USER_OFF:
                    app.retention.opt_out(uid)
                    text, keyboard = "🔕 Согласие на автоматические напоминания отозвано. /reminders — настройки.", None
                else:
                    if action.startswith("ret:u:on:"):
                        app.retention.opt_in(uid, action.split(":", 3)[3])
                    elif action != USER_OPEN:
                        raise RetentionError("Unknown action")
                    text, keyboard = user_view(app, uid)
            elif action.startswith("ret:a:") and isinstance(event, CallbackQuery):
                owner, _ = app.retention.current()
                if owner != uid:
                    raise RetentionError("Owner required")
                state = data.get("state")
                if state is not None and await state.get_state() is not None:
                    await event.answer("Завершите текущую форму или нажмите /cancel.", show_alert=True)
                    return None
                if action.startswith("ret:a:set:"):
                    parts = action.split(":")
                    if len(parts) != 6 or parts[4] not in {"0", "1"} or parts[5] not in {str(n) for n in DAYS}:
                        raise RetentionError("Invalid action")
                    app.retention.set_policy(uid, parts[3], enabled=parts[4] == "1", days=int(parts[5]))
                    action = OWNER_OPEN
                if action not in {OWNER_OPEN, OWNER_SEGMENTS}:
                    raise RetentionError("Unknown action")
                text, keyboard = await owner_view(app, uid, action)
            else:
                raise RetentionError("Unknown action")
        except SAFE_ERRORS:
            text = "Действие недоступно или устарело. Откройте настройки заново."
            if isinstance(event, CallbackQuery):
                await event.answer(text, show_alert=True)
            else:
                await event.answer(text)
            return None
        await show(event, text, keyboard)
        if isinstance(event, CallbackQuery):
            await event.answer()
        return None


async def send_reminder(bot, uid):
    await bot.send_message(uid, REMINDER, reply_markup=ikb([btn("🔕 Отключить напоминания", USER_OFF)]),
                           disable_notification=True)
