"""Non-blocking fallback for the optional exchange feed."""

import re

from child.files import read_config
from child.money import fmt
from child.sponsor_proxy import SponsorProxy
from child.ui import url_btn


async def offers(app, uid):
    try:
        cfg = read_config(app.dir)
        name = str(cfg.get("creator_username") or "").lstrip("@")
        if not (cfg.get("network_socket") and cfg.get("network_key") and re.fullmatch("[a-zA-Z0-9_]{3,32}", name)):
            return []
        proxy = SponsorProxy(cfg["network_socket"], cfg["network_key"], timeout=1.5)
        try:
            status, data, _ = await proxy.post("network", "/offers", {"uid": uid})
        finally:
            await proxy.close()
        if status != 200 or not isinstance(data, dict):
            return []
        rows = []
        for item in data["offers"][:3]:
            if re.fullmatch("[a-zA-Z0-9_-]{24}", item["ticket"]) and type(item["reward"]) is int and item["reward"] > 0:
                rows.append(
                    [
                        url_btn(
                            f"🌐 +{fmt(item['reward'])} ₽ · {item['title'][:36]}",
                            f"https://t.me/{name}?start=net_{item['ticket']}",
                        )
                    ]
                )
        return rows
    except (AttributeError, TypeError, KeyError, ValueError, OSError, TimeoutError):
        return []


async def blocked(app, event, uid):
    from aiogram.types import CallbackQuery, Message

    from child.ui import ikb

    message = event.message if isinstance(event, CallbackQuery) else event
    if not isinstance(message, Message) or message.chat.type != "private" or message.successful_payment:
        return False
    try:
        cfg = read_config(app.dir)
        if not cfg.get("paid_op"):
            return False
        proxy = SponsorProxy(cfg["network_socket"], cfg["network_key"], timeout=5)
        try:
            status, data, _ = await proxy.post("network", "/offers", {"uid": uid, "op": True})
        finally:
            await proxy.close()
        url = (data or {}).get("url")
        if status != 200 or not url or not re.fullmatch(r"https://t.me/[a-zA-Z0-9_]+", url):
            return False
    except (AttributeError, KeyError, ValueError, OSError, TypeError):
        return False
    if isinstance(event, CallbackQuery):
        await event.answer()
    await message.answer(
        "📌 Для доступа подпишитесь на канал спонсора и повторите действие. Подписка проверяется при входе в течение суток.",
        reply_markup=ikb([url_btn("Подписаться", url)]),
    )
    return True
