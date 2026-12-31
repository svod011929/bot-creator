"""Общая логика всех дочерних ботов: старт, рефералы, обязательная подписка,
профиль, вывод средств и админка владельца."""
from __future__ import annotations

import asyncio
import html
import logging
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.methods.base import TelegramMethod
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    TelegramObject,
)

from child import checks, compact, design, templates
from child.db import ChildDB, fmt
from child.engagement import Engagement, private_observation
from child.files import read_config, read_settings, write_setting
from child.inline_nav import clear_legacy_keyboard, menu_callback
from child.inline_nav import entry as inline_entry
from child.money import to_minor
from child.piarflow import CHECK_CB as PF_CHECK_CB
from child.piarflow import PiarFlowGate
from child.retention import Retention
from child.retention import identity as retention_identity
from child.retention_ui import OWNER_OPEN, USER_OPEN, send_reminder
from child.sponsor_rotation import SponsorRouter
from child.subscription import INVITE_URL, PUBLIC_URL, USERNAME, GateResult, SubscriptionGate, parse_channel
from child.task_center import OPEN as TASK_CENTER_OPEN
from child.task_center import SUPPORTED as TASK_CENTER_TEMPLATES
from child.task_center import TaskCenter, policy
from child.tgrass import CHECK_CB as TG_CHECK_CB
from child.tgrass import TEXT as TG_TEXT
from child.tgrass import TGrassGate
from child.ui import btn as ui_btn
from child.ui import copy_btn, grid, screen, show, with_nav
from child.ui import ikb as ui_ikb
from child.workspace import (
    BTN_HOME,
    display_welcome,
    home_text,
    owner_text,
    period_summary,
    personal_status,
    plain,
    private_chat,
    profile_lines,
    profile_snapshot,
    referral_link,
    valid_username,
)

log = logging.getLogger("child")

USER_BOT_COMMANDS = [
    BotCommand(command="start", description="Запустить бота"),
    BotCommand(command="menu", description="Главная"),
    BotCommand(command="earn", description="Задания"),
    BotCommand(command="profile", description="Профиль"),
    BotCommand(command="withdraw", description="Вывод"),
    BotCommand(command="reminders", description="Напоминания"),
]
ADMIN_BOT_COMMAND = BotCommand(command="admin", description="Админка")

# Conservative defaults via Bot API 10.5 setMySettings. Privacy mode stays on.
DEFAULT_BOT_SETTINGS = {
    "can_join_groups": True,
    "can_read_all_group_messages": False,
    "can_communicate_with_bots": False,
    "has_topics_enabled": False,
    "has_topic_sidebar": False,
    "callback_query_mode": "default",
}


class SetMySettings(TelegramMethod[bool]):
    """Change bot settings that used to live only in BotFather (Bot API 10.5)."""

    __returning__ = bool
    __api_method__ = "setMySettings"

    can_join_groups: bool | None = None
    can_read_all_group_messages: bool | None = None
    can_communicate_with_bots: bool | None = None
    has_topics_enabled: bool | None = None
    has_topic_sidebar: bool | None = None
    callback_query_mode: str | None = None


async def apply_bot_settings(bot: Bot) -> None:
    """Apply DEFAULT_BOT_SETTINGS. Ignore servers that do not support the method yet."""
    try:
        await bot(SetMySettings(**DEFAULT_BOT_SETTINGS))
    except Exception:  # noqa: BLE001
        # Do not log the exception: HTTP clients may include the bot token in the URL.
        log.debug("setMySettings недоступен")


async def install_bot_commands(bot: Bot, app: "ChildApp") -> None:
    """Default menu for everyone; /admin only for the owner chat."""
    try:
        commands = list(USER_BOT_COMMANDS)
        key = getattr(getattr(app, "info", None), "key", None)
        if key == "gram":
            commands = [c for c in commands if c.command != "withdraw"]
        if key in checks.SUPPORTED:
            commands.append(BotCommand(command="checks", description="Чеки и история переводов"))
        if key == "microtasks":
            commands.append(BotCommand(command="ads", description="Рекламный кабинет"))
        await bot.set_my_commands(commands)
    except Exception:  # noqa: BLE001
        log.warning("Не удалось установить меню команд")
        return
    if not app.owner_id:
        return
    try:
        await bot.set_my_commands(
            [*commands, ADMIN_BOT_COMMAND],
            scope=BotCommandScopeChat(chat_id=app.owner_id),
        )
    except Exception:  # noqa: BLE001
        log.warning("Не удалось установить меню команд для владельца")


BTN_PROFILE = "👤 Профиль"
BTN_WITHDRAW = "💸 Вывод"
BTN_ADMIN = "⚙️ Админка"


class ChildApp:
    def __init__(self, bot_dir: Path):
        self.dir = Path(bot_dir)
        self.cfg: dict[str, Any] = read_config(self.dir)
        self.template = templates.load(self.cfg["template"])
        self.info: templates.TemplateInfo = self.template.INFO
        self.db = ChildDB(self.dir / "bot.db")
        if self.info.key in checks.SUPPORTED:
            checks.setup(self.db)
        if hasattr(self.template, "prepare_db"):
            # Template-only additive tables (e.g. digishop); other templates stay unchanged.
            self.template.prepare_db(self.db)

        def analytics_owner(uid):
            current = read_config(self.dir)
            if not isinstance(current, dict) or type(current.get("owner_id")) is not int:
                raise ValueError("Owner unavailable")
            return current["owner_id"] == uid

        self.engagement = Engagement(self.db, owner_check=analytics_owner)
        self.retention = Retention(self.db, lambda: retention_identity(self.dir))
        self.game = self.template.create_game(self.db) if hasattr(self.template, "create_game") else None
        self.club = self.template.create_club(self) if hasattr(self.template, "create_club") else None
        self.sky = self.template.create_journey(self) if hasattr(self.template, "create_journey") else None
        self.events = self.template.create_events(self) if hasattr(self.template, "create_events") else None
        self.teams = self.template.create_teams(self) if hasattr(self.template, "create_teams") else None
        self.tracks = self.template.create_tracks(self) if hasattr(self.template, "create_tracks") else None
        self.username: str = self.cfg.get("username") or ""
        self._settings: dict[str, Any] = {}
        self._mtime: float = -1
        self.subscription = SubscriptionGate(self.dir, self.owner_id)
        proxy = self.cfg if self.cfg.get("sponsor_proxy") and self.cfg.get("sponsor_proxy_token") else None
        providers = self.cfg.get("sponsor_providers")
        enabled = set(providers) if isinstance(providers, list) else {"tgrass", "piarflow"}
        key = "" if proxy else str(self.cfg.get("tgrass_key") or "")
        use_tg = bool(key) or (proxy is not None and "tgrass" in enabled)
        self.tgrass: TGrassGate | None = (
            TGrassGate(key, self.db, str(self.cfg.get("tgrass_base_url") or "https://tgrass.space"), proxy_cfg=proxy)
            if use_tg else None
        )
        pf_key = "" if proxy else str(self.cfg.get("piarflow_key") or "")
        use_pf = bool(pf_key) or (proxy is not None and "piarflow" in enabled)
        self.piarflow: PiarFlowGate | None = (
            PiarFlowGate(pf_key, self.db, str(self.cfg.get("piarflow_base_url") or "https://piarflow.com/v1"),
                         proxy_cfg=proxy)
            if use_pf else None
        )
        self.sponsor_router = SponsorRouter(self.db, {"tgrass": self.tgrass, "piarflow": self.piarflow})
        self.task_center = (TaskCenter(self.tgrass, self.sponsor_router, lambda: policy(self.s),
                                       user_allowed=lambda uid: not self.is_owner(uid))
                            if self.tgrass is not None and self.info.key in TASK_CENTER_TEMPLATES
                            and self.cfg.get("tgrass_tasks_available") is True else None)

        if self.task_center:
            self.task_center.credit = self.task_credit

    def task_credit(self, uid, amount):
        if self.info.key == "gram":
            from child.gram_game import change, player
            player(self.db, uid)
            return change(self.db, uid, amount, False)
        return self.db.add_balance(uid, amount)

    async def tgrass_gate(self, user, force: bool = False, callback_provider: str | None = None) -> InlineKeyboardMarkup | None:
        """One pinned sponsor batch; existing callback IDs remain compatible."""
        from child import sponsor_log as slog
        if self.is_owner(user.id):
            slog.log_skip(log, "gate", "owner")
            return None
        if self.tgrass is None and self.piarflow is None:
            slog.log_skip(log, "gate", "no_key")
            return None
        batch = await self.sponsor_router.route(user, callback_provider=callback_provider if force else None)
        if batch is None:
            return None
        rows = [[InlineKeyboardButton(text=o.title, url=o.link)] for o in batch.offers]
        cb = TG_CHECK_CB if batch.provider == "tgrass" else PF_CHECK_CB
        rows.append([InlineKeyboardButton(text="✅ Проверить", callback_data=cb)])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    async def close_gates(self) -> None:
        for gate in (self.tgrass, self.piarflow):
            if gate is not None:
                await gate.close()

    @property
    def owner_id(self) -> int:
        """Current owner from config.json, not the value cached at process start."""
        from child.files import read_config
        try:
            cfg = read_config(self.dir)
            owner = cfg.get("owner_id") if isinstance(cfg, dict) else None
            if type(owner) is int:
                self.cfg["owner_id"] = owner
                return owner
        except (OSError, ValueError, TypeError):
            pass
        return int(self.cfg["owner_id"])

    def is_owner(self, uid: int) -> bool:
        from child.withdrawals import is_owner as live_owner
        return live_owner(self, uid)

    @property
    def s(self) -> dict[str, Any]:
        """Настройки с автоперечитыванием settings.json при изменении."""
        path = self.dir / "settings.json"
        stat = path.stat() if path.exists() else None
        mtime = (stat.st_ino, stat.st_mtime_ns, stat.st_size) if stat else None
        if mtime != self._mtime:
            self._settings = read_settings(self.dir, self.info.defaults())
            self._mtime = mtime
        return self._settings

    def set(self, key: str, value: Any) -> None:
        write_setting(self.dir, key, value)
        self._mtime = -1

    @property
    def currency(self) -> str:
        return "GRAM" if self.info.key == "gram" else str(self.s.get("currency", ""))

    def ref_link(self, uid: int) -> str:
        return f"https://t.me/{self.username}?start=r{uid}"

    def footer(self) -> str:
        if self.cfg.get("vip"):
            return ""
        creator = self.cfg.get("creator_username")
        return f"\n\n<i>🤖 Бот создан в @{creator}</i>" if valid_username(creator) else ""

    def menu(self, uid: int) -> InlineKeyboardMarkup:
        if self.info.key == "starbot":
            from child import refstars2
            if refstars2.enabled(self):
                data = refstars2.snapshot(self, uid)
                if data:
                    return refstars2.keyboard(self, uid, data)
        return self.public_layout(uid)[0]

    def public_layout(self, uid: int):
        return self.classic_menu(uid, split=True)

    def classic_menu(self, uid: int, *, split=False):
        base = self.template.menu_rows(self)
        doc = design.runtime_document(self.dir, self.info.key, base)
        rows = design.menu_rows(base, doc["current"])
        rows.append([BTN_PROFILE] if self.info.key == "gram" else [BTN_PROFILE, BTN_WITHDRAW])
        rows.append([BTN_HOME, BTN_ADMIN] if self.is_owner(uid) else [BTN_HOME])
        buttons = [[InlineKeyboardButton(text=t, callback_data=TASK_CENTER_OPEN if t == "📋 Задания" else menu_callback(t))
                    for t in row] for row in rows]
        if self.info.key == "starbot":
            from child import rs29
            from child.refstars import extras
            from child.rs27_ui import shortcuts
            buttons[2:2] = extras(self) + [shortcuts(self, uid)]
            if rs29.available(self):
                buttons.insert(2, [ui_btn("⚡ Автовыплаты", "r9:menu")])
        if self.info.key not in ("microtasks", "starbot"):
            buttons.insert(1, [ui_btn("📋 Задания", TASK_CENTER_OPEN)])
        if self.info.key == "microtasks":
            from child import ads
            if (self.is_owner(uid) or ads.enabled(self.db)
                    or self.db.one("SELECT 1 FROM ad_campaigns WHERE client=? LIMIT 1", uid)
                    or self.db.one("SELECT 1 FROM ad_reports WHERE worker=? LIMIT 1", uid)):
                buttons.insert(-1, [ui_btn("📢 Рекламировать", "ad:home")])
        if self.info.key in checks.SUPPORTED and (
                self.is_owner(uid) or checks.enabled(self.db)
                or self.db.one("SELECT 1 FROM gift_checks WHERE sender=? LIMIT 1", uid)
                or self.db.one("SELECT 1 FROM gift_receipts WHERE uid=? LIMIT 1", uid)):
            buttons.insert(-1, [checks.button("🎁 Чеки", "home")])
        if split:
            if doc["revision"] != design.INITIAL or doc["current"] != design.default_design(base):
                return InlineKeyboardMarkup(inline_keyboard=buttons), []
            return compact.split(self.info.key, base, buttons, menu_callback(BTN_ADMIN),
                                 menu_callback(BTN_PROFILE), menu_callback(BTN_WITHDRAW), TASK_CENTER_OPEN)
        return InlineKeyboardMarkup(inline_keyboard=buttons)

    # ---------- обязательная подписка ----------
    async def gate_result(self, bot: Bot, uid: int) -> GateResult:
        return await self.subscription.check(bot, uid)

    def gate_keyboard(self) -> InlineKeyboardMarkup:
        channel = str(self.s.get("required_channel") or "")
        url = str(self.s.get("channel_url") or "")
        if not (PUBLIC_URL.fullmatch(url) or INVITE_URL.fullmatch(url)):
            url = ""
        if not url and channel.startswith("@"):
            try:
                name = parse_channel(channel)
                url = f"https://t.me/{name[1:]}"
            except ValueError:
                pass
        rows = []
        if url:
            rows.append([InlineKeyboardButton(text="Открыть канал или группу", url=url)])
        rows.append([InlineKeyboardButton(text="✅ Проверить", callback_data="chk_sub")])
        return InlineKeyboardMarkup(inline_keyboard=rows)


class GateMiddleware(BaseMiddleware):
    """Не пускает к функциям бота без подписки на обязательный канал."""

    def __init__(self, app: ChildApp):
        self.app = app

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        user = data.get("event_from_user")
        bot: Bot = data["bot"]
        if user is None:
            return await handler(event, data)
        # Owner moderation ban (distinct from blocked). Owner is always allowed.
        if user.id != self.app.owner_id and self.app.db.is_banned(user.id):
            if isinstance(event, CallbackQuery):
                await event.answer("Доступ ограничен владельцем бота", show_alert=True)
            elif isinstance(event, Message):
                await event.answer("Доступ ограничен владельцем бота.")
            return None
        if user.id!=self.app.owner_id:
            from child.network_feed import blocked
            if await blocked(self.app,event,user.id):
                return None
        # /start registers the user and shows sponsors itself.
        # Every other message and button still goes through the sponsor check below.
        if isinstance(event, Message) and (event.text or "").startswith("/start"):
            return await handler(event, data)
        if isinstance(event, CallbackQuery) and event.data in ("chk_sub", TG_CHECK_CB, PF_CHECK_CB):
            return await handler(event, data)
        tg_kb = await self.app.tgrass_gate(user)
        if tg_kb is not None:
            if isinstance(event, CallbackQuery):
                await event.answer("Сначала подпишитесь на спонсоров", show_alert=True)
                if event.message:
                    await event.message.answer(TG_TEXT, reply_markup=tg_kb)
            elif isinstance(event, Message):
                await event.answer(TG_TEXT, reply_markup=tg_kb)
            return None
        result = await self.app.gate_result(bot, user.id)
        if result.allowed:
            message = event.message if isinstance(event, CallbackQuery) else event
            if isinstance(message, Message) and not user.is_bot:
                private_observation(self.app, message, user.id, "interaction")
                if result.confirmed:
                    private_observation(self.app, message, user.id, "access")
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            await event.answer(result.text, show_alert=True)
        elif isinstance(event, Message):
            await event.answer(result.text, reply_markup=self.app.gate_keyboard())
        return None


class Withdraw(StatesGroup):
    amount = State()
    details = State()


class AdminStates(StatesGroup):
    broadcast = State()
    setting = State()
    user_lookup = State()


async def safe_send(bot: Bot, chat_id: int, text: str, **kw: Any) -> bool:
    for attempt in range(3):
        try:
            await bot.send_message(chat_id, text, **kw)
            return True
        except TelegramRetryAfter as e:
            if attempt == 2:
                break
            await asyncio.sleep(e.retry_after)
        except Exception as e:  # noqa: BLE001
            log.info("send to %s failed: %s", chat_id, e)
            return False
    log.info("send to %s failed after retries", chat_id)
    return False


async def send_profile(message: Message, app: ChildApp, uid: int) -> None:
    if not private_chat(message.chat.type, message.chat.id, uid):
        await message.answer("Откройте личный чат с ботом, чтобы посмотреть профиль.")
        return
    if app.info.key == "starbot":
        from child import refstars2
        if refstars2.enabled(app):
            data = refstars2.snapshot(app, uid)
            if data:
                await show(message, *refstars2.profile(app, data))
                return
    profile = profile_snapshot(app.db, uid)
    if profile is None:
        await message.answer("Нажмите /start")
        return
    link = referral_link(app.username, uid)
    det = [f"🔗 Ваша ссылка:\n{link}"] if link else []
    if app.info.key == "starbot":
        det.append(
            "Баланс наград учитывается в боте; начисления не поступают на баланс Telegram. "
            "Условия ручных выплат уточняйте у владельца."
        )
    text = screen("👤 Профиль", *profile_lines(profile, app.currency), details_lines=det, expandable=True)
    if hasattr(app.template, "profile_extra"):
        text += app.template.profile_extra(app, uid)
    rows = [[ui_btn("📜 Мои заявки", "wh:list:mine:0")], [copy_btn("📋 ID", str(uid))]]
    if link:
        rows[-1].append(copy_btn("🔗 Моя ссылка", link))
    rows.append([ui_btn("🔔 Напоминания", USER_OPEN)])
    rows.append([ui_btn("📋 Задания", TASK_CENTER_OPEN), ui_btn(BTN_HOME, compact.HOME)])
    await show(message, text, ui_ikb(*rows))


async def send_home(message: Message, app: ChildApp, uid: int) -> None:
    """Only a private, matching chat receives the personalized home screen."""
    if private_chat(message.chat.type, message.chat.id, uid):
        user = app.db.user(uid)
        if user is None:
            await message.answer("Нажмите /start")
            return
        if app.info.key == "gram":
            await clear_legacy_keyboard(message, uid, app.db)
            await app.template.lobby(message, app, uid)
            return
        automatic = False
        if app.info.key == "starbot":
            from child import refstars2, rs29
            automatic = rs29.available(app)
            if refstars2.enabled(app):
                await clear_legacy_keyboard(message, uid, app.db)
                await show(message, *refstars2.home(app, refstars2.snapshot(app, uid)))
                return
        text = home_text(app.info.key, app.s.get("welcome", "Добро пожаловать!"), user["balance"], app.currency,
                         footer=app.footer(), automatic=automatic,
                         status=personal_status(app.db, app.info.key, user, int(time.time())))
    else:
        welcome = display_welcome(app.info.key, app.s.get("welcome", "Добро пожаловать!"))
        text = plain(welcome, 3500) + app.footer()
    if private_chat(message.chat.type, message.chat.id, uid):
        await clear_legacy_keyboard(message, uid, app.db)
        markup = app.menu(uid)
    else:
        markup = (ui_ikb([InlineKeyboardButton(text="Открыть бота", url=f"https://t.me/{app.username}")])
                  if valid_username(app.username) else None)
    await message.answer(text, reply_markup=markup, disable_web_page_preview=True)


def build_core_router(app: ChildApp) -> Router:
    r = Router(name="core")

    async def after_gate(message: Message, uid: int) -> None:
        """Пользователь прошёл проверку подписки: награда пригласившему и меню."""
        reward = to_minor(app.s.get("ref_reward", 0) or 0)
        if app.info.key == "starbot":
            from child.rsplus import ref_bonus
            reward = ref_bonus(app.db, app.db.user(uid)["referrer_id"], reward)
            from child import rs27
            private = private_chat(message.chat.type, message.chat.id, uid)
            ref_id, won, bonus = rs27.confirm(app.db, uid, reward, private)
            if won:
                await safe_send(message.bot, ref_id, "🎉 Вы заработали подарок за друзей!",
                                reply_markup=ui_ikb([ui_btn("🎁 Мои подарки", "r7:gifts:0")]))
            if bonus:
                await safe_send(message.bot, uid, f"🎉 Стартовая награда +{fmt(bonus)} {plain(app.currency,40)}")
            if private:
                notice = rs27.linked(app, uid)
                if notice:
                    await safe_send(message.bot, uid, notice)
        else:
            ref_id = app.db.reward_referrer_once(uid, reward)
        if ref_id and reward > 0:
            await safe_send(message.bot, ref_id,
                            f"🎉 По вашей ссылке пришёл новый пользователь! +{fmt(reward)} {app.currency}")
        if hasattr(app.template, "on_access_confirmed"):
            app.template.on_access_confirmed(app, uid)
        private_observation(app, message, uid, "access")
        if app.info.key in checks.SUPPORTED and message.chat.type == "private" and message.chat.id == uid:
            key = f"gifts:pending:{uid}"
            code = app.db._meta(key)
            if code:
                app.db.exec("DELETE FROM child_meta WHERE key=?", key)
                await checks.preview(message, app, uid, code)
                return
        await send_home(message, app, uid)
        if message.chat.type == "private" and message.chat.id == uid:
            from child.presentation import runtime_guide

            launch = runtime_guide(app)
            if launch:
                await message.answer(launch[0], reply_markup=launch[1])

    async def enter_after_check(message: Message, uid: int, result: GateResult) -> None:
        if not result.allowed:
            await message.answer(result.text, reply_markup=app.gate_keyboard())
        elif not result.confirmed:
            markup = app.menu(uid) if private_chat(message.chat.type, message.chat.id, uid) else None
            await message.answer(result.text, reply_markup=markup)
        else:
            await after_gate(message, uid)

    @r.message(CommandStart())
    async def start(message: Message, command: CommandObject, state: FSMContext) -> None:
        await state.clear()
        u = message.from_user
        if message.chat.type == "private" and hasattr(app.template, "pause_forms"):
            app.template.pause_forms(app, u.id)
        if hasattr(app.template, "start_user"):
            fresh = app.template.start_user(app, u, command.args or "", private=message.chat.type == "private")
        else:
            ref = None
            if command.args and command.args.startswith("r"):
                raw = command.args[1:]
                if len(raw) <= 19 and raw.isascii() and raw.isdecimal() and 0 < int(raw) < 2**63:
                    ref = int(raw)
            fresh = app.db.upsert_user(u.id, u.username, u.full_name, ref)
        if fresh:
            app.db._set_meta(f"inline:seen:{u.id}", "1")
        if not u.is_bot:
            private_observation(app, message, u.id, "start", registered=fresh)
        if app.info.key in checks.SUPPORTED and message.chat.type == "private":
            key = f"gifts:pending:{u.id}"
            payload = command.args or ""
            if payload.startswith("gift_") and checks.TOKEN.fullmatch(payload[5:]):
                app.db._set_meta(key, payload[5:])
            else:
                app.db.exec("DELETE FROM child_meta WHERE key=?", key)
        tg_kb = await app.tgrass_gate(u)
        if tg_kb is not None:
            await message.answer(TG_TEXT, reply_markup=tg_kb)
            return
        result = await app.gate_result(message.bot, u.id)
        await enter_after_check(message, u.id, result)

    @r.message(Command("menu"))
    @inline_entry(r, BTN_HOME, allow_active=True)
    @r.message(F.text == BTN_HOME)
    async def menu(message: Message, state: FSMContext) -> None:
        uid = message.from_user.id
        if not private_chat(message.chat.type, message.chat.id, uid):
            await message.answer("Откройте личный чат с ботом для доступа к меню.")
            return
        if app.db.user(uid) is None:
            await message.answer("Нажмите /start")
            return
        # Explicit navigation, not a proof, setting value or withdrawal destination.
        await state.clear()
        if hasattr(app.template, "pause_forms"):
            app.template.pause_forms(app, uid)
        await send_home(message, app, uid)

    @r.callback_query(F.data.regexp(r"^sections:[0-9]{1,3}$"))
    async def more(cb: CallbackQuery, state: FSMContext) -> None:
        uid, msg = cb.from_user.id, cb.message
        if not isinstance(msg, Message) or not private_chat(msg.chat.type, msg.chat.id, uid) or cb.from_user.is_bot:
            return await cb.answer("Откройте личный чат.", show_alert=True)
        if await state.get_state():
            return await cb.answer("Завершите ввод или откройте /menu.", show_alert=True)
        if app.db.user(uid) is None:
            return await cb.answer("Нажмите /start", show_alert=True)
        _, actions = app.public_layout(uid)
        await cb.answer()
        await show(cb, *compact.page(actions, int(cb.data.split(":")[1])))

    def public_sections():
        base = app.template.menu_rows(app)
        return design.runtime_document(app.dir, app.info.key, base)

    def sections_screen(doc):
        pages = doc["current"]["pages"]
        return (
            "📚 <b>Разделы</b>\nВыберите информационную страницу.",
            ui_ikb(*[[ui_btn(page["title"], f"dpage:{doc['revision']}:{index}")]
                     for index, page in enumerate(pages) if page]),
        )

    @inline_entry(r, design.BTN_PAGES)
    @r.message(F.text == design.BTN_PAGES)
    async def sections(message: Message, state: FSMContext) -> None:
        uid = message.from_user.id
        if not private_chat(message.chat.type, message.chat.id, uid):
            await message.answer("Откройте личный чат с ботом.")
            return
        if await state.get_state() is not None:
            await message.answer("Сначала завершите текущую форму или вернитесь на /menu.")
            return
        if app.db.user(uid) is None:
            await message.answer("Нажмите /start")
            return
        doc = public_sections()
        if not doc["current"]["enabled"]:
            await message.answer("Разделы сейчас недоступны. Обновите меню: /menu.")
            return
        await show(message, *sections_screen(doc))

    @r.callback_query(F.data.startswith("dpage:"))
    async def section_page(cb: CallbackQuery, state: FSMContext) -> None:
        if not isinstance(cb.message, Message) or not private_chat(cb.message.chat.type, cb.message.chat.id, cb.from_user.id):
            await cb.answer("Откройте личный чат с ботом.", show_alert=True)
            return
        if await state.get_state() is not None or app.db.user(cb.from_user.id) is None:
            await cb.answer("Завершите текущую форму или откройте /menu.", show_alert=True)
            return
        doc = public_sections()
        parts = cb.data.split(":")
        if len(parts) != 3 or parts[1] != doc["revision"] or not doc["current"]["enabled"]:
            await cb.answer("Раздел изменился. Откройте его заново через меню.", show_alert=True)
            return
        if parts[2] == "back":
            await show(cb, *sections_screen(doc))
        elif parts[2] in {str(i) for i in range(design.PAGE_COUNT)} and doc["current"]["pages"][int(parts[2])]:
            page = doc["current"]["pages"][int(parts[2])]
            await show(cb, design.page_text(page), ui_ikb([ui_btn("⬅️ Разделы", f"dpage:{doc['revision']}:back")]))
        else:
            await cb.answer("Раздел недоступен.", show_alert=True)
            return
        await cb.answer()

    @r.callback_query(F.data == "chk_sub")
    async def check_sub(cb: CallbackQuery) -> None:
        sponsor_kb = await app.tgrass_gate(cb.from_user)
        if sponsor_kb is not None:
            await cb.answer("Сначала подпишитесь на спонсоров", show_alert=True)
            if cb.message:
                await cb.message.answer(TG_TEXT, reply_markup=sponsor_kb)
            return
        result = await app.gate_result(cb.bot, cb.from_user.id)
        if not result.confirmed:
            await cb.answer(result.text, show_alert=True)
            if result.allowed and cb.message:
                await enter_after_check(cb.message, cb.from_user.id, result)
            return
        await cb.answer("✅ Спасибо!")
        u = cb.from_user
        app.db.upsert_user(u.id, u.username, u.full_name, None)
        await cb.message.delete()
        await after_gate(cb.message, u.id)

    @r.callback_query(F.data.in_({TG_CHECK_CB, PF_CHECK_CB}))
    async def check_tgrass(cb: CallbackQuery) -> None:
        u = cb.from_user
        tg_kb = await app.tgrass_gate(u, force=True, callback_provider="tgrass" if cb.data == TG_CHECK_CB else "piarflow")
        if tg_kb is not None:
            await cb.answer("Проверьте доступные задания", show_alert=True)
            try:
                await cb.message.edit_reply_markup(reply_markup=tg_kb)
            except TelegramBadRequest:
                pass
            return
        await cb.answer("✅ Спасибо!")
        app.db.upsert_user(u.id, u.username, u.full_name, None)
        try:
            await cb.message.delete()
        except TelegramBadRequest:
            pass
        result = await app.gate_result(cb.bot, u.id)
        await enter_after_check(cb.message, u.id, result)

    @r.callback_query(F.data.in_({"bl_chk", "bl_tsk", "bl_ref"}))
    async def retired_sponsor(cb: CallbackQuery) -> None:
        await cb.answer("Этот раздел больше недоступен. Откройте /start.", show_alert=True)

    @r.message(Command("profile"))
    @inline_entry(r, BTN_PROFILE)
    @r.message(F.text == BTN_PROFILE)
    async def profile(message: Message) -> None:
        if message.chat.type == "private" and hasattr(app.template, "pause_forms"):
            app.template.pause_forms(app, message.from_user.id)
        await send_profile(message, app, message.from_user.id)

    # ---------- вывод ----------
    @r.message(Command("withdraw"))
    @inline_entry(r, BTN_WITHDRAW)
    @r.message(F.text == BTN_WITHDRAW)
    async def withdraw(message: Message, state: FSMContext) -> None:
        if not private_chat(message.chat.type, message.chat.id, message.from_user.id):
            return await message.answer("Откройте вывод в личном чате с ботом.")
        if await state.get_state() not in (None, Withdraw.amount.state, Withdraw.details.state):
            return await message.answer("Завершите текущий ввод или нажмите /cancel, затем /withdraw.")
        if app.info.key == "starbot":
            from child.star_withdrawals import blocked
            error = blocked(app.db, message.from_user)
            if error:
                await state.clear()
                return await message.answer(error)
        if app.info.key == "gram":
            from child.gram_game import enabled
            if not private_chat(message.chat.type, message.chat.id, message.from_user.id):
                return await message.answer("Откройте личный чат.")
            if not enabled(app, message.from_user.id):
                return await message.answer("Вывод недоступен. Проверьте подключение магазина у владельца.")
        if message.chat.type == "private" and hasattr(app.template, "pause_forms"):
            app.template.pause_forms(app, message.from_user.id)
        u = app.db.user(message.from_user.id)
        if not u:
            return
        min_w = 10000 if app.info.key == "gram" else to_minor(app.s.get("min_withdraw", 0) or 0)
        if u["balance"] < min_w or u["balance"] <= 0:
            await message.answer(
                f"💸 Минимальная сумма вывода: {fmt(min_w)} {app.currency}\nВаш баланс: {fmt(u['balance'])} {app.currency}"
            )
            return
        await state.set_state(Withdraw.amount)
        await message.answer(
            f"💸 Введите сумму вывода (от {fmt(min_w)} до {fmt(u['balance'])} {app.currency}).\n/cancel — отмена"
        )

    @r.message(Command("cancel"))
    async def cancel(message: Message, state: FSMContext) -> None:
        await state.clear()
        if message.chat.type == "private" and hasattr(app.template, "cancel_form"):
            app.template.cancel_form(app, message.from_user.id)
        uid = message.from_user.id
        markup = app.menu(uid) if private_chat(message.chat.type, message.chat.id, uid) else None
        await message.answer("Отменено.", reply_markup=markup)

    @r.message(Withdraw.amount, F.chat.type == "private", ~F.text.in_(getattr(app.template, "STATE_ESCAPE_TEXTS", ())))
    async def withdraw_amount(message: Message, state: FSMContext) -> None:
        try:
            amount = to_minor((message.text or "").replace(",", "."))
        except ValueError:
            await message.answer("Введите число.")
            return
        u = app.db.user(message.from_user.id)
        min_w = 10000 if app.info.key == "gram" else to_minor(app.s.get("min_withdraw", 0) or 0)
        if amount <= 0 or amount < min_w or amount > u["balance"]:
            await message.answer(f"Сумма должна быть от {fmt(min_w)} до {fmt(u['balance'])} {app.currency}.")
            return
        if app.info.key == "gram":
            from child.gram_game import enabled
            if not enabled(app, message.from_user.id):
                await state.clear()
                return await message.answer("Вывод отключён.")
        from child.payout_flow import start_method_choice
        if await start_method_choice(message, state, app, amount):
            return
        if app.info.key == "gram":
            await state.clear()
            return await message.answer("Магазин временно недоступен.")
        await state.update_data(amount=amount)
        await state.set_state(Withdraw.details)
        await message.answer(str(app.s.get("withdraw_details_prompt", "Укажите реквизиты для выплаты:")))

    @r.message(Withdraw.details, F.chat.type == "private", ~F.text.in_(getattr(app.template, "STATE_ESCAPE_TEXTS", ())))
    async def withdraw_details(message: Message, state: FSMContext) -> None:
        from child.withdrawals import format_unit

        details = (message.text or "").strip()
        if not details or details.startswith("/") or len(details) > 300:
            return await message.answer("Введите реквизиты текстом до 300 символов или нажмите /cancel.")
        data = await state.get_data()
        await state.clear()
        if not data.get("amount"):
            return await message.answer("Откройте вывод заново.")
        currency = app.currency
        u = message.from_user
        if app.info.key == "starbot":
            from child.star_withdrawals import recipient, submit
            if "amount" not in data:
                return await message.answer("Откройте вывод заново.")
            try:
                wid = submit(app.db, u, data["amount"], details, currency)
            except ValueError as exc:
                return await message.answer(str(exc))
            sender = recipient(u.id, u.username)
        else:
            wid = app.db.create_withdrawal(u.id, data["amount"], details, currency=currency)
            sender = f"{html.escape(u.full_name)} (<code>{u.id}</code>{', @' + u.username if u.username else ''})"
        if wid is None:
            await message.answer("Недостаточно средств.")
            return
        notice = ""
        if app.info.key == "starbot":
            from child.rs28 import queue_line
            notice = "\n" + queue_line(app.db, wid)
        await message.answer(f"✅ Заявка №{wid} отправлена владельцу бота. Выплату владелец проводит вручную; "
                             "статус заявки — в «👤 Профиль» → «📜 Мои заявки»." + notice,
                             reply_markup=app.menu(message.from_user.id))
        await safe_send(
            message.bot, app.owner_id,
            f"💸 <b>Заявка на вывод №{wid}</b>\nОт: {sender}\nСумма: {fmt(data['amount'])} {format_unit(currency)}\n"
            f"Реквизиты: <code>{html.escape(details)}</code>",
            reply_markup=wd_kb(wid),
        )

    template = getattr(getattr(app, "info", None), "key", None)
    if template in checks.SUPPORTED:
        checks.register(r, app)
    if template == "microtasks":
        from child import ads_ui
        ads_ui.register(r, app)
    return r


def wd_kb(wid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Отметить выплаченной", callback_data=f"wd:ok:{wid}"),
        InlineKeyboardButton(text="❌ Отклонить", callback_data=f"wd:no:{wid}"),
    ]])


def subscription_link(app: ChildApp) -> InlineKeyboardMarkup | None:
    username = str(app.cfg.get("creator_username") or "")
    bot_id = app.cfg.get("bot_id")
    if not USERNAME.fullmatch(username) or not isinstance(bot_id, int) or bot_id <= 0:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="🔒 Подписка на канал или группу", url=f"https://t.me/{username}?start=sub_{bot_id}"
    )]])


async def subscription_redirect(message: Message, app: ChildApp):
    markup = subscription_link(app)
    text = ("🔒 Добавьте этого бота в администраторы канала или группы. Откройте мастер в Креаторе по кнопке ниже." if markup
            else "Переход к мастеру недоступен: откройте своего бота в конструкторе.")
    await message.answer(text, reply_markup=markup)


def admin_home_text(app: ChildApp) -> str:
    row = app.db.one("SELECT (SELECT COUNT(*) FROM users) AS users, "
                     "(SELECT COUNT(*) FROM withdrawals WHERE status='pending') AS pending")
    if app.info.key == "gram":
        return app.template.dashboard(app)
    return owner_text(app.info.key, row["users"], row["pending"])


def admin_kb(app: ChildApp) -> InlineKeyboardMarkup:
    """Общие разделы, основные действия и отдельное меню шаблона."""
    buttons = [
        ui_btn("📊 Обзор", "adm:g:overview"),
        ui_btn("👥 Люди", "adm:g:people"),
        ui_btn("💰 Деньги", "adm:g:money"),
        ui_btn("🛠 Инструменты", "adm:g:tools"),
    ]
    buttons.extend([ui_btn("💸 Заявки", "adm:wd"), ui_btn("⚙️ Настройки", "adm:set")])
    buttons.extend([ui_btn(compact.LABELS[app.info.key], "adm:g:template"), ui_btn(BTN_HOME, compact.HOME)])
    return with_nav(grid(buttons, 2))



REPORTS = {"day": ("24 часа", 1), "overview": ("7 дней", 7), "month": ("30 дней", 30)}


def admin_group_kb(app: ChildApp, group: str) -> InlineKeyboardMarkup | None:
    if group == "template" or (app.info.key == "starbot" and group in compact.STAR_GROUPS):
        buttons = compact.template_buttons(app, group)
        if group == "template":
            creator, bid = app.cfg.get("creator_username"), app.cfg.get("bot_id")
            link = {"clicker": ("🎯 События", "events"), "refbot": ("🤝 Команды", "teams")}.get(app.info.key)
            if link and valid_username(creator) and type(bid) is int and bid > 0:
                buttons.append(InlineKeyboardButton(text=link[0], url=f"https://t.me/{creator}?start={link[1]}_{bid}"))
        back = "adm:main" if group == "template" else "adm:g:template"
        return with_nav(grid(buttons), back_data=back, home_data=compact.HOME)
    if group in REPORTS:
        rows = [[ui_btn(("• " if key == group else "") + label, "adm:g:" + key) for key, (label, _) in REPORTS.items()],
                [ui_btn("📊 Статистика", "adm:stats"), ui_btn("📈 Возврат", OWNER_OPEN)],
                [ui_btn("💸 Заявки", "adm:wd"), ui_btn("👤 Пользователи", "adm:users:0")]]
        rows.append([ui_btn("📜 Журнал", "adm:olog:0"), ui_btn("🛠 Инструменты", "adm:g:tools")])
        return with_nav(rows, back_data="adm:main", home_data=compact.HOME)
    if group == "people":
        buttons = [ui_btn("👤 Пользователи", "adm:users:0"), ui_btn("📜 Журнал", "adm:olog:0")]
        return with_nav([*grid(buttons, 2), [ui_btn("📈 Аудитория и возврат", OWNER_OPEN)]],
                        back_data="adm:main", home_data=compact.HOME)
    if group == "money":
        rows = [[ui_btn("💸 Заявки", "adm:wd")]]
        if app.info.key == "starbot":
            rows.append([ui_btn("⚡ Автовыплаты", "r9:admin")])
        if app.info.key in checks.SUPPORTED:
            rows.append([checks.button("🎁 Управление чеками", "home")])
        if app.info.key == "microtasks":
            rows.append([ui_btn("📢 Реклама", "ad:home"), ui_btn("Модерация", "ad:mod:0")])
            rows.append([ui_btn("Настройки рекламы", "ad:settings"), ui_btn("Кампании", "ad:all:0")])
        return with_nav(rows, back_data="adm:main", home_data=compact.HOME)
    if group == "tools":
        buttons = [
            ui_btn("⚙️ Настройки", "adm:set"),
            ui_btn("📢 Рассылка", "adm:bc"),
        ]
        if app.info.key in {"starbot", "microtasks"}:
            buttons.append(ui_btn(compact.LABELS[app.info.key], "adm:g:template"))
        else:
            buttons.extend(compact.template_buttons(app, "template"))
        creator = str(app.cfg.get("creator_username") or "")
        bot_id = app.cfg.get("bot_id")
        if valid_username(creator) and type(bot_id) is int and bot_id > 0:
            tpl = app.info.key if hasattr(app.info, "key") else ""
            if tpl == "clicker":
                buttons.append(InlineKeyboardButton(text="🎯 События", url=f"https://t.me/{creator}?start=events_{bot_id}"))
            elif tpl == "refbot":
                buttons.append(InlineKeyboardButton(text="🤝 Команды", url=f"https://t.me/{creator}?start=teams_{bot_id}"))
            buttons.append(InlineKeyboardButton(text="🎨 Оформление", url=f"https://t.me/{creator}?start=pres_{bot_id}"))
        link = subscription_link(app)
        if link:
            buttons.extend(link.inline_keyboard[0])
        return with_nav(grid(buttons, 2), back_data="adm:main", home_data=compact.HOME)
    return None


def _user_card_text(app, u) -> str:
    created = time.strftime("%Y-%m-%d", time.localtime(u["created_at"])) if u["created_at"] else "—"
    pending = app.db.scalar(
        "SELECT COUNT(*) FROM withdrawals WHERE user_id=? AND status='pending'", u["id"]
    ) or 0
    uname = f" @{html.escape(u['username'])}" if u["username"] else ""
    return screen(
        f"{html.escape(u['full_name'] or 'Пользователь')}{uname}".strip(),
        f"ID: <code>{u['id']}</code>",
        f"Баланс: {fmt(u['balance'])}",
        f"Регистрация: {created}",
        f"blocked: {'да' if u['blocked'] else 'нет'}",
        f"Заявок на вывод (ожидают): {pending}",
        details_lines=[f"Статус: {'🚫 забанен' if u['banned'] else '✅ активен'}"],
    )

def _user_card_kb(u, origin="", app=None) -> InlineKeyboardMarkup:
    extra = [[ui_btn("🌟 Баланс и активность", f"r8:user:{u['id']}")]] if app and app.info.key == "starbot" else []
    return InlineKeyboardMarkup(inline_keyboard=[*extra,
        [InlineKeyboardButton(text="✅ Разбанить" if u["banned"] else "🚫 Забанить",
                              callback_data=f"adm:ban:{u['id']}{origin}")],
        [ui_btn("⬅️ К списку", "adm:users" + (origin or ":0")), ui_btn("🏠 Панель", "adm:main")],
    ])

def build_admin_router(app: ChildApp) -> Router:
    r = Router(name="owner-admin")
    from child.withdrawals import LiveOwnerFilter
    r.message.filter(LiveOwnerFilter(app))
    r.callback_query.filter(LiveOwnerFilter(app))
    r.message.filter(F.chat.type == "private")
    r.callback_query.filter(F.message.chat.type == "private")

    @r.message(Command("admin"))
    @inline_entry(r, BTN_ADMIN, allow_active=True)
    @r.message(F.text == BTN_ADMIN)
    async def admin(message: Message, state: FSMContext) -> None:
        if not private_chat(message.chat.type, message.chat.id, message.from_user.id):
            return
        await state.clear()
        if message.chat.type == "private" and hasattr(app.template, "pause_forms"):
            app.template.pause_forms(app, message.from_user.id)
        await show(message, admin_home_text(app), admin_kb(app))

    @r.callback_query(F.data == "adm:stats")
    async def stats(cb: CallbackQuery) -> None:
        from child.withdrawals import format_unit
        s = app.db.stats()
        paid = app.db.paid_by_unit()
        lines = [f"• {fmt(total)} {format_unit(unit)}" for unit, _, total in paid]
        disclaimer = (
            "Суммы — по единице, сохранённой в каждой заявке; "
            "это ручные отметки, не подтверждение перевода."
        )
        text = screen(
            "Статистика",
            f"👥 Пользователей: {s['users']}",
            f"🆕 Сегодня (с 00:00 по времени сервера): {s['today']}",
            f"🚫 Недоступны для рассылки: {s['blocked']}",
            f"⏳ Заявок на вывод: {s['pending']}",
            f"✅ Отмечено выплаченными: {sum(n for _, n, _ in paid)}",
            details_lines=(lines + [disclaimer]) if lines else [disclaimer],
            expandable=True,
        )
        if hasattr(app.template, "admin_stats_extra"):
            text += "\n" + app.template.admin_stats_extra(app)
        kb = ui_ikb([ui_btn("← Обзор", "adm:g:overview"), ui_btn("🏠 Панель", "adm:main")])
        await show(cb, text, kb)
        await cb.answer()

    @r.callback_query(F.data == "adm:main")
    async def admin_main(cb: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        if not isinstance(cb.message, Message) or not private_chat(cb.message.chat.type, cb.message.chat.id, cb.from_user.id):
            await cb.answer("Откройте личный чат с ботом.", show_alert=True)
            return
        await show(cb, admin_home_text(app), admin_kb(app))
        await cb.answer()

    @r.callback_query(F.data.startswith("adm:g:"))
    async def admin_group(cb: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        key = cb.data[6:]
        kb = admin_group_kb(app, key)
        if kb is None:
            await cb.answer("Раздел устарел", show_alert=True)
            return
        titles = {"overview": "Обзор", "people": "Люди", "money": "Деньги", "tools": "Инструменты"}
        if key == "template" or key in compact.STAR_GROUPS:
            title = compact.LABELS[app.info.key] if key == "template" else compact.STAR_GROUPS[key][0]
            text = screen("Панель владельца · " + title, "Выберите действие.")
        elif key in REPORTS:
            label, days = REPORTS[key]
            text = screen(f"📊 Обзор · последние {label}", period_summary(app.db, days, int(time.time())))
        elif key == "money":
            row = app.db.one("SELECT COUNT(*) AS n, MIN(created_at) AS oldest FROM withdrawals WHERE status='pending'")
            note = "Все заявки рассмотрены."
            if row["n"]:
                minutes = max(0, int(time.time()) - row["oldest"]) // 60
                note = f"В ожидании: <b>{row['n']}</b>\nСамая ранняя заявка ждёт {minutes // 60} ч {minutes % 60} мин."
            if app.info.key in checks.SUPPORTED:
                note += "\nЧеки · " + ("включены" if checks.enabled(app.db) else "приостановлены")
            if app.info.key == "microtasks":
                from child import ads
                waiting = app.db.scalar("SELECT count(*) FROM ad_campaigns WHERE status='review'")
                note += "\nРеклама · " + ("открыта" if ads.enabled(app.db) else "на паузе") + f" · на модерации {waiting}"
            text = screen("💰 Деньги · вывод средств", note)
        elif key == "people":
            text = screen("👥 Люди", "Найдите пользователя, проверьте историю действий или оцените возврат аудитории.")
        else:
            text = screen(f"🛠 {titles[key]}", "Настройте бота, обновите оформление или подготовьте рассылку.")
        await show(cb, text, kb)
        await cb.answer()

    @r.callback_query(F.data.startswith("adm:users:"))
    async def users_list(cb: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        parts = cb.data.split(":")
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        flt = parts[3] if len(parts) > 3 and parts[3] in {"all", "banned", "blocked"} else "all"
        PAGE = 8
        where = ""
        if flt == "banned":
            where = "WHERE banned=1"
        elif flt == "blocked":
            where = "WHERE blocked=1"
        total = app.db.scalar(f"SELECT COUNT(*) FROM users {where}") or 0
        pages = max(1, -(-total // PAGE))
        page = max(0, min(page, pages - 1))
        rows = app.db.all(
            f"SELECT id, username, full_name, balance, banned, blocked, created_at FROM users {where} "
            "ORDER BY id DESC LIMIT ? OFFSET ?",
            PAGE, page * PAGE,
        )
        label = {"all": "все", "banned": "забаненные", "blocked": "blocked"}[flt]
        lines = [f"👤 <b>Пользователи</b> · {label} · стр. {page + 1}/{pages} · всего {total}"]
        kb_rows = []
        for r in rows:
            mark = "🚫" if r["banned"] else ("⛔" if r["blocked"] else "✅")
            name = (r["username"] and f"@{r['username']}") or (r["full_name"] or str(r["id"]))
            kb_rows.append([InlineKeyboardButton(text=f"{mark} {name[:22]}", callback_data=f"adm:u:{r['id']}:{page}:{flt}")])
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"adm:users:{page - 1}:{flt}"))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"adm:users:{page + 1}:{flt}"))
        if nav:
            kb_rows.append(nav)
        kb_rows.append([
            InlineKeyboardButton(text="все", callback_data="adm:users:0:all"),
            InlineKeyboardButton(text="бан", callback_data="adm:users:0:banned"),
            InlineKeyboardButton(text="blocked", callback_data="adm:users:0:blocked"),
        ])
        kb_rows.append([InlineKeyboardButton(text="🔎 Поиск", callback_data="adm:usearch")])
        kb_rows.append([ui_btn("← Люди", "adm:g:people"), ui_btn("🏠 Панель", "adm:main")])
        await show(cb, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows))
        await cb.answer()

    @r.callback_query(F.data == "adm:usearch")
    async def user_search_start(cb: CallbackQuery, state: FSMContext) -> None:
        await state.set_state(AdminStates.user_lookup)
        await cb.message.edit_text("🔎 Пришлите ID или @username:", reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data="adm:users:0")]]))
        await cb.answer()

    @r.message(AdminStates.user_lookup, F.text)
    async def user_search(message: Message, state: FSMContext) -> None:
        raw = message.text.strip().lstrip("@")
        rows = app.db.user_list(limit=5, search=raw)
        if not rows:
            await message.answer("Не найдено. Попробуйте ещё или /cancel.")
            return
        await state.clear()
        if len(rows) == 1:
            u = rows[0]
            await message.answer(_user_card_text(app, u), reply_markup=_user_card_kb(u, app=app))
            return
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"ID {r['id']}", callback_data=f"adm:u:{r['id']}")] for r in rows
        ] + [[InlineKeyboardButton(text="⬅️ К списку", callback_data="adm:users:0")]])
        await message.answer("Найдено несколько:", reply_markup=kb)

    @r.callback_query(F.data.startswith("adm:u:"))
    async def user_open(cb: CallbackQuery) -> None:
        parts = cb.data.split(":")
        raw = parts[2]
        origin = ""
        if len(parts) == 5 and parts[3].isdigit() and len(parts[3]) <= 8 and parts[4] in {"all", "blocked", "banned"}:
            origin = f":{parts[3]}:{parts[4]}"
        if not raw.isdigit():
            await cb.answer("Кнопка устарела", show_alert=True)
            return
        u = app.db.one("SELECT * FROM users WHERE id=?", int(raw))
        if not u:
            await cb.answer("Не найден", show_alert=True)
            return
        await show(cb, _user_card_text(app, u), _user_card_kb(u, origin, app))
        await cb.answer()

    @r.callback_query(F.data.startswith("adm:ban:"))
    async def user_ban(cb: CallbackQuery) -> None:
        parts = cb.data.split(":")
        raw = parts[2]
        origin = ""
        if len(parts) == 5 and parts[3].isdigit() and len(parts[3]) <= 8 and parts[4] in {"all", "blocked", "banned"}:
            origin = f":{parts[3]}:{parts[4]}"
        if not raw.isdigit():
            await cb.answer("Кнопка устарела", show_alert=True)
            return
        uid = int(raw)
        if uid == app.owner_id:
            await cb.answer("Нельзя забанить владельца", show_alert=True)
            return
        u = app.db.one("SELECT banned FROM users WHERE id=?", uid)
        if not u:
            await cb.answer("Не найден", show_alert=True)
            return
        new_banned = not bool(u["banned"])
        app.db.set_banned(uid, new_banned)
        app.db.log_owner(app.owner_id, "ban" if new_banned else "unban",
                         target=str(uid), detail="banned" if new_banned else "unbanned")
        u = app.db.one("SELECT * FROM users WHERE id=?", uid)
        await show(cb, _user_card_text(app, u), _user_card_kb(u, origin, app))
        await cb.answer()


    @r.callback_query(F.data.startswith("adm:olog:"))
    async def owner_log(cb: CallbackQuery) -> None:
        parts = cb.data.split(":")
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        PAGE = 8
        total = app.db.owner_actions_count()
        pages = max(1, -(-total // PAGE))
        page = max(0, min(page, pages - 1))
        rows = app.db.owner_actions(limit=PAGE, offset=page * PAGE)
        lines = [f"📜 <b>Журнал действий</b> · стр. {page + 1}/{pages} · всего {total}"]
        for r in rows:
            when = time.strftime("%m-%d %H:%M", time.localtime(r["created_at"]))
            detail = html.escape((r['detail'] or '')[:40])
            lines.append(f"{when} · {html.escape(r['action'])} · {html.escape(r['target'] or '')} · {detail}")
        if not rows:
            lines.append("Пусто")
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"adm:olog:{page - 1}"))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"adm:olog:{page + 1}"))
        kb = InlineKeyboardMarkup(inline_keyboard=(
            ([nav] if nav else []) + [[ui_btn("← Люди", "adm:g:people"), ui_btn("🏠 Панель", "adm:main")]]
        ))
        await cb.message.edit_text("\n".join(lines), reply_markup=kb)
        await cb.answer()

    @r.callback_query(F.data == "adm:bc")
    async def bc_start(cb: CallbackQuery, state: FSMContext) -> None:
        if hasattr(app.template, "pause_forms"):
            app.template.pause_forms(app, cb.from_user.id)
        await state.set_state(AdminStates.broadcast)
        await cb.message.answer("📢 Пришлите сообщение для рассылки (текст, фото, видео). /cancel — отмена")
        await cb.answer()

    @r.message(AdminStates.broadcast, F.text != "/cancel", ~F.text.in_(getattr(app.template, "STATE_ESCAPE_TEXTS", ())))
    async def bc_preview(message: Message, state: FSMContext) -> None:
        ids = app.db.active_ids()
        await state.update_data(bc_chat=message.chat.id, bc_msg=message.message_id, bc_n=len(ids))
        await message.answer(
            f"👁 Предпросмотр. Отправить {len(ids)} пользователям?",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=f"✅ Отправить {len(ids)}", callback_data="adm:bcgo")],
                [InlineKeyboardButton(text="❌ Отмена", callback_data="adm:main")],
            ]),
        )

    @r.message(AdminStates.broadcast, F.photo | F.video | F.document | F.animation | F.audio | F.voice)
    async def bc_media_preview(message: Message, state: FSMContext) -> None:
        await bc_preview(message, state)

    @r.callback_query(F.data == "adm:bcgo")
    async def bc_send(cb: CallbackQuery, state: FSMContext) -> None:
        data = await state.get_data()
        await state.clear()
        chat_id = data.get("bc_chat")
        msg_id = data.get("bc_msg")
        if not chat_id or not msg_id:
            await cb.answer("Сначала пришлите сообщение", show_alert=True)
            return
        ids = app.db.active_ids()
        await cb.message.edit_text(f"🚀 Рассылка запущена на {len(ids)} пользователей.")
        await cb.answer()

        async def run() -> None:
            ok = fail = 0
            for uid in ids:
                try:
                    await cb.bot.copy_message(uid, chat_id, msg_id)
                    ok += 1
                except TelegramRetryAfter as e:
                    await asyncio.sleep(e.retry_after)
                except TelegramForbiddenError:
                    app.db.mark_blocked(uid)
                    fail += 1
                except Exception:  # noqa: BLE001
                    fail += 1
                await asyncio.sleep(0.05)
            await safe_send(cb.bot, app.owner_id, f"✅ Рассылка завершена: доставлено {ok}, ошибок {fail}.")

        asyncio.create_task(run())

    def editable():
        return [st for st in app.info.settings if st.key not in {"required_channel", "channel_url"}]

    @r.callback_query(F.data == "adm:set")
    @r.callback_query(F.data.regexp(r"^adm:set:[0-9]{1,4}$"))
    @r.callback_query(F.data.regexp(r"^adm:cfg:[a-z]+:[0-9]{1,4}$"))
    async def settings(cb: CallbackQuery, state: FSMContext) -> None:
        items = editable()
        if cb.data == "adm:set":
            await state.clear()
            await show(cb, *compact.settings_menu(items, subscription_link(app)))
            await cb.answer()
            return
        prefix, index = cb.data.rsplit(":", 1)
        title = "Все параметры"
        if prefix.startswith("adm:cfg:"):
            group = prefix.split(":")[-1]
            items = [st for st in items if compact.category(st.key) == group]
            if not items:
                return await cb.answer("Откройте настройки заново.", show_alert=True)
            title = compact.SETTING_GROUPS[group][0]
        await state.clear()
        pages = max(1, (len(items) + 5)//6)
        page = min(int(index), pages-1)
        rows = []
        lines = [f"⚙️ <b>Настройки · {title}</b>" + (f" · {page+1}/{pages}" if pages > 1 else "")]
        for st in items[page*6:page*6+6]:
            value = plain(st.show(app.s.get(st.key)), 380)
            lines.append(f"• {st.label}: <code>{value}</code>")
            rows.append([ui_btn(st.label, f"set:{st.key}")])
        nav = []
        if page:
            nav.append(ui_btn("← Ранее", f"{prefix}:{page-1}"))
        if page+1 < pages:
            nav.append(ui_btn("Далее →", f"{prefix}:{page+1}"))
        if nav:
            rows.append(nav)
        rows.append([ui_btn("← Настройки", "adm:set"), ui_btn("🏠 Панель", "adm:main")])
        await show(cb, "\n".join(lines), ui_ikb(*rows))
        await cb.answer()

    def cancel_setting(key):
        return ui_ikb([ui_btn("Отмена", compact.destination(editable(), key)), ui_btn("В панель", "adm:main")])

    @r.callback_query(F.data.startswith("set:"))
    async def setting_pick(cb: CallbackQuery, state: FSMContext) -> None:
        if hasattr(app.template, "pause_forms"):
            app.template.pause_forms(app, cb.from_user.id)
        key = cb.data.split(":", 1)[1]
        if key in {"required_channel", "channel_url"}:
            await state.clear()
            await subscription_redirect(cb.message, app)
            await cb.answer()
            return
        st = app.info.setting(key)
        if not st:
            await cb.answer()
            return
        await state.set_state(AdminStates.setting)
        await state.update_data(key=key)
        hint = " (@канал или ID; «-» чтобы убрать)" if st.kind == "channel" else ""
        await cb.message.answer(f"Введите новое значение для «{st.label}»{hint}. /cancel — отмена",
                                    reply_markup=cancel_setting(key))
        await cb.answer()

    @r.message(AdminStates.setting, F.text != "/cancel", ~F.text.in_(getattr(app.template, "STATE_ESCAPE_TEXTS", ())))
    async def setting_save(message: Message, state: FSMContext) -> None:
        key = (await state.get_data()).get("key")
        if key in {"required_channel", "channel_url"}:
            await state.clear()
            await subscription_redirect(message, app)
            return
        st = app.info.setting(key or "")
        try:
            value = st.parse(message.text or "")
        except (ValueError, AttributeError):
            await message.answer("❌ Неверное значение, попробуйте ещё раз.", reply_markup=cancel_setting(key))
            return
        await state.clear()
        app.set(st.key, value)
        try:
            app.db.log_owner(app.owner_id, "setting", target=st.key, detail="updated")
        except Exception:  # noqa: BLE001
            pass
        dest = compact.destination(editable(), key)
        tg = app.info.key == "microtasks" and key in {"tgrass_task_budget", "tgrass_task_reward"}
        await message.answer(
            f"✅ «{st.label}» сохранено.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [ui_btn("← TGrass", "mt:source") if tg else ui_btn("⬅️ К настройкам", dest)],
                [InlineKeyboardButton(text="⬅️ В панель", callback_data="adm:main")],
            ]),
        )

    return r


STALE_CLAIMS_EVERY = 600


async def stale_claims_loop(app: ChildApp, every: float = STALE_CLAIMS_EVERY) -> None:
    """Periodically apply the same auto-reject rule as the owner queue."""
    if app.info.key != "microtasks":
        return
    log = logging.getLogger("child.microtasks")
    while True:
        try:
            try:
                hours = int(app.s.get("auto_reject_hours") or 48)
            except (TypeError, ValueError):
                hours = 48
            n = app.db.reject_stale_micro_submissions(hours)
            if n:
                log.info("auto-rejected stale submissions count=%s", n)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("auto-reject failed")
        await asyncio.sleep(every)


def start_maintenance_tasks(app: ChildApp, *, every: float = STALE_CLAIMS_EVERY, bot: Bot | None = None) -> list[asyncio.Task]:
    tasks: list[asyncio.Task] = []
    if app.info.key == "microtasks":
        tasks.append(asyncio.create_task(stale_claims_loop(app, every=every), name="stale-micro-submissions"))
    if bot is not None and app.retention.available:
        tasks.append(asyncio.create_task(app.retention.loop(lambda uid: send_reminder(bot, uid)), name="opt-in-reminders"))
    app._maintenance_tasks = tasks
    return tasks


async def stop_maintenance_tasks(app: ChildApp) -> None:
    tasks = getattr(app, "_maintenance_tasks", [])
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    app._maintenance_tasks = []
