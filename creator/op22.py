"""One rotating paid subscription per visitor and site per day."""

import asyncio

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

from child import ads
from creator import ad_network as net
from creator.db import now


def setup(db):
    db.exec("CREATE TABLE IF NOT EXISTS op_orders(campaign INTEGER PRIMARY KEY)")
    db.exec("CREATE TABLE IF NOT EXISTS op_sites(bot INTEGER PRIMARY KEY)")
    db.exec("""CREATE TRIGGER IF NOT EXISTS op_reset AFTER DELETE ON net_sites BEGIN
    DELETE FROM op_sites WHERE bot=OLD.bot; END""")
    db.exec("""CREATE TABLE IF NOT EXISTS op_visit(bot INTEGER,uid INTEGER,owner INTEGER,cid INTEGER,
      expires INTEGER,checked INTEGER,seen INTEGER DEFAULT 0,paid INTEGER,lost INTEGER,PRIMARY KEY(bot,uid))""")
    db.exec(
        "CREATE TABLE IF NOT EXISTS op_paid(chat INT,uid INTEGER,cid INTEGER,report INTEGER,lost INTEGER,PRIMARY KEY(chat,uid))"
    )
    db.exec("CREATE INDEX IF NOT EXISTS op_expiry ON op_visit(expires)")
    db.exec("CREATE INDEX IF NOT EXISTS op_stats ON op_paid(cid)")


def select(db, bid, uid):
    site = net.active_site(db, bid)
    if not site or not net.opened(db) or not db.scalar("SELECT 1 FROM op_sites WHERE bot=?", bid):
        return
    owner = site["owner"]
    if uid == owner or db.scalar("SELECT banned FROM users WHERE id=?", uid):
        return
    t = now()
    db.exec("DELETE FROM op_visit WHERE rowid IN (SELECT rowid FROM op_visit WHERE expires<=? LIMIT 30)", t)
    v = db.one("SELECT * FROM op_visit WHERE bot=? AND uid=? AND owner=? AND expires>?", bid, uid, owner, t)
    if v and v["paid"]:
        return db.one("SELECT * FROM ad_campaigns WHERE id=?", v["cid"]), v
    c = db.one(
        """SELECT c.* FROM op_orders o JOIN ad_campaigns c ON c.id=o.campaign
      JOIN net_orders n ON n.campaign=c.id JOIN users u ON u.id=c.client
      WHERE c.status='live' AND c.chat IS NOT NULL AND c.paid+c.held+c.returned<c.qty
      AND c.client NOT IN (?,?) AND u.banned=0 AND c.reward>=?
      AND NOT EXISTS(SELECT 1 FROM op_paid p WHERE p.uid=? AND p.chat=c.chat)
      ORDER BY (c.id=?) DESC,n.offers,c.id LIMIT 1""",
        uid,
        owner,
        site["minimum"],
        uid,
        v["cid"] if v else 0,
    )
    if not c:
        return
    if not v or v["cid"] != c["id"]:
        db.exec(
            "INSERT OR REPLACE INTO op_visit(bot,uid,owner,cid,expires,checked) VALUES(?,?,?,?,?,0)",
            bid,
            uid,
            owner,
            c["id"],
            t + 1800,
        )
        db.exec("UPDATE net_orders SET offers=offers+1 WHERE campaign=?", c["id"])
        v = db.one("SELECT * FROM op_visit WHERE bot=? AND uid=?", bid, uid)
    return c, v


async def gate(db, bid, uid, bot):
    with db.tx():
        pair = select(db, bid, uid)
        if not pair:
            return
        c, v = pair
        if v["seen"] == -1:
            return
        if v["paid"] and not v["lost"] and v["checked"] + 300 > now():
            return
    cid = c["id"]
    if (await bot.get_chat("@" + c["url"].split("/")[-1])).id != c["chat"]:
        return
    if (await bot.get_chat_member(c["chat"], bot.id)).status not in ("creator", "administrator"):
        return
    member = await bot.get_chat_member(c["chat"], uid)
    if member.status not in ("member", "creator", "administrator", "left"):
        return
    with db.tx():
        pair = select(db, bid, uid)
        if not pair or pair[0]["id"] != cid:
            return
        if tuple(pair[1]) != tuple(v):
            if member.status == "left" and pair[1]["seen"] == 1:
                return c["url"]
            return
        t = now()
        if member.status == "left":
            if v["paid"]:
                db.exec("UPDATE op_paid SET lost=coalesce(lost,?) WHERE chat=? AND uid=?", t, c["chat"], uid)
            db.exec("UPDATE op_visit SET seen=1,checked=?,lost=? WHERE bot=? AND uid=?", t, t, bid, uid)
            return c["url"]
        if v["paid"] or not v["seen"]:
            db.exec("UPDATE op_visit SET checked=?,lost=NULL WHERE bot=? AND uid=?", t, bid, uid)
            if not v["paid"]:
                db.exec("UPDATE op_visit SET seen=-1,expires=? WHERE bot=? AND uid=?", t + 86400, bid, uid)
            return
        owner = v["owner"]
        sid = db.exec(
            """INSERT INTO ad_reports(campaign,worker,proof,status,created,reviewed,beneficiary)
        VALUES(?,?,'ОП','paid',?,?,?)""",
            cid,
            uid,
            t,
            t,
            owner,
        ).lastrowid
        db.exec("INSERT INTO op_paid VALUES(?,?,?,?,NULL)", c["chat"], uid, cid, sid)
        db.exec(
            "INSERT INTO net_sources(report,bot,owner,worker,campaign,publisher,paid) VALUES(?,?,?,?,?,?,?)",
            sid,
            bid,
            owner,
            uid,
            cid,
            c["reward"],
            t,
        )
        db.exec("INSERT INTO exchange_fees VALUES(?,?,?,?)", sid, cid, c["fee"], t)
        db.raw.change_balance(owner, c["reward"], "exchange_publisher", f"ОП · бот №{bid} · кампания №{cid}", allow_negative=True)
        db.exec("UPDATE ad_campaigns SET paid=paid+1,status=CASE WHEN paid+1=qty THEN 'done' ELSE status END WHERE id=?", cid)
        ads.log_event(db, c["client"], cid, "spent", ads.cost(c), sid)
        db.exec("UPDATE op_visit SET paid=?,checked=?,expires=?,lost=NULL WHERE bot=? AND uid=?", t, t, t + 86400, bid, uid)


async def check(state, db, bid, uid):
    if not db.scalar("SELECT 1 FROM op_sites WHERE bot=?", bid):
        return
    try:
        async with Bot(state.cfg.bot_token).context() as bot:
            return await asyncio.wait_for(gate(db, bid, uid, bot), 4)
    except (TelegramAPIError, asyncio.TimeoutError, ValueError, OSError):
        return
