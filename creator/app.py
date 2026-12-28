"""Сборка приложения конструктора."""
from __future__ import annotations

from aiogram import Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage

from child.premium_emoji import observe_owner
from creator.handlers import build_routers
from creator.handlers.common import UserMiddleware
from creator.handlers.gate import SubscribeMiddleware
from creator.menu_history import MenuHistory
from creator.services import Ctx


def build_dispatcher(ctx: Ctx) -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    dp["ctx"] = ctx
    dp.message.outer_middleware(observe_owner)
    dp.callback_query.outer_middleware(observe_owner)
    mw = UserMiddleware()
    sub = SubscribeMiddleware()
    dp.message.outer_middleware(mw)
    dp.callback_query.outer_middleware(mw)
    dp.message.outer_middleware(sub)
    dp.callback_query.outer_middleware(sub)
    from creator.owner_nav import OwnerHistory
    from creator.owner_ui import build as build_workspace
    dp.callback_query.outer_middleware(OwnerHistory())
    dp.callback_query.outer_middleware(MenuHistory())
    from creator.exchange_ui import build_market
    for r in build_routers():
        dp.include_router(r)
        if r.name == "common":
            from creator.rs29_admin import build
            dp.include_router(build_workspace(ctx))
            dp.include_router(build(ctx))
            dp.include_router(build_market(ctx))
    return dp
