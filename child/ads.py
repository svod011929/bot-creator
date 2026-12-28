"""Microtasks advertising. Per-bot escrow in integer minor units."""

import re
from urllib.parse import urlsplit

from child.db import now
from child.money import to_minor

KINDS = {
    "channel": "Подписка на канал",
    "group": "Вступление в группу",
    "bot": "Запуск бота",
    "post": "Просмотр поста",
    "reaction": "Реакция",
    "link": "Переход по ссылке",
    "other": "Своё задание",
}
AUTO = {"channel", "group"}
STATES = {
    "review": "На модерации",
    "live": "Активна",
    "paused": "На паузе",
    "closed": "Закрыта",
    "rejected": "Отклонена",
    "done": "Завершена",
}
RESULT = {"pending": "На проверке", "paid": "Оплачено", "denied": "Отклонено"}
RATES = (0, 5, 10, 20)


class Invalid(Exception):
    pass


def need(ok, message="Действие недоступно. Обновите кабинет."):
    if not ok:
        raise Invalid(message)


def setup(db):
    with db.tx():
        db.exec("""CREATE TABLE IF NOT EXISTS ad_campaigns(
            id INTEGER PRIMARY KEY, client INTEGER NOT NULL, nonce TEXT UNIQUE NOT NULL, kind TEXT NOT NULL,
            title TEXT NOT NULL, url TEXT NOT NULL, brief TEXT NOT NULL, proof TEXT NOT NULL,
            reward INTEGER NOT NULL CHECK(reward>0), fee INTEGER NOT NULL CHECK(fee>=0),
            qty INTEGER NOT NULL CHECK(qty>0), paid INTEGER NOT NULL DEFAULT 0,
            held INTEGER NOT NULL DEFAULT 0, returned INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'review', reason TEXT NOT NULL DEFAULT '', created INTEGER NOT NULL,
            chat INTEGER, CHECK(min(paid,held,returned)>=0 AND paid+held+returned<=qty))""")
        db.exec("""CREATE TABLE IF NOT EXISTS ad_reports(
            id INTEGER PRIMARY KEY, campaign INTEGER NOT NULL, worker INTEGER NOT NULL,
            proof TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created INTEGER NOT NULL,
            reviewed INTEGER, reviewer INTEGER, comment TEXT NOT NULL DEFAULT '', beneficiary INTEGER)""")
        db.exec("""CREATE UNIQUE INDEX IF NOT EXISTS ad_unique ON ad_reports(campaign,worker)
                   WHERE status IN ('pending','paid')""")
        db.exec("""CREATE TABLE IF NOT EXISTS ad_events(
            id INTEGER PRIMARY KEY, client INTEGER NOT NULL, campaign INTEGER NOT NULL,
            kind TEXT NOT NULL, amount INTEGER NOT NULL, created INTEGER NOT NULL, report INTEGER)""")
        db.exec("CREATE INDEX IF NOT EXISTS ad_events_user ON ad_events(client,id)")
        db.exec("CREATE INDEX IF NOT EXISTS ad_worker ON ad_reports(worker,status,id)")
        db.exec("CREATE INDEX IF NOT EXISTS ad_queue ON ad_reports(status,campaign,id)")
        db.exec("CREATE INDEX IF NOT EXISTS ad_clients ON ad_campaigns(client,id)")
        db.exec("CREATE INDEX IF NOT EXISTS ad_catalog ON ad_campaigns(status,id)")


def log_event(db, client, cid, kind, amount, sid=None):
    if amount:
        db.exec(
            "INSERT INTO ad_events(client,campaign,kind,amount,created,report) VALUES(?,?,?,?,?,?)",
            client,
            cid,
            kind,
            amount,
            now(),
            sid,
        )


def enabled(db):
    return db._meta("ads:open") == "1"


def rate(db):
    return int(db._meta("ads:rate") or 0)


def configure(app, uid, key, value):
    need(app.is_owner(uid))
    need((key == "open" and value in (0, 1)) or (key == "rate" and value in RATES))
    app.db._set_meta("ads:" + key, str(value))


def normalize(kind, raw):
    if raw == "-" and kind == "other":
        return ""
    if raw.startswith("@"):
        raw = "https://t.me/" + raw[1:]
    need(0 < len(raw) <= 350 and not re.search(r"[\s\\<>\x00-\x1f]", raw), "Укажите корректную ссылку HTTPS.")
    try:
        u = urlsplit(raw)
        need(
            u.scheme == "https" and re.fullmatch(r"[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", u.netloc),
            "Нужна ссылка HTTPS без логина и пароля.",
        )
    except ValueError:
        raise Invalid("Проверьте ссылку.") from None
    if kind in AUTO or kind in ("bot", "post", "reaction"):
        pattern = r"/[A-Za-z][A-Za-z0-9_]{3,31}" + (r"/[1-9][0-9]{0,15}" if kind in ("post", "reaction") else "")
        need(
            u.netloc == "t.me" and re.fullmatch(pattern, u.path) and not u.fragment and (kind == "bot" or not u.query),
            "Нужна публичная ссылка t.me на канал, группу, бота или конкретный пост.",
        )
    return raw


def price(text, pct):
    parts = text.split()
    need(
        len(parts) == 2 and re.fullmatch(r"[0-9]{1,8}([.,][0-9]{1,2})?", parts[0]) and re.fullmatch("[0-9]{1,5}", parts[1]),
        "Введите сумму и количество, например 2,50 100.",
    )
    reward = to_minor(parts[0].replace(",", "."))
    qty = int(parts[1])
    need(reward > 0 and 1 <= qty <= 10000, "Награда должна быть положительной. Лимит от 1 до 10 000.")
    return reward, qty, (reward * pct + 50) // 100


def cost(c):
    return c["reward"] + c["fee"]


def free(c):
    return c["qty"] - c["held"] - c["paid"] - c["returned"]


def campaign(db, cid):
    c = db.one("SELECT * FROM ad_campaigns WHERE id=?", cid)
    need(c)
    return c


def account(db, uid):
    row = db.user(uid)
    need(row and not row["banned"], "Аккаунт недоступен. Откройте /start.")
    return row


def post(db, uid, amount, kind, cid):
    if hasattr(db, "posting"):
        db.posting(uid, amount, kind, cid)
    else:
        db.add_balance(uid, amount)


def create(db, uid, d):
    with db.tx():
        old = db.one("SELECT * FROM ad_campaigns WHERE nonce=?", d["nonce"])
        if old:
            need(old["client"] == uid)
            return old["id"]
        need(enabled(db), "Приём кампаний приостановлен.")
        kind = d["kind"]
        need(kind in KINDS and 1 <= len(d["title"]) <= 60 and 1 <= len(d["brief"]) <= 600)
        need(normalize(kind, d["url"] or "-") == d["url"])
        need(d["proof"] in (("auto",) if kind in AUTO else ("text", "photo")))
        need(type(d["reward"]) is int and 0 < d["reward"] < 10**10 and type(d["qty"]) is int and 1 <= d["qty"] <= 10000)
        if d.get("network"):
            need(hasattr(db, "network") and db.network.opened(db), "Сеть приостановлена.")
        else:
            need(d["fee"] == (d["reward"] * rate(db) + 50) // 100, "Комиссия изменилась. Пересоздайте заявку.")
        total = cost(d) * d["qty"]
        need(account(db, uid)["balance"] >= total, "Недостаточно средств на балансе.")
        cid = db.exec(
            """INSERT INTO ad_campaigns(client,nonce,kind,title,url,brief,proof,reward,fee,qty,created)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            uid,
            d["nonce"],
            kind,
            d["title"],
            d["url"],
            d["brief"],
            d["proof"],
            d["reward"],
            d["fee"],
            d["qty"],
            now(),
        ).lastrowid
        if d.get("network"):
            db.network.add_order(db, cid, d)
        post(db, uid, -total, "reserve", cid)
        log_event(db, uid, cid, "reserve", total)
        return cid


def change(app, uid, cid, action, reason="", chat=None):
    db = app.db
    with db.tx():
        c = campaign(db, cid)
        owner = app.is_owner(uid)
        need(owner or uid == c["client"])
        st = c["status"]
        if action in ("accept", "reject"):
            need(owner and st == "review")
            if action == "accept":
                need(enabled(db) and (c["kind"] not in AUTO or chat))
                account(db, c["client"])
                db.exec("UPDATE ad_campaigns SET status='live',chat=? WHERE id=?", chat, cid)
                return 0
            need(0 < len(reason) <= 240)
        elif action in ("pause", "resume"):
            need((action == "pause" and st == "live") or (action == "resume" and st == "paused" and enabled(db)))
            db.exec("UPDATE ad_campaigns SET status=? WHERE id=?", "paused" if action == "pause" else "live", cid)
            return 0
        else:
            need(action == "close" and st in ("live", "paused", "review"))
        n = free(c)
        need(db.user(c["client"]))
        refund = n * cost(c)
        post(db, c["client"], refund, "refund", cid)
        db.exec(
            "UPDATE ad_campaigns SET returned=returned+?,status=?,reason=? WHERE id=?",
            n,
            "rejected" if action == "reject" else "closed",
            reason,
            cid,
        )
        log_event(db, c["client"], cid, "refund", refund)
        return refund


def pending(db, uid):
    return db.scalar("SELECT count(*) FROM ad_reports WHERE worker=? AND status='pending'", uid)


def available(db, uid, c):
    need(enabled(db) and c["status"] == "live" and free(c) > 0, "Задание недоступно или все места заняты.")
    need(c["client"] != uid, "Нельзя выполнить собственное задание.")
    account(db, uid)
    account(db, c["client"])
    if hasattr(db, "network"):
        db.network.source(db, uid, c)
    need(
        not db.one("SELECT 1 FROM ad_reports WHERE worker=? AND campaign=? AND status!='denied'", uid, c["id"]),
        "Отчёт уже принят или ожидает проверки.",
    )


def report(app, uid, cid, proof="", *, verified_chat=None):
    db = app.db
    with db.tx():
        c = campaign(db, cid)
        available(db, uid, c)
        if c["proof"] == "auto":
            need(c["chat"] and c["chat"] == verified_chat)
            proof = "Проверено через Telegram"
        else:
            need(0 < len(proof.strip()) <= 1000, "Пришлите отчёт до 1000 символов.")
            busy = pending(db, uid)
            if not hasattr(db, "posting"):
                busy += db.scalar("SELECT count(*) FROM micro_submissions WHERE user_id=? AND status='pending'", uid)
            need(busy < int(app.s.get("max_pending") or 3), "Достигнут лимит заявок на проверке.")
        sid = db.exec("INSERT INTO ad_reports(campaign,worker,proof,created) VALUES(?,?,?,?)", cid, uid, proof, now()).lastrowid
        if hasattr(db, "network"):
            db.network.attach(db, sid, uid, c)
        db.exec("UPDATE ad_campaigns SET held=held+1 WHERE id=?", cid)
        if c["proof"] == "auto":
            decide(app, 0, sid, True)
        return sid


def get_report(app, uid, sid):
    s = app.db.one("SELECT * FROM ad_reports WHERE id=?", sid)
    need(s and s["status"] == "pending", "Отчёт уже обработан или недоступен.")
    c = campaign(app.db, s["campaign"])
    need(uid != s["worker"] and (uid == c["client"] or app.is_owner(uid) or (uid == 0 and c["proof"] == "auto")))
    if hasattr(app.db, "check_review"):
        app.db.check_review(uid, s, c)
    return s, c


def decide(app, uid, sid, approve, reason=""):
    db = app.db
    with db.tx():
        s, c = get_report(app, uid, sid)
        need(c["held"] > 0)
        beneficiary = None
        if approve:
            need(db.user(s["worker"]))
            post(db, s["worker"], c["reward"], "reward", c["id"])
            log_event(db, c["client"], c["id"], "spent", cost(c), sid)
            if c["fee"] and hasattr(db, "fee"):
                db.fee(sid, c)
            elif c["fee"]:
                beneficiary = app.owner_id
                need(app.is_owner(beneficiary) and db.user(beneficiary), "Владелец должен открыть /start.")
                db.add_balance(beneficiary, c["fee"])
            db.exec(
                """UPDATE ad_campaigns SET held=held-1,paid=paid+1,
                     status=CASE WHEN paid+1=qty THEN 'done' ELSE status END WHERE id=?""",
                c["id"],
            )
        else:
            need(0 < len(reason.strip()) <= 240, "Укажите причину до 240 символов.")
            closed = int(c["status"] == "closed")
            if closed:
                need(db.user(c["client"]))
                post(db, c["client"], cost(c), "refund", c["id"])
                log_event(db, c["client"], c["id"], "refund", cost(c), sid)
            db.exec("UPDATE ad_campaigns SET held=held-1,returned=returned+? WHERE id=?", closed, c["id"])
        db.exec(
            "UPDATE ad_reports SET status=?,reviewed=?,reviewer=?,comment=?,beneficiary=? WHERE id=?",
            "paid" if approve else "denied",
            now(),
            uid,
            reason,
            beneficiary,
            sid,
        )
        return s["worker"], c
