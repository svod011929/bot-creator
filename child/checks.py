"""Private, bot-local balance checks. All balance changes share the ChildDB transaction."""

import re
import secrets
import time
from html import escape
from urllib.parse import urlencode

from aiogram import F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from child.db import fmt
from child.money import to_minor

SUPPORTED = {"refbot", "starbot", "clicker", "microtasks"}
TOKEN = re.compile(r"[A-Za-z0-9_-]{24}")


class Invalid(Exception):
    pass


def require(ok, message="Чек недоступен."):
    if not ok:
        raise Invalid(message)


def setup(db):
    with db.tx():
        db.exec("""CREATE TABLE IF NOT EXISTS gift_checks(
          id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, sender INTEGER NOT NULL,
          target INTEGER, amount INTEGER NOT NULL CHECK(amount>0),
          slots INTEGER NOT NULL CHECK(slots BETWEEN 1 AND 1000),
          remaining INTEGER NOT NULL CHECK(remaining BETWEEN 0 AND slots),
          created INTEGER NOT NULL, cancelled INTEGER, CHECK(target IS NULL OR slots=1))""")
        db.exec("""CREATE TABLE IF NOT EXISTS gift_receipts(
          gift INTEGER NOT NULL, uid INTEGER NOT NULL, received INTEGER NOT NULL, PRIMARY KEY(gift,uid))""")
        db.exec("CREATE INDEX IF NOT EXISTS gift_sender ON gift_checks(sender,id)")
        db.exec("CREATE INDEX IF NOT EXISTS gift_received ON gift_receipts(uid,received)")


def enabled(db):
    return db._meta("gifts:enabled") == "1"


def account(db, uid):
    row = db.user(uid)
    require(row and not row["banned"], "Аккаунт недоступен. Откройте /start.")
    return row


def issue(db, uid, amount, slots, target, code):
    require(
        type(amount) is int
        and amount > 0
        and type(slots) is int
        and 1 <= slots <= 1000
        and amount * slots < 2**63
        and TOKEN.fullmatch(code),
        "Проверьте сумму и число получателей.",
    )
    require(
        target is None or (type(target) is int and 0 < target < 2**52 and target != uid and slots == 1),
        "Нужен Telegram ID другого получателя.",
    )
    with db.tx():
        require(enabled(db), "Владелец отключил создание чеков.")
        sender = account(db, uid)
        old = db.one("SELECT * FROM gift_checks WHERE code=?", code)
        if old:
            require((old["sender"], old["amount"], old["slots"], old["target"]) == (uid, amount, slots, target))
            return old
        require(sender["balance"] >= amount * slots, "Недостаточно средств.")
        db.add_balance(uid, -amount * slots)
        db.exec(
            """INSERT INTO gift_checks(code,sender,target,amount,slots,remaining,created)
                   VALUES(?,?,?,?,?,?,?)""",
            code,
            uid,
            target,
            amount,
            slots,
            slots,
            int(time.time()),
        )
        return db.one("SELECT * FROM gift_checks WHERE code=?", code)


def inspect(db, uid, code):
    account(db, uid)
    gift = db.one("SELECT * FROM gift_checks WHERE code=?", code)
    require(gift and gift["target"] in (None, uid), "Чек не найден или предназначен другому пользователю.")
    require(uid != gift["sender"], "Собственный чек активировать нельзя.")
    require(not db.one("SELECT 1 FROM gift_receipts WHERE gift=? AND uid=?", gift["id"], uid), "Вы уже получили этот чек.")
    require(not gift["cancelled"] and gift["remaining"], "Чек закрыт.")
    require(enabled(db), "Владелец приостановил активацию чеков.")
    account(db, gift["sender"])
    return gift


def claim(db, uid, code):
    with db.tx():
        gift = inspect(db, uid, code)
        db.exec("INSERT INTO gift_receipts VALUES(?,?,?)", gift["id"], uid, int(time.time()))
        db.exec("UPDATE gift_checks SET remaining=remaining-1 WHERE id=?", gift["id"])
        db.add_balance(uid, gift["amount"])
        return gift["amount"]


def owned(db, uid, gid):
    gift = db.one("SELECT * FROM gift_checks WHERE sender=? AND id=?", uid, gid)
    require(gift)
    return gift


def cancel(db, uid, gid):
    with db.tx():
        account(db, uid)
        gift = owned(db, uid, gid)
        require(not gift["cancelled"] and gift["remaining"], "Чек уже закрыт.")
        refund = gift["amount"] * gift["remaining"]
        db.exec("UPDATE gift_checks SET cancelled=? WHERE id=?", int(time.time()), gid)
        db.add_balance(uid, refund)
        return refund


def parse(text, personal):
    fields = text.strip().split()
    require(
        len(fields) == 2 and re.fullmatch(r"[0-9]{1,16}([.,][0-9]{1,2})?", fields[0]) and re.fullmatch(r"[0-9]{1,16}", fields[1]),
        "Введите два числа через пробел. До двух знаков после запятой.",
    )
    amount, number = to_minor(fields[0].replace(",", ".")), int(fields[1])
    require(amount > 0 and 0 < number <= (2**52 - 1 if personal else 1000), "Проверьте сумму и ID или количество.")
    return amount, 1 if personal else number, number if personal else None


class Form(StatesGroup):
    input = State()
    confirm = State()


def button(text, data):
    return InlineKeyboardButton(text=text, callback_data="gc:" + data)


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=list(rows))


def back():
    return [button("‹ Чеки", "home")]


def money(app, value):
    return f"{fmt(value)} {escape(str(app.currency)[:32])}"


def status(g):
    return "отменён" if g["cancelled"] else ("получен полностью" if not g["remaining"] else "активен")


async def home(m, app, uid):
    db = app.db
    user = account(db, uid)
    on = enabled(db)
    rows = []
    text = f"🎁 <b>Чеки</b>\nБаланс · {money(app, user['balance'])}\nВаш Telegram ID · <code>{uid}</code>\n\n"
    if on:
        text += "Перевод внутри этого бота. Сумма списывается при создании. Неиспользованный остаток можно вернуть."
        rows.append([button("Персональный", "one"), button("Мультичек", "many")])
    else:
        text += "Создание и получение приостановлены. Остатки можно вернуть через «Мои чеки»."
    rows.append([button("Мои чеки", "sent:0"), button("Полученные", "got:0")])
    if app.is_owner(uid):
        rows.append([button("Приостановить чеки" if on else "Включить чеки", "off" if on else "enable")])
    from child.inline_nav import menu_callback
    nav = [InlineKeyboardButton(text="🏠 Главная", callback_data=menu_callback("🏠 Главная"))]
    if app.is_owner(uid):
        nav.append(InlineKeyboardButton(text="💰 Деньги", callback_data="adm:g:money"))
    await m.answer(text + "\n\n/menu — главное меню", reply_markup=kb(*rows,nav))


async def card(m, app, g):
    gid = g["id"]
    who = f"Для ID <code>{g['target']}</code>" if g["target"] else "Мультичек · один раз на пользователя"
    text = (
        f"🎁 <b>Чек №{gid}</b> · {status(g)}\n{who}\nНа человека · {money(app, g['amount'])}"
        f"\nПолучили · {g['slots'] - g['remaining']} из {g['slots']}"
    )
    rows = []
    if g["remaining"] and not g["cancelled"] and not enabled(app.db):
        text += f"\nАктивации приостановлены. Остаток · {money(app, g['remaining'] * g['amount'])}"
        rows.append([button("Вернуть остаток", f"ask:{gid}")])
    elif g["remaining"] and not g["cancelled"]:
        url = f"https://t.me/{app.username.lstrip('@')}?start=gift_{g['code']}"
        text += f"\nОстаток · {money(app, g['remaining'] * g['amount'])}\n\n{url}"
        share = "https://t.me/share/url?" + urlencode({"url": url, "text": "🎁 Получить подарок"})
        rows += [[InlineKeyboardButton(text="Поделиться", url=share)], [button("Вернуть остаток", f"ask:{gid}")]]
    elif g["cancelled"]:
        text += f"\nВозвращено · {money(app, g['remaining'] * g['amount'])}"
    await m.answer(text, reply_markup=kb(*rows, back()), disable_web_page_preview=True)


async def preview(m, app, uid, code):
    try:
        g = inspect(app.db, uid, code)
        await m.answer(
            f"🎁 <b>Подарок</b> · {money(app, g['amount'])}\nОсталось активаций · {g['remaining']}",
            reply_markup=kb([button("Получить", "claim:" + code)], back()),
        )
    except Invalid as exc:
        await m.answer(str(exc), reply_markup=kb(back()))


async def history(m, app, uid, kind, page):
    params = (uid, page * 6)
    if kind == "sent":
        items = app.db.all("SELECT * FROM gift_checks WHERE sender=? ORDER BY id DESC LIMIT 7 OFFSET ?", *params)
    else:
        items = app.db.all(
            """SELECT g.* FROM gift_receipts r JOIN gift_checks g ON r.gift=g.id
                            WHERE r.uid=? ORDER BY r.received DESC,g.id DESC LIMIT 7 OFFSET ?""",
            *params,
        )
    title = "Мои чеки" if kind == "sent" else "Полученные"
    lines = [f"<b>{title}</b>" if items else "Здесь пока нет чеков."]
    rows = []
    for g in items[:6]:
        if kind == "sent":
            rows.append([button(f"№{g['id']} · {fmt(g['amount'])} × {g['slots']} · {status(g)}", f"show:{g['id']}")])
        else:
            lines.append(f"№{g['id']} · +{money(app, g['amount'])}")
    nav = []
    if page:
        nav.append(button("‹ Назад", f"{kind}:{page - 1}"))
    if len(items) > 6:
        nav.append(button("Далее ›", f"{kind}:{page + 1}"))
    await m.answer("\n".join(lines), reply_markup=kb(*rows, *([nav] if nav else []), back()))


def register(r, app):
    db = app.db

    @r.message(Command("checks"), F.chat.type == "private")
    async def open_checks(m: Message, state: FSMContext):
        if await state.get_state() not in (None, Form.input.state, Form.confirm.state):
            return await m.answer("Завершите ввод или нажмите /cancel, затем /checks.")
        await state.clear()
        if db.user(m.from_user.id):
            await home(m, app, m.from_user.id)
        else:
            await m.answer("Сначала откройте /start.")

    @r.message(Form.input, F.chat.type == "private", F.text, ~F.text.startswith("/"))
    async def collect(m: Message, state: FSMContext):
        data = await state.get_data()
        try:
            amount, slots, target = parse(m.text, data.get("personal"))
            require(target != m.from_user.id, "Укажите ID другого пользователя.")
            require(amount * slots <= account(db, m.from_user.id)["balance"], "Недостаточно средств.")
        except Invalid as exc:
            return await m.answer(str(exc) + " Повторите ввод или /cancel.")
        code = secrets.token_urlsafe(18)
        await state.set_data(dict(code=code, amount=amount, slots=slots, target=target))
        await state.set_state(Form.confirm)
        who = f"Получатель · ID <code>{target}</code>" if target else f"Количество активаций · {slots}"
        await m.answer(
            f"{who}\nНа человека · {money(app, amount)}\n<b>Будет списано · {money(app, amount * slots)}</b>"
            "\nУже полученные суммы вернуть нельзя.",
            reply_markup=kb([button("Создать и списать", "issue:" + code)], back()),
        )

    @r.callback_query(F.data.startswith("gc:"))
    async def action(cb: CallbackQuery, state: FSMContext):
        uid, m = cb.from_user.id, cb.message
        if not isinstance(m, Message) or m.chat.type != "private" or m.chat.id != uid:
            return await cb.answer("Откройте личный чат с ботом.", show_alert=True)
        if await state.get_state() not in (None, Form.input.state, Form.confirm.state):
            return await cb.answer("Сначала завершите ввод или нажмите /cancel.", show_alert=True)
        await cb.answer()
        cmd, _, arg = cb.data[3:].partition(":")
        try:
            account(db, uid)
            if cmd == "home":
                await state.clear()
                return await home(m, app, uid)
            if cmd in ("enable", "on", "off"):
                require(app.is_owner(uid))
                if cmd == "enable":
                    return await m.answer(
                        "Пользователи смогут передавать весь доступный баланс, включая бонусы. "
                        "Это позволит объединять начисления для вывода. Включить переводы?",
                        reply_markup=kb([button("Да, включить", "on")], back()),
                    )
                db._set_meta("gifts:enabled", "1" if cmd == "on" else "0")
                return await home(m, app, uid)
            if cmd in ("one", "many"):
                require(enabled(db), "Чеки отключены.")
                await state.clear()
                await state.set_state(Form.input)
                await state.set_data({"personal": cmd == "one"})
                prompt = (
                    "Введите сумму и Telegram ID получателя. Пример\n<code>25 123456789</code>\n"
                    "Получатель найдёт свой ID в /checks."
                    if cmd == "one"
                    else "Введите сумму на человека и количество активаций от 1 до 1000. Пример\n<code>2,50 10</code> — всего 25."
                )
                return await m.answer(prompt + "\n/cancel — отмена", reply_markup=kb(back()))
            if cmd == "issue":
                data = await state.get_data()
                require(
                    await state.get_state() == Form.confirm.state and data.get("code") == arg,
                    "Подтверждение устарело. Проверьте раздел «Мои чеки».",
                )
                require(re.fullmatch(r"@?[A-Za-z0-9_]{3,32}", app.username or ""), "Имя бота недоступно.")
                gift = issue(db, uid, **data)
                await state.clear()
                return await card(m, app, gift)
            if cmd == "claim" and TOKEN.fullmatch(arg):
                value = claim(db, uid, arg)
                return await m.answer(
                    f"✅ Получено {money(app, value)}\nБаланс · {money(app, db.user(uid)['balance'])}", reply_markup=kb(back())
                )
            require(re.fullmatch("[0-9]{1,16}", arg))
            n = int(arg)
            if cmd in ("sent", "got"):
                return await history(m, app, uid, cmd, n)
            gift = owned(db, uid, n)
            if cmd == "show":
                return await card(m, app, gift)
            if cmd == "ask":
                return await m.answer(
                    f"Закрыть чек №{n} и вернуть все оставшиеся к моменту отмены средства?",
                    reply_markup=kb([button("Закрыть чек", f"cancel:{n}")], back()),
                )
            require(cmd == "cancel")
            value = cancel(db, uid, n)
            return await m.answer(f"Возвращено {money(app, value)}", reply_markup=kb(back()))
        except Invalid as exc:
            await m.answer(str(exc), reply_markup=kb(back()))
