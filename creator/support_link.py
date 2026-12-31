"""Opt-in local health reports. The receiver has no command channel to the installation."""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone

import aiohttp

from creator import diagnostics, staff_access
from creator.ops_monitor import JOBS
from creator.staff_access import GrantError

HUB = 9185664303
DEVELOPER = 9117683931
URL = "https://support.bnbb.tech/v1/report"
RELEASE = "7B.6"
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
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%d.%m %H:%M UTC") if ts else "ещё нет"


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


def change(ctx, bot_id, actor, action):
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
                db, ctx.cfg, actor, DEVELOPER, staff_access.OPERATIONS, prior.revision, stamp + 3600, ts=stamp
            )
            db.kv_set(KEY + "grant", str(grant.revision))
        if action in ("revoke", "off"):
            grant = managed_grant(ctx)
            if grant and grant.active(int(time.time())):
                staff_access.save_grant(db, ctx.cfg, actor, DEVELOPER, 0, grant.revision, None)
            db.kv_set(KEY + "grant", "0")
        if action in ("on", "off"):
            if action == "on":
                db.kv_set(KEY + "secret", secrets.token_hex(32))
            db.kv_set(KEY + "consent", f"{bot_id}/{actor}" if action == "on" else "off")
            db.kv_set(KEY + "forget", str(bot_id) if action == "off" and enabled else "0")
            for key in ("ack", "sent", "last", "attempt", "error"):
                db.kv_set(KEY + key, "")
        db.kv_set(KEY + "revision", secrets.token_hex(6))
        db.log_admin(actor, "developer_support", action, f"recipient={HUB}")


def snapshot(ctx):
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
        counts = (fleet.total, fleet.live, fleet.errors, len(fleet.missing), fleet.restarting, queue.pending)
    except Exception:
        counts = (0,) * len(COUNTS)
        codes = {"sample"}
    return dict(zip(COUNTS, counts, strict=True), v=RELEASE, codes=sorted(codes))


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
    if not isinstance(data, dict) or set(data) != {*COUNTS, "v", "codes"}:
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
        f"С ошибкой {data['errors']} · перезапуск {data['restarting']}\n"
        f"Не запустились {data['missing']} · в очереди {data['queue']}\n\n{problems}"
    )


async def post(secret, payload):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=9), trust_env=False) as session:
        async with session.post(URL, json=payload, headers={"Authorization": "Bearer " + secret}, allow_redirects=False) as res:
            return res.status == 200 and await res.content.read(64) == b"accepted"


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
        return ok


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
