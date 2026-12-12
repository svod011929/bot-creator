"""Server-side admin access check shared by admin routers."""
from __future__ import annotations

from aiogram.types import CallbackQuery, Message

from creator.services import Ctx


def own_private_chat(event) -> bool:
    """Reject groups, forwarded/inline callbacks and other users’ private chats."""
    user = getattr(event, "from_user", None)
    message = event.message if isinstance(event, CallbackQuery) else event
    return (user is not None and isinstance(message, Message) and message.chat.type == "private"
            and message.chat.id == user.id)


def private_admin(event, ctx: Ctx) -> bool:
    """Full admin only. Delegated permissions never satisfy this check."""
    return own_private_chat(event) and ctx.is_admin(event.from_user.id)
