"""Клавиатуры конструктора."""
from __future__ import annotations

from aiogram.enums import ButtonStyle
from aiogram.types import (
    InlineKeyboardButton as B,
)
from aiogram.types import (
    InlineKeyboardMarkup,
    WebAppInfo,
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


def main_kb(admin: bool = False) -> InlineKeyboardMarkup:
    return workspace_kb(True, admin=admin)


def ikb(*rows: list[B]) -> InlineKeyboardMarkup:
    from creator.menu_history import contextual
    return InlineKeyboardMarkup(inline_keyboard=contextual([list(r) for r in rows if r]))


def btn(text: str, data: str, style: ButtonStyle | None = None) -> B:
    """Кнопка с опциональным стилем (цвет) для лучшей визуальной иерархии."""
    kw = {"text": text, "callback_data": data}
    if style is not None:
        kw["style"] = style
    return B(**kw)


def miniapp_btn(url: str, *, admin: bool = False) -> B:
    return B(text="🌐 Веб-админка" if admin else "🌐 Веб-кабинет",
             web_app=WebAppInfo(url=url + "?section=admin" if admin else url), style=ButtonStyle.PRIMARY)


def workspace_kb(has_bots: bool, web_url: str = "", *, admin: bool = False, quick=(),
                 show_github: bool = True) -> InlineKeyboardMarkup:
    if has_bots:
        rows = [[btn("🤖 Мои боты", "home:bots", ButtonStyle.PRIMARY)],
                [btn("➕ Создать бота", "home:create"), btn("💼 Кабинет", "home:cabinet")],
                [btn("📣 Реклама и заработок", "ad:home"), btn("Ещё ⋯", "hub:more")]]
    else:
        rows = [[btn("✨ Создать первого бота", "home:create", ButtonStyle.SUCCESS)],
                [btn("🛒 Готовые боты", "home:market"), btn("💼 Кабинет", "home:cabinet")],
                [btn("❓ Помощь", "info:help"), btn("Ещё ⋯", "hub:more")]]
    if show_github:
        rows.append([btn("Хочу такой же Креатор", "home:github")])
    visible = {b.callback_data for row in rows for b in row}
    visible.add("home:github")  # Never reinsert a hidden project link through shortcuts.
    extra = [b for b in quick if b.callback_data not in visible]
    rows.extend(extra[i:i + 2] for i in range(0, len(extra), 2))
    if admin:
        rows.append([btn(BTN_ADMIN, "a:main")])
    return ikb(*rows)


def url_btn(text: str, url: str) -> B:
    return B(text=text, url=url)


def status_icon(status: str) -> str:
    return STATUS_ICON.get(status, "🔴")


def cancel_kb(back: str = "cancel") -> InlineKeyboardMarkup:
    return ikb([btn("❌ Отмена", back)])


def bot_card_kb(b, for_sale: bool, tgrass: bool = False, webhooks: bool = False, *, pinned=False) -> InlineKeyboardMarkup:
    i = b["id"]
    pin = btn("Открепить", f"hub:unpin:{i}") if pinned else btn("📌 Закрепить", f"hub:pin:{i}")
    return ikb([btn("⚙️ Настроить", f"b:{i}:set", ButtonStyle.PRIMARY), btn("📊 Статистика", f"bst:{i}")],
               [btn("💰 Заработок", f"b:{i}:g:earn"), btn("💳 Хостинг и VIP", f"b:{i}:g:hosting")],
               [btn("▶️ Управление", f"b:{i}:g:manage"), pin],
               [btn("← К списку", "mybots"), btn(BTN_HOME, "home:main")])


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
        from creator.bot_setup import bot_url
        if "username" in b.keys() and (url := bot_url(b)):
            rows.append([url_btn("Открыть бота", url)])
        rows.append([btn("📋 Первый запуск", f"setup:{i}:{b['template']}:ready"), btn("💡 Подсказки", f"b:{i}:tips")])
        rows.append([btn("Права и продажа", f"hub:rights:{i}")])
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
        rows.append([btn("🧩 Меню и кнопки", f"dsg:{i}:open", ButtonStyle.PRIMARY)])
        if b["template"] in {"refbot", "clicker"}:
            rows.append([btn("📚 Контент", callback(b, "home"))])
        rows.append([btn("⬅️ К карточке", f"b:{i}:open")])
        return ikb(*rows)

    if group == "earn":
        rows = [
            [btn("📢 Заработок на рассылках", f"b:{i}:mgram", ButtonStyle.PRIMARY)],
        ]
        if b["template"] in {"clicker", "refbot", "gram", "microtasks"}:
            rows.append([btn("💳 LavePay выплаты", f"olp:{i}")])
        elif b["template"] == "digishop":
            rows.append([btn("💳 LavePay оплата", f"olp:{i}")])
        if b["template"] == "starbot":
            rows.append([btn("⚡ Автовыплаты", f"c29:{i}:home")])
        rows.append([btn("📊 Доход бота", f"mon:bot:{i}:30"), btn("🌐 Рекламная сеть", "net:home")])
        if tgrass:
            rows.append([btn("💸 Доп заработок", f"b:{i}:tg")])
        if webhooks:
            rows.append([btn("🔗 Вебхуки", f"b:{i}:wh")])
        rows.append([btn("⬅️ К карточке", f"b:{i}:open")])
        return ikb(*rows)

    return None


def pager(page, pages, destination):
    if pages <= 1:
        return []
    row = []
    if page > 1:
        row.append(btn("⏮ 1", destination(0)))
    if page:
        row.append(btn("⬅️", destination(page - 1)))
    row.append(btn(f"{page+1}/{pages}", "a:page_info"))
    if page + 1 < pages:
        row.append(btn("➡️", destination(page + 1)))
    if page + 2 < pages:
        row.append(btn(f"{pages} ⏭", destination(pages - 1)))
    return row
