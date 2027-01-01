"""Private controls for an installation owner and the separate central operator."""

import hashlib
import re
import secrets
import time

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command

from creator import support_hub as hub
from creator import support_link as link
from creator.handlers.access import private_admin
from creator.keyboards import btn, ikb
from creator.staff_access import GrantError

router = Router(name="developer-support")


def settings(ctx, bot_id):
    db = ctx.db
    on = link.consent(ctx, bot_id)
    active = link.managed_grant(ctx)
    pending = link.number(db, "forget") == bot_id
    text = (
        "🛠 <b>Помощь разработчика</b>\n\n"
        "Получатель — @DDDCReatorBot · 9117683931\n"
        "Сервер — https://support.bnbb.tech\n\n"
        "Раз в 5 минут и при изменениях отправляются логин Креатора, номер установки, версия, "
        "счётчики и категории ошибок. Сервер видит IP соединения. Хранится до 20 событий за 30 дней. "
        "Без сообщений, токенов, балансов и данных клиентов. Доступ к каталогу выдаётся отдельно.\n\n"
    )
    rows = []
    if on:
        code = hashlib.sha256(("Bearer " + db.kv_get(link.KEY + "secret")).encode()).hexdigest()[:15]
        text += f"🟢 Отчёты включены · № <code>{int(code, 16)}</code>\n"
        text += "Последняя доставка — " + link.when(link.number(db, "ack"))
        if link.number(db, "error"):
            text += "\n⚠️ Сервер не принял отчёт. Повторим автоматически."
        text += "\n\n<b>Предпросмотр</b>\n" + link.details(link.snapshot(ctx))
        rows.append([btn("Отправить сейчас", "ds:send"), btn("Отключить", "ds:off")])
        if active and active.active(int(time.time())):
            text += "\n\nКаталог доступен до " + link.when(active.expires_at)
            rows.append([btn("Отозвать доступ", "ds:revoke")])
        else:
            rows.append([btn("Дать доступ на час", "ds:grant")])
    elif pending:
        text += "Отчёты отключены. Запрос удаления ещё не доставлен. Повторим автоматически."
        rows.append([btn("Повторить удаление", "ds:send")])
    else:
        text += "⚪ Отчёты отключены"
        rows.append([btn("Подключить отчёты", "ds:on")])
    return text, ikb(*rows, [btn("Назад", "a:g:settings")])


def operator(event, ctx):
    return private_admin(event, ctx) and event.from_user.id == link.DEVELOPER and hub.enabled(ctx, event.bot.id)


@router.message(Command("developer"))
async def cabinet(message, ctx):
    if operator(message, ctx):
        text, kb = hub.summary(ctx.db)
        await message.answer(text, reply_markup=kb)


async def render(cb, view):
    try:
        await cb.message.edit_text(view[0], reply_markup=view[1])
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc):
            raise


@router.callback_query(F.data.startswith("dh:"))
async def dashboard(cb, ctx):
    if not operator(cb, ctx):
        return await cb.answer("Нет доступа", show_alert=True)
    db = ctx.db
    route = cb.data[3:]
    page = re.fullmatch(r"(all|bad|lost|ok):([0-9]{1,4})", route)
    card = re.fullmatch(r"(card|events|errors|diag|ask):([0-9]{1,19}):(all|bad|lost|ok):([0-9]{1,4})", route)
    alert = None
    if page:
        view = hub.listing(db, page[1], int(page[2]))
    elif card and int(card[2]) < 2**60:
        if card[1] == "ask":
            alert = hub.request_access(db, int(card[2]), int(time.time()))
        view = hub.card(db, int(card[2]), card[3], int(card[4]), card[1] == "events", mode=card[1])
    else:
        if route in ("mute", "unmute"):
            db.kv_set(link.KEY + "mute", "1" if route == "mute" else "0")
        view = hub.summary(db)
    await cb.answer(alert, show_alert=bool(alert))
    await render(cb, view)


@router.callback_query(F.data.startswith("ds:"))
async def control(cb, ctx):
    if not private_admin(cb, ctx) or cb.from_user.id != link.owner(ctx.cfg) or cb.bot.id == link.HUB:
        return await cb.answer("Только для владельца установки", show_alert=True)
    uid, bot_id = cb.from_user.id, cb.bot.id
    reply = re.fullmatch(r"ds:reply:([a-f0-9]{16}):(0|1|6|24)", cb.data)
    if reply:
        try:
            link.decide(ctx, bot_id, uid, reply[1], int(reply[2]))
        except GrantError as exc:
            return await cb.answer(str(exc)[:190], show_alert=True)
        await cb.answer("Доступ открыт" if reply[2] != "0" else "Запрос отклонён")
        return await render(cb, settings(ctx, bot_id))
    action = cb.data[3:]
    prompts = {
        "on": "Включить регулярную отправку отчётов на support.bnbb.tech? Доступ к админке не выдаётся.",
        "grant": (
            "Открыть разработчику 9117683931 на 60 минут каталог ботов? Видны ID, логины, шаблоны "
            "и статусы. Только чтение. Сначала разработчик должен запустить ваш бот через /start."
        ),
        "off": "Остановить отчёты, отозвать выданный здесь доступ и запросить удаление карточки с сервера?",
    }
    if action in prompts:
        nonce = secrets.token_hex(8)
        ctx.support_confirm[uid] = (nonce, action, time.monotonic() + 180)
        await cb.answer()
        return await render(cb, (prompts[action], ikb([btn("Подтверждаю", "ds:yes:" + nonce)], [btn("Отмена", "ds:home")])))
    pending = ctx.support_confirm.pop(uid, None)
    if action.startswith("yes:"):
        if not pending or pending[0] != action[4:] or pending[2] <= time.monotonic():
            return await cb.answer("Подтверждение устарело", show_alert=True)
        action = pending[1]
    elif action not in ("home", "send", "revoke"):
        return await cb.answer("Неизвестная команда")
    if action in (*prompts, "revoke"):
        try:
            link.change(ctx, bot_id, uid, action)
        except GrantError as exc:
            return await cb.answer(str(exc)[:190], show_alert=True)
    await cb.answer("Доставка ограничена одним запросом за 16 секунд" if action == "send" else None)
    if action in ("on", "send", "off"):
        await link.deliver(ctx, cb.bot, True)
    await render(cb, settings(ctx, bot_id))
