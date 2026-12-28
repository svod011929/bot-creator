"""Opt-in distribution. Money and report identity stay in Creator's transaction."""

import secrets

from child import ads
from creator.db import now

TEMPLATES = ("clicker", "starbot", "refbot", "microtasks")
TTL = 1800


def setup(db):
    from creator import op22
    with db.tx():
        db.exec("""CREATE TABLE IF NOT EXISTS net_sites(
          bot INTEGER PRIMARY KEY,owner INTEGER NOT NULL,secret TEXT UNIQUE NOT NULL,
          auto_only INTEGER NOT NULL DEFAULT 0,minimum INTEGER NOT NULL DEFAULT 0)""")
        op22.setup(db)
        db.exec("""CREATE TABLE IF NOT EXISTS net_orders(
          campaign INTEGER PRIMARY KEY,publisher INTEGER NOT NULL CHECK(publisher>0),
          platform INTEGER NOT NULL CHECK(platform>0),offers INTEGER DEFAULT 0)""")
        db.exec("""CREATE TABLE IF NOT EXISTS net_links(
          ticket TEXT PRIMARY KEY,worker INTEGER NOT NULL,campaign INTEGER NOT NULL,bot INTEGER NOT NULL,
          owner INTEGER NOT NULL,expires INTEGER NOT NULL,opened INTEGER,UNIQUE(worker,campaign,bot))""")
        db.exec("CREATE INDEX IF NOT EXISTS net_expiry ON net_links(expires)")
        db.exec("CREATE INDEX IF NOT EXISTS net_origin ON net_links(bot,owner)")
        db.exec("""CREATE TABLE IF NOT EXISTS net_sources(
          report INTEGER PRIMARY KEY,bot INTEGER NOT NULL,owner INTEGER NOT NULL,worker INTEGER NOT NULL,
          campaign INTEGER NOT NULL,publisher INTEGER NOT NULL,paid INTEGER)""")
        db.exec("CREATE INDEX IF NOT EXISTS net_income ON net_sources(owner,bot,paid)")
        db.exec("CREATE INDEX IF NOT EXISTS net_distribution ON net_sources(campaign,bot)")
        db.exec("""CREATE TRIGGER IF NOT EXISTS net_reset AFTER UPDATE OF owner_id,deleted ON bots
           WHEN OLD.owner_id!=NEW.owner_id OR NEW.deleted=1 BEGIN
           DELETE FROM net_links WHERE bot=NEW.id;
           DELETE FROM net_sites WHERE bot=NEW.id;
           END""")


def split(gross):
    ads.need(type(gross) is int and 100 <= gross < 10**10, "Стоимость сетевого выполнения от 1 ₽.")
    publisher = (gross * 20 + 50) // 100
    platform = (gross * 5 + 50) // 100
    return gross - publisher - platform, publisher, platform


def quote(text):
    gross, qty, _ = ads.price(text, 0)
    reward, owner, platform = split(gross)
    return reward, qty, owner + platform


def opened(db):
    return ads.enabled(db) and db._meta("net:active") == "1"


def site(db, bid, uid):
    bot = db.raw.bot(bid)
    ads.need(bot and bot["owner_id"] == uid and bot["template"] in TEMPLATES, "Бот недоступен или сменил владельца.")
    return db.one("SELECT * FROM net_sites WHERE bot=? AND owner=?", bid, uid)


def configure(db, bid, uid, action):
    with db.tx():
        current = site(db, bid, uid)
        if action == "join":
            ads.account(db, uid)
            if not current:
                db.exec("INSERT INTO net_sites(bot,owner,secret) VALUES(?,?,?)", bid, uid, secrets.token_urlsafe(32))
        elif action in ("opon","opoff"):
            ads.need(current)
            if action=="opon":
                db.exec("INSERT OR IGNORE INTO op_sites VALUES(?)",bid)
            else:
                db.exec("DELETE FROM op_sites WHERE bot=?",bid)
        elif action == "leave":
            db.exec("DELETE FROM net_sites WHERE bot=?", bid)
            db.exec("DELETE FROM net_links WHERE bot=?", bid)
        elif action in ("auto", "any"):
            ads.need(current)
            db.exec("UPDATE net_sites SET auto_only=? WHERE bot=?", int(action == "auto"), bid)
        elif action in ("min0", "min100", "min500"):
            ads.need(current)
            db.exec("UPDATE net_sites SET minimum=? WHERE bot=?", int(action[3:]), bid)
        else:
            raise ads.Invalid("Обновите меню.")


def add_order(db, cid, d):
    ads.need(opened(db), "Сеть на паузе.")
    if d.get("op"):
        ads.need(d["kind"]=="channel" and d["proof"]=="auto" and ads.cost(d)>=100
            and d["fee"]==(ads.cost(d)*20+50)//100)
        db.exec("INSERT INTO op_orders VALUES(?)",cid)
        db.exec("INSERT INTO net_orders(campaign,publisher,platform) VALUES(?,?,?)",cid,d["reward"],d["fee"])
        return
    reward, owner, platform = split(ads.cost(d))
    ads.need(reward == d["reward"] and d["fee"] == owner + platform)
    db.exec("INSERT INTO net_orders(campaign,publisher,platform) VALUES(?,?,?)", cid, owner, platform)


def order(db, cid):
    return db.one("SELECT * FROM net_orders WHERE campaign=?", cid)


def active_site(db, bid):
    return db.one(
        """SELECT s.* FROM net_sites s JOIN bots b ON b.id=s.bot AND b.owner_id=s.owner
               JOIN users u ON u.id=s.owner WHERE b.deleted=0 AND b.status='running' AND b.desired=1
               AND u.banned=0 AND s.bot=? AND b.template IN ('refbot','starbot','clicker','microtasks')""",
        bid,
    )


def distribute(db, bid, uid):
    ads.need(type(uid) is int and 0 < uid < 2**52)
    with db.tx():
        s = active_site(db, bid)
        if not s or not opened(db) or uid == s["owner"] or db.scalar("SELECT banned FROM users WHERE id=?", uid):
            return []
        ts = now()
        db.exec("DELETE FROM net_links WHERE ticket IN (SELECT ticket FROM net_links WHERE expires<=? LIMIT 100)", ts)
        rows = db.all(
            """SELECT c.*,l.ticket,l.expires FROM net_orders n JOIN ad_campaigns c ON n.campaign=c.id
          JOIN users client ON c.client=client.id
          LEFT JOIN net_links l ON l.campaign=c.id AND l.worker=? AND l.bot=?
          WHERE NOT EXISTS(SELECT 1 FROM op_orders WHERE campaign=c.id)
          AND c.status='live' AND client.banned=0 AND c.client NOT IN (?,?)
          AND c.paid+c.held+c.returned<c.qty AND n.publisher>=? AND (?=0 OR c.proof='auto')
          AND NOT EXISTS(SELECT 1 FROM ad_reports r WHERE r.campaign=c.id AND r.worker=? AND r.status!='denied')
          AND NOT EXISTS(SELECT 1 FROM net_links other WHERE other.campaign=c.id AND other.worker=?
                         AND other.opened IS NOT NULL AND other.expires>? AND other.bot!=?)
          ORDER BY (l.expires>? AND l.ticket IS NOT NULL) DESC,n.offers ASC,c.id LIMIT 3""",
            uid,
            bid,
            uid,
            s["owner"],
            s["minimum"],
            s["auto_only"],
            uid,
            uid,
            ts,
            bid,
            ts,
        )
        result = []
        for c in rows:
            ticket = c["ticket"]
            if not ticket or c["expires"] <= ts:
                ticket = secrets.token_urlsafe(18)
                db.exec(
                    """INSERT OR REPLACE INTO net_links(ticket,worker,campaign,bot,owner,expires)
                           VALUES(?,?,?,?,?,?)""",
                    ticket,
                    uid,
                    c["id"],
                    bid,
                    s["owner"],
                    ts + TTL,
                )
                db.exec("UPDATE net_orders SET offers=offers+1 WHERE campaign=?", c["id"])
            result.append(dict(ticket=ticket, title=c["title"][:36], reward=c["reward"]))
        return result


def valid(db, link, c, uid):
    ads.need(
        link and link["expires"] > now() and link["worker"] == uid and link["campaign"] == c["id"] and opened(db),
        "Откройте свежую ссылку в разделе заданий дочернего бота.",
    )
    s = active_site(db, link["bot"])
    ads.need(
        s
        and s["owner"] == link["owner"]
        and s["owner"] not in (uid, c["client"])
        and (not s["auto_only"] or c["proof"] == "auto")
        and order(db, c["id"])["publisher"] >= s["minimum"],
        "Источник отключён или изменились условия. Обновите задания.",
    )


def activate(db, uid, ticket):
    with db.tx():
        link = db.one("SELECT * FROM net_links WHERE ticket=? AND worker=?", ticket, uid)
        ads.need(link, "Ссылка устарела или предназначена другому пользователю.")
        cid = link["campaign"]
        c = ads.campaign(db, cid)
        valid(db, link, c, uid)
        previous = db.one("SELECT * FROM net_links WHERE worker=? AND campaign=? AND opened IS NOT NULL", uid, cid)
        if previous and previous["ticket"] != ticket and previous["expires"] > now():
            old = active_site(db, previous["bot"])
            ads.need(not old, "Уже открыто через другого бота. Используйте первую ссылку.")
        db.exec("UPDATE net_links SET opened=NULL WHERE worker=? AND campaign=?", uid, cid)
        db.exec("UPDATE net_links SET opened=? WHERE ticket=?", now(), ticket)
        ads.available(db, uid, c)
        return cid


def source(db, uid, c):
    ads.need(not db.scalar("SELECT 1 FROM op_orders WHERE campaign=?",c["id"]))
    if order(db, c["id"]):
        link = db.one("SELECT * FROM net_links WHERE worker=? AND campaign=? AND opened IS NOT NULL", uid, c["id"])
        valid(db, link, c, uid)
        return link


def attach(db, sid, uid, c):
    link = source(db, uid, c)
    if link:
        db.exec(
            """INSERT INTO net_sources(report,bot,owner,worker,campaign,publisher)
            SELECT ?,?,?,?,?,publisher FROM net_orders WHERE campaign=?""",
            sid,
            link["bot"],
            link["owner"],
            uid,
            c["id"],
            c["id"],
        )
        db.exec("DELETE FROM net_links WHERE worker=? AND campaign=?", uid, c["id"])


def settle(db, sid, c):
    n = order(db, c["id"])
    if not n:
        return c["fee"]
    src = db.one("SELECT * FROM net_sources WHERE report=? AND campaign=? AND paid IS NULL", sid, c["id"])
    ads.need(src and src["publisher"] + n["platform"] == c["fee"] and src["owner"] not in (src["worker"], c["client"]))
    db.raw.change_balance(
        src["owner"],
        src["publisher"],
        "exchange_publisher",
        f"Сеть · бот №{src['bot']} · кампания №{c['id']} · отчёт №{sid}",
        allow_negative=True,
    )
    db.exec("UPDATE net_sources SET paid=? WHERE report=?", now(), sid)
    return n["platform"]
