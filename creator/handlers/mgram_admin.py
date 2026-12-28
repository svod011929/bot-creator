"""Админка: ручная регистрация ботов в MGRAM без заявки владельца (только полный админ).

Список подходящих ботов (от `minimum(ctx)` пользователей), карточка бота с выбором, чьему аккаунту идёт доход,
и пакетное подключение с подтверждением, привязанным к составу списка. Тексты для владельцев ботов
по-прежнему не называют провайдера; здесь экраны админские и MGRAM называется прямо.
"""
from __future__ import annotations

import asyncio
import html
import re

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.filters import Filter, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from creator import mgram_admin as core
from creator.handlers.access import private_admin
from creator.handlers.mgram import _factory, minimum
from creator.keyboards import btn, ikb, pager
from creator.services import Ctx
from creator.tgrass import child_users_for_card
from creator.ui import screen, show

PAGE = 8
MODE_CODE = {"p": core.PLATFORM, "o": core.OWNER}
BACK = "a:g:providers"

router = Router(name="mgram_admin")
_bulk_running = False


class _FullAdmin(Filter):
    """Деньги и чужие аудитории: только полный админ, делегированные права не подходят."""
    async def __call__(self, event, ctx: Ctx) -> bool:
        return private_admin(event, ctx)


router.callback_query.filter(_FullAdmin())
router.message.filter(_FullAdmin())


@router.callback_query(F.data == "a:mg:min")
async def edit_minimum(cb: CallbackQuery, state: FSMContext, ctx: Ctx):
    ctx.discard_pending_secrets(cb.from_user.id)
    await state.clear()
    await state.set_state("mg_threshold")
    await show(cb, screen("📢 MGRAM · минимальная аудитория",
                          f"Сейчас: <b>{minimum(ctx)}</b>. Введите целое число от 0 до 999999999.",
                          "0 отключает локальный порог. Правила самой сети сохраняются.",
                          "Для новых подключений владельцем и администратором, включая массовые."),
               ikb([btn("Отмена", "a:g:providers")]))
    await cb.answer()


@router.message(StateFilter("mg_threshold"), F.text, ~F.text.startswith("/"))
async def save_minimum(message: Message, state: FSMContext, ctx: Ctx):
    if _bulk_running:
        await message.answer("Дождитесь окончания пакетной регистрации и повторите ввод.")
        return
    raw = message.text.strip()
    if not re.fullmatch(r"[0-9]{1,9}", raw):
        await message.answer("Введите целое число от 0 до 999999999 или /cancel.")
        return
    old = minimum(ctx)
    ctx.db.kv_set("mgram_min_users", str(int(raw)))
    ctx.db.log_admin(message.from_user.id, "mgram_threshold", detail=f"{old} -> {int(raw)}")
    await state.clear()
    await message.answer(f"✅ MGRAM · минимум пользователей: {int(raw)}",
                         reply_markup=ikb([btn("📢 Регистрация", "a:mg"), btn("← Сети", BACK)]))


def _users_of(ctx: Ctx):
    return lambda bot_id: child_users_for_card(ctx.sup.bot_dir(bot_id))


def _not_configured():
    text = screen("📢 MGRAM · ручная регистрация",
                  "Ключ MGRAM Partner API не настроен. Добавьте его в «🔑 Ключи интеграций».")
    return text, ikb([btn("🔑 Ключи интеграций", "ik:home")], [btn("⬅️ Подключения сетей", BACK)])


def _mode_help() -> list[str]:
    return [
        "🏦 <b>Платформе</b>: владельцем бота в MGRAM становится аккаунт конструктора (партнёр), "
        "доля владельца от размещений идёт вам.",
        "👤 <b>Владельцу бота</b>: в MGRAM передаётся Telegram ID владельца, "
        "долю от размещений получает он.",
    ]


def _label(c: core.Candidate) -> str:
    name = f"@{c.username}" if c.username else "без username"
    return f"ID {c.bot_id} {name} · {c.users} 👤"


async def _home_view(ctx: Ctx, page: int):
    data = await core.scan(ctx.db, ctx.sup.bot_dir, minimum(ctx))
    pages = max(1, -(-len(data.eligible) // PAGE))
    page = min(max(page, 0), pages - 1)
    chunk = data.eligible[page * PAGE:(page + 1) * PAGE]
    lines = [f"Работающих ботов: {data.running} · уже подключено: {data.connected}",
             f"Подходят (от {minimum(ctx)} 👤): {len(data.eligible)} · мало пользователей: {data.small}"]
    if data.unreadable:
        lines.append(f"Не удалось прочитать базу: {data.unreadable}")
    lines.append("Учитываются только работающие боты, которых ещё нет в MGRAM.")
    if data.eligible:
        lines.append(f"Страница {page + 1}/{pages}")
    keyboard = [[btn(_label(c), f"a:mg:b:{c.bot_id}")] for c in chunk]
    nav = pager(page, pages, lambda n: f"a:mg:p:{n}")
    if nav:
        keyboard.append(nav)
    if data.eligible:
        batch = min(len(data.eligible), core.MAX_BATCH)
        keyboard.append([btn(f"✅ Подключить всех подходящих ({batch})", "a:mg:all", ButtonStyle.PRIMARY)])
    keyboard.append([btn(f"⚙️ Минимум: {minimum(ctx)} чел.", "a:mg:min")])
    keyboard.append([btn("🔄 Обновить", f"a:mg:p:{page}"), btn("⬅️ Подключения сетей", BACK)])
    text = screen("📢 MGRAM · ручная регистрация",
                  "Подключение ботов к рассылкам без заявки владельца.",
                  details_lines=lines, expandable=False)
    return text, ikb(*keyboard)


@router.callback_query(F.data == "a:mg")
@router.callback_query(F.data.regexp(r"^a:mg:p:\d+$"))
async def home(cb: CallbackQuery, ctx: Ctx, state: FSMContext) -> None:
    if await state.get_state() == "mg_threshold":
        await state.clear()
    if _factory(ctx) is None:
        await show(cb, *_not_configured())
        await cb.answer()
        return
    page = int(cb.data.rsplit(":", 1)[1]) if cb.data.startswith("a:mg:p:") else 0
    await show(cb, *await _home_view(ctx, page))
    await cb.answer()


@router.callback_query(F.data.regexp(r"^a:mg:b:\d+$"))
async def card(cb: CallbackQuery, ctx: Ctx) -> None:
    if _factory(ctx) is None:
        await show(cb, *_not_configured())
        await cb.answer()
        return
    bot_id = int(cb.data.rsplit(":", 1)[1])
    bot = ctx.db.bot(bot_id)
    if bot is None:
        await cb.answer("Бот не найден", show_alert=True)
        return
    users = await asyncio.to_thread(child_users_for_card, ctx.sup.bot_dir(bot_id))
    reason = core.why_not(ctx.db, bot_id, users, minimum(ctx))
    lines = [f"Шаблон: {html.escape(str(bot['template']))} · владелец: <code>{bot['owner_id']}</code>",
             f"Пользователей: {'н/д' if users is None else users}"]
    keyboard = []
    if reason:
        lines.append(f"⛔ {html.escape(reason)}")
    else:
        lines += ["", *_mode_help()]
        keyboard += [[btn("🏦 Доход платформе", f"a:mg:go:{bot_id}:p", ButtonStyle.PRIMARY)],
                     [btn("👤 Доход владельцу бота", f"a:mg:go:{bot_id}:o")]]
    keyboard.append([btn("⬅️ К списку", "a:mg")])
    name = f"@{bot['username']}" if bot["username"] else "без username"
    await show(cb, screen(f"📢 Бот ID {bot_id} · {html.escape(name)}", details_lines=lines), ikb(*keyboard))
    await cb.answer()


@router.callback_query(F.data.regexp(r"^a:mg:go:\d+:[po]$"))
async def register_single(cb: CallbackQuery, ctx: Ctx) -> None:
    match = re.fullmatch(r"a:mg:go:(\d+):([po])", cb.data)
    factory = _factory(ctx)
    if not match or factory is None:
        await cb.answer("Кнопка устарела или ключ MGRAM не настроен", show_alert=True)
        return
    bot_id, mode = int(match[1]), MODE_CODE[match[2]]
    await cb.answer("Подключаю…")
    try:
        out = await core.register_one(ctx.db, factory, bot_id, admin_id=cb.from_user.id, mode=mode,
                                      min_users=minimum(ctx), users_of=_users_of(ctx), keep_key=True)
    finally:
        await factory.close()
    if out.ok:
        owner = "платформе" if mode == core.PLATFORM else "владельцу бота"
        lines = [f"Статус: {html.escape(out.status or 'на модерации')}",
                 f"Категория: {html.escape(out.category or '—')}",
                 f"Пользователей: {out.users} · доход: {owner}"]
        if out.api_key:
            lines.append(f"Ключ доступа бота (показывается один раз, нигде не сохраняется): "
                         f"<code>{html.escape(out.api_key)}</code>")
        text = screen(f"✅ Бот ID {bot_id} отправлен в MGRAM", details_lines=lines)
    else:
        lines = [html.escape(out.error)]
        if out.code:
            lines.append(f"Код: {html.escape(out.code)}")
        text = screen(f"❌ Бот ID {bot_id} не подключён", details_lines=lines)
    await show(cb, text, ikb([btn("⬅️ К списку", "a:mg")]))


@router.callback_query(F.data == "a:mg:all")
async def bulk_confirm(cb: CallbackQuery, ctx: Ctx) -> None:
    if _factory(ctx) is None:
        await show(cb, *_not_configured())
        await cb.answer()
        return
    data = await core.scan(ctx.db, ctx.sup.bot_dir, minimum(ctx))
    batch = data.eligible[:core.MAX_BATCH]
    if not batch:
        await cb.answer("Подходящих ботов нет", show_alert=True)
        return
    code = core.ids_hash(c.bot_id for c in batch)
    lines = [f"Будет подключено ботов: {len(batch)} из {len(data.eligible)} подходящих "
             f"(не больше {core.MAX_BATCH} за раз; остальных подключите повторным запуском).",
             "Токены ботов передаются только в MGRAM, ключи доступа ботов не сохраняются и не показываются.",
             "", "Выберите, чьему аккаунту пойдёт доход:", *_mode_help()]
    await show(cb, screen("📢 Подключить всех подходящих?", details_lines=lines), ikb(
        [btn("🏦 Доход платформе", f"a:mg:allgo:p:{code}", ButtonStyle.PRIMARY)],
        [btn("👤 Доход владельцам ботов", f"a:mg:allgo:o:{code}")],
        [btn("❌ Отмена", "a:mg")],
    ))
    await cb.answer()


@router.callback_query(F.data.regexp(r"^a:mg:allgo:[po]:[0-9a-f]{8}$"))
async def bulk_run(cb: CallbackQuery, ctx: Ctx) -> None:
    global _bulk_running
    factory = _factory(ctx)
    if factory is None:
        await cb.answer("Ключ MGRAM не настроен", show_alert=True)
        return
    if _bulk_running:
        await cb.answer("Пакетное подключение уже выполняется", show_alert=True)
        return
    _bulk_running = True  # до первого await: два быстрых нажатия не запустят пакет дважды
    try:
        _, _, _, code, expected = cb.data.split(":")
        mode = MODE_CODE[code]
        data = await core.scan(ctx.db, ctx.sup.bot_dir, minimum(ctx))
        batch = [c.bot_id for c in data.eligible[:core.MAX_BATCH]]
        if not batch or core.ids_hash(batch) != expected:
            await cb.answer("Список изменился, откройте подключение заново", show_alert=True)
            await show(cb, *await _home_view(ctx, 0))
            return
        await cb.answer("Подключаю…")

        async def progress(done: int, total: int) -> None:
            await show(cb, screen("📢 Подключаю ботов…", f"Готово: {done} из {total}"))

        outcomes = await core.register_many(ctx.db, factory, batch, admin_id=cb.from_user.id, mode=mode,
                                            min_users=minimum(ctx), users_of=_users_of(ctx), progress=progress)
    finally:
        _bulk_running = False
        await factory.close()
    done = [o for o in outcomes if o.ok]
    failed = [o for o in outcomes if not o.ok]
    owner = "платформе" if mode == core.PLATFORM else "владельцам ботов"
    lines = [f"Подключено: {len(done)} · ошибок: {len(failed)} · доход: {owner}"]
    for o in failed[:8]:
        reason = html.escape(o.code or o.error)[:80]
        lines.append(f"ID {o.bot_id}: {reason}")
    if len(failed) > 8:
        lines.append(f"…и ещё {len(failed) - 8}")
    rest = len(data.eligible) - len(batch)
    if rest > 0:
        lines.append(f"Осталось подходящих: {rest}, запустите подключение ещё раз.")
    await show(cb, screen("📢 Пакетное подключение завершено", details_lines=lines),
               ikb([btn("📢 К списку", "a:mg")], [btn("⬅️ Подключения сетей", BACK)]))
