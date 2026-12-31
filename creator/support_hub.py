"""Receive bounded, aggregate health data in the developer's own Telegram bot only."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time

from aiohttp import web

from creator import support_link as link
from creator.keyboards import btn, ikb, url_btn

PAGE = 7
MAX_NODES = 5000
RETENTION = 30 * 86400
FILTERS = {"all": "Все", "bad": "С проблемами", "lost": "Нет связи", "ok": "В порядке"}
STATUS = {"ok": "🟢", "bad": "🔴", "lost": "⚪"}


def enabled(ctx, bot_id):
    return bot_id == link.HUB and link.DEVELOPER in ctx.cfg.admin_ids


def init(db):
    with db.tx() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS support_nodes (
            id INTEGER PRIMARY KEY, username TEXT NOT NULL, seen INTEGER NOT NULL, msg INTEGER NOT NULL,
            state TEXT NOT NULL, report TEXT NOT NULL, history TEXT NOT NULL,
            pending INTEGER NOT NULL, notified INTEGER NOT NULL DEFAULT 0)""")
        c.execute("""CREATE TABLE IF NOT EXISTS support_identity (
            id INTEGER PRIMARY KEY,digest TEXT,seq INTEGER,born INTEGER,removed INTEGER)""")
        c.execute("CREATE INDEX IF NOT EXISTS support_recent ON support_nodes(seen)")


def history(old, now, status, report):
    events = json.loads(old["history"]) if old else []
    previous = json.loads(old["report"]) if old else {}
    if not old or old["state"] != status or previous.get("codes") != report["codes"] or previous.get("v") != report["v"]:
        events.insert(0, [now, status, report["codes"][:5], report["v"]])
    return link.encode([e for e in events if e[0] > now - RETENTION][:20])


def accept(db, uid, username, msg, data, now):
    """Use only the authenticated sender as key. Reject duplicates, out-of-order messages and floods."""
    with db.tx() as c:
        old = db.one("SELECT * FROM support_nodes WHERE id=?", uid)
        if old and msg <= old["msg"]:
            return False
        if data is None:
            c.execute("DELETE FROM support_nodes WHERE id=?", (uid,))
            return bool(old)
        if old and now - old["seen"] < 15:
            return False
        if not old and db.scalar("SELECT COUNT(*) FROM support_nodes") >= MAX_NODES:
            return False
        status = "bad" if data["codes"] else "ok"
        changes = history(old, now, status, data)
        pending = int(not old or old["pending"] or old["history"] != changes)
        c.execute(
            """INSERT INTO support_nodes(id,username,seen,msg,state,report,history,pending)
            VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            username=excluded.username, seen=excluded.seen, msg=excluded.msg, state=excluded.state,
            report=excluded.report, history=excluded.history, pending=excluded.pending""",
            (uid, username, now, msg, status, link.encode(data), changes, pending),
        )
        return True


def sweep(db, now):
    with db.tx() as c:
        c.execute("DELETE FROM support_nodes WHERE seen<=?", (now - RETENTION,))
        c.execute(
            """DELETE FROM support_identity WHERE (removed>0 AND removed<?)
                    OR (removed=0 AND id NOT IN (SELECT id FROM support_nodes))""",
            (now - 1200,),
        )
        for old in db.all("SELECT * FROM support_nodes WHERE state!='lost' AND seen<=?", now - link.TIMEOUT):
            changes = history(old, now, "lost", json.loads(old["report"]))
            c.execute("UPDATE support_nodes SET state='lost',history=?,pending=1 WHERE id=?", (changes, old["id"]))


def application(db):
    app = web.Application(client_max_size=1400)
    limits = {}

    async def health(request):
        return web.Response(text="creator-support-v1")

    async def report(request):
        now = int(time.time())
        key = request.headers.get("X-Real-IP", request.remote)
        if len(limits) >= 4096:
            for k, (t, _) in list(limits.items()):
                if now - t >= 60:
                    limits.pop(k)
        stamp, count = limits.get(key, (now, 0))
        if now - stamp >= 60:
            stamp, count = now, 0
        if count >= 120 or len(limits) >= 4096 and key not in limits:
            raise web.HTTPTooManyRequests()
        limits[key] = (stamp, count + 1)
        auth = request.headers.get("Authorization", "")
        if not re.fullmatch(r"Bearer [0-9a-f]{64}", auth):
            raise web.HTTPUnauthorized()
        if request.content_type != "application/json" or request.headers.get("Content-Encoding"):
            raise web.HTTPBadRequest()
        try:
            item = await request.json()
        except (ValueError, RecursionError, LookupError):
            raise web.HTTPBadRequest() from None
        if (
            type(item) is not dict
            or set(item) != {"name", "seq", "body"}
            or type(item["seq"]) is not int
            or abs(item["seq"] // 1000000 - now) > 600
            or type(item["name"]) is not str
            or not re.fullmatch(r"[a-zA-Z0-9_]{2,29}[bB][oO][tT]", item["name"])
            or type(item["body"]) is not str
        ):
            raise web.HTTPBadRequest()
        parsed = link.decode(item["body"])
        if not parsed:
            raise web.HTTPBadRequest()
        digest = hashlib.sha256(auth.encode()).hexdigest()
        uid = int(digest[:15], 16)
        with db.tx() as c:
            existing = db.one("SELECT * FROM support_identity WHERE id=?", uid)
            if existing and (existing["digest"] != digest or existing["seq"] >= item["seq"]):
                raise web.HTTPConflict()
            if parsed[1] is not None:
                if existing and existing["removed"]:
                    raise web.HTTPConflict()
                if not existing and db.scalar("SELECT COUNT(*) FROM support_identity WHERE born>?", now - 60) >= 30:
                    raise web.HTTPTooManyRequests()
                if not accept(db, uid, item["name"], item["seq"], parsed[1], now):
                    raise web.HTTPTooManyRequests()
            elif existing:
                c.execute("DELETE FROM support_nodes WHERE id=?", (uid,))
            if existing or parsed[1] is not None:
                c.execute(
                    """INSERT INTO support_identity VALUES(?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET seq=excluded.seq,removed=excluded.removed""",
                    (uid, digest, item["seq"], now, now if parsed[1] is None else 0),
                )
        return web.Response(text="accepted")

    app.router.add_get("/health", health)
    app.router.add_post("/v1/report", report)
    return app


async def listen(db):
    runner = web.AppRunner(application(db), access_log=None, auto_decompress=False)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 18751).start()
    except Exception:
        await runner.cleanup()
        raise
    return runner


def summary(db):
    groups = {r["state"]: r["n"] for r in db.all("SELECT state,COUNT(*) n FROM support_nodes GROUP BY state")}
    total = sum(groups.values())
    text = (
        "🛰 <b>Кабинет разработчика</b>\n\n"
        f"Креаторов {total} · 🟢 {groups.get('ok', 0)} · 🔴 {groups.get('bad', 0)} · ⚪ {groups.get('lost', 0)}\n"
        "Нет связи — отчётов не было 15 минут. Причиной может быть и отключение обмена в Telegram.\n\n"
        "Адреса указаны установками. Сверяйте номер установки и логин с владельцем."
    )
    if not total:
        text += "\n\nПроверьте https://support.bnbb.tech/health. Владелец подключается в «Настройки → Помощь разработчика»."
    muted = db.kv_get(link.KEY + "mute") == "1"
    return text, ikb(
        [btn("🔴 Проблемы", "dh:bad:0"), btn("⚪ Нет связи", "dh:lost:0")],
        [btn("Все Креаторы", "dh:all:0"), btn("🟢 В порядке", "dh:ok:0")],
        [btn("🔔 Включить оповещения" if muted else "🔕 Отключить оповещения", "dh:unmute" if muted else "dh:mute")],
        [btn("Обновить", "dh:home"), btn("Назад", "a:main")],
    )


def listing(db, flt, page):
    where = "" if flt == "all" else " WHERE state=?"
    params = () if flt == "all" else (flt,)
    count = db.scalar("SELECT COUNT(*) FROM support_nodes" + where, *params)
    pages = max(1, (count + PAGE - 1) // PAGE)
    page = min(page, pages - 1)
    records = db.all("SELECT * FROM support_nodes" + where + " ORDER BY id LIMIT ? OFFSET ?", *params, PAGE, page * PAGE)
    rows = []
    for row in records:
        version = json.loads(row["report"])["v"]
        title = f"{STATUS[row['state']]} @{row['username']} · {version}"
        rows.append([btn(title, f"dh:card:{row['id']}:{flt}:{page}")])
    rows.append([btn(title, f"dh:{flt}:{p}") for title, p in (("‹ Назад", page - 1), ("Далее ›", page + 1)) if 0 <= p < pages])
    rows.append([btn("Обновить", f"dh:{flt}:{page}"), btn("Кабинет", "dh:home")])
    return f"<b>{FILTERS[flt]}</b> · {count} · стр. {page + 1}/{pages}\nВыберите Креатор.", ikb(*rows)


def card(db, uid, flt, page, events=False):
    row = db.one("SELECT * FROM support_nodes WHERE id=?", uid)
    if not row:
        return listing(db, flt, page)
    text = (
        f"{STATUS[row['state']]} <b>@{row['username']}</b> · установка <code>{uid}</code>\n"
        f"Последний отчёт {link.when(row['seen'])}\n\n"
    )
    if events:
        text += "<b>История изменений</b>\n"
        for stamp, state, codes, version in json.loads(row["history"])[:12]:
            descr = ", ".join(link.LABELS[k] for k in codes[:3]) if state == "bad" else FILTERS[state]
            text += f"{STATUS[state]} {link.when(stamp)} · {version}\n{descr}\n"
    else:
        text += link.details(json.loads(row["report"]))
        text += (
            "\n\nДля помощи откройте бота и нажмите /start. После разрешения владельца "
            "временный доступ к каталогу будет доступен через /admin."
        )
    suffix = f"{uid}:{flt}:{page}"
    return text, ikb(
        [
            btn("Сводка" if events else "История", f"dh:{'card' if events else 'events'}:{suffix}"),
            url_btn("Открыть Креатор", "https://t.me/" + row["username"]),
        ],
        [btn("Обновить", "dh:card:" + suffix), btn("К списку", f"dh:{flt}:{page}")],
    )


async def notify(db, bot, now):
    if db.kv_get(link.KEY + "mute") == "1":
        return
    records = db.all(
        """SELECT * FROM support_nodes WHERE pending=1 AND notified<=?
                        ORDER BY (state='ok'),notified,id LIMIT 10""",
        now - 300,
    )
    if not records:
        return
    lines = ["<b>Креаторы · изменения</b>"]
    for row in records:
        data = json.loads(row["report"])
        reason = ", ".join(link.LABELS[k] for k in data["codes"][:2]) if row["state"] == "bad" else FILTERS[row["state"]]
        lines.append(f"{STATUS[row['state']]} @{row['username']} · {data['v']} · {reason}")
    await bot.send_message(link.DEVELOPER, "\n".join(lines), reply_markup=ikb([btn("Открыть кабинет", "dh:home")]))
    with db.tx() as c:
        c.executemany(
            "UPDATE support_nodes SET pending=0,notified=? WHERE id=? AND msg=? AND state=?",
            [(now, row["id"], row["msg"], row["state"]) for row in records],
        )


async def watch(ctx, bot):
    while True:
        try:
            now = int(time.time())
            sweep(ctx.db, now)
            if enabled(ctx, bot.id):
                await notify(ctx.db, bot, now)
        except Exception:
            pass  # Pending notifications are retried; no exception text is persisted.
        await asyncio.sleep(45)
