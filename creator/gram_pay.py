"""Reconcile per-owner USDT invoices. The child never receives the merchant credential."""
import re
import time
from decimal import Decimal, InvalidOperation

from child.db import ChildDB
from child.digishop_store import safe_pay_url
from creator.lavepay import LavePayError
from creator.owner_payouts import child_flags


def matches(order, inv, bot_id):
    try:
        return (isinstance(inv, dict) and inv.get("order_id") == f"arena-{bot_id}-{order['ref']}"
                and str(inv.get("merchant_id")) == str(order["merchant"])
                and inv.get("currency") == "USDT"
                and Decimal(str(inv.get("face_amount", inv.get("amount")))) == Decimal(order["cents"]) / 100
                and bool(re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", str(inv.get("id") or "")))
                and (not order["invoice"] or order["invoice"] == inv["id"]))
    except (InvalidOperation, ValueError, TypeError):
        return False


def settle(db, order, invoice, bot_id):
    if not matches(order, invoice, bot_id) or invoice.get("status") != "paid" or not order["invoice"]:
        return False
    with db.tx():
        cur = db.exec("UPDATE gram_deposits SET status='paid',url=NULL WHERE ref=? AND uid=? AND cents=? "
                      "AND invoice=? AND status='pending' AND owner=? AND merchant=?",
                      order["ref"], order["uid"], order["cents"], order["invoice"], order["owner"], order["merchant"])
        if not cur.rowcount:
            return False
        if not db.user(order["uid"]):
            raise ValueError("missing player")
        db.add_balance(order["uid"], order["cents"]*100)
        return True


def allowed(ctx, bid, order):
    flags = child_flags(ctx.cfg, ctx.db, bid)
    bot = ctx.db.bot(bid)
    return (bot and bot["owner_id"] == order["owner"] and flags.get("gram_live")
            and flags["gram_merchant"] == order["merchant"] and order["uid"] in flags["gram_members"]
            and order["cents"] in (100, 500, 1000))


async def process(service, bid):
    path = service.bot_dir(bid) / "bot.db"
    if not path.is_file():
        return
    db = ChildDB.open_existing(path, writable=True)
    client = None
    try:
        if not db.scalar("SELECT 1 FROM sqlite_master WHERE name='gram_deposits'"):
            return
        orders = db.all("SELECT * FROM gram_deposits WHERE status IN ('new','pending') ORDER BY checked,ts LIMIT 10")
        for order in orders:
            ref = order["ref"]
            ts = int(time.time())
            db.exec("UPDATE gram_deposits SET checked=? WHERE ref=?", ts, ref)
            if not allowed(service.ctx, bid, order):
                continue
            if not client:
                client = await service._client(bid)
            try:
                if order["status"] == "new":
                    inv = await client.request("POST", "/invoices", {
                        "amount": f"{Decimal(order['cents'])/100:.2f}", "currency": "USDT", "accept": ["USDT"],
                        "order_id": f"arena-{bid}-{ref}", "description": f"GRAM Арена · {order['cents']} GRAM",
                        "ttl": 1800})
                else:
                    inv = await client.get_invoice(order["invoice"])
            except LavePayError:
                continue
            if not allowed(service.ctx, bid, order):
                continue
            if not matches(order, inv, bid):
                db.exec("UPDATE gram_deposits SET status='review',url=NULL WHERE ref=? AND status=?", ref, order["status"])
            elif order["status"] == "new":
                url = safe_pay_url(inv.get("pay_url"))
                db.exec("UPDATE gram_deposits SET status='pending',invoice=?,url=? WHERE ref=? AND status='new'",
                        inv["id"], url, ref)
            elif inv.get("status") == "paid":
                settle(db, order, inv, bid)
            elif inv.get("status") in ("cancelled", "expired", "refunded"):
                db.exec("UPDATE gram_deposits SET status='closed',url=NULL WHERE ref=? AND status='pending'", ref)
    finally:
        db.conn.close()
        if client:
            await client.close()
