"""Read-only, secret-free presentation for the owner's workspace and order summary."""
from __future__ import annotations

import html
import re
import sqlite3
from dataclasses import dataclass

from creator.db import DB
from creator.money import rub
from creator.withdrawals import Available

PUBLIC_WELCOME = "👋 Конструктор Telegram-ботов. Для работы откройте личный чат и отправьте /start."
HOME_UNAVAILABLE = "Главная временно недоступна. Выберите раздел в меню или попробуйте позже."
CABINET_UNAVAILABLE = "Кабинет временно недоступен. Попробуйте позже."

# The descriptions are intentionally short: detailed capabilities are on the template screen.
CATALOG_PITCH = {
    "clicker": "Игра с развитием, миссиями и событиями.",
    "refbot": "Клуб для приглашений, кампаний и команд.",
    "starbot": "Звёзды, задания, коллекции и маршруты дня.",
    "microtasks": "Задания с проверкой и наградами.",
    "digishop": "Продажа ключей, ссылок и кодов доступа.",
}
CATALOG_EMPTY = "Новые заказы временно недоступны. Уже созданные боты доступны в разделе «Мои боты»."
TOKEN_LIKE = re.compile(r"\b[0-9]{5,15}:[A-Za-z0-9_-]{20,}")


@dataclass(frozen=True)
class OwnerSummary:
    balance: int
    created_at: int
    ref_earned: int
    total: int
    running: int
    restarting: int
    stopped: int
    errors: int

    @property
    def other(self) -> int:
        return self.total - self.running - self.restarting - self.stopped - self.errors


def owner_summary(db: DB, uid: int) -> OwnerSummary | None:
    """One read, scoped by owner, no tokens, bot files, or live API calls."""
    try:
        row = db.one(
            """SELECT u.balance,u.created_at,u.ref_earned,COUNT(b.id) AS total,
                      COUNT(CASE WHEN b.status='running' THEN 1 END) AS running,
                      COUNT(CASE WHEN b.status='restarting' THEN 1 END) AS restarting,
                      COUNT(CASE WHEN b.status='stopped' THEN 1 END) AS stopped,
                      COUNT(CASE WHEN b.status='error' THEN 1 END) AS errors
               FROM users u LEFT JOIN bots b ON b.owner_id=u.id AND b.deleted=0
               WHERE u.id=? GROUP BY u.id""", uid,
        )
    except sqlite3.Error:
        return None
    return OwnerSummary(**dict(row)) if row is not None else None


def status_line(s: OwnerSummary) -> str:
    parts = [f"🟢 Запущено: {s.running}"]
    for value, label in ((s.restarting, "🟡 Перезапуск"), (s.stopped, "⏹ Остановлено"),
                         (s.errors, "⚠️ Ошибки"), (s.other, "Неизвестный статус")):
        if value:
            parts.append(f"{label}: {value}")
    return " · ".join(parts)


def home_text(s: OwnerSummary, *, new: bool = False) -> str:
    header = "👋 Добро пожаловать!" if new else "🏠 Главная"
    lines = [f"<b>{header}</b>", f"💼 Баланс конструктора: <b>{rub(s.balance)}</b>"]
    if s.total:
        lines += [f"🤖 Ваши боты: <b>{s.total}</b>", status_line(s),
                  "Откройте «Мои боты», чтобы управлять хостингом, оформлением и заработком.",
                  "Статусы — по данным конструктора, не проверка доступности в реальном времени."]
    else:
        lines += ["Создайте своего первого Telegram-бота без программирования.",
                  "<b>Три шага до запуска:</b>\n1. Выберите шаблон\n2. Подключите токен от @BotFather\n3. Подтвердите заказ",
                  "После создания настройте оформление, контент и доступные способы заработка."]
    lines.append("Выберите раздел в меню. Помощь — /help.")
    return "\n\n".join(lines)


def cabinet_funds(a: Available) -> tuple[str, str, str]:
    """Use exactly the existing withdrawal projection, without inventing a second balance."""
    return (
        f"💰 Баланс: <b>{rub(a.balance)}</b>",
        f"💸 Доступно к выводу: <b>{rub(a.available)}</b>",
        "Пополнения можно тратить на услуги, но они не входят в заработанные средства для вывода.",
    )


def catalog_copy(offers: list[tuple[str, str, int]], hosting: str) -> str:
    """Offers have already passed the existing sale/admission policy."""
    if not offers:
        return CATALOG_EMPTY
    blocks = ["🧩 <b>Выберите шаблон бота</b> · шаг 1/3\n"
              "Сравните назначение и цену. Откройте вариант, чтобы увидеть демо и подробности."]
    for key, title, price in offers:
        if price < 0:
            raise ValueError("Invalid display conditions")
        cost = "бесплатно" if price == 0 else rub(price)
        blocks.append(f"<b>{html.escape(title)}</b>\n{CATALOG_PITCH[key]}\nСоздание: {cost}")
    blocks.extend((hosting, "Создание и хостинг — в рублях. Гарантированного дохода нет."))
    return "\n\n".join(blocks)


def safe_label(value: str, *, secret: str = "", limit: int = 100) -> str:
    """Redact bot-token-shaped data and keep a label on a single bounded line."""
    value = str(value or "—")
    if secret:
        value = value.replace(secret, "[скрыто]")
    value = TOKEN_LIKE.sub("[скрыто]", value)
    value = " ".join(value.split())
    if len(value) > limit:
        value = value[:limit - 1] + "…"
    return html.escape(value)


def checkout_text(username: str, title: str, template: str, price: int, balance: int, *, token: str = "") -> str:
    name = safe_label(username, secret=token)
    label = safe_label(title, secret=token)
    lines = ["✅ <b>Подтвердите заказ</b> · шаг 3/3", "Токен принят и проверен.",
             f"🤖 Бот: @{name} ({label})\n📦 Шаблон: {safe_label(template)}",
             f"К оплате: <b>{rub(price)}</b>\nБаланс конструктора: {rub(balance)}"]
    if balance < price:
        lines.append(f"Для оплаты с баланса не хватает {rub(price - balance)}.")
    lines.append("После подтверждения оплаты или бесплатного заказа начнётся запуск бота. "
                 "Цена и доступность проверяются перед выставлением счёта или списанием с баланса. "
                 "Условия уже выставленного счёта сохраняются.")
    return "\n\n".join(lines)


def hosting_notice(balance: int, daily: int) -> str | None:
    if daily <= 0 or balance >= daily:
        return None
    if balance <= 0:
        return "⚠️ Хостинг закончился"
    return "⚠️ Остатка хостинга меньше чем на сутки"
