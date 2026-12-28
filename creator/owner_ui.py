"""Creator workspace for owners. All targets are handled by the original authorized handlers."""

import re
from collections import OrderedDict
from time import monotonic

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from creator.bot_setup import bot_url
from creator.handlers.access import own_private_chat
from creator.handlers.bot_list import open_card, open_list
from creator.keyboards import btn, ikb, miniapp_btn
from creator.miniapp import launch_url
from creator.owner_catalog import INDEX, action, change, favorites, matches
from creator.ui import show

ACTIVE = "Завершите ввод или нажмите /cancel."
HOME = btn("🏠 Главная", "home:main")
MORE = btn("← Ещё", "hub:more")
SIZE = 6


class Lookup(StatesGroup):
    text = State()


def pages(count, page, prefix):
    row = []
    if page:
        row.append(btn("← Ранее", f"{prefix}:{page - 1}"))
    if (page + 1) * SIZE < count:
        row.append(btn("Далее →", f"{prefix}:{page + 1}"))
    return row


def more(ctx):
    rows = [
        [btn("🔎 Найти функцию", "hub:search"), btn("⭐ Избранное", "hub:favs")],
        [action("market"), action("ref")],
        [action("ads"), action("contest")],
        [btn("📰 Информация", "home:info"), btn("❓ Помощь", "info:help")],
    ]
    url = launch_url(ctx.cfg, ctx.miniapp_ready)
    if url:
        rows.append([miniapp_btn(url)])
    return ikb(*rows, [HOME])


def picker(db, uid, item, key, page):
    clause = "owner_id=? AND deleted=0"
    if item.templates:
        clause += " AND template IN (" + ",".join("?" for _ in item.templates) + ")"
    args = (uid, *item.templates)
    total = db.one("SELECT count(*) AS n FROM bots WHERE " + clause, *args)["n"]
    page = min(page, max(0, (total - 1) // SIZE))
    bots = db.all(
        "SELECT id,username,template FROM bots WHERE " + clause + " ORDER BY id LIMIT ? OFFSET ?", *args, SIZE, page * SIZE
    )
    text = f"<b>{item.title}</b> · выберите бота"
    rows = []
    for bot in bots:
        label = "@" + bot["username"] if bot_url(bot) else f"Бот №{bot['id']}"
        destination = item.route.format(id=bot["id"], template=bot["template"])
        rows.append([btn(label, destination)])
    if not bots:
        text = f"<b>{item.title}</b>\nНет подходящих ботов."
        if key == "auto":
            text += " Автовыплаты доступны для RefStars."
        rows.append([action("create")])
    return text, ikb(*rows, pages(total, page, "hub:pick:" + key), [btn("⭐ Избранное", "hub:favs"), HOME])


def build(ctx):
    r = Router(name="owner_workspace")
    results = OrderedDict()

    async def found(target, page=0, query=None):
        uid = target.from_user.id
        if query is not None:
            results[uid] = (monotonic(), matches(query))
            results.move_to_end(uid)
            if len(results) > 512:
                results.popitem(last=False)
        stamp, keys = results.get(uid, (0, ()))
        if monotonic() - stamp > 900:
            keys = tuple(INDEX)
        page = min(page, max(0, (len(keys) - 1) // SIZE))
        fav = favorites(ctx.db, uid)
        rows = []
        for key in keys[page * SIZE : (page + 1) * SIZE]:
            sign, verb = ("★", "del") if key in fav else ("☆", "add")
            rows.append([action(key), btn(sign, f"hub:{verb}:{key}:{page}")])
        text = (
            f"🔎 <b>Функции · {len(keys)}</b>\nНажмите ☆, чтобы добавить на главную. Выбрано {len(fav)} из 4."
            if keys
            else "Ничего не найдено. Попробуйте «хостинг», «вывод» или «оформление»."
        )
        await show(
            target,
            text,
            ikb(
                *rows,
                pages(len(keys), page, "hub:found"),
                [btn("🔎 Новый поиск", "hub:search"), btn("⭐ Избранное", "hub:favs")],
                [MORE, HOME],
            ),
        )

    async def prompt(target, state):
        await state.set_state(Lookup.text)
        await show(
            target,
            "🔎 <b>Найти функцию</b>\nНапишите, что хотите сделать. Например, «продлить хостинг» или «подарки».",
            ikb([btn("Все функции", "hub:all")], [btn("❌ Отмена", "hub:cancel")]),
        )

    @r.message(Command("bots", "search"))
    async def command(m: Message, command: CommandObject, state: FSMContext):
        if not own_private_chat(m):
            return
        if await state.get_state():
            return await m.answer(ACTIVE)
        if command.command == "bots":
            return await open_list(m, state, ctx, True)
        if command.args:
            return await found(m, query=command.args)
        await prompt(m, state)

    @r.message(Lookup.text, F.text, ~F.text.startswith("/"))
    async def search(m: Message, state: FSMContext):
        if own_private_chat(m):
            await state.clear()
            await found(m, query=m.text)

    @r.callback_query(F.data.startswith("hub:"))
    async def route(cb: CallbackQuery, state: FSMContext):
        if not own_private_chat(cb):
            return await cb.answer("Откройте личный чат.", show_alert=True)
        uid = cb.from_user.id
        active = await state.get_state()
        raw = cb.data[4:]
        if active:
            if active != Lookup.text.state or raw not in ("all", "cancel", "search"):
                return await cb.answer(ACTIVE, show_alert=True)
            await state.clear()
        if raw in ("more", "cancel"):
            await show(cb, "<b>Ещё</b>\nВ разделе «Информация» вы найдёте документы, новости и контакты.", more(ctx))
        elif raw == "search":
            await prompt(cb, state)
        elif raw == "all":
            await found(cb, query="")
        elif m := re.fullmatch(r"found:([0-9]{1,3})", raw):
            await found(cb, int(m[1]))
        elif m := re.fullmatch(r"(add|del):([a-z]+):([0-9]{1,3})", raw):
            if not change(ctx.db, uid, "fav", m[2], m[1] == "add"):
                return await cb.answer("Можно выбрать до четырёх функций. Снимите одну звезду.", show_alert=True)
            await found(cb, int(m[3]))
        elif raw == "favs" or re.fullmatch("drop:[a-z]+", raw):
            if raw != "favs":
                change(ctx.db, uid, "fav", raw[5:], False)
            rows = [[action(k), btn("Убрать", "hub:drop:" + k)] for k in favorites(ctx.db, uid)]
            await show(
                cb,
                "⭐ <b>Избранное</b>\nДо четырёх быстрых действий на главной.",
                ikb(*rows, [btn("＋ Выбрать функции", "hub:all"), btn("🔎 Поиск", "hub:search")], [MORE, HOME]),
            )
        elif (m := re.fullmatch(r"pick:([a-z]+):([0-9]{1,8})", raw)) and m[1] in INDEX and "{id}" in INDEX[m[1]].route:
            await show(cb, *picker(ctx.db, uid, INDEX[m[1]], m[1], int(m[2])))
        elif (m := re.fullmatch(r"(rights|pin|unpin):([1-9][0-9]{0,18})", raw)) and int(m[2]) < 2**63:
            bid = int(m[2])
            row = ctx.db.bot(bid)
            if not row or row["owner_id"] != uid:
                return await cb.answer("Бот не найден", show_alert=True)
            if m[1] != "rights":
                if not change(ctx.db, uid, "pin", bid, m[1] == "pin"):
                    return await cb.answer("Можно закрепить до 10 ботов.", show_alert=True)
                return await open_card(cb.model_copy(update={"data": f"b:{bid}:open"}), state, ctx)
            await show(
                cb,
                f"<b>Права и продажа · бот №{bid}</b>\nПеред передачей или удалением проверьте номер бота.",
                ikb(
                    [
                        btn("Снять с продажи", f"b:{bid}:unsell")
                        if row["sale_price"] is not None
                        else btn("Продать", f"b:{bid}:sell")
                    ],
                    [btn("🔁 Передать", f"b:{bid}:transfer"), btn("🗑 Удалить", f"b:{bid}:del", style="danger")],
                    [btn("← Управление", f"b:{bid}:g:manage"), HOME],
                ),
            )
        else:
            return await cb.answer("Кнопка устарела. Откройте /menu.", show_alert=True)
        await cb.answer()

    return r
