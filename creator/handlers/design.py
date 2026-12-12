"""Private menu studio. Drafts are temporary; only explicit publication writes files."""
from __future__ import annotations

import asyncio
import html
import secrets
import time
from weakref import WeakValueDictionary

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from child import design, templates
from child.workspace import valid_username
from creator import design as store
from creator.handlers.access import own_private_chat
from creator.keyboards import btn, ikb
from creator.states import DesignInput
from creator.ui import NO_PREVIEW

router = Router(name="design")
TTL = 30 * 60
PAGE_SIZE = 6
_locks = WeakValueDictionary()


def user_lock(ctx, uid):
    key = (id(ctx), uid)
    lock = _locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _locks[key] = lock
    return lock


def rows_for(template):
    return templates.load(template).menu_rows(None)


def load(ctx, uid, bid):
    row = ctx.db.bot(bid)
    if not row or row["owner_id"] != uid or row["template"] not in templates.TEMPLATE_MODULES:
        raise design.DesignError("Бот недоступен. Проверьте владение ботом.")
    rows = rows_for(row["template"])
    template, binding, doc = store.document(ctx, uid, bid, rows)
    return rows, template, binding, doc


def new_draft(bid, binding, doc):
    return {"bid": bid, "binding": binding, "base": doc["revision"], "draft": doc["current"],
            "nonce": secrets.token_hex(6), "expires": int(time.time()) + TTL, "screen": "home", "slot": None}


def valid_session(data, bid, nonce=None):
    return (data.get("bid") == bid and type(data.get("expires")) is int and data["expires"] >= int(time.time())
            and (nonce is None or data.get("nonce") == nonce))


def fresh(data, binding, doc):
    if data["binding"] != binding or data["base"] != doc["revision"]:
        raise design.DesignError("Действующее оформление изменилось. Выйдите и откройте свежий черновик.")


def callback(data, action):
    value = f"dsg:{data['bid']}:{data['nonce']}:{action}"
    if len(value.encode()) > 64:
        raise design.DesignError("Кнопка устарела. Откройте конструктор заново.")
    return value


def layout_preview(rows, value):
    return "\n".join(" | ".join(html.escape(label) for label in row) for row in design.menu_rows(rows, value))


def render(ctx, uid, data, rows, template, doc, *, arg=None):
    value, section = data["draft"], data["screen"]

    def b(text, action, style=None):
        return btn(text, callback(data, action), style)

    back = [b("⬅️ Конструктор", "home")]
    if section == "home":
        status = "Есть неопубликованные изменения" if value != doc["current"] else "Совпадает с опубликованным"
        text = (f"🧩 <b>Конструктор меню · 5A</b>\nБот ID {data['bid']}\n{status}.\n\n"
                "Меняйте порядок и компоновку штатных кнопок, добавляйте информационные страницы. "
                "Изменения вступят в силу только после публикации.\n\n"
                "Черновик хранится до выхода или 30 минут. Не вводите секреты: тексты публичны.")
        kb = ikb([b("🎛 Меню", "layout", ButtonStyle.PRIMARY), b("📚 Разделы", "pages", ButtonStyle.PRIMARY)],
                 [b("👁 Предпросмотр", "preview"), b("📜 История", "history")],
                 [b("📋 Копировать из бота", "copy:0")],
                 [b("✅ Проверить и опубликовать", "confirm", ButtonStyle.SUCCESS)],
                 [b("⬅️ Выйти без сохранения", "exit")])
    elif section == "layout":
        text = ("🎛 <b>Компоновка меню</b>\nВыберите стиль. Порядок меняется в отдельном экране.\n\n"
                + layout_preview(rows, value) + "\n\nПрофиль, вывод, доступные спонсоры и главная остаются ниже.")
        kb = ikb(*[[b(("✓ " if value["mode"] == key else "") + label, f"mode:{key}")]
                   for key, label in design.MODES.items()], [b("↕️ Порядок кнопок", "order")], back)
    elif section == "order":
        text = ("↕️ <b>Порядок кнопок</b>\nНажмите кнопку, чтобы перенести её на первое место. "
                "Повторяйте для нужного порядка (с последней желаемой к первой).")
        kb = ikb(*[[b(f"{i + 1}. {label}", f"first:{i}")] for i, label in enumerate(value["order"])],
                 [b("Сбросить порядок", "reset_order"), b("⬅️ Меню", "layout")])
    elif section == "pages":
        text = ("📚 <b>Информационные разделы</b>\nДо трёх страниц с текстом. "
                "Кнопка «📚 Разделы» появится в меню после включения и публикации.\n\n"
                f"Модуль: {'включён' if value['enabled'] else 'выключен'}")
        kb = ikb(*[[b(f"{i + 1}. " + (page["title"] if page else "Добавить страницу"), f"page:{i}")]
                   for i, page in enumerate(value["pages"])],
                 [b("Выключить модуль" if value["enabled"] else "Включить модуль", "toggle")], back)
    elif section == "page":
        index = arg
        page = value["pages"][index]
        text = f"📄 <b>Страница {index + 1}</b>\n\n" + (design.page_text(page) if page else "Страница ещё не создана.")
        items = [[b("✏️ Редактировать текст", f"input:{index}")]]
        if page:
            items.append([b("Убрать из черновика", f"remove:{index}")])
        kb = ikb(*items, [b("⬅️ Разделы", "pages")])
    elif section == "input":
        text = ("✏️ <b>Текст страницы</b>\nОдним сообщением: первая строка — название до 48 символов, "
                "со второй — текст до 1000 символов. HTML отображается буквально. "
                "Не публикуйте секреты или персональные данные.\n\n/cancel — выйти из редактора.")
        kb = ikb([b("⬅️ Не менять", "pages")])
    elif section in {"preview", "confirm"}:
        text = ("👁 <b>Предпросмотр черновика</b>\n\n" + layout_preview(rows, value)
                + "\n👤 Профиль | 💸 Вывод\n🏠 Главная\n<i>Спонсоры и админка отображаются по действующим условиям.</i>")
        if value["enabled"]:
            text += "\n\nРазделы: " + ", ".join(html.escape(p["title"]) for p in value["pages"] if p)
        text += "\n\nЭто предпросмотр, не отправка участникам."
        if section == "confirm":
            text += ("\nПубликация заменит только меню и информационные страницы. "
                     "Тарифы, награды и данные пользователей не меняются.")
            kb = ikb([b("✅ Опубликовать", "apply", ButtonStyle.SUCCESS)], back)
        else:
            kb = ikb([b("📚 Просмотреть страницы", "pages"), b("✅ К публикации", "confirm")], back)
    elif section == "history":
        text = ("📜 <b>История публикаций</b>\nПоследние восемь предыдущих версий текущего владельца. "
                "Восстановление заменит только черновик, не рабочее меню.")
        items = [[b(f"Версия {entry['revision'][:8]} · " + (time.strftime("%d.%m %H:%M UTC", time.gmtime(entry["at"]))
                   if entry["at"] else "Стандарт"), f"restore:{entry['revision']}")] for entry in doc["history"]]
        if not items:
            text += "\n\nИстория пока пуста."
        kb = ikb(*items, back)
    elif section == "copy":
        clause = "FROM bots WHERE owner_id=? AND template=? AND deleted=0 AND id<>?"
        args = (uid, template, data["bid"])
        total = ctx.db.scalar("SELECT COUNT(*) " + clause, *args)
        page = min(arg, max(0, (total - 1) // PAGE_SIZE))
        candidates = ctx.db.all("SELECT id,username " + clause + " ORDER BY id LIMIT ? OFFSET ?",
                                *args, PAGE_SIZE, page * PAGE_SIZE)
        text = ("📋 <b>Копирование оформления</b>\nТолько опубликованное меню и информационные страницы ваших ботов "
                "с тем же шаблоном. Прежний черновик будет заменён. Токены, настройки, деньги и история не копируются.")
        items = [[b(f"Бот #{r['id']}" + (f" · @{r['username']}" if valid_username(r["username"]) else ""),
                    f"take:{r['id']}")] for r in candidates]
        if not items:
            text += "\n\nДругих ботов этого шаблона нет."
        nav = []
        if page:
            nav.append(b("◀️", f"copy:{page - 1}"))
        if (page + 1) * PAGE_SIZE < total:
            nav.append(b("▶️", f"copy:{page + 1}"))
        kb = ikb(*items, nav, back)
    else:
        raise design.DesignError("Откройте конструктор заново.")
    return text, kb


def numeric(value, limit):
    if not value.isascii() or not value.isdigit() or len(value) > 19 or not 0 <= int(value) <= limit:
        raise design.DesignError("Кнопка устарела.")
    return int(value)


async def save_and_show(target, state, ctx, uid, data, rows, template, doc, *, arg=None):
    data = {**data, "nonce": secrets.token_hex(6)}
    text, kb = render(ctx, uid, data, rows, template, doc, arg=arg)
    await state.set_state(DesignInput.active)
    await state.set_data(data)
    if isinstance(target, CallbackQuery):
        await deliver(target, text, kb)
    else:
        await target.answer(text, reply_markup=kb, link_preview_options=NO_PREVIEW)


async def deliver(cb, text, kb):
    try:
        await cb.message.edit_text(text, reply_markup=kb, link_preview_options=NO_PREVIEW)
    except TelegramAPIError:
        await cb.answer("Экран не отправлен. Откройте конструктор заново через карточку бота.", show_alert=True)
        return
    await cb.answer()


@router.callback_query(F.data.startswith("dsg:"))
async def route(cb: CallbackQuery, state: FSMContext, ctx):
    if not own_private_chat(cb):
        await cb.answer("Откройте конструктор в личном чате.", show_alert=True)
        return
    uid = cb.from_user.id
    async with user_lock(ctx, uid):
        try:
            parts = cb.data.split(":")
            if len(parts) < 3:
                raise design.DesignError("Кнопка устарела.")
            bid = numeric(parts[1], 2**63 - 1)
            active = await state.get_state()
            data = await state.get_data()
            if parts[2:] == ["open"]:
                if active not in {None, DesignInput.active.state} or (active and data.get("bid") != bid):
                    raise design.DesignError("Завершите текущую форму или нажмите /cancel.")
                rows, template, binding, doc = load(ctx, uid, bid)
                if active and valid_session(data, bid):
                    fresh(data, binding, doc)
                    data = {**data, "screen": "home", "slot": None}
                else:
                    data = new_draft(bid, binding, doc)
                await save_and_show(cb, state, ctx, uid, data, rows, template, doc)
                return
            if len(parts) < 4 or active != DesignInput.active.state or not valid_session(data, bid, parts[2]):
                raise design.DesignError("Черновик устарел. Откройте конструктор заново или нажмите /cancel.")
            action, args = parts[3], parts[4:]
            if action == "exit" and not args:
                await state.clear()
                await deliver(cb, "Конструктор закрыт. Неопубликованный черновик не сохранён.",
                              ikb([btn("🎨 Оформление и контент", f"b:{bid}:g:content")]))
                return
            rows, template, binding, doc = load(ctx, uid, bid)
            fresh(data, binding, doc)
            data = {**data, "draft": design.validate_design(data["draft"], rows), "slot": None}
            arg = None
            if action in {"home", "layout", "order", "pages", "history", "preview", "confirm"} and not args:
                data["screen"] = action
            elif action == "mode" and len(args) == 1:
                data["draft"] = design.change_design(data["draft"], rows, "mode", args[0])
                data["screen"] = "layout"
            elif action in {"first", "reset_order"} and len(args) == int(action == "first"):
                idx = numeric(args[0], len(data["draft"]["order"]) - 1) if args else None
                data["draft"] = design.change_design(data["draft"], rows, action, idx)
                data["screen"] = "order"
            elif action == "toggle" and not args:
                data["draft"] = design.change_design(data["draft"], rows, "enabled")
                data["screen"] = "pages"
            elif action in {"page", "input", "remove"} and len(args) == 1:
                arg = numeric(args[0], design.PAGE_COUNT - 1)
                if action == "remove":
                    data["draft"] = design.change_design(data["draft"], rows, "remove", arg)
                    data["screen"] = "pages"
                else:
                    data["screen"] = action
                    if action == "input":
                        data["slot"] = arg
            elif action == "copy" and len(args) == 1:
                data["screen"], arg = "copy", numeric(args[0], 10**9)
            elif action == "take" and len(args) == 1:
                data["draft"] = store.copy_design(ctx, uid, bid, numeric(args[0], 2**63 - 1), rows, binding=binding)
                data["screen"] = "preview"
            elif action == "restore" and len(args) == 1:
                old = next((h for h in doc["history"] if h["revision"] == args[0]), None)
                if old is None:
                    raise design.DesignError("Версия недоступна.")
                data["draft"], data["screen"] = old["design"], "preview"
            elif action == "apply" and not args and data["screen"] == "confirm":
                store.publish(ctx, uid, bid, rows, expected=data["base"], binding=binding, value=data["draft"])
                await state.clear()
                await deliver(cb, "✅ <b>Оформление опубликовано.</b>\nВ дочернем боте отправьте /menu. "
                              "Старые сообщения и клавиатуры не обновляются автоматически.",
                              ikb([btn("🧩 Конструктор", f"dsg:{bid}:open")],
                                  [btn("⬅️ Оформление", f"b:{bid}:g:content")]))
                return
            else:
                raise design.DesignError("Кнопка устарела.")
            await save_and_show(cb, state, ctx, uid, data, rows, template, doc, arg=arg)
        except design.DesignError as exc:
            await cb.answer(str(exc), show_alert=True)


@router.message(DesignInput.active, F.text)
async def text_input(message: Message, state: FSMContext, ctx):
    if not own_private_chat(message):
        return
    uid = message.from_user.id
    async with user_lock(ctx, uid):
        try:
            data = await state.get_data()
            if (await state.get_state() != DesignInput.active.state or not valid_session(data, data.get("bid"))
                    or type(data.get("slot")) is not int):
                raise design.DesignError("Откройте редактирование страницы или нажмите /cancel.")
            rows, template, binding, doc = load(ctx, uid, data["bid"])
            fresh(data, binding, doc)
            index = data["slot"]
            page = design.parse_page(message.text)
            data = {**data, "draft": design.change_design(data["draft"], rows, "page", (index, page)),
                    "screen": "page", "slot": None}
            await save_and_show(message, state, ctx, uid, data, rows, template, doc, arg=index)
        except design.DesignError as exc:
            await message.answer(str(exc))
