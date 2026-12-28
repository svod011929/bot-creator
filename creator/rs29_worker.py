"""RefStars outboxes. Only the creator has access to payment sessions."""

import asyncio
import json
import logging
from contextlib import suppress

from aiogram import Bot

from child import rs29 as pay
from child.files import strict_settings
from child.money import fmt, to_minor
from child.rs27 import check
from child.star_withdrawals import valid_name
from creator import rs29 as service
from creator import rs29_mt as mt

log = logging.getLogger(__name__)


def current(ctx, initial):
    bid, owner = initial["bot_id"], initial["owner"]
    b = service.binding(ctx.cfg, ctx.db, bid, owner)
    check(
        b["desired"] and b["status"] == "running" and not ctx.db.scalar("SELECT banned FROM users WHERE id=?", owner), "changed"
    )
    row = service.account(ctx.db, bid, owner)
    check(row["epoch"] == initial["epoch"] and row["revision"] == initial["revision"], "changed")
    return row


def verify(ctx, row, d, job):
    wid, method = job["withdrawal_id"], job["method"]
    row = current(ctx, row)
    pub = d.one("SELECT * FROM rs29_public WHERE id=1")
    flag = pay.FLAGS[method]
    check(
        pub
        and pub["owner"] == row["owner"]
        and pub["epoch"] == row["epoch"]
        and row[flag]
        and pub[flag]
        and d.payout_job(wid) == job
        and job["status"] == "queued",
        "changed",
    )
    w = d.withdrawal(wid)
    check(w and w["status"] == "pending" and w["method"] == method and w["currency_at_request"] == "⭐", "changed")
    order = json.loads(job["destination"])
    uid = order["uid"]
    check(
        type(uid) is int
        and uid == w["user_id"]
        and d.user(uid)
        and not d.user(uid)["banned"]
        and order["owner"] == row["owner"]
        and order["epoch"] == row["epoch"],
        "changed",
    )
    name = d.scalar("SELECT username FROM rs_applicants WHERE wid=?", wid)
    check(valid_name(name), "recipient")
    n = order["quantity"]
    s = strict_settings(ctx.cfg.bots_dir / str(row["bot_id"]))
    check(
        type(n) is int
        and n > 0
        and w["amount"] == n * 100
        and w["amount"] >= to_minor(s.get("min_withdraw", 15))
        and s.get("currency", "⭐") == "⭐",
        "changed",
    )
    if method == pay.STARS:
        check(order["item"].lower() == name.lower() and 50 <= n <= 10000000, "recipient")
    else:
        check(
            uid != row["owner"]
            and d.one("SELECT 1 FROM rs29_catalog WHERE gid=? AND price=? AND exchange=?", order["item"], n, order["exchange"]),
            "catalog",
        )
    return order, name


async def deliver(ctx, row, d, job, bot):
    order, name = verify(ctx, row, d, job)
    uid, n = order["uid"], order["quantity"]
    wid, method = job["withdrawal_id"], job["method"]

    def claim():
        # No await or remote call inside this transaction. Ambiguous submissions are never leased again.
        with d.tx():
            check(verify(ctx, row, d, job) == (order, name), "changed")
            check(not d.scalar("SELECT 1 FROM payout_jobs WHERE status='submitted' AND method=?", method), "paused")
            check(d.mark_payout_submitted(wid, None), "changed")
            pay.record(d, "dispatch", wid, note=method)

    async def recipient():
        target = await bot.get_chat(uid)
        check(target.id == uid and target.type == "private" and (target.username or "").lower() == name.lower(), "recipient")

    if method == pay.GIFT:
        await recipient()
        async with mt.signed(ctx.cfg, row) as c:
            req = await mt.prepare(c, uid, name, order)
            claim()
            ref, debit = await asyncio.wait_for(mt.send(c, req), timeout=45)
            pay.finish(d, wid, True, reference=ref, debit=debit)
    else:
        frag = service.client(ctx.cfg, row)
        check(await frag.balance() > 0, "funds")
        check(await frag.recipient(name, n), "recipient")
        await recipient()
        claim()
        ref, debit, message_hash = await asyncio.wait_for(frag.buy(name, n), timeout=40)
        pay.finish(d, wid, True, reference=ref, debit=debit, result={"messageHash": message_hash})


async def tell(bot, uid, body):
    with suppress(Exception):
        await asyncio.wait_for(bot.send_message(uid, body), timeout=6)


async def process(ctx, row, d, bot):
    job = d.one(
        """SELECT * FROM payout_jobs j WHERE j.method IN (?,?) AND j.status='queued'
       AND NOT EXISTS(SELECT 1 FROM payout_jobs s WHERE s.method=j.method AND s.status='submitted')
       ORDER BY withdrawal_id LIMIT 1""",
        *pay.METHODS,
    )
    if not job:
        return
    wid = job["withdrawal_id"]
    w = d.withdrawal(wid)
    try:
        await asyncio.wait_for(deliver(ctx, row, d, job, bot), timeout=115)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc) in pay.ERRORS else "preflight"
        if pay.hold(d, wid, reason):
            text = "Проверка до отправки. Средства зарезервированы."
        elif d.payout_job(wid)["status"] == "submitted":
            pay.uncertain(d, wid)
            reason = "uncertain"
            text = "Требуется сверка. Не повторяйте заявку."
        else:
            return
        current(ctx, row)
        await tell(bot, row["owner"], f"⚠️ Заявка №{wid}. {pay.ERRORS[reason]}. Откройте «Автовыплаты → Сверка».")
    else:
        text = f"✅ Выплата выполнена. {pay.NAMES[job['method']]} · {fmt(w['amount'])} ⭐."
    if w:
        await tell(bot, w["user_id"], f"Заявка №{wid}. {text}")


async def report(ctx, row, d, bot):
    channel = row["channel"]
    if not channel:
        return
    rec = d.one(
        """SELECT p.wid,w.amount,w.method,w.currency_at_request,j.provider_id FROM rs29_posts p
    JOIN withdrawals w ON w.id=p.wid LEFT JOIN payout_jobs j ON j.withdrawal_id=p.wid
    WHERE channel=? AND p.owner=? AND p.epoch=? AND state='ready' AND w.status='paid'
    AND p.wid>? ORDER BY p.wid LIMIT 1""",
        channel,
        row["owner"],
        row["epoch"],
        row["floor"],
    )
    if not rec:
        return
    wid = rec["wid"]
    job = rec["method"]
    caption = pay.NAMES.get(job, "Заявка на вывод")
    origin = "Автоматически" if job in pay.METHODS and rec["provider_id"] else "Подтверждено владельцем"
    unit = " ⭐" if rec["currency_at_request"] == "⭐" else " ед."
    text = f"✅ Выплата №{wid}\n{caption} · {fmt(rec['amount'])}{unit}\n{origin}"
    state, mid, note = "blocked", None, "проверьте доступ к каналу"
    try:
        target = await asyncio.wait_for(service.channel(bot, row["owner"], channel), timeout=20)
        check(target == channel)
        current(ctx, row)
        with d.tx():
            if not d.exec(
                "UPDATE rs29_posts SET state='sending',updated=? WHERE wid=? AND state='ready'", pay.now(), wid
            ).rowcount:
                return
            pay.record(d, "report", wid, note="публикация")
        state, note = "uncertain", "проверьте канал вручную"
        sent = await asyncio.wait_for(bot.send_message(target, text), timeout=20)
        state, mid, note = "posted", sent.message_id, f"опубликовано · №{sent.message_id}"
    except Exception:
        pass
    with d.tx():
        if not d.exec(
            "UPDATE rs29_posts SET state=?,message_id=?,updated=? WHERE wid=? AND state=?",
            state,
            mid,
            pay.now(),
            wid,
            "ready" if state == "blocked" else "sending",
        ).rowcount:
            return
        pay.record(d, "report", wid, note=note)
    if state != "posted":
        current(ctx, row)
        await tell(bot, row["owner"], f"Отчёт №{wid} · {note}. Выплата обработана отдельно.")


async def tick(ctx, bid):
    row = ctx.db.one("SELECT * FROM rs29_accounts WHERE bot_id=?", bid)
    if not row:
        return
    current(ctx, row)
    with service.child(ctx.cfg, ctx.db, bid, row["owner"]) as d:
        if not d.scalar(
            """SELECT 1 FROM payout_jobs WHERE method IN (?,?) AND status='queued'
                    UNION ALL SELECT 1 FROM rs29_posts WHERE state='ready' LIMIT 1""",
            *pay.METHODS,
        ):
            return
        bot = Bot(ctx.db.bot(bid)["token"])
        try:
            await process(ctx, row, d, bot)
            current(ctx, row)
            await report(ctx, row, d, bot)
        finally:
            await bot.session.close()


async def run(ctx):
    active = {}

    async def guarded(bid):
        try:
            await tick(ctx, bid)
        except Exception:
            log.warning("RefStars worker unavailable for bot %d", bid)
        finally:
            active.pop(bid, None)

    from creator.rs29_pair import expire

    cursor = 0
    sweep = 0
    try:
        while True:
            await asyncio.sleep(4)
            try:
                if pay.now() >= sweep:
                    expire(ctx.db)
                    sweep = pay.now() + 30
                items = ctx.db.all(
                    """SELECT a.bot_id FROM rs29_accounts a JOIN bots b ON b.id=a.bot_id JOIN users u ON u.id=a.owner
                    WHERE (a.stars=1 OR a.gifts=1 OR a.channel IS NOT NULL) AND b.owner_id=a.owner AND b.deleted=0
                    AND b.desired=1 AND b.status='running' AND u.banned=0 AND a.bot_id>? ORDER BY a.bot_id LIMIT 60""",
                    cursor,
                )
                for r in items:
                    if len(active) >= 12:
                        break
                    cursor = r[0]
                    if cursor not in active:
                        active[cursor] = asyncio.create_task(guarded(cursor))
                if not items:
                    cursor = 0
            except Exception:
                log.warning("RefStars scheduler unavailable")
    finally:
        tasks = list(active.values())
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
