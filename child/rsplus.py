"""RefStars campaigns, purchases and games. Each child uses its own SQLite ledger."""

import html
import re
import secrets
import time

from aiogram import BaseMiddleware, F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, LabeledPrice, Message, PreCheckoutQuery

from child.inline_nav import entry
from child.money import fmt, to_minor
from child.refstars import challenge, consume, nav, require
from child.ui import btn, copy_btn, ikb, show
from child.withdrawals import is_owner
from child.workspace import private_chat

GAMES, BOOST = "🎮 Игры", "🚀 Буст"
BACK = [btn("← Игры", "rp:games")]
ADMIN = [btn("← Панель", "adm:main")]
MOVES = ("✊ Камень", "✋ Бумага", "✌️ Ножницы")
DAY = 86400


def now():
    return int(time.time())


def prepare(db):
    with db.lock:
        db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS rp_orders(payload TEXT PRIMARY KEY,uid INTEGER,price INTEGER,created INTEGER,
          checkout TEXT,charge TEXT UNIQUE,paid INTEGER,expires INTEGER,refunded INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS rp_by_user ON rp_orders(uid,expires);
        CREATE TABLE IF NOT EXISTS rp_tags(tag TEXT PRIMARY KEY,active INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS rp_sources(uid INTEGER PRIMARY KEY,tag TEXT,first_visit INTEGER,fresh INTEGER);
        CREATE INDEX IF NOT EXISTS rp_tag ON rp_sources(tag);
        CREATE TABLE IF NOT EXISTS rp_draw(id INTEGER PRIMARY KEY,price INTEGER,winner INTEGER,prize INTEGER);
        CREATE UNIQUE INDEX IF NOT EXISTS rp_open ON rp_draw((1)) WHERE winner IS NULL;
        CREATE TABLE IF NOT EXISTS rp_tickets(draw INTEGER,uid INTEGER,qty INTEGER,PRIMARY KEY(draw,uid));
        CREATE TABLE IF NOT EXISTS rp_matches(id TEXT PRIMARY KEY,a INTEGER,b INTEGER,bet INTEGER,
          expires INTEGER,first INTEGER,second INTEGER,outcome INTEGER);
        """)


def start_user(app, u, args, private):
    db = app.db
    ref = int(args[1:]) if re.fullmatch("r[0-9]{1,18}", args) else None
    with db.tx():
        fresh = db.upsert_user(u.id, u.username, u.full_name, ref)
        if private and not u.is_bot:
            from child.rs27 import register
            register(db, u.id, fresh, args)
        if private and args.startswith("utm_") and not u.is_bot:
            db.exec(
                "INSERT OR IGNORE INTO rp_sources SELECT ?,tag,?,? FROM rp_tags WHERE tag=? AND active=1",
                u.id,
                now(),
                int(fresh),
                args[4:],
            )
        return fresh


def until(db, uid):
    return db.scalar("SELECT MAX(expires) FROM rp_orders WHERE uid=? AND refunded=0", uid) or 0


def boosted(db, uid):
    return until(db, uid) > now()


def ref_bonus(db, uid, amount):
    return amount * 2 if uid and boosted(db, uid) else amount


def status(db, uid):
    end = until(db, uid)
    if end <= now():
        return "🚀 Буст не активен"
    return "🚀 Буст до " + time.strftime("%d.%m.%Y %H:%M UTC", time.gmtime(end))


def checkout(app, q):
    db, uid = app.db, q.from_user.id
    with db.tx():
        row = db.one("SELECT * FROM rp_orders WHERE payload=? AND uid=?", q.invoice_payload, uid)
        if not (
            row
            and not row["charge"]
            and q.currency == "XTR"
            and not db.is_banned(uid)
            and row["price"] == q.total_amount == app.s.get("boost_price")
            and row["created"] > now() - 900
            and not boosted(db, uid)
            and row["checkout"] in (None, q.id)
        ):
            return False
        if db.scalar(
            "SELECT 1 FROM rp_orders WHERE uid=? AND checkout IS NOT NULL AND payload<>? AND charge IS NULL AND created>?",
            uid,
            q.invoice_payload,
            now() - 900,
        ):
            return False
        db.exec("UPDATE rp_orders SET checkout=? WHERE payload=?", q.id, q.invoice_payload)
        return True


def credit(db, uid, pay):
    with db.tx():
        row = db.one("SELECT * FROM rp_orders WHERE uid=? AND payload=? AND checkout IS NOT NULL", uid, pay.invoice_payload)
        if not (row and pay.currency == "XTR" and row["price"] == pay.total_amount and pay.telegram_payment_charge_id):
            return False
        if row["charge"]:
            return row["charge"] == pay.telegram_payment_charge_id and not row["refunded"]
        end = max(now(), until(db, uid)) + 15 * DAY
        return bool(
            db.exec(
                "UPDATE OR IGNORE rp_orders SET charge=?,paid=?,expires=? WHERE payload=?",
                pay.telegram_payment_charge_id,
                now(),
                end,
                pay.invoice_payload,
            ).rowcount
        )


class PaymentEvents(BaseMiddleware):
    def __init__(self, app):
        self.app = app

    async def __call__(self, handler, event, data):
        db = self.app.db
        if event.refunded_payment:
            p = event.refunded_payment
            db.exec(
                "UPDATE rp_orders SET refunded=1 WHERE charge=? AND payload=? AND price=? AND ?='XTR'",
                p.telegram_payment_charge_id,
                p.invoice_payload,
                p.total_amount,
                p.currency,
            )
            return
        if event.successful_payment:
            uid = event.from_user.id
            if credit(db, uid, event.successful_payment):
                return await event.answer(status(db, uid))
            return await event.answer("Нужна сверка платежа. Отправьте /paysupport.")
        if event.text == "/paysupport" and event.chat.type == "private":
            return await event.answer(
                f'По вопросам оплаты обратитесь к <a href="tg://user?id={self.app.owner_id}">'
                "владельцу</a>. Приложите чек Telegram."
            )
        return await handler(event, data)


def draw_screen(app, uid, admin=False):
    db = app.db
    row = db.one("SELECT * FROM rp_draw ORDER BY id DESC LIMIT 1")
    rows = []
    text = "🎰 <b>Лотерея</b>\n\n"
    if not row or row["winner"] is not None:
        text += "Сейчас нет открытых розыгрышей."
        if row and row["winner"]:
            text += f"\nРозыгрыш №{row['id']} · приз {fmt(row['prize'])}."
            if row["winner"] == uid:
                text += " Вы выиграли!"
        if admin:
            rows.append([btn("Открыть розыгрыш", "rp:new")])
    else:
        n = row["id"]
        total = db.scalar("SELECT SUM(qty) FROM rp_tickets WHERE draw=?", n) or 0
        mine = db.scalar("SELECT qty FROM rp_tickets WHERE draw=? AND uid=?", n, uid) or 0
        text += (
            f"№{n} · билет {fmt(row['price'])} {html.escape(app.currency)}\nКуплено {total} · ваших {mine}\n"
            f"Приз сейчас · {fmt(total * row['price'] * 3 // 5)}\n\nОдин билет — один шанс. Победитель получит "
            "60% банка с округлением вниз до сотых. Остальные 40% не разыгрываются. Итоги подводит владелец."
        )
        if admin:
            rows.append([btn("Подвести итоги" if total else "Закрыть без билетов", f"rp:finish:{n}")])
        else:
            rows.append([btn("Купить билет", f"rp:ticket:{n}")])
    return text, ikb(*rows, ADMIN if admin else BACK)


def finish(db, n):
    with db.tx():
        row = db.one("SELECT price FROM rp_draw WHERE id=? AND winner IS NULL", n)
        require(row)
        total = db.scalar("SELECT SUM(qty) FROM rp_tickets WHERE draw=?", n) or 0
        pick = secrets.randbelow(total) if total else 0
        winner = 0
        for ticket in db.all("SELECT * FROM rp_tickets WHERE draw=? ORDER BY uid", n):
            pick -= ticket["qty"]
            if pick < 0:
                winner = ticket["uid"]
                break
        prize = total * row["price"] * 3 // 5
        if winner:
            db.add_balance(winner, prize)
        db.exec("UPDATE rp_draw SET winner=?,prize=? WHERE id=?", winner, prize, n)
        return winner, prize


def move(app, uid, key, choice):
    db = app.db
    with db.tx():
        row = db.one("SELECT * FROM rp_matches WHERE id=? AND outcome IS NULL AND expires>?", key, now())
        require(row and uid in (row["a"], row["b"]) and choice in range(3))
        a, b, bet = row["a"], row["b"], row["bet"]
        require(not db.is_banned(a) and not db.is_banned(b) and bet <= to_minor(app.s["duel_limit"]))
        require(db.user(uid)["balance"] >= bet, "Недостаточно средств.")
        column = "first" if uid == a else "second"
        require(row[column] is None)
        db.exec(f"UPDATE rp_matches SET {column}=? WHERE id=?", choice, key)
        if uid == a:
            return None
        require(row["first"] is not None)
        x = row["first"]
        winner = 0 if x == choice else a if (x - choice) % 3 == 1 else b
        if bet:
            require(db.try_spend(a, bet) and db.try_spend(b, bet), "Недостаточно средств для дуэли.")
            if winner:
                db.add_balance(winner, bet * 2)
            else:
                db.add_balance(a, bet)
                db.add_balance(b, bet)
        db.exec("UPDATE rp_matches SET outcome=? WHERE id=?", winner, key)
        return f"{MOVES[x]} против {MOVES[choice]}\n" + (f"Победил игрок {winner} · банк {fmt(2 * bet)}" if winner else "Ничья")


def campaign(db, page):
    count = db.scalar("SELECT COUNT(*) FROM rp_tags")
    page = min(page, max(0, (count - 1) // 6))
    items = db.all(
        "SELECT t.*,COUNT(s.uid) hits,COALESCE(SUM(s.fresh),0) fresh FROM rp_tags t LEFT JOIN rp_sources s "
        "ON s.tag=t.tag GROUP BY t.tag ORDER BY t.rowid DESC LIMIT 6 OFFSET ?",
        page * 6,
    )
    rows = [[btn("Создать метку", "rp:add")]]
    for t in items:
        mark = "🟢" if t["active"] else "⏸"
        rows.append([btn(f"{mark} {t['tag']} · {t['hits']} / {t['fresh']}", f"rp:tag:{t['tag']}:{page}")])
    pages = [btn(label, f"rp:utm:{p}") for p, label in ((page - 1, "←"), (page + 1, "→")) if 0 <= p * 6 < count]
    if pages:
        rows.append(pages)
    return "🔗 <b>UTM</b> · уникальные запуски / новые игроки\nУчитывается первый переход по активной метке.", ikb(*rows, ADMIN)


class Input(StatesGroup):
    tag = State()
    price = State()
    opponent = State()


def games(app):
    title = html.escape(app.s["arena_title"][:80])
    intro = html.escape(app.s["arena_intro"][:600])
    return (f"🎮 <b>{title}</b>\n{intro}", ikb([btn("✊ Дуэль", "rp:duel"), btn("🎰 Лотерея", "rp:draw")], nav()))


def choices(key):
    return ikb(*[[btn(label, f"rp:move:{key}:{i}")] for i, label in enumerate(MOVES)], [btn("Отменить", f"rp:cancel:{key}")])


def boost_view(app, uid):
    price = app.s["boost_price"]
    text = (
        f"{status(app.db, uid)}\n\n15 дней · ×2 за друзей · ×2,5 за кликер с округлением вниз до сотых. "
        "Действует на включённые награды. Разовая оплата настоящими Telegram Stars.\n/paysupport — помощь."
    )
    rows = []
    if not boosted(app.db, uid):
        if 1 <= price <= 10000:
            rows.append([btn(f"Купить за {price} ⭐", "rp:pay")])
        else:
            text += "\nПродажи выключены."
    return text, ikb(*rows, nav())


def router(app):
    from child.core import safe_send

    db, r = app.db, Router(name="refstars-plus")

    @r.pre_checkout_query()
    async def pre(q: PreCheckoutQuery):
        ok = checkout(app, q)
        await q.answer(ok=ok, error_message=None if ok else "Счёт устарел. Откройте раздел «Буст».")

    @entry(r, BOOST)
    @r.message(F.text == BOOST, StateFilter(None))
    async def open_boost(message: Message):
        if message.chat.type == "private":
            await show(message, *boost_view(app, message.from_user.id))

    @entry(r, GAMES)
    @r.message(F.text == GAMES, StateFilter(None))
    async def open_games(message: Message):
        if message.chat.type == "private":
            await show(message, *games(app))

    @r.message(StateFilter(Input.tag, Input.price, Input.opponent), F.text)
    async def form(message: Message, state: FSMContext):
        uid, text = message.from_user.id, message.text.strip()
        current = await state.get_state()
        if not private_chat(message.chat.type, message.chat.id, uid):
            return
        try:
            require(current == Input.opponent.state or is_owner(app, uid), "Только владелец.")
            if current == Input.tag.state:
                require(re.fullmatch("[a-zA-Z0-9_-]{1,32}", text), "Используйте латиницу, цифры, дефис или подчёркивание.")
                require(db.exec("INSERT OR IGNORE INTO rp_tags(tag) VALUES(?)", text).rowcount, "Метка уже существует.")
                view = campaign(db, 0)
            elif current == Input.price.state:
                require(re.fullmatch("[1-9][0-9]{0,5}", text), "Цена от 1 до 999999.")
                require(
                    db.exec("INSERT OR IGNORE INTO rp_draw(price) VALUES(?)", int(text) * 100).rowcount, "Розыгрыш уже открыт."
                )
                view = draw_screen(app, uid, True)
            else:
                args = text.split()
                require(len(args) == 2 and re.fullmatch("[0-9]{1,6}([.,][0-9]{1,2})?", args[1]), "Пример — @player 0")
                who = args[0]
                if re.fullmatch("[0-9]{1,18}", who):
                    other = db.user(int(who))
                else:
                    other = db.one("SELECT * FROM users WHERE lower(username)=lower(?) ORDER BY id LIMIT 1", who.lstrip("@"))
                require(other and other["id"] != uid and not other["banned"], "Выберите другого участника бота.")
                bet = to_minor(args[1].replace(",", "."))
                require(
                    0 <= bet <= to_minor(app.s["duel_limit"]) and db.user(uid)["balance"] >= bet,
                    "Проверьте баланс и лимит ставки.",
                )
                key = secrets.token_hex(8)
                db.exec("INSERT INTO rp_matches(id,a,b,bet,expires) VALUES(?,?,?,?,?)", key, uid, other["id"], bet, now() + 300)
                name = html.escape(other["full_name"][:40])
                view = (
                    f"Соперник · {name} ({other['id']})\nСтавка каждого · {fmt(bet)} {html.escape(app.currency)}\n"
                    "Ваш выбор отправит вызов на 5 минут. Списание только при ответном ходе.",
                    choices(key),
                )
            await state.clear()
            await show(message, *view)
        except ValueError as exc:
            await message.answer(html.escape(str(exc)) + "\n/cancel — отмена")

    @r.callback_query(F.data.startswith("rp:"))
    async def action(cb: CallbackQuery, state: FSMContext):
        uid, args = cb.from_user.id, cb.data.split(":")[1:]
        try:
            require(private_chat(cb.message.chat.type, cb.message.chat.id, uid) and db.user(uid))
            if args[0] in ("new", "manage", "finish", "end", "utm", "add", "tag", "toggle", "admin"):
                require(is_owner(app, uid), "Только владелец.")
            current = await state.get_state()
            if current:
                require(current in (Input.tag.state, Input.price.state, Input.opponent.state), "Сначала отправьте /cancel.")
                await state.clear()
            match args:
                case ["admin"]:
                    qty = db.scalar("SELECT COUNT(*) FROM rp_orders WHERE expires>? AND refunded=0", now())
                    view = (
                        f"🚀 Активных бустов · {qty}\nЦена в настройках — {app.s['boost_price']} XTR. "
                        "Укажите 599 для базового тарифа или 0 для отключения. Допустимо до 10000 XTR.",
                        ikb([btn("Настроить цену", "set:boost_price")], ADMIN),
                    )
                case ["pay"]:
                    price = app.s["boost_price"]
                    require(1 <= price <= 10000 and not boosted(db, uid))
                    payload = "rs-" + secrets.token_hex(16)
                    db.exec("INSERT INTO rp_orders(payload,uid,price,created) VALUES(?,?,?,?)", payload, uid, price, now())
                    await cb.answer()
                    return await cb.bot.send_invoice(
                        chat_id=uid,
                        title="RefStars · 15 дней",
                        description="Награды за приглашения ×2, за кликер ×2,5. Только для включённых наград.",
                        payload=payload,
                        currency="XTR",
                        provider_token="",
                        start_parameter="refstars",
                        prices=[LabeledPrice(label="Буст", amount=price)],
                    )
                case ["games"]:
                    view = games(app)
                case ["utm", p] if p.isdigit():
                    view = campaign(db, int(p))
                case ["add"]:
                    await state.set_state(Input.tag)
                    view = "Введите метку до 32 символов, например ads_july.", ikb([btn("Отмена", "rp:utm:0")])
                case [op, tag, page] if op in ("toggle", "tag") and page.isdigit():
                    if op == "toggle":
                        db.exec("UPDATE rp_tags SET active=1-active WHERE tag=?", tag)
                    t = db.one("SELECT * FROM rp_tags WHERE tag=?", tag)
                    require(t)
                    url = f"https://t.me/{app.username}?start=utm_{tag}"
                    label = "Приостановить" if t["active"] else "Возобновить"
                    view = (
                        f"🔗 {url}",
                        ikb(
                            [copy_btn("Копировать", url)],
                            [btn(label, f"rp:toggle:{tag}:{page}")],
                            [btn("← Метки", f"rp:utm:{page}")],
                        ),
                    )
                case ["manage" | "draw"]:
                    db.exec("DELETE FROM rs_action WHERE uid=? AND kind='ticket'", uid)
                    view = draw_screen(app, uid, args[0] == "manage")
                case ["new"]:
                    await state.set_state(Input.price)
                    view = "Введите цену билета целым числом. Приз составит 60% банка.", ikb([btn("Отмена", "rp:manage")])
                case ["finish", n] if n.isdigit():
                    view = f"Завершить розыгрыш №{n}?", ikb([btn("Да", f"rp:end:{n}"), btn("Назад", "rp:manage")])
                case ["end", n] if n.isdigit():
                    winner, prize = finish(db, int(n))
                    if winner:
                        await safe_send(cb.bot, winner, f"🎉 Вы выиграли в розыгрыше №{n}! Начислено {fmt(prize)}.")
                    view = (
                        f"Итоги №{n} · победитель {winner}, приз {fmt(prize)}" if winner else "Розыгрыш закрыт.",
                        ikb([btn("К лотерее", "rp:manage")]),
                    )
                case ["ticket", n] if n.isdigit():
                    price = db.scalar("SELECT price FROM rp_draw WHERE id=? AND winner IS NULL", n)
                    require(price)
                    token = challenge(db, uid, "ticket", n)
                    view = (
                        f"Купить 1 билет за {fmt(price)} {html.escape(app.currency)}? Приз — 60% банка.",
                        ikb([btn("Купить", f"rp:buy:{token}"), btn("Отмена", "rp:draw")]),
                    )
                case ["buy", token]:
                    with db.tx():
                        n = consume(db, uid, "ticket", token)
                        price = db.scalar("SELECT price FROM rp_draw WHERE id=? AND winner IS NULL", n)
                        require(price)
                        require(db.try_spend(uid, price), "Недостаточно средств.")
                        db.exec("INSERT INTO rp_tickets VALUES(?,?,1) ON CONFLICT(draw,uid) DO UPDATE SET qty=qty+1", n, uid)
                    view = draw_screen(app, uid)
                case ["duel"]:
                    await state.set_state(Input.opponent)
                    view = (
                        f"Отправьте ID или @имя и ставку от 0 до {app.s['duel_limit']}. Пример — @player 0.\n"
                        "Камень, ножницы, бумага. Победитель получает банк, при ничьей ставки возвращаются.",
                        ikb(BACK),
                    )
                case ["cancel", key]:
                    require(
                        db.exec(
                            "UPDATE rp_matches SET outcome=-1 WHERE id=? AND outcome IS NULL AND (a=? OR b=?)", key, uid, uid
                        ).rowcount
                    )
                    view = "Дуэль отменена без списания.", ikb(BACK)
                case ["move", key, choice] if choice in ("0", "1", "2"):
                    result = move(app, uid, key, int(choice))
                    row = db.one("SELECT * FROM rp_matches WHERE id=?", key)
                    if result:
                        await safe_send(cb.bot, row["a"], result)
                        view = result, ikb(BACK)
                    else:
                        sent = await safe_send(
                            cb.bot,
                            row["b"],
                            f"✊ Дуэль от игрока {uid} · ставка каждого "
                            f"{fmt(row['bet'])} {html.escape(app.currency)}. Ваш ход подтверждает ставку. "
                            "Победитель получает банк, при ничьей возврат. На ответ 5 минут.",
                            reply_markup=choices(key),
                        )
                        view = (
                            "Вызов отправлен." if sent else "Сопернику недоступны сообщения.",
                            ikb([btn("Отменить вызов", f"rp:cancel:{key}")], BACK),
                        )
                case _:
                    raise ValueError("Откройте /menu")
        except ValueError as exc:
            return await cb.answer(str(exc)[:160], show_alert=True)
        await cb.answer()
        await show(cb, *view)

    return r
