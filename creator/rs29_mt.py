"""Owner MTProto adapter. A payment must be claimed in durable storage before send()."""

import asyncio
import json
import re
import sys
import weakref
from contextlib import asynccontextmanager, suppress
from functools import lru_cache
from pathlib import Path

from child import rs29 as pay
from child.rs27 import check
from creator import rs29 as service
from creator.secretbox import box_for, decrypt, encrypt

_locks = weakref.WeakValueDictionary()


@lru_cache(maxsize=1)
def libraries():
    # Fingerprinted pure-Python wheels in this release. No pip, global installation or network on startup.
    paths = [
        str(Path(__file__).with_name("rs29_lib") / name)
        for name in (
            "telethon-1.46.0-py3-none-any.whl",
            "qrcode-8.2-py3-none-any.whl",
            "pyasn1-0.6.5-py3-none-any.whl",
            "rsa-4.9.1-py3-none-any.whl",
            "pyaes-1.6.1-py3-none-any.whl",
        )
    ]
    check(all(Path(p).is_file() for p in paths))
    sys.path[:0] = paths
    try:
        import qrcode
        import telethon
        from telethon.sessions import StringSession

        check(telethon.__version__ == "1.46.0")
        return telethon, StringSession, qrcode
    finally:
        for path in paths:
            sys.path.remove(path)


def make_client(api_id, api_hash, session=None):
    tg, store, _ = libraries()
    return tg.TelegramClient(
        store(session),
        api_id,
        api_hash,
        device_model="RefStars • Выплаты владельца",
        app_version="7A.29.1",
        timeout=10,
        request_retries=2 if session is None else 0,
        connection_retries=0,
        auto_reconnect=False,
        flood_sleep_threshold=0,
        receive_updates=session is None,
        raise_last_call_error=True,
    )


async def close(client, revoke=False):
    success = False
    if revoke:
        with suppress(Exception):
            success = bool(await asyncio.wait_for(client.log_out(), timeout=8))
    with suppress(Exception):
        await asyncio.wait_for(client.disconnect(), timeout=6)
    return success


def existing(cfg, row):
    data = json.loads(decrypt(box_for(cfg.data_dir, cfg.owner_payout_key), row["mt_secret"]))
    check(len(data) == 6 and data[:3] == [row["bot_id"], row["owner"], row["epoch"]])
    return make_client(*data[3:])


def owner_lock(uid):
    return _locks.setdefault(uid, asyncio.Lock())


@asynccontextmanager
async def signed(cfg, row):
    async with owner_lock(row["owner"]):
        c = existing(cfg, row)
        try:
            await c.connect()
            me = await c.get_me()
            check(me and not me.bot and me.id == row["owner"], "Проверьте сессию владельца.")
            yield c
        finally:
            await close(c)


async def revoke(cfg, row):
    async with owner_lock(row["owner"]):
        c = existing(cfg, row)
        try:
            await c.connect()
            return bool(await c.log_out())
        finally:
            await close(c)


async def inventory(c):
    tg, _, _ = libraries()
    status = await c(tg.functions.payments.GetStarsStatusRequest(peer=tg.types.InputPeerSelf()))
    balance = getattr(status.balance, "amount", status.balance)
    check(type(balance) is int)
    catalog = await c(tg.functions.payments.GetStarGiftsRequest(hash=0))
    offers = []
    for g in catalog.gifts:
        if not isinstance(g, tg.types.StarGift) or g.sold_out or g.auction or g.require_premium:
            continue
        if g.stars <= 0 or g.id <= 0 or g.availability_remains == 0 or g.per_user_remains == 0:
            continue
        if g.locked_until_date and g.locked_until_date.timestamp() > pay.now():
            continue
        attrs = getattr(g.sticker, "attributes", None) or []
        emoji = next((a.alt for a in attrs if getattr(a, "alt", None)), "🎁")
        offers.append((str(g.id), g.stars, emoji[:12], g.convert_stars or 0))
    return balance, offers


async def refresh(cfg, db, row):
    bid, owner = row["bot_id"], row["owner"]
    async with signed(cfg, row) as c:
        balance, offers = await inventory(c)
    check(service.account(db, bid, owner)["revision"] == row["revision"])
    with service.child(cfg, db, bid, owner) as d:
        pay.cache(d, offers)
    return balance, len(offers)


async def prepare(c, uid, name, order):
    tg, _, _ = libraries()
    entity = await c.get_entity("@" + name)
    check(isinstance(entity, tg.types.User) and not entity.bot and not entity.deleted and entity.id == uid, "recipient")
    peer = await c.get_input_entity(entity)
    check(isinstance(peer, tg.types.InputPeerUser) and peer.user_id == uid, "recipient")
    balance, gifts = await inventory(c)
    check(balance >= order["quantity"], "funds")
    check(
        any(
            gid == order["item"] and amount == order["quantity"] and exchange == order["exchange"]
            for gid, amount, _, exchange in gifts
        ),
        "catalog",
    )
    invoice = tg.types.InputInvoiceStarGift(peer=peer, gift_id=int(order["item"]), hide_name=False)
    form = await c(tg.functions.payments.GetPaymentFormRequest(invoice=invoice))
    check(
        isinstance(form, tg.types.payments.PaymentFormStarGift)
        and form.invoice.currency == "XTR"
        and sum(p.amount for p in form.invoice.prices) == order["quantity"],
        "catalog",
    )
    return tg.functions.payments.SendStarsFormRequest(form_id=form.form_id, invoice=invoice)


async def send(c, request):
    tg, _, _ = libraries()
    result = await c(request)
    check(isinstance(result, tg.types.payments.PaymentResult), "uncertain")
    return "tg-form:" + str(request.form_id), None


def response(msg, ok=False, **kw):
    return {"ok": ok, "message": msg, **kw}


class Logins:
    """Short lived QR attempts. Only the matching owner can start, observe and finish a login."""

    def __init__(self):
        self.pending = {}

    async def close(self):
        tasks = [x[1] for x in self.pending.values()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.pending.clear()

    async def handle(self, cfg, db, uid, body, verify):
        bid = body.get("bot_id")
        ticket = body.get("ticket")
        check(type(bid) is int and 0 < bid < 2**63 and isinstance(ticket, str) and len(ticket) == 32 and verify() == uid)
        key = (bid, uid, ticket)
        action = body.get("action")
        row = service.account(db, bid, uid)
        if action == "local":
            from creator import rs29_pair

            return rs29_pair.configure(cfg, db, bid, uid, body, verify)
        check(
            action in ("status", "stars", "qr")
            and not (set(body) - {"ticket", "bot_id", "action", "consent", "api_id", "api_hash", "key"})
        )
        if action == "status":
            check(key in self.pending)
            task = self.pending[key][1]
            if not task.done():
                return response("Ожидаем подтверждение в Telegram.", waiting=True)
            self.pending.pop(key, None)
            return task.result() if not task.cancelled() else response("Вход отменён.")
        check(row["ticket"] == ticket and row["expires"] > pay.now() and body.get("consent") is True)
        if action == "stars":
            check(ticket.startswith("F") and not row["credential"])
            return await service.connect(cfg, db, uid, body, verify)
        check(action == "qr" and ticket.startswith("M") and not row["mt_secret"])
        aid, ah = body.get("api_id"), body.get("api_hash")
        check(type(aid) is int and 0 < aid < 2**31 and isinstance(ah, str) and re.fullmatch("[a-f0-9A-F]{32}", ah))
        check(not any(k[1] == uid and not t.done() for k, (_, t) in self.pending.items()) and len(self.pending) < 64)
        with service.child(cfg, db, bid, uid):
            pass
        future = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(self.attempt(cfg, db, row, aid, ah, verify, future))
        self.pending[key] = (future, task)

        def prune():
            if self.pending.get(key) == (future, task):
                self.pending.pop(key, None)
                if not task.done():
                    task.cancel()

        asyncio.get_running_loop().call_later(120, prune)
        return await asyncio.shield(future)

    async def attempt(self, cfg, db, row, aid, ah, verify, future):
        bid, uid = row["bot_id"], row["owner"]
        c = None
        stored = False
        msg = response("Вход не выполнен. Проверьте API ID, API Hash и доступ к Telegram.")
        try:
            c = make_client(aid, ah)
            await asyncio.wait_for(c.connect(), timeout=14)
            qr = await asyncio.wait_for(c.qr_login(), timeout=12)
            matrix = libraries()[2].QRCode(border=4)
            matrix.add_data(qr.url)
            payload = response(
                "Отсканируйте QR-код в Telegram на другом устройстве.",
                True,
                waiting=True,
                matrix=matrix.get_matrix(),
                expires=int(qr.expires.timestamp()),
            )
            login = asyncio.create_task(qr.wait())
            if not future.done():
                future.set_result(payload)
            me = await asyncio.wait_for(login, timeout=50)
            check(me and me.id == uid and not me.bot and verify() == uid)
            current = service.account(db, bid, uid)
            check(
                current["ticket"] == row["ticket"]
                and current["expires"] > pay.now()
                and current["epoch"] == row["epoch"]
                and current["revision"] == row["revision"]
            )
            session = c.session.save()
            check(session)
            value = encrypt(box_for(cfg.data_dir, cfg.owner_payout_key), json.dumps([bid, uid, row["epoch"], aid, ah, session]))
            service.change(cfg, db, bid, uid, row["revision"], mt_secret=value)
            stored = True
            msg = response("Аккаунт владельца подключён. Закройте окно, обновите баланс и включите подарки.", True)
        except asyncio.TimeoutError:
            msg = response("Срок QR-кода истёк. Запросите новый.")
        except Exception as exc:
            if type(exc).__name__ == "SessionPasswordNeededError":
                msg = response("Telegram запросил пароль 2FA. Вход остановлен. Никому не передавайте пароль.")
            elif isinstance(exc, ValueError):
                msg = response("Подключение отклонено. Убедитесь, что вошли как владелец, и откройте настройки заново.")
        finally:
            if not future.done():
                future.set_result(msg)
            if c is not None:
                await close(c, revoke=not stored)
        return msg
