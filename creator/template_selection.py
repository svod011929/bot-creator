"""Read-only presentation for the existing template selection and token instruction."""
from __future__ import annotations

import html
import re

from child import templates
from creator.keyboards import btn, ikb, url_btn
from creator.money import rub
from creator.services import Ctx
from creator.workspace import CATALOG_PITCH, catalog_copy

CONDITIONS_UNAVAILABLE = "Условия временно недоступны. Откройте выбор шаблона позже."
DEMO_BOTS = {
    "clicker": "DDDClickerBot",
    "refbot": "DDDReferallBot",
    "starbot": "DDDFreeStarsBot",
    "microtasks": "DDDMicroTasksBot",
    "digishop": "DDDShopBot",
}
DESCRIPTIONS = {
    "gram": ("Восемь игр на очки GRAM, дуэли в группах, кланы, рейтинг и ежедневные бонусы. "
             "Владелец задаёт лимиты и выпускает промокоды. Очки не выводятся. "
             "Отдельный кошелёк GRAM работает через LavePay при допуске."),
    "clicker": (
        "Кликер с экспедициями, миссиями, навыками, коллекцией, событиями и рейтингом игрового опыта.\n"
        "Меню: «Приключение», «События», «Кликать», «Улучшения», «Топ», «Пригласить».\n"
        "Баланс по умолчанию — монеты; отдельный XP используется для развития игры и не выводится."
    ),
    "refbot": (
        "Клуб с кампаниями, заданиями, целями и подтверждёнными приглашениями.\n"
        "Меню: «Клуб», «Команды», «Пригласить друзей», «Топ рефоводов», «О боте».\n"
        "Баланс по умолчанию — рубли; клубные баллы отражают участие и не выводятся."
    ),
    "starbot": (
        "RefStars · приглашения, задания, бонусы, промокоды и рейтинг друзей за день, неделю и месяц.\n"
        "Владелец управляет кликером и вручную обрабатывает заявки на подарки. "
        "Бусты за Telegram Stars, дуэли, лотерея и UTM-метки."
    ),
    "microtasks": (
        "Задания с проверкой: владелец создаёт задания, пользователи выполняют и получают награду после одобрения.\n"
        "Меню: «Задания», «Мои задания», «Топ», «Пригласить».\n"
        "Поддерживаются ручная и автоматическая проверка, несколько типов доказательств и очередь заявок."
    ),
    "digishop": (
        "Магазин цифровых товаров с оплатой через LavePay в магазин владельца.\n"
        "Меню: «Каталог», «Мои покупки».\n"
        "Товар это текст (ключ, ссылка, код доступа), он приходит покупателю после подтверждённой оплаты. "
        "Файлы не продаются."
    ),
}
TOKEN_INSTRUCTION = (
    "📝 <b>Как получить токен:</b>\n"
    "1. Откройте @BotFather и отправьте /newbot\n"
    "2. Придумайте имя и username бота\n"
    "3. Скопируйте токен вида <code>123456789:AA...</code> и пришлите сюда\n\n"
    "⚠️ Токен — это ключ от бота, отправляйте его только в личный чат конструктора."
)


def _nonnegative(value: int) -> int:
    if value < 0:
        raise ValueError("Invalid display conditions")
    return value


def _hosting_text(ctx: Ctx) -> str:
    days = _nonnegative(ctx.price("START_HOSTING_DAYS"))
    daily = _nonnegative(ctx.price("HOSTING_DAY_PRICE"))
    lines = []
    if days > 0:
        lines.append(f"В стоимость включён хостинг на {html.escape(str(days))} дн.")
    lines.append(
        f"Хостинг: {html.escape(rub(daily))}/сутки" if daily > 0 else
        "По текущему тарифу ежесуточная плата за хостинг не взимается"
    )
    return "\n".join(lines)


def _bounded(text: str) -> str:
    # Only these fixed tags are emitted; dynamic markup is escaped before insertion.
    visible = html.unescape(re.sub(r"</?(?:b|code|blockquote(?: expandable)?)>", "", text))
    if len(visible.encode("utf-16-le")) // 2 > 4096:
        raise ValueError("Display conditions too long")
    return text


def comparison_text(ctx: Ctx, uid: int | None = None) -> str:
    offers = [(key, templates.info(key).title, _nonnegative(ctx.template_price(key)))
              for key in CATALOG_PITCH if ctx.template_on_sale(key, uid)]
    return _bounded(catalog_copy(offers, _hosting_text(ctx) if offers else ""))


def detail_text(ctx: Ctx, key: str) -> str:
    t = templates.info(key)
    price = _nonnegative(ctx.template_price(key))
    demo = ""
    if DEMO_BOTS.get(key):
        demo = (
            f"👀 Демо: @{DEMO_BOTS[key]}\n"
            "Посмотрите готовый пример перед созданием своего бота.\n\n"
        )
    return _bounded(
        f"{html.escape(t.emoji)} <b>{html.escape(t.title)}</b>\nШаг 2/3 · Подключите бота\n\n"
        f"{html.escape(t.description)}\n\n"
        f"{demo}"
        f"💰 Стоимость: <b>{html.escape(rub(price))}</b>\n{_hosting_text(ctx)}\n\n"
        f"<blockquote expandable>{html.escape(DESCRIPTIONS[key])}</blockquote>\n\n{TOKEN_INSTRUCTION}"
    )


def detail_kb(key: str):
    rows = []
    if DEMO_BOTS.get(key):
        rows.append([url_btn("👀 Открыть демо", "https://t.me/" + DEMO_BOTS[key])])
    rows.append([url_btn("🤖 Открыть BotFather", "https://t.me/BotFather")])
    rows.append([btn("⬅️ К шаблонам", "create")])
    return ikb(*rows)
