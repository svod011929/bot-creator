"""Шаблон «Звёздный бот»: звёзды за рефералов, ежедневный бонус, задания, вывод."""
from __future__ import annotations

import html
import math
import time

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from child import refstars, refstars2, rs27, rs27_ui, rs28, rs29, rs29_ui
from child import rsplus as plus
from child.db import fmt
from child.engagement import observe
from child.inline_nav import entry as inline_entry
from child.money import to_minor
from child.task_center_ui import unit
from child.templates import Setting, TemplateInfo
from child.ui import copy_btn, ikb
from child.withdrawals import LiveOwnerFilter, is_owner
from child.workspace import STAR_WELCOME, invite_text, private_chat, referral_link

INFO = TemplateInfo(
    key="starbot",
    title="RefStars",
    emoji="🌟",
    price_key="PRICE_STARBOT",
    description="RefStars · приглашения, задания, подарки, промокоды и рейтинг друзей. "
                "Заявки обрабатывает владелец. Бусты, дуэли, лотерея и UTM-метки.",
    settings=[
        Setting("welcome", "Приветствие", STAR_WELCOME),
        Setting("star_click_reward", "Награда кликера (0 — выкл.)", 0, "float"),
        Setting("star_click_delay", "Пауза кликера в секундах (от 10)", 60, "int"),
        Setting("arena_title", "Название игр", "Игры"),
        Setting("arena_intro", "Описание игр", "Выберите игру."),
        Setting("boost_price", "Буст на 15 дней · XTR (0 — выкл.)", 0, "int"),
        Setting("duel_limit", "Макс. ставка в дуэли (0 — без ставок)", 0, "int"),
        Setting("currency", "Валюта", "⭐"),
        Setting("ref_reward", "Звёзд за друга", 1, "float"),
        Setting("daily_bonus", "Ежедневный бонус", 0.5, "float"),
        Setting("min_withdraw", "Мин. вывод", 15, "float"),
        Setting("withdraw_details_prompt", "Текст запроса реквизитов",
                "Укажите реквизиты для заявки владельцу. Выплату владелец проводит вручную на согласованных с ним условиях:"),
        Setting("required_channel", "Обязательный канал", "", "channel"),
        Setting("channel_url", "Ссылка на канал (для приватных)", "-"),
        Setting("tgrass_task_reward", "Награда за задание TGrass (0 — выкл.)", 0, "float"),
        Setting("tgrass_task_budget", "Общий бюджет заданий TGrass", 0, "float"),
    ],
    version=4,
    capabilities=("referrals", "promos", "boost", "duel", "lottery", "utm"),
)

BTN_EARN = "⭐ Заработать звёзды"
BTN_BONUS = "🎁 Ежедневный бонус"
BTN_TASKS = "📋 Задания"
BTN_TOP = "🏆 Топ"

DAY = 86400

def prepare_db(db):
    refstars.prepare_db(db)
    plus.prepare(db)
    rs27.prepare(db)
    rs28.prepare(db)
    rs29.prepare(db)


start_user = plus.start_user
ADMIN_BUTTONS = [("⚡ Автовыплаты", "r9:admin"),
                 ("🌟 Управление", "r8:panel"), ("⏳ Очередь", "r8:queue:manual:0"),
                 ("📊 Финансы", "r8:fin:7:0"), ("🎁 Награды", "r7:settings"), ("💬 Тикеты", "r7:box:open:0"),
                 ("🌟 RefStars 2.0", "rs2:panel"), ("🎟 Промокоды", "rs:codes:0"), ("📋 Задания", "adm:tasks"),
                 ("🎰 Лотерея", "rp:manage"), ("🔗 UTM-метки", "rp:utm:0"),
                 ("🚀 Бусты", "rp:admin")]


def profile_extra(app, uid):
    return "\n\n" + plus.status(app.db, uid)


def admin_stats_extra(app):
    active = app.db.scalar("SELECT COUNT(*) FROM rs_codes WHERE remaining>0")
    active += app.db.scalar("""SELECT count(*) FROM rs27_promos p WHERE paused=0 AND (expires=0 OR expires>?)
                            AND quota>(SELECT count(*) FROM rs_used WHERE code=p.code)""", rs27.now())
    waiting = app.db.scalar("SELECT count(*) FROM rs27_tickets WHERE closed=0 AND waiting=1")
    used = app.db.scalar("SELECT COUNT(*) FROM rs_used")
    return f"\n\n🎟 <b>RefStars</b>\nАктивных кодов: {active} · активаций: {used}\nЖдут ответа: {waiting}"


class TaskAdd(StatesGroup):
    waiting = State()  # step 1: title (or the legacy one-line format)
    url = State()
    reward = State()
    channel = State()
    confirm = State()


def menu_rows(app) -> list[list[str]]:
    return [[BTN_EARN, BTN_TASKS], [BTN_BONUS, BTN_TOP], [plus.GAMES, plus.BOOST]]


def check_title(text: str) -> str:
    title = (text or "").strip()
    if not title:
        raise ValueError("title")
    return title[:100]


def check_url(text: str) -> str:
    url = (text or "").strip()
    if not url.startswith(("http://", "https://", "tg://")):
        raise ValueError("url")
    return url


def check_reward(text: str) -> int:
    reward = float((text or "").strip().replace(",", "."))
    if not math.isfinite(reward) or reward <= 0:
        raise ValueError("reward")
    minor = to_minor(reward)
    if minor <= 0:
        raise ValueError("reward")
    return minor


def check_channel(text: str) -> str:
    channel = (text or "").strip()
    if channel and not (channel.startswith("@") or channel.lstrip("-").isdigit()):
        raise ValueError("channel")
    return channel


def parse_task(text: str) -> tuple[str, str, int, str]:
    """«Название | ссылка | награда | @канал(необязательно)»."""
    parts = [p.strip() for p in text.split("|")]
    if len(parts) < 3:
        raise ValueError("format")
    return (check_title(parts[0]), check_url(parts[1]), check_reward(parts[2]),
            check_channel(parts[3] if len(parts) > 3 else ""))


def build_router(app) -> Router:
    r = Router(name="starbot")

    @inline_entry(r, BTN_EARN)
    @r.message(F.text == BTN_EARN)
    async def earn(message: Message) -> None:
        uid = message.from_user.id
        if not private_chat(message.chat.type, message.chat.id, uid):
            await message.answer("Откройте личный чат с ботом, чтобы получить ссылку.")
            return
        if refstars2.enabled(app):
            data = refstars2.snapshot(app, uid)
            if data:
                text, kb = refstars2.invites(app, data)
                await message.answer(text, reply_markup=kb, disable_web_page_preview=True)
                return
        link = referral_link(app.username, uid)
        reward = to_minor(app.s.get("ref_reward", 0) or 0)
        reward = plus.ref_bonus(app.db, uid, reward)
        text = invite_text(reward, unit(app), app.db.referrals(uid), link)
        kb = ikb([copy_btn("🔗 Копировать ссылку", link)]) if link else None
        await message.answer(text, reply_markup=kb, disable_web_page_preview=True)

    @inline_entry(r, BTN_BONUS)
    @r.message(F.text == BTN_BONUS)
    async def bonus(message: Message) -> None:
        uid = message.from_user.id
        u = app.db.user(uid)
        if not u:
            return
        now = int(time.time())
        left = u["last_daily"] + DAY - now
        if left > 0:
            await message.answer(f"⏳ Следующий бонус через {left // 3600} ч {left % 3600 // 60} мин.")
            return
        try:
            amount = to_minor(app.s["daily_bonus"])
        except ValueError:
            await message.answer("Начисление бонуса временно недоступно: владелец должен проверить настройки.")
            return
        if amount < 0:
            await message.answer("Начисление бонуса временно недоступно: владелец должен проверить настройки.")
            return
        try:
            credited = app.db.claim_daily(uid, amount, ts=now, cooldown=DAY)
        except ValueError:
            await message.answer("Начисление бонуса временно недоступно: владелец должен проверить настройки.")
            return
        if credited:
            observe(app.db, uid, "star_daily")
            await message.answer(f"🎁 Вы получили {fmt(amount)} {app.currency}! Возвращайтесь через 24 часа.")

    @inline_entry(r, BTN_TOP)
    @r.message(F.text == BTN_TOP)
    async def top(message: Message) -> None:
        uid = message.from_user.id
        if private_chat(message.chat.type, message.chat.id, uid):
            text, markup = refstars.ranking(app.db, uid, 1)
            await message.answer(text, reply_markup=markup)

    @r.callback_query(F.data.startswith("sky:") | F.data.startswith("trk:"))
    async def retired(cb: CallbackQuery):
        await cb.answer("Этот раздел больше не работает. Откройте актуальное меню RefStars через /menu.", show_alert=True)

    r.include_router(rs29_ui.router(app))
    r.include_router(rs28.router(app))
    r.include_router(rs27_ui.router(app))
    r.include_router(refstars2.router(app))
    r.include_router(plus.router(app))
    r.include_router(refstars.router(app))
    return r


def build_admin_router(app) -> Router:
    r = Router(name="starbot-admin")
    r.message.filter(LiveOwnerFilter(app))
    r.callback_query.filter(LiveOwnerFilter(app))

    from child.task_admin import catalog, register
    register(r,app)

    def tasks_kb() -> InlineKeyboardMarkup:
        return catalog(app)[1]

    cancel_kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="tcancel")]])
    menu_texts = {t for row in app.template.menu_rows(app) for t in row} | {"👤 Профиль", "💸 Вывод", "⚙️ Админка"}

    def preview(data: dict) -> tuple[str, InlineKeyboardMarkup]:
        channel = (f"автопроверка подписки на {html.escape(data['channel'])} (бот должен быть админом канала)"
                   if data["channel"] else "без проверки подписки")
        text = ("📋 <b>Проверьте задание</b>\n\n"
                f"Название: {html.escape(data['title'])}\nСсылка: {html.escape(data['url'])}\n"
                f"Награда: {fmt(data['reward'])} {html.escape(unit(app))}\nКанал: {channel}\n\n"
                "Пока вы не нажмёте «Сохранить», ничего не записывается.")
        return text, InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Сохранить", callback_data="tsave"),
            InlineKeyboardButton(text="❌ Отмена", callback_data="tcancel")]])

    async def to_preview(message: Message, state: FSMContext) -> None:
        await state.set_state(TaskAdd.confirm)
        text, kb = preview(await state.get_data())
        await message.answer(text, reply_markup=kb, disable_web_page_preview=True)

    @r.callback_query(F.data == "tadd")
    async def add(cb: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await state.set_state(TaskAdd.waiting)
        await cb.message.answer(
            "➕ <b>Новое задание. Шаг 1/4: название</b>\nКак задание увидят пользователи, например «Подписка на канал».\n"
            "Можно сразу одной строкой: <code>Название | ссылка | награда | @канал</code>\n/cancel — отмена",
            reply_markup=cancel_kb)
        await cb.answer()

    @r.message(StateFilter(TaskAdd.waiting, TaskAdd.url, TaskAdd.reward, TaskAdd.channel), F.text.in_(menu_texts))
    async def menu_during_wizard(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer("Добавление задания отменено, ничего не сохранено.", reply_markup=app.menu(message.from_user.id))

    @r.message(TaskAdd.waiting, ~Command("cancel"))
    async def step_title(message: Message, state: FSMContext) -> None:
        text = message.text or ""
        if "|" in text:
            try:
                title, url, reward, channel = parse_task(text)
            except ValueError:
                await message.answer("❌ Неверный формат. Пример: <code>Подписка на канал | https://t.me/x | 0.5 | @x</code>\n"
                                     "Или пришлите только название — дальше спрошу по шагам.")
                return
            await state.update_data(title=title, url=url, reward=reward, channel=channel)
            await to_preview(message, state)
            return
        try:
            title = check_title(text)
        except ValueError:
            await message.answer("Шаг 1/4: пришлите название текстом.", reply_markup=cancel_kb)
            return
        await state.update_data(title=title)
        await state.set_state(TaskAdd.url)
        await message.answer("<b>Шаг 2/4: ссылка</b>\nКуда перейти пользователю, например https://t.me/channel.",
                             reply_markup=cancel_kb)

    @r.message(TaskAdd.url, ~Command("cancel"))
    async def step_url(message: Message, state: FSMContext) -> None:
        try:
            url = check_url(message.text or "")
        except ValueError:
            await message.answer("Шаг 2/4: ссылка должна начинаться с http://, https:// или tg://", reply_markup=cancel_kb)
            return
        await state.update_data(url=url)
        await state.set_state(TaskAdd.reward)
        await message.answer(f"<b>Шаг 3/4: награда в {html.escape(unit(app))}</b>\nЧисло больше нуля, например 0.5.",
                             reply_markup=cancel_kb)

    @r.message(TaskAdd.reward, ~Command("cancel"))
    async def step_reward(message: Message, state: FSMContext) -> None:
        try:
            reward = check_reward(message.text or "")
        except ValueError:
            await message.answer(f"Шаг 3/4: нужно число больше нуля ({html.escape(unit(app))}), например 0.5.",
                                 reply_markup=cancel_kb)
            return
        await state.update_data(reward=reward)
        await state.set_state(TaskAdd.channel)
        await message.answer(
            "<b>Шаг 4/4: канал для автопроверки подписки</b>\nПришлите @username или числовой ID канала "
            "(бот должен быть админом канала) — или выполните задание без проверки.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⏭ Без проверки подписки", callback_data="tskip")],
                [InlineKeyboardButton(text="❌ Отмена", callback_data="tcancel")]]))

    @r.message(TaskAdd.channel, ~Command("cancel"))
    async def step_channel(message: Message, state: FSMContext) -> None:
        try:
            channel = check_channel(message.text or "")
        except ValueError:
            await message.answer("Шаг 4/4: канал — @username или числовой ID, либо «⏭ Без проверки подписки».")
            return
        await state.update_data(channel=channel)
        await to_preview(message, state)

    @r.callback_query(F.data == "tskip")
    async def skip_channel(cb: CallbackQuery, state: FSMContext) -> None:
        if await state.get_state() != TaskAdd.channel.state:
            await cb.answer("Черновик устарел — начните заново.", show_alert=True)
            return
        await cb.answer()
        await state.update_data(channel="")
        await to_preview(cb.message, state)

    @r.callback_query(F.data == "tcancel")
    async def cancel_wizard(cb: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await cb.answer()
        await cb.message.answer("Добавление задания отменено, ничего не сохранено.", reply_markup=tasks_kb())

    @r.callback_query(F.data == "tsave")
    async def save(cb: CallbackQuery, state: FSMContext) -> None:
        data = await state.get_data()
        if await state.get_state() != TaskAdd.confirm.state or not {"title", "url", "reward", "channel"} <= set(data):
            await cb.answer("Черновик устарел — начните заново.", show_alert=True)
            return
        await state.clear()
        if not is_owner(app, cb.from_user.id):  # fresh check: ownership may have changed during the wizard
            await cb.answer("Нет доступа", show_alert=True)
            return
        app.db.exec("INSERT INTO tasks(title,url,channel,reward) VALUES(?,?,?,?)",
                    data["title"], data["url"], data["channel"], data["reward"])
        await cb.answer("Сохранено")
        await cb.message.answer("✅ Задание добавлено.", reply_markup=tasks_kb())

    return r
