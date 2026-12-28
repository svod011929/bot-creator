"""RefStars payment ledger. No network calls or provider credentials here."""

import json
import secrets
import time

from child import star_withdrawals
from child.money import fmt, to_minor
from child.rs27 import check
from child.withdrawals import is_owner

STARS = "rs29_stars"
GIFT = "rs29_gift"
METHODS = (STARS, GIFT)
NAMES = {STARS: "Telegram Stars", GIFT: "Подарок Telegram"}
FLAGS = {STARS: "stars", GIFT: "gifts"}
STATUS = {
    "awaiting_approval": "Остановлено до отправки",
    "queued": "В очереди",
    "submitted": "Отправка или сверка",
    "completed": "Успешно",
    "failed": "Возвращено",
    "cancelled": "Отменено",
}
ERRORS = {
    "changed": "Изменились владелец, настройки или аккаунт",
    "recipient": "Сменился @username или получатель недоступен",
    "catalog": "Подарок недоступен или цена изменилась",
    "funds": "Недостаточный баланс отправителя",
    "paused": "Автовыплаты на паузе",
    "preflight": "Не удалось проверить баланс или получателя",
    "uncertain": "Результат не подтверждён. Сверьте операцию до принятия решения",
    "declined": "Telegram отклонил отправку",
    "not_sent": "Владелец подтвердил отсутствие отправки",
}
DDL = [
    """CREATE TABLE IF NOT EXISTS rs29_public(
 id INTEGER PRIMARY KEY CHECK(id=1),owner INTEGER,epoch TEXT,stars INTEGER,gifts INTEGER,channel INTEGER,floor INTEGER)""",
    """CREATE TABLE IF NOT EXISTS rs29_catalog(gid TEXT PRIMARY KEY,price INTEGER,emoji TEXT,exchange INTEGER)""",
    """CREATE TABLE IF NOT EXISTS rs29_events(id INTEGER PRIMARY KEY,ts INTEGER,wid INTEGER,actor INTEGER,
 event TEXT,note TEXT)""",
    """CREATE TABLE IF NOT EXISTS rs29_posts(wid INTEGER PRIMARY KEY,channel INTEGER,owner INTEGER,epoch TEXT,
 state TEXT,message_id INTEGER,updated INTEGER)""",
    """CREATE INDEX IF NOT EXISTS rs29_posts_state ON rs29_posts(state,wid)""",
    """CREATE TRIGGER IF NOT EXISTS rs29_decision AFTER UPDATE OF status ON withdrawals
 WHEN OLD.status='pending' AND NEW.status!='pending'
 BEGIN
 INSERT INTO rs29_events(ts,wid,event,note) VALUES(CAST(strftime('%s','now') AS INTEGER),NEW.id,'decision',NEW.status);
 INSERT OR IGNORE INTO rs29_posts(wid,channel,owner,epoch,state,updated)
 SELECT NEW.id,channel,owner,epoch,'ready',CAST(strftime('%s','now') AS INTEGER) FROM rs29_public
 WHERE NEW.status='paid' AND channel IS NOT NULL AND NEW.id>floor;
 END""",
]


def now():
    return int(time.time())


def prepare(db):
    with db.tx():
        for sql in DDL:
            db.exec(sql)


def record(db, event, wid=None, actor=None, note=""):
    db.exec("INSERT INTO rs29_events(ts,wid,actor,event,note) VALUES(?,?,?,?,?)", now(), wid, actor, event, str(note)[:150])


def settings(app):
    row = app.db.one("SELECT * FROM rs29_public WHERE id=1")
    if row and row["owner"] == app.owner_id and is_owner(app, row["owner"]) and app.currency == "⭐":
        return row
    return None


def available(app):
    s = settings(app)
    return bool(s and (s["stars"] or s["gifts"]))


def eligible(app, uid, method, count):
    cfg = settings(app)
    check(cfg and cfg[FLAGS[method]], "Этот способ сейчас отключён.")
    check(
        not app.db.scalar(
            "SELECT 1 FROM payout_jobs WHERE status='submitted' AND method=? AND (error='uncertain' OR submitted_at<?)",
            method,
            now() - 180,
        ),
        "Этот способ временно на сверке. Деньги не списаны.",
    )
    check(
        type(count) is int and (50 if method == STARS else 1) <= count and (method != STARS or count <= 10000000),
        "Недопустимая сумма.",
    )
    check(count * 100 >= to_minor(app.s["min_withdraw"]), "Сумма меньше минимума вывода.")
    user = app.db.user(uid)
    check(user and not user["banned"] and user["balance"] >= count * 100, "Недостаточно средств или доступ ограничен.")
    return cfg


def reserve(app, user, method, count, item, epoch, exchange=None):
    db = app.db
    uid = user.id
    with db.tx():
        cfg = eligible(app, uid, method, count)
        check(cfg["epoch"] == epoch, "Настройки изменились. Откройте меню заново.")
        error = star_withdrawals.blocked(db, user)
        check(not error, error)
        if method == STARS:
            check(user.username.lower() == item.lower(), "Имя изменилось. Откройте меню заново.")
        else:
            check(
                db.one("SELECT 1 FROM rs29_catalog WHERE gid=? AND price=? AND exchange=?", item, count, exchange),
                "Стоимость изменилась. Выберите подарок заново.",
            )
            check(uid != cfg["owner"], "Нужен другой получатель.")
        data = {"owner": cfg["owner"], "epoch": epoch, "uid": uid, "quantity": count, "item": item, "exchange": exchange}
        details = f"{NAMES[method]} · {count} ⭐ · ID {uid}"
        if method == GIFT:
            details += f" · подарок {item}"
        wid = db.create_withdrawal(
            uid,
            count * 100,
            details,
            currency="⭐",
            method=method,
            payout={
                "method": method,
                "status": "queued",
                "destination": json.dumps(data),
                "idempotency_key": "rs29-" + secrets.token_hex(16),
            },
        )
        check(wid, "Недостаточно средств.")
        db.exec("INSERT INTO rs_applicants(wid,username) VALUES(?,?)", wid, user.username)
        record(db, "reserved", wid, uid, method)
        return wid


def cache(db, catalog):
    with db.tx():
        db.exec("DELETE FROM rs29_catalog")
        db.conn.executemany("INSERT INTO rs29_catalog VALUES(?,?,?,?)", catalog)


def hold(db, wid, reason):
    with db.tx():
        changed = db.exec(
            """UPDATE payout_jobs SET status='awaiting_approval',error=?,updated_at=?
                    WHERE withdrawal_id=? AND status='queued' AND method IN (?,?)""",
            reason,
            now(),
            wid,
            *METHODS,
        ).rowcount
        if changed:
            record(db, "hold", wid, note=reason)
        return bool(changed)


def uncertain(db, wid):
    with db.tx():
        if db.exec(
            """UPDATE payout_jobs SET error='uncertain',updated_at=? WHERE withdrawal_id=?
                   AND method IN (?,?) AND status='submitted' AND error IS NULL""",
            now(),
            wid,
            *METHODS,
        ).rowcount:
            record(db, "uncertain", wid)


def finish(db, wid, ok, *, actor=None, reference=None, debit=None, reason=None, result=None):
    with db.tx():
        job = db.payout_job(wid)
        check(job and job["method"] in METHODS and job["status"] == "submitted", "Операция уже обработана.")
        if reference:
            check(
                not db.scalar("SELECT 1 FROM payout_jobs WHERE provider_id=? AND method=?", reference, job["method"]),
                "Повторный номер операции. Требуется сверка.",
            )
        check(
            db.apply_payout_outcome(wid, ok=ok, provider_id=reference, debit=debit, error=reason, result=result),
            "Заявка не ожидает выплаты.",
        )
        record(db, "reconciled" if actor else "receipt", wid, actor, reference or reason or "ok")


def resumable(job):
    return (
        job["status"] == "awaiting_approval"
        and job["attempts"] == 0
        and job["submitted_at"] is None
        and job["provider_id"] is None
        and job["error"] in ("preflight", "catalog", "funds", "paused")
    )


def decide(app, actor, wid, action):
    db = app.db
    with db.tx():
        check(is_owner(app, actor), "Только владелец.")
        job = db.payout_job(wid)
        check(job and job["method"] in METHODS)
        if action == "resume":
            cfg = settings(app)
            w = db.withdrawal(wid)
            order = json.loads(job["destination"])
            check(
                resumable(job)
                and cfg
                and cfg[FLAGS[job["method"]]]
                and w
                and w["status"] == "pending"
                and order["owner"] == actor
                and order["epoch"] == cfg["epoch"],
                "Проверьте статус и настройки.",
            )
            check(
                db.exec(
                    """UPDATE payout_jobs SET status='queued',updated_at=?,error=NULL WHERE withdrawal_id=?
                          AND attempts=0 AND submitted_at IS NULL AND status='awaiting_approval'""",
                    now(),
                    wid,
                ).rowcount
            )
            record(db, "resume", wid, actor, job["method"])
        elif action == "cancel":
            check(
                job["status"] in ("queued", "awaiting_approval") and db.cancel_payout_and_reject(wid),
                "Отправка уже началась или заявка закрыта.",
            )
            record(db, "cancelled", wid, actor)
        else:
            check(
                action in ("sent", "unsent")
                and job["status"] == "submitted"
                and job["submitted_at"] is not None
                and now() - job["submitted_at"] >= 180,
                "Сначала дождитесь окончания отправки и проверьте историю платежей.",
            )
            finish(db, wid, action == "sent", actor=actor, reason="not_sent" if action == "unsent" else None)
        return db.withdrawal(wid)


def status_text(job, owner):
    title = NAMES[job["method"]]
    result = f"{title} · {STATUS.get(job['status'], 'Проверьте статус')}"
    if owner:
        if job["error"] in ERRORS:
            result += "\n" + ERRORS[job["error"]]
        if job["provider_id"]:
            from child.workspace import plain

            result += f"\nОперация: <code>{plain(job['provider_id'], 120)}</code>"
        if job["debit"] and job["method"] == STARS:
            from child.workspace import plain

            result += f"\nСписано с баланса FragAPI: {plain(job['debit'], 32)} USDT"
    elif job["status"] in ("awaiting_approval", "submitted"):
        result += "\nСредства зарезервированы. Повторно подавать заявку не нужно."
    return result


def event_text(db, row):
    from child.rs27_support import date
    from child.workspace import plain

    names = {
        "decision": "Решение",
        "reserved": "Заявка",
        "resume": "Возврат в очередь",
        "hold": "Остановка",
        "dispatch": "Отправка",
        "uncertain": "Нужна сверка",
        "receipt": "Ответ сервиса",
        "reconciled": "Сверено владельцем",
        "cancelled": "Отмена",
        "report": "Отчёт",
        "settings": "Настройки",
        "mt": "Аккаунт Telegram",
        "account": "FragAPI",
    }
    detail = {"paid": "выплачено", "rejected": "отклонено", "failed": "возврат", **NAMES, **ERRORS}
    amount = ""
    if row["wid"]:
        w = db.withdrawal(row["wid"])
        if w:
            amount = f" · №{w['id']} · {fmt(w['amount'])} {plain(w['currency_at_request'] or '—', 24)}"
    actor = f" · ID {row['actor']}" if row["actor"] else ""
    return f"{date(row['ts'])}{amount}{actor}\n{names.get(row['event'], 'Событие')} · " + plain(
        detail.get(row["note"], row["note"]), 120
    )
