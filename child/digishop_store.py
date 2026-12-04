"""Storage and state machine for the «Цифровой магазин» (digishop) template.

Tables are created only for digishop bots (``ensure_schema`` is called from the
template's ``prepare_db`` hook and by the constructor invoice service, which
only opens digishop bots). Every statement is additive and idempotent.

Order lifecycle (``shop_orders.status``):

    new -> pending -> paid -> delivered
    new -> failed | expired
    pending -> expired | cancelled | refunded | mismatch

The child process never talks to LavePay and never sees an API key. It only
inserts ``new`` orders. The constructor creates the invoice with the owner's
encrypted shop key and moves the order to ``pending`` / ``paid``. Delivery is a
single conditional UPDATE, so the same order is handed out at most once.
"""
from __future__ import annotations

import re
import time
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any

ST_NEW = "new"
ST_PENDING = "pending"
ST_PAID = "paid"
ST_DELIVERED = "delivered"
ST_FAILED = "failed"
ST_EXPIRED = "expired"
ST_CANCELLED = "cancelled"
ST_REFUNDED = "refunded"
ST_MISMATCH = "mismatch"
OPEN_STATUSES = (ST_NEW, ST_PENDING)
FINAL_INVOICE_STATUSES = (ST_EXPIRED, ST_CANCELLED, ST_REFUNDED)

MIN_PRICE_CENTS = 10          # LavePay minimum invoice: 0.10 USD
MAX_PRICE_CENTS = 1_000_000   # LavePay maximum invoice: 10000 USD
NEW_ORDER_TTL = 3600          # an order without an invoice after 1 h is expired
TITLE_MAX = 80
DESCRIPTION_MAX = 500
CONTENT_MAX = 2000
ORDER_PREFIX = "ds"
PAY_URL_RE = re.compile(r"^https://[^\s<>\"']{3,500}$")

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS shop_products (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        price_cents INTEGER NOT NULL,
        content TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS shop_orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        product_id INTEGER NOT NULL,
        price_cents INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'new',
        invoice_id TEXT,
        pay_url TEXT,
        error TEXT,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        paid_at INTEGER,
        delivered_at INTEGER
    )""",
    "CREATE INDEX IF NOT EXISTS ix_shop_orders_status ON shop_orders(status, created_at)",
    "CREATE INDEX IF NOT EXISTS ix_shop_orders_user ON shop_orders(user_id, id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_shop_orders_invoice ON shop_orders(invoice_id) "
    "WHERE invoice_id IS NOT NULL",
)


def now() -> int:
    return int(time.time())


def ensure_schema(db) -> None:
    """Create digishop tables if missing. Safe to call on every start."""
    with db.tx() as c:
        for sql in SCHEMA:
            c.execute(sql)


def has_schema(db) -> bool:
    row = db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shop_orders'")
    return row is not None


# ---------- money ----------

def parse_price(raw: str) -> int:
    """'5' / '4,99' / '0.1' USD -> cents. Raises ValueError outside LavePay limits."""
    text = (raw or "").strip().replace(",", ".").replace("$", "").strip()
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("price") from exc
    if not value.is_finite() or value != value.quantize(Decimal("0.01"), rounding=ROUND_DOWN):
        raise ValueError("price")
    cents = int(value * 100)
    if not MIN_PRICE_CENTS <= cents <= MAX_PRICE_CENTS:
        raise ValueError("price")
    return cents


def usd(cents: int) -> str:
    """Cents -> LavePay amount string with two decimals ('4.99')."""
    return f"{int(cents) // 100}.{int(cents) % 100:02d}"


def show_usd(cents: int) -> str:
    return f"{usd(cents)} $"


def order_ref(bot_id: int, order_id: int) -> str:
    return f"{ORDER_PREFIX}-{int(bot_id)}-{int(order_id)}"


def safe_pay_url(raw: Any) -> str | None:
    url = str(raw or "").strip()
    return url if PAY_URL_RE.fullmatch(url) else None


# ---------- products ----------

def add_product(db, title: str, description: str, price_cents: int, content: str) -> int:
    ts = now()
    cur = db.exec(
        "INSERT INTO shop_products(title, description, price_cents, content, is_active, created_at, updated_at) "
        "VALUES(?,?,?,?,1,?,?)",
        title[:TITLE_MAX], description[:DESCRIPTION_MAX], int(price_cents), content[:CONTENT_MAX], ts, ts,
    )
    return int(cur.lastrowid)


def product(db, pid: int, *, active_only: bool = True):
    sql = "SELECT * FROM shop_products WHERE id=?" + (" AND is_active=1" if active_only else "")
    return db.one(sql, int(pid))


def products_page(db, page: int, per_page: int, *, active_only: bool = True) -> tuple[list, int, int]:
    where = "WHERE is_active=1" if active_only else ""
    total = int(db.scalar(f"SELECT COUNT(*) FROM shop_products {where}") or 0)
    pages = max(1, -(-total // per_page))
    page = min(max(int(page), 0), pages - 1)
    rows = db.all(
        f"SELECT * FROM shop_products {where} ORDER BY id DESC LIMIT ? OFFSET ?", per_page, page * per_page,
    )
    return rows, page, pages


def set_active(db, pid: int, active: bool) -> bool:
    cur = db.exec(
        "UPDATE shop_products SET is_active=?, updated_at=? WHERE id=?", 1 if active else 0, now(), int(pid),
    )
    return cur.rowcount == 1


# ---------- orders: child side ----------

def open_order(db, uid: int, pid: int):
    return db.one(
        "SELECT * FROM shop_orders WHERE user_id=? AND product_id=? AND status IN ('new','pending') "
        "ORDER BY id DESC LIMIT 1",
        int(uid), int(pid),
    )


def create_order(db, uid: int, pid: int) -> tuple[Any, bool]:
    """Return (order, created). Reuses the user's open order for the same product."""
    with db.tx() as c:
        row = c.execute(
            "SELECT * FROM shop_orders WHERE user_id=? AND product_id=? AND status IN ('new','pending') "
            "ORDER BY id DESC LIMIT 1",
            (int(uid), int(pid)),
        ).fetchone()
        if row:
            return row, False
        p = c.execute("SELECT price_cents FROM shop_products WHERE id=? AND is_active=1", (int(pid),)).fetchone()
        if not p:
            return None, False
        ts = now()
        cur = c.execute(
            "INSERT INTO shop_orders(user_id, product_id, price_cents, status, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?)",
            (int(uid), int(pid), int(p["price_cents"]), ST_NEW, ts, ts),
        )
        row = c.execute("SELECT * FROM shop_orders WHERE id=?", (cur.lastrowid,)).fetchone()
        return row, True


def order_for(db, oid: int, uid: int):
    return db.one("SELECT * FROM shop_orders WHERE id=? AND user_id=?", int(oid), int(uid))


def claim_delivery(db, oid: int, uid: int):
    """Atomically move a paid order of this user to delivered.

    Returns the product row when this call won the claim, otherwise None.
    A second call (double tap, two devices) gets None and must not send content.
    """
    with db.tx() as c:
        cur = c.execute(
            "UPDATE shop_orders SET status=?, delivered_at=?, updated_at=? "
            "WHERE id=? AND user_id=? AND status=? AND invoice_id IS NOT NULL",
            (ST_DELIVERED, now(), now(), int(oid), int(uid), ST_PAID),
        )
        if cur.rowcount != 1:
            return None
        row = c.execute(
            "SELECT p.* FROM shop_orders o JOIN shop_products p ON p.id=o.product_id WHERE o.id=?", (int(oid),),
        ).fetchone()
        return row


def user_orders(db, uid: int, page: int, per_page: int) -> tuple[list, int, int]:
    total = int(db.scalar("SELECT COUNT(*) FROM shop_orders WHERE user_id=?", int(uid)) or 0)
    pages = max(1, -(-total // per_page))
    page = min(max(int(page), 0), pages - 1)
    rows = db.all(
        "SELECT o.*, p.title FROM shop_orders o JOIN shop_products p ON p.id=o.product_id "
        "WHERE o.user_id=? ORDER BY o.id DESC LIMIT ? OFFSET ?",
        int(uid), per_page, page * per_page,
    )
    return rows, page, pages


def delivered_content(db, oid: int, uid: int) -> str | None:
    row = db.one(
        "SELECT p.content FROM shop_orders o JOIN shop_products p ON p.id=o.product_id "
        "WHERE o.id=? AND o.user_id=? AND o.status=?",
        int(oid), int(uid), ST_DELIVERED,
    )
    return row["content"] if row else None


# ---------- orders: constructor side ----------

def new_orders(db, limit: int = 20) -> list:
    return db.all("SELECT * FROM shop_orders WHERE status=? ORDER BY id LIMIT ?", ST_NEW, limit)


def pending_orders(db, limit: int = 50) -> list:
    return db.all("SELECT * FROM shop_orders WHERE status=? ORDER BY id LIMIT ?", ST_PENDING, limit)


def mark_invoiced(db, oid: int, invoice_id: str, pay_url: str | None) -> bool:
    cur = db.exec(
        "UPDATE shop_orders SET status=?, invoice_id=?, pay_url=?, error=NULL, updated_at=? "
        "WHERE id=? AND status=?",
        ST_PENDING, str(invoice_id), pay_url, now(), int(oid), ST_NEW,
    )
    return cur.rowcount == 1


def mark_failed(db, oid: int, code: str, *, expected: str = ST_NEW, status: str = ST_FAILED) -> bool:
    cur = db.exec(
        "UPDATE shop_orders SET status=?, error=?, updated_at=? WHERE id=? AND status=?",
        status, str(code or "error")[:64], now(), int(oid), expected,
    )
    return cur.rowcount == 1


def mark_paid(db, oid: int, invoice_id: str) -> bool:
    cur = db.exec(
        "UPDATE shop_orders SET status=?, paid_at=?, updated_at=? WHERE id=? AND status=? AND invoice_id=?",
        ST_PAID, now(), now(), int(oid), ST_PENDING, str(invoice_id),
    )
    return cur.rowcount == 1


def expire_stale_new(db, *, ttl: int = NEW_ORDER_TTL, now_ts: int | None = None) -> int:
    ts = now() if now_ts is None else now_ts
    cur = db.exec(
        "UPDATE shop_orders SET status=?, error='no_invoice', updated_at=? WHERE status=? AND created_at<?",
        ST_EXPIRED, ts, ST_NEW, ts - ttl,
    )
    return cur.rowcount


def invoice_matches(order, inv: dict, bot_id: int) -> bool:
    """The paid invoice must be the one stored for this order, for this order ref and amount."""
    try:
        face = inv.get("face_amount") or inv.get("amount")
        same_amount = Decimal(str(face)) == Decimal(usd(order["price_cents"]))
    except (InvalidOperation, TypeError, ValueError):
        same_amount = False
    return (
        str(inv.get("id") or "") == str(order["invoice_id"] or "")
        and str(inv.get("order_id") or "") == order_ref(bot_id, order["id"])
        and inv.get("currency", "USD") == "USD"
        and same_amount
    )
