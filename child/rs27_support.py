"""Private per-bot support threads. No forwarding and no public chat access."""

import time

from aiogram.exceptions import TelegramAPIError

from child.rs27 import check, now
from child.ui import btn, ikb
from child.withdrawals import is_owner
from child.workspace import plain

FILTERS = {"mine": "Мои обращения", "open": "Открытые", "wait": "Ждут ответа", "closed": "Архив"}


def date(ts):
    return time.strftime("%d.%m.%Y %H:%M", time.gmtime(ts))


def access(app, actor, scope, tid):
    check(scope in FILTERS)
    if scope != "mine":
        check(is_owner(app, actor), "Только владелец.")
    t = app.db.one("SELECT * FROM rs27_tickets WHERE id=?", tid)
    check(t and (scope != "mine" or t["uid"] == actor), "Обращение недоступно.")
    return t


def send(app, actor, scope, tid, body, photo, source):
    db = app.db
    body = body.strip()
    check((body or photo) and len(body.encode("utf-16-le")) <= 3000, "Пришлите до 1500 символов или одно фото.")
    staff = int(scope != "mine")
    with db.tx():
        if tid:
            ticket = access(app, actor, scope, tid)
            check(not ticket["closed"], "Обращение уже закрыто.")
        else:
            check(
                not staff and not db.scalar("SELECT id FROM rs27_tickets WHERE uid=? AND closed=0", actor),
                "У вас уже есть открытое обращение.",
            )
            tid = db.exec("INSERT INTO rs27_tickets(uid,updated) VALUES(?,?)", actor, now()).lastrowid
        if not staff:
            check(
                db.scalar("SELECT count(*) FROM rs27_messages WHERE actor=? AND sent>? AND staff=0", actor, now() - 60) < 8,
                "Слишком много сообщений. Попробуйте через минуту.",
            )
        check(
            db.exec(
                """INSERT OR IGNORE INTO rs27_messages(ticket,staff,body,photo,sent,source,actor)
                      VALUES(?,?,?,?,?,?,?)""",
                tid,
                staff,
                body,
                photo,
                now(),
                source,
                actor,
            ).rowcount,
            "Сообщение уже сохранено.",
        )
        db.exec("UPDATE rs27_tickets SET waiting=?,unread=?,updated=? WHERE id=?", 1 - staff, staff, now(), tid)
    return tid


def change(app, actor, scope, tid, closed):
    db = app.db
    with db.tx():
        t = access(app, actor, scope, tid)
        check(t["closed"] != closed, "Статус уже изменился.")
        if not closed:
            check(
                not db.scalar("SELECT id FROM rs27_tickets WHERE uid=? AND closed=0", t["uid"]),
                "Сначала закройте текущее обращение.",
            )
        db.exec(
            "UPDATE rs27_tickets SET closed=?,updated=?,waiting=?,unread=? WHERE id=?",
            closed,
            now(),
            int(not closed and scope == "mine"),
            int(scope != "mine"),
            tid,
        )


async def notify(app, bot, actor, scope, tid, event):
    from child.core import safe_send

    if scope == "mine":
        recipient = app.owner_id
        if not is_owner(app, recipient):
            return False
        target = "open"
    else:
        recipient = app.db.scalar("SELECT uid FROM rs27_tickets WHERE id=?", tid)
        target = "mine"
    if recipient == actor:
        return True
    return await safe_send(
        bot, recipient, f"💬 Обращение №{tid} · {event}", reply_markup=ikb([btn("Открыть", f"r7:thread:{target}:{tid}:0")])
    )


def pages(prefix, page, more):
    row = []
    if page:
        row.append(btn("← Новее", f"{prefix}:{page - 1}"))
    if more:
        row.append(btn("Старее →", f"{prefix}:{page + 1}"))
    return [row] if row else []


def inbox(app, actor, scope, page, home):
    db = app.db
    check(scope in FILTERS and 0 <= page <= 1000000)
    mine = scope == "mine"
    check(mine or is_owner(app, actor), "Только владелец.")
    where = {"mine": "uid=?", "wait": "closed=0 AND waiting=1", "open": "closed=0", "closed": "closed=1"}[scope]
    args = (actor,) if mine else ()
    items = db.all(f"SELECT * FROM rs27_tickets WHERE {where} ORDER BY updated DESC,id DESC LIMIT 7 OFFSET ?", *args, page * 6)
    rows = []
    if mine:
        if not db.scalar("SELECT id FROM rs27_tickets WHERE uid=? AND closed=0", actor):
            rows.append([btn("✍️ Написать", "r7:reply:mine:0")])
    else:
        rows.append([btn(label, f"r7:box:{key}:0") for key, label in FILTERS.items() if key != "mine"])
    for t in items[:6]:
        flag = "🔴 " if (t["unread"] if mine else t["waiting"]) else ""
        label = "Закрыто" if t["closed"] else ("Ждёт ответа" if t["waiting"] else "Ответ отправлен")
        rows.append([btn(f"{flag}№{t['id']} · {label} · {date(t['updated'])}", f"r7:thread:{scope}:{t['id']}:0")])
    rows.extend(pages(f"r7:box:{scope}", page, len(items) > 6))
    rows.append([btn("Обновить", f"r7:box:{scope}:0"), btn("В меню", home if mine else "adm:main")])
    total = db.scalar(f"SELECT count(*) FROM rs27_tickets WHERE {where}", *args)
    return f"💬 <b>{FILTERS[scope]} · {total}</b>\n\nВремя указано в UTC. 🔴 — требует внимания.", ikb(*rows)


def thread(app, actor, scope, tid, page):
    check(0 <= page <= 1000000)
    db = app.db
    with db.tx():
        ticket = access(app, actor, scope, tid)
        msgs = db.all("SELECT * FROM rs27_messages WHERE ticket=? ORDER BY id DESC LIMIT 3 OFFSET ?", tid, page * 2)
        check(msgs)
        if scope == "mine" and not page:
            db.exec("UPDATE rs27_tickets SET unread=0 WHERE id=?", tid)
    state = "Закрыто" if ticket["closed"] else "Открыто"
    lines = [f"💬 <b>№{tid} · {state}</b> · UTC"]
    if scope != "mine":
        lines.append(f"Пользователь <code>{ticket['uid']}</code>")
    rows = []
    for m in reversed(msgs[:2]):
        role = "Поддержка" if m["staff"] else "Пользователь"
        lines.append(f"<b>{role}</b> · {date(m['sent'])}\n" + plain(m["body"], 1500))
        if m["photo"]:
            rows.append([btn(f"📷 Фото №{m['id']}", f"r7:photo:{scope}:{tid}:{m['id']}")])
    rows.extend(pages(f"r7:thread:{scope}:{tid}", page, len(msgs) > 2))
    if ticket["closed"]:
        rows.append([btn("Открыть снова", f"r7:reopen:{scope}:{tid}")])
    else:
        rows.append([btn("Ответить", f"r7:reply:{scope}:{tid}"), btn("Закрыть", f"r7:close:{scope}:{tid}")])
    rows.append([btn("К списку", f"r7:box:{scope}:0"), btn("Обновить", f"r7:thread:{scope}:{tid}:0")])
    return "\n\n".join(lines), ikb(*rows)


async def photo(app, cb, scope, tid, mid):
    access(app, cb.from_user.id, scope, tid)
    file = app.db.scalar("SELECT photo FROM rs27_messages WHERE ticket=? AND id=?", tid, mid)
    check(file, "Фото недоступно.")
    try:
        await cb.message.answer_photo(file, caption=f"Обращение №{tid} · фото №{mid}")
    except TelegramAPIError as exc:
        raise ValueError("Не удалось открыть фото.") from exc
