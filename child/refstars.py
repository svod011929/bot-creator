"""RefStars features on the existing per-bot Creator ledger."""
import html
import re
import secrets
import time

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from child import star_withdrawals as stars
from child.engagement import observe
from child.inline_nav import menu_callback
from child.money import fmt, to_minor
from child.ui import btn, grid, ikb, show
from child.withdrawals import is_owner
from child.workspace import private_chat

HOME = menu_callback("🏠 Главная")
GIFTS = dict(zip("🧸💝🌹🎁🍾🚀💐🎂🏆💍💎", (15, 15, 25, 25, 50, 50, 50, 50, 100, 100, 100), strict=True))
PERIODS = {1: "День", 7: "Неделя", 30: "Месяц"}
ICONS = "🍎🍋🍇🥕🥝🍒"


class Form(StatesGroup):
    redeem = State()
    create = State()


def prepare_db(db):
    with db.lock:
        db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS rs_applicants(wid INTEGER PRIMARY KEY, username TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS rs_pending ON withdrawals(user_id) WHERE status='pending';
        CREATE TABLE IF NOT EXISTS rs_codes(code TEXT PRIMARY KEY, amount INTEGER, remaining INTEGER);
        CREATE TABLE IF NOT EXISTS rs_used(code TEXT, uid INTEGER, PRIMARY KEY(code,uid));
        CREATE TABLE IF NOT EXISTS rs_action(uid INTEGER, kind TEXT, token TEXT, value TEXT, expires INTEGER,
          PRIMARY KEY(uid,kind));
        CREATE TABLE IF NOT EXISTS rs_click(uid INTEGER PRIMARY KEY,last INTEGER);
        CREATE INDEX IF NOT EXISTS rs_friends ON users(referrer_id,ref_rewarded);
        CREATE INDEX IF NOT EXISTS rs_invites ON users(ref_rewarded,created_at,referrer_id);
        """)


def nav():
    return [btn("🏠 Главная", HOME)]


def extras(app):
    rows = [[btn("🎟 Промокод", "rs:promo"), btn("🎁 Подарки", "rs:gifts")]]
    row = [btn("📘 Как получить звёзды", "rs:help")]
    if app.s.get("star_click_reward", 0) > 0:
        row.insert(0, btn("✨ Кликер", "rs:click"))
    rows.append(row)
    return rows


def ranking(db, uid, days):
    rows = db.all("""WITH totals AS (
      SELECT referrer_id AS who,COUNT(*) AS n FROM users
      WHERE ref_rewarded=1 AND banned=0 AND created_at>=? GROUP BY referrer_id
    ), ranked AS (
      SELECT u.id,u.full_name,t.n,ROW_NUMBER() OVER(ORDER BY t.n DESC,u.id) AS pos
      FROM totals t JOIN users u ON u.id=t.who WHERE u.banned=0
    ) SELECT * FROM ranked WHERE pos<=10 OR id=? ORDER BY pos""", int(time.time())-days*86400, uid)
    lines = [f"🏆 <b>Приглашения · {PERIODS[days]}</b>", f"Подтверждённые друзья за последние {days} дн.\n"]
    mine = "У вас пока нет приглашений за этот период."
    for row in rows:
        if row["pos"] <= 10:
            name = html.escape((row["full_name"] or "Игрок")[:32])
            lines.append(f"{row['pos']}. {name} · {row['n']}")
        if row["id"] == uid:
            mine = f"Ваше место · {row['pos']}  |  Друзей · {row['n']}"
    return "\n".join(lines + ["", mine]), ikb([btn(v, f"rs:top:{k}") for k, v in PERIODS.items()], nav())


def require(ok, message="Кнопка устарела. Откройте раздел заново."):
    if not ok:
        raise ValueError(message)


def redeem(db, uid, code):
    with db.tx():
        from child import rs27
        promo = rs27.promo(db, code)
        if promo:
            rs27.check_promo(db, uid, promo)
        row = promo or db.one("SELECT * FROM rs_codes WHERE code=? AND remaining>0", code)
        require(row and db.user(uid), "Код не найден или закончился.")
        require(db.exec("INSERT OR IGNORE INTO rs_used VALUES(?,?)", code, uid).rowcount, "Вы уже вводили этот код.")
        if not promo:
            db.exec("UPDATE rs_codes SET remaining=remaining-1 WHERE code=?", code)
        db.add_balance(uid, row["amount"])
    observe(db, uid, "star_code")
    return row["amount"]


def codes(db, page=0):
    count = db.scalar("SELECT COUNT(*) FROM rs_codes WHERE remaining>0")
    page = min(page, max(0, (count-1)//6))
    items = db.all("SELECT * FROM rs_codes WHERE remaining>0 ORDER BY rowid DESC LIMIT 6 OFFSET ?", page*6)
    rows = [[btn("➕ Создать код", "rs:create")], [btn("🎯 Коды с условиями", "r7:codes:0")]]
    for item in items:
        label = f"{item['code']} · {fmt(item['amount'])} × {item['remaining']}"
        rows.append([btn(label, f"rs:stop:{item['code']}:{page}")])
    pages = []
    if page:
        pages.append(btn("←", f"rs:codes:{page-1}"))
    if count > (page+1)*6:
        pages.append(btn("→", f"rs:codes:{page+1}"))
    if pages:
        rows.append(pages)
    return (f"🎟 <b>Простые активные коды · {count}</b>\n\nНаграда × остаток активаций. Нажмите на код, чтобы отключить.",
            ikb(*rows, [btn("← Админка", "adm:main")]))


def challenge(db, uid, kind, value):
    token = secrets.token_hex(8)
    db.exec("INSERT OR REPLACE INTO rs_action VALUES(?,?,?,?,?)", uid, kind, token, value, int(time.time())+180)
    return token


def consume(db, uid, kind, token):
    row = db.one("SELECT value FROM rs_action WHERE uid=? AND kind=? AND token=? AND expires>?",
                 uid, kind, token, int(time.time()))
    require(row)
    db.exec("DELETE FROM rs_action WHERE uid=? AND kind=?", uid, kind)
    return row[0]


def click_ready(app, uid):
    amount = to_minor(app.s.get("star_click_reward", 0))
    require(amount > 0, "Кликер выключен.")
    delay = max(10, int(app.s.get("star_click_delay", 60)))
    last = app.db.scalar("SELECT last FROM rs_click WHERE uid=?", uid) or 0
    left = last + delay - int(time.time())
    require(left <= 0, f"Следующий клик через {left} сек.")
    from child.rsplus import boosted
    return amount * 5 // 2 if boosted(app.db, uid) else amount


def router(app):
    r, db = Router(name="refstars"), app.db

    @r.message(StateFilter(Form.create, Form.redeem), F.text)
    @r.message(Command("promo"), StateFilter(None))
    async def input_code(message: Message, state: FSMContext):
        uid = message.from_user.id
        if not private_chat(message.chat.type, message.chat.id, uid) or not db.user(uid):
            return
        creating = await state.get_state() == Form.create.state
        parts = message.text.strip().upper().split()
        if parts and parts[0] == "/PROMO":
            parts = parts[1:]
        try:
            if creating:
                require(is_owner(app, uid), "Доступ закрыт.")
                require(len(parts) == 3 and re.fullmatch("[A-Z0-9_]{3,20}", parts[0])
                        and re.fullmatch(r"[0-9]{1,6}([.,][0-9]{1,2})?", parts[1])
                        and re.fullmatch("[1-9][0-9]{0,4}", parts[2]), "Пример ввода — START 0,50 100")
                amount = to_minor(parts[1].replace(",", "."))
                require(amount > 0, "Награда должна быть больше нуля.")
                require(db.exec("INSERT OR IGNORE INTO rs_codes VALUES(?,?,?)",
                                parts[0], amount, int(parts[2])).rowcount, "Такой код уже использовался.")
                view = codes(db)
            else:
                require(len(parts) == 1, "Отправьте /promo КОД")
                amount = redeem(db, uid, parts[0])
                view = f"🎉 Начислено {fmt(amount)} {html.escape(app.currency)}", ikb(nav())
        except ValueError as exc:
            return await message.answer(html.escape(str(exc)) + "\n/cancel — отмена")
        await state.clear()
        await show(message, *view)

    @r.callback_query(F.data.startswith("rs:"))
    async def action(cb: CallbackQuery, state: FSMContext):
        uid = cb.from_user.id
        args = cb.data.split(":")[1:]
        try:
            require(private_chat(cb.message.chat.type, cb.message.chat.id, uid) and db.user(uid))
            if args[0] in ("codes", "create", "stop", "off"):
                require(is_owner(app, uid), "Только владелец.")
            if await state.get_state():
                require(await state.get_state() in (Form.create.state, Form.redeem.state), "Сначала отправьте /cancel.")
                await state.clear()
            unit = html.escape(app.currency)
            match args:
                case ["top", d] if d in ("1", "7", "30"):
                    view = ranking(db, uid, int(d))
                case ["codes", p] if p.isdecimal():
                    view = codes(db, int(p))
                case ["stop", code, p] if p.isdecimal() and re.fullmatch("[A-Z0-9_]{3,20}", code):
                    view = f"Отключить {code}?", ikb([btn("Отключить", f"rs:off:{code}:{p}"),
                                                      btn("Назад", f"rs:codes:{p}")])
                case ["off", code, p] if p.isdecimal():
                    db.exec("UPDATE rs_codes SET remaining=0 WHERE code=?", code)
                    view = codes(db, int(p))
                case ["create"]:
                    await state.set_state(Form.create)
                    view = ("🎟 <b>Новый промокод</b>\n\nВведите код, награду и лимит через пробел.\n"
                            "Пример — <code>START 0,50 100</code>\nКаждый участник получит награду один раз.",
                            ikb([btn("Отмена", "rs:codes:0")]))
                case ["promo"]:
                    await state.set_state(Form.redeem)
                    view = "🎟 Отправьте промокод одним сообщением.", ikb(nav())
                case ["help"]:
                    from child.rsplus import ref_bonus
                    view = (f"📘 <b>Как получить звёзды</b>\n\nЗа приглашение после проверки — "
                            f"{fmt(ref_bonus(db, uid, to_minor(app.s['ref_reward'])))} {unit}.\nБонус раз в сутки — "
                            f"{fmt(to_minor(app.s['daily_bonus']))} {unit}.\n\nВ заданиях откройте ссылку и нажмите "
                            "«Проверить». Промокоды публикует владелец.\n\nБаланс внутренний. Подарки отправляет "
                            "владелец вручную. Статус можно проверить в профиле.",
                            ikb([btn("Пригласить", menu_callback("⭐ Заработать звёзды")),
                                 btn("Задания", menu_callback("📋 Задания"))], nav()))
                case ["click"]:
                    amount = click_ready(app, uid)
                    icons = secrets.SystemRandom().sample(ICONS, 4)
                    idx = secrets.randbelow(4)
                    token = challenge(db, uid, "click", f"{idx}:{amount}")
                    view = (f"✨ Найдите {icons[idx]} и получите {fmt(amount)} {unit}",
                            ikb([btn(icon, f"rs:tap:{token}:{i}") for i, icon in enumerate(icons)], nav()))
                case ["tap", token, idx]:
                    with db.tx():
                        amount = click_ready(app, uid)
                        won = consume(db, uid, "click", token) == f"{idx}:{amount}"
                        db.exec("INSERT OR REPLACE INTO rs_click VALUES(?,?)", uid, int(time.time()))
                        if won:
                            db.add_balance(uid, amount, clicks=1)
                    if won:
                        observe(db, uid, "tap")
                    view = (f"✨ +{fmt(amount)} {unit}" if won else "Попробуйте в следующий раз.",
                            ikb([btn("✨ Ещё раз", "rs:click")], nav()))
                case ["gifts"]:
                    db.exec("DELETE FROM rs_action WHERE uid=? AND kind='gift'", uid)
                    minimum = to_minor(app.s["min_withdraw"])
                    rows = [btn(f"{icon} {n}", f"rs:gift:{icon}") for icon, n in GIFTS.items() if n*100 >= minimum]
                    text = f"🎁 <b>Подарки</b>\nБаланс · {fmt(db.user(uid)['balance'])} {unit}\n"
                    text += "Отправляет владелец вручную." if rows else "Нет подарков в пределах лимитов."
                    from child import rs29
                    settings = rs29.settings(app)
                    extra = []
                    if settings and settings["gifts"]:
                        extra.append([btn("⚡ Подарки автоматически", "r9:gifts:0")])
                        text += "\nДля автовыплаты используйте первую кнопку."
                    view = text, ikb(*extra, *grid(rows, 3), [btn("Другой вывод", menu_callback("💸 Вывод"))], nav())
                case ["gift", icon] if icon in GIFTS:
                    error = stars.blocked(db, cb.from_user)
                    if error:
                        raise ValueError(error)
                    n = GIFTS[icon]
                    require(db.user(uid)["balance"] >= n*100, "Недостаточно средств.")
                    token = challenge(db, uid, "gift", icon)
                    view = (f"Подать заявку на {icon} за {n} {unit}? Сумма будет списана с баланса.",
                            ikb([btn("Подтверждаю", f"rs:send:{token}"), btn("Назад", "rs:gifts")]))
                case ["send", token]:
                    from child.core import safe_send, wd_kb
                    with db.tx():
                        icon = consume(db, uid, "gift", token)
                        n = GIFTS[icon]
                        require(n*100 >= to_minor(app.s["min_withdraw"]), "Изменился минимум вывода.")
                        wid = stars.submit(db, cb.from_user, n*100, f"Подарок {icon} для {uid}", app.currency)
                    observe(db, uid, "star_gift")
                    await safe_send(cb.bot, app.owner_id, f"🎁 Заявка №{wid} · {icon} за {n} {unit}\n"
                                    f"Получатель: {stars.recipient(uid, cb.from_user.username)}", reply_markup=wd_kb(wid))
                    from child.rs28 import queue_line
                    view = (f"Заявка №{wid} передана владельцу.\n" + queue_line(db, wid),
                            ikb([btn("Мои заявки", "wh:list:mine:0")], nav()))
                case _:
                    raise ValueError("Откройте /menu")
        except ValueError as exc:
            return await cb.answer(str(exc)[:160], show_alert=True)
        await cb.answer()
        await show(cb, *view)
    return r
