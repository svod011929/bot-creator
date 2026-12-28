"""Read-only Telegram lookups. The installer invokes this as botcreator."""

import asyncio

from aiogram import Bot

from child.emoji_packs import BASE, refresh
from creator.config import load_config


async def audit():
    cfg = load_config()
    async with Bot(cfg.bot_token) as bot:
        doc = await asyncio.wait_for(refresh(bot, cfg.data_dir), timeout=23)
    missing = doc["missing"]
    print(
        f"Telegram · ID подтверждено {doc['recognized']} из {doc['checked']}. "
        f"Эмодзи интерфейса {len(BASE) - len(missing)}/{len(BASE)}."
    )
    if missing:
        print("Обычные символы до следующей проверки · " + " ".join(missing))
    if doc["failed"]:
        print("Недоступные наборы · " + ", ".join(doc["failed"]))


if __name__ == "__main__":
    try:
        asyncio.run(audit())
    except Exception:
        print("Telegram · проверка эмодзи не завершена. Повтор в фоне.")
        raise SystemExit(1) from None
