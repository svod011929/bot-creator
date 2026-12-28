"""GRAM Arena for Creator. Private wallet, public practice tables."""
import html
import json
import re
import secrets
import sqlite3
import time

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from child import gram_game as game
from child.db import fmt
from child.files import read_config
from child.gram_game import GAMES, check, player
from child.inline_nav import entry, menu_callback
from child.templates import Setting, TemplateInfo
from child.ui import btn, grid, ikb, screen, show, url_btn
from child.withdrawals import is_owner
from child.workspace import bounded, private_chat, referral_link

INFO = TemplateInfo("gram", "GRAM Арена", "🎮", "PRICE_GRAM",
                    "Восемь игр, кланы и дуэли. Тренировочные очки отделены от GRAM.",
                    [Setting("tgrass_task_reward", "TGrass · награда (0 — выкл.)", 0, "float"),
        Setting("tgrass_task_budget", "TGrass · общий бюджет", 0, "float"),
        Setting("welcome", "Приветствие", "Выберите игру или соберите команду друзей."),
                     Setting("daily_bonus", "Бонус за сутки · очки", 2500, "int"),
                     Setting("friend_bonus", "За приглашение · очки", 2500, "int"),
                     Setting("min_bet", "Минимум ставки", 10, "int"),
                     Setting("max_bet", "Максимум ставки (до 100000)", 100000, "int"),
                     Setting("required_channel", "Канал", "", "channel"), Setting("channel_url", "Ссылка", "")],
                    capabilities=("gram", "clans", "duels"))
ADMIN_BUTTONS = [("📋 Задания", "adm:tasks"), ("🎟 Промокоды", "gr:codes"), ("📊 Арена", "gr:stats")]
PLAY, BONUS, CLAN, TOP, PROMO, BANK, HELP, FRIEND = (
    "🎮 Игры", "🎁 Бонус", "🏰 Кланы", "🏆 Рейтинг", "🎟 Промокод", "💳 Кошелёк", "📋 Правила", "👥 Пригласить")
HOME = menu_callback("🏠 Главная")
prepare_db = game.prepare_db


def menu_rows(app):
    return [[PLAY, BANK], [BONUS, PROMO], [CLAN, TOP], [FRIEND, HELP]]


def on_access_confirmed(app, uid):
    db = app.db
    with db.tx():
        p = player(db, uid)
        ref = db.user(uid)["referrer_id"]
        if ref and ref != uid and not p["invited"] and db.user(ref):
            player(db, ref)
            game.change(db, ref, min(100000, app.s["friend_bonus"])*100, False)
            db.exec("UPDATE gram_players SET invited=1 WHERE uid=?", uid)


def dashboard(app):
    db = app.db
    return screen("🎮 Панель владельца · GRAM",
                  f"Пользователей: <b>{db.scalar('SELECT COUNT(*) FROM users')}</b>",
                  f"Партий: {db.scalar('SELECT COUNT(*) FROM gram_log')}",
                  f"Кланов: {db.scalar('SELECT COUNT(*) FROM gram_clans')}",
                  "Бонусы, промокоды и приглашения дают только тренировочные очки.",
                  "Магазин и выплаты LavePay настраиваются в Creator.")


async def lobby(message, app, uid, profile=False):
    p = player(app.db, uid)
    lines = [f"🟣 Тренировка · <b>{fmt(p['demo'])}</b> очков",
             f"💳 Кошелёк · <b>{fmt(app.db.user(uid)['balance'])} GRAM</b>",
             f"Партий: {p['games']}  ·  Побед: {p['wins']}"]
    if profile:
        lines += [f"ID: <code>{uid}</code> · приглашено: {app.db.referrals(uid)}"]
    else:
        lines += ["", html.escape(bounded(app.s["welcome"], 1300)), "В группе: /gram или /duel 10"]
    kb = app.menu(uid)
    if profile:
        kb.inline_keyboard.insert(0, [btn("📜 Мои заявки", "wh:list:mine:0")])
    await message.answer(screen("👤 Профиль" if profile else "🎮 GRAM Арена · Главная", *lines)+app.footer(), reply_markup=kb)


def game_list(uid, private, live=False):
    buttons = [btn(name, f"gr:pick:{uid}:{key}:{int(live)}") for key, name in GAMES.items()]
    rows = grid(buttons, 2)
    if private:
        rows.append([btn("🏠 Главная", HOME)])
    return screen("🎮 Игры · " + ("GRAM" if live else "тренировка"),
                  "Выберите игру. Перед началом вы увидите сумму и подтвердите ставку."), ikb(*rows)


def table(uid, token, d):
    g, steps = d["game"], d["steps"]
    unit = "GRAM" if d["real"] else "очк."
    lines = [f"Ставка: <b>{fmt(d['stake'])} {unit}</b>"]
    rows = []

    def step(label, action):
        return btn(label, f"gr:move:{token}:{action}")

    if not token:
        lines += [d.get("result", "Готово"), f"Возврат со ставкой: {fmt(d['prize'])} {unit}",
                  f"Итог: <b>{fmt(d['prize']-d['stake'])} {unit}</b>"]
    elif not d["started"]:
        lines.append("Ставка списывается при старте. Можно потерять всю сумму.")
        rows.append([step("Начать за " + fmt(d["stake"]) + " " + unit, "start")])
    elif g == "cards":
        lines.append(f"Ваши карты: {d['cards']} · {game.hand(d['cards'])}\nДилер: {d['dealer'][0]} ?")
        rows.append([step("Ещё карту", "hit"), step("Стоп", "stand")])
    elif g == "coin":
        rows.append([step("Орёл", "heads"), step("Решка", "tails")])
    elif g == "wheel":
        rows.append([step("🔴 ×2", "red"), step("⚫ ×2", "black"), step("🟢 ×14", "zero")])
    elif g == "mines":
        lines.append(f"Открыто {len(steps)}/7 · две мины")
        rows += grid([step("💎" if k in steps else "▫️", str(k)) for k in range(9)], 3)
    elif g == "tower":
        lines.append(f"Этаж {len(steps)+1}/8 · одна ловушка")
        rows.append([step(f"Дверь {k+1}", str(k)) for k in range(3)])
    else:
        rows.append([step("📈 Следующий шаг", "0")])
    if token and steps:
        rows.append([step(f"Забрать {fmt(d['prize'])} {unit}", "take")])
    if not token or not d["started"]:
        rows.append([btn("← Игры", f"gr:games:{uid}")])
    return screen(GAMES[g], *lines), ikb(*rows)


def wallet(app, uid):
    db = app.db
    rows = []
    lines = [f"Доступно: <b>{fmt(db.user(uid)['balance'])} GRAM</b>", "100 GRAM = 1 USDT · счёт выставляется в USDT.",
             "Тренировочные очки нельзя обменять или вывести."]
    if game.enabled(app, uid):
        lines.append("Пополнение через магазин владельца. Сумма и комиссии указаны в LavePay.")
        rows += [[btn(f"+{n} GRAM", f"gr:deposit:{n}") for n in (100, 500, 1000)],
                 [btn("🎮 Играть на GRAM", "gr:live")]]
    else:
        lines.append("Пополнение и игры на GRAM недоступны для этого аккаунта.")
    order = db.one("SELECT * FROM gram_deposits WHERE uid=? ORDER BY ts DESC,rowid DESC LIMIT 1", uid)
    if order:
        labels = {"new": "готовится", "pending": "ожидает оплаты", "paid": "зачислено", "closed": "закрыт",
                  "review": "нужна сверка у владельца"}
        lines.append(f"Счёт {order['ref'][-8:]} · {order['cents']} GRAM · {labels[order['status']]}")
        if order["status"] == "pending" and order["url"]:
            rows.append([url_btn("Оплатить в LavePay", order["url"])])
    rows += [[btn("🔄 Обновить", "gr:wallet"), btn("💸 Вывод", menu_callback("💸 Вывод"))],
             [btn("📜 Мои заявки", "wh:list:mine:0"), btn("🏠 Главная", HOME)]]
    return screen("💳 Кошелёк", *lines), ikb(*rows)


def social(app, uid, action):
    db = app.db
    p = player(db, uid)
    rows = []
    if action == "clan":
        if p["clan"]:
            name = db.scalar("SELECT name FROM gram_clans WHERE id=?", p["clan"])
            lines = [html.escape(name), f"Код вступления: <code>{p['clan']}</code>"]
            members = db.all("SELECT u.full_name,p.wins FROM gram_players p JOIN users u ON u.id=p.uid "
                             "WHERE clan=? ORDER BY wins DESC LIMIT 10", p["clan"])
            lines += [f"{html.escape(x[0][:30])} · {x[1]} побед" for x in members]
            rows.append([btn("Выйти из клана", "gr:leave")])
        else:
            lines = ["Создать: /clan Название", "Вступить по коду: /join 123"]
        lines.append("\n<b>Кланы по победам</b>")
        lines += [f"{html.escape(x[0])} · {x[1]}" for x in db.all(
            "SELECT c.name,SUM(p.wins) FROM gram_clans c JOIN gram_players p ON p.clan=c.id "
            "GROUP BY c.id ORDER BY 2 DESC LIMIT 5")]
    elif action == "top":
        lines = [f"{i}. {html.escape(x[0][:28])} · {x[1]} побед" for i, x in enumerate(db.all(
            "SELECT u.full_name,p.wins FROM gram_players p JOIN users u ON u.id=p.uid WHERE u.banned=0 "
            "ORDER BY p.wins DESC,p.uid LIMIT 10"), 1)]
    elif action == "invite":
        link = referral_link(app.username, uid)
        lines = [f"За нового друга: {min(100000,app.s['friend_bonus'])} тренировочных очков.",
                 f"<code>{link}</code>" if link else "Ссылка пока недоступна."]
    elif action == "promo":
        lines = ["Отправьте /promo КОД. Один код можно применить один раз."]
    else:
        lines = ["В личке /gram открывает тренировку. Игра на GRAM доступна отдельно через кошелёк.",
                 "В группе /gram открывает стол, /duel 10 вызывает соперника на кубиках за 10 очков.",
                 "Мины, Башня и Краш: заберите выигрыш до проигрыша. Краш пошаговый.",
                 "21: T — десятка, J Q K — по 10, A — 1 или 11. Дилер берёт до 17.",
                 "Монетка и кубик ×1,9. Ничья возвращает ставку. Рулетка: цвет ×2, ноль ×14.",
                 "Слоты: пара ×1,5, три одинаковых ×8, три 💎 ×20. Множители включают ставку."]
    rows.append([btn("🏠 Главная", HOME)])
    return screen({"clan": CLAN, "top": TOP, "promo": PROMO, "invite": FRIEND}.get(action, HELP), *lines), ikb(*rows)


def build_router(app):
    r = Router(name="gram")
    db = app.db

    async def open_games(message):
        uid = message.from_user.id
        if not db.user(uid):
            return await message.answer("Сначала откройте бота лично и нажмите /start.")
        row = db.one("SELECT * FROM gram_rounds WHERE uid=?", uid)
        if row and json.loads(row["data"])["started"]:
            if row["chat"] != message.chat.id:
                return await message.answer("Завершите партию в исходном чате через /gram.")
            return await show(message, *table(uid, row["token"], json.loads(row["data"])))
        await show(message, *game_list(uid, message.chat.type == "private"))

    r.message.register(open_games, Command("gram"))
    entry(r, PLAY)(open_games)

    def bind(label, action):
        async def open_page(message):
            uid = message.from_user.id
            if not private_chat(message.chat.type, message.chat.id, uid) or not db.user(uid):
                return
            if action == "wallet":
                return await show(message, *wallet(app, uid))
            if action == "bonus":
                with db.tx():
                    p = player(db, uid)
                    now = int(time.time())
                    left = p["bonus"] + 86400 - now
                    n = min(100000, app.s["daily_bonus"])
                    if left <= 0:
                        game.change(db, uid, n * 100, False)
                        db.exec("UPDATE gram_players SET bonus=? WHERE uid=?", now, uid)
                text = f"Ещё {(left+59)//60} мин." if left > 0 else f"+{n} тренировочных очков."
                return await show(message, text, ikb([btn(PLAY, menu_callback(PLAY)), btn("🏠 Главная", HOME)]))
            await show(message, *social(app, uid, action))
        entry(r, label)(open_page)
        r.message.register(open_page, F.text == label)

    for label, action in [(BANK, "wallet"), (BONUS, "bonus"), (TOP, "top"), (PROMO, "promo"), (CLAN, "clan"),
                          (HELP, "help"), (FRIEND, "invite")]:
        bind(label, action)

    @r.message(Command("clan", "join", "promo", "newpromo", "stopcode", "duel"))
    async def command(message: Message, command):
        uid, chat = message.from_user.id, message.chat.id
        action, raw = command.command, (command.args or "").strip()
        try:
            check(db.user(uid), "Сначала нажмите /start в личном чате.")
            check(action == "duel" or private_chat(message.chat.type, chat, uid), "Откройте личный чат.")
            with db.tx():
                p = player(db, uid)
                if action == "duel":
                    check(message.chat.type in ("group", "supergroup"), "Вызовите соперника в группе: /duel 10")
                    check(re.fullmatch("[0-9]{1,6}", raw), "Пример: /duel 10")
                    stake = int(raw)
                    check(0 < stake <= 100000 and app.s["min_bet"] <= stake <= app.s["max_bet"]
                          and p["demo"] >= stake*100, "Проверьте лимиты и остаток очков.")
                    token = secrets.token_hex(8)
                    db.exec("INSERT OR REPLACE INTO gram_duels VALUES(?,?,?,?,?)", uid, chat, token, stake*100,
                            int(time.time())+300)
                    text = f"🎲 {html.escape(message.from_user.full_name)} вызывает на дуэль · 5 минут"
                elif action in ("clan", "join"):
                    check(not p["clan"], "Сначала выйдите из клана.")
                    if action == "clan":
                        check(3 <= len(raw) <= 30 and raw.isprintable(), "Название: 3–30 символов.")
                        cid = db.exec("INSERT INTO gram_clans(name,owner) VALUES(?,?)", raw, uid).lastrowid
                    else:
                        check(re.fullmatch("[0-9]{1,16}", raw) and db.scalar("SELECT 1 FROM gram_clans WHERE id=?", int(raw)),
                              "Клан не найден.")
                        cid = int(raw)
                    db.exec("UPDATE gram_players SET clan=? WHERE uid=?", cid, uid)
                    text = f"Вы в клане №{cid}. Поделиться: /join {cid}"
                elif action == "promo":
                    code = raw.upper()
                    row = db.one("SELECT * FROM gram_codes WHERE code=? AND left_n>0", code)
                    check(row, "Код не найден или исчерпан.")
                    db.exec("INSERT INTO gram_used VALUES(?,?)", code, uid)
                    db.exec("UPDATE gram_codes SET left_n=left_n-1 WHERE code=?", code)
                    game.change(db, uid, row["amount"], False)
                    text = f"Начислено {fmt(row['amount'])} тренировочных очков."
                else:
                    check(is_owner(app, uid), "Только владелец.")
                    if action == "stopcode":
                        db.exec("UPDATE gram_codes SET left_n=0 WHERE code=?", raw.upper())
                        text = "Код отключён."
                    else:
                        parts = raw.upper().split()
                        check(len(parts) == 3 and re.fullmatch("[A-Z0-9_]{3,24}", parts[0]) and
                              all(re.fullmatch("[1-9][0-9]{0,5}", v) for v in parts[1:]), "/newpromo START 100 20")
                        db.exec("INSERT INTO gram_codes VALUES(?,?,?)", parts[0], int(parts[1])*100, int(parts[2]))
                        text = "Код создан."
            kb = ikb([btn(f"Принять · {stake} очков", f"gr:duel:{token}")]) if action == "duel" else app.menu(uid)
            await message.answer(text, reply_markup=kb)
        except ValueError as exc:
            await message.answer(html.escape(str(exc)))
        except sqlite3.IntegrityError:
            await message.answer("Название занято или код уже использован.")

    @r.callback_query(F.data.startswith("gr:"))
    async def click(cb: CallbackQuery, state: FSMContext):
        uid, chat = cb.from_user.id, cb.message.chat.id
        private = private_chat(cb.message.chat.type, chat, uid)
        args = cb.data.split(":")[1:]
        try:
            check(not await state.get_state(), "Завершите ввод или отправьте /cancel.")
            check(db.user(uid), "Нажмите /start в личном чате.")
            match args:
                case ["move", token, action]:
                    view = table(uid, *game.move(app, uid, chat, token, action))
                case ["duel", token] if not private:
                    view = (game.duel(db, chat, uid, token), None)
                case ["games", who] if who == str(uid):
                    view = game_list(uid, private)
                case ["live"] if private:
                    check(game.enabled(app, uid), "Денежный режим выключен.")
                    view = game_list(uid, private, True)
                case ["pick", who, key, mode] if who == str(uid) and key in GAMES:
                    check(mode == "0" or (mode == "1" and private and game.enabled(app, uid)))
                    low, high = max(1, app.s["min_bet"]), min(100000, app.s["max_bet"])
                    check(low <= high, "Владелец должен проверить лимиты.")
                    amounts = sorted({n for n in [low, 10, 25, 50, 100, 500, 1000] if low <= n <= high})
                    unit = "GRAM" if mode == "1" else "очков"
                    buttons = [btn(str(n), f"gr:bet:{uid}:{key}:{mode}:{n}") for n in amounts]
                    view = screen(GAMES[key], f"Ставка · {unit}"), ikb(*grid(buttons, 3), [btn("← Игры", f"gr:games:{uid}")])
                case ["bet", who, key, mode, amount] if who == str(uid) and mode in ("0", "1") and amount.isdecimal():
                    view = table(uid, *game.offer(app, uid, chat, key, int(amount), mode == "1"))
                case ["leave"] if private:
                    with db.tx():
                        cid = player(db, uid)["clan"]
                        db.exec("UPDATE gram_players SET clan=NULL WHERE uid=?", uid)
                        nxt = db.scalar("SELECT MIN(uid) FROM gram_players WHERE clan=?", cid)
                        if nxt:
                            db.exec("UPDATE gram_clans SET owner=? WHERE id=? AND owner=?", nxt, cid, uid)
                        else:
                            db.exec("DELETE FROM gram_clans WHERE id=?", cid)
                    view = social(app, uid, "clan")
                case ["wallet"] if private:
                    view = wallet(app, uid)
                case ["deposit", n] if private and n in ("100", "500", "1000"):
                    check(game.enabled(app, uid), "Пополнения отключены.")
                    db.exec("INSERT OR IGNORE INTO gram_deposits(ref,uid,owner,merchant,cents,ts) VALUES(?,?,?,?,?,?)",
                            secrets.token_hex(16), uid, app.owner_id, read_config(app.dir)["gram_merchant"],
                            int(n), int(time.time()))
                    view = wallet(app, uid)
                case ["codes" | "stats"] if private and is_owner(app, uid):
                    codes = db.all("SELECT * FROM gram_codes WHERE left_n>0 ORDER BY rowid DESC LIMIT 12")
                    lines = [f"{c['code']} · {fmt(c['amount'])} очк. · осталось {c['left_n']}" for c in codes]
                    text = screen(PROMO, "/newpromo START 100 20 · код, очки, лимит", "/stopcode START", *lines)
                    view = (text if args[0] == "codes" else dashboard(app)), ikb([btn("← Панель", "adm:main")])
                case _:
                    raise ValueError("Эта кнопка недоступна.")
        except ValueError as exc:
            return await cb.answer(str(exc)[:160], show_alert=True)
        await cb.answer()
        await show(cb, *view)
    return r
