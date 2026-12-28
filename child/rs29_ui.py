"""Private payout selection, history and reconciliation."""

import json
import re

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from child import rs29 as pay
from child.inline_nav import menu_callback
from child.money import fmt, to_minor
from child.refstars import challenge, consume
from child.rs27 import check
from child.rs28 import page_nav
from child.ui import btn, ikb, show, url_btn
from child.withdrawals import is_owner, number
from child.workspace import plain, private_chat, valid_username

HOME = menu_callback("🏠 Главная")
ADMIN = "r9:admin"


class AutomaticWithdrawal(StatesGroup):
    quantity = State()


def admin(app):
    cfg = pay.settings(app)
    link = app.cfg.get("creator_username")
    bid = app.cfg.get("bot_id")
    rows = []
    if valid_username(link) and type(bid) is int and bid > 0:
        rows.append([url_btn("⚙️ Настроить в Креаторе", f"https://t.me/{link}?start=rs29_{bid}")])
    enabled = [pay.NAMES[m] for m in pay.METHODS if cfg and cfg[pay.FLAGS[m]]]
    text = (
        "⚡ <b>Автовыплаты</b>\n\nАктивно: "
        + (", ".join(enabled) or "выключено")
        + "\nТолько отдельные заявки из раздела «Автовыплаты». Ранее поданные заявки остаются ручными."
        "\n\nАккаунт и канал настраиваются в Креаторе через «Мои боты». Для выдачи нужна валюта ⭐."
    )
    rows.extend(
        [
            [btn("🧾 Журнал", "r9:log:0"), btn("Операции", "r8:queue:jobs:0")],
            [btn("Сверка", "r9:review:0"), btn("В админку", "adm:main")],
        ]
    )
    return text, ikb(*rows)


def journal(db, page):
    events = db.all("SELECT * FROM rs29_events ORDER BY id DESC LIMIT 7 OFFSET ?", page * 6)
    lines = ["🧾 <b>Журнал выплат · UTC</b>"] + [pay.event_text(db, r) for r in events[:6]]
    if not events:
        lines.append("Событий пока нет.")
    return "\n\n".join(lines), ikb(*page_nav("r9:log", page, len(events) > 6), [btn("Обновить", "r9:log:0"), btn("Назад", ADMIN)])


def review(db, page):
    jobs = db.all(
        """SELECT * FROM payout_jobs WHERE method IN (?,?) AND status IN ('submitted','awaiting_approval')
        ORDER BY withdrawal_id LIMIT 7 OFFSET ?""",
        *pay.METHODS,
        page * 6,
    )
    rows = [
        [btn(f"№{j['withdrawal_id']} · {pay.STATUS[j['status']]}", f"wh:detail:pending:0:{j['withdrawal_id']}")] for j in jobs[:6]
    ]
    return (
        "📋 <b>Проверка операций</b>\nНе повторяйте перевод, пока не проверите историю отправителя."
        if jobs
        else "Нет операций, требующих проверки."
    ), ikb(*rows, *page_nav("r9:review", page, len(jobs) > 6), [btn("Назад", ADMIN)])


def decision_rows(job):
    wid = job["withdrawal_id"]
    if job["status"] in ("awaiting_approval", "queued"):
        rows = [[btn("Отменить и вернуть", f"r9:ask:cancel:{wid}")]]
        if pay.resumable(job):
            rows.insert(0, [btn("Проверить и отправить", f"r9:ask:resume:{wid}")])
        return rows
    if job["status"] == "submitted":
        if pay.now() - (job["submitted_at"] or 0) >= 180:
            return [[btn("Отправлено", f"r9:ask:sent:{wid}"), btn("Не отправлено", f"r9:ask:unsent:{wid}")]]
    return []


def menu(app, uid):
    cfg = pay.settings(app)
    check(cfg and (cfg["stars"] or cfg["gifts"]), "Автовыплаты сейчас отключены.")
    pending = app.db.scalar("SELECT id FROM withdrawals WHERE status='pending' AND user_id=?", uid)
    if pending:
        return "У вас уже есть открытая заявка.", ikb([btn("Открыть", f"wh:detail:mine:0:{pending}")], [btn("Главная", HOME)])
    rows = []
    if cfg["stars"]:
        rows.append([btn("⭐ Получить Stars", "r9:stars")])
    if cfg["gifts"]:
        rows.append([btn("🎁 Выбрать подарок", "r9:gifts:0")])
    return (
        f"⚡ <b>Автовыплаты</b>\nДоступно: {fmt(app.db.user(uid)['balance'])} ⭐\n"
        f"Минимум вывода: {fmt(to_minor(app.s['min_withdraw']))} ⭐\n"
        "Только на свой аккаунт с @username. "
        + ("Подарок отправит владелец со своего аккаунта. " if cfg["gifts"] else "")
        + ("Прямое зачисление Stars от 50 ⭐ через FragAPI." if cfg["stars"] else ""),
        ikb(*rows, [btn("Мои заявки", "wh:list:mine:0"), btn("Главная", HOME)]),
    )


def preview(app, user, kind, count, item, label, exchange=None):
    cfg = pay.eligible(app, user.id, kind, count)
    error = pay.star_withdrawals.blocked(app.db, user)
    check(not error, error)
    payload = json.dumps([kind, count, item, cfg["epoch"], exchange])
    token = challenge(app.db, user.id, "rs29", payload)
    info = (
        f"Зачисление через FragAPI на @{plain(item)}. Сервис получит ваш username и сумму."
        if kind == pay.STARS
        else f"Подарок {plain(label)} от владельца · ID {item}. "
        + (f"При обмене по условиям Telegram — {exchange} ⭐." if exchange else "Обмен не указан.")
    )
    return (
        f"⚡ <b>Подтверждение</b>\n{info}\nПолучатель: ID {user.id}\n"
        f"С вашего внутреннего баланса спишется {count} ⭐. После отправки отмена недоступна.",
        ikb([btn("Подтвердить вывод", f"r9:pay:{token}")], [btn("Отмена", "r9:menu")]),
    )


async def gifts(app, bot, page, selected=None, user=None):
    cfg = pay.settings(app)
    check(cfg and cfg["gifts"], "Подарки отключены.")
    if selected:
        gid, count = selected
        gift = app.db.one("SELECT * FROM rs29_catalog WHERE gid=? AND price=?", gid, count)
        check(gift, "Цена или наличие изменились. Обновите список.")
        return preview(app, user, pay.GIFT, count, gid, gift["emoji"], gift["exchange"])
    items = app.db.all(
        "SELECT * FROM rs29_catalog WHERE price*100>=? ORDER BY price,gid LIMIT 7 OFFSET ?",
        to_minor(app.s["min_withdraw"]),
        page * 6,
    )
    rows = [
        [
            btn(
                f"{g['emoji']} · {g['price']} ⭐ · обмен {g['exchange'] or '—'} · …{g['gid'][-5:]}",
                f"r9:gift:{g['gid']}:{g['price']}",
            )
        ]
        for g in items[:6]
    ]
    return (
        "🎁 <b>Доступные подарки Telegram</b>" if rows else "Подходящих подарков пока нет.",
        ikb(*rows, *page_nav("r9:gifts", page, len(items) > 6), [btn("Назад", "r9:menu")]),
    )


def router(app):
    rt, db = Router(name="rs29"), app.db

    @rt.message(Command("autopay"), StateFilter(None))
    async def open_menu(msg: Message):
        uid = msg.from_user.id
        if private_chat(msg.chat.type, msg.chat.id, uid) and db.user(uid):
            try:
                await show(msg, *menu(app, uid))
            except ValueError as exc:
                await msg.answer(plain(exc))

    @rt.message(AutomaticWithdrawal.quantity, F.text)
    async def quantity(msg: Message, state: FSMContext):
        u = msg.from_user
        if not private_chat(msg.chat.type, msg.chat.id, u.id):
            return
        try:
            count = number(msg.text.strip())
            check(u.username and pay.star_withdrawals.valid_name(u.username), "Установите username.")
            view = preview(app, u, pay.STARS, count, u.username, "")
        except ValueError as exc:
            return await msg.answer(plain(str(exc) or "Введите целое число.") + "\n/cancel — отмена")
        await state.clear()
        await show(msg, *view)

    @rt.callback_query(F.data.startswith("r9:"))
    async def choice(cb: CallbackQuery, state: FSMContext):
        uid, msg = cb.from_user.id, cb.message
        parts = cb.data.split(":")[1:]
        try:
            check(isinstance(msg, Message) and private_chat(msg.chat.type, msg.chat.id, uid) and db.user(uid), "Откройте /start.")
            check(not await state.get_state(), "Завершите ввод или нажмите /cancel.")
            owner_action = parts[0] in ("admin", "log", "review", "ask", "resolve")
            check(not owner_action or is_owner(app, uid), "Только владелец.")
            match parts:
                case ["admin"]:
                    view = admin(app)
                case ["log", p]:
                    view = journal(db, number(p, page=True))
                case ["review", p]:
                    view = review(db, number(p, page=True))
                case ["ask", action, raw] if action in ("cancel", "sent", "unsent", "resume"):
                    wid = number(raw)
                    job = db.payout_job(wid)
                    check(
                        job
                        and job["method"] in pay.METHODS
                        and any(b.callback_data == cb.data for row in decision_rows(job) for b in row),
                        "Обновите заявку.",
                    )
                    ticket = challenge(db, uid, "audit29", json.dumps([wid, action]))
                    phrase = {
                        "resume": "Вернуть в очередь и отправить после проверки? Дополнительного списания с участника не будет.",
                        "sent": "Я проверил историю. Выплата отправлена.",
                        "unsent": "Я проверил историю. Отправки нет. Вернуть сумму.",
                        "cancel": "Отменить до отправки и вернуть сумму.",
                    }[action]
                    view = (
                        f"Заявка №{wid} · {phrase}",
                        ikb([btn("Подтверждаю", "r9:resolve:" + ticket)], [btn("Назад", f"wh:detail:pending:0:{wid}")]),
                    )
                case ["resolve", ticket]:
                    from child.core import safe_send

                    with db.tx():
                        wid, action = json.loads(consume(db, uid, "audit29", ticket))
                        w = pay.decide(app, uid, wid, action)
                    await cb.answer()
                    text = {"sent": "владелец подтвердил отправку", "resume": "снова в очереди"}.get(
                        action, "средства возвращены"
                    )
                    await safe_send(cb.bot, w["user_id"], f"Заявка №{wid} · {text}.")
                    if is_owner(app, uid):
                        await show(cb, f"Заявка №{wid} · {text}.", ikb([btn("К операциям", "r9:review:0")]))
                    return
                case ["menu"]:
                    db.exec("DELETE FROM rs_action WHERE uid=? AND kind='rs29'", uid)
                    view = menu(app, uid)
                case ["stars"]:
                    cfg = pay.settings(app)
                    check(cfg and cfg["stars"])
                    await state.set_state(AutomaticWithdrawal.quantity)
                    view = (
                        f"Введите целое число ⭐ от {max(50, (to_minor(app.s['min_withdraw']) + 99) // 100)}.\n/cancel — отмена",
                        ikb([btn("Главная", HOME)]),
                    )
                case ["gifts", p]:
                    view = await gifts(app, cb.bot, number(p, page=True))
                case ["gift", gid, price] if re.fullmatch("[0-9]{1,24}", gid):
                    view = await gifts(app, cb.bot, 0, (gid, number(price)), cb.from_user)
                case ["pay", ticket]:
                    with db.tx():
                        args = json.loads(consume(db, uid, "rs29", ticket))
                        wid = pay.reserve(app, cb.from_user, *args)
                    view = (
                        f"Заявка №{wid} принята. Сумма уже списана с внутреннего баланса.",
                        ikb([btn("Статус", f"wh:detail:mine:0:{wid}")], [btn("Главная", HOME)]),
                    )
                case _:
                    raise ValueError("Откройте меню заново.")
        except ValueError as exc:
            return await cb.answer(str(exc)[:155] or "Проверьте параметры.", show_alert=True)
        await cb.answer()
        if not owner_action or is_owner(app, uid):
            await show(cb, *view)

    return rt
