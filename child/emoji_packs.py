"""One shared cache for Creator and all workers. No user messages or credentials stored."""

import asyncio
import json
import logging
import time
from pathlib import Path

from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter

from child.files import _atomic_write

PACKS = (
    "TwemojiObjects1",
    "TwemojiObjects2",
    "TwemojiTravel",
    "TwemojiActivities",
    "TwemojiFoods",
    "TwemojiHands",
    "TwemojiTimeWeather",
    "TwemojiAnimals",
    "TwemojiSymbols1",
    "TwemojiSymbols2",
    "TwemojiSmileys",
    "BasicinterfaceEmoji",
    "FinanceAnimations",
    "MerchantsPay",
    "TgPremiumIcons",
    "TgAndroidIcons",
    "tgiosicons",
    "NewsEmoji",
)
BASE = json.loads(Path(__file__).with_name("emoji_map.json").read_text())
CACHE = "emoji-packs-715.json"
log = logging.getLogger(__name__)


def read(path):
    try:
        if path.is_symlink() or path.stat().st_size > 2000000:
            return {}
        doc = json.loads(path.read_text())
        if isinstance(doc, dict) and isinstance(doc.get("packs"), dict):
            return doc
    except (ValueError, OSError):
        pass
    return {}


def merge(doc):
    return doc.get("verified", {})


def normalized(s):
    return (s or "").replace("\ufe0f", "").replace("\ufe0e", "")


async def verify(bot, packs):
    from child.emoji_render import _BUILTIN

    candidates = {}
    for symbol in set(BASE) | set(_BUILTIN):
        entry = BASE.get(symbol, {})
        original = _BUILTIN.get(symbol)
        options = []
        if original and (entry.get("fallback", symbol) == symbol or symbol in "✅🌟📢🔎"):
            options.append(original)
        for name in (entry.get("lookup"), *PACKS):
            ident = packs.get(name, {}).get(symbol)
            if ident and ident not in options:
                options.append(ident)
        if original and original not in options:
            options.append(original)
        candidates[symbol] = options
    ids = sorted({ident for row in candidates.values() for ident in row})
    valid = {}
    for pos in range(0, len(ids), 200):
        batch = ids[pos : pos + 200]
        result = await bot.get_custom_emoji_stickers(custom_emoji_ids=batch, request_timeout=8)
        for sticker in result:
            if sticker.type == "custom_emoji" and sticker.custom_emoji_id in batch:
                valid[sticker.custom_emoji_id] = normalized(sticker.emoji)
    if ids and not valid:
        raise ValueError("Empty custom emoji response")
    selected = {}
    for symbol, options in candidates.items():
        expected = BASE.get(symbol, {}).get("fallback", symbol)
        for ident in options:
            if ident in valid and (valid[ident] == symbol or (ident == _BUILTIN.get(symbol) and valid[ident] == expected)):
                selected[symbol] = ident
                break
    return dict(
        verified=selected,
        checked=len(ids),
        recognized=len(valid),
        missing=sorted(set(BASE) - set(selected)),
        unavailable=sorted(set(ids) - set(valid)),
        timestamp=int(time.time()),
    )


async def refresh(bot, root, delay=0.15):
    path = Path(root) / CACHE
    doc = read(path)
    packs = doc.setdefault("packs", {})
    failed = []
    for name in PACKS:
        try:
            result = await bot.get_sticker_set(name=name, request_timeout=5)
            if result.sticker_type != "custom_emoji" or result.name.lower() != name.lower():
                failed.append(name)
                continue
            items = {}
            for sticker in result.stickers:
                symbol = normalized(sticker.emoji)
                if symbol in BASE and sticker.custom_emoji_id:
                    items.setdefault(symbol, sticker.custom_emoji_id)
            packs[name] = items
        except TelegramRetryAfter:
            raise
        except (TelegramAPIError, TimeoutError, OSError):
            failed.append(name)
        await asyncio.sleep(delay)
    audit = await verify(bot, packs)
    doc.update(audit, failed=failed)
    doc["next"] = int(time.time()) + (3600 if failed or audit["missing"] else 86400)
    _atomic_write(path, doc)
    log.info("Telegram emoji %d/%d, absent %s", len(BASE) - len(doc["missing"]), len(BASE), "".join(doc["missing"]))
    return doc


async def monitor(bot, root):
    while True:
        try:
            due = read(Path(root) / CACHE).get("next", 0)
            if type(due) is not int or due <= time.time():
                await refresh(bot, root)
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after)
        except Exception:
            log.warning("Emoji refresh failed; retaining local dictionary")
        await asyncio.sleep(600)
