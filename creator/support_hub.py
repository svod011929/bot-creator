"""Receive bounded, aggregate health data in the developer's own Telegram bot only."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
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
        c.execute("CREATE TABLE IF NOT EXISTS support_requests(id INTEGER PRIMARY KEY,ticket TEXT,created INTEGER)")
        c.execute("CREATE INDEX IF NOT EXISTS support_recent ON support_nodes(seen)")


def history(old, now, status, report):
    events = json.loads(old["history"]) if old else []
    previous = json.loads(old["report"]) if old else {}
    if (
        previous.get("extra", {}).get("causes") != report.get("extra", {}).get("causes")
        or not old
        or old["state"] != status
        or previous.get("codes") != report["codes"]
        or previous.get("v") != report["v"]
    ):
        events.insert(0, [now, status, report["codes"][:5], report["v"], report.get("extra", {}).get("causes", {})])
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
        pending = 2 if not old else old["pending"]
        if old:
            previous = json.loads(old["report"]).get("extra", {})
            extra = data.get("extra", {})
            if old["state"] == "lost":
                pending = 5
            elif old["state"] == "bad" and status == "ok":
                pending = 3
            elif (
                extra.get("result") in ("declined", "granted", "expired", "closed") and previous.get("result") != extra["result"]
            ):
                pending = 4
            elif old["history"] != changes and not pending:
                pending = 1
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
        c.execute("DELETE FROM support_requests WHERE id NOT IN (SELECT id FROM support_nodes)")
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
                c.execute("DELETE FROM support_requests WHERE id=?", (uid,))
                c.execute("DELETE FROM support_nodes WHERE id=?", (uid,))
            if existing or parsed[1] is not None:
                c.execute(
                    """INSERT INTO support_identity VALUES(?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET seq=excluded.seq,removed=excluded.removed""",
                    (uid, digest, item["seq"], now, now if parsed[1] is None else 0),
                )
        headers = {}
        req = db.one("SELECT * FROM support_requests WHERE id=?", uid)
        extra = (parsed[1] or {}).get("extra")
        if req and extra and not extra["until"] and req["created"] + 1800 > now and extra["ticket"] != req["ticket"]:
            headers["X-Creator-Request"] = req["ticket"] + ":" + str(req["created"] + 1800)
        return web.Response(text="accepted", headers=headers)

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


def outdated(v):
    def parts(value):
        m = re.fullmatch(r"(\d+)([A-Z])\.(\d+)(?:\.(\d+))?", value)
        return int(m[1]), m[2], int(m[3]), int(m[4] or 0)

    return parts(v) < parts(link.RELEASE)


def request_access(db, uid, now):
    with db.tx() as c:
        node = db.one("SELECT * FROM support_nodes WHERE id=?", uid)
        if not node or node["seen"] <= now - link.TIMEOUT:
            return "Дождитесь свежего отчёта."
        extra = json.loads(node["report"]).get("extra")
        if not extra:
            return "Нужен расширенный отчёт 7Б.8."
        if extra["until"] > now:
            return "Доступ уже открыт."
        req = db.one("SELECT created FROM support_requests WHERE id=?", uid)
        if req and req["created"] + 3600 > now:
            return "Запрос возможен раз в час."
        c.execute("INSERT OR REPLACE INTO support_requests VALUES(?,?,?)", (uid, secrets.token_hex(8), now))
    return "Запрос в очереди до следующего отчёта. Владелец решает, давать ли доступ."


def summary(db):
    groups = {r["state"]: r["n"] for r in db.all("SELECT state,COUNT(*) n FROM support_nodes GROUP BY state")}
    total = sum(groups.values())
    reports = [json.loads(r["report"]) for r in db.all("SELECT report FROM support_nodes WHERE state!='lost'")]
    valid = [d for d in reports if "sample" not in d["codes"]]
    stopped = sum(d["extra"]["stopped"] for d in valid if "extra" in d)
    coverage = sum("extra" in d for d in valid)
    text = (
        f"🛰 <b>Кабинет разработчика</b> · {total}\n"
        f"🟢 В порядке {groups.get('ok', 0)} · 🔴 Проблемы {groups.get('bad', 0)}\n"
        f"⚪ Нет связи 15 мин и дольше · {groups.get('lost', 0)}\n\n"
        f"<b>Свежие данные о ботах · {len(valid)} из {total} установок</b>\n"
        f"Работают {sum(d['live'] for d in valid)} из {sum(d['bots'] for d in valid)} · сбои {sum(d['errors'] for d in valid)}\n"
        f"Остановлены {stopped if coverage else '—'} · данные от {coverage} установок\n"
        f"Требуют обновления среди подключённых · {sum(outdated(d['v']) for d in reports)}"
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
        if outdated(version):
            title += " ↑"
        rows.append([btn(title, f"dh:card:{row['id']}:{flt}:{page}")])
    rows.append([btn(title, f"dh:{flt}:{p}") for title, p in (("‹ Назад", page - 1), ("Далее ›", page + 1)) if 0 <= p < pages])
    rows.append([btn("Обновить", f"dh:{flt}:{page}"), btn("Кабинет", "dh:home")])
    return f"<b>{FILTERS[flt]}</b> · {count} · стр. {page + 1}/{pages}\nВыберите Креатор.", ikb(*rows)


def card(db, uid, flt, page, events=False, mode="card"):
    row = db.one("SELECT * FROM support_nodes WHERE id=?", uid)
    if not row:
        return listing(db, flt, page)
    text = (
        f"{STATUS[row['state']]} <b>@{row['username']}</b> · установка <code>{uid}</code>\n"
        f"Последний отчёт {link.when(row['seen'])}\n\n"
    )
    data = json.loads(row["report"])
    now = int(time.time())
    age = max(0, now - row["seen"]) // 60
    text += f"{age} мин назад · {data['v']}" + (" ↑ доступно обновление" if outdated(data["v"]) else "") + "\n"
    if row["state"] == "lost":
        text += "⚪ Связь потеряна. Ниже последний отчёт.\n"
    extra = data.get("extra")
    suffix = f"{uid}:{flt}:{page}"
    rows = []
    if events or mode == "events":
        mode = "events"
        text += "<b>История изменений</b>\n"
        for stamp, state, codes, version, *more in json.loads(row["history"])[:12]:
            descr = ", ".join(link.LABELS[k] for k in codes[:3]) if state == "bad" else FILTERS[state]
            if more and more[0] and state == "bad":
                descr += ", " + ", ".join(link.CAUSES[k][0] for k in list(more[0])[:2])
            text += f"{STATUS[state]} {link.when(stamp)} · {version}\n{descr}\n"
    elif mode == "errors":
        text += "\n" + link.guidance(data)
    elif mode == "diag":
        text += link.details(data) + "\n\nСчётчики могут пересекаться. Логин указан установкой. Сверьте номер с владельцем."
    else:
        mode = "card"
        if "sample" in data["codes"]:
            text += "\nДиагностика недоступна"
        else:
            text += f"\nРаботают {data['live']} из {data['bots']} · с ошибкой {data['errors']}\n"
            text += f"Остановлены {extra['stopped'] if extra else '— нет данных'} · перезапуск {data['restarting']}\n"
            text += f"Не запустились {data['missing']} · очередь {data['queue']}\n"
            text += "\n".join("• " + link.LABELS[k] for k in data["codes"][:3]) or "Ошибок нет"
            if extra and extra["causes"]:
                text += "\n" + ", ".join(f"{link.CAUSES[k][0]} × {v}" for k, v in extra["causes"].items())
        if extra:
            req = db.one("SELECT * FROM support_requests WHERE id=?", uid)
            text += "\n\n"
            if extra["until"] > now:
                text += "Каталог доступен через /admin до " + link.when(extra["until"])
            elif req and req["created"] + 1800 > now and req["ticket"] != extra["ticket"]:
                text += "Запрос ожидает доставки до " + link.when(req["created"] + 1800)
            else:
                if req and req["ticket"] == extra["ticket"]:
                    label = link.ANSWERS[extra["result"]]
                    if extra["result"] == "sent" and req["created"] + 1800 <= now:
                        label = link.ANSWERS["expired"]
                    text += label + "\n"
                if now - row["seen"] < link.TIMEOUT and (not req or req["created"] + 3600 <= now):
                    text += "Сверьте логин с владельцем и нажмите /start в его боте перед запросом."
                    rows.append([btn("🔐 Запросить доступ", "dh:ask:" + suffix)])
        else:
            text += "\n\nДля запроса нужен расширенный отчёт 7Б.8."
        rows.append([btn("Ошибки и советы", "dh:errors:" + suffix), btn("Диагностика", "dh:diag:" + suffix)])
        rows.append([btn("История", "dh:events:" + suffix), url_btn("Открыть Креатор", "https://t.me/" + row["username"])])
    if mode != "card":
        rows.append([btn("К карточке", "dh:card:" + suffix)])
    rows.append([btn("Обновить", f"dh:{mode}:" + suffix), btn("К списку", f"dh:{flt}:{page}")])
    return text, ikb(*rows)


async def notify(db, bot, now):
    if db.kv_get(link.KEY + "mute") == "1":
        return
    records = db.all(
        """SELECT * FROM support_nodes WHERE pending>0 AND notified<=?
                        ORDER BY (state='ok'),notified,id LIMIT 10""",
        now - 300,
    )
    if not records:
        return
    lines = ["<b>Креаторы · изменения</b>"]
    for row in records:
        data = json.loads(row["report"])
        reason = ", ".join(link.LABELS[k] for k in data["codes"][:2]) if row["state"] == "bad" else FILTERS[row["state"]]
        label = {
            2: "Подключён",
            3: "Проблемы устранены",
            4: link.ANSWERS.get(data.get("extra", {}).get("result"), ""),
            5: "Связь восстановлена",
        }.get(row["pending"], "")
        if label:
            reason = label + " · " + reason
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
