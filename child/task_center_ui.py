"""Private voluntary task screens. Normal sponsor/subscription middleware still applies."""

from __future__ import annotations

import asyncio
import html
import sqlite3

from aiogram import F, Router
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from child.money import fmt
from child.task_center import HISTORY, OPEN
from child.tgrass_contract import offer_id
from child.ui import btn, ikb, screen, show, url_btn
from child.workspace import private_chat

BUTTON = "💎 Центр заданий"
STATUS = {
    "paid": "✅ Начислено",
    "pending": "⏳ Ожидает проверки",
    "rejected": "❌ Не засчитано",
    "expired": "⌛ Истекло",
}
MESSAGES = {
    "auth": "TGrass не подтвердил доступ. Владельцу нужно проверить подключение в Creator.",
    "gate": "Сначала завершите обязательную проверку подписок.",
    "disabled": "Владелец пока не включил награды за задания.",
    "budget": "Лимит наград исчерпан. Новые задания пока недоступны.",
    "empty": "Новых доступных заданий сейчас нет.",
    "cooldown": "Запрос уже выполнен недавно. Попробуйте через минуту.",
    "error": "Сервис временно недоступен. Попробуйте позже.",
}


def available(app) -> bool:
    return getattr(app, "task_center", None) is not None


def _money(amount: int, app) -> str:
    return f"{fmt(amount)} {html.escape(unit(app))}".strip()


def unit(app):
    return "очк." if app.info.key == "gram" else str(app.currency)[:40]


async def combined(app, target, uid, page=0, notice="", refresh=True):
    from child.inline_nav import menu_callback

    owner = app.is_owner(uid)

    def refresh_link():
        return f"tc:page:{page}" if page else OPEN

    lines, buttons = [], []
    if notice:
        lines.append(notice)
    if app.info.key == "gram":
        lines.append("Задания дают тренировочные очки без вывода.")
    if app.info.key == "microtasks":
        manual, keys = app.manual_catalog(uid, page)
        lines.extend(manual)
        buttons.extend(keys[:-2])
        tail = [[btn("🔄 Обновить", refresh_link()), keys[-2][-1]], keys[-1]]
    else:
        if page:
            count = app.db.scalar(
                "SELECT COUNT(*) FROM tasks WHERE active=1 AND id NOT IN (SELECT task_id FROM task_done WHERE user_id=?)", uid
            )
            page = min(page, max(0, (count - 1) // 5))
        items = app.db.all(
            "SELECT * FROM tasks WHERE active=1 AND id NOT IN "
            "(SELECT task_id FROM task_done WHERE user_id=?) ORDER BY id DESC LIMIT 6 OFFSET ?",
            uid,
            page * 5,
        )
        if not items:
            lines.append("Заданий владельца пока нет.")
        elif page or len(items) > 5:
            lines.append(f"Задания владельца · страница {page + 1}")
        for n, t in enumerate(items[:5], 1):
            lines.append(f"{n}. {html.escape(t['title'][:45])} · +{_money(t['reward'], app)}")
            buttons.append(
                [url_btn(f"{n}. Выполнить", t["url"]), btn("✅ Проверить", f"task:{t['id']}" + (f":{page}" if page else ""))]
            )
        pages = []
        if page:
            pages.append(btn("← Назад", f"tc:page:{page - 1}"))
        if len(items) > 5:
            pages.append(btn("Далее →", f"tc:page:{page + 1}"))
        if pages:
            buttons.append(pages)
        tail = [[btn("🔄 Обновить", refresh_link()), btn("🏠 Главная", menu_callback("🏠 Главная"))]]
    if not owner and not page and app.info.key in ("clicker", "starbot", "refbot", "microtasks"):
        from child.network_feed import offers

        network = await offers(app, uid)
        if network:
            lines.append("🌐 Сеть · награды в ₽ на балансе Креатора. Персональные ссылки действуют до 30 минут.")
            buttons.extend(network)
    center = app.task_center
    if center:
        try:
            if refresh:
                status, offers = await asyncio.wait_for(center.fetch(target.from_user, preview=owner), 4)
            else:
                status, offers = "empty", center.pending(uid)
        except (sqlite3.Error, ValueError, OSError, asyncio.TimeoutError):
            status, offers = "error", []
        lines.append("\n💎 <b>TGrass</b>")
        if owner:
            p = center.current_policy()
            lines.append(
                f"Предпросмотр без начислений · {_money(p.reward, app)} за задание. "
                f"В резерве и начислено {_money(center.spent(), app)} из {_money(p.budget, app)}."
            )
        if not offers:
            if owner or status not in {"disabled", "budget", "auth"}:
                lines.append(MESSAGES.get(status, MESSAGES["empty"]))
            else:
                lines.pop()
        for n, row in enumerate(offers, 1):
            lines.append(f"💎 {n}. {html.escape(row['title'][:42])} · +{_money(row['reward'], app)}")
            pair = [url_btn(f"💎 {n}. Выполнить", row["link"])]
            if not owner:
                pair.append(btn("✅ Проверить", f"tc:check:{row['offer_id']}" + (f":{page}" if page else "")))
            buttons.append(pair)
        if not owner:
            if offers:
                lines.append("Проверка TGrass доступна 30 минут с момента выдачи.")
            if offers or center.history(uid):
                buttons.append([btn("📜 История TGrass", HISTORY)])
    elif owner:
        why = {"approval": "нужно одобрение", "factory": "нужен режим Factory", "shared": "нужен отдельный ключ"}
        lines.append("TGrass · " + why.get(app.cfg.get("task_center_reason"), "проверьте подключение в Creator"))
    if owner:
        buttons.append(
            [
                btn("⚙️ Управление", "mt:admin:tasks" if app.info.key == "microtasks" else "adm:tasks"),
                btn("💎 Настройки", "mt:source" if app.info.key == "microtasks" else "adm:set"),
            ]
        )
    await show(target, screen("📋 Доступные задания", *lines), ikb(*buttons, *tail))


def _history(app, uid):
    rows = app.task_center.history(uid)
    lines = [f"{STATUS[row['display_status']]} · {html.escape(row['title'])} · {_money(row['reward'], app)}" for row in rows]
    return screen("📜 История заданий", *(lines or ["История пока пуста."])), ikb([btn("⬅️ К заданиям", OPEN)])


def build_router(app):
    r = Router(name="task_center")

    async def access(target, state):
        user = target.from_user
        message = target.message if isinstance(target, CallbackQuery) else target
        if not isinstance(message, Message) or not private_chat(message.chat.type, message.chat.id, user.id):
            return "Откройте личный чат с ботом."
        if user.is_bot or app.db.user(user.id) is None:
            return "Нажмите /start."
        if await state.get_state() is not None:
            return "Завершите текущую форму или откройте /menu."
        return None

    from child.inline_nav import entry

    @entry(r, "📋 Задания")
    @r.message(F.text == "📋 Задания", StateFilter(None))
    async def open_screen(target, state: FSMContext):
        err = await access(target, state)
        if isinstance(target, CallbackQuery):
            await target.answer(err, show_alert=bool(err))
        elif err:
            await target.answer(err)
        if not err:
            await combined(app, target, target.from_user.id)

    @r.callback_query(F.data.regexp(r"^tc:page:[0-9]{1,6}$"))
    async def page_cb(cb: CallbackQuery, state: FSMContext):
        if await access(cb, state):
            return await cb.answer("Откройте меню.")
        await cb.answer()
        await combined(app, cb, cb.from_user.id, int(cb.data.split(":")[-1]))

    @r.callback_query(F.data.startswith("task:"))
    async def task_check(cb: CallbackQuery) -> None:
        if not private_chat(cb.message.chat.type, cb.message.chat.id, cb.from_user.id):
            return await cb.answer("Откройте личный чат.")
        raw, separator, at = cb.data.split(":", 1)[1].partition(":")
        if separator and not (at.isascii() and at.isdigit() and len(at) <= 6):
            return await cb.answer("Откройте список заданий заново.")
        page = int(at or 0)
        if not raw.isascii() or not raw.isdigit() or len(raw) > 18:
            await cb.answer("Задание недоступно", show_alert=True)
            return
        tid = int(raw)
        uid = cb.from_user.id
        t = app.db.one("SELECT * FROM tasks WHERE id=? AND active=1", tid)
        if not t:
            await cb.answer("Задание недоступно", show_alert=True)
            return
        if t["channel"]:
            try:
                rights = await cb.bot.get_chat_member(t["channel"], cb.bot.id)
                if rights.status not in {"creator", "administrator"}:
                    await cb.answer(
                        "Проверка недоступна: владелец должен выдать боту права администратора канала.", show_alert=True
                    )
                    return
                m = await cb.bot.get_chat_member(t["channel"], uid)
                if m.status not in {"creator", "administrator", "member"} and not (
                    m.status == "restricted" and getattr(m, "is_member", False)
                ):
                    await cb.answer("❌ Вы не подписаны", show_alert=True)
                    return
            except (TelegramBadRequest, TelegramForbiddenError):
                await cb.answer(
                    "Не удалось подтвердить подписку. Владелец бота должен проверить настройки задания.", show_alert=True
                )
                return
            except (TelegramNetworkError, TelegramServerError, TelegramRetryAfter, TimeoutError):
                await cb.answer("Проверка временно недоступна. Награда пока не начислена; попробуйте позже.", show_alert=True)
                return
        reward = app.db.complete_task(uid, tid, credit=app.task_credit, expected=(t["url"], t["channel"], t["reward"]))
        if reward is None:
            await cb.answer("Задание уже выполнено или недоступно. Откройте список заданий заново.", show_alert=True)
            return
        await cb.answer(f"✅ +{fmt(reward)} {unit(app)}", show_alert=True)
        await combined(app, cb, uid, page, refresh=False)

    @r.message(Command("earn"))
    async def command(message: Message, state: FSMContext):
        await open_screen(message, state)

    @r.callback_query(F.data == OPEN)
    async def open_cb(cb: CallbackQuery, state: FSMContext):
        await open_screen(cb, state)

    @r.callback_query(F.data == HISTORY)
    async def history(cb: CallbackQuery, state: FSMContext):
        err = await access(cb, state)
        if err:
            await cb.answer(err, show_alert=True)
            return
        await cb.answer()
        if not available(app):
            return
        await show(cb, *_history(app, cb.from_user.id))

    @r.callback_query(F.data == "tc:profile")
    async def profile(cb: CallbackQuery, state: FSMContext):
        err = await access(cb, state)
        if err:
            await cb.answer(err, show_alert=True)
            return
        from child.core import send_profile

        await cb.answer()
        await send_profile(cb.message, app, cb.from_user.id)

    @r.callback_query(F.data.startswith("tc:check:"))
    async def check(cb: CallbackQuery, state: FSMContext):
        err = await access(cb, state)
        raw, separator, at = cb.data.removeprefix("tc:check:").partition(":")
        if separator and not (at.isascii() and at.isdigit() and len(at) <= 6):
            return await cb.answer("Откройте список заданий заново.")
        page = int(at or 0)
        oid = offer_id(int(raw)) if raw.isascii() and raw.isdigit() and len(raw) <= 19 else None
        if err or not available(app) or oid is None or app.is_owner(cb.from_user.id):
            await cb.answer(err or "Задание недоступно.", show_alert=True)
            return
        await cb.answer()
        try:
            status, reward = await app.task_center.check(cb.from_user, oid)
        except (sqlite3.Error, ValueError, OSError):
            status, reward = "error", 0
        text = (
            f"✅ Начислено +{_money(reward, app)}"
            if reward
            else {
                "paid": "Награда уже начислена.",
                "pending": "Задание пока не подтверждено.",
                "rejected": "Задание не засчитано.",
                "expired": "Время задания истекло.",
                "cooldown": "Повторите проверку через 10 секунд.",
                "missing": "Задание не найдено.",
            }.get(status, MESSAGES.get(status, MESSAGES["error"]))
        )
        await combined(app, cb, cb.from_user.id, page, notice=text, refresh=False)

    return r
