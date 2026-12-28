"""Owner-scoped RefStars payout accounts. No API credentials leave the creator."""

import json
import re
import secrets
from contextlib import contextmanager
from decimal import Decimal

import aiohttp

from child import rs29 as pay
from child.db import ChildDB
from child.files import read_config, strict_settings
from child.rs27 import check
from creator.secretbox import box_for, decrypt, encrypt

BASE = "https://api.fragapi.com/v1"


class Frag:
    def __init__(self, key):
        self.key = key

    async def request(self, method, path, **options):
        # Fixed origin, no redirects, no middleware retries for purchases.
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25), trust_env=False) as session:
            async with session.request(
                method, BASE + path, headers={"Authorization": "Bearer " + self.key}, allow_redirects=False, **options
            ) as response:
                if response.status != 200:
                    raise RuntimeError("provider_status")
                raw = await response.read()
                if len(raw) > 1048576:
                    raise RuntimeError("provider_size")
                obj = json.loads(raw, parse_float=Decimal)
                if not isinstance(obj, dict) or obj.get("error"):
                    raise RuntimeError("provider_response")
                return obj

    async def balance(self):
        data = await self.request("GET", "/users/me")
        check(data.get("balanceCurrency") == "usdt", "Требуется аккаунт FragAPI с балансом USDT.")
        value = Decimal(str(data["balance"]))
        check(value.is_finite() and 0 <= value < 10**13)
        return value

    async def recipient(self, username, count):
        check(re.fullmatch("[a-zA-Z0-9_]{1,32}", username))
        data = await self.request("GET", "/stars/recipient/" + username, params={"quantity": count})
        return bool(data.get("recipient"))

    async def buy(self, username, count):
        data = await self.request("POST", "/stars/buy", json={"username": username, "quantity": count, "showSender": False})
        ref = data.get("transactionId")
        check(isinstance(ref, str) and re.fullmatch(r"[a-zA-Z0-9_:.+/=-]{1,150}", ref))
        check(isinstance(data.get("messageHash"), str) and data["messageHash"])
        amount = Decimal(str(data["amount"]))
        check(amount.is_finite() and 0 < amount < 10**13)
        return ref, str(amount), data["messageHash"][:200]


def owned(db, bid, uid):
    b = db.bot(bid)
    check(b and b["template"] == "starbot" and b["owner_id"] == uid and not b["deleted"], "Нет доступа к этому боту.")
    return b


def binding(cfg, db, bid, uid):
    b = owned(db, bid, uid)
    d = cfg.bots_dir / str(bid)
    check(
        not any(
            p.is_symlink()
            for p in (
                cfg.bots_dir,
                d,
                d / "config.json",
                d / "settings.json",
                d / "bot.db",
                d / "bot.db-wal",
                d / "bot.db-shm",
                d / "bot.db-journal",
            )
        )
    )
    c = read_config(d)
    check(
        c.get("owner_id") == uid
        and c.get("bot_id") == bid
        and c.get("template") == "starbot"
        and c.get("token") == b["token"]
        and (d / "bot.db").is_file(),
        "Запустите бота и обновите конфигурацию.",
    )
    return b


@contextmanager
def child(cfg, db, bid, uid):
    binding(cfg, db, bid, uid)
    bot_db = ChildDB.open_existing(cfg.bots_dir / str(bid) / "bot.db", writable=True)
    try:
        bot_db.conn.execute("PRAGMA busy_timeout=350")
        check(
            bot_db._meta("money_unit") == "minor"
            and bot_db.scalar("SELECT count(*) FROM sqlite_master WHERE name='rs29_public' AND type='table'"),
            "Сначала запустите RefStars после обновления.",
        )
        yield bot_db
    finally:
        bot_db.conn.close()


def account(db, bid, uid, create=False):
    owned(db, bid, uid)
    if create:
        with db.tx() as c:
            c.execute("INSERT OR IGNORE INTO rs29_accounts(bot_id,owner,epoch) VALUES(?,?,?)", (bid, uid, secrets.token_hex(12)))
    row = db.one("SELECT * FROM rs29_accounts WHERE bot_id=? AND owner=?", bid, uid)
    check(row, "Откройте настройки заново.")
    return row


def active_currency(cfg, bid):
    return strict_settings(cfg.bots_dir / str(bid)).get("currency", "⭐") == "⭐"


def change(cfg, db, bid, uid, revision, **fields):
    check(set(fields) <= {"stars", "gifts", "channel", "mt_secret", "credential", "ticket", "expires"})
    with child(cfg, db, bid, uid) as d, db.tx() as c, d.tx():
        old = account(db, bid, uid)
        check(old["revision"] == revision, "Настройки уже изменились. Обновите экран.")
        if "credential" in fields:
            fields.update(stars=0, ticket=None, expires=0)
        if "mt_secret" in fields:
            fields.update(gifts=0, ticket=None, expires=0)
            pay.cache(d, [])
            pay.record(d, "mt", actor=uid, note="подключён" if fields["mt_secret"] else "отключён")
        if "channel" in fields:
            fields["floor"] = d.scalar("SELECT coalesce(max(id),0) FROM withdrawals")
            d.exec("UPDATE rs29_posts SET state='cancelled' WHERE state='ready'")
        if fields.get("stars") or fields.get("gifts"):
            check(active_currency(cfg, bid), "Выберите валюту ⭐ в настройках RefStars.")
        merged = {**dict(old), **fields}
        check(not merged["stars"] or merged["credential"], "Сначала подключите FragAPI.")
        check(not merged["gifts"] or merged["mt_secret"], "Подключите личный аккаунт.")
        if fields.get("gifts"):
            check(d.scalar("SELECT count(*) FROM rs29_catalog"), "Обновите каталог подарков.")
        for method, flag in pay.FLAGS.items():
            if not merged[flag]:
                for job in d.all("SELECT withdrawal_id FROM payout_jobs WHERE status='queued' AND method=?", method):
                    pay.hold(d, job[0], "changed")
        assignments = ", ".join(k + "=?" for k in fields)
        c.execute(f"UPDATE rs29_accounts SET {assignments},revision=revision+1 WHERE bot_id=?", (*fields.values(), bid))
        d.exec(
            """INSERT OR REPLACE INTO rs29_public(id,owner,epoch,stars,gifts,channel,floor)
                  VALUES(1,?,?,?,?,?,?)""",
            uid,
            old["epoch"],
            merged["stars"],
            merged["gifts"],
            merged["channel"],
            merged["floor"],
        )
        summary = f"Stars {merged['stars']} · подарки {merged['gifts']} · канал {merged['channel'] or '—'}"
        pay.record(d, "settings", actor=uid, note=summary)
        if "credential" in fields:
            pay.record(d, "account", actor=uid, note="подключён" if fields["credential"] else "отключён")


def issue(db, bid, uid, mode="mt"):
    check(mode in ("mt", "frag"))
    ticket = ("M" if mode == "mt" else "F") + secrets.token_urlsafe(24)[1:]
    with db.tx() as c:
        account(db, bid, uid)
        c.execute("UPDATE rs29_accounts SET ticket=?,expires=? WHERE bot_id=?", (ticket, pay.now() + 300, bid))
    return ticket


def client(cfg, row):
    decoded = json.loads(decrypt(box_for(cfg.data_dir, cfg.owner_payout_key), row["credential"]))
    check(decoded[:3] == [row["bot_id"], row["owner"], row["epoch"]])
    return Frag(decoded[3])


async def connect(cfg, db, uid, body, verify):
    bid = body.get("bot_id")
    key = body.get("key")
    check(type(bid) is int and 0 < bid < 2**63 and isinstance(key, str) and re.fullmatch(r"[!-~]{12,1024}", key))
    check(not re.match(r"^\d+:", key) and isinstance(body.get("ticket"), str))

    def valid():
        r = account(db, bid, uid)
        check(r["ticket"] and r["ticket"] == body["ticket"] and r["expires"] > pay.now() and verify() == uid)
        return r

    row = valid()
    try:
        value = await Frag(key).balance()
    except Exception:
        return {"ok": False, "message": "Проверьте токен, доступ user:read и баланс в валюте USDT."}
    check(row["revision"] == valid()["revision"])
    box = box_for(cfg.data_dir, cfg.owner_payout_key)
    secret = encrypt(box, json.dumps([bid, uid, row["epoch"], key]))
    change(cfg, db, bid, uid, row["revision"], credential=secret)
    return {"ok": True, "message": f"FragAPI подключён. Доступно {value} USDT. Закройте окно и включите Stars в админке."}


async def channel(bot, uid, raw):
    info = await bot.get_chat(raw)
    check(info.type == "channel", "Нужен канал Telegram.")
    member = await bot.get_chat_member(info.id, uid)
    me = await bot.get_chat_member(info.id, bot.id)
    check(
        member.status in ("creator", "administrator") and (member.status == "creator" or member.can_post_messages),
        "У владельца нет права публикации.",
    )
    check(me.status == "administrator" and me.can_post_messages, "Разрешите боту публиковать сообщения в канале.")
    return info.id
