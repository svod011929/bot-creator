"""Constructor-side invoices for the «Цифровой магазин» (digishop) template.

The owner's LavePay API key stays in the constructor, encrypted in
``owner_lavepay_shops`` (same storage and helpers as owner payouts). The child
only writes ``new`` orders into its own ``bot.db``; this service creates the
invoice with the owner's key, stores ``invoice_id`` / ``pay_url`` and polls the
status. An order becomes ``paid`` only when the invoice id, the order reference
and the amount all match. Delivery itself is done atomically by the child.

No key, key blob or raw provider error is written to the child database,
config or logs. Users see only short Russian status texts.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from child import digishop_store as store
from child.db import ChildDB
from creator.lavepay import LavePayError
from creator.owner_payouts import owner_client, shop_plain_key

if TYPE_CHECKING:  # pragma: no cover
    from creator.services import Ctx

log = logging.getLogger("digishop_invoices")

TEMPLATE = "digishop"
POLL_EVERY = 10
INVOICE_TTL = 3600


def shop_ready(db, bot_id: int) -> bool:
    """True when this bot's current owner has an active LavePay shop connected."""
    row = db.bot(bot_id)
    if not row or row["template"] != TEMPLATE or row["deleted"]:
        return False
    shop = db.owner_lavepay_public(bot_id)
    return bool(shop and shop.get("owner_id") == row["owner_id"] and shop.get("status") == "active")


def child_flags(db, bot_id: int) -> dict[str, Any]:
    """Non-secret flags for config.json. Only a boolean, never the key or merchant data."""
    row = db.bot(bot_id)
    if not row or row["template"] != TEMPLATE:
        return {}
    return {"digishop_pay_ready": shop_ready(db, bot_id)}


class DigishopInvoiceService:
    def __init__(self, ctx: Ctx, client_factory=None):
        self.ctx = ctx
        self._client_factory = client_factory
        self._lock = asyncio.Lock()
        self._open: dict[int, ChildDB] = {}

    def bot_dir(self, bot_id: int) -> Path:
        return Path(self.ctx.cfg.bots_dir) / str(bot_id)

    def _db(self, bot_id: int) -> ChildDB:
        db = self._open.get(bot_id)
        if db is None:
            db = ChildDB(self.bot_dir(bot_id) / "bot.db")
            store.ensure_schema(db)
            self._open[bot_id] = db
        return db

    def close(self) -> None:
        for db in self._open.values():
            try:
                db.conn.close()
            except Exception:  # noqa: BLE001
                pass
        self._open.clear()

    async def _client(self, bot_id: int):
        if self._client_factory is not None:
            return await self._client_factory(bot_id)
        return await owner_client(self.ctx.cfg, self.ctx.db, bot_id)

    async def poll_once(self) -> None:
        async with self._lock:
            for bot in self.ctx.db.all("SELECT id,template FROM bots WHERE template IN (?, 'gram') AND deleted=0", TEMPLATE):
                bot_id = bot["id"]
                if not (self.bot_dir(bot_id) / "bot.db").exists():
                    continue
                try:
                    if bot["template"] == "gram":
                        from creator.gram_pay import process
                        if getattr(self.ctx.cfg, "gram_access", ""):
                            await process(self, bot_id)
                    else:
                        await self.process_bot(bot_id)
                except Exception:  # noqa: BLE001
                    self.ctx.ops.item_failed("digishop")
                    log.exception("digishop poll failed bot=%s", bot_id)

    async def poll_loop(self, every: int = POLL_EVERY) -> None:
        while True:
            with self.ctx.ops.cycle("digishop"):
                try:
                    await self.poll_once()
                except Exception:  # noqa: BLE001
                    self.ctx.ops.item_failed("digishop")
                    log.exception("digishop poll loop failed")
            await asyncio.sleep(every)

    async def process_bot(self, bot_id: int) -> None:
        db = self._db(bot_id)
        store.expire_stale_new(db)
        news = store.new_orders(db)
        pending = store.pending_orders(db)
        if not news and not pending:
            return
        if not shop_ready(self.ctx.db, bot_id) or shop_plain_key(self.ctx.cfg, self.ctx.db, bot_id) is None:
            # No shop: new orders fail politely; nothing is charged anywhere.
            for order in news:
                store.mark_failed(db, order["id"], "not_configured")
            return
        client = await self._client(bot_id)
        try:
            for order in news:
                await self._create(db, client, bot_id, order)
            for order in pending:
                await self._reconcile(db, client, bot_id, order)
        finally:
            await client.close()

    async def _create(self, db: ChildDB, client, bot_id: int, order) -> None:
        p = store.product(db, order["product_id"], active_only=False)
        title = (p["title"] if p else "Цифровой товар")[:200]
        try:
            inv = await client.create_invoice(
                store.usd(order["price_cents"]),
                description=title,
                order_id=store.order_ref(bot_id, order["id"]),
                ttl=INVOICE_TTL,
            )
        except LavePayError as exc:
            log.warning("digishop invoice failed bot=%s order=%s code=%s", bot_id, order["id"], exc.code)
            store.mark_failed(db, order["id"], exc.code)
            return
        inv_id = str((inv or {}).get("id") or "")
        if not inv_id:
            store.mark_failed(db, order["id"], "bad_response")
            return
        store.mark_invoiced(db, order["id"], inv_id, store.safe_pay_url((inv or {}).get("pay_url")))

    async def _reconcile(self, db: ChildDB, client, bot_id: int, order) -> None:
        try:
            inv = await client.get_invoice(order["invoice_id"])
        except LavePayError as exc:
            log.info("digishop invoice check failed bot=%s order=%s code=%s", bot_id, order["id"], exc.code)
            return
        if not isinstance(inv, dict):
            return
        status = str(inv.get("status") or "")
        if status == "paid":
            if store.invoice_matches(order, inv, bot_id):
                store.mark_paid(db, order["id"], order["invoice_id"])
            else:
                log.error("digishop invoice mismatch bot=%s order=%s", bot_id, order["id"])
                store.mark_failed(db, order["id"], "mismatch", expected=store.ST_PENDING,
                                  status=store.ST_MISMATCH)
        elif status in store.FINAL_INVOICE_STATUSES:
            store.mark_failed(db, order["id"], status, expected=store.ST_PENDING, status=status)
