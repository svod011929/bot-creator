"""Per-child GRAM games. Amounts in hundredths, no implicit conversion between wallets."""
import json
import math
import secrets
import time

from child.db import fmt
from child.files import read_config

GAMES = {"mines": "💣 Мины", "tower": "🗼 Башня", "cards": "🃏 21", "crash": "📈 Краш",
         "coin": "🪙 Монетка", "dice": "🎲 Кубик", "slots": "🎰 Слоты", "wheel": "🎡 Рулетка"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS gram_players(uid INTEGER PRIMARY KEY,demo INTEGER NOT NULL DEFAULT 100000,
 bonus INTEGER DEFAULT 0, clan INTEGER, games INTEGER DEFAULT 0,wins INTEGER DEFAULT 0, invited INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS gram_rounds(uid INTEGER PRIMARY KEY, token TEXT UNIQUE, chat INTEGER, data TEXT);
CREATE TABLE IF NOT EXISTS gram_log(id INTEGER PRIMARY KEY,uid INTEGER,game TEXT,real INTEGER,stake INTEGER,
 result INTEGER,ts INTEGER);
CREATE INDEX IF NOT EXISTS gram_by_user ON gram_log(uid,id);
CREATE TABLE IF NOT EXISTS gram_clans(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT UNIQUE,owner INTEGER UNIQUE);
CREATE TABLE IF NOT EXISTS gram_codes(code TEXT PRIMARY KEY,amount INTEGER,left_n INTEGER);
CREATE TABLE IF NOT EXISTS gram_used(code TEXT,uid INTEGER,PRIMARY KEY(code,uid));
CREATE TABLE IF NOT EXISTS gram_deposits(ref TEXT PRIMARY KEY,uid INTEGER,owner INTEGER,merchant INTEGER,cents INTEGER,ts INTEGER,
 status TEXT DEFAULT 'new',invoice TEXT UNIQUE,url TEXT,checked INTEGER DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS gram_pending ON gram_deposits(uid) WHERE status IN ('new','pending');
CREATE TABLE IF NOT EXISTS gram_duels(host INTEGER PRIMARY KEY,chat INTEGER,token TEXT UNIQUE,stake INTEGER,expires INTEGER);
"""


def prepare_db(db):
    with db.lock:
        db.conn.executescript(SCHEMA)


def check(ok, text="Эта кнопка устарела. Откройте /gram."):
    if not ok:
        raise ValueError(text)


def player(db, uid):
    check(db.user(uid), "Откройте бота в личке и нажмите /start.")
    db.exec("INSERT OR IGNORE INTO gram_players(uid) VALUES(?)", uid)
    return db.one("SELECT * FROM gram_players WHERE uid=?", uid)


def enabled(app, uid):
    cfg = read_config(app.dir)
    return bool(cfg.get("gram_live") and cfg.get("lavepay_payouts_enabled")
                and uid in cfg.get("gram_members", []) and cfg.get("owner_id") == app.owner_id)


def change(db, uid, amount, real):
    if real:
        if amount < 0:
            check(db.try_spend(uid, -amount), "Недостаточно GRAM.")
        else:
            db.add_balance(uid, amount)
    else:
        cur = db.exec("UPDATE gram_players SET demo=demo+? WHERE uid=? AND demo+? BETWEEN 0 AND 9000000000000",
                      amount, uid, amount)
        check(cur.rowcount, "Недостаточно очков или превышен лимит.")


def record(db, uid, game, real, stake, prize):
    change(db, uid, prize, real)
    db.exec("INSERT INTO gram_log(uid,game,real,stake,result,ts) VALUES(?,?,?,?,?,?)",
            uid, game, real, stake, prize, int(time.time()))
    db.exec("UPDATE gram_players SET games=games+1,wins=wins+? WHERE uid=?", int(prize > stake), uid)


def draw():
    return secrets.choice("23456789TJQKA")


def hand(cards):
    n = sum(11 if x == "A" else int(x) if x.isdigit() else 10 for x in cards)
    for _ in range(cards.count("A")):
        if n > 21:
            n -= 10
    return n


def offer(app, uid, chat, game, amount, real):
    db = app.db
    with db.tx():
        player(db, uid)
        check(game in GAMES and (not real or (uid == chat and enabled(app, uid))), "Этот режим недоступен.")
        check(0 < amount <= 100000 and app.s["min_bet"] <= amount <= app.s["max_bet"], "Проверьте лимиты ставки.")
        old = db.one("SELECT data FROM gram_rounds WHERE uid=?", uid)
        check(not old or not json.loads(old[0])["started"], "Сначала завершите текущую партию.")
        data = dict(game=game, stake=amount * 100, real=real, started=False, steps=[], prize=0)
        return save(db, uid, chat, data)


def save(db, uid, chat, data):
    token = secrets.token_hex(8)
    db.exec("INSERT OR REPLACE INTO gram_rounds VALUES(?,?,?,?)", uid, token, chat, json.dumps(data))
    return token, data


def move(app, uid, chat, token, action):
    db = app.db
    with db.tx():
        row = db.one("SELECT * FROM gram_rounds WHERE uid=? AND token=? AND chat=?", uid, token, chat)
        check(row, "Это чужая партия или ход уже сделан.")
        d = json.loads(row["data"])
        g, stake, real, steps = d["game"], d["stake"], d["real"], d["steps"]
        end = False
        if not d["started"]:
            check(action == "start")
            check(not real or (uid == chat and enabled(app, uid)), "Денежный режим отключён.")
            check(app.s["min_bet"] * 100 <= stake <= app.s["max_bet"] * 100, "Лимиты изменились.")
            change(db, uid, -stake, real)
            d["started"] = True
            if g == "mines":
                d["bad"] = secrets.SystemRandom().sample(range(9), 2)
            elif g == "cards":
                d.update(cards=draw()+draw(), dealer=draw()+draw())
            elif g == "crash":
                d["limit"] = min(3000, 97000000 // (1 + secrets.randbelow(1000000)))
            elif g == "dice":
                x, y = secrets.randbelow(6)+1, secrets.randbelow(6)+1
                d.update(result=f"Вы {x} · бот {y}", prize=stake*19//10 if x > y else stake if x == y else 0)
                end = True
            elif g == "slots":
                icons = [secrets.choice("🍒🍋🍇🔔⭐💎") for _ in range(3)]
                factor = (200 if icons[0] == "💎" else 80) if len(set(icons)) == 1 else 15 if len(set(icons)) == 2 else 0
                d.update(result="  ".join(icons), prize=stake * factor // 10)
                end = True
        elif action == "take":
            check(g in ("mines", "tower", "crash") and steps)
            end = True
        elif g in ("coin", "wheel"):
            check(action in (["heads", "tails"] if g == "coin" else ["red", "black", "zero"]))
            n = secrets.randbelow(37)
            side = secrets.choice(["heads", "tails"]) if g == "coin" else ("zero" if not n else "red" if n%2 else "black")
            labels = {"heads": "Орёл", "tails": "Решка", "red": "🔴", "black": "⚫", "zero": "🟢"}
            factor = 19 if g == "coin" else 140 if side == "zero" else 20
            d.update(result=labels[side] + (f" {n}" if g == "wheel" else ""),
                     prize=stake*factor//10 if action == side else 0)
            end = True
        elif g == "cards":
            check(action in ("hit", "stand"))
            if action == "hit":
                d["cards"] += draw()
            x = hand(d["cards"])
            if action == "stand" or x >= 21:
                while hand(d["dealer"]) < 17:
                    d["dealer"] += draw()
                y = hand(d["dealer"])
                d.update(result=f"Вы {d['cards']} · {x}\nБот {d['dealer']} · {y}",
                         prize=0 if x > 21 else 2*stake if y > 21 or x > y else stake if x == y else 0)
                end = True
        else:
            check(action in "012345678" and len(action) == 1)
            cell = int(action)
            k = len(steps) + 1
            if g == "mines":
                check(cell not in steps)
                lose = cell in d["bad"]
                factor = 95 * math.comb(9, k) // math.comb(7, k)
                end = k == 7
            elif g == "tower":
                check(cell < 3)
                lose = cell == secrets.randbelow(3)
                factor = 95 * 3**k // 2**k
                end = k == 8
            else:
                check(g == "crash" and cell == 0)
                factor = min(3000, 100 * 5**k // 4**k)
                lose = factor >= d["limit"]
                end = factor == 3000
            steps.append(cell)
            d["prize"] = 0 if lose else stake * factor // 100
            if lose:
                d["result"] = "Раунд завершён без награды."
                end = True
        if end:
            record(db, uid, g, real, stake, d["prize"])
            db.exec("DELETE FROM gram_rounds WHERE uid=?", uid)
            return "", d
        return save(db, uid, chat, d)


def duel(db, chat, uid, token):
    with db.tx():
        row = db.one("SELECT * FROM gram_duels WHERE token=? AND chat=? AND expires>?", token, chat, int(time.time()))
        check(row and row["host"] != uid, "Дуэль недоступна или это ваш вызов.")
        host, stake = row["host"], row["stake"]
        rolls = [secrets.randbelow(6)+1 for _ in range(2)]
        for idx, who in enumerate([host, uid]):
            player(db, who)
            check(not db.is_banned(who))
            change(db, who, -stake, False)
            diff = rolls[idx]-rolls[1-idx]
            record(db, who, "duel", False, stake, stake if diff == 0 else stake*2 if diff > 0 else 0)
        db.exec("DELETE FROM gram_duels WHERE token=?", token)
        return f"🎲 {rolls[0]} : {rolls[1]} · {fmt(stake)} очков с каждого\n" + (
            "Ничья, ставки возвращены." if rolls[0] == rolls[1] else "Победил автор вызова." if rolls[0] > rolls[1]
            else "Победил соперник.")
