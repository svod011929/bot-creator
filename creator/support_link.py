"""Opt-in local health reports. The receiver has no command channel to the installation."""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone

import aiohttp

from creator import diagnostics, staff_access
from creator.ops_monitor import JOBS
from creator.staff_access import GrantError

HUB = 9185664303
DEVELOPER = 9117683931
URL = "https://support.bnbb.tech/v1/report"
RELEASE = "7B.8"
PREFIX = "CreatorHealth/1 "
INTERVAL = 300
TIMEOUT = 900
COUNTS = ("bots", "live", "errors", "missing", "restarting", "queue")
LABELS = {
    **{"job:" + key: title for key, (title, _) in JOBS.items()},
    "socket:sponsor": "Прокси заданий",
    "queue": "Очередь старше 5 минут",
    "child": "Ошибка дочернего бота",
    "missing": "Не все боты запущены",
    "api:tgrass": "Ошибка API TGrass",
    "api:piarflow": "Ошибка API PiarFlow",
    "web": "Mini App не запустился",
    "sample": "Сбой локальной диагностики",
}
KEY = "devsupport:"


def when(ts):
    return datetime.fromtimestamp(ts, timezone(timedelta(hours=3))).strftime("%d.%m %H:%M МСК") if ts else "ещё нет"


def owner(cfg):
    raw = os.environ.get("CREATOR_SUPPORT_OWNER_ID") or os.environ.get("CREATOR_BOT_OWNER_ID", "")
    if raw.isascii() and raw.isdigit() and len(raw) < 17 and int(raw) in cfg.admin_ids:
        return int(raw)
    return next(iter(cfg.admin_ids)) if len(cfg.admin_ids) == 1 else None


def number(db, key):
    raw = db.kv_get(KEY + key) or ""
    return int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 16 else 0


def consent(ctx, bot_id):
    uid = owner(ctx.cfg)
    return bool(uid and bot_id != HUB and ctx.db.kv_get(KEY + "consent") == f"{bot_id}/{uid}")


def bootstrap(ctx, bot_id):
    """Installer consent is consumed once and bound to this bot and its specific owner."""
    if ctx.db.kv_get(KEY + "consent") is not None or bot_id == HUB:
        return
    uid = owner(ctx.cfg)
    if uid and os.getenv("CREATOR_SUPPORT_OPT_IN", "") == f"{bot_id}/{uid}":
        change(ctx, bot_id, uid, "on")


def managed_grant(ctx):
    grant = staff_access.get_grant(ctx.db, DEVELOPER)
    return (
        grant
        if grant.mask == staff_access.OPERATIONS and grant.expires_at and grant.revision == number(ctx.db, "grant")
        else None
    )


def change(ctx, bot_id, actor, action, *, hours=1):
    if hours not in (1, 6, 24):
        raise GrantError("Неверный срок")
    if not actor or actor != owner(ctx.cfg) or bot_id == HUB or action not in ("on", "off", "grant", "revoke"):
        raise PermissionError
    db = ctx.db
    with db.tx():
        enabled = consent(ctx, bot_id)
        if action in ("grant", "on") and enabled != (action == "grant"):
            raise GrantError("Состояние изменилось. Откройте настройки заново.")
        if action == "grant":
            prior = staff_access.get_grant(db, DEVELOPER)
            stamp = int(time.time())
            if prior.active(stamp):
                raise GrantError("Уже есть права. Проверьте раздел «Команда и права».")
            grant = staff_access.save_grant(
                db, ctx.cfg, actor, DEVELOPER, staff_access.OPERATIONS, prior.revision, stamp + hours * 3600, ts=stamp
            )
            db.kv_set(KEY + "grant", str(grant.revision))
        if action in ("revoke", "off"):
            grant = managed_grant(ctx)
            if grant and grant.active(int(time.time())):
                staff_access.save_grant(db, ctx.cfg, actor, DEVELOPER, 0, grant.revision, None)
            db.kv_set(KEY + "grant", "0")
        if action in ("grant", "revoke") and db.kv_get(KEY + "ticket"):
            db.kv_set(KEY + "answer", "closed")
        if action in ("on", "off"):
            if action == "on":
                db.kv_set(KEY + "secret", secrets.token_hex(32))
            db.kv_set(KEY + "consent", f"{bot_id}/{actor}" if action == "on" else "off")
            db.kv_set(KEY + "forget", str(bot_id) if action == "off" and enabled else "0")
            for key in ("ack", "sent", "last", "attempt", "error", "ticket", "deadline", "answer", "invited"):
                db.kv_set(KEY + key, "")
        db.kv_set(KEY + "revision", secrets.token_hex(6))
        db.log_admin(actor, "developer_support", action, f"recipient={HUB}")


CAUSES = {
    "token": ("Токен отклонён", "Проверьте токен в BotFather и обновите его у бота."),
    "conflict": ("Конфликт запуска", "Проверьте второй экземпляр и webhook этого же бота."),
    "db": ("Ошибка базы", "Проверьте свободное место, права на файл и блокировки SQLite."),
    "network": ("Нет ответа Telegram", "Проверьте доступ VPS к api.telegram.org и повторите запуск."),
    "crash": ("Частые падения", "Посмотрите журнал первого сбоя на сервере владельца."),
    "worker": ("Ошибка рабочего процесса", "Проверьте ресурсы сервера и состояние процесса."),
    "other": ("Причина не определена", "Проверьте журнал на сервере владельца."),
}
TIPS = {
    "web": "Проверьте локальный порт Mini App и прокси на сервере.",
    "socket:sponsor": "Проверьте локальный прокси спонсоров и права на сокет.",
    "api:tgrass": "Проверьте ключ и доступность API TGrass в настройках фабрики.",
    "api:piarflow": "Проверьте подключение в разделе «Фабрики и ОП → PiarFlow».",
    "job:payouts": "Сверьте журнал выплат с провайдером до повтора операции.",
    "queue": "Откройте очередь запуска и проверьте самую старую задачу.",
    "missing": "Сверьте статус и желаемый запуск в списке ботов.",
    "sample": "Проверьте журнал службы и доступ к базе.",
}
ANSWERS = {
    "none": "",
    "sent": "Запрос отправлен владельцу",
    "declined": "Владелец отказал",
    "granted": "Чтение каталога разрешено",
    "closed": "Доступ завершён",
    "expired": "Срок запроса истёк",
}


def classify(raw):
    text = (raw or "").lower()
    for code, patterns in (
        ("token", ("неверный токен", "unauthorized", "invalid token", "token is invalid", "token revoked")),
        ("conflict", ("telegramconflict", "conflict:", "other getupdates", "конфликт")),
        ("db", ("sqlite", "database is", "database disk", "базы данных")),
        ("network", ("telegramnetwork", "api.telegram.org", "telegramservererror")),
        ("crash", ("частые падения",)),
        ("worker", ("worker",)),
    ):
        if any(s in text for s in patterns):
            return code
    return "other"


def extra_data(ctx, stopped):
    causes = {}
    for row in ctx.db.all("SELECT substr(last_error,1,400) err FROM bots WHERE deleted=0 AND status='error'"):
        code = classify(row["err"])
        causes[code] = causes.get(code, 0) + 1
    db = ctx.db
    ticket = db.kv_get(KEY + "ticket") or ""
    result = db.kv_get(KEY + "answer") or "none"
    grant = managed_grant(ctx)
    now = int(time.time())
    until = grant.expires_at if grant and grant.active(now) else 0
    if result == "granted" and not until:
        result = "closed"
    if result == "sent" and number(db, "deadline") <= now:
        result = "expired"
    return dict(stopped=stopped, causes=causes, ticket=ticket, result=result, until=until)


def valid_extra(x):
    return (
        isinstance(x, dict)
        and set(x) == {"stopped", "causes", "ticket", "result", "until"}
        and type(x["stopped"]) is int
        and 0 <= x["stopped"] <= 10000000
        and type(x["until"]) is int
        and 0 <= x["until"] < 4102444800
        and isinstance(x["ticket"], str)
        and re.fullmatch(r"(?:[a-f0-9]{16})?", x["ticket"])
        and isinstance(x["result"], str)
        and x["result"] in ANSWERS
        and isinstance(x["causes"], dict)
        and all(k in CAUSES and type(v) is int and 0 < v <= 10000000 for k, v in x["causes"].items())
    )


def guidance(data):
    lines = []
    for reason, n in data.get("extra", {}).get("causes", {}).items():
        title, tip = CAUSES[reason]
        lines.append(f"<b>{title} × {n}</b>\n{tip}")
    for code in data["codes"]:
        if code == "child" and lines and data.get("extra", {}).get("causes"):
            continue
        tip = TIPS.get(code, "Сверьте статус в локальной диагностике и журнале службы.")
        lines.append(f"<b>{LABELS[code]}</b>\n{tip}")
    return "\n\n".join(lines) or "Активных ошибок по последнему отчёту нет."


async def invite(ctx, bot, header):
    from creator.keyboards import btn, ikb

    db = ctx.db
    if not isinstance(header, str) or not re.fullmatch(r"[a-f0-9]{16}:[0-9]{10}", header):
        return
    ticket, expires = header.split(":")
    now = int(time.time())
    if not consent(ctx, bot.id) or not now < int(expires) <= now + 1860 or db.kv_get(KEY + "ticket") == ticket:
        return
    if now - number(db, "invited") < 1800:
        return
    uid = owner(ctx.cfg)
    revision = db.kv_get(KEY + "revision")
    keyboard = ikb([btn(f"{h} ч", f"ds:reply:{ticket}:{h}") for h in (1, 6, 24)], [btn("Отклонить", f"ds:reply:{ticket}:0")])
    await bot.send_message(
        uid,
        "🔐 Разработчик 9117683931 запрашивает чтение каталога ботов. "
        "Будут видны ID, логины, шаблоны, статусы и категории ошибок. "
        "Без изменения настроек и финансов. Сначала разработчик должен запустить ваш бот. "
        f"Выберите срок до {when(int(expires))}. Отозвать доступ можно в «Помощи разработчика».",
        reply_markup=keyboard,
    )
    if consent(ctx, bot.id) and owner(ctx.cfg) == uid and revision == db.kv_get(KEY + "revision"):
        with db.tx():
            for k, v in dict(ticket=ticket, deadline=expires, answer="sent", invited=str(now)).items():
                db.kv_set(KEY + k, v)


def decide(ctx, bot_id, actor, ticket, hours):
    db = ctx.db
    with db.tx():
        if (
            not actor
            or actor != owner(ctx.cfg)
            or not consent(ctx, bot_id)
            or hours not in (0, 1, 6, 24)
            or db.kv_get(KEY + "ticket") != ticket
            or db.kv_get(KEY + "answer") != "sent"
            or number(db, "deadline") <= int(time.time())
        ):
            raise GrantError("Запрос уже закрыт или устарел.")
        if hours:
            change(ctx, bot_id, actor, "grant", hours=hours)
        db.kv_set(KEY + "answer", "granted" if hours else "declined")
        db.log_admin(actor, "support_request", str(DEVELOPER), f"hours={hours}")


def snapshot(ctx):
    extra = None
    try:
        fleet = diagnostics.fleet(ctx.db, ctx.sup)
        queue = diagnostics.runtime_queue(ctx.db)
        codes = set(diagnostics.current_issues(ctx)) & LABELS.keys()
        if fleet.errors:
            codes.add("child")
        if fleet.missing:
            codes.add("missing")
        if ctx.cfg.miniapp_url and not ctx.miniapp_ready:
            codes.add("web")
        for key in ("tgrass", "piarflow"):
            item = ctx.ops.provider(key)
            if item and item.outcome == "error" and item.age < 900:
                codes.add("api:" + key)
        extra = extra_data(ctx, fleet.stopped)
        counts = (fleet.total, fleet.live, fleet.errors, len(fleet.missing), fleet.restarting, queue.pending)
    except Exception:
        counts = (0,) * len(COUNTS)
        codes = {"sample"}
    return dict(zip(COUNTS, counts, strict=True), v=RELEASE, codes=sorted(codes)) | ({"extra": extra} if extra else {})


def encode(report):
    return json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def decode(text):
    """Only finite labels and bounded integers. No free text, URLs, Telegram IDs or logs."""
    if len(text) > 900 or not text.startswith(PREFIX):
        return None
    nonce, _, body = text[len(PREFIX) :].partition(" ")
    if not re.fullmatch("[a-f0-9]{24}", nonce):
        return None
    if body == "forget":
        return nonce, None
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) - {"extra"} != {*COUNTS, "v", "codes"}:
        return None
    if "extra" in data and not valid_extra(data["extra"]):
        return None
    if not re.fullmatch(r"[1-9][0-9]?[A-Z]\.[0-9]{1,3}(?:\.[0-9]{1,3})?", str(data["v"])):
        return None
    if any(type(data[k]) is not int or not 0 <= data[k] <= 10_000_000 for k in COUNTS):
        return None
    codes = data["codes"]
    if not isinstance(codes, list) or not all(isinstance(k, str) and k in LABELS for k in codes):
        return None
    if sorted(set(codes)) != codes or encode(data) != body:
        return None
    return nonce, data


def details(data):
    codes = data["codes"]
    problems = "\n".join("• " + LABELS[k] for k in codes) or "Ошибок не обнаружено"
    if "sample" in codes:
        return f"Версия {data['v']} · данные недоступны\n{problems}"
    return (
        f"Версия {data['v']} · работают {data['live']} из {data['bots']}\n"
        f"Остановлены {data.get('extra', {}).get('stopped', '— нет данных')}\n"
        f"С ошибкой {data['errors']} · перезапуск {data['restarting']}\n"
        f"Не запустились {data['missing']} · в очереди {data['queue']}\n\n{problems}"
    )


async def post(secret, payload):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=9), trust_env=False) as session:
        async with session.post(URL, json=payload, headers={"Authorization": "Bearer " + secret}, allow_redirects=False) as res:
            if res.status == 400:
                report = decode(payload["body"])
                if report and report[1] and "extra" in report[1]:
                    nonce, data = report
                    del data["extra"]
                    return await post(secret, dict(payload, body=PREFIX + nonce + " " + encode(data)))
            if res.status == 200 and await res.read() == b"accepted":
                return res.headers.get("X-Creator-Request") or True
            return False


async def deliver(ctx, bot, force=False):
    db = ctx.db
    async with ctx.support_lock:
        enabled = consent(ctx, bot.id)
        if not enabled and number(db, "forget") != bot.id:
            return False
        now = int(time.time())
        if now - number(db, "attempt") < 16:
            return False
        body = encode(snapshot(ctx)) if enabled else "forget"
        if not force and now - number(db, "ack") < INTERVAL and db.kv_get(KEY + "last") == body:
            return False
        revision = db.kv_get(KEY + "revision")
        secret = db.kv_get(KEY + "secret")
        if not secret:
            return False
        db.kv_set(KEY + "attempt", str(now))
        payload = {"name": ctx.bot_username, "seq": time.time_ns() // 1000, "body": PREFIX + secrets.token_hex(12) + " " + body}
        try:
            ok = await post(secret, payload)
        except Exception:
            ok = False
        if db.kv_get(KEY + "revision") != revision:
            return False
        with db.tx():
            db.kv_set(KEY + "error", "" if ok else "1")
            if ok:
                db.kv_set(KEY + "last", body if enabled else "")
                db.kv_set(KEY + "ack", str(now))
                if not enabled:
                    db.kv_set(KEY + "forget", "0")
                    db.kv_set(KEY + "secret", "")
        if enabled and isinstance(ok, str):
            await invite(ctx, bot, ok)
        return bool(ok)


async def reporter(ctx, bot):
    while True:
        try:
            await deliver(ctx, bot)
        except Exception:
            pass  # Keep the host running even during a local database failure.
        await asyncio.sleep(60)


def offer_update(cfg, conn, ask):
    """Offer opt-in once per interactive update, without locking the DB during user input."""
    uid = owner(cfg)
    raw = cfg.bot_token.partition(":")[0]
    if not raw.isdecimal() or not 0 < int(raw) < 2**52:
        return
    bot_id = int(raw)
    if bot_id == HUB:
        return
    if not uid:
        print("Для подключения укажите владельца в CREATOR_SUPPORT_OWNER_ID и откройте «Помощь разработчика».")
        return

    def state():
        return dict(conn.execute("SELECT key,value FROM kv WHERE key LIKE 'devsupport:%'"))

    before = state()
    if before.get(KEY + "consent") == f"{bot_id}/{uid}":
        print("✓ Отчёты разработчику уже подключены. Настройки сохранены.")
        return
    if before.get(KEY + "forget", "0") not in ("0", ""):
        print("Отключение ещё обрабатывается. Новые отчёты не отправляются.")
        return
    print(
        "\n  ПОМОЩЬ РАЗРАБОТЧИКА  ·  по желанию\n"
        "  Получатель — @DDDCReatorBot (9117683931) на support.bnbb.tech\n"
        "  Каждые 5 минут и при изменениях — логин, номер установки, версия,\n"
        "  счётчики ботов, размер очереди и категории сбоев. Сервер видит IP.\n"
        "  До 20 событий за 30 дней. Без токенов Telegram, переписок и балансов.\n"
        "  Доступ к админке не выдаётся. Отключение в /admin → Ещё → Настройки → Помощь разработчика."
    )
    if ask("  Подключить отчёты? [да/НЕТ]  ").strip().lower() not in ("да", "yes"):
        print("Отчёты остались выключены.")
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if state() != before:
            print("Настройки изменились в Telegram. Проверьте раздел «Помощь разработчика».")
            return
        values = dict(
            consent=f"{bot_id}/{uid}",
            secret=secrets.token_hex(32),
            revision=secrets.token_hex(6),
            forget="0",
            ack="",
            ticket="",
            deadline="",
            answer="",
            invited="",
            last="",
            attempt="",
            error="",
        )
        conn.executemany(
            "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            [(KEY + key, value) for key, value in values.items()],
        )
        conn.execute(
            "INSERT INTO admin_actions(admin_id,action,target,detail,created_at) VALUES(?,?,?,?,?)",
            (uid, "developer_support", "on", f"source=updater;recipient={HUB}", int(time.time())),
        )
    print("✓ Отчёты включены. В течение минуты Креатор попробует отправить первую сводку.")


def update_prompt():
    import sqlite3
    import sys
    from contextlib import closing

    from creator.config import load_config

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return
    cfg = load_config()
    with closing(sqlite3.connect(cfg.db_path.resolve().as_uri() + "?mode=rw", uri=True, timeout=4)) as conn:
        offer_update(cfg, conn, input)


if __name__ == "__main__":
    try:
        update_prompt()
    except (Exception, KeyboardInterrupt):
        print("Настройка отчётов прервана. Проверьте выбор в админке. Обновление уже установлено.")
