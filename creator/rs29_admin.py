"""Private configuration in the creator. No API inputs in Telegram messages or FSM."""

import asyncio
import re
import secrets

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message, WebAppInfo

from child import rs29 as pay
from child.rs27 import check
from child.workspace import plain
from creator import rs29 as service
from creator import rs29_mt as mt
from creator import rs29_pair as pair
from creator.handlers.access import own_private_chat
from creator.miniapp import launch_url
from creator.ui import btn, ikb, show


class Channel(StatesGroup):
    name = State()


def home(ctx, bid, uid, notice=""):
    b = service.owned(ctx.db, bid, uid)
    r = service.account(ctx.db, bid, uid, True)
    base = f"c29:{bid}:"

    def button(title, action):
        return btn(title, base + action)

    rows = []

    def label(flag, secret):
        return "включены" if r[flag] else "на паузе" if r[secret] else "нет подключения"

    if r["mt_secret"]:
        rows += [
            [button("⭐ Баланс и каталог", "balance")],
            [button("Пауза подарков" if r["gifts"] else "Включить подарки", "gifts"), button("Выйти из аккаунта", "logout")],
        ]
    else:
        rows.append([button("🔢 Войти по коду", "code"), button("QR-код", "mt")])
    if r["credential"]:
        rows += [
            [button("Баланс FragAPI", "funds"), button("Отключить ключ", "unlink")],
            [button("Пауза Stars" if r["stars"] else "Включить Stars", "stars")],
        ]
    else:
        rows.append([button("Прямые Stars · FragAPI", "frag")])
    rows.append([button("📣 Канал отчётов", "channel")])
    if r["channel"]:
        rows[-1].append(button("Отключить отчёты", "off"))
    rows += [[button("🧾 Журнал", "log:0"), button("Обновить", "home")], [btn("К карточке бота", f"b:{bid}:open")]]
    return (
        (plain(notice, 370) + "\n\n" if notice else "") + f"⚡ <b>Автовыплаты · @{plain(b['username'])}</b>\n\n"
        f"🎁 Подарки с личного аккаунта · {label('gifts', 'mt_secret')}\n"
        f"⭐ Прямые Stars через FragAPI · {label('stars', 'credential')}\n"
        f"Канал · {r['channel'] or 'отключён'}\n\n"
        "Суточного лимита нет. Для новых заявок откроется отдельный раздел. "
        "Старые заявки обрабатываются вручную.\n"
        "Сверка и возврат доступны в админке дочернего бота → Автовыплаты. "
        "Перед передачей бота выйдите из аккаунта и проверьте раздел «Устройства» в Telegram."
    ), ikb(*rows)


def back(bid):
    return [btn("Назад", f"c29:{bid}:home")]


def log_view(ctx, bid, uid, page):
    with service.child(ctx.cfg, ctx.db, bid, uid) as d:
        records = d.all("SELECT * FROM rs29_events ORDER BY id DESC LIMIT 7 OFFSET ?", page * 6)
        lines = [pay.event_text(d, r) for r in records[:6]]
    rows = []
    if page:
        rows.append(btn("Назад", f"c29:{bid}:log:{page - 1}"))
    if len(records) > 6:
        rows.append(btn("Далее", f"c29:{bid}:log:{page + 1}"))
    return "🧾 <b>Операции · UTC</b>\n\n" + ("\n\n".join(lines) or "Операций пока нет."), ikb(
        *([rows] if rows else []), back(bid)
    )


def console_view(ctx, bid, uid):
    nonce = pair.begin(ctx.cfg, ctx.db, bid, uid)
    url = launch_url(ctx.cfg, ctx.miniapp_ready)
    rows = []
    if url:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Заполнить API ID и API Hash",
                    web_app=WebAppInfo(url=f"{url}rs29.html?bot={bid}&mode=local&ticket={nonce}"),
                )
            ]
        )
    rows.extend([[btn("Обновить", f"c29:{bid}:home"), btn("Отменить вход", f"c29:{bid}:abort")]])
    intro = "Можно заранее заполнить API ID и API Hash кнопкой ниже. " if url else ""
    return (
        f"🔢 <b>Вход по коду · бот №{bid}</b>\n\n"
        "Подходит, если вы управляете сервером Креатора и доверяете ему полный доступ к своему Telegram. "
        "Можно использовать один телефон.\n\n"
        f"{intro}В течение 10 минут откройте свой SSH-терминал в папке с обновлением. Выполните команду\n\n"
        f"<code>sudo bash update_7b3_interfaces.sh --connect {bid}</code>\n\n"
        "На сервере укажите свой номер. Откройте Telegram и введите полученный код только в личном терминале. "
        "При необходимости там же введите облачный пароль. Ввод скрыт. Никому не пересылайте код и пароль.\n\n"
        "После подтверждения вернитесь сюда и нажмите «Обновить». Выплаты включаются отдельно.",
        ikb(*rows),
    )


def connect_view(ctx, bid, uid, mode):
    base = launch_url(ctx.cfg, ctx.miniapp_ready)
    check(base, "Для подключения запустите HTTPS-кабинет Креатора.")
    with service.child(ctx.cfg, ctx.db, bid, uid):
        pass
    ticket = service.issue(ctx.db, bid, uid, mode)
    url = f"{base}rs29.html?bot={bid}&mode={mode}&ticket={ticket}"
    info = (
        "🎁 <b>Личный аккаунт Telegram</b>\n\n"
        "Откройте Mini App на втором экране. Введите свои API ID и API Hash, затем подтвердите QR из Telegram. "
        "Подходит только аккаунт владельца бота. При запросе пароля 2FA вход остановится.\n\n"
        "Сервер получит полноценную сессию вашего Telegram. Продолжайте только на доверенном сервере. "
        "Подарки будут видны от вашего имени. Никому не передавайте QR-код."
        if mode == "mt"
        else "⭐ <b>Прямое зачисление Stars</b>\n\n"
        "Дополнительный способ от 50 ⭐. Владелец оплачивает покупку с баланса USDT в FragAPI по курсу сервиса. "
        "Используйте отдельный ключ с правами user:read и stars. Получатель определяется по @username. "
        "Для подарков подключать сервис не нужно."
    )
    return info + "\n\nСсылка действует 5 минут. Не отправляйте секреты в чат.", ikb(
        [InlineKeyboardButton(text="Открыть подключение", web_app=WebAppInfo(url=url))], back(bid)
    )


async def confirm(state, r, op, text, value=None):
    token = secrets.token_urlsafe(9)
    bid = r["bot_id"]
    await state.set_data({"rs29": [bid, r["owner"], r["epoch"], r["revision"], op, value, pay.now() + 180, token]})
    return text, ikb([btn("Подтверждаю", f"c29:{bid}:yes:{token}")], back(bid))


async def apply(ctx, r, data, token):
    bid, owner = r["bot_id"], r["owner"]
    check(data and data[:4] == [bid, owner, r["epoch"], r["revision"]] and token == data[-1], "Подтвердите заново.")
    check(data[-2] > pay.now(), "Подтвердите заново.")
    op, value = data[4:6]
    fields = {
        "logout": {"mt_secret": None},
        "unlink": {"credential": None},
        "off": {"channel": None},
        "channel": {"channel": value},
        "gifts": {"gifts": 1},
        "stars": {"stars": 1},
    }[op]
    service.change(ctx.cfg, ctx.db, bid, owner, r["revision"], **fields)
    if op == "logout":
        try:
            if await asyncio.wait_for(mt.revoke(ctx.cfg, r), timeout=23):
                return "Сессия Telegram завершена. Подарки отключены."
        except Exception:
            pass
        return "Сессия удалена из Креатора. Проверьте и завершите сеанс RefStars в Telegram → Устройства."
    return "Настройки сохранены."


async def open_panel(message, ctx, bid):
    try:
        check(own_private_chat(message))
        view = home(ctx, bid, message.from_user.id)
    except ValueError:
        return await message.answer("Откройте карточку своего бота.")
    await show(message, *view)


def build(ctx):
    router = Router(name="creator-rs29")

    @router.callback_query(F.data.startswith("c29:"))
    async def route(cb: CallbackQuery, state: FSMContext):
        uid = cb.from_user.id
        if not own_private_chat(cb):
            return await cb.answer("Откройте личный чат.", show_alert=True)
        try:
            _, raw, op, *args = cb.data.split(":")
            check(re.fullmatch("[0-9]{1,18}", raw))
            bid = int(raw)
            cfg, db = ctx.cfg, ctx.db
            r = service.account(db, bid, uid, True)
            current = await state.get_state()
            check(current in (None, Channel.name.state), "Завершите ввод или нажмите /cancel.")
            data = (await state.get_data()).get("rs29")
            await state.clear()
            service.owned(db, bid, uid)
        except (ValueError, TypeError):
            return await cb.answer("Откройте карточку своего бота.", show_alert=True)
        await cb.answer()
        try:
            notice = ""
            view = None
            if op == "code" and not args:
                view = console_view(ctx, bid, uid)
            elif op == "abort" and not args:
                pair.cancel(db, bid, uid)
                notice = "Запрос на вход отменён." if not r["mt_secret"] else "Подключение уже завершено."
            elif op in ("mt", "frag"):
                check(not r["mt_secret" if op == "mt" else "credential"])
                view = connect_view(ctx, bid, uid, op)
            elif op == "balance":
                check(r["mt_secret"])
                total, count = await asyncio.wait_for(mt.refresh(cfg, db, r), timeout=36)
                notice = f"Доступно {total} ⭐ на личном аккаунте. Каталог обновлён, подарков — {count}."
            elif op == "funds":
                check(r["credential"])
                total = await service.client(cfg, r).balance()
                check(service.account(db, bid, uid)["revision"] == r["revision"])
                notice = f"Баланс FragAPI · {total} USDT."
            elif op in ("gifts", "stars"):
                if r[op]:
                    service.change(cfg, db, bid, uid, r["revision"], **{op: 0})
                    notice = "Пауза. Ожидающие отправки заявки переведены на сверку. Начатый перевод нельзя остановить."
                else:
                    if op == "gifts":
                        check(r["mt_secret"], "Подключите свой Telegram.")
                        total, count = await asyncio.wait_for(mt.refresh(cfg, db, r), timeout=36)
                        check(count, "Telegram не вернул доступных подарков.")
                        info = (
                            f"С вашего аккаунта будут отправляться подарки. Доступно {total} ⭐. Получатель увидит отправителя."
                        )
                    else:
                        check(r["credential"], "Подключите FragAPI.")
                        total = await service.client(cfg, r).balance()
                        info = f"Покупка Stars по @username через FragAPI. Доступно {total} USDT."
                    check(service.account(db, bid, uid)["revision"] == r["revision"])
                    view = await confirm(
                        state,
                        r,
                        op,
                        info + "\n\nНовые заявки обрабатываются без подтверждения каждой и без "
                        "суточного лимита. Можно израсходовать весь доступный баланс. Включить?",
                    )
            elif op == "channel":
                await state.set_state(Channel.name)
                await state.update_data(rs29channel=[bid, r["epoch"], r["revision"]])
                view = (
                    "Добавьте дочернего бота в администраторы канала с правом публикации. "
                    "Пришлите @имя или ID канала вида -100…\n/cancel — отмена",
                    ikb(back(bid)),
                )
            elif op in ("logout", "unlink", "off"):
                phrase = {
                    "logout": "Выйти из личного аккаунта и остановить выплаты подарков?",
                    "unlink": "Удалить ключ FragAPI и остановить прямые зачисления?",
                    "off": "Остановить новые публикации и отменить ожидающие отчёты?",
                }[op]
                view = await confirm(state, r, op, phrase + " Начатые операции могут завершиться.")
            elif op == "yes" and len(args) == 1:
                notice = await apply(ctx, r, data, args[0])
            elif op == "log" and len(args) == 1 and re.fullmatch(r"[0-9]{1,6}", args[0]):
                view = log_view(ctx, bid, uid, int(args[0]))
            else:
                check(op == "home")
            service.owned(db, bid, uid)
            view = view or home(ctx, bid, uid, notice)
        except Exception as exc:
            text = "Проверьте доступ, подключение и запуск дочернего бота."
            if type(exc) is ValueError and str(exc).startswith(
                (
                    "Для ",
                    "Сначала ",
                    "Откройте ",
                    "Выберите ",
                    "Подключите ",
                    "Запустите ",
                    "Настройки уже",
                    "Обновите каталог",
                    "Подтвердите заново",
                    "Telegram не вернул",
                )
            ):
                text = plain(exc)
            view = (text, ikb(back(bid)))
        await show(cb, *view)

    @router.message(Channel.name, F.text)
    async def connect_channel(message: Message, state: FSMContext):
        if not own_private_chat(message):
            return
        uid = message.from_user.id
        try:
            bid, epoch, rev = (await state.get_data())["rs29channel"]
            raw = message.text.strip()
            check(re.fullmatch(r"@[A-Za-z0-9_]{4,32}|-100[0-9]{5,15}", raw))
            bot = Bot(service.binding(ctx.cfg, ctx.db, bid, uid)["token"])
            try:
                channel = await service.channel(bot, uid, int(raw) if raw.startswith("-") else raw)
            finally:
                await bot.session.close()
            r = service.account(ctx.db, bid, uid)
            check(r["epoch"] == epoch and r["revision"] == rev)
            await state.clear()
            view = await confirm(
                state,
                r,
                "channel",
                f"Канал {plain(raw)} · {channel}\n\n"
                "Публиковать только новые успешные выплаты, включая ручные? В отчёте будут сумма, номер заявки "
                "и способ подтверждения. Без имён и ID участников.",
                channel,
            )
        except Exception:
            return await message.answer("Проверьте канал и права на публикацию у вас и бота. Повторите или нажмите /cancel.")
        await show(message, *view)

    return router
