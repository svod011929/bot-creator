"""Manual requests and gifts share one pending slot in each starbot."""
import hashlib
import re

from child.db import fmt


def valid_name(name):
    return bool(re.fullmatch(r"[a-zA-Z0-9_]{1,32}", name or ""))


def recipient(uid, name):
    link = (f'<a href="https://t.me/{name}">@{name}</a>' if valid_name(name)
            else "⚠️ username не сохранён")
    return f"{link} · ID <code>{uid}</code>"


def applicant(db, w):
    name = db.scalar("SELECT username FROM rs_applicants WHERE wid=?", w["id"])
    if not name:
        name = db.scalar("SELECT username FROM users WHERE id=?", w["user_id"])
    return recipient(w["user_id"], name)


def blocked(db, user):
    pending = db.one("SELECT id FROM withdrawals WHERE user_id=? AND status='pending' LIMIT 1", user.id)
    if pending:
        return f"Заявка №{pending['id']} ещё ожидает выплаты. Дождитесь выплаты или возврата, затем подайте новую."
    if not valid_name(user.username):
        return "Для вывода задайте имя пользователя (username) в настройках Telegram и повторите попытку."
    return None


def submit(db, user, amount, details, currency):
    with db.tx():
        error = blocked(db, user)
        if error:
            raise ValueError(error)
        wid = db.create_withdrawal(user.id, amount, details, currency=currency)
        if not wid:
            raise ValueError("Недостаточно средств.")
        db.exec("INSERT INTO rs_applicants(wid,username) VALUES(?,?)", wid, user.username)
        return wid


def preview(db):
    rows = db.all("""SELECT id,user_id,amount FROM withdrawals WHERE status='pending'
                     AND NOT EXISTS (SELECT 1 FROM payout_jobs WHERE withdrawal_id=withdrawals.id)
                     ORDER BY id""")
    token = hashlib.sha256(repr([tuple(w) for w in rows]).encode()).hexdigest()[:24]
    return rows, token


def refund(db, token):
    # Recheck the entire queue under the same writer lock as all balance changes.
    with db.tx():
        rows, current = preview(db)
        if not rows or token != current:
            return None
        totals = {}
        for w in rows:
            uid = w["user_id"]
            if not db.user(uid) or w["amount"] <= 0 or not db.resolve_withdrawal(w["id"], False):
                raise ValueError("Невозможно вернуть заявку")
            totals[uid] = totals.get(uid, 0) + int(w["amount"])
        return len(rows), totals


async def handle_bulk(cb, app, token):
    from child.core import safe_send
    from child.withdrawals import button, is_owner, render

    back = [button("К заявкам", "wh:list:pending:0")]
    if token is None:
        rows, key = preview(app.db)
        if not rows:
            return await cb.answer("Нет заявок для возврата", show_alert=True)
        await cb.answer()
        if is_owner(app, cb.from_user.id):
            await render(cb, f"<b>Вернуть все ожидающие заявки?</b>\nКоличество: {len(rows)}\n"
                         "Звёзды вернутся на баланс. Пользователи получат просьбу подать заявку ещё раз.",
                         [[button("Да, вернуть все", f"wh:refund:{key}")], back])
        return

    await cb.answer()
    if not is_owner(app, cb.from_user.id):
        return
    try:
        result = refund(app.db, token)
    except ValueError:
        return await render(cb, "Возврат отменён. Проверьте суммы и счета пользователей.", [back])
    if not result:
        return await render(cb, "Очередь изменилась. Откройте список заново.", [back])
    count, totals = result
    failed = 0
    for uid, amount in totals.items():
        sent = await safe_send(cb.bot, uid, f"↩️ На ваш баланс возвращено {fmt(amount)} ⭐ по заявкам на вывод. "
                               "Проверьте, что в Telegram задано имя пользователя, и подайте заявку ещё раз.")
        failed += int(not sent)
    if is_owner(app, cb.from_user.id):
        await render(cb, f"Возвращено заявок: {count}\nОтправлено уведомлений: {len(totals)-failed}\n"
                     f"Не удалось отправить: {failed}", [back])
