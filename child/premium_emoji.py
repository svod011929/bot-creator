"""Per-bot, owner-scoped premium presentation at the Telegram transport boundary.

No dependency upgrade: older aiogram models use their supported extra fields.
The original request is never mutated. Retry only a rejected BadRequest, not a
network timeout, to avoid duplicate messages. No custom emoji in reply keyboards.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from aiogram.client.default import Default
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup

from child.emoji_render import button_icon, render_html
from child.files import read_config

POSITIVE_TTL = 600
NEGATIVE_TTL = 120
_METHODS = frozenset(
    {
        "sendMessage",
        "editMessageText",
        "sendPhoto",
        "sendVideo",
        "sendAnimation",
        "sendDocument",
        "sendAudio",
        "sendVoice",
        "editMessageCaption",
        "editMessageReplyMarkup",
    }
)


class PremiumEmoji:
    def __init__(self, owner: Callable[[], int | None], *, clock=time.monotonic):
        self.owner = owner
        self.clock = clock
        self.uid = None
        self.allowed = False
        self.until = 0.0
        self.denied_until = 0.0
        self.lock = asyncio.Lock()

    def current_owner(self) -> int | None:
        try:
            uid = self.owner()
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            uid = None
        uid = uid if type(uid) is int and 0 < uid < 2**63 else None
        if uid != self.uid:
            self.uid, self.allowed, self.until, self.denied_until = uid, False, 0.0, 0.0
        return uid

    def observe(self, user) -> None:
        uid = self.current_owner()
        if uid is None or getattr(user, "id", None) != uid or getattr(user, "is_bot", True):
            return
        self.allowed = getattr(user, "is_premium", None) is True
        self.until = self.clock() + (POSITIVE_TTL if self.allowed else NEGATIVE_TTL)

    async def enabled(self, bot) -> bool:
        uid = self.current_owner()
        if uid is None or self.denied_until > self.clock():
            return False
        if self.until > self.clock():
            return self.allowed
        async with self.lock:
            if self.current_owner() != uid or self.denied_until > self.clock():
                return False
            if self.until <= self.clock():
                self.allowed = False
                self.until = self.clock() + NEGATIVE_TTL
                try:
                    member = await asyncio.wait_for(bot.get_chat_member(uid, uid), timeout=1.5)
                    if self.current_owner() == uid:
                        self.observe(member.user)
                except (TelegramAPIError, TimeoutError, AttributeError):
                    pass  # Unknown membership -> Unicode. The bot may not know the owner yet.
            return self.current_owner() == uid and self.allowed and self.denied_until <= self.clock()

    async def __call__(self, make_request, bot, method):
        if getattr(method, "__api_method__", None) not in _METHODS:
            return await make_request(bot, method)
        # Positive numeric chat IDs are private chats. Do not guess whether a negative ID is a channel.
        chat = getattr(method, "chat_id", None)
        if type(chat) is not int or chat <= 0 or getattr(method, "business_connection_id", None):
            return await make_request(bot, method)
        try:
            changes = premium_changes(bot, method)
        except (ValueError, TypeError, AttributeError):
            return await make_request(bot, method)
        if not changes or not await self.enabled(bot):
            return await make_request(bot, method)
        uid = self.uid
        try:
            return await make_request(bot, method.model_copy(update=changes))
        except TelegramBadRequest as exc:
            message = str(exc).lower()
            if "too long" in message:
                return await make_request(bot, method)
            if not any(
                term in message
                for term in (
                    "custom emoji",
                    "custom_emoji",
                    "emoji_id",
                    "emoji id",
                    "document_invalid",
                    "premium_required",
                    "can't parse entities",
                )
            ):
                raise
            if self.current_owner() == uid:
                self.denied_until = self.clock() + NEGATIVE_TTL
            return await make_request(bot, method)


def premium_changes(bot, method) -> dict:
    changes = {}
    mode = getattr(method, "parse_mode", None)
    if isinstance(mode, Default):
        mode = bot.default.parse_mode
    # Markdown and explicit entities have their own offset/escaping semantics. Preserve them.
    if mode == "HTML":
        for field, entities in (("text", "entities"), ("caption", "caption_entities")):
            text = getattr(method, field, None)
            if isinstance(text, str) and not getattr(method, entities, None):
                rendered = render_html(text)
                if rendered != text:
                    changes[field] = rendered
    markup = getattr(method, "reply_markup", None)
    if isinstance(markup, InlineKeyboardMarkup):
        rows = []
        changed = False
        for row in markup.inline_keyboard:
            new = []
            for position, button in enumerate(row, 1):
                icon = None if getattr(button, "icon_custom_emoji_id", None) else button_icon(button.text)
                if (
                    not icon
                    and not getattr(button, "icon_custom_emoji_id", None)
                    and (button.callback_data or "").startswith("rs:tap:")
                ):
                    icon = button_icon(f"{button.text} {position}")
                if icon and not button.pay and not button.callback_game:
                    # model_copy(update=...) on older Pydantic models does not serialize unknown keys.
                    # Re-validate so aiogram's extra='allow' serializes the Bot API 9.4 field as well.
                    data = button.model_dump(exclude_none=True)
                    data.update(text=icon[0], icon_custom_emoji_id=icon[1])
                    button = type(button).model_validate(data)
                    changed = True
                new.append(button)
            rows.append(new)
        if changed:
            changes["reply_markup"] = markup.model_copy(update={"inline_keyboard": rows})
    return changes


def install(bot, owner: Callable[[], int | None]) -> PremiumEmoji:
    state = PremiumEmoji(owner)
    bot.session.middleware(state)
    bot._creator_premium_emoji = state
    return state


def install_child(bot, bot_dir) -> PremiumEmoji:
    from pathlib import Path

    from child.interface import Interface

    root = Path(bot_dir)
    bot.session.middleware(Interface(root.parent.parent, "id" + root.name, read_config(root).get("template")))
    return install(bot, lambda: read_config(bot_dir).get("owner_id"))


async def observe_owner(handler, event, data):
    state = getattr(data.get("bot"), "_creator_premium_emoji", None)
    if isinstance(state, PremiumEmoji):
        state.observe(getattr(event, "from_user", None))
    return await handler(event, data)
