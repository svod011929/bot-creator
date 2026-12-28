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
    "gram": ("🎮 GRAM Арена", "Игры · Кланы · Рейтинг"),
    "clicker": ("⛏ Игра", "👆 Кликать — игровой баланс и уровень.\n🧭 Приключение — миссии, опыт и находки."),
    "refbot": ("🚀 Клуб", "🚀 Клуб — кампании и цели.\n👥 Пригласить друзей — личная ссылка."),
    "starbot": ("RefStars", "🎮 Дуэли и лотерея.\n🎁 Ежедневный бонус — отметка дня."),
    "microtasks": ("📋 Задания", "📋 Задания — выберите доступное.\n📄 Мои задания — следите за проверкой."),
    "digishop": ("🛍 Магазин", "🛒 Каталог — выберите товар.\n📦 Мои покупки — заказы и полученные товары."),
}


LEGACY_STAR_WELCOME = (
    "🌟 Выполняй задания, приглашай друзей и получай внутренние единицы. "
    "В «🌌 Созвездиях» тебя ждут карточки, память и игровая коллекция. "
    "Заявки на выплату рассматривает владелец вручную; условия и реальные награды определяет владелец."
)
STAR_WELCOME = (
    "Выполняй задания, приглашай друзей и получай бонусы. "
    "Выбери подарок и отправь заявку владельцу."
)


OLD_STAR_TEXTS = (LEGACY_STAR_WELCOME,
    '🧭 Добро пожаловать в академию открытий! Изучай темы по шагам, проверяй себя и сохраняй значки пройденных маршрутов.',
    '🧠 Добро пожаловать в мастерскую внимания! Тренируй память, открывай карточки знаний и отмечай свой прогресс.',
    'Выполняй задания, приглашай друзей и получай бонусы. Открывай новые маршруты и собирай созвездия!',
)


def display_welcome(template: str, welcome: object) -> object:
    # Replace only the exact old factory text, without rewriting stored settings.
    return STAR_WELCOME if template == "starbot" and welcome in OLD_STAR_TEXTS else welcome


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


def home_text(template: str, welcome: object, balance: int, currency: object, *, footer: str = "", status: str = "",
              automatic: bool = False) -> str:
    heading, guide = GUIDES[template]
    limit = 3400 if status else 3500
    if template == "starbot":
        return "\n\n".join((
            "🌟 <b>Главная · RefStars</b>",
            f"⭐ <b>Баланс наград: {fmt(balance)} {plain(currency, 80)}</b>\n"
            + ("<i>Начисления учитываются ботом. Доступны автовыплаты на условиях владельца.</i>" if automatic else
               "<i>Начисления учитываются ботом. Выплаты — вручную владельцем на его условиях.</i>"),
            *((status,) if status else ()),
            plain(display_welcome(template, welcome), limit),
            "🎁 Ежедневный бонус · 🚀 Буст",
        )) + footer
    sections = [f"🏠 <b>Главная · {heading}</b>"]
    if status:
        sections.append(status)
    sections.append(plain(welcome, limit))
    # A store's order prices are not denominated in the generic child balance unit.
    if template != "digishop":
        sections.append(f"💰 Баланс бота: <b>{fmt(balance)} {plain(currency, 80)}</b>")
    sections.append("<blockquote expandable>" + guide + "\n👤 Профиль — баланс и история заявок.</blockquote>")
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
    money = "Деньги — заявки"
    if template in ("clicker", "starbot", "refbot", "microtasks"):
        money += ", чеки"
    if template == "microtasks":
        money += " и рекламные кампании"
    tip = "Откройте «Деньги», чтобы проверить заявки." if pending else "Очередь выплат пуста."
    return (
        f"⚙️ <b>Панель владельца · {heading}</b>\n\n"
        f"👥 Пользователей: <b>{users}</b>\n"
        f"⏳ Заявок на вывод в ожидании: <b>{pending}</b>\n\n"
        f"{tip}\n"
        "<blockquote expandable>Обзор — отчёты за 24 часа, 7 и 30 дней.\nЛюди — пользователи и журнал.\n"
        f"{money}.\nИнструменты — настройки, контент и рассылки.</blockquote>"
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


def personal_status(db, template, user, now):
    uid = user["id"]
    if template == "clicker":
        return f"🎮 Уровень <b>{user['level']}</b>  ·  Нажатий <b>{user['clicks']}</b>"
    if template == "refbot":
        count = db.referrals(uid)
        return f"👥 Приглашено друзей: <b>{count}</b>" if count else "👥 Откройте «Пригласить друзей» и скопируйте ссылку."
    if template == "starbot":
        minutes = (user["last_daily"] + 86400 - now + 59) // 60
        if minutes <= 0:
            return "🎁 Бонус доступен · нажмите «Ежедневный бонус»"
        return f"⏳ До бонуса: <b>{minutes // 60} ч {minutes % 60:02} мин</b>"
    if template == "microtasks":
        counts = local_submission_counts(db, uid)
        if not sum(counts.values()):
            return "📋 Выберите первое задание и отправьте отчёт."
        return (f"⏳ На проверке: {counts['pending']}  ·  ✅ Принято: {counts['approved']}  "
                f"·  ❌ Отклонено: {counts['rejected']}")
    if template == "digishop":
        paid = db.scalar("SELECT COUNT(*) FROM shop_orders WHERE user_id=? AND status='paid'", uid)
        if paid:
            return f"📦 Оплачено, ожидает выдачи: <b>{paid}</b> · откройте «Мои покупки»"
        n = db.scalar("SELECT COUNT(*) FROM shop_orders WHERE user_id=? AND status IN ('new','pending')", uid)
        return f"🧾 Открытых заказов: <b>{n}</b> · см. «Мои покупки»" if n else "🛍 Открытых заказов нет"
    return ""


def period_summary(db, days, now):
    start = now - days * 86400
    row = db.one("SELECT COUNT(*) AS total, COUNT(referrer_id) AS invited FROM users WHERE created_at > ? "
                 "AND created_at <= ?", start, now)
    requests = db.scalar("SELECT COUNT(*) FROM withdrawals WHERE created_at > ? AND created_at <= ?", start, now)
    return (f"Новые пользователи: <b>{row['total']}</b>\n"
            f"└ по приглашению: <b>{row['invited']}</b>\n"
            f"Новые заявки на вывод: <b>{requests}</b>")
