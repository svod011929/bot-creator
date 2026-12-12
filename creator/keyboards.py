"""Клавиатуры конструктора."""
from __future__ import annotations

from aiogram.enums import ButtonStyle
from aiogram.types import (
    InlineKeyboardButton as B,
)
from aiogram.types import (
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

BTN_HOME = "🏠 Главная"
BTN_CREATE = "🔨 Создать бота"
BTN_MY = "🤖 Мои боты"
BTN_CABINET = "💼 Мой кабинет"
BTN_PARTNERS = "👥 Партнёры"
BTN_RESALE = "🛒 Перепродажа"
BTN_INFO = "📰 Информация"
BTN_ADMIN = "🛠 Админ-панель"  # shown to configured admins and active delegated staff; rights re-checked server-side
BTN_CONTENT = "📚 Контент ботов"
MENU_BUTTONS = {BTN_HOME, BTN_CREATE, BTN_MY, BTN_CABINET, BTN_PARTNERS, BTN_RESALE, BTN_INFO}

STATUS_ICON = {"running": "🟢", "restarting": "🟡", "error": "⚠️"}
STATUS_TEXT = {"running": "🟢 Запущен", "restarting": "🟡 Перезапускается", "error": "⚠️ Ошибка",
               "stopped": "🔴 Остановлен"}


def main_kb(admin: bool = False) -> ReplyKeyboardMarkup:
    rows = [[BTN_CREATE, BTN_MY], [BTN_CABINET, BTN_PARTNERS], [BTN_RESALE, BTN_INFO], [BTN_HOME]]
    if admin:
        rows.append([BTN_ADMIN])
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=t) for t in r] for r in rows],
        resize_keyboard=True, input_field_placeholder="Выберите раздел или команду",
    )


def ikb(*rows: list[B]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[list(r) for r in rows if r])


def btn(text: str, data: str, style: ButtonStyle | None = None) -> B:
    """Кнопка с опциональным стилем (цвет) для лучшей визуальной иерархии."""
    kw = {"text": text, "callback_data": data}
    if style is not None:
        kw["style"] = style
    return B(**kw)


def workspace_kb(has_bots: bool) -> InlineKeyboardMarkup:
    primary = (btn("🤖 Мои боты", "home:bots", ButtonStyle.PRIMARY) if has_bots
               else btn("✨ Создать первого бота", "home:create", ButtonStyle.SUCCESS))
    secondary = (btn("➕ Создать бота", "home:create") if has_bots else btn("🤖 Мои боты", "home:bots"))
    return ikb([primary], [secondary, btn("💼 Кабинет", "home:cabinet")],
               [btn("👥 Партнёры", "home:partners"), btn("🛒 Перепродажа", "home:market")],
               [btn("❓ Информация и помощь", "home:info")])


def url_btn(text: str, url: str) -> B:
    return B(text=text, url=url)


def status_icon(status: str) -> str:
    return STATUS_ICON.get(status, "🔴")


def cancel_kb(back: str = "cancel") -> InlineKeyboardMarkup:
    return ikb([btn("❌ Отмена", back)])


def bot_card_kb(b, for_sale: bool, tgrass: bool = False, webhooks: bool = False) -> InlineKeyboardMarkup:
    """Компактная карточка: группы 2-го уровня вместо плоской стены кнопок.
    Основные группы — primary, опасные — danger."""
    i = b["id"]

    # Основные входы (уровень 1) — максимум ~6 рядов, цветные для иерархии
    rows = [
        [btn("⚙️ Управление", f"b:{i}:g:manage", ButtonStyle.PRIMARY),
         btn("💳 Хостинг и VIP", f"b:{i}:g:hosting", ButtonStyle.PRIMARY)],
        [btn("🎨 Оформление и контент", f"b:{i}:g:content", ButtonStyle.PRIMARY),
         btn("💰 Заработок", f"b:{i}:g:earn", ButtonStyle.PRIMARY)],
        [btn("📊 Статистика", f"bst:{i}"),
         btn("📋 Первый запуск", f"setup:{i}:{b['template']}:ready")],
        [btn("⚙️ Настройки", f"b:{i}:set"),
         btn("🚫 С продажи", f"b:{i}:unsell") if for_sale else btn("🛒 Продать", f"b:{i}:sell")],
    ]
    # Опасные действия отдельно, одна строка
    rows.append([btn("🔁 Передать", f"b:{i}:transfer"), btn("🗑 Удалить", f"b:{i}:del", ButtonStyle.DANGER)])
    rows.append([btn("⬅️ Назад", "mybots")])
    return ikb(*rows)


def bot_card_group_kb(b, group: str, for_sale: bool, tgrass: bool = False, webhooks: bool = False) -> InlineKeyboardMarkup | None:
    """Подменю карточки бота. Возвращает None для неизвестной группы."""
    i = b["id"]
    running = b["desired"] and b["status"] in ("running", "restarting")
    from creator.content import callback
    from creator.engagement import request as activity_request
    from creator.presentation import callback as presentation_callback

    if group == "manage":
        rows = [
            [btn("⏹ Остановить", f"b:{i}:stop", ButtonStyle.DANGER) if running
             else btn("▶️ Запустить", f"b:{i}:start", ButtonStyle.SUCCESS)],
        ]
        if running:
            rows.append([btn("🔄 Перезапустить", f"b:{i}:restart", ButtonStyle.PRIMARY)])
        rows.append([btn("💡 Подсказки", f"b:{i}:tips")])
        rows.append([btn("⬅️ К карточке", f"b:{i}:open")])
        return ikb(*rows)

    if group == "hosting":
        rows = [
            [btn("💳 Хостинг", f"b:{i}:host", ButtonStyle.PRIMARY), btn("👑 VIP", f"b:{i}:vip", ButtonStyle.PRIMARY)],
            [btn("⬅️ К карточке", f"b:{i}:open")],
        ]
        return ikb(*rows)

    if group == "content":
        rows = [
            [btn("🎨 Оформление", presentation_callback(i, "home"), ButtonStyle.PRIMARY),
             btn("📈 Активность", activity_request(i), ButtonStyle.PRIMARY)],
        ]
        rows.append([btn("🧩 Конструктор меню · 5A", f"dsg:{i}:open", ButtonStyle.PRIMARY)])
        if b["template"] in {"refbot", "starbot", "clicker"}:
            rows.append([btn("📚 Контент", callback(b, "home"))])
        rows.append([btn("⬅️ К карточке", f"b:{i}:open")])
        return ikb(*rows)

    if group == "earn":
        rows = [
            [btn("📢 Заработок на рассылках", f"b:{i}:mgram", ButtonStyle.PRIMARY)],
            [btn("🚀 Boostly", f"b:{i}:bl", ButtonStyle.PRIMARY)],
        ]
        if b["template"] in {"clicker", "refbot", "microtasks"}:
            rows.append([btn("💳 LavePay выплаты", f"olp:{i}")])
        elif b["template"] == "digishop":
            rows.append([btn("💳 LavePay оплата", f"olp:{i}")])
        if tgrass:
            rows.append([btn("💸 Доп заработок", f"b:{i}:tg")])
        if webhooks:
            rows.append([btn("🔗 Вебхуки", f"b:{i}:wh")])
        rows.append([btn("⬅️ К карточке", f"b:{i}:open")])
        return ikb(*rows)

    return None
