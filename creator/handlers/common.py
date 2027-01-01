"""Старт, главное меню, общие middleware."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, TelegramObject

from child.inline_nav import clear_legacy_keyboard
from creator.handlers.access import own_private_chat
from creator.keyboards import BTN_ADMIN, BTN_HOME, MENU_BUTTONS, btn, ikb, miniapp_btn, url_btn
from creator.miniapp import launch_url
from creator.owner_catalog import github_visible, home
from creator.services import Ctx
from creator.ui import show
from creator.workspace import HOME_UNAVAILABLE, PUBLIC_WELCOME, home_text, owner_summary

router = Router(name="common")


class UserMiddleware(BaseMiddleware):
    """Регистрирует пользователя, блокирует забаненных, сбрасывает состояние по кнопкам меню."""

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        ctx: Ctx = data["ctx"]
        user = data.get("event_from_user")
        if user is None:
            return await handler(event, data)
        is_start = isinstance(event, Message) and (event.text or "").startswith("/start")
        row = ctx.db.user(user.id)
        if row is None and not is_start:
            ctx.db.upsert_user(user.id, user.username, user.full_name)
            row = ctx.db.user(user.id)
        if row is not None and row["banned"] and not ctx.is_admin(user.id):
            if isinstance(event, CallbackQuery):
                await event.answer("Доступ ограничен", show_alert=True)
            return None
        if (isinstance(event, Message) and (event.text != BTN_HOME or own_private_chat(event))
                and (event.text in MENU_BUTTONS or (event.text == BTN_ADMIN and ctx.has_admin_panel(user.id)))):
            state: FSMContext | None = data.get("state")
            if state is not None:
                ctx.discard_pending_secrets(user.id)
                await state.clear()
                data["raw_state"] = None
        return await handler(event, data)


@router.message(CommandStart())
async def start(message: Message, command: CommandObject, state: FSMContext, ctx: Ctx) -> None:
    await state.clear()
    ctx.bot_lists.pop(message.from_user.id, None)
    ctx.discard_pending_secrets(message.from_user.id)
    u = message.from_user
    if command.args and command.args.startswith(("events_", "teams_", "pres_", "sub_", "lpayout_", "rs29_")):
        if not own_private_chat(message):
            await message.answer(PUBLIC_WELCOME)
            return
        chunks = command.args.split("_")[1:]
        if len(chunks) != (2 if command.args.startswith("lpayout_") else 1):
            await message.answer("Бот не найден. Ссылка устарела. Откройте /menu.")
            return
        if not all(s.isascii() and s.isdigit() and len(s) <= 19 and 0 < int(s) < 2**63 for s in chunks):
            await message.answer("Бот не найден. Ссылка устарела. Откройте /menu.")
            return
    if command.args and command.args.startswith("rs29_"):
        from creator.rs29_admin import open_panel
        ctx.db.upsert_user(u.id, u.username, u.full_name, None)
        await open_panel(message, ctx, int(command.args.removeprefix("rs29_")))
        return
    if command.args and command.args.startswith("sub_"):
        from creator.handlers.subscription import screen
        try:
            bot_id = int(command.args.removeprefix("sub_"))
        except ValueError:
            await message.answer("Бот не найден")
            return
        ctx.db.upsert_user(u.id, u.username, u.full_name, None)
        await screen(message, state, ctx, bot_id)
        return
    if command.args and command.args.startswith("lpayout_"):
        from creator.handlers.owner_payouts import open_from_start
        try:
            bot_id_s, wid_s = command.args.removeprefix("lpayout_").split("_", 1)
            bot_id, wid = int(bot_id_s), int(wid_s)
        except ValueError:
            await message.answer("Заявка не найдена")
            return
        ctx.db.upsert_user(u.id, u.username, u.full_name, None)
        await open_from_start(message, ctx, bot_id, wid)
        return
    for prefix, label in (("events_", "События"), ("teams_", "Команды"),
                          ("pres_", "Оформление")):
        if command.args and command.args.startswith(prefix):
            try:
                bot_id = int(command.args.removeprefix(prefix))
            except ValueError:
                await message.answer("Бот не найден")
                return
            ctx.db.upsert_user(u.id, u.username, u.full_name, None)
            b = ctx.db.bot(bot_id)
            if not b or b["owner_id"] != u.id:
                await message.answer("Бот не найден или вы не владелец.")
                return
            from creator.content import callback
            from creator.presentation import callback as appearance
            if prefix == "pres_":
                route = appearance(bot_id, "home")
            elif b["template"] == {"events_": "clicker", "teams_": "refbot"}[prefix]:
                route = callback(b, "home")
            else:
                await message.answer("Этот раздел недоступен для текущего шаблона. Откройте /menu.")
                return
            await message.answer(
                f"🔗 {label} бота ID {bot_id}",
                reply_markup=ikb([btn(f"Открыть · {label}", route)], [btn("К карточке", f"b:{bot_id}:open")]),
            )
            return
    if own_private_chat(message) and (command.args or "").startswith("net_"):
        import re
        ticket=command.args[4:]
        if re.fullmatch(r"[a-zA-Z0-9_-]{24}",ticket):
            ctx.db.upsert_user(u.id,u.username,u.full_name,None)
            await message.answer("🌐 Персональное задание сети. Награда поступит на ваш баланс Креатора.",
                                 reply_markup=ikb([btn("Открыть задание",f"net:take:{ticket}")]))
            return
    if own_private_chat(message) and (command.args or "").startswith("job_"):
        raw = command.args[4:]
        if raw.isascii() and raw.isdigit() and len(raw) <= 18:
            ctx.db.upsert_user(u.id, u.username, u.full_name, None)
            await message.answer(f"Задание биржи №{int(raw)}", reply_markup=ikb(
                [btn("Открыть задание", f"ad:job:{int(raw)}")], [btn("Все задания", "ad:jobs:0")]))
            return
    ref = None
    if command.args and command.args.startswith("ref") and command.args[3:].isdigit():
        raw = command.args[3:]
        if raw.isascii() and len(raw) <= 16 and 0 < int(raw) < 2**52:
            ref = int(raw)
    is_new = ctx.db.upsert_user(u.id, u.username, u.full_name, ref)
    if own_private_chat(message):
        summary = owner_summary(ctx.db, u.id)
        text = home_text(summary, new=is_new) if summary is not None else HOME_UNAVAILABLE
        await clear_legacy_keyboard(message, u.id)
        await message.answer(text, reply_markup=home(ctx, u.id, summary))
    else:
        await message.answer(PUBLIC_WELCOME)
    if is_new and ref and ctx.db.user(u.id)["referrer_id"] == ref:
        try:
            await message.bot.send_message(ref, "👥 По вашей партнёрской ссылке зарегистрировался новый пользователь!")
        except Exception:  # noqa: BLE001
            pass


async def cancelled(target, state, ctx):
    uid = target.from_user.id
    data = await state.get_data()
    current = await state.get_state()
    if current == "Wizard:active" and data.get("pick") is not None and own_private_chat(target):
        from aiogram.types import ReplyKeyboardRemove
        message = target.message if isinstance(target, CallbackQuery) else target
        await message.answer("Выбор чата закрыт.", reply_markup=ReplyKeyboardRemove())
    await state.clear()
    ctx.discard_pending_secrets(uid)
    if own_private_chat(target) and ctx.is_admin(uid):
        ctx.deletion_prompts.pop(uid,None)
        if current and current.startswith(("Admin:", "StaffAccess:")):
            from creator import bot_broadcast
            bot_broadcast.clear_payload(uid)
            return ikb([btn("← В админку","a:main"),btn(BTN_HOME,"home:main")])
    if not own_private_chat(target):
        return None
    bid = data.get("bot_id")
    if type(bid) is int and 0 < bid < 2**63:
        row = ctx.db.bot(bid)
        if row and row["owner_id"] == uid:
            return ikb([btn("← К боту", f"b:{bid}:open"), btn(BTN_HOME, "home:main")])
    if current == "BotList:search":
        return ikb([btn("← К списку", "mybots"), btn(BTN_HOME, "home:main")])
    ctx.bot_lists.pop(uid, None)
    return home(ctx, uid, owner_summary(ctx.db, uid))


@router.callback_query(F.data == "cancel")
async def cancel_cb(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    await show(cb, "Ввод отменён.", await cancelled(cb, state, ctx))
    await cb.answer()


@router.message(F.text == "/cancel")
async def cancel_cmd(message: Message, state: FSMContext, ctx: Ctx) -> None:
    await message.answer("Ввод отменён.", reply_markup=await cancelled(message, state, ctx))


@router.message(F.text == "/help")
async def help_cmd(message: Message, ctx: Ctx) -> None:
    from creator.handlers.info import help_kb, help_text
    await show(message, help_text(ctx), help_kb(ctx))


@router.message(Command("web"))
async def web_cabinet(message: Message, ctx: Ctx, state: FSMContext) -> None:
    if not own_private_chat(message):
        await message.answer(PUBLIC_WELCOME)
        return
    if await state.get_state() is not None:
        await message.answer("Завершите текущую настройку или нажмите /cancel.")
        return
    url = launch_url(ctx.cfg, ctx.miniapp_ready)
    if not url:
        await message.answer("Веб-кабинет пока не подключён. Используйте обычное меню.")
        return
    await show(message, "🌐 <b>Веб-кабинет</b>\nБоты, управление и отчёты. Платежи — в чате.", ikb([miniapp_btn(url)]))


@router.message(Command("menu"))
@router.message(F.text == BTN_HOME)
async def workspace_menu(message: Message, state: FSMContext, ctx: Ctx) -> None:
    if not own_private_chat(message):
        await message.answer(PUBLIC_WELCOME)
        return
    await state.clear()
    ctx.bot_lists.pop(message.from_user.id, None)
    ctx.discard_pending_secrets(message.from_user.id)
    summary = owner_summary(ctx.db, message.from_user.id)
    if summary is None:
        await message.answer(HOME_UNAVAILABLE)
        return
    await clear_legacy_keyboard(message, message.from_user.id)
    await show(message, home_text(summary), home(ctx, message.from_user.id, summary))


@router.callback_query(F.data.startswith("home:"))
async def workspace_nav(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    if not own_private_chat(cb):
        await cb.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    route = (cb.data or "").removeprefix("home:")
    active = await state.get_state()
    if active and active != "CRM:catalog":
        await cb.answer("Завершите текущую настройку или нажмите /cancel.", show_alert=True)
        return
    if route == "github" and not github_visible(ctx.db):
        route = "main"
    if route == "main":
        await state.clear()
        ctx.bot_lists.pop(cb.from_user.id, None)
        ctx.discard_pending_secrets(cb.from_user.id)
    elif await state.get_state() is not None:
        await cb.answer("Завершите текущую настройку или нажмите /cancel.", show_alert=True)
        return
    if route == "main":
        summary = owner_summary(ctx.db, cb.from_user.id)
        if summary is None:
            await cb.answer(HOME_UNAVAILABLE, show_alert=True)
            return
        await show(cb, home_text(summary), home(ctx, cb.from_user.id, summary))
    elif route == "github":
        await show(
            cb,
            "🚀 <b>Хочешь запустить свой Креатор?</b>\n\n"
            "На GitHub есть исходный код и инструкция по установке.\n\n"
            "Если проект тебе понравился, поставь, пожалуйста, звезду ⭐ репозиторию. "
            "Для этого нажми <b>Star</b> на GitHub.",
            ikb(
                [url_btn("Открыть на GitHub", "https://github.com/svod011929/bot-creator/tree/main")],
                [btn(BTN_HOME, "home:main")],
            ),
        )
    elif route == "create":
        from creator.handlers.create import choose_cb
        await choose_cb(cb, state, ctx)
        return
    elif route == "bots":
        from creator.handlers.bot_list import open_list
        await open_list(cb, state, ctx, fresh_view=True)
        return
    elif route == "cabinet":
        from creator.handlers.cabinet import cabinet_view
        await show(cb, *cabinet_view(ctx, cb.from_user.id))
    elif route == "partners":
        from creator.handlers.cabinet import partner_view
        await show(cb, *partner_view(ctx, cb.from_user.id))
    elif route == "market":
        from creator.handlers.resale import resale_cb
        await resale_cb(cb, ctx)
        return
    elif route == "info":
        from creator.handlers.info import info_back
        await info_back(cb, ctx)
        return
    else:
        await cb.answer("Кнопка устарела. Откройте главную заново.", show_alert=True)
        return
    await cb.answer()
