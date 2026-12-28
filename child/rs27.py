"""RefStars campaigns. Every table lives in the current child database."""

import re
import time
from urllib.parse import urlsplit

from child.money import fmt, to_minor
from child.workspace import plain

SCHEMA = """
CREATE TABLE IF NOT EXISTS rs27_config(id INTEGER PRIMARY KEY CHECK(id=1), bonus INTEGER DEFAULT 0, step INTEGER DEFAULT 0);
INSERT OR IGNORE INTO rs27_config(id) VALUES(1);
CREATE TABLE IF NOT EXISTS rs27_start(uid INTEGER PRIMARY KEY,amount INTEGER NOT NULL,paid INTEGER);
CREATE TABLE IF NOT EXISTS rs27_link(uid INTEGER PRIMARY KEY,code TEXT,expires INTEGER);
CREATE TABLE IF NOT EXISTS rs27_progress(uid INTEGER PRIMARY KEY,n INTEGER,goal INTEGER);
CREATE TABLE IF NOT EXISTS rs27_tokens(id INTEGER PRIMARY KEY AUTOINCREMENT,url TEXT UNIQUE NOT NULL,issued INTEGER UNIQUE);
CREATE TABLE IF NOT EXISTS rs27_wins(id INTEGER PRIMARY KEY,uid INTEGER,friend INTEGER UNIQUE,earned INTEGER,claimed INTEGER);
CREATE INDEX IF NOT EXISTS rs27_person ON rs27_wins(uid,claimed,id);
CREATE TABLE IF NOT EXISTS rs27_promos(code TEXT PRIMARY KEY,quota INTEGER,expires INTEGER,minimum INTEGER,target INTEGER,
 paused INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS rs27_tickets(id INTEGER PRIMARY KEY,uid INTEGER,updated INTEGER,closed INTEGER DEFAULT 0,
 waiting INTEGER DEFAULT 1,unread INTEGER DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS rs27_open ON rs27_tickets(uid) WHERE closed=0;
CREATE INDEX IF NOT EXISTS rs27_queue ON rs27_tickets(closed,updated);
CREATE INDEX IF NOT EXISTS rs27_mine ON rs27_tickets(uid,updated);
CREATE TABLE IF NOT EXISTS rs27_messages(id INTEGER PRIMARY KEY,ticket INTEGER,staff INTEGER,body TEXT,photo TEXT,
 sent INTEGER,source INTEGER,actor INTEGER,UNIQUE(actor,source));
CREATE INDEX IF NOT EXISTS rs27_thread ON rs27_messages(ticket,id);
"""


def prepare(db):
    with db.tx():
        for sql in SCHEMA.split(";"):
            if sql.strip():
                db.exec(sql)


def now():
    return int(time.time())


def check(ok, msg="Откройте раздел заново."):
    if not ok:
        raise ValueError(msg)


def config(db):
    return db.one("SELECT * FROM rs27_config WHERE id=1")


def money(text):
    check(re.fullmatch(r"[0-9]{1,6}([.,][0-9]{1,2})?", text), "Введите сумму от 0 до 999999,99.")
    return to_minor(text.replace(",", "."))


def number(text, limit=99999):
    check(re.fullmatch("[0-9]{1,19}", text) and int(text) <= limit, f"Введите целое число от 0 до {limit}.")
    return int(text)


def register(db, uid, fresh, args):
    # Called inside the same transaction as the first users insert.
    if fresh:
        amount = config(db)["bonus"]
        if amount:
            db.exec("INSERT OR IGNORE INTO rs27_start(uid,amount) VALUES(?,?)", uid, amount)
    if re.fullmatch("promo_[a-zA-Z0-9_]{3,20}", args):
        db.exec("INSERT OR REPLACE INTO rs27_link VALUES(?,?,?)", uid, args[6:].upper(), now() + 86400)
    elif args:
        db.exec("DELETE FROM rs27_link WHERE uid=?", uid)


def confirm(db, uid, reward, private):
    """Referral flag, ordinary credit and earned milestone commit together."""
    with db.tx():
        ref = db.reward_referrer_once(uid, reward)
        step = config(db)["step"]
        won = False
        if ref and step:
            db.exec("INSERT OR IGNORE INTO rs27_progress VALUES(?,0,?)", ref, step)
            db.exec("UPDATE rs27_progress SET n=n+1 WHERE uid=?", ref)
            if db.scalar("SELECT n>=goal FROM rs27_progress WHERE uid=?", ref):
                db.exec("INSERT INTO rs27_wins(uid,friend,earned) VALUES(?,?,?)", ref, uid, now())
                db.exec("DELETE FROM rs27_progress WHERE uid=?", ref)
                won = True
        bonus = 0
        if private:
            bonus = db.scalar("SELECT amount FROM rs27_start WHERE uid=? AND paid IS NULL", uid) or 0
            if bonus:
                db.add_balance(uid, bonus)
                db.exec("UPDATE rs27_start SET paid=? WHERE uid=?", now(), uid)
    return ref, won, bonus


def progress(db, uid):
    step = config(db)["step"]
    r = db.one("SELECT n,goal FROM rs27_progress WHERE uid=?", uid)
    pending = db.scalar("SELECT count(*) FROM rs27_wins WHERE uid=? AND claimed IS NULL", uid)
    lines = []
    if pending:
        lines.append(f"🎉 Готово подарков: <b>{pending}</b>")
    if step:
        n, goal = tuple(r) if r else (0, step)
        lines.append(f"🎁 NFT за друзей · {n} из {goal} · осталось {goal - n}")
    elif r:
        lines.append(f"Подарки на паузе · сохранено {r['n']} из {r['goal']}")
    return "\n".join(lines)


def stock(db):
    return db.scalar("SELECT count(*) FROM rs27_tokens WHERE issued IS NULL")


def load_links(db, text):
    links = text.strip().splitlines()
    check(1 <= len(links) <= 50, "Отправьте до 50 ссылок.")
    with db.tx():
        for raw in links:
            url = raw.strip()
            check(
                re.fullmatch(r"https://t\.me/[A-Za-z0-9_+./?=%&-]{2,480}", url) and urlsplit(url).path not in ("/", "/nft/"),
                "Нужны ссылки https://t.me/ по одной на строку.",
            )
            check(
                db.exec("INSERT OR IGNORE INTO rs27_tokens(url) VALUES(?)", url).rowcount,
                "Ссылка уже добавлена. Вся партия отменена.",
            )
    return len(links)


def claim(db, uid, wid):
    with db.tx():
        row = db.one("SELECT * FROM rs27_wins WHERE id=? AND uid=?", wid, uid)
        check(row, "Подарок недоступен.")
        if row["claimed"] is None:
            token = db.scalar("SELECT id FROM rs27_tokens WHERE issued IS NULL ORDER BY id LIMIT 1")
            check(token, "Запас закончился. Ваш подарок сохранён, повторите позже.")
            db.exec("UPDATE rs27_tokens SET issued=? WHERE id=?", wid, token)
            db.exec("UPDATE rs27_wins SET claimed=? WHERE id=?", now(), wid)
        return db.scalar("SELECT url FROM rs27_tokens WHERE issued=?", wid)


def new_code(db, text):
    parts = text.upper().split()
    check(3 <= len(parts) <= 6 and re.fullmatch("[A-Z0-9_]{3,20}", parts[0]), "Пример — STAR 1,25 100 48 2 0")
    code, value, count, hours, minimum, target = parts + ["0"] * (6 - len(parts))
    amount, quota = money(value), number(count)
    hours, minimum, target = number(hours, 8760), number(minimum), number(target, 2**63 - 1)
    check(amount and quota and (not target or quota == 1), "Нужны положительные сумма и лимит. Для личного кода лимит 1.")
    with db.tx():
        # Legacy readers see a closed code, never a bypass of the new restrictions.
        check(db.exec("INSERT OR IGNORE INTO rs_codes VALUES(?,?,0)", code, amount).rowcount, "Код уже использовался.")
        db.exec(
            "INSERT INTO rs27_promos(code,quota,expires,minimum,target) VALUES(?,?,?,?,?)",
            code,
            quota,
            now() + hours * 3600 if hours else 0,
            minimum,
            target,
        )
    return code


def promo(db, code):
    return db.one(
        """SELECT p.*,c.amount,(SELECT count(*) FROM rs_used WHERE code=p.code) AS used
                     FROM rs27_promos p JOIN rs_codes c ON c.code=p.code WHERE p.code=?""",
        code,
    )


def status(p):
    if p["expires"] and p["expires"] <= now():
        return "Срок истёк"
    if p["used"] >= p["quota"]:
        return "Лимит исчерпан"
    return "На паузе" if p["paused"] else "Активен"


def check_promo(db, uid, p):
    check(status(p) == "Активен", status(p))
    check(not p["target"] or p["target"] == uid, "Это персональный код другого пользователя.")
    if p["minimum"]:
        n = db.scalar("SELECT count(*) FROM users WHERE referrer_id=? AND ref_rewarded=1", uid)
        check(n >= p["minimum"], f"Требуется подтверждённых друзей: {p['minimum']}.")


def linked(app, uid):
    from child.refstars import redeem

    db = app.db
    with db.tx():
        code = db.scalar("SELECT code FROM rs27_link WHERE uid=? AND expires>?", uid, now())
        if not code:
            return None
        db.exec("DELETE FROM rs27_link WHERE uid=?", uid)
        try:
            amount = redeem(db, uid, code)
        except ValueError as exc:
            return "🎟 " + plain(exc)
        return f"🎟 {code} · начислено {fmt(amount)} {plain(app.currency, 40)}"
