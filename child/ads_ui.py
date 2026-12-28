"""Private Telegram cabinet for advertisers, workers and bot owners."""

import re
import secrets
from datetime import datetime, timezone
from html import escape

from aiogram import F
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from child import ads as a
from child.db import fmt, now
from child.inline_nav import menu_callback
from child.task_center import OPEN
from child.ui import btn, ikb, show, url_btn

PROOF = {"auto": "Проверка участия через Telegram", "photo": "Скриншот", "text": "Текст или ссылка"}


class Form(StatesGroup):
    writing = State()
    preview = State()


def b(label, action):
    return btn(label, "ad:" + action)


def back():
    return [b("‹ Кабинет", "home")]


def cash(app, n):
    return f"{fmt(n)} {escape(str(app.currency)[:30])}"


def is_op(app,c):
    return hasattr(app.db,"network") and (c["op"] if "op" in c.keys() else
        ("id" in c.keys() and app.db.scalar("SELECT 1 FROM op_orders WHERE campaign=?",c["id"])))

def desc(app, c):
    if is_op(app,c):
        return f"📌 ОП · {escape(c['title'])}\n{escape(c['url'])}\n{escape(c['brief'])}"
    link = "\n" + escape(c["url"]) if c["url"] else ""
    return (
        f"<b>{escape(c['title'])}</b>\n{a.KINDS[c['kind']]}{link}\n\n{escape(c['brief'])}\n\n"
        f"Отчёт · {PROOF[c['proof']]}\nНаграда · {cash(app, c['reward'])}"
    )


def estimate(app, d):
    if is_op(app,d):
        return (f"\nЗа подписку {cash(app,a.cost(d))} × {d['qty']} · бюджет {cash(app,a.cost(d)*d['qty'])}"
                f"\nВладельцу {cash(app,d['reward'])} · Креатору {cash(app,d['fee'])}")
    if hasattr(app.db, "network") and (
        ("network" in d.keys() and d["network"]) or ("id" in d.keys() and app.db.network.order(app.db, d["id"]))
    ):
        reward, owner, fee = app.db.network.split(a.cost(d))
        return (
            f"\n🌐 Сеть · за выполнение {cash(app, a.cost(d))} × {d['qty']}"
            f"\nИсполнитель · {cash(app, reward)}   Владелец · {cash(app, owner)}"
            f"\nКреатор · {cash(app, fee)}\n<b>Бюджет · {cash(app, a.cost(d) * d['qty'])}</b>"
        )
    return (
        f"\nКоличество · {d['qty']}\nКомиссия за выполнение · {cash(app, d['fee'])}"
        f"\n<b>Бюджет · {cash(app, a.cost(d) * d['qty'])}</b>"
    )


async def tell(bot, uid, text, action):
    from child.core import safe_send

    await safe_send(bot, uid, text, reply_markup=ikb([b("Открыть", action)]))


async def dashboard(target, app, uid):
    db = app.db
    u = a.account(db, uid)
    on = a.enabled(db)
    live, held, spent, reserve, paid, returned = db.one(
        """SELECT coalesce(sum(status='live'),0),coalesce(sum(held),0),
      coalesce(sum(paid*(reward+fee)),0),coalesce(sum((qty-paid-returned)*(reward+fee)),0),
      coalesce(sum(paid),0),coalesce(sum(returned*(reward+fee)),0) FROM ad_campaigns WHERE client=?""",
        uid,
    )
    text = (
        f"📢 <b>Кабинет рекламодателя</b>\n\nДоступно · {cash(app, u['balance'])}\nВ резерве · {cash(app, reserve)}"
        f"\nПотрачено · {cash(app, spent)}\nВозвращено · {cash(app, returned)}"
        f"\n\nАктивных кампаний · {live}\nВыполнено · {paid}   На проверке · {held}"
    )
    rows = []
    if on:
        text += f"\n\nКомиссия владельца · {a.rate(db)}% сверх награды. Оплата с баланса этого бота."
        rows.append([b("＋ Создать кампанию", "new")])
    else:
        text += "\n\nПриём кампаний и новых выполнений приостановлен. Можно проверить отчёты и вернуть остаток."
    rows.extend(
        [
            [b("Мои кампании", "mine:0"), b(f"Отчёты · {held}", "queue:0")],
            [b("История бюджета", "ledger:0")],
            [b("Выполнить задание", "jobs:0"), b("Мои отклики", "history:0")],
        ]
    )
    if app.is_owner(uid):
        count = db.scalar("SELECT count(*) FROM ad_campaigns WHERE status='review'")
        overdue = db.scalar("SELECT count(*) FROM ad_reports WHERE status='pending' AND created<=?", now() - 172800)
        rows.extend(
            [
                [b(f"Модерация · {count}", "mod:0"), b("Все кампании", "all:0")],
                [b(f"Все отчёты · просрочено {overdue}", "audit:0"), b("Настройки", "settings")],
            ]
        )
    if app.is_owner(uid):
        rows.append([btn("💰 Деньги", "adm:g:money")])
    rows.append([btn("🏠 Главная", menu_callback("🏠 Главная"))])
    await show(target, text, ikb(*rows))


async def settings(target, app, uid):
    db = app.db
    a.need(app.is_owner(uid))
    enabled = a.enabled(db)
    total = db.scalar("SELECT coalesce(sum(paid*fee),0) FROM ad_campaigns")
    await show(
        target,
        f"⚙️ <b>Реклама в Microtasks</b>\n\nКомиссии за всё время · {cash(app, total)}\n"
        f"Ставка для новых кампаний · {a.rate(db)}%\n\n"
        "Каждая кампания проходит вашу модерацию. Участники могут тратить внутренний баланс, включая бонусы. "
        "Комиссия начисляется владельцу при оплате отчёта. Округление до сотых за выполнение.\n\n"
        "Пауза останавливает новые заказы и отклики. Проверка и возвраты остаются доступны. "
        "Если рекламодатель не отвечает более 48 часов, проверьте очередь «Все отчёты».",
        ikb(
            [b("Приостановить рекламу" if enabled else "Включить рекламу", f"open:{int(not enabled)}")],
            [b(f"{n}%", "rate:" + str(n)) for n in a.RATES],
            back(),
        ),
    )


async def card(target, app, uid, cid):
    c = a.campaign(app.db, cid)
    owner = app.is_owner(uid)
    a.need(owner or c["client"] == uid)
    st = c["status"]
    amount = a.cost(c)
    denied = app.db.scalar("SELECT count(*) FROM ad_reports WHERE campaign=? AND status='denied'", cid)
    text = (
        f"№{cid} · {a.STATES[st]} · ID {c['client']}\n"
        + desc(app, c)
        + estimate(app, c)
        + f"\n\nОплачено · {c['paid']} из {c['qty']} ({100 * c['paid'] // c['qty']}%)"
        f"\nНа проверке · {c['held']}   Отклонено · {denied}\nСвободно мест · {a.free(c)}"
        f"\nПотрачено · {cash(app, c['paid'] * amount)}\nВ резерве · {cash(app, (a.free(c) + c['held']) * amount)}"
        f"\nВозвращено · {cash(app, c['returned'] * amount)}"
    )
    if c["reason"]:
        text += "\nПричина · " + escape(c["reason"])
    rows = []
    if hasattr(app, "campaign_info"):
        extra, rows = app.campaign_info(c)
        text += extra
    if owner and st == "review":
        rows.append([b("Опубликовать", f"accept:{cid}"), b("Отклонить", f"reject:{cid}")])
    if st in ("live", "paused"):
        rows.append([b("Пауза", f"pause:{cid}") if st == "live" else b("Продолжить", f"resume:{cid}")])
    if c["held"]:
        rows.append([b(f"Проверить отчёты · {c['held']}", f"reports:{cid}:0")])
    if st in ("live", "paused", "review"):
        rows.append([b("Закрыть и вернуть остаток", f"ask:{cid}")])
    if c["client"] == uid and a.enabled(app.db):
        rows.append([b("Повторить с новым бюджетом", f"copy:{cid}")])
    if owner:
        rows.append([b("К модерации", "mod:0")])
    await show(target, text, ikb(*rows, back()))


def navigation(cmd, page, more):
    nav = []
    if page:
        nav.append(b("‹ Назад", f"{cmd}:{page - 1}"))
    if more:
        nav.append(b("Далее ›", f"{cmd}:{page + 1}"))
    return nav


async def listing(target, app, uid, cmd, page, cid=0):
    titles = {
        "mine": "Мои кампании",
        "mod": "Модерация",
        "all": "Все кампании",
        "jobs": "Задания рекламодателей",
        "queue": "Проверка отчётов",
        "audit": "Все ожидающие отчёты",
        "reports": f"Отчёты №{cid}",
        "history": "Мои отклики",
    }
    db = app.db
    if cmd in ("mod", "all", "audit"):
        a.need(app.is_owner(uid))
    rows = []
    lines = [f"<b>{titles[cmd]}</b> · {page + 1}"]
    if cmd in ("mine", "mod", "all", "jobs"):
        cond, params = {
            "mine": ("client=?", [uid]),
            "mod": ("status='review'", []),
            "all": ("1", []),
            "jobs": (
                """status='live' AND client!=? AND paid+held+returned<qty AND ?
                 AND NOT EXISTS(SELECT 1 FROM ad_reports r WHERE r.campaign=c.id AND r.worker=? AND r.status!='denied')
                 AND EXISTS(SELECT 1 FROM users u WHERE u.id=c.client AND u.banned=0)""",
                [uid, int(a.enabled(db)), uid],
            ),
        }[cmd]
        items = db.all(f"SELECT * FROM ad_campaigns c WHERE {cond} ORDER BY id DESC LIMIT 6 OFFSET ?", *params, page * 5)
        for c in items[:5]:
            job = cmd == "jobs"
            detail = "+" + cash(app, c["reward"]) if job else a.STATES[c["status"]]
            lines.append(f"№{c['id']} · {escape(c['title'])} · {detail}")
            rows.append([b(f"№{c['id']} · {c['title'][:28]}", f"{'job' if job else 'card'}:{c['id']}")])
    else:
        if cmd == "reports":
            a.need(a.campaign(db, cid)["client"] == uid or app.is_owner(uid))
        cond, params = {
            "queue": ("c.client=? AND r.status='pending'", [uid]),
            "audit": ("r.status='pending'", []),
            "reports": ("r.campaign=? AND r.status='pending'", [cid]),
            "history": ("r.worker=?", [uid]),
        }[cmd]
        if cmd=="history" and hasattr(db,"network"):
            cond+=" AND NOT EXISTS(SELECT 1 FROM op_orders WHERE campaign=c.id)"
        order = "DESC" if cmd == "history" else "ASC"
        items = db.all(
            f"""SELECT r.*,c.title,c.reward FROM ad_reports r JOIN ad_campaigns c ON c.id=r.campaign
                     WHERE {cond} ORDER BY r.id {order} LIMIT 6 OFFSET ?""",
            *params,
            page * 5,
        )
        for s in items[:5]:
            age = (now() - s["created"]) // 3600
            lines.append(f"№{s['id']} · {escape(s['title'][:38])} · {a.RESULT[s['status']]} · {cash(app, s['reward'])}")
            if hasattr(app, "escalate") and s["status"] == "pending":
                if db.one("SELECT 1 FROM exchange_cases WHERE report=?", s["id"]):
                    lines.append("Рассматривает администратор")
                    if cmd != "audit" and not app.is_owner(uid):
                        continue
                elif cmd == "history" and age >= 48:
                    rows.append([b(f"В арбитраж · №{s['id']}", f"escalate:{s['id']}")])
            if cmd == "history":
                if s["comment"]:
                    lines.append("Причина · " + escape(s["comment"][:70]))
            else:
                rows.append([b(f"{'❗ ' if age >= 48 else ''}Проверить №{s['id']} · {age} ч", f"read:{s['id']}")])
    if not items:
        lines.append("Пока ничего нет.")
    rows.append(navigation(f"reports:{cid}" if cmd == "reports" else cmd, page, len(items) > 5))
    if cmd in ("jobs", "history"):
        rows.append([btn("‹ Все задания", "ad:jobs:0" if hasattr(app, "browse") else OPEN)])
    await show(target, "\n\n".join(lines), ikb(*rows, back()))


async def ledger(target, app, uid, page):
    labels = {"reserve": "В резерв", "refund": "Возврат", "spent": "Оплачено из резерва"}
    items = app.db.all("SELECT * FROM ad_events WHERE client=? ORDER BY id DESC LIMIT 7 OFFSET ?", uid, page * 6)
    lines = ["<b>История бюджета · UTC</b>", "Оплата из резерва не списывает баланс повторно."]
    for item in items[:6]:
        stamp = datetime.fromtimestamp(item["created"], timezone.utc).strftime("%d.%m %H:%M")
        ref = f" · отчёт №{item['report']}" if item["report"] else ""
        lines.append(f"{stamp} · кампания №{item['campaign']}{ref}\n{labels[item['kind']]} · {cash(app, item['amount'])}")
    if not items:
        lines.append("Операций пока нет.")
    await show(target, "\n\n".join(lines), ikb(navigation("ledger", page, len(items) > 6), back()))


async def verify(bot, c, uid=None):
    try:
        if uid is None:
            chat = await bot.get_chat("@" + c["url"].split("/")[-1])
            a.need(chat.type == ("channel" if c["kind"] == "channel" else "supergroup"), "Проверьте тип канала или группы.")
            admin = await bot.get_chat_member(chat.id, bot.id)
            a.need(admin.status in ("creator", "administrator"), "Назначьте бота администратором канала или группы.")
            return chat.id
        chat = await bot.get_chat("@" + c["url"].split("/")[-1])
        a.need(chat.id == c["chat"], "Адрес канала изменился. Обратитесь к владельцу бота.")
        member = await bot.get_chat_member(c["chat"], uid)
        a.need(
            member.status in ("member", "creator", "administrator") or (member.status == "restricted" and member.is_member),
            "Участие пока не подтверждено.",
        )
        return c["chat"]
    except TelegramAPIError:
        raise a.Invalid("Telegram не подтвердил участие или права бота. Проверьте доступ и повторите.") from None


async def prompt(target, state, step, text, **data):
    await state.set_data(dict(step=step, **data))
    await state.set_state(Form.writing)
    await show(target, text + "\n\n/cancel — отмена", ikb(back()))


async def budget(target, state, d):
    if d.get("op"):
        return await prompt(target,state,"price","Введите цену подписки от 1 ₽ и количество до 10 000, например 10 100. "
            "80% площадке, 20% Креатору. Оплата сразу после проверки. Отписки без возврата.",draft=d)
    if d.get("network"):
        return await prompt(
            target,
            state,
            "price",
            "<b>Цена с учётом всех долей и количество</b>\nВведите полную стоимость выполнения от 1 ₽ "
            "и число мест до 10 000. Например, <code>10 100</code> — бюджет 1 000 ₽. "
            "Исполнителю 75%, владельцу бота 20%, Креатору 5%. Округление до копеек.",
            draft=d,
        )
    await prompt(
        target,
        state,
        "price",
        "<b>Награда и количество</b>\nВведите сумму на человека и число выполнений от 1 до 10 000."
        "\nНапример, <code>2,50 100</code> — 250 до комиссии.",
        draft=d,
    )


async def review(target, app, uid, sid):
    s, c = a.get_report(app, uid, sid)
    stamp = datetime.fromtimestamp(s["created"], timezone.utc).strftime("%d.%m %H:%M UTC")
    text = f"Отчёт №{sid} · {stamp}\n" + desc(app, c)
    if c["proof"] == "photo":
        await target.message.answer_photo(s["proof"], caption=f"Отчёт №{sid}")
    else:
        text += "\n\n<b>Ответ</b>\n" + escape(s["proof"])
    deny = "Отклонить"
    if hasattr(app, "dispute"):
        reason = app.db.scalar("SELECT reason FROM exchange_cases WHERE report=?", sid)
        if reason:
            text += "\n\nПричина спора · " + escape(reason)
        if c["client"] == uid:
            deny = "В арбитраж"
    await show(target, text, ikb([b("Принять и оплатить", f"pay:{sid}"), b(deny, f"deny:{sid}")], back()))


def register(r, app):
    db = app.db

    @r.message(Command("ads"), F.chat.type == "private")
    async def open_ads(m: Message, state: FSMContext):
        if await state.get_state() not in (None, Form.writing.state, Form.preview.state):
            return await m.answer("Завершите ввод или нажмите /cancel, затем /ads.")
        await state.clear()
        if db.user(m.from_user.id):
            await dashboard(m, app, m.from_user.id)
        else:
            await m.answer("Сначала откройте /start.")

    @r.message(Form.writing, F.chat.type == "private", ~F.text.startswith("/") | F.photo)
    async def collect(m: Message, state: FSMContext):
        uid = m.from_user.id
        data = await state.get_data()
        step = data.get("step")
        d = data.get("draft", {}).copy()
        text = (m.text or "").strip()
        n = data.get("number")
        try:
            if step == "title":
                a.need(1 <= len(text) <= 60 and "\n" not in text, "Укажите заголовок одной строкой до 60 символов.")
                d["title"] = text
                tip = {
                    "channel": "Укажите @канал. Назначьте этого бота администратором для проверки подписки.",
                    "group": "Укажите @группу. Назначьте этого бота администратором супергруппы.",
                    "other": "Пришлите ссылку HTTPS или минус для пропуска.",
                    "link": "Пришлите ссылку HTTPS.",
                    "bot": "Пришлите ссылку t.me на бота, можно с параметром start.",
                }
                return await prompt(
                    m, state, "url", tip.get(d["kind"], "Пришлите публичную ссылку на пост https://t.me/channel/123."), draft=d
                )
            if step == "url":
                d["url"] = a.normalize(d["kind"], text)
                return await prompt(
                    m,
                    state,
                    "brief",
                    "Опишите условия выполнения и ожидаемый отчёт до 600 символов. Не запрашивайте пароли, коды и личные данные.",
                    draft=d,
                )
            if step == "brief":
                a.need(1 <= len(text) <= 600, "Пришлите текст до 600 символов.")
                d["brief"] = text
                if d["kind"] in a.AUTO:
                    d["proof"] = "auto"
                    return await budget(m, state, d)
                await state.set_data({"draft": d, "step": "format"})
                await state.set_state(Form.preview)
                return await show(
                    m,
                    "Какой отчёт вы будете проверять вручную?",
                    ikb([b("Скриншот", "photo"), b("Текст или ссылка", "text")], back()),
                )
            if step == "price":
                values = db.network.quote(text) if d.get("network") else a.price(text, a.rate(db))
                d["reward"], d["qty"], d["fee"] = values
                if d.get("op"):
                    gross=a.cost(d)
                    d["fee"]=(gross*20+50)//100
                    d["reward"]=gross-d["fee"]
                d["nonce"] = secrets.token_urlsafe(16)
                balance = a.account(db, uid)["balance"]
                a.need(balance >= a.cost(d) * d["qty"], "Недостаточно средств. Доступно " + fmt(balance) + ". Уменьшите бюджет.")
                await state.set_data({"draft": d, "step": "confirm"})
                await state.set_state(Form.preview)
                return await show(
                    m,
                    "<b>Проверка кампании</b>\n\n"
                    + desc(app, d)
                    + estimate(app, d)
                    + "\n\nБюджет будет списан в резерв до модерации. При отказе он вернётся полностью.",
                    ikb(
                        [b("Зарезервировать и отправить", "send:" + d["nonce"])],
                        [b("Изменить бюджет", "edit"), b("Условия", "rewrite")],
                        back(),
                    ),
                )
            if step == "proof":
                c = a.campaign(db, n)
                photo = c["proof"] == "photo"
                a.need(bool(m.photo) if photo else bool(text), "Пришлите отчёт указанного типа.")
                sid = a.report(app, uid, n, m.photo[-1].file_id if photo else text)
                await state.clear()
                await show(
                    m,
                    f"Отчёт №{sid} отправлен рекламодателю. Если ответа нет 48 часов, "
                    "проверяющий увидит его в очереди просроченных.",
                    ikb([b("Мои отклики", "history:0")]),
                )
                return await tell(m.bot, c["client"], f"Новый отчёт №{sid} по кампании №{n}.", f"read:{sid}")
            if step in ("deny", "reject"):
                a.need(1 <= len(text) <= 240, "Укажите причину от 1 до 240 символов.")
                if step == "reject":
                    refund = a.change(app, uid, n, "reject", text)
                    c = a.campaign(db, n)
                    await state.clear()
                    await tell(
                        m.bot,
                        c["client"],
                        f"Кампания №{n} отклонена. Возвращено {cash(app, refund)}. " + escape(text),
                        f"card:{n}",
                    )
                    return await card(m, app, uid, n)
                if hasattr(app, "dispute"):
                    _, campaign = a.get_report(app, uid, n)
                    if campaign["client"] == uid:
                        worker, c = app.dispute(uid, n, text)
                        await state.clear()
                        await app.notify(m.bot, f"Спор по отчёту №{n}", f"read:{n}", (uid, worker))
                        await tell(m.bot, worker, f"Отчёт №{n} передан в арбитраж. " + escape(text), "history:0")
                        return await show(m, "Отчёт передан в арбитраж. Бюджет остаётся в резерве.", ikb(back()))
                worker, c = a.decide(app, uid, n, False, text)
                await state.clear()
                if hasattr(app, "dispute") and uid != c["client"]:
                    await tell(m.bot, c["client"], f"Администратор отклонил отчёт №{n}. " + escape(text), f"card:{c['id']}")
                await tell(m.bot, worker, f"Отчёт №{n} отклонён. " + escape(text), "history:0")
                return await card(m, app, uid, c["id"])
        except a.Invalid as exc:
            await m.answer(escape(str(exc)) + "\nПовторите ввод или /cancel.", reply_markup=ikb(back()))

    @r.callback_query(F.data.startswith("ad:"))
    async def handle(cb: CallbackQuery, state: FSMContext):
        m, uid = cb.message, cb.from_user.id
        if not isinstance(m, Message) or m.chat.type != "private" or m.chat.id != uid:
            return await cb.answer("Откройте личный чат.", show_alert=True)
        if await state.get_state() not in (None, Form.writing.state, Form.preview.state):
            return await cb.answer("Сначала завершите ввод или нажмите /cancel.", show_alert=True)
        await cb.answer()
        cmd, _, arg = cb.data[3:].partition(":")
        try:
            a.account(db, uid)
            if cmd == "home":
                await state.clear()
                return await dashboard(cb, app, uid)
            if cmd == "settings":
                return await settings(cb, app, uid)
            if cmd == "new":
                a.need(a.enabled(db), "Реклама приостановлена.")
                await state.clear()
                return await show(
                    cb,
                    "<b>Что рекламируем?</b>\nПодписки и вступления проверяет бот. Остальные отчёты проверяете вы.",
                    ikb(*[[b(title, "kind:" + key)] for key, title in a.KINDS.items()], back()),
                )
            if cmd == "kind":
                a.need(arg in a.KINDS and a.enabled(db))
                return await prompt(cb, state, "title", "Введите короткий заголовок до 60 символов.", draft={"kind": arg})
            if cmd in ("photo", "text", "edit", "send", "rewrite"):
                data = await state.get_data()
                a.need(await state.get_state() == Form.preview.state, "Форма устарела. Проверьте раздел «Мои кампании».")
                a.need(isinstance(data.get("draft"), dict))
                d = data["draft"].copy()
                if cmd in ("photo", "text"):
                    a.need(data.get("step") == "format")
                    d["proof"] = cmd
                    return await budget(cb, state, d)
                a.need(data.get("step") == "confirm")
                if cmd == "rewrite":
                    return await prompt(cb, state, "brief", "Пришлите новые условия до 600 символов.", draft=d)
                if cmd == "edit":
                    return await budget(cb, state, d)
                a.need(arg and d.get("nonce") == arg)
                cid = a.create(db, uid, d)
                await state.clear()
                if hasattr(app, "notify"):
                    await app.notify(cb.bot, f"Кампания №{cid} ожидает модерации.", f"card:{cid}")
                else:
                    await tell(cb.bot, app.owner_id, f"Кампания №{cid} ожидает модерации.", f"card:{cid}")
                return await card(cb, app, uid, cid)
            if cmd == "reports":
                a.need(re.fullmatch(r"[0-9]{1,18}:[0-9]{1,9}", arg))
                cid, page = map(int, arg.split(":"))
                return await listing(cb, app, uid, cmd, page, cid)
            a.need(re.fullmatch("[0-9]{1,18}", arg))
            n = int(arg)
            if cmd in ("open", "rate"):
                a.configure(app, uid, cmd, n)
                return await settings(cb, app, uid)
            if cmd in ("mine", "all", "mod", "jobs", "history", "audit", "queue"):
                a.need(n < 10**9)
                await state.clear()
                return await listing(cb, app, uid, cmd, n)
            if cmd == "ledger":
                a.need(n < 10**9)
                return await ledger(cb, app, uid, n)
            if cmd == "read":
                return await review(cb, app, uid, n)
            if cmd == "pay":
                worker, c = a.decide(app, uid, n, True)
                if hasattr(app, "dispute") and uid != c["client"]:
                    await tell(cb.bot, c["client"], f"Администратор оплатил отчёт №{n} из резерва.", f"card:{c['id']}")
                await tell(cb.bot, worker, f"✅ Отчёт №{n} принят. Начислено {cash(app, c['reward'])}.", "history:0")
                return await card(cb, app, uid, c["id"])
            if cmd == "deny":
                a.get_report(app, uid, n)
                return await prompt(cb, state, "deny", "Укажите причину несогласия с отчётом до 240 символов.", number=n)
            c = a.campaign(db, n)
            if cmd in ("job", "work"):
                a.available(db, uid, c)
                auto = c["proof"] == "auto"
                if cmd == "job":
                    rows = [[url_btn("Перейти", c["url"])]] if c["url"] else []
                    return await show(
                        cb,
                        desc(app, c) + f"\nСвободно мест · {a.free(c)}\n"
                        "Место закрепляется при отправке отчёта. Не передавайте личные данные.",
                        ikb(
                            *rows,
                            [b("Проверить участие" if auto else "Отправить отчёт", f"work:{n}")],
                            [b("‹ Задания", "jobs:0")],
                        ),
                    )
                if auto:
                    chat = await verify(cb.bot, c, uid)
                    a.report(app, uid, n, verified_chat=chat)
                    return await show(cb, "✅ Начислено " + cash(app, c["reward"]), ikb([b("Ещё задания", "jobs:0")]))
                return await prompt(
                    cb,
                    state,
                    "proof",
                    f"Пришлите отчёт · {PROOF[c['proof']]}. Его увидят рекламодатель и администрация. Текст до 1000 символов.",
                    number=n,
                )
            a.need(uid == c["client"] or app.is_owner(uid))
            if cmd == "copy":
                a.need(uid == c["client"])
                draft = {k: c[k] for k in ("kind", "title", "brief", "proof", "url")}
                if hasattr(db, "network") and db.network.order(db, n):
                    draft["network"] = True
                    draft["op"]=bool(is_op(app,c))
                return await budget(cb, state, draft)
            if cmd == "ask":
                return await show(
                    cb,
                    f"Закрыть кампанию №{n}? Свободный остаток сейчас · {cash(app, a.free(c) * a.cost(c))}. "
                    "Сумма пересчитается при закрытии. Средства за ожидающие отчёты останутся в резерве.",
                    ikb([b("Да, закрыть", f"close:{n}")], [b("Назад", f"card:{n}")]),
                )
            if cmd == "reject":
                a.need(app.is_owner(uid) and c["status"] == "review")
                return await prompt(cb, state, "reject", "Укажите причину отказа до 240 символов.", number=n)
            if cmd in ("pause", "resume", "accept", "close"):
                chat = None
                if cmd == "accept":
                    a.need(app.is_owner(uid) and c["status"] == "review")
                    if c["kind"] in a.AUTO:
                        chat = await verify(cb.bot, c)
                a.change(app, uid, n, cmd, chat=chat)
                if uid != c["client"]:
                    status = a.STATES[a.campaign(db, n)["status"]]
                    await tell(cb.bot, c["client"], f"Кампания №{n} · {status}", f"card:{n}")
            return await card(cb, app, uid, n)
        except a.Invalid as exc:
            await m.answer(escape(str(exc)), reply_markup=ikb(back()))
        except TelegramAPIError:
            await m.answer("Ошибка Telegram. Проверьте состояние кампании в /ads.")
