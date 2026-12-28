"""Creator exchange. Only the Creator DB owns these balances and orders."""

from child import ads
from creator import ad_network
from creator.crm import orders_allowed
from creator.db import now
from creator.money import rub


class MarketDB:
    """Expose the shared campaign engine on the same connection as Creator's transaction ledger."""

    def __init__(self, db):
        self.raw = db
        self.one, self.all, self.scalar, self.user, self.tx = db.one, db.all, db.scalar, db.user, db.tx

    def exec(self, sql, *params):
        with self.raw._lock:
            return self.raw.conn.execute(sql, params)

    def _meta(self, key):
        return self.raw.kv_get("exchange:" + key) or ("5" if key == "ads:rate" else None)

    def _set_meta(self, key, value):
        self.raw.kv_set("exchange:" + key, value)

    def posting(self, uid, amount, kind, cid):
        if not amount:
            return
        if kind == "reserve":
            ads.need(orders_allowed(self.raw, uid), "Создание заказов ограничено администратором.")
        title = {"reserve": "Резерв", "refund": "Возврат", "reward": "Выполнение"}[kind]
        self.raw.change_balance(uid, amount, "exchange_" + kind, f"{title} · кампания №{cid}", allow_negative=amount > 0)

    network = ad_network

    def fee(self, sid, c):
        fee = ad_network.settle(self, sid, c)
        self.exec("INSERT INTO exchange_fees(report,campaign,amount,created) VALUES(?,?,?,?)", sid, c["id"], fee, now())

    def check_review(self, uid, s, c):
        if self.one("SELECT 1 FROM exchange_cases WHERE report=?", s["id"]):
            ads.need(uid != c["client"], "Отчёт передан независимому администратору.")


def setup(db):
    store = MarketDB(db)
    with db.tx():
        ads.setup(store)
        ad_network.setup(store)
        store.exec("""CREATE TABLE IF NOT EXISTS exchange_fees(
            report INTEGER PRIMARY KEY,campaign INTEGER NOT NULL,amount INTEGER NOT NULL CHECK(amount>0),
            created INTEGER NOT NULL)""")
        store.exec("""CREATE TABLE IF NOT EXISTS exchange_cases(
            report INTEGER PRIMARY KEY, opened_by INTEGER NOT NULL, reason TEXT NOT NULL, created INTEGER NOT NULL)""")
        store.exec("""CREATE TABLE IF NOT EXISTS exchange_visits(
            campaign INTEGER NOT NULL,uid INTEGER NOT NULL,created INTEGER NOT NULL,
            favorite INTEGER DEFAULT 0, PRIMARY KEY(campaign,uid))""")
        store.exec("CREATE INDEX IF NOT EXISTS exchange_visit_user ON exchange_visits(uid,favorite,campaign)")
        store.exec("CREATE INDEX IF NOT EXISTS net_pending_site ON net_sources(bot,report) WHERE paid IS NULL")
        store.exec("CREATE INDEX IF NOT EXISTS exchange_report_date ON ad_reports(status,reviewed)")


class Exchange:
    currency = "₽"
    s = {"max_pending": 5}

    def __init__(self, ctx):
        self.ctx = ctx
        self.db = MarketDB(ctx.db)
        self.is_owner = ctx.is_admin

    async def notify(self, bot, text, route, exclude=()):
        from child.ads_ui import tell

        for admin in sorted(self.ctx.cfg.admin_ids - set(exclude)):
            await tell(bot, admin, text, route)

    def dispute(self, uid, sid, reason):
        with self.db.tx():
            s, c = ads.get_report(self, uid, sid)
            ads.need(uid == c["client"] and 0 < len(reason) <= 240)
            ads.need(self.ctx.cfg.admin_ids - {uid, s["worker"]}, "Нужен независимый администратор для арбитража.")
            self.db.exec("INSERT INTO exchange_cases VALUES(?,?,?,?)", sid, uid, reason, now())
            return s["worker"], c

    def escalate(self, uid, sid):
        with self.db.tx():
            s = self.db.one("SELECT * FROM ad_reports WHERE id=? AND worker=? AND status='pending'", sid, uid)
            ads.need(s and s["created"] <= now() - 172800, "Передача доступна через 48 часов ожидания.")
            c = ads.campaign(self.db, s["campaign"])
            ads.need(self.ctx.cfg.admin_ids - {uid, c["client"]}, "Нет независимого администратора. Свяжитесь с поддержкой.")
            row = self.db.exec(
                "INSERT OR IGNORE INTO exchange_cases VALUES(?,?,?,?)", sid, uid, "Исполнитель ждёт решения более 48 часов", now()
            )
            ads.need(row.rowcount == 1, "Уже в арбитраже.")
            return c["client"]

    def visit(self, uid, cid, favorite=None):
        with self.db.tx():
            c = ads.campaign(self.db, cid)
            if favorite is not False:
                ads.available(self.db, uid, c)
            self.db.exec("INSERT OR IGNORE INTO exchange_visits(campaign,uid,created) VALUES(?,?,?)", cid, uid, now())
            if favorite is not None:
                self.db.exec("UPDATE exchange_visits SET favorite=? WHERE campaign=? AND uid=?", int(favorite), cid, uid)
            return self.db.scalar("SELECT favorite FROM exchange_visits WHERE campaign=? AND uid=?", cid, uid)

    def browse(self, uid, kind, sort, page):
        ads.need(kind in (*ads.KINDS, "all", "saved") and sort in ("new", "best", "auto") and 0 <= page <= 10**7)
        order = "c.reward DESC,c.id DESC" if sort == "best" else "c.id DESC"
        return self.db.all(
            f"""SELECT c.* FROM ad_campaigns c JOIN users u ON u.id=c.client
             WHERE NOT EXISTS(SELECT 1 FROM net_orders WHERE campaign=c.id)
             AND c.status='live' AND c.client!=? AND u.banned=0 AND c.qty>c.held+c.paid+c.returned AND ?
             AND (? IN ('all','saved') OR c.kind=?) AND (?!='auto' OR c.proof='auto')
             AND (?!='saved' OR EXISTS(SELECT 1 FROM exchange_visits v WHERE v.uid=? AND v.campaign=c.id AND v.favorite=1))
             AND NOT EXISTS(SELECT 1 FROM ad_reports r WHERE r.campaign=c.id AND r.worker=? AND r.status!='denied')
             ORDER BY {order} LIMIT 7 OFFSET ?""",
            uid,
            int(ads.enabled(self.db)),
            kind,
            kind,
            sort,
            kind,
            uid,
            uid,
            page * 6,
        )

    def summary(self, uid):
        db = self.db
        u = ads.account(db, uid)
        done, earned, week = db.one(
            """SELECT count(*),coalesce(sum(reward),0),
           coalesce(sum(CASE WHEN reviewed>=? THEN reward ELSE 0 END),0)
           FROM ad_reports r JOIN ad_campaigns c ON r.campaign=c.id WHERE worker=? AND r.status='paid'
           AND NOT EXISTS(SELECT 1 FROM op_orders WHERE campaign=c.id)""",
            now() - 604800,
            uid,
        )
        live, review, reserved, spent, held = db.one(
            """SELECT coalesce(sum(status='live'),0),coalesce(sum(status='review'),0),
          coalesce(sum((qty-paid-returned)*(reward+fee)),0),coalesce(sum(paid*(reward+fee)),0),
          coalesce(sum(held),0) FROM ad_campaigns WHERE client=?""",
            uid,
        )
        return (
            f"📣 <b>Рекламная биржа</b>\nБаланс Креатора · {rub(u['balance'])}\n\n"
            f"<b>Исполнитель</b>\nОплачено заданий · {done}   На проверке · {ads.pending(db, uid)}\n"
            f"Заработано · {rub(earned)}  ·  за 7 дней {rub(week)}\n\n"
            f"<b>Рекламодатель</b>\nАктивных · {live}   На модерации · {review}\n"
            f"В резерве · {rub(reserved)}   Потрачено · {rub(spent)}\n"
            f"Прямые заказы · комиссия {ads.rate(db)}% сверх награды за выполнение."
        ), held
