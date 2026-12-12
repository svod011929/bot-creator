"""Read-only, HTML-safe presentation helpers for the five child templates.

No Telegram imports: formatting and SQLite projections can be tested independently.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass

from child.money import fmt

BTN_HOME = "🏠 Главная"

# Labels refer to existing reply-keyboard actions; no new financial/game rules.
GUIDES = {
    "clicker": ("⛏ Игра", "👆 Кликать — игровой баланс и уровень.\n🧭 Приключение — миссии, опыт и находки."),
    "refbot": ("🚀 Клуб", "🚀 Клуб — кампании и цели.\n👥 Пригласить друзей — личная ссылка."),
    "starbot": ("🌌 Созвездия", "🌌 Созвездия — знания и память.\n🎁 Ежедневный бонус — отметка дня."),
    "microtasks": ("📋 Задания", "📋 Задания — выберите доступное.\n📄 Мои задания — следите за проверкой."),
    "digishop": ("🛍 Магазин", "🛒 Каталог — выберите товар.\n📦 Мои покупки — заказы и полученные товары."),
}


def private_chat(chat_type: str, chat_id: int, uid: int) -> bool:
    return chat_type == "private" and chat_id == uid


def bounded(value: object, limit: int) -> str:
    """Cap visible text in UTF-16 units (Telegram), without splitting emoji surrogates."""
    text = str(value).encode("utf-16-le", errors="replace")
    if len(text) <= limit * 2:
        return text.decode("utf-16-le")
    return text[:max(0, limit - 1) * 2].decode("utf-16-le", errors="ignore") + "…"


def plain(value: object, limit: int = 120) -> str:
    return html.escape(bounded(value, limit))


def valid_username(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_]{1,32}", value) is not None


def referral_link(username: object, uid: int) -> str | None:
    if not valid_username(username) or type(uid) is not int or uid <= 0:
        return None
    return f"https://t.me/{username}?start=r{uid}"


@dataclass(frozen=True)
class Profile:
    uid: int
    balance: int
    referrals: int
    pending: int


def profile_snapshot(db, uid: int) -> Profile | None:
    """One read-only query, scoped to the current user; no payout details or other users' balances."""
    row = db.one(
        "SELECT u.id, u.balance, "
        "(SELECT COUNT(*) FROM users WHERE referrer_id=u.id) AS referrals, "
        "(SELECT COUNT(*) FROM withdrawals WHERE user_id=u.id AND status='pending') AS pending "
        "FROM users u WHERE u.id=?", uid,
    )
    if row is None:
        return None
    return Profile(row["id"], row["balance"], row["referrals"], row["pending"])


def home_text(template: str, welcome: object, balance: int, currency: object, *, footer: str = "") -> str:
    heading, guide = GUIDES[template]
    sections = [f"🏠 <b>Главная · {heading}</b>", plain(welcome, 3500)]
    # A store's order prices are not denominated in the generic child balance unit.
    if template != "digishop":
        sections.append(f"💰 Баланс бота: <b>{fmt(balance)} {plain(currency, 80)}</b>")
    if template == "starbot":
        sections.append("<i>Внутренние единицы бота, не Telegram Stars.</i>")
    sections.append("<blockquote expandable>" + guide + "\n👤 Профиль — баланс и личные данные.</blockquote>")
    return "\n\n".join(sections) + footer


def profile_lines(profile: Profile, currency: object) -> list[str]:
    return [
        f"💰 Баланс: <b>{fmt(profile.balance)} {plain(currency, 80)}</b>",
        f"👥 Приглашено: {profile.referrals}",
        f"⏳ Заявок на вывод в ожидании: {profile.pending}",
        f"🆔 ID: <code>{profile.uid}</code>",
    ]


def owner_text(template: str, users: int, pending: int) -> str:
    heading = GUIDES[template][0]
    return (
        f"⚙️ <b>Панель владельца · {heading}</b>\n\n"
        f"👥 Пользователей: <b>{users}</b>\n"
        f"⏳ Заявок на вывод в ожидании: <b>{pending}</b>\n\n"
        "Выберите раздел управления.\n"
        "<blockquote expandable>Обзор — статистика.\nЛюди — пользователи и журнал.\n"
        "Деньги — заявки.\nИнструменты — настройки, контент и рассылки.</blockquote>"
    )


def local_submission_counts(db, uid: int) -> dict[str, int]:
    result = dict.fromkeys(("pending", "approved", "rejected"), 0)
    for row in db.all("SELECT status, COUNT(*) AS n FROM micro_submissions WHERE user_id=? GROUP BY status", uid):
        if row["status"] in result:
            result[row["status"]] = row["n"]
    return result


def invite_text(reward: int, currency: object, referrals: int, link: str | None, *, club: bool = False) -> str:
    sections = [
        "👥 <b>Пригласить друзей</b>",
        f"Награда за друга: <b>{fmt(reward)} {plain(currency, 80)}</b>\nПриглашено: {referrals}",
        f"🔗 Ваша ссылка:\n<code>{html.escape(link)}</code>" if link else "Ссылка пока недоступна.",
        "<blockquote expandable>Награда зависит от действующих условий доступа к боту."
        " Простая отправка ссылки не гарантирует начисление.</blockquote>",
    ]
    if club:
        sections.append("Для целей, заданий и клубных баллов откройте «🚀 Клуб» и создайте отдельную ссылку кампании.")
    return "\n\n".join(sections)
