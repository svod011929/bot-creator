"""Read-only owner list/search/card navigation. Mutating card actions remain in mybots."""
from __future__ import annotations

import html
import re
from dataclasses import replace

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from creator.bot_list import STATUSES, cached, data, fresh, normalize_query, picker, remember, render, template_label
from creator.bot_setup import TOKEN_LIKE, bot_url
from creator.keyboards import bot_card_kb, btn, ikb
from creator.owner_catalog import pins
from creator.services import Ctx
from creator.states import BotList

router = Router(name="bot_list")
EXPORT_CHUNK = 3500  # символов текста в одном сообщении экспорта (без учёта <pre>)
EXPORT_MAX_PAGES = 100  # страницы 0..100, т.е. до 101 страницы за один экспорт
REQUEST = re.compile(
    r"bl:([0-9a-f]{8}):(search|back|reset|export|tpl|filter|p:-?[0-9]{1,19}|"
    r"f:(?:all|running|stopped|restarting|error)|"
    r"t:(?:all|clicker|refbot|starbot|microtasks|digishop|gram))"
)
OPEN = re.compile(r"b:([1-9][0-9]{0,18}):open")
STALE = "Список или действие устарели. Откройте «Мои боты» заново."
ACTIVE = "Завершите текущую настройку или нажмите /cancel."
PROMPT = ("Пришлите ID бота, часть username или название (можно с @). Число — точный ID. "
          "Токен не нужен. До 32 символов.")


def private(target) -> bool:
    message = target.message if isinstance(target, CallbackQuery) else target
    return (isinstance(message, Message) and message.chat.type == "private"
            and message.chat.id == target.from_user.id)


async def alert(target, text: str) -> None:
    if isinstance(target, CallbackQuery):
        await target.answer(text, show_alert=True)


async def send(target, text, markup) -> bool:
    try:
        if isinstance(target, CallbackQuery):
            await target.message.edit_text(text, reply_markup=markup, disable_web_page_preview=True)
        else:
            await target.answer(text, reply_markup=markup, disable_web_page_preview=True)
        return True
    except TelegramBadRequest as exc:
        if isinstance(target, CallbackQuery) and "message is not modified" in exc.message.lower():
            return True
    except TelegramAPIError:
        pass
    await alert(target, "Не удалось открыть экран. Откройте «Мои боты» заново.")
    return False


async def snapshot(state):
    return await state.get_state(), await state.get_data()


def own_search(before, view) -> bool:
    return before[0] == BotList.search.state and before[1].get("list_nonce") == view.nonce


async def display(target, state, ctx, view, before, notice="") -> bool:
    text, markup, view = render(ctx, target.from_user.id, view)
    if not await send(target, notice + text, markup):
        return False
    if await snapshot(state) != before:
        return False
    # A concurrent reset/search must not overwrite the newly selected context.
    current = cached(ctx, target.from_user.id)
    if current is not None and current.nonce != view.nonce:
        return False
    remember(ctx, target.from_user.id, view)
    if before[0] == BotList.search.state:
        await state.clear()
    return True


async def open_list(target, state: FSMContext, ctx: Ctx, fresh_view: bool = False):
    if not private(target):
        await alert(target, STALE)
        return
    before = await snapshot(state)
    view = cached(ctx, target.from_user.id)
    if before[0] is not None and (view is None or not own_search(before, view)):
        await alert(target, ACTIVE)
        return
    notice = ""
    if fresh_view or view is None:
        notice = "" if fresh_view else "Прежний список недоступен; открыт новый.\n"
        view = fresh()
        # Reserve the new nonce before network I/O: an in-flight old page must
        # not restore its context while this explicit fresh menu is being sent.
        remember(ctx, target.from_user.id, view)
    await display(target, state, ctx, view, before, notice)
    if isinstance(target, CallbackQuery):
        await target.answer()


@router.callback_query(F.data.startswith("bl:"))
async def callbacks(cb: CallbackQuery, state: FSMContext, ctx: Ctx):
    match = REQUEST.fullmatch(cb.data or "")
    view = cached(ctx, cb.from_user.id)
    if not private(cb) or not match or view is None or view.nonce != match[1]:
        await alert(cb, STALE)
        return
    action = match[2]
    before = await snapshot(state)
    if before[0] is not None and not (action in {"back", "reset"} and own_search(before, view)):
        await alert(cb, ACTIVE)
        return
    if action == "search":
        markup = ikb([btn("Назад к списку", data(view, "back"))],
                     [btn("Сбросить поиск и фильтр", data(view, "reset"))])
        if await send(cb, PROMPT, markup) and await snapshot(state) == before:
            current = cached(ctx, cb.from_user.id)
            if current is not None and current.nonce == view.nonce:
                await state.set_state(BotList.search)
                await state.set_data({"list_nonce": view.nonce})
    elif action == "filter":
        filters = [btn(("✅ " if key == view.status else "") + label, data(view, "f:" + key))
                   for key, label in STATUSES.items()]
        markup = ikb(*[filters[i:i + 2] for i in range(0, len(filters), 2)],
                     [btn(template_label(view), data(view, "tpl")), btn("Сбросить всё", data(view, "reset"))],
                     [btn("← К списку", data(view, "back")), btn("🏠 Главная", "home:main")])
        await send(cb, "Выберите статус или шаблон. Фильтры действуют и при экспорте.", markup)
    elif action == "tpl":
        text, markup = picker(view)
        await send(cb, text, markup)
    elif action == "export":
        # Экспорт с учётом текущего поиска и фильтра
        from creator.bot_list import page as list_page
        from creator.tgrass import child_users_for_card
        # Собираем все подходящие боты (без пагинации)
        all_rows = []
        page_num = 0
        truncated = False
        while True:
            tmp_view = replace(view, page=page_num)
            rows, total, _ = list_page(ctx.db, cb.from_user.id, tmp_view)
            if not rows:
                break
            all_rows.extend(rows)
            if len(all_rows) >= total:
                break
            page_num += 1
            if page_num > EXPORT_MAX_PAGES:  # защита
                truncated = True
                break
        export_lines = ["ID;username;template;status;users"]
        for row in all_rows:
            n = child_users_for_card(ctx.cfg.bots_dir / str(row["id"]))
            users_s = "н/д" if n is None else str(n)
            export_lines.append(
                f"{row['id']};{row['username'] or ''};{row['template']};{row['status']};{users_s}"
            )
        # Делим на сообщения по ~3500 символов, не рвём строки
        chunk_size = EXPORT_CHUNK
        chunks = []
        current = []
        current_len = 0
        for line in export_lines:
            line_len = len(line) + 1
            if current_len + line_len > chunk_size and current:
                chunks.append("\n".join(current))
                current = [line]
                current_len = line_len
            else:
                current.append(line)
                current_len += line_len
        if current:
            chunks.append("\n".join(current))
        if truncated:
            chunks[-1] += f"\n… Список обрезан: показано {len(all_rows)} из {total} ботов."
        for i, chunk in enumerate(chunks):
            prefix = f"📤 Экспорт ({i + 1}/{len(chunks)})\n" if len(chunks) > 1 else "📤 Экспорт\n"
            await cb.message.answer(f"<pre>{html.escape(prefix + chunk)}</pre>", parse_mode="HTML")
        await cb.answer("Экспорт отправлен")
        return
    else:
        if action == "reset":
            view = replace(view, query="", status="all", template="all", page=0)
        elif action.startswith("p:"):
            view = replace(view, page=int(action[2:]))
        elif action.startswith("f:"):
            view = replace(view, status=action[2:], page=0)
        elif action.startswith("t:"):
            view = replace(view, template=action[2:], page=0)
        await display(cb, state, ctx, view, before)
    await cb.answer()


@router.message(BotList.search, F.text)
async def search_value(message: Message, state: FSMContext, ctx: Ctx):
    if not private(message):
        return
    before = await snapshot(state)
    view = cached(ctx, message.from_user.id)
    if view is None or not own_search(before, view):
        if await send(message, STALE, None) and await snapshot(state) == before:
            await state.clear()
        return
    try:
        query = normalize_query(message.text)
    except ValueError:
        await send(message, "Введите корректный ID, часть username или название. Токен не нужен.",
                   ikb([btn("Назад к списку", data(view, "back"))]))
        return
    await display(message, state, ctx, replace(view, query=query, page=0), before)


async def open_card(cb: CallbackQuery, state: FSMContext, ctx: Ctx):
    match = OPEN.fullmatch(cb.data or "")
    if not private(cb) or not match or int(match[1]) > 2 ** 63 - 1:
        await alert(cb, STALE)
        return
    row = ctx.db.bot(int(match[1]))
    if row is None or row["owner_id"] != cb.from_user.id:
        await alert(cb, "Бот не найден")
        return
    before = await snapshot(state)
    allowed = {"BotEdit:setting", "BotEdit:transfer", "BotEdit:sell_price"}
    if before[0] is not None and not (before[0] in allowed and before[1].get("bot_id") == row["id"]
                                    and before[1].get("template", row["template"]) == row["template"]):
        await alert(cb, ACTIVE)
        return
    from creator.handlers.mybots import card_text
    safe = dict(row)
    if not bot_url(row):
        safe["username"] = None
    if row["status"] not in STATUSES or row["status"] == "all":
        safe["status"] = "неизвестно"
    error = str(row["last_error"] or "")
    if row["token"]:
        error = error.replace(row["token"], "[скрыто]")
    safe["last_error"] = TOKEN_LIKE.sub("[скрыто]", error)
    try:
        text = card_text(ctx, safe)
        if row["token"]:
            text = text.replace(row["token"], "[скрыто]")
        text = TOKEN_LIKE.sub("[скрыто]", text)
    except (KeyError, ValueError, OSError):
        await alert(cb, "Сведения временно недоступны.")
        return
    identity = tuple(row[key] for key in ("owner_id", "template", "token"))

    def unchanged():
        current = ctx.db.bot(row["id"])
        return current is not None and tuple(current[key] for key in ("owner_id", "template", "token")) == identity

    if not unchanged():
        await alert(cb, "Бот не найден")
        return
    has_wh = bool(getattr(ctx, "unsub", None) and (ctx.db.tgrass(row["id"]) or ctx.db.pf(row["id"])))
    if await send(cb, text, bot_card_kb(row, row["sale_price"] is not None, ctx.extra_earn, webhooks=has_wh,
                                pinned=row["id"] in pins(ctx.db, cb.from_user.id))):
        if unchanged() and await snapshot(state) == before and before[0] is not None:
            await state.clear()
    await cb.answer()
