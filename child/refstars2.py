"""Private RefStars screens. The existing ledger remains authoritative."""
import time
from urllib.parse import urlencode

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from child import compact, rs27, rs27_ui, rsplus
from child.inline_nav import menu_callback
from child.money import fmt, to_minor
from child.retention_ui import USER_OPEN
from child.task_center import OPEN
from child.ui import btn, copy_btn, ikb, show, url_btn
from child.withdrawals import format_amount, is_owner
from child.workspace import display_welcome, personal_status, plain, private_chat, referral_link

KEY = "refstars:ui"
HOME = menu_callback("🏠 Главная")
PROFILE = menu_callback("👤 Профиль")
WITHDRAW = menu_callback("💸 Вывод")


def enabled(app):
    selected = app.db._meta(KEY)
    return selected == "2" if selected is not None else app.cfg.get("refstars2_default") is True


def snapshot(app, uid):
    return app.db.one("""
        SELECT u.id,u.balance,u.last_daily,
          (SELECT count(*) FROM users WHERE referrer_id=u.id AND ref_rewarded=1) AS confirmed,
          (SELECT count(*) FROM users WHERE referrer_id=u.id AND ref_rewarded=0) AS waiting,
          (SELECT count(*) FROM withdrawals WHERE user_id=u.id AND status='pending') AS requests,
          w.id AS wid,w.amount,w.currency_at_request
        FROM users u LEFT JOIN withdrawals w ON w.id=(
          SELECT id FROM withdrawals WHERE user_id=u.id AND status='pending' ORDER BY id LIMIT 1
        ) WHERE u.id=?""", uid)


def link_rows(app, uid):
    link = referral_link(app.username, uid)
    if not link:
        return []
    query = urlencode({"url": link, "text": "Присоединяйся по моей ссылке!"})
    return [[url_btn("🔗 Поделиться ссылкой", "https://t.me/share/url?" + query)]]


def reward(app, uid):
    base = to_minor(app.s.get("ref_reward", 0) or 0)
    return f"{fmt(rsplus.ref_bonus(app.db, uid, base))} {plain(app.currency, 40)}"


def friends(r):
    return f"👥 Подтверждено: <b>{r['confirmed']}</b>  ·  На проверке: <b>{r['waiting']}</b>"


def wallet(app, r):
    currency = plain(app.currency, 40)
    lines = [f"⭐ Доступно: <b>{fmt(r['balance'])} {currency}</b>"]
    if r["requests"] == 1:
        lines.append(f"⏳ В заявке №{r['wid']}: <b>{format_amount(r)}</b> · уже списано")
        from child.rs28 import queue_line
        line = queue_line(app.db, r["wid"])
        if line:
            lines.append(line)
    elif r["requests"]:
        lines.append(f"⏳ Открытых заявок: {r['requests']} · суммы уже списаны")
    else:
        minimum = to_minor(app.s.get("min_withdraw", 0) or 0)
        if minimum > r["balance"]:
            lines.append(f"До минимума на вывод осталось {fmt(minimum-r['balance'])} {currency}")
        elif minimum > 0:
            lines.append(f"Минимум на вывод: {fmt(minimum)} {currency}")
    return "\n".join(lines)


def request_row(app, r):
    if r["requests"] == 1:
        return [btn("⏳ Моя заявка", f"wh:detail:mine:0:{r['wid']}")]
    if r["requests"]:
        return [btn("⏳ Мои заявки", "wh:list:mine:0")]
    return [btn("⭐ Вывести звёзды" if app.currency == "⭐" else "💸 Вывод", WITHDRAW)]


def keyboard(app, uid, r):
    from child import rs29
    rows = link_rows(app, uid)
    rows += [[btn("👥 Друзья", "rs2:friends"), btn("📋 Задания", OPEN)],
             [btn("👤 Профиль", PROFILE), *request_row(app, r)]]
    alerts = rs27_ui.shortcuts(app, uid, alerts_only=True)
    if rs29.available(app):
        alerts.append(btn("⚡ Автовыплаты", "r9:menu"))
    if to_minor(app.s.get("daily_bonus", 0) or 0) > 0 and r["last_daily"] + 86400 <= int(time.time()):
        alerts.append(btn("🎁 Ежедневный бонус", menu_callback("🎁 Ежедневный бонус")))
    if alerts:
        rows.append(alerts[:2])
    last = [btn("☰ Ещё", "rs2:more")]
    if app.is_owner(uid):
        last.append(btn("⚙️ Админка", menu_callback("⚙️ Админка")))
    rows.append(last)
    return ikb(*rows)


def home(app, r):
    uid = r["id"]
    welcome = plain(display_welcome("starbot", app.s["welcome"]), 2400)
    bonus = personal_status(app.db, "starbot", r, int(time.time())) if to_minor(app.s["daily_bonus"]) > 0 else ""
    link = referral_link(app.username, uid)
    sections = ["🌟 <b>RefStars · Главная</b>", welcome, wallet(app, r),
                friends(r) + f"\nЗа подтверждённого друга: <b>{reward(app, uid)}</b>",
                f"🔗 <code>{link}</code>" if link else "", rs27.progress(app.db, uid), bonus,
                "<i>Баланс внутри бота. Условия выплат определяет владелец. Подарки, промокоды и поддержка — в «Ещё».</i>"]
    return "\n\n".join(s for s in sections if s) + app.footer(), keyboard(app, uid, r)


def profile(app, r):
    uid = r["id"]
    text = (f"👤 <b>Профиль</b> · ID <code>{uid}</code>\n\n{wallet(app, r)}\n\n"
            f"{friends(r)}\n{rsplus.status(app.db, uid)}\n\n"
            "<i>Это баланс наград внутри бота. Условия выплаты уточняйте у владельца.</i>")
    row = [copy_btn("📋 ID", str(uid))]
    link = referral_link(app.username, uid)
    if link:
        row.append(copy_btn("🔗 Моя ссылка", link))
    return text, ikb(row, request_row(app, r), [btn("📜 Мои заявки", "wh:list:mine:0")],
                     [btn("👥 Друзья", "rs2:friends"), btn("🔔 Напоминания", USER_OPEN)],
                     [btn("📋 Задания", OPEN), btn("🏠 Главная", HOME)])


def invites(app, r):
    uid = r["id"]
    link = referral_link(app.username, uid)
    text = ("👥 <b>Мои друзья</b>\n\n" + friends(r) +
            f"\nНаграда за друга: <b>{reward(app, uid)}</b>\n{rsplus.status(app.db, uid)}\n\n"
            "Новый участник должен открыть бота по вашей ссылке и пройти проверку доступа. "
            "Повторный запуск не даёт второй награды.\n\n" +
            (f"🔗 <code>{link}</code>" if link else "Ссылка пока недоступна."))
    progress = rs27.progress(app.db, uid)
    if progress:
        text += "\n\n" + progress
    rows = link_rows(app, uid)
    if progress:
        rows.append([btn("🎁 Мои подарки", "r7:gifts:0")])
    if link:
        rows.append([copy_btn("📋 Копировать ссылку", link)])
    rows += [[btn("🏆 Рейтинг", "rs:top:7"), btn("🔄 Обновить", "rs2:friends")],
             [btn("🏠 Главная", HOME)]]
    return text, ikb(*rows)


def panel(app):
    current = enabled(app)
    return ("🌟 <b>RefStars 2.0</b>\n\nСейчас активен " +
            ("новый интерфейс." if current else "классический интерфейс.") +
            "\nМеняются главная, профиль и экран друзей только этого бота. "
            "Баланс, заявки и ставки сохраняются. Откройте /menu после переключения.",
            ikb([btn("Предпросмотр главной", "rs2:preview")],
                [btn("Вернуть классический вид" if current else "Включить RefStars 2.0",
                     "rs2:off" if current else "rs2:on")],
                [btn("К админке", "adm:main"), btn("🏠 Главная", HOME)]))


def router(app):
    rt = Router(name="refstars2")

    @rt.callback_query(F.data.startswith("rs2:"))
    async def open_screen(cb: CallbackQuery, state: FSMContext):
        uid, msg = cb.from_user.id, cb.message
        if not isinstance(msg, Message) or not private_chat(msg.chat.type, msg.chat.id, uid) or cb.from_user.is_bot:
            return await cb.answer("Откройте личный чат.", show_alert=True)
        if await state.get_state():
            return await cb.answer("Завершите ввод или откройте /menu.", show_alert=True)
        action = cb.data[4:]
        r = snapshot(app, uid)
        if not r:
            return await cb.answer("Нажмите /start", show_alert=True)
        if action in ("panel", "on", "off", "preview"):
            if not is_owner(app, uid):
                return await cb.answer("Только владелец.", show_alert=True)
            if action == "preview":
                text, markup = home(app, r)
                labels = "\n".join(" · ".join(b.text for b in row) for row in markup.inline_keyboard)
                view = ("<b>Предпросмотр</b>\n\n" + text + "\n\n" + labels,
                        ikb([btn("← К настройке", "rs2:panel")]))
            else:
                if action in ("on", "off"):
                    with app.db.tx():
                        app.db._set_meta(KEY, "2" if action == "on" else "1")
                view = panel(app)
        elif not enabled(app):
            return await cb.answer("Меню изменилось. Откройте /menu.", show_alert=True)
        elif action == "refresh":
            view = home(app, r)
        elif action == "friends":
            view = invites(app, r)
        elif action == "more" or (action.startswith("more:") and action[5:].isascii()
                                  and action[5:].isdigit() and len(action) < 9):
            layout, rest = app.public_layout(uid)
            if not rest:  # Keep a published custom layout intact.
                await cb.answer()
                return await show(cb, "🌟 <b>Все разделы</b>", layout)
            skip = {PROFILE, HOME, OPEN, menu_callback("⚙️ Админка")}
            buttons = [*rest, *(b for row in layout.inline_keyboard for b in row
                                if b.callback_data not in skip and not b.callback_data.startswith(compact.MORE))]
            priority = ("rs:promo", "rs:gifts", "r7:box:mine:0", "r7:gifts:0", "r9:menu", "rs:help")
            buttons.sort(key=lambda b: priority.index(b.callback_data) if b.callback_data in priority else len(priority))
            buttons.append(btn("🔄 Обновить", "rs2:refresh"))
            view = compact.page(buttons, int(action[5:] or 0), prefix="rs2:more:", back="rs2:refresh")
        else:
            return await cb.answer("Откройте /menu.", show_alert=True)
        await cb.answer()
        await show(cb, *view)

    return rt
